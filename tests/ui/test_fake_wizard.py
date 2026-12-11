"""위저드 시연 도구 (psafe.tools.fake_wizard): 가짜 노드 + 실제 C 코드가 SCENARIOS 메인 흐름대로 가는지.
가짜 시계로 돌린다 (HTTP 서버는 열지 않는다)."""

import json

import pytest

from psafe.common.clock import FakeClock
from psafe.common.verdict import VerdictKind as K
from psafe.common.verdict import WizardStep as S
from psafe.tools.fake_wizard import FakeWizard


@pytest.fixture
def fw():
    f = FakeWizard(FakeClock(), bind="127.0.0.1:0")
    f.hub.transport.open()
    for e in f.eps.values():
        e.open()
    return f


def run(fw, seconds):
    v = None
    for _ in range(int(round(seconds / 0.2))):
        fw.clock.advance(0.2)
        v = fw.step()
    return v


def press(fw, action):
    ticket = fw.hub.queue_action(action, fw.hub.wizard.token)
    v = run(fw, 0.2)
    assert ticket.accepted, action
    return v


def test_empty_car_reaches_safe_then_inbound_permit(fw):
    run(fw, 1.0)
    assert press(fw, "start").wizard.reason == "welcome"                 # 대기 화면을 눌러 인사 화면 (단계는 STANDBY)
    v = press(fw, "analyze")
    assert v.wizard.step == S.ANALYZING
    v = run(fw, 2.9)
    assert v.wizard.step == S.ANALYZING                                  # 조명 안정 0.5초 + 3초 분석
    v = run(fw, 1.0)
    assert v.wizard.step == S.SAFE and not v.safe                        # 초록이지만 허가는 번호 입력 뒤
    v = run(fw, 6.0)
    assert v.wizard.step == S.SAFE                                       # 저절로 넘어가지 않는다 (2026-12-08)
    press(fw, "proceed")                                                 # [차량 번호 입력]
    v = run(fw, 0.2)
    assert v.wizard.step == S.INBOUND
    ticket = fw.hub.queue_action("inbound", fw.hub.wizard.token, "12가3456")
    v = run(fw, 0.2)
    assert ticket.accepted and v.wizard.reason == "inbound_go" and v.safe


@pytest.mark.parametrize("key, step, occupied, unknown, seconds", [
    ("2", S.WARNING, ("B",), (), 3.8),                                  # 조명 안정 0.5초 + 3초 분석을 다 채운 뒤 (2026-12-05)
    ("3", S.WARNING, ("RGB",), (), 3.8),
])
def test_scene_keys_give_expected_warning(fw, key, step, occupied, unknown, seconds):
    fw.on_key(key)
    run(fw, 1.0)
    press(fw, "start")
    press(fw, "analyze")
    v = run(fw, seconds)
    assert (v.wizard.step, v.wizard.occupied_nodes, v.wizard.unknown_nodes) == (step, occupied, unknown)
    assert not v.safe


@pytest.mark.parametrize("key, reason, unknown, early, seconds", [
    ("4", "confirm_fault_A", ("A",), 2.9, 3.8),                         # A 고장: B·RGB가 비어 있어도 3초 뒤 확인 불가 경고
    ("5", "confirm_timeout", ("RGB",), 8.0, 9.0),                       # RGB 무응답: 제한 시간(8초)까지 기다린 뒤 확인 불가 경고
    ("7", "confirm_fault_A", ("A", "B", "RGB"), 2.9, 3.8),              # 모두 고장
])
def test_bad_camera_gives_unknown_warning_not_safe(fw, key, reason, unknown, early, seconds):
    # 확인 불가 = 차단 (v1.0-demo의 '확인 불가 -> SAFE'를 되돌림)
    fw.on_key(key)
    run(fw, 1.0)
    press(fw, "start")
    press(fw, "analyze")
    assert run(fw, early).wizard.step == S.ANALYZING
    v = run(fw, seconds - early)
    assert (v.wizard.step, v.wizard.reason, v.kind) == (S.WARNING, reason, K.UNKNOWN)
    assert (v.wizard.occupied_nodes, v.wizard.unknown_nodes) == ((), unknown)
    assert not v.safe


def test_second_detection_calls_admin_demo(fw):
    fw.on_key("2")
    run(fw, 1.0)
    press(fw, "start")
    press(fw, "analyze")
    assert run(fw, 3.0).wizard.step == S.ANALYZING                       # 사람을 봐도 3초 분석을 다 채운다
    assert run(fw, 1.0).wizard.step == S.WARNING
    assert run(fw, 6.0).wizard.step == S.WARNING                         # 저절로 넘어가지 않는다 (버튼으로만)
    press(fw, "exited")
    assert run(fw, 3.0).wizard.step == S.ANALYZING                       # 2차 분석도 3초를 채운 뒤
    assert run(fw, 1.0).wizard.step == S.ALERT
    assert run(fw, 4.4).wizard.step == S.ALERT                           # 관리자 음성 manager.wav(5.4초)
    assert run(fw, 1.4).wizard.step == S.MANAGER
    assert run(fw, 5.2).wizard.step == S.STANDBY                         # 완료 화면은 무음, manager_s 5초


def test_warning_stays_without_input_through_real_hub(fw):
    # 실제 Hub·WizardFSM·상태 서버: 사람이 감지된 경고 화면은 무조작 2분이 지나도 빨강 WARNING 그대로 (2026-12-09)
    fw.on_key("2")
    run(fw, 1.0)
    press(fw, "start")
    press(fw, "analyze")
    assert run(fw, 4.0).wizard.step == S.WARNING
    msg = json.loads(fw.server.latest())                                 # D 화면·출력 프로그램이 받는 상태 JSON
    assert msg["wizard"]["step"] == "WARNING" and msg["voice"]["name"] == "warning"
    voice_seq = msg["voice"]["seq"]
    fw.on_key("1")                                                       # 사람이 사라져도 버튼 없이는 그대로
    assert run(fw, 120.0).wizard.step == S.WARNING
    msg = json.loads(fw.server.latest())
    assert msg["wizard"]["step"] == "WARNING" and msg["display"]["color"] == "red" and not msg["signal"]["permit"]
    assert msg["voice"]["seq"] == voice_seq                              # 경고 음성을 되풀이하지도 않는다
    press(fw, "exited")
    assert run(fw, 3.0).wizard.step == S.ANALYZING
    assert run(fw, 1.0).wizard.step == S.SAFE                            # 하차 뒤 2차 분석에서 사람 없음


def test_slow_node_still_passes_within_confirm_timeout(fw):
    fw.on_key("6")
    run(fw, 1.0)
    press(fw, "start")
    press(fw, "analyze")
    assert run(fw, 3.5).wizard.step == S.ANALYZING
    assert run(fw, 2.6).wizard.step == S.SAFE


def test_field_wifi_delay_still_passes(fw):
    # 현장 왕복 약 0.8초 (0.6~1.2초): 시간값(응답 제한 2.5초 · 근거 나이 3초 · 확인 대기 8초)이 흡수하는지
    fw.set_wifi(True)
    run(fw, 3.0)
    press(fw, "start")
    press(fw, "analyze")
    v = run(fw, 5.0)
    assert v.wizard.step == S.SAFE, v.reason
