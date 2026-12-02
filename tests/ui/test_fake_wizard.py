"""위저드 시연 도구 (psafe.tools.fake_wizard): 가짜 노드 + 실제 C 코드가 SCENARIOS 메인 흐름대로 가는지.
가짜 시계로 돌린다 (HTTP 서버는 열지 않는다)."""

import pytest

from psafe.common.clock import FakeClock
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


def test_empty_car_reaches_pass_then_permit(fw):
    run(fw, 1.0)
    assert press(fw, "start").wizard.step == S.Q1                       # 대기 화면을 눌러 시작
    v = press(fw, "q1_yes")
    assert v.wizard.step == S.DETECTING
    v = run(fw, 2.6)                                                     # 노드 10장 확인 약 2초
    assert v.wizard.step == S.PASS_Q2 and not v.safe                    # 초록이지만 허가는 Q2 '예' 뒤
    v = press(fw, "q2_yes")
    assert v.wizard.step == S.PERMIT and v.safe


@pytest.mark.parametrize("key, step, occupied, unknown, seconds", [
    ("2", S.WARN_OCCUPIED, ("B",), (), 1.0),
    ("3", S.WARN_OCCUPIED, ("RGB",), (), 1.0),
    ("4", S.WARN_UNKNOWN, (), ("A",), 2.6),                             # 고장만으로는 확정하지 않고 B·RGB 답을 기다린다 (I5)
    ("5", S.WARN_UNKNOWN, (), ("RGB",), 9.0),                           # 확인 대기 8초 뒤
])
def test_scene_keys_give_expected_warning(fw, key, step, occupied, unknown, seconds):
    fw.on_key(key)
    run(fw, 1.0)
    press(fw, "start")
    press(fw, "q1_yes")
    v = run(fw, seconds)
    assert (v.wizard.step, v.wizard.occupied_nodes, v.wizard.unknown_nodes) == (step, occupied, unknown)
    assert not v.safe


def test_slow_node_still_passes_within_confirm_timeout(fw):
    fw.on_key("6")
    run(fw, 1.0)
    press(fw, "start")
    press(fw, "q1_yes")
    assert run(fw, 3.0).wizard.step == S.DETECTING
    assert run(fw, 2.6).wizard.step == S.PASS_Q2


def test_field_wifi_delay_still_passes(fw):
    # 현장 왕복 약 0.8초 (0.6~1.2초): 시간값(응답 제한 2.5초 · 근거 나이 3초 · 확인 대기 8초)이 흡수하는지
    fw.set_wifi(True)
    run(fw, 3.0)
    press(fw, "start")
    press(fw, "q1_yes")
    v = run(fw, 5.0)
    assert v.wizard.step == S.PASS_Q2, v.reason
