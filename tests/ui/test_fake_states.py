"""Pi C 대용 시험 서버 (psafe.tools.fake_states)와 Pi D 시차 측정 (psafe.tools.sync_report)."""

import json

import pytest

from psafe.common.clock import FakeClock
from psafe.tools import sync_report
from psafe.tools.fake_hub import KeyedStateServer
from psafe.tools.fake_states import KEYS, StatePublisher
from psafe.ui.contract import from_json
from psafe.ui.output_fsm import OutState


@pytest.fixture
def pub():
    srv = KeyedStateServer(FakeClock(), bind="127.0.0.1:0", static_dir="web/screen", exterior=[])
    p = StatePublisher(srv)
    srv.hub = p
    return p


EXPECTED = {   # 키 -> (출력 상태, 색, 허가, 음성)
    "1": ("STARTING", "red", False, None),
    "2": ("CONFIRMED", "green", True, "confirmed"),
    "3": ("CHECKING", "yellow", False, "checking"),
    "4": ("OCCUPIED", "yellow", False, "occupied"),
    "5": ("OCCUPIED_BLOCKED", "red", False, "blocked"),
    "6": ("UNKNOWN", "red", False, "unknown"),
    "7": ("SHUTDOWN", "red", False, None),
    "8": ("IDLE", "green", True, None),
}


def test_all_eight_states_have_a_key():
    # 위저드 단계(Q1~CALL_ADMIN)는 버튼 입력이 있어야 의미가 있어 이 키 도구가 아니라 위저드 시연 도구가 맡는다
    from psafe.ui.output_fsm import WIZARD_OUT_STATES
    assert set(KEYS.values()) == {s for s in OutState if s.value not in WIZARD_OUT_STATES}


@pytest.mark.parametrize("key", sorted(EXPECTED))
def test_each_key_publishes_a_valid_message(pub, key):
    pub.on_key(key)
    pub.publish()
    msg = from_json(pub.server.latest())                          # 규격·안전 규칙 통과
    state, color, permit, voice = EXPECTED[key]
    assert (msg.state, msg.display.color, msg.signal.permit) == (state, color, permit)
    if voice:
        assert msg.voice.name == voice


def test_voice_seq_bumps_on_every_press(pub):
    pub.on_key("4")
    first = json.loads(pub.message())["voice"]["seq"]
    pub.on_key("4")                                                 # 같은 키 다시 -> 다시 말함
    assert json.loads(pub.message())["voice"]["seq"] == first + 1
    pub.on_key("7")                                                 # 음성 없는 상태 -> 번호 그대로
    assert json.loads(pub.message())["voice"]["seq"] == first + 1


def test_occupied_shows_action(pub):
    pub.on_key("4")
    assert json.loads(pub.message())["display"]["action"] == "check_inside"


LOG = """\
11:32:43.094 [screen] green 확인이 끝났습니다
11:32:43.115 INFO  MainThread psafe.ui.gpio_led | LED green +허가 (ok)
11:32:43.115 INFO  MainThread psafe.ui.voice | voice: confirmed
11:32:46.105 [screen] yellow 확인 중입니다
11:32:46.115 INFO  MainThread psafe.ui.gpio_led | LED yellow (ok)
11:32:46.120 INFO  MainThread psafe.ui.voice | voice: checking
11:32:49.110 [screen] yellow 차량 안에 사람이 있습니다
11:32:49.115 INFO  MainThread psafe.ui.voice | voice: occupied
"""


def test_sync_report_pairs_screen_led_voice():
    rows = sync_report.pair(sync_report.parse(LOG.splitlines()))
    assert len(rows) == 3
    assert round((rows[0]["led"].t - rows[0]["screen"].t) * 1000) == 21
    assert rows[1]["voice"].value == "checking"
    assert rows[2]["led"] is None and rows[2]["led_kept"]            # 노랑 -> 노랑: LED 그대로
    text = sync_report.report(rows)
    assert "유지" in text and "occupied +5ms" in text
