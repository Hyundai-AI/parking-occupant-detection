import pytest
import json
import threading

from psafe.common.clock import FakeClock
from psafe.common.messages import Control, encode
from psafe.common.transport import LoopbackNetwork
from psafe.node.link import NodeLink
from psafe_v2.recap_client import QUEUE_SIZE, RecapUploader, hub_session

if "session" not in Control.__dataclass_fields__:
    pytest.skip("Control.session 미반영 (src/psafe_v2/README.md 핵심 수정 필요)", allow_module_level=True)

URL = "http://c:8080/api/recap"
JPG = b"\xff\xd8\xffjpeg\xff\xd9"


class Bench:
    def __init__(self):
        self.clock = FakeClock()
        net = LoopbackNetwork(self.clock)
        self.hub = net.endpoint(("c", 5005))
        self.node = ("a", 5006)
        self.link = NodeLink("A", net.endpoint(self.node), self.hub.address, self.clock, hub_node="Hub", timeout_s=0.5)
        self.hub.open()
        self.link.open()

    def control(self, seq, session, active=True, boot="cb", node="Hub"):
        self.hub.send(encode(Control(node, boot, seq, None, active, session)), self.node)
        assert self.link.poll(0)
        return boot, session


def test_hub_session_uses_real_nodelink_receiver_and_timeout():
    b = Bench()
    assert hub_session(b.link, b.clock.now()) is None
    b.control(0, 2, node="C")
    assert hub_session(b.link, b.clock.now()) is None
    b.control(0, None, False)
    assert hub_session(b.link, b.clock.now()) is None
    assert hub_session(b.link, b.clock.now()) is None and b.link.hub_alive(b.clock.now())
    first = b.control(1, 0)
    assert hub_session(b.link, b.clock.now()) == first
    assert hub_session(b.link, b.clock.now() + 0.5) == first
    b.clock.advance(0.501)
    assert hub_session(b.link, b.clock.now()) is None
    new = b.control(0, 0, boot="new")
    b.control(2, 1)
    assert hub_session(b.link, b.clock.now()) == new
    b.control(1, None, boot="new")
    assert hub_session(b.link, b.clock.now()) is None


def test_queued_result_is_skipped_after_session_changes():
    b = Bench()
    seen = []
    posted = threading.Event()

    def post(url, body, content_type, timeout):
        seen.append((url, json.loads(body)))
        posted.set()
        return 200

    uploader = RecapUploader(b.link, URL, post=post)
    old = b.control(1, 0)
    assert uploader.submit(old, 9, [JPG])
    current = b.control(2, 1)
    assert uploader.submit(current, 2, [])
    uploader.open()
    try:
        assert posted.wait(2)
    finally:
        uploader.close()
    assert seen == [(f"{URL}/cb/1/A", {"count": 2})]
    assert uploader.counts["stale"] == 1


def test_each_post_rechecks_session_and_submit_drops_when_queue_is_full():
    b = Bench()
    entered = threading.Event()
    release = threading.Event()
    finished = threading.Event()
    seen = []

    def post(url, body, content_type, timeout):
        seen.append((url, content_type))
        if url == f"{URL}/cb/0/A":
            entered.set()
            assert release.wait(2)
        else:
            finished.set()
        return 200

    uploader = RecapUploader(b.link, URL, post=post)
    uploader.open()
    try:
        old = b.control(1, 0)
        assert uploader.submit(old, 1, [JPG])
        assert entered.wait(2)
        current = b.control(2, 1)
        for _ in range(QUEUE_SIZE):
            assert uploader.submit(current, 2, [])
        assert not uploader.submit(current, 2, [])
        assert uploader.counts["dropped"] == 1
        release.set()
        assert finished.wait(2)
    finally:
        release.set()
        uploader.close()
    assert seen[0] == (f"{URL}/cb/0/A", "application/json")
    assert all(url == f"{URL}/cb/1/A" for url, _ in seen[1:])
    assert uploader.counts["stale"] == 1
