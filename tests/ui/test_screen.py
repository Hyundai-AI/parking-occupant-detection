"""이용자 안내 화면 (web/screen/)과 PC 시험용 가짜 허브 (psafe.tools.fake_hub).

화면 JS는 CI에서 돌리지 않는다. 대신 화면이 지켜야 할 것 중 Python으로 확인할 수 있는 것을 검사한다:
    * 상태 서버가 화면 파일을 제공한다
    * 화면이 외부 인터넷(CDN)에 의존하지 않는다 (Pi D는 인터넷 없이 켜질 수 있어야 한다)
    * app.js의 규격 상수가 contract.py와 같다 (JS도 같은 안전 규칙으로 메시지를 거부해야 한다)
    * 가짜 허브의 모든 장면이 실제 출력 FSM을 거쳐 규격에 맞는 메시지가 된다
"""

import json
import re
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from psafe.common.clock import FakeClock
from psafe.tools.fake_hub import SCENES, FakeHub, KeyedStateServer, make_verdict
from psafe.ui.contract import ACTIONS, LEVEL_COLORS, VERSION, from_json

SCREEN = Path(__file__).resolve().parents[2] / "web" / "screen"
APP_JS = (SCREEN / "app.js").read_text(encoding="utf-8")


# ---- 화면 파일 --------------------------------------------------------------

def test_screen_files_exist():
    for name in ("index.html", "app.js", "style.css"):
        assert (SCREEN / name).is_file(), name


@pytest.mark.parametrize("name", ["index.html", "style.css", "app.js"])
def test_screen_has_no_external_resources(name):
    text = (SCREEN / name).read_text(encoding="utf-8")
    # src="http..." · href="http..." · url(http...) · @import "http..." · fetch("http...")
    bad = re.findall(r"""(?:src|href)\s*=\s*["']https?://|url\(\s*["']?https?://|@import\s+["']?https?://|fetch\(\s*["']https?://""",
                     text)
    assert not bad, f"{name}: 외부 리소스를 쓰면 인터넷 없는 Pi D에서 화면이 깨진다: {bad}"


def test_app_js_constants_match_contract():
    assert re.search(rf"const VERSION = {VERSION};", APP_JS)
    m = re.search(r"const LEVEL_COLORS = (\{[^}]*\});", APP_JS)
    js_levels = json.loads(re.sub(r"(\w+):", r'"\1":', m.group(1)))
    assert js_levels == LEVEL_COLORS
    m = re.search(r"const ACTIONS = \[([^\]]*)\];", APP_JS)
    js_actions = [None if a.strip() == "null" else a.strip().strip('"') for a in m.group(1).split(",")]
    assert tuple(js_actions) == ACTIONS
    assert "const STALE_MS = 1000;" in APP_JS            # UI_SCREEN §4 화면 규칙 2


def test_samples_still_valid():
    for f in (SCREEN / "samples").glob("*.json"):
        from_json(f.read_text(encoding="utf-8"))          # ContractError면 실패


# ---- 가짜 허브 -------------------------------------------------------------

EXPECTED = {   # 키 -> (출력 상태, 화면 색, 운행 허가)
    "boot": ("UNKNOWN", "red", False),
    "1": ("IDLE", "green", True),          # 아직 사람을 못 봄 -> 대기
    "2": ("CHECKING", "yellow", False),
    "3": ("CHECKING", "yellow", False),
    "4": ("OCCUPIED", "yellow", False),
    "5": ("UNKNOWN", "red", False),
    "6": ("UNKNOWN", "red", False),
    "7": ("UNKNOWN", "red", False),
    "8": ("SHUTDOWN", "red", False),
}


@pytest.fixture
def server():
    srv = KeyedStateServer(FakeClock(), bind="127.0.0.1:0", static_dir=str(SCREEN))
    srv.hub = FakeHub(srv)
    srv.open()
    yield srv
    srv.close()


def test_every_scene_goes_through_real_output_fsm(server):
    assert set(SCENES) == set(EXPECTED)
    for key, (state, color, permit) in EXPECTED.items():
        server.show(make_verdict(key, server.clock.now()))
        msg = from_json(server.latest())                  # 규격 검사 통과
        assert (msg.state, msg.display.color, msg.signal.permit) == (state, color, permit), key


def test_occupied_scene_asks_to_check_inside(server):
    server.show(make_verdict("4", server.clock.now()))
    assert json.loads(server.latest())["display"]["action"] == "check_inside"


def _post(server, path, body=b""):
    req = urllib.request.Request(f"http://127.0.0.1:{server.port}{path}", data=body, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=2) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def test_server_serves_screen(server):
    with urllib.request.urlopen(f"http://127.0.0.1:{server.port}/", timeout=2) as r:
        assert r.status == 200 and b"app.js" in r.read()


def test_browser_keys_change_scene(server):
    assert _post(server, "/api/test/key", b"4")[0] == 200
    assert server.hub.key == "4"
    _post(server, "/api/test/key", b"0")
    assert server.hub.paused


def test_sos_is_501_unless_switched(server):
    assert _post(server, "/api/sos", b"{}")[0] == 501         # 실제 서버와 같음 (DEC-008 미정)
    server.hub.on_key("s")
    assert _post(server, "/api/sos", b"{}") == (200, {"accepted": True})
