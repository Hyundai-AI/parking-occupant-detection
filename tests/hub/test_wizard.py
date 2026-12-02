"""터치 위저드 (hub/wizard.py). 테스트 이름은 docs/SCENARIOS.md의 M·I·E 번호를 따른다."""

import pytest

from psafe.common.messages import Report
from psafe.common.packets import State
from psafe.common.peer import Received
from psafe.common.verdict import NodeView, Verdict
from psafe.common.verdict import VerdictKind as K
from psafe.common.verdict import WizardStep as S
from psafe.hub.aggregator import Aggregator
from psafe.hub.config import WizardConfig
from psafe.hub.wizard import Inspection, WizardFSM

NODES = ("A", "B", "RGB")
CID = 500
TIMEOUT = 8.0


def rep(node, cid=None, confirm=None, state=State.CLEAR, count=0):
    return Report(node, "b" + node, 1, state, state == State.CLEAR and count == 0, count, "r", 100, cid, confirm)


def answers(now, **by_node):
    """answers(t, A="empty", B="occupied") -> 현재 검사(CID)에 대한 노드별 답. 빠진 노드는 무응답."""
    return {n: Received(rep(n, CID, a), now, 0.0) for n, a in by_node.items()}


LIVE = Verdict(K.CHECKING, "no_request", tuple(NodeView(n, True, State.CLEAR, 0, "r", 100, None) for n in NODES), None, 0.0)


class W:
    """WizardFSM + 시각을 들고 다니는 작은 도우미. 기본은 대기 화면에서 start를 눌러 Q1에서 시작한다."""

    def __init__(self, standby=False, **cfg):
        self.fsm = WizardFSM(NODES, WizardConfig(enabled=True, **cfg), TIMEOUT, first_confirm_id=CID)
        self.t = 0.0
        self.v = self.tick()
        if not standby and self.fsm.current == S.STANDBY:
            assert self.press("start")

    def press(self, action, token="current"):
        tok = self.fsm.token if token == "current" else token
        ok = self.fsm.handle(action, tok, self.t)
        self.v = self.tick()
        return ok

    def tick(self, latest=None, dt=0.2):
        self.t += dt
        self.v = self.fsm.step(LIVE, latest or {}, self.t)
        return self.v

    def answer(self, **by_node):
        cid = self.fsm.confirm_id
        latest = {n: Received(rep(n, cid, a), self.t, 0.0) for n, a in by_node.items()}
        return self.tick(latest)

    @property
    def step(self):
        return self.v.wizard.step


ALL_EMPTY = {n: "empty" for n in NODES}


# ---- Inspection (검사 1회) ------------------------------------------------------

def test_inspection_waits_until_every_node_answers():
    i = Inspection(NODES, CID, 0.0, TIMEOUT)
    assert i.step(answers(1.0, A="empty", B="empty"), 1.0) is None
    assert i.step(answers(1.2, RGB="pending"), 1.2) is None
    out = i.step(answers(1.4, RGB="empty"), 1.4)
    assert (out.kind, out.reason) == (K.EMPTY, "confirmed")


def test_i3_old_confirm_and_plain_state_are_ignored():
    # 다른 confirm_id의 답, 그리고 confirm 없는 평소 상태(사람 count)는 검사 결과에 쓰지 않는다
    i = Inspection(NODES, CID, 0.0, TIMEOUT)
    old = {n: Received(rep(n, CID - 1, "occupied"), 1.0, 0.0) for n in NODES}
    assert i.step(old, 1.0) is None
    plain = {"A": Received(rep("A", None, None, State.OCCUPIED, 2), 1.1, 0.0)}
    assert i.step(plain, 1.1) is None


def test_inspection_remembers_answers_across_link_blips():
    # A가 empty라고 답한 뒤 통신이 끊겨도(최신 보고 None) 받은 답은 유지된다 (P4 대응)
    i = Inspection(NODES, CID, 0.0, TIMEOUT)
    i.step(answers(1.0, A="empty"), 1.0)
    assert i.step({"A": None}, 1.5) is None
    out = i.step(answers(2.0, B="empty", RGB="empty"), 2.0)
    assert out.kind == K.EMPTY


def test_i5_occupied_over_fault():
    i = Inspection(NODES, CID, 0.0, TIMEOUT)
    assert i.step(answers(1.0, A="fault"), 1.0) is None              # fault만으로는 확정하지 않는다
    out = i.step(answers(1.2, B="occupied"), 1.2)
    assert (out.kind, out.reason, out.occupied_nodes, out.unknown_nodes) == (K.OCCUPIED, "person_B", ("B",), ("A",))


def test_i4_missing_node_is_unknown_after_timeout():
    i = Inspection(NODES, CID, 0.0, TIMEOUT)
    assert i.step(answers(TIMEOUT, A="empty", B="empty"), TIMEOUT) is None
    out = i.step(answers(TIMEOUT + 0.1, A="empty", B="empty"), TIMEOUT + 0.1)
    assert (out.kind, out.reason, out.unknown_nodes) == (K.UNKNOWN, "confirm_timeout", ("RGB",))


def test_fault_reported_when_all_answered():
    i = Inspection(NODES, CID, 0.0, TIMEOUT)
    out = i.step(answers(1.0, A="empty", B="fault", RGB="empty"), 1.0)
    assert (out.kind, out.reason, out.unknown_nodes) == (K.UNKNOWN, "confirm_fault_B", ("B",))


def test_empty_then_occupied_takes_latest_answer():
    # 노드의 ConfirmTracker는 empty 뒤에도 사람을 보면 occupied로 바뀐다 -> 최신 답을 쓴다
    i = Inspection(NODES, CID, 0.0, TIMEOUT)
    i.step(answers(1.0, A="empty"), 1.0)
    out = i.step(answers(1.2, A="occupied"), 1.2)
    assert out.kind == K.OCCUPIED


# ---- 메인 시나리오 ---------------------------------------------------------------

def test_m1_happy_path():
    w = W(permit_hold_s=10.0)
    assert w.step == S.Q1 and w.v.kind == K.CHECKING and not w.v.safe
    assert w.fsm.confirm_id is None                                   # 검사 전에는 요청을 보내지 않는다
    assert w.press("q1_yes")
    assert w.step == S.DETECTING and w.fsm.confirm_id == CID and w.v.confirm_id == CID
    w.answer(**ALL_EMPTY)
    assert w.step == S.PASS_Q2 and w.v.kind == K.EMPTY and not w.v.safe   # 초록이지만 허가 없음
    assert w.fsm.confirm_id is None
    assert w.press("q2_yes")
    assert w.step == S.PERMIT and w.v.safe and w.v.wizard.permit
    w.tick(dt=10.0)
    assert w.step == S.STANDBY and not w.v.safe                       # 허가 시간이 끝나면 대기 화면


def test_m2_q2_no():
    w = W()
    w.press("q1_yes")
    w.answer(**ALL_EMPTY)
    w.press("q2_no")
    assert w.step == S.STANDBY and not w.v.safe


def test_m3_occupied_then_recheck_pass():
    w = W()
    w.press("q1_yes")
    w.answer(A="empty", B="occupied", RGB="empty")
    assert w.step == S.WARN_OCCUPIED and w.v.kind == K.OCCUPIED
    assert w.v.wizard.occupied_nodes == ("B",) and w.v.wizard.failures == 1
    assert w.press("recheck")
    assert w.step == S.DETECTING and w.fsm.confirm_id == CID + 1     # 재검사는 새 confirm_id
    w.answer(**ALL_EMPTY)
    assert w.step == S.PASS_Q2 and w.v.wizard.failures == 0


def test_m4_retries_exhausted():
    # 최초 포함 연속 실패 3회째에 CALL_ADMIN (= 재검사 2회 허용). 감지와 확인 불가를 합쳐 센다
    w = W(max_retries=3)
    w.press("q1_yes")
    w.answer(A="occupied")
    assert w.step == S.WARN_OCCUPIED
    w.press("recheck")
    w.tick(dt=TIMEOUT + 0.1)
    assert w.step == S.WARN_UNKNOWN and w.v.wizard.failures == 2
    w.press("recheck")
    w.answer(A="occupied")
    assert w.step == S.CALL_ADMIN and w.v.kind == K.OCCUPIED and w.v.wizard.reason == "retries_exhausted"
    assert not w.press("recheck") and not w.press("cancel")          # 관리자 리셋만 받는다 (SOS는 받기만)
    token = w.fsm.token
    assert w.press("sos") and w.step == S.CALL_ADMIN and w.fsm.token == token
    assert w.v.wizard.reason == "retries_exhausted"                  # SOS가 원래 사유를 덮지 않는다
    w.tick(dt=600.0)
    assert w.step == S.CALL_ADMIN                                    # 시간이 지나도 빨강 유지
    assert w.press("admin_reset")
    assert w.step == S.STANDBY and w.v.wizard.failures == 0


def test_m5_unknown_separate_from_occupied():
    w = W()
    w.press("q1_yes")
    w.answer(A="empty", B="fault", RGB="empty")
    assert w.step == S.WARN_UNKNOWN and w.v.kind == K.UNKNOWN
    assert w.v.reason == "confirm_fault_B" and w.v.wizard.unknown_nodes == ("B",)


def test_m6_q1_no():
    w = W()
    token = w.fsm.token
    assert w.press("q1_no")
    assert w.step == S.Q1 and w.fsm.token == token and w.fsm.confirm_id is None


def test_m7_input_timeout():
    w = W(input_timeout_s=30.0)
    w.press("q1_yes")
    w.answer(**ALL_EMPTY)
    w.tick(dt=29.0)
    assert w.step == S.PASS_Q2
    w.tick(dt=1.5)
    assert w.step == S.STANDBY


def test_m8_cancel_resets_failures():
    w = W()
    w.press("q1_yes")
    w.answer(A="occupied")
    assert w.v.wizard.failures == 1
    w.press("cancel")
    assert w.step == S.STANDBY and w.v.wizard.failures == 0


# ---- 안전 불변식 -----------------------------------------------------------------

def test_i1_green_only_after_pass():
    w = W()
    seen = []
    for action, latest in [("q1_yes", None), (None, {"A": "empty"}), (None, {"B": "empty"})]:
        if action:
            w.press(action)
        else:
            w.answer(**latest)
        seen.append((w.step, w.v.kind, w.v.safe))
    assert all(k != K.EMPTY and not safe for step, k, safe in seen if step in (S.Q1, S.DETECTING))


@pytest.mark.parametrize("action", ["q2_yes", "q1_yes", "admin_reset", "q2_no"])
def test_i2_no_bypass_from_warn(action):
    w = W()
    w.press("q1_yes")
    w.answer(A="occupied")
    assert w.step == S.WARN_OCCUPIED
    assert not w.press(action)
    assert w.step == S.WARN_OCCUPIED and not w.v.safe


def test_i3_fresh_confirm_per_detecting():
    # 이전 검사의 empty 답이 늦게 도착해도 재검사 결과로 쓰지 않는다 (E5)
    w = W()
    w.press("q1_yes")
    old_cid = w.fsm.confirm_id
    w.answer(A="occupied")
    w.press("recheck")
    late = {n: Received(rep(n, old_cid, "empty"), w.t, 0.0) for n in NODES}
    w.tick(late)
    assert w.step == S.DETECTING


def test_i6_result_latched():
    # 결과가 나온 뒤에는 노드가 끊기거나 다른 답을 보내도 화면이 바뀌지 않는다
    w = W()
    w.press("q1_yes")
    w.answer(A="occupied")
    token = w.fsm.token
    for _ in range(50):
        w.tick({n: None for n in NODES})
    w.tick({n: Received(rep(n, CID, "empty"), w.t, 0.0) for n in NODES})
    assert w.step == S.WARN_OCCUPIED and w.fsm.token == token


def test_i8_sos_never_permits():
    w = W()
    w.press("q1_yes")
    w.answer(**ALL_EMPTY)
    w.press("q2_yes")
    assert w.v.safe
    assert w.press("sos")
    assert w.step == S.CALL_ADMIN and not w.v.safe and w.v.kind == K.UNKNOWN and w.v.reason == "sos"


def test_i9_wrong_step_or_stale_token_ignored():
    w = W()
    assert not w.press("q2_yes")                                     # Q1에서 q2_yes
    stale = w.fsm.token
    w.press("q1_yes")
    w.answer(A="occupied")
    assert not w.press("recheck", token=stale)                       # 이전 화면에서 누른 버튼
    assert w.step == S.WARN_OCCUPIED
    assert not w.press("dance")                                      # 모르는 동작
    assert w.press("recheck", token=None)                            # token 없음 = 관리 도구


def test_unknown_action_does_not_raise():
    w = W()
    assert w.fsm.handle("", 0, 0.0) is False


# ---- Aggregator 요청 모드 --------------------------------------------------------

def test_aggregator_without_auto_confirm_never_issues_confirm():
    g = Aggregator(NODES, auto_confirm=False, first_confirm_id=CID)
    latest = {n: Received(rep(n), 1.0, 0.0) for n in NODES}
    v = g.step(latest, 1.0)
    assert (v.kind, v.reason, g.confirm_id) == (K.CHECKING, "no_request", None)
    latest["A"] = Received(rep("A", state=State.OCCUPIED, count=1), 1.2, 0.0)
    assert g.step(latest, 1.2).kind == K.OCCUPIED                    # 실시간 노드 상태는 그대로 보여 준다


# ---- 설정 ------------------------------------------------------------------------

def _hub(**wizard_and_cycle):
    from psafe.hub.config import parse_hub_config
    return parse_hub_config({"hub": {"nodes": [{"name": "A", "address": "a:1"}], **wizard_and_cycle}})


def test_wizard_config_parsed_and_validated():
    from psafe.common.config import ConfigError
    w = _hub(wizard={"enabled": True, "max_retries": 2}).hub.wizard
    assert (w.enabled, w.max_retries, w.input_timeout_s, w.permit_hold_s) == (True, 2, 30.0, 10.0)
    assert (w.start_screen, w.window_hint_after) == (True, 2)
    with pytest.raises(ConfigError, match="window_hint_after"):
        _hub(wizard={"window_hint_after": 0})
    with pytest.raises(ConfigError, match="start_screen"):
        _hub(wizard={"start_screen": "yes"})
    with pytest.raises(ConfigError, match="max_retries"):
        _hub(wizard={"max_retries": 0})
    with pytest.raises(ConfigError, match="permit_hold_s"):
        _hub(wizard={"permit_hold_s": 0})
    with pytest.raises(ConfigError, match="both"):
        _hub(wizard={"enabled": True}, cycle={"enabled": True})


# ---- 'empty' 신선도 (Gemini 리뷰 단위 1 #1) -------------------------------------

def _aged(node, answer, received_at, transit_s, node_age_ms=100):
    r = Report(node, "b" + node, 1, State.CLEAR, True, 0, "r", node_age_ms, CID, answer)
    return Received(r, received_at, transit_s)


def test_stale_empty_ignored_until_fresh_report():
    i = Inspection(("A",), CID, 0.0, TIMEOUT, max_evidence_age_ms=3000)
    # 노드 나이 100 ms + 왕복 4.5 s -> 4.6 s > 3 s: 통신에 묵은 답은 받지 않는다
    assert i.step({"A": _aged("A", "empty", 5.0, 4.5)}, 5.0) is None
    # 다음 보고: 노드 320 ms + 왕복 800 ms + 받은 뒤 200 ms = 1.32 s (현장 실측 수준) -> 받는다
    out = i.step({"A": _aged("A", "empty", 5.0, 0.8, 320)}, 5.2)
    assert out.kind == K.EMPTY


def test_empty_with_unknown_transit_ignored():
    i = Inspection(("A",), CID, 0.0, TIMEOUT)
    assert i.step({"A": _aged("A", "empty", 1.0, None)}, 1.0) is None   # 왕복 시간을 모르면 나이를 모른다


@pytest.mark.parametrize("answer, kind", [("occupied", K.OCCUPIED), ("fault", K.UNKNOWN)])
def test_occupied_and_fault_accepted_regardless_of_age(answer, kind):
    i = Inspection(("A",), CID, 0.0, TIMEOUT, max_evidence_age_ms=3000)
    out = i.step({"A": _aged("A", answer, 5.0, None)}, 5.0)
    assert out.kind == kind


def test_accepted_empty_not_revoked_by_age():
    # 받은 뒤에는 나이로 다시 무효로 만들지 않는다 (P4 재발 방지)
    i = Inspection(("A", "B"), CID, 0.0, TIMEOUT, max_evidence_age_ms=3000)
    i.step({"A": _aged("A", "empty", 1.0, 0.1)}, 1.0)
    out = i.step({"A": None, "B": _aged("B", "empty", 6.0, 0.1)}, 6.0)
    assert out.kind == K.EMPTY


def test_wizard_passes_evidence_age_limit_to_inspection():
    fsm = WizardFSM(("A",), WizardConfig(enabled=True), TIMEOUT, max_evidence_age_ms=500, first_confirm_id=CID)
    fsm.handle("start", fsm.token, 0.0)
    fsm.handle("q1_yes", fsm.token, 0.0)
    v = fsm.step(LIVE, {"A": _aged("A", "empty", 1.0, 0.8)}, 1.0)    # 100 + 800 > 500
    assert v.wizard.step == S.DETECTING


# ---- bool token (Gemini 리뷰 단위 1 #2) -----------------------------------------

def test_bool_token_rejected():
    w = W(standby=True)
    assert w.fsm.token == 0                                         # 시작 token
    assert not w.fsm.handle("start", False, w.t)                    # JSON false == 0 이지만 정수가 아니다
    assert w.step == S.STANDBY


# ---- 대기 화면 STANDBY (화면을 눌러 시작) -----------------------------------------

def test_standby_is_home_and_start_goes_to_q1():
    w = W(standby=True)
    assert w.step == S.STANDBY and w.v.kind == K.CHECKING and not w.v.safe
    assert w.v.wizard.actions == ("start",) and w.v.wizard.reason == "standby"
    assert w.fsm.confirm_id is None                                   # 대기 중에는 검사 요청을 보내지 않는다
    assert not w.press("q1_yes")                                      # 시작하지 않고 바로 검사할 수 없다
    assert w.step == S.STANDBY
    token = w.fsm.token
    assert w.press("start")
    assert w.step == S.Q1 and w.fsm.token == token + 1 and w.fsm.confirm_id is None
    assert not w.press("start")                                       # 이미 시작함 (연타)


def test_standby_waits_forever_without_input():
    w = W(standby=True)
    w.tick(dt=3600.0)
    assert w.step == S.STANDBY


def test_q1_input_timeout_returns_to_standby_and_q1_no_restarts_timer():
    w = W(input_timeout_s=30.0)
    w.tick(dt=20.0)
    assert w.press("q1_no")                                           # "아직 안 내렸다" = 조작 -> 30초를 다시 센다
    w.tick(dt=20.0)
    assert w.step == S.Q1
    w.tick(dt=10.5)
    assert w.step == S.STANDBY and w.fsm.confirm_id is None


def test_sos_from_standby_then_admin_reset_back_to_standby():
    w = W(standby=True)
    assert w.press("sos")
    assert w.step == S.CALL_ADMIN and w.v.reason == "sos" and not w.v.safe
    assert w.press("admin_reset")
    assert w.step == S.STANDBY


def test_start_screen_off_keeps_q1_as_home():
    w = W(standby=True, start_screen=False)
    assert w.step == S.Q1 and w.v.wizard.reason == "q1"
    assert not w.press("start")                                       # STANDBY가 없으면 start는 무의미
    w.tick(dt=3600.0)
    assert w.step == S.Q1                                             # 예전처럼 Q1에는 시간 초과가 없다
    w.press("q1_yes")
    w.answer(A="occupied")
    w.press("cancel")
    assert w.step == S.Q1


# ---- 연속 감지: 유리창 안내 (window_hint) ------------------------------------------

def test_window_hint_from_second_consecutive_detection():
    w = W(max_retries=3, window_hint_after=2)
    w.press("q1_yes")
    w.answer(A="occupied")
    assert w.step == S.WARN_OCCUPIED and w.v.wizard.failures == 1 and not w.v.wizard.window_hint
    w.press("recheck")
    w.answer(B="occupied")
    assert w.step == S.WARN_OCCUPIED and w.v.wizard.failures == 2 and w.v.wizard.window_hint
    w.press("recheck")
    w.answer(A="occupied")
    assert w.step == S.CALL_ADMIN and w.v.wizard.reason == "retries_exhausted" and not w.v.wizard.window_hint


def test_window_hint_counts_unknown_failures_too():
    # 확인 불가 1회 + 감지 1회 = 연속 실패 2회 -> 감지 화면에 유리창 안내
    w = W(window_hint_after=2)
    w.press("q1_yes")
    w.answer(A="fault", B="empty", RGB="empty")
    assert w.step == S.WARN_UNKNOWN and not w.v.wizard.window_hint      # 확인 불가 화면은 원래 유리창 안내
    w.press("recheck")
    w.answer(A="occupied")
    assert w.step == S.WARN_OCCUPIED and w.v.wizard.window_hint


def test_window_hint_cleared_after_cancel_or_pass():
    w = W(window_hint_after=1)
    w.press("q1_yes")
    w.answer(A="occupied")
    assert w.v.wizard.window_hint
    w.press("cancel")
    assert w.step == S.STANDBY and not w.v.wizard.window_hint and w.v.wizard.failures == 0


def test_window_hint_never_when_threshold_at_or_above_max_retries():
    w = W(max_retries=2, window_hint_after=2)
    w.press("q1_yes")
    w.answer(A="occupied")
    assert not w.v.wizard.window_hint
    w.press("recheck")
    w.answer(A="occupied")
    assert w.step == S.CALL_ADMIN                                     # 안내 단계 없이 바로 관리자 확인
