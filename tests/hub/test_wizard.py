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
    # Hub는 매 틱 모든 노드의 최신 보고를 넘긴다 (빠진 노드 = 무응답). A·B는 계속 empty를 보고한다
    i = Inspection(NODES, CID, 0.0, TIMEOUT)
    ab = answers(1.0, A="empty", B="empty")
    assert i.step(ab, 1.0) is None
    assert i.step({**ab, **answers(1.2, RGB="pending")}, 1.2) is None
    out = i.step({**ab, **answers(1.4, RGB="empty")}, 1.4)
    assert (out.kind, out.reason) == (K.EMPTY, "confirmed")


def test_i3_old_confirm_and_plain_state_are_ignored():
    # 다른 confirm_id의 답, 그리고 confirm 없는 평소 상태(사람 count)는 검사 결과에 쓰지 않는다
    i = Inspection(NODES, CID, 0.0, TIMEOUT)
    old = {n: Received(rep(n, CID - 1, "occupied"), 1.0, 0.0) for n in NODES}
    assert i.step(old, 1.0) is None
    plain = {"A": Received(rep("A", None, None, State.OCCUPIED, 2), 1.1, 0.0)}
    assert i.step(plain, 1.1) is None


def test_inspection_remembers_answers_across_link_blips():
    # node_timeout보다 짧은 끊김: tracker는 마지막 보고를 그대로 준다 -> 받은 empty는 유지된다 (P4 대응)
    i = Inspection(NODES, CID, 0.0, TIMEOUT)
    a = answers(1.0, A="empty")
    i.step(a, 1.0)
    assert i.step(a, 1.5) is None                                    # 새 보고 없음 (같은 보고)
    out = i.step({**a, **answers(2.0, B="empty", RGB="empty")}, 2.0)
    assert out.kind == K.EMPTY


def test_e2_silent_node_loses_empty():
    # node_timeout을 넘겨 무응답(None)이 되면 저장한 empty를 버린다: 끊긴 동안 사람이 보였을 수 있다
    i = Inspection(NODES, CID, 0.0, TIMEOUT)
    i.step(answers(1.0, A="empty"), 1.0)
    assert i.step({"A": None}, 3.6) is None
    assert i.step(answers(4.0, B="empty", RGB="empty"), 4.0) is None   # A 답이 없으므로 통과하지 않는다
    out = i.step(answers(TIMEOUT + 0.1, B="empty", RGB="empty"), TIMEOUT + 0.1)
    assert (out.kind, out.reason, out.unknown_nodes) == (K.UNKNOWN, "confirm_timeout", ("A",))


def test_e2_silent_node_can_answer_again():
    # 다시 연결되어 새 empty를 보내면 받는다 (노드는 요청을 새로 받은 뒤 프레임으로 다시 확인한다)
    i = Inspection(NODES, CID, 0.0, TIMEOUT)
    i.step(answers(1.0, A="empty"), 1.0)
    i.step({"A": None}, 3.6)
    out = i.step(answers(5.0, A="empty", B="empty", RGB="empty"), 5.0)
    assert out.kind == K.EMPTY


def test_e4_rebooted_node_loses_empty():
    # 재부팅(boot 변경) 뒤 같은 confirm_id에 pending -> 예전 empty를 쓰지 않는다 (지적 1 재현)
    i = Inspection(NODES, CID, 0.0, TIMEOUT)
    i.step(answers(1.0, A="empty"), 1.0)
    rebooted = Report("A", "bA-new", 1, State.INIT, False, 0, "r", None, CID, "pending")
    latest = {"A": Received(rebooted, 2.0, 0.0), **answers(2.0, B="empty", RGB="empty")}
    assert i.step(latest, 2.0) is None


def test_e4_rebooted_node_with_new_boot_empty_still_needs_fresh_answer():
    # 다른 boot의 empty는 새로 받은 답으로 본다 (근거 나이 검사를 다시 거친다)
    i = Inspection(("A", "B"), CID, 0.0, TIMEOUT, max_evidence_age_ms=3000)
    assert i.step({"A": _aged("A", "empty", 1.0, 0.1)}, 1.0) is None
    b = _aged("B", "empty", 2.0, 0.1)
    r = Report("A", "bA-new", 1, State.CLEAR, True, 0, "r", 100, CID, "empty")
    assert i.step({"A": Received(r, 2.0, None), "B": b}, 2.0) is None   # 새 boot + 왕복 시간 모름 -> 받지 않음
    out = i.step({"A": Received(r, 2.2, 0.1), "B": b}, 2.2)
    assert out.kind == K.EMPTY


def test_fault_not_overwritten_by_empty_after_recovery():
    # Gemini R2-2: fault를 저장한 노드가 재부팅·복구 뒤 empty를 보내도 이 검사는 확인 불가로 끝난다
    i = Inspection(("A", "B"), CID, 0.0, TIMEOUT)
    assert i.step(answers(1.0, A="fault"), 1.0) is None                     # B 답 대기
    recovered = Report("A", "bA-new", 1, State.CLEAR, True, 0, "r", 100, CID, "empty")
    latest = {"A": Received(recovered, 1.5, 0.0), **answers(1.5, B="empty")}
    out = i.step(latest, 1.5)
    assert (out.kind, out.reason) == (K.UNKNOWN, "confirm_fault_A")


def test_fault_can_still_become_occupied():
    # 막는 쪽으로는 바뀔 수 있다: fault 뒤 같은 노드가 사람을 보면 사람 감지
    i = Inspection(("A", "B"), CID, 0.0, TIMEOUT)
    i.step(answers(1.0, A="fault"), 1.0)
    out = i.step(answers(1.2, A="occupied"), 1.2)
    assert out.kind == K.OCCUPIED


def test_pending_after_empty_drops_answer():
    # C 무응답으로 노드가 요청을 버렸다가 다시 받으면 pending으로 돌아간다 -> 새 empty를 기다린다
    i = Inspection(("A", "B"), CID, 0.0, TIMEOUT)
    i.step(answers(1.0, A="empty"), 1.0)
    assert i.step(answers(1.2, A="pending", B="empty"), 1.2) is None


def test_no_new_empty_after_timeout():
    # 제한 시간을 처음 넘긴 틱에 도착한 empty로 통과하지 않는다 (지적 2-1)
    i = Inspection(NODES, CID, 0.0, TIMEOUT)
    i.step(answers(1.0, A="empty", B="empty"), 1.0)
    late = answers(TIMEOUT + 0.1, A="empty", B="empty", RGB="empty")
    out = i.step(late, TIMEOUT + 0.1)
    assert (out.kind, out.reason, out.unknown_nodes) == (K.UNKNOWN, "confirm_timeout", ("RGB",))


def test_occupied_still_accepted_after_timeout():
    # 막는 쪽 답은 마감 틱에도 받는다: 시간 초과보다 사람 감지가 정확한 안내
    i = Inspection(NODES, CID, 0.0, TIMEOUT)
    i.step(answers(1.0, A="empty", B="empty"), 1.0)
    out = i.step(answers(TIMEOUT + 0.1, A="empty", B="empty", RGB="occupied"), TIMEOUT + 0.1)
    assert (out.kind, out.occupied_nodes) == (K.OCCUPIED, ("RGB",))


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
    w = W(parking_step_s=3.0, parking_zone="A1")
    assert w.step == S.Q1 and w.v.kind == K.CHECKING and not w.v.safe
    assert w.fsm.confirm_id is None                                   # 검사 전에는 요청을 보내지 않는다
    assert w.press("q1_yes")
    assert w.step == S.DETECTING and w.fsm.confirm_id == CID and w.v.confirm_id == CID
    w.answer(**ALL_EMPTY)
    assert w.step == S.PASS_Q2 and w.v.kind == K.EMPTY and not w.v.safe   # 초록이지만 허가 없음
    assert w.fsm.confirm_id is None
    assert w.press("q2_yes")
    assert w.step == S.PERMIT and w.v.safe and w.v.wizard.permit and w.v.wizard.zone == "A1"
    token = w.fsm.token
    seen = [w.v.wizard.reason]
    for _ in range(14):                                               # 0.2 s씩: 탐색 -> 진행 -> 완료 (3 s 간격)
        w.tick(dt=0.6)
        if w.step == S.PERMIT and w.v.wizard.reason != seen[-1]:
            seen.append(w.v.wizard.reason)
    assert seen == ["parking_search", "parking_go", "parking_done"]
    assert w.step == S.PERMIT and w.fsm.token == token                # 안내만 바뀌고 단계·token은 그대로
    w.tick(dt=1.0)
    assert w.step == S.STANDBY and not w.v.safe and w.v.wizard.zone is None   # 완료 안내 3 s 뒤 대기


def test_m2_q2_no_asks_q3_then_cancel():
    w = W(notice_s=3.0)
    w.press("q1_yes")
    w.answer(**ALL_EMPTY)
    assert w.press("q2_no")
    assert w.step == S.Q3 and w.v.kind == K.CHECKING and not w.v.safe   # Q3는 초록이 아니다
    assert w.press("q3_yes")
    assert w.step == S.CANCELLED and w.v.wizard.actions == ()
    w.tick(dt=2.5)
    assert w.step == S.CANCELLED
    w.tick(dt=0.6)
    assert w.step == S.STANDBY


def test_m2b_q3_no_goes_back_to_q1_and_needs_new_inspection():
    w = W()
    w.press("q1_yes")
    w.answer(**ALL_EMPTY)
    w.press("q2_no")
    assert w.press("q3_no")
    assert w.step == S.Q1 and w.fsm.confirm_id is None                # 이전 검사 결과로 Q2에 가지 않는다
    assert not w.press("q2_yes")
    w.press("q1_yes")
    assert w.step == S.DETECTING and w.fsm.confirm_id == CID + 1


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


def test_m4_retries_exhausted_asks_sos_then_admin_wait():
    # 최초 포함 연속 실패 3회째에 CALL_ADMIN "SOS 관리자 호출하시겠습니까?". 감지와 확인 불가를 합쳐 센다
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
    assert w.v.wizard.actions == ("sos_yes", "home")
    assert not w.press("recheck") and not w.press("q1_no")           # 더는 다시 검사할 수 없다
    w.tick(dt=600.0)
    assert w.step == S.CALL_ADMIN                                    # 시간이 지나도 빨강 유지
    assert w.press("sos_yes")
    assert w.step == S.ADMIN_WAIT and w.v.kind == K.OCCUPIED and w.v.wizard.actions == ("home",)
    token = w.fsm.token
    assert w.press("sos") and w.step == S.ADMIN_WAIT and w.fsm.token == token   # 이미 대기 중: 받기만
    w.tick(dt=600.0)
    assert w.step == S.ADMIN_WAIT and not w.v.safe
    assert w.press("home")                                           # 시연용 처음으로
    assert w.step == S.STANDBY and w.v.wizard.failures == 0


def test_m4b_call_admin_no_returns_home():
    w = W(max_retries=1)
    w.press("q1_yes")
    w.answer(A="occupied")
    assert w.step == S.CALL_ADMIN
    assert w.press("home")
    assert w.step == S.STANDBY


def test_m5_unknown_separate_from_occupied():
    w = W()
    w.press("q1_yes")
    w.answer(A="empty", B="fault", RGB="empty")
    assert w.step == S.WARN_UNKNOWN and w.v.kind == K.UNKNOWN
    assert w.v.reason == "confirm_fault_B" and w.v.wizard.unknown_nodes == ("B",)


def test_m6_q1_no_goes_to_stay_then_home():
    w = W()
    assert w.press("q1_no")
    assert w.step == S.STAY and w.v.kind == K.CHECKING and w.fsm.confirm_id is None
    assert w.v.wizard.actions == ("home",) and w.fsm.nodes_active          # 노드는 깨어 있는 채로 대기
    assert not w.press("q1_yes")
    assert w.press("home")
    assert w.step == S.STANDBY and not w.fsm.nodes_active


def test_m7_input_timeout():
    w = W(input_timeout_s=30.0)
    w.press("q1_yes")
    w.answer(**ALL_EMPTY)
    w.tick(dt=29.0)
    assert w.step == S.PASS_Q2
    w.tick(dt=1.5)
    assert w.step == S.STANDBY


def test_m7_q2_yes_at_deadline_is_ignored():
    # 마감 시각에 도착한 q2_yes: Hub.tick은 입력을 step()보다 먼저 처리하지만 PERMIT으로 가지 않는다 (지적 2-2)
    w = W(input_timeout_s=30.0)
    w.press("q1_yes")
    w.answer(**ALL_EMPTY)
    token, entered = w.fsm.token, w.t
    assert not w.fsm.handle("q2_yes", token, entered + 30.0)
    assert w.fsm.current == S.STANDBY                                # 마감: 대기로 돌아감
    assert not w.fsm.step(LIVE, {}, entered + 30.0).wizard.permit


def test_m7_q2_yes_just_before_deadline_is_accepted():
    w = W(input_timeout_s=30.0)
    w.press("q1_yes")
    w.answer(**ALL_EMPTY)
    assert w.fsm.handle("q2_yes", w.fsm.token, w.t + 29.9)
    assert w.fsm.current == S.PERMIT


def test_m8_no_from_warning_goes_to_stay_and_resets_failures():
    w = W()
    w.press("q1_yes")
    w.answer(A="occupied")
    assert w.v.wizard.failures == 1 and w.v.wizard.actions == ("recheck", "q1_no")
    assert w.press("q1_no")                                          # "사람이 모두 내렸습니까?" 아니오
    assert w.step == S.STAY and w.v.wizard.failures == 0
    w.press("home")
    w.press("start")
    w.press("q1_yes")
    w.answer(A="occupied")
    assert w.v.wizard.failures == 1                                  # 새로 시작하면 1회째부터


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


@pytest.mark.parametrize("action", ["q2_yes", "q1_yes", "home", "q2_no", "q3_yes", "sos_yes", "start"])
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
    assert w.step == S.ADMIN_WAIT and not w.v.safe and w.v.kind == K.UNKNOWN and w.v.reason == "sos"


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
    assert (w.enabled, w.max_retries, w.input_timeout_s) == (True, 2, 30.0)
    assert (w.parking_step_s, w.parking_zone, w.notice_s) == (3.0, "A1", 3.0)
    assert w.start_screen is True
    with pytest.raises(ConfigError, match="window_hint_after"):     # 유리창 안내는 없앴다: 예전 설정 키는 거부
        _hub(wizard={"window_hint_after": 2})
    with pytest.raises(ConfigError, match="start_screen"):
        _hub(wizard={"start_screen": "yes"})
    with pytest.raises(ConfigError, match="max_retries"):
        _hub(wizard={"max_retries": 0})
    for k in ("parking_step_s", "notice_s", "input_timeout_s"):
        with pytest.raises(ConfigError, match=k):
            _hub(wizard={k: 0})
    with pytest.raises(ConfigError, match="parking_zone"):
        _hub(wizard={"parking_zone": ""})
    with pytest.raises(ConfigError, match="unknown keys"):
        _hub(wizard={"permit_hold_s": 10})                           # 예전 키: 조용히 무시하지 않는다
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
    # 받은 뒤에는 나이로 다시 무효로 만들지 않는다 (P4 재발 방지): 노드가 살아 있고 같은 boot로 empty를 유지하는 한
    i = Inspection(("A", "B"), CID, 0.0, TIMEOUT, max_evidence_age_ms=3000)
    i.step({"A": _aged("A", "empty", 1.0, 0.1)}, 1.0)
    out = i.step({"A": _aged("A", "empty", 6.0, 4.5), "B": _aged("B", "empty", 6.0, 0.1)}, 6.0)  # A 새 보고는 4.6 s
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


@pytest.mark.parametrize("path", [(), ("q1_no",), ("q1_yes", "pass", "q2_no")])
def test_input_timeout_returns_to_standby(path):
    # Q1 · STAY · Q3 (PASS_Q2는 M7): 아무것도 누르지 않으면 대기 화면으로
    w = W(input_timeout_s=30.0)
    for a in path:
        if a == "pass":
            w.answer(**ALL_EMPTY)
        else:
            w.press(a)
    before = w.step
    w.tick(dt=29.5)
    assert w.step == before
    w.tick(dt=0.6)
    assert w.step == S.STANDBY and w.fsm.confirm_id is None and not w.fsm.nodes_active


def test_sos_and_admin_reset():
    w = W(standby=True)
    assert not w.press("sos")                                         # 대기 화면에는 SOS 버튼이 없다
    w.press("start")
    assert w.press("sos")
    assert w.step == S.ADMIN_WAIT and w.v.reason == "sos" and not w.v.safe
    assert w.press("admin_reset", token=None)                         # 관리 도구: token 없이 어디서든 처음으로
    assert w.step == S.STANDBY
    assert not w.press("admin_reset", token=None)                     # 이미 처음


def test_start_screen_off_keeps_q1_as_home():
    w = W(standby=True, start_screen=False)
    assert w.step == S.Q1 and w.v.wizard.reason == "q1" and w.fsm.nodes_active
    assert not w.press("start")                                       # STANDBY가 없으면 start는 무의미
    w.tick(dt=3600.0)
    assert w.step == S.Q1                                             # 예전처럼 Q1에는 시간 초과가 없다
    w.press("q1_no")
    w.press("home")
    assert w.step == S.Q1


# ---- 연속 감지: 같은 경고를 반복하고 3회째 관리자 호출 (유리창 안내 단계는 없다) -------------------

def test_repeated_detection_keeps_same_warning_until_call_admin():
    w = W(max_retries=3)
    w.press("q1_yes")
    w.answer(A="occupied")
    first = w.v.wizard
    assert w.step == S.WARN_OCCUPIED and first.failures == 1
    w.press("recheck")
    w.answer(B="occupied")
    assert w.step == S.WARN_OCCUPIED and w.v.wizard.failures == 2
    assert w.v.wizard.actions == first.actions                       # 2회째도 같은 버튼 (다른 안내로 바뀌지 않음)
    w.press("recheck")
    w.answer(A="occupied")
    assert w.step == S.CALL_ADMIN and w.v.wizard.reason == "retries_exhausted"


# ---- 노드 휴면·기동 (Control.active, 프로토콜 v4) ---------------------------------

def test_nodes_sleep_only_on_standby():
    w = W(standby=True)
    assert not w.fsm.nodes_active                                     # 대기: 노드 휴면
    w.press("start")
    assert w.fsm.nodes_active                                         # 화면 터치 = 노드 기동 (Q1을 읽는 동안 준비)
    w.press("q1_yes")
    assert w.fsm.nodes_active and w.fsm.confirm_id is not None
    w.answer(**ALL_EMPTY)
    w.press("q2_yes")
    assert w.fsm.nodes_active
    w.tick(dt=10.0)
    assert w.step == S.STANDBY and not w.fsm.nodes_active


def test_every_drawn_button_is_accepted_in_its_step():
    from psafe.hub.wizard import _BUTTONS
    for step, buttons in _BUTTONS.items():
        for a in buttons:
            fsm = WizardFSM(NODES, WizardConfig(enabled=True), TIMEOUT, first_confirm_id=CID)
            fsm.current = step
            fsm._outcome = Inspection(NODES, CID, 0.0, TIMEOUT).step(answers(0.0, A="occupied"), 0.0)
            assert fsm.handle(a, fsm.token, 0.0), (step, a)


# ---- 미완료 세션 잠금 (lock_unclosed, 트랙 1: docs/V2_FINAL_DESIGN.md §4) ------------------------------

def locked_w(**cfg):
    """대기 화면에서 start를 눌러 잠긴 Q1에서 시작."""
    w = W(lock_unclosed=True, **cfg)
    assert w.fsm.locked and w.step == S.Q1
    return w


def test_lock_t1_start_locks_only_when_enabled():
    assert not W().fsm.locked                                        # 기본 꺼짐 (L3)
    assert locked_w().fsm.locked


@pytest.mark.parametrize("path", [[], ["q1_no"], ["q1_yes", "pass"], ["q1_yes", "pass", "q2_no"]])
def test_lock_t3_input_timeout_goes_to_admin_wait_not_standby(path):
    # Q1 · STAY · PASS_Q2 · Q3에서 무조작 -> 대기 화면이 아니라 관리자 확인 (확인 없이 떠난 세션)
    w = locked_w()
    for a in path:
        w.answer(**ALL_EMPTY) if a == "pass" else w.press(a)
    w.tick(dt=30.0)
    assert w.step == S.ADMIN_WAIT and w.v.wizard.reason == "unclosed_loop" and not w.v.safe
    assert w.v.wizard.actions == ("home",) and w.fsm.nodes_active and w.fsm.locked   # 처음으로(시연용)만
    w.tick(dt=3600.0)
    assert w.step == S.ADMIN_WAIT                                    # 시간이 지나도 풀리지 않는다


def test_lock_t4_stay_home_goes_back_to_q1():
    w = locked_w()
    w.press("q1_no")
    assert w.step == S.STAY and w.v.wizard.actions == ("home",)      # 버튼은 그대로 ("처음으로")
    assert w.press("home")
    assert w.step == S.Q1 and w.fsm.locked                           # 처음부터 다시 확인 (대기 화면 아님)


def test_lock_t5_call_admin_only_offers_sos_and_rejects_direct_home():
    w = locked_w(max_retries=1)
    w.press("q1_yes")
    w.answer(A="occupied")
    assert w.step == S.CALL_ADMIN and w.v.wizard.actions == ("sos_yes",)
    token = w.fsm.token
    assert not w.press("home")                                       # POST /api/wizard/home 직접 호출도 거부 (L2)
    assert w.step == S.CALL_ADMIN and w.fsm.token == token
    assert w.press("sos_yes") and w.step == S.ADMIN_WAIT


@pytest.mark.parametrize("how", ["timeout", "sos", "call_admin"])
def test_lock_t6_admin_wait_home_unlocks_to_standby(how):
    # 잠금 중에도 ADMIN_WAIT의 처음으로(시연용)는 원래대로 둔다 -> 화면에서 해제 (단위 4)
    w = locked_w(max_retries=1)
    if how == "timeout":
        w.tick(dt=30.0)
    elif how == "sos":
        w.press("q1_no")
        assert w.press("sos")
    else:
        w.press("q1_yes")
        w.answer(A="occupied")
        assert w.step == S.CALL_ADMIN and w.press("sos_yes")
    assert w.step == S.ADMIN_WAIT and w.fsm.locked and w.v.wizard.actions == ("home",)
    assert w.press("home")
    assert w.step == S.STANDBY and not w.fsm.locked and not w.fsm.nodes_active


def test_lock_sos_keeps_unclosed_reason():
    w = locked_w()
    w.tick(dt=30.0)
    assert w.v.wizard.reason == "unclosed_loop"
    assert w.press("sos")                                            # 받기만 하고 잠금 전용 사유는 그대로
    assert w.step == S.ADMIN_WAIT and w.v.wizard.reason == "unclosed_loop"


@pytest.mark.parametrize("end", ["permit", "cancel", "admin_reset", "admin_wait_home"])
def test_lock_t7_only_normal_end_or_admin_reset_unlocks(end):
    w = locked_w()
    if end == "admin_wait_home":
        w.tick(dt=30.0)
        assert w.press("home")
    elif end == "admin_reset":
        w.tick(dt=30.0)
        assert w.step == S.ADMIN_WAIT
        assert w.press("admin_reset", token=None)
    else:
        w.press("q1_yes")
        w.answer(**ALL_EMPTY)
        if end == "permit":
            w.press("q2_yes")
            w.tick(dt=9.1)                                          # 주차 안내 3단계 뒤
        else:
            w.press("q2_no")
            w.press("q3_yes")
            w.tick(dt=3.1)                                          # 취소 안내 뒤
    assert w.step == S.STANDBY and not w.fsm.locked and not w.fsm.nodes_active
    w.press("start")
    assert w.fsm.locked                                              # 다음 이용자도 다시 잠근다


def test_lock_q3_no_back_to_q1_stays_locked():
    w = locked_w()
    w.press("q1_yes")
    w.answer(**ALL_EMPTY)
    w.press("q2_no")
    w.press("q3_no")
    assert w.step == S.Q1 and w.fsm.locked
    w.tick(dt=30.0)
    assert w.step == S.ADMIN_WAIT


def test_lock_m7_q2_yes_at_deadline_locks_instead_of_permit():
    # 마감 시각에 도착한 q2_yes: handle()이 먼저 시간 초과를 적용 -> 잠겨 ADMIN_WAIT, 입력은 바뀐 token으로 무시
    w = locked_w()
    w.press("q1_yes")
    w.answer(**ALL_EMPTY)
    assert w.step == S.PASS_Q2
    token, deadline = w.fsm.token, w.fsm._entered_at + 30.0
    assert not w.fsm.handle("q2_yes", token, deadline)
    assert w.fsm.current == S.ADMIN_WAIT and w.fsm.locked
    v = w.fsm.step(LIVE, {}, deadline)
    assert v.wizard.reason == "unclosed_loop" and not v.wizard.permit


def test_lock_off_keeps_old_behavior():
    # L3: 꺼져 있으면 무조작 -> 대기, CALL_ADMIN·ADMIN_WAIT의 처음으로 -> 대기
    w = W(max_retries=1)
    w.press("q1_yes")
    w.answer(A="occupied")
    assert w.v.wizard.actions == ("sos_yes", "home") and not w.fsm.locked
    assert w.press("home") and w.step == S.STANDBY


def test_lock_property_no_path_to_standby_while_locked():
    """L1: 잠금 중에는 admin_reset을 빼고 어떤 버튼·어떤 순서·어떤 시간 경과로도 대기 화면에 바로 갈 수 없다.
    대기 화면에 도착했다면 직전 단계는 주차 안내(PERMIT)·취소 안내(CANCELLED)(정상 종료)이거나
    관리자 확인 화면(ADMIN_WAIT)의 처음으로여야 한다. 잠긴 CALL_ADMIN은 ADMIN_WAIT로만."""
    import random
    from psafe.hub.wizard import WizardAction
    actions = [a.value for a in WizardAction if a != WizardAction.ADMIN_RESET] + ["bogus"]
    rng = random.Random(20261203)
    seen_steps, normal_ends = set(), 0
    for _ in range(300):
        w = locked_w(max_retries=rng.choice([1, 2, 3]))
        for _ in range(60):
            before, was_locked = w.step, w.fsm.locked
            r = rng.random()
            if r < 0.5:
                tok = rng.choice(["current", "current", "current", None, w.fsm.token - 1])
                drawn = list(w.v.wizard.actions)                     # 대개 화면 버튼, 가끔 아무 요청 (직접 POST)
                w.press(rng.choice(drawn) if drawn and rng.random() < 0.7 else rng.choice(actions), token=tok)
            elif r < 0.8 and w.fsm.confirm_id is None:
                w.tick()                                             # 검사 중이 아니면 노드 답이 없다
            elif r < 0.65:
                w.answer(**ALL_EMPTY)
            elif r < 0.72:
                w.answer(A="occupied")
            elif r < 0.8:
                w.answer(A="fault", B="empty", RGB="empty")           # 확인 불가 -> WARN_UNKNOWN
            else:
                w.tick(dt=rng.choice([0.2, 1.0, 3.1, 9.5, 29.9, 30.0, 600.0]))
            seen_steps.add(w.step)
            if was_locked and before == S.ADMIN_WAIT:
                assert w.step in (S.ADMIN_WAIT, S.STANDBY), w.step   # admin_reset은 이 시험에서 보내지 않는다
            if was_locked and before == S.CALL_ADMIN:
                assert w.step in (S.CALL_ADMIN, S.ADMIN_WAIT), w.step
            assert w.v.wizard.permit == (w.step == S.PERMIT)          # I1 유지
            if w.fsm.locked and w.step == S.ADMIN_WAIT:               # L2를 매 입력마다
                assert w.v.wizard.actions == ("home",)
            if w.fsm.locked and w.step == S.CALL_ADMIN:
                assert w.v.wizard.actions == ("sos_yes",)
            if was_locked and w.step == S.STANDBY:
                assert before in (S.PERMIT, S.CANCELLED, S.ADMIN_WAIT), (before, w.step)
                normal_ends += before != S.ADMIN_WAIT
                assert not w.fsm.locked
                w.press("start")
    assert normal_ends > 0                                           # 정상 종료 경로도 실제로 지나갔다
    assert {S.ADMIN_WAIT, S.CALL_ADMIN, S.STAY, S.PASS_Q2, S.Q3, S.PERMIT, S.CANCELLED,
            S.WARN_OCCUPIED, S.WARN_UNKNOWN} <= seen_steps


def test_lock_every_drawn_button_is_accepted():
    # 잠금 중 화면에 그리는 버튼은 모두 받아들인다 (그린 버튼이 거부되는 화면이 없게)
    from psafe.hub.wizard import _BUTTONS
    for step in _BUTTONS:
        fsm = WizardFSM(NODES, WizardConfig(enabled=True, lock_unclosed=True), TIMEOUT, first_confirm_id=CID)
        fsm.current, fsm.locked = step, True
        fsm._outcome = Inspection(NODES, CID, 0.0, TIMEOUT).step(answers(0.0, A="occupied"), 0.0)
        for a in fsm._buttons(step):
            f2 = WizardFSM(NODES, WizardConfig(enabled=True, lock_unclosed=True), TIMEOUT, first_confirm_id=CID)
            f2.current, f2.locked, f2._outcome = step, True, fsm._outcome
            assert f2.handle(a, f2.token, 0.0), (step, a)


def test_lock_config_validated():
    from psafe.common.config import ConfigError
    assert _hub(wizard={"enabled": True, "lock_unclosed": True}).hub.wizard.lock_unclosed is True
    assert _hub(wizard={"enabled": True}).hub.wizard.lock_unclosed is False
    with pytest.raises(ConfigError, match="lock_unclosed"):
        _hub(wizard={"lock_unclosed": "yes"})
    with pytest.raises(ConfigError, match="start_screen"):
        _hub(wizard={"lock_unclosed": True, "start_screen": False})
    with pytest.raises(ValueError, match="start_screen"):            # 설정 파일을 거치지 않고 직접 만들 때도
        WizardFSM(NODES, WizardConfig(enabled=True, lock_unclosed=True, start_screen=False), TIMEOUT)


# ---- 화면 안내용: 잠금 여부 · 무조작 시간 초과까지 남은 시간 (WizardInfo.locked / expires_in) -------------

def test_info_reports_locked_and_time_left():
    w = locked_w(input_timeout_s=30.0)
    info = w.v.wizard
    assert info.locked is True and 29.0 < info.expires_in <= 30.0             # Q1: 들어온 시각부터 센다
    for _ in range(50):                                                       # 10초 지남
        w.tick()
    assert w.v.wizard.expires_in == pytest.approx(30.0 - 10.2, abs=0.3)
    w.press("q1_no")
    assert w.step == S.STAY and w.v.wizard.expires_in > 29.0                  # 단계가 바뀌면 다시 30초
    w.press("home")                                                           # 잠금 중 STAY 처음으로 -> Q1
    assert w.step == S.Q1 and w.v.wizard.locked


def test_info_time_left_only_on_timeout_steps_and_lock_flag_follows_fsm():
    w = locked_w()
    w.press("q1_yes")
    assert w.step == S.DETECTING and w.v.wizard.expires_in is None            # 검사 중에는 시간 초과 없음
    w.answer(A="occupied")
    assert w.step == S.WARN_OCCUPIED and w.v.wizard.expires_in is None
    plain = W()
    assert plain.v.wizard.locked is False and plain.v.wizard.expires_in is not None
    standby = W(standby=True)
    assert standby.v.wizard.expires_in is None                                # 대기 화면에는 시간 초과 없음
    for _ in range(200):                                                      # 잠금 중 무조작 40초 -> ADMIN_WAIT
        w.tick()
    w2 = locked_w()
    for _ in range(160):
        w2.tick()
    assert w2.step == S.ADMIN_WAIT and w2.v.wizard.reason == "unclosed_loop"
    assert w2.v.wizard.locked and w2.v.wizard.expires_in is None
    w2.press("home")                                                          # 관리자 확인의 처음으로 -> 잠금 해제
    assert w2.step == S.STANDBY and not w2.v.wizard.locked
