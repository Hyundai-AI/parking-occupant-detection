import json
import threading
import urllib.error
import urllib.request

import pytest

from psafe.common.clock import FakeClock
from psafe.common.config import ConfigError
from psafe.common.messages import MAX_SEQ, decode
from psafe.common.transport import LoopbackNetwork
from psafe.hub.config import RecapConfig, parse_hub_config
from psafe.hub.recap import RecapStore
from psafe.hub.runner import Hub
from psafe.node.link import NodeLink
from psafe.ui.contract import RecapMsg, from_json
from psafe.ui.state_server import StateServer
from psafe_v2.recap_client import RecapUploader, _http_post, hub_session

JPG = b"\xff\xd8\xfftest\xff\xd9"


def _config(**hub):
    return parse_hub_config({
        "hub": {"nodes": [{"name": "A", "address": "a:5006"}, {"name": "B", "address": "b:5007"}], **hub},
        "outputs": [{"name": "state_server", "options": {"bind": "127.0.0.1:0"}}],
    })


class Bench:
    def __init__(self, enabled=True, start_screen=True):
        self.clock = FakeClock()
        net = LoopbackNetwork(self.clock)
        recap = {"recap": {"enabled": True, "max_photos_per_node": 2, "max_photo_bytes": len(JPG)}} if enabled else {}
        self.hub = Hub(_config(wizard={"enabled": True, "start_screen": start_screen}, **recap), self.clock,
                       transport=net.endpoint(("c", 5005)))
        self.link = NodeLink("A", net.endpoint(("a", 5006)), ("c", 5005), self.clock)
        self.hub.transport.open()
        self.link.open()
        self.server = self.hub.outputs[0]
        assert isinstance(self.server, StateServer)

    def queue(self, action, token):
        ticket = self.hub.queue_action(action, token)
        assert ticket is not None
        return ticket

    def tick(self):
        verdict = self.hub.tick()
        data, _ = self.link.transport.recv(0)
        return verdict, decode(data)

    def press(self, action):
        ticket = self.queue(action, self.hub.wizard.token)
        out = self.tick()
        assert ticket.done.is_set() and ticket.accepted
        return out


def test_recap_config_defaults_and_requires_wizard():
    assert _config().hub.recap == RecapConfig(False, 4, 256 * 1024)
    with pytest.raises(ConfigError, match="requires wizard.enabled"):
        _config(recap={"enabled": True}, wizard={"enabled": False})
    with pytest.raises(ConfigError, match="max_photo_bytes"):
        _config(recap={"max_photo_bytes": True})
    assert _config(wizard={"enabled": True}, recap={"enabled": True, "max_photos_per_node": 2}).hub.recap.enabled


def test_runner_recap_off():
    b = Bench(enabled=False)
    _, asleep = b.tick()
    _, awake = b.press("start")
    assert not asleep.active and awake.active
    assert "session" not in asleep.to_dict() and "session" not in awake.to_dict()
    assert b.hub.recap is None and "recap" not in json.loads(b.server.latest())["wizard"]


def test_runner_sessions_follow_active_and_outlast_individual_inspections():
    b = Bench()
    _, asleep = b.tick()
    _, first = b.press("start")
    _, next_tick = b.tick()
    _, inspecting = b.press("q1_yes")
    assert (asleep.active, asleep.session) == (False, None)
    assert (first.active, first.session, next_tick.session, inspecting.session) == (True, 0, 0, 0)
    assert inspecting.confirm_id is not None
    key = (first.boot, first.session)
    assert b.hub.recap.put_count(key, "A", 2) == "ok"
    _, reset = b.press("admin_reset")
    assert (reset.active, reset.session, b.hub.recap.listing()) == (False, None, (None, ()))
    _, started_again = b.press("start")
    assert started_again.session == first.session + 1
    assert b.hub.recap.put_count(key, "A", 5) == "stale"


def test_runner_late_upload_after_same_tick_reset_and_start_is_stale():
    b = Bench()
    first_verdict, ctl = b.press("start")
    key = (ctl.boot, ctl.session)
    assert b.hub.recap.put_photo(key, "A", 0, JPG) == "ok"
    reset = b.queue("admin_reset", None)
    restart = b.queue("start", first_verdict.wizard.token + 1)
    _, new = b.tick()
    assert reset.accepted and restart.accepted and new.active and new.session == ctl.session + 1
    assert b.hub.recap.get(key, "A", 0) is None
    assert b.hub.recap.put_photo(key, "A", 0, JPG) == "stale"


def test_runner_session_wraps_and_expires_on_idle_timeout():
    b = Bench()
    b.hub._next_session = MAX_SEQ
    _, last = b.press("start")
    assert last.session == MAX_SEQ
    assert b.hub.recap.put_count((last.boot, last.session), "A", 2) == "ok"
    b.clock.advance(31.0)
    _, idle = b.tick()
    assert not idle.active and idle.session is None and b.hub.recap.listing() == (None, ())
    _, first = b.press("start")
    assert first.active and first.session == 0


def test_admin_reset_rotates_session_when_always_active():
    b = Bench(start_screen=False)
    _, first = b.tick()
    b.press("q1_no")
    _, reset = b.press("admin_reset")
    assert first.active and reset.active and reset.session == first.session + 1


def test_recap_store_session_validation_and_summary():
    s = RecapStore(["A", "B"], RecapConfig(max_photos_per_node=2, max_photo_bytes=len(JPG)))
    key = ("boot", 2)
    assert s.put_count(key, "A", 1) == "stale"
    s.set_active(key)
    assert s.put_count(("retired", 2), "A", 1) == "stale"
    assert s.put_photo(("boot", 1), "A", 0, JPG) == "stale"
    assert s.put_count(key, "A", 5) == "ok" and s.put_count(key, "B", 7) == "ok"
    assert s.put_count(key, "C", 1) == "unknown_node"
    for invalid in (True, -1, 100, 1.0, None):
        assert s.put_count(key, "A", invalid) == "bad_count"
    assert s.put_photo(key, "B", 1, JPG) == "ok" and s.put_photo(key, "A", 0, JPG) == "ok"
    assert s.put_photo(key, "A", 2, JPG) == "bad_index"
    assert s.put_photo(key, "A", 0, JPG + b"x") == "too_large"
    assert s.put_photo(key, "A", 0, b"bad") == "not_jpeg"
    s.set_active(key)
    assert s.get(key, "A", 0) == JPG
    assert s.listing() == (12, ("boot/2/A/0", "boot/2/B/1"))             # A 5 + B 7 (합, 측면은 넉넉하게)
    assert s.counts == {"ok": 4, "unknown_node": 1, "stale": 3, "bad_index": 1,
                        "too_large": 1, "not_jpeg": 1, "bad_count": 5}
    s.set_active(("other", 2))
    assert s.listing() == (None, ()) and s.get(key, "B", 1) is None
    assert s.put_count(("other", 2), "A", 0) == "ok" and s.listing() == (0, ())
    s.set_active(None)
    assert s.listing() == (None, ())


def _http(server, path, body=None):
    req = urllib.request.Request(f"http://127.0.0.1:{server.port}{path}", data=body)
    try:
        with urllib.request.urlopen(req, timeout=3) as response:
            return response.status, response.read(), response.headers
    except urllib.error.HTTPError as e:
        with e:
            return e.code, e.read(), e.headers


@pytest.fixture
def served():
    b = Bench()
    b.server.open()
    try:
        yield b
    finally:
        b.server.close()


def test_http_upload_download_and_sse(served):
    b = served
    _, ctl = b.press("start")
    base = f"/api/recap/{ctl.boot}/{ctl.session}"
    assert _http(b.server, f"{base}/A", b'{"count": 2}')[0] == 200
    assert _http(b.server, f"{base}/B", b'{"count": 3}')[0] == 200
    photo = f"{base}/A/1"
    assert _http(b.server, photo, JPG)[0] == 200
    status, body, headers = _http(b.server, photo)
    assert (status, body, headers["Content-Type"], headers["Cache-Control"]) == (200, JPG, "image/jpeg", "no-store")
    b.tick()
    with urllib.request.urlopen(f"http://127.0.0.1:{b.server.port}/api/events", timeout=3) as events:
        assert events.readline() == b"event: state\n"
        state = from_json(events.readline().removeprefix(b"data: "))
    assert state.wizard.recap == RecapMsg(5, (photo,))                     # A 2 + B 3
    assert not state.signal.permit
    b.press("admin_reset")
    assert _http(b.server, photo)[0] == 404
    status, body, _ = _http(b.server, photo, JPG)
    assert (status, json.loads(body)["reason"]) == (409, "stale")


def test_http_recap_rejections(served):
    b = served
    _, ctl = b.press("start")
    base = f"/api/recap/{ctl.boot}/{ctl.session}"
    for path, body, expected in [
        (f"{base}/A", b'{"count": true}', (400, "bad_count")),
        (f"{base}/A", b"{", (400, "bad_count")),
        (f"{base}/Z", b'{"count": 3}', (400, "unknown_node")),
        (f"{base}/A/x", JPG, (400, "bad_path")),
        (f"{base}/A/2", JPG, (400, "bad_index")),
        (f"{base}/A/0", b"bad", (400, "not_jpeg")),
        (f"{base}/A/0", JPG + b"x", (413, "too_large")),
        (f"/api/recap/old/{ctl.session}/A", b'{"count": 0}', (409, "stale")),
    ]:
        status, result, _ = _http(b.server, path, body)
        assert (status, json.loads(result)["reason"]) == expected
    assert b.hub.recap.counts["too_large"] == 1


def test_http_disabled_routes_return_not_found():
    b = Bench(enabled=False)
    b.server.open()
    try:
        assert _http(b.server, "/api/recap/boot/0/A", b'{"count": 0}')[0] == 404
        assert _http(b.server, "/api/recap/boot/0/A/0", JPG)[0] == 404
        assert _http(b.server, "/api/recap/boot/0/A/0")[0] == 404
    finally:
        b.server.close()


def test_uploader_uses_hub_control_and_real_http(served):
    b = served
    b.queue("start", 0)
    b.hub.tick()
    assert b.link.poll(0)
    key = hub_session(b.link, b.clock.now())
    assert key == (b.hub.boot, 0)
    photo_posted = threading.Event()

    def post(url, data, content_type, timeout):
        status = _http_post(url, data, content_type, timeout)
        if content_type == "image/jpeg":
            photo_posted.set()
        return status

    url = f"http://127.0.0.1:{b.server.port}/api/recap"
    uploader = RecapUploader(b.link, url, post=post)
    uploader.open()
    try:
        assert uploader.submit(key, 0, [JPG])
        assert photo_posted.wait(3)
    finally:
        uploader.close()
    b.tick()
    path = f"/api/recap/{b.hub.boot}/0/A/0"
    assert from_json(b.server.latest()).wizard.recap == RecapMsg(0, (path,))
    assert _http(b.server, path)[:2] == (200, JPG)
