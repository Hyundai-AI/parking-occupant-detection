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
from psafe.hub.wizard import EVIDENCE_STEPS, LIGHT_ON, Inspection, WizardFSM, valid_plate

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
    """WizardFSM + 시각을 들고 다니는 작은 도우미. 기본은 대기 화면에서 터치 1(start)을 눌러 인사 화면(STANDBY, reason welcome)에서 시작한다."""

    def __init__(self, standby=False, **cfg):
        self.fsm = WizardFSM(NODES, WizardConfig(enabled=True, **{"light_settle_s": 0.0, **cfg}),
                             TIMEOUT, first_confirm_id=CID)   # 조명 안정 대기는 따로 시험한다 (test_light_settle_*)
        self.t = 0.0
        self.v = self.tick()
        if not standby:
            assert self.press("start")

    def press(self, action, token="current", plate=None):
        tok = self.fsm.token if token == "current" else token
        ok = self.fsm.handle(action, tok, self.t, plate)
        self.v = self.tick()
        return ok

    def wait(self, seconds, **by_node):
        """seconds 동안 0.2초마다 틱. by_node를 주면 매 틱 현재 분석 번호에 그 답을 보낸다."""
        for _ in range(round(seconds / 0.2)):
            if by_node and self.fsm.confirm_id is not None:
                self.answer(**by_node)
            else:
                self.tick()
        return self.v

    def analyze(self, action="analyze", **by_node):
        """분석 시작 버튼을 누르고, 분석이 끝날 때까지(최대 4초) 모든 노드가 같은 답을 보낸다."""
        assert self.press(action)
        assert self.step == S.ANALYZING
        for _ in range(20):
            if self.step != S.ANALYZING:
                break
            self.answer(**by_node)
        return self.v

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
    assert i.step(answers(4.0, B="empty", RGB="empty"), 4.0) is None   # A가 사람을 볼 수도 있으니 제한 시간까지 기다린다
    out = i.step(answers(TIMEOUT + 0.1, B="empty", RGB="empty"), TIMEOUT + 0.1)
    # 끊긴 A의 예전 empty는 쓰지 않는다: B·RGB가 정상이어도 A를 확인하지 못했으니 확인 불가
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
    # Gemini R2-2: fault를 저장한 노드가 재부팅·복구 뒤 empty를 보내도 그 노드는 fault로 남는다
    recovered = Report("A", "bA-new", 1, State.CLEAR, True, 0, "r", 100, CID, "empty")
    i = Inspection(("A", "B"), CID, 0.0, TIMEOUT)
    assert i.step(answers(1.0, A="fault"), 1.0) is None                     # B 답 대기
    out = i.step({"A": Received(recovered, 1.5, 0.0), **answers(1.5, B="empty")}, 1.5)
    assert (out.kind, out.reason) == (K.UNKNOWN, "confirm_fault_A")        # B가 정상이어도 A가 fault면 확인 불가
    i = Inspection(("A", "B"), CID, 0.0, TIMEOUT)
    assert i.step(answers(1.0, A="fault"), 1.0) is None
    out = i.step({"A": Received(recovered, 1.5, 0.0), **answers(1.5, B="fault")}, 1.5)
    assert (out.kind, out.reason) == (K.UNKNOWN, "confirm_fault_A")        # 정상인 카메라가 없어도 확인 불가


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
    assert (out.kind, out.reason, out.unknown_nodes) == (K.UNKNOWN, "confirm_timeout", ("RGB",))  # 늦은 RGB 답은 안 씀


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


def test_all_nodes_silent_is_unknown_after_timeout():
    i = Inspection(NODES, CID, 0.0, TIMEOUT)
    assert i.step(answers(TIMEOUT, ), TIMEOUT) is None
    out = i.step(answers(TIMEOUT + 0.1), TIMEOUT + 0.1)
    assert (out.kind, out.reason, out.unknown_nodes) == (K.UNKNOWN, "confirm_timeout", NODES)


def test_fault_reported_when_all_answered():
    i = Inspection(NODES, CID, 0.0, TIMEOUT)
    out = i.step(answers(1.0, A="empty", B="fault", RGB="empty"), 1.0)
    assert (out.kind, out.reason, out.unknown_nodes) == (K.UNKNOWN, "confirm_fault_B", ("B",))   # 나머지가 empty여도


def test_all_faults_or_fault_and_silent_is_unknown():
    i = Inspection(NODES, CID, 0.0, TIMEOUT)
    out = i.step(answers(1.0, A="fault", B="fault", RGB="fault"), 1.0)
    assert (out.kind, out.reason, out.unknown_nodes) == (K.UNKNOWN, "confirm_fault_A", NODES)
    i = Inspection(NODES, CID, 0.0, TIMEOUT)
    assert i.step(answers(1.0, A="fault"), 1.0) is None
    out = i.step(answers(TIMEOUT + 0.1, A="fault"), TIMEOUT + 0.1)
    assert (out.kind, out.reason) == (K.UNKNOWN, "confirm_fault_A")


def test_fault_still_waits_for_silent_node_that_may_see_person():
    # 오류 카메라가 있어도 아직 답하지 않은 카메라는 제한 시간까지 기다린다: 늦게라도 사람을 보면 확인 불가보다 사람 감지
    i = Inspection(NODES, CID, 0.0, TIMEOUT)
    assert i.step(answers(1.0, A="empty", B="fault"), 1.0) is None
    out = i.step(answers(5.0, A="empty", B="fault", RGB="occupied"), 5.0)
    assert (out.kind, out.reason, out.occupied_nodes) == (K.OCCUPIED, "person_RGB", ("RGB",))


def test_empty_then_occupied_takes_latest_answer():
    # 노드의 ConfirmTracker는 empty 뒤에도 사람을 보면 occupied로 바뀐다 -> 최신 답을 쓴다
    i = Inspection(NODES, CID, 0.0, TIMEOUT)
    i.step(answers(1.0, A="empty"), 1.0)
    out = i.step(answers(1.2, A="occupied"), 1.2)
    assert out.kind == K.OCCUPIED


# ---- 메인 시나리오 (docs/SCENARIOS.md §1, 2026-12-04 흐름) ---------------------------------

def test_m1_happy_path_standby_welcome_analyze_safe_inbound():
    w = W(standby=True)
    assert (w.step, w.fsm.nodes_active, w.fsm.light_on) == (S.STANDBY, False, False)
    assert w.v.wizard.actions == ("start",)
    assert w.press("start")
    assert (w.step, w.v.wizard.reason, w.fsm.nodes_active, w.fsm.light_on) == (S.STANDBY, "welcome", True, False)   # 노드는 터치 1에 깨어난다
    assert not w.press("start")                                     # 인사 화면에서 다시 start는 받지 않는다
    assert w.v.wizard.actions == ("analyze",) and w.fsm.confirm_id is None             # 아직 분석 요청 없음
    assert w.press("analyze")
    assert (w.step, w.fsm.light_on, w.fsm.confirm_id) == (S.ANALYZING, True, CID)
    w.wait(2.6, **ALL_EMPTY)
    assert w.step == S.ANALYZING                                     # 모두 empty여도 3초가 지나야 통과
    w.wait(0.6, **ALL_EMPTY)
    assert (w.step, w.v.kind, w.fsm.light_on) == (S.SAFE, K.EMPTY, False)
    assert not w.v.wizard.permit and not w.v.safe                    # SAFE는 허가가 아니다
    w.wait(10.0)
    assert w.step == S.SAFE                                          # 저절로 번호 입력으로 넘어가지 않는다 (2026-12-08)
    assert w.press("proceed")                                        # [차량 번호 입력]
    assert (w.step, w.v.wizard.reason, w.v.wizard.actions) == (S.INBOUND, "plate_input", ("inbound",))
    assert not w.v.safe
    assert not w.press("inbound", plate="12가34")                    # 형식이 틀린 번호는 받지 않는다
    assert not w.press("inbound")                                    # 번호 없음
    assert w.press("inbound", plate="12가3456")
    assert (w.step, w.v.wizard.reason, w.v.wizard.plate) == (S.INBOUND, "inbound_go", "12가3456")
    assert w.v.wizard.permit and w.v.safe and w.v.wizard.actions == ()    # I1: 번호 입력을 마친 뒤에만 허가
    assert not w.press("inbound", plate="34나5678")                  # 입고 진행 중에는 다시 받지 않는다
    w.wait(3.0)
    assert (w.step, w.v.wizard.plate, w.fsm.nodes_active) == (S.STANDBY, None, False)


def test_analysis_detects_person_anytime_within_three_seconds():
    w = W()
    w.press("analyze")
    w.wait(2.0, **ALL_EMPTY)
    w.answer(A="empty", B="occupied", RGB="empty")                   # 2초째에 B가 사람을 봄 (node: empty -> occupied)
    assert w.step == S.ANALYZING                                     # 3초를 다 채운 뒤에 알린다 (2026-12-05)
    w.wait(1.0, A="empty", B="occupied", RGB="empty")
    assert (w.step, w.v.wizard.reason, w.v.wizard.occupied_nodes) == (S.WARNING, "person_B", ("B",))


def test_analysis_runs_full_three_seconds_even_after_early_detection():
    # 2026-12-05 팀 결정: 사람을 처음 봐도 바로 결과를 내지 않고 analysis_s(3초)를 다 돌린 뒤 결과를 낸다.
    # 판정은 그대로: 3초 안에 한 번이라도 사람을 봤으면 감지. 그 사이 사람을 본 카메라는 모두 결과에 들어간다
    w = W()
    start = w.t                                                      # 분석 시작 시각 (조명 안정 대기 0)
    w.press("analyze")
    w.answer(A="empty", B="empty", RGB="occupied")                   # 0.2초째 RGB가 사람을 봄
    assert w.step == S.ANALYZING and w.v.kind == K.CHECKING          # 아직 결과 없음 (화면은 분석중)
    w.wait(1.4, A="empty", B="empty", RGB="occupied")
    w.answer(A="occupied", B="empty", RGB="occupied")                # 1.8초째 A도 봄
    assert w.step == S.ANALYZING
    while w.step == S.ANALYZING:
        w.answer(A="occupied", B="empty", RGB="occupied")
    assert w.t - start >= 3.0 - 1e-9
    assert (w.step, w.v.wizard.reason, w.v.wizard.occupied_nodes) == (S.WARNING, "person_A", ("A", "RGB"))


def test_inspection_keeps_occupied_until_window_ends():
    # 결과를 3초 뒤에 내므로, 사람을 본 뒤 그 노드가 다른 답을 보내도 감지를 잃지 않는다
    i = Inspection(NODES, CID, 0.0, TIMEOUT, window_s=3.0)
    assert i.step(answers(0.6, A="empty", B="occupied", RGB="empty"), 0.6) is None
    assert i.step(answers(1.2, A="empty", B="empty", RGB="empty"), 1.2) is None
    assert i.step(answers(2.0, A="empty", B="fault", RGB="empty"), 2.0) is None
    out = i.step(answers(3.0, A="empty", B="empty", RGB="empty"), 3.0)
    assert (out.kind, out.reason, out.occupied_nodes) == (K.OCCUPIED, "person_B", ("B",))


def test_analysis_fault_also_waits_full_three_seconds():
    w = W()
    start = w.t                                                      # 분석 시작 시각 (조명 안정 대기 0)
    w.press("analyze")
    w.answer(A="fault", B="fault", RGB="fault")
    assert w.step == S.ANALYZING                                     # 확인 불가도 3초 뒤에
    while w.step == S.ANALYZING:
        w.answer(A="fault", B="fault", RGB="fault")
    assert w.t - start >= 3.0 - 1e-9 and w.step == S.WARNING             # 확인 불가는 경고 (차단)


def test_m3_warning_exited_then_pass():
    # 경고 화면 하나에서 [하차했습니다]를 받는다 (예전 하차 확인 질문 Q1을 합침, 2026-12-08)
    w = W()
    w.analyze(A="occupied", B="empty", RGB="empty")
    assert (w.step, w.v.wizard.failures, w.fsm.light_on) == (S.WARNING, 1, False)   # 결과가 나오면 조명 끔 (12/07)
    assert w.v.wizard.actions == ("exited",) and w.fsm.evidence_id == CID         # 감지 사진 (배너) + 버튼 바로
    w.wait(10.0)
    assert (w.step, w.v.kind, w.v.reason, w.v.wizard.reason) == (S.WARNING, K.OCCUPIED, "person_A", "person_A")
    assert w.v.wizard.actions == ("exited",) and w.fsm.evidence_id == CID         # 저절로 넘어가지 않는다
    w.analyze("exited", **ALL_EMPTY)
    assert (w.step, w.v.wizard.failures) == (S.SAFE, 0)
    assert w.fsm.evidence_id is None


def test_m4_second_detection_calls_admin_demo_then_back_to_standby():
    w = W()
    w.analyze(A="empty", B="occupied", RGB="empty")
    w.wait(3.0)
    first = w.fsm.token
    w.analyze("exited", A="empty", B="occupied", RGB="empty")
    assert (w.step, w.v.wizard.reason, w.v.wizard.failures) == (S.ALERT, "retries_exhausted", 2)
    assert w.fsm.token > first and not w.fsm.light_on and w.fsm.evidence_id == CID + 1   # 2차 분석의 사진, 조명 끔
    assert not w.v.safe and w.v.wizard.actions == ()
    w.wait(5.2)
    assert (w.step, w.fsm.light_on, w.fsm.evidence_id) == (S.MANAGER, False, None)   # 호출 완료: 조명 끔, 사진 없음
    w.wait(5.2)
    assert (w.step, w.fsm.evidence_id, w.fsm.nodes_active) == (S.STANDBY, None, False)


def test_one_camera_fault_others_empty_is_warning_not_safe():
    # 미검출은 모든 카메라의 정상 결과가 있을 때만 (1204 최종 state). 고장 난 카메라만 사람을 볼 수 있는 자리였을 수 있다
    # (v1.0-demo는 오류 카메라를 빼고 SAFE였다: confirmed_without_A)
    w = W()
    w.analyze(A="fault", B="empty", RGB="empty")
    assert (w.step, w.v.wizard.reason, w.v.kind) == (S.WARNING, "confirm_fault_A", K.UNKNOWN)
    assert w.v.wizard.unknown_nodes == ("A",) and w.v.wizard.occupied_nodes == ()
    assert w.fsm.evidence_id is None                                 # 사람을 본 것이 아니므로 감지 사진 없음
    assert w.v.wizard.actions == ("exited",) and not w.v.safe
    w = W()
    w.analyze(A="empty", B="fault", RGB="fault")                     # 한 대만 정상이어도
    assert (w.step, w.v.wizard.reason) == (S.WARNING, "confirm_fault_B")
    w = W()
    w.analyze(A="fault", B="occupied", RGB="empty")                  # 사람이 보이면 그대로 감지
    assert w.step == S.WARNING


def test_warning_has_no_first_screen_button():
    # '첫 화면으로' 버튼은 없앴다 (2026-12-08): 경고 화면에서 대기로 가는 길은 관리 도구(admin_reset)뿐 (무조작 시간 초과도 없음, 2026-12-09)
    w = W()
    w.analyze(A="occupied", B="empty", RGB="empty")
    assert w.step == S.WARNING
    assert not w.press("home")
    assert w.step == S.WARNING


@pytest.mark.parametrize("where", ["welcome", "safe"])
def test_m7_input_timeout_returns_to_standby(where):
    w = W()
    if where == "safe":
        w.analyze(**ALL_EMPTY)
    step = w.step
    w.wait(29.6)
    assert w.step == step
    w.wait(0.6)
    assert w.step == S.STANDBY                                       # 관리자 대기로 가지 않는다


def test_warning_never_times_out_to_standby():
    # 사람이 감지된 경고 화면은 아무도 누르지 않아도 대기로 돌아가지 않는다 (2026-12-09)
    w = W()
    w.analyze(A="occupied", B="empty", RGB="empty")
    assert w.step == S.WARNING
    token = w.fsm.token
    w.wait(600.0)                                                    # 10분 무조작
    assert w.step == S.WARNING and w.fsm.token == token and not w.v.safe


@pytest.mark.parametrize("how", ["exited", "sos", "admin_reset"])
def test_warning_leaves_only_by_input(how):
    w = W()
    w.analyze(A="occupied", B="empty", RGB="empty")
    w.wait(120.0)
    assert w.step == S.WARNING
    assert w.press(how)
    assert w.step == {"exited": S.ANALYZING, "sos": S.ALERT, "admin_reset": S.STANDBY}[how]


def test_inbound_timeout_returns_to_standby_without_permit():
    w = W()
    w.analyze(**ALL_EMPTY)
    assert w.press("proceed")
    assert w.step == S.INBOUND
    w.wait(59.6)
    assert w.step == S.INBOUND and not w.v.safe
    w.wait(0.6)
    assert w.step == S.STANDBY and not w.v.safe


def test_m7_input_at_deadline_is_ignored():
    # 마감 시각에 도착한 입력은 대기 복귀가 먼저 적용되어 바뀐 token 때문에 무시된다
    w = W()
    tok = w.fsm.token
    w.t = 30.0 + 0.2
    assert not w.fsm.handle("analyze", tok, w.t)
    assert w.fsm.current == S.STANDBY


def test_standby_waits_forever_without_input():
    w = W(standby=True)
    w.wait(120.0)
    assert w.step == S.STANDBY


# ---- SOS · 관리자 초기화 ---------------------------------------------------------

GREETING = "greeting"                                               # STANDBY 안의 인사 화면 (터치 1 뒤)


def _to(step):
    w = W(standby=True)
    if step == S.STANDBY:
        return w
    w.press("start")
    if step == GREETING:
        return w
    if step == S.ANALYZING:
        w.press("analyze")
        return w
    if step in (S.SAFE, S.INBOUND):
        w.analyze(**ALL_EMPTY)
        if step == S.INBOUND:
            w.press("proceed")
        return w
    w.analyze(A="occupied", B="empty", RGB="empty")
    if step in (S.ALERT, S.MANAGER):
        w.analyze("exited", A="occupied", B="empty", RGB="empty")
    if step == S.MANAGER:
        w.wait(5.2)
    assert w.step == step
    return w


@pytest.mark.parametrize("step", [GREETING, *S])
def test_i8_sos_goes_to_alert_from_every_step_and_never_permits(step):
    w = _to(step)
    assert w.fsm.handle("sos", None, w.t)
    w.tick()
    expected = step if step in (S.ALERT, S.MANAGER) else S.ALERT       # 이미 호출 중이면 그대로
    assert w.step == expected and not w.v.safe and not w.v.wizard.permit
    if expected == S.ALERT and step not in (S.ALERT,):
        assert w.v.wizard.reason == "sos"


def test_sos_works_on_standby_logo_and_keeps_detection_photo():
    # '관리자 호출' 버튼은 어느 화면에서든 보이고 바로 동작한다 (2026-12-08: 대기 로고 화면 포함)
    w = W(standby=True)
    assert w.fsm.handle("sos", None, w.t)
    w.tick()
    assert (w.step, w.v.wizard.reason, w.v.safe) == (S.ALERT, "sos", False)
    w = _to(S.WARNING)
    w.fsm.handle("sos", None, w.t)
    w.tick()
    assert (w.step, w.v.kind, w.fsm.evidence_id) == (S.ALERT, K.OCCUPIED, CID)   # 감지 뒤 SOS: 사진 유지


def test_sos_during_inbound_cancels_permit():
    w = _to(S.INBOUND)
    w.press("inbound", plate="12가3456")
    assert w.v.safe
    w.fsm.handle("sos", None, w.t)
    w.tick()
    assert w.step == S.ALERT and not w.v.safe


@pytest.mark.parametrize("step", [GREETING, *[s for s in S if s != S.STANDBY]])
def test_admin_reset_from_anywhere(step):
    w = _to(step)
    assert w.fsm.handle("admin_reset", None, w.t)
    w.tick()
    assert (w.step, w.v.wizard.failures, w.fsm.light_on) == (S.STANDBY, 0, False)
    assert not w.fsm.handle("admin_reset", None, w.t)                 # 이미 처음이면 False


# ---- 안전 불변식 -----------------------------------------------------------------

@pytest.mark.parametrize("step", [GREETING, *S])
def test_i1_permit_only_after_plate(step):
    w = _to(step)
    assert not w.v.wizard.permit and not w.v.safe
    green = step in (S.SAFE, S.INBOUND)
    assert (w.v.kind == K.EMPTY) == green


@pytest.mark.parametrize("step", [S.WARNING, S.ALERT, S.MANAGER])
@pytest.mark.parametrize("action", ["start", "analyze", "inbound", "proceed", "home"])
def test_i2_no_bypass_from_warning_steps(step, action):
    w = _to(step)
    assert not w.press(action, plate="12가3456")
    assert w.step == step and not w.v.safe


def test_i3_fresh_confirm_per_analysis():
    w = W()
    w.analyze(A="occupied", B="empty", RGB="empty")
    w.wait(3.0)
    w.press("exited")
    assert w.fsm.confirm_id == CID + 1
    w.tick({n: Received(rep(n, CID, "empty"), w.t, 0.0) for n in NODES})   # 이전 번호의 답은 쓰지 않는다
    w.wait(3.4)
    assert w.step == S.ANALYZING


def test_i6_result_latched_after_warning():
    w = W()
    w.analyze(A="occupied", B="empty", RGB="empty")
    w.tick({n: Received(rep(n, CID, "empty"), w.t, 0.0) for n in NODES})   # 결과가 난 뒤 empty가 와도
    assert (w.step, w.v.kind) == (S.WARNING, K.OCCUPIED)


def test_i9_wrong_step_or_stale_token_ignored():
    w = W()
    old = w.fsm.token
    assert w.press("analyze")
    assert not w.press("analyze", token=old)                         # 늦게 온 두 번째 터치 (같은 token)
    assert not w.press("exited")                                     # 지금 단계에 없는 버튼
    assert w.step == S.ANALYZING


def test_unknown_action_does_not_raise():
    w = W()
    assert not w.press("q1_yes")                                     # 예전 흐름의 동작은 이제 없다
    assert not w.press("nope")


def test_bool_token_rejected():
    w = W(standby=True)
    assert w.fsm.token == 0                                         # 시작 token
    assert not w.fsm.handle("start", False, w.t)                    # JSON false == 0 이지만 정수가 아니다
    assert w.step == S.STANDBY


@pytest.mark.parametrize("step", list(S))
def test_nodes_light_and_photos_follow_step(step):
    w = _to(step)
    assert w.fsm.nodes_active == (step != S.STANDBY)
    assert w.fsm.light_on == (step in LIGHT_ON)
    occupied = step in (S.WARNING, S.ALERT)                        # 호출 완료(MANAGER)는 사진 없음
    assert (w.fsm.evidence_id is not None) == (occupied or step == S.ANALYZING)
    assert set(EVIDENCE_STEPS) == {S.WARNING, S.ALERT}                         # 호출 완료에는 사진 없음


@pytest.mark.parametrize("step", list(S))
def test_every_drawn_button_is_accepted_in_its_step(step):
    for action in _to(step).v.wizard.actions:
        w = _to(step)
        assert w.press(action, plate="12가3456"), (step, action)


@pytest.mark.parametrize("plate, ok", [
    ("12가3456", True), ("123가4567", True), ("12하3456", True),
    ("1가3456", False), ("1234가5678", False), ("12가345", False), ("12a3456", False), ("12가 3456", False),
    ("", False), (None, False), (123, False),
])
def test_plate_format(plate, ok):
    assert valid_plate(plate) is ok


# ---- Aggregator 요청 모드 --------------------------------------------------------

def test_aggregator_without_auto_confirm_never_issues_confirm():
    g = Aggregator(NODES, auto_confirm=False, first_confirm_id=CID)
    latest = {n: Received(rep(n), 1.0, 0.0) for n in NODES}
    v = g.step(latest, 1.0)
    assert (v.kind, v.reason, g.confirm_id) == (K.CHECKING, "no_request", None)
    latest["A"] = Received(rep("A", state=State.OCCUPIED, count=1), 1.2, 0.0)
    assert g.step(latest, 1.2).kind == K.OCCUPIED                    # 실시간 노드 상태는 그대로 보여 준다


# ---- 설정 ------------------------------------------------------------------------

def _hub(confirm_timeout_s=8.0, **wizard_and_cycle):
    from psafe.hub.config import parse_hub_config
    return parse_hub_config({"hub": {"nodes": [{"name": "A", "address": "a:1"}], "confirm_timeout_s": confirm_timeout_s,
                                     **wizard_and_cycle}})


def test_wizard_config_parsed_and_validated():
    from psafe.common.config import ConfigError
    w = _hub(wizard={"enabled": True}).hub.wizard
    assert (w.enabled, w.max_retries, w.analysis_s, w.input_timeout_s) == (True, 2, 3.0, 30.0)
    assert (w.inbound_timeout_s, w.notice_s, w.alert_s, w.manager_s) == (60.0, 3.0, 5.0, 5.0)
    assert w.light_settle_s == 0.5
    for bad in (-0.1, 11, True, "x"):
        with pytest.raises(ConfigError, match="light_settle_s"):
            _hub(wizard={"enabled": True, "light_settle_s": bad})
    assert _hub(wizard={"enabled": True, "light_settle_s": 0}).hub.wizard.light_settle_s == 0
    with pytest.raises(ConfigError, match="max_retries"):
        _hub(wizard={"max_retries": 0})
    for k in ("analysis_s", "input_timeout_s", "inbound_timeout_s", "notice_s", "alert_s", "manager_s"):
        with pytest.raises(ConfigError, match=k):
            _hub(wizard={k: 0})
    for old in ("lock_unclosed", "start_screen", "parking_zone", "parking_step_s", "permit_hold_s"):
        with pytest.raises(ConfigError, match="unknown keys"):      # 예전 흐름의 키: 조용히 무시하지 않는다
            _hub(wizard={old: 1})
    with pytest.raises(ConfigError, match="confirm_timeout_s"):     # 3초 분석보다 판정 대기가 길어야 한다
        _hub(confirm_timeout_s=2.0, wizard={"enabled": True})
    with pytest.raises(ConfigError, match="both"):
        _hub(wizard={"enabled": True}, cycle={"enabled": True})


def test_field_config_uses_new_flow():
    import yaml
    w = yaml.safe_load(open("config/field/hub_c.yaml", encoding="utf-8"))["hub"]["wizard"]
    assert (w["max_retries"], w["analysis_s"]) == (2, 3.0)
    assert not {"lock_unclosed", "start_screen", "parking_zone", "parking_step_s"} & set(w)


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
    fsm = WizardFSM(("A",), WizardConfig(enabled=True, analysis_s=0.5, light_settle_s=0.0), TIMEOUT, max_evidence_age_ms=500,
                    first_confirm_id=CID)
    fsm.handle("start", fsm.token, 0.0)
    fsm.handle("analyze", fsm.token, 0.0)
    v = fsm.step(LIVE, {"A": _aged("A", "empty", 1.0, 0.8)}, 1.0)    # 100 + 800 > 500
    assert v.wizard.step == S.ANALYZING




def test_light_settle_delays_inspection_start():
    # 조명(ESP32)을 켠 뒤 light_settle_s 동안은 confirm_id를 보내지 않는다. 그 뒤부터 analysis_s를 센다
    w = W(light_settle_s=0.5)
    assert w.press("analyze")
    assert w.step == S.ANALYZING and w.fsm.light_on and w.fsm.nodes_active
    assert w.fsm.confirm_id is None and w.fsm.evidence_id is None
    w.wait(0.2, **ALL_EMPTY)                                       # 진입 0.4 s
    assert w.fsm.confirm_id is None and w.step == S.ANALYZING
    w.wait(0.2, **ALL_EMPTY)                                       # 진입 0.6 s: 분석 시작
    assert w.fsm.confirm_id == CID
    w.wait(2.8, **ALL_EMPTY)                                         # 분석 시작 2.8 s: 아직
    assert w.step == S.ANALYZING
    w.wait(0.4, **ALL_EMPTY)
    assert w.step == S.SAFE


def test_light_settle_cancelled_by_sos_and_home():
    w = W(light_settle_s=0.5)
    w.press("analyze")
    assert w.press("sos")
    assert w.step == S.ALERT
    w.wait(1.0, **ALL_EMPTY)
    assert w.fsm.confirm_id is None and w.step == S.ALERT          # 대기 중이던 분석이 뒤늦게 시작하지 않는다


def test_auto_advance_waits_until_step_voice_ends():
    # SAFE·WARNING은 음성이 끝나도 저절로 넘어가지 않는다 (2026-12-08: 버튼으로만. 무조작 30초면 SAFE만 대기, WARNING은 그대로 2026-12-09)
    w = W()
    w.fsm.voice_hold_s = {S.SAFE: 3.6, S.WARNING: 6.9, S.MANAGER: 5.9, S.ALERT: 1.0}
    w.analyze(**ALL_EMPTY)
    assert w.step == S.SAFE
    w.wait(8.0)
    assert w.step == S.SAFE
    w = W()
    w.fsm.voice_hold_s = {S.WARNING: 6.9}
    w.analyze(A="empty", B="occupied", RGB="empty")
    assert w.step == S.WARNING
    w.wait(8.0)
    assert w.step == S.WARNING
    # ALERT·MANAGER는 그대로 자동 전환 (음성이 더 길면 음성 길이)
    w = W()
    w.fsm.voice_hold_s = {S.MANAGER: 5.9, S.ALERT: 1.0}
    assert w.press("sos") and w.step == S.ALERT
    w.wait(5.2)
    assert w.step == S.MANAGER                                     # ALERT는 alert_s(5초)가 더 길다
    w.wait(5.4)
    assert w.step == S.MANAGER
    w.wait(0.6)
    assert w.step == S.STANDBY


def test_voice_dir_config():
    from psafe.common.config import ConfigError
    assert _hub(wizard={"enabled": True}).hub.wizard.voice_dir is None          # 기본: 음성 길이를 보지 않음
    assert _hub(wizard={"enabled": True, "voice_dir": "assets/voice"}).hub.wizard.voice_dir == "assets/voice"
    for bad in ("", "  ", 3):
        with pytest.raises(ConfigError, match="voice_dir"):
            _hub(wizard={"enabled": True, "voice_dir": bad})


def test_inbound_go_waits_for_its_voice():
    from psafe.hub.wizard import INBOUND_GO_HOLD
    w = W()
    w.fsm.voice_hold_s = {INBOUND_GO_HOLD: 4.0}
    w.analyze(**ALL_EMPTY)
    assert w.press("proceed")
    assert w.step == S.INBOUND
    assert w.press("inbound", plate="12가3456")
    w.wait(3.6)
    assert w.step == S.INBOUND and w.v.wizard.reason == "inbound_go"          # 음성(4초)이 끝날 때까지
    w.wait(0.6)
    assert w.step == S.STANDBY


def test_safe_proceed_button_goes_to_plate_input_at_once():
    w = W()
    w.fsm.voice_hold_s = {S.SAFE: 3.6}
    w.analyze(**ALL_EMPTY)
    assert w.step == S.SAFE and w.v.wizard.actions == ("proceed",)
    w.wait(0.4)
    assert w.press("proceed")
    assert w.step == S.INBOUND and w.v.wizard.reason == "plate_input" and not w.v.safe   # 허가는 번호 입력 뒤
    assert not w.press("proceed")                                                     # INBOUND에서는 받지 않음


def test_manager_has_no_evidence():
    w = W()
    w.analyze(A="empty", B="occupied", RGB="empty")
    assert w.step == S.WARNING and w.fsm.evidence_id is not None
    assert w.press("sos") and w.step == S.ALERT and w.fsm.evidence_id is not None   # 호출중: 사진 유지
    w.wait(5.2)
    assert w.step == S.MANAGER and w.fsm.evidence_id is None                         # 호출 완료: 사진 없음


# 확인 불가(fault·무응답·시간 초과)는 차단: 사람 감지와 같은 경고·재검사 흐름 (v1.0-demo의 '확인 불가 -> SAFE'를 되돌림)
def test_unknown_all_cameras_fault_goes_warning():
    w = W()
    w.analyze(A="fault", B="fault", RGB="fault")
    assert (w.step, w.v.kind, w.v.wizard.reason) == (S.WARNING, K.UNKNOWN, "confirm_fault_A")
    assert w.v.wizard.failures == 1 and not w.v.safe and w.fsm.evidence_id is None


def test_unknown_silent_cameras_go_warning_after_timeout():
    w = W()
    start = w.t
    w.press("analyze")
    w.wait(TIMEOUT - 0.4)
    assert w.step == S.ANALYZING                                     # 늦게라도 사람을 볼 수 있으니 제한 시간까지 기다린다
    w.wait(0.8)
    assert (w.step, w.v.kind, w.v.wizard.reason) == (S.WARNING, K.UNKNOWN, "confirm_timeout")
    assert w.t - start > TIMEOUT


def test_unknown_warning_waits_for_input_like_person_warning():
    w = W()
    w.analyze(A="fault", B="empty", RGB="empty")
    w.wait(60.0)
    assert (w.step, w.v.wizard.reason) == (S.WARNING, "confirm_fault_A")   # 무조작이어도 대기로 돌아가지 않는다


def test_second_unknown_calls_admin():
    w = W()
    w.analyze(A="fault", B="fault", RGB="fault")                     # 1차 확인 불가
    w.wait(3.2)
    w.analyze("exited", A="empty", B="fault", RGB="empty")           # 2차 확인 불가
    assert (w.step, w.v.wizard.reason, w.v.wizard.failures) == (S.ALERT, "retries_exhausted", 2)
    assert w.v.kind == K.UNKNOWN and not w.v.safe and w.fsm.evidence_id is None


def test_unknown_and_person_count_toward_the_same_retries():
    w = W()
    w.analyze(A="empty", B="occupied", RGB="empty")                  # 1차 감지
    w.wait(3.2)
    w.analyze("exited", A="fault", B="fault", RGB="fault")           # 2차 확인 불가 -> 관리자 호출
    assert (w.step, w.v.wizard.failures) == (S.ALERT, 2)
    w = W()
    w.analyze(A="fault", B="empty", RGB="empty")                     # 1차 확인 불가
    w.wait(3.2)
    w.analyze("exited", A="empty", B="occupied", RGB="empty")        # 2차 감지 -> 관리자 호출, 감지 사진
    assert (w.step, w.v.kind, w.fsm.evidence_id) == (S.ALERT, K.OCCUPIED, CID + 1)


def test_unknown_then_all_clear_is_safe():
    w = W()
    w.analyze(A="fault", B="empty", RGB="empty")                     # 1차 확인 불가
    w.wait(3.2)
    w.analyze("exited", **ALL_EMPTY)                                 # 2차에서 모든 카메라 정상 미검출
    assert (w.step, w.v.wizard.failures, w.v.kind) == (S.SAFE, 0, K.EMPTY)


def test_person_still_wins_over_fault():
    w = W()
    w.analyze(A="fault", B="occupied", RGB="fault")                  # 사람이 보이면 확인 불가보다 사람 감지
    assert (w.step, w.v.kind, w.v.wizard.reason) == (S.WARNING, K.OCCUPIED, "person_B")


# ---- 적외선 조명 (ESP32) 확인 대기 (2026-12-07) ----

def LW(**cfg):
    """조명 장치가 있는 위저드: ESP32 켜짐 답을 light_timeout_s(10초)까지 기다린다. 조명 안정 대기 0.5초."""
    w = W(light_settle_s=0.5, **cfg)
    w.fsm.light_timeout_s = 10.0
    return w


def test_light_on_only_while_analyzing():
    assert LIGHT_ON == {S.ANALYZING}


def test_analysis_waits_for_esp32_then_settles_then_starts():
    w = LW()
    w.press("analyze")
    assert (w.step, w.fsm.light_on, w.fsm.light_waiting, w.fsm.confirm_id) == (S.ANALYZING, True, True, None)
    w.wait(2.0)
    assert w.fsm.light_waiting and w.fsm.confirm_id is None          # 답이 올 때까지 분석하지 않는다
    w.fsm.light_confirmed(w.t)                                       # ESP32: 켜짐
    assert not w.fsm.light_waiting and w.fsm.confirm_id is None      # 이제 0.5초 안정 대기
    w.wait(0.4)
    assert w.fsm.confirm_id is None
    w.wait(0.2)
    assert w.fsm.confirm_id == CID                                   # 분석 시작
    while w.step == S.ANALYZING:
        w.answer(**ALL_EMPTY)
    assert (w.step, w.fsm.light_on) == (S.SAFE, False)               # 결과가 나오면 조명 끔


def test_no_esp32_reply_in_10s_goes_standby_with_banner_reason():
    w = LW()
    w.press("analyze")
    w.wait(9.8)
    assert w.step == S.ANALYZING and w.fsm.light_waiting
    w.wait(0.4)
    assert (w.step, w.v.wizard.reason, w.fsm.light_on, w.fsm.nodes_active) == (S.STANDBY, "light_failed", False, False)
    assert w.fsm.confirm_id is None and w.fsm.light_failures == 1 and w.v.wizard.actions == ("start",)
    w.fsm.light_confirmed(w.t)                                       # 늦게 온 답은 무시
    assert w.step == S.STANDBY and w.fsm.confirm_id is None
    w.wait(60.0)
    assert w.v.wizard.reason == "light_failed"                       # 배너는 다음 터치까지 남는다
    assert w.press("start")                                          # 다시 시도: 인사 화면
    assert (w.step, w.v.wizard.reason) == (S.STANDBY, "welcome")


def test_admin_reset_clears_light_failed_banner():
    w = LW()
    w.press("analyze")
    w.wait(10.2)
    assert w.v.wizard.reason == "light_failed"
    assert w.fsm.handle("admin_reset", None, w.t)
    w.tick()
    assert (w.step, w.v.wizard.reason) == (S.STANDBY, "standby")


def test_second_analysis_turns_light_on_again_and_waits_again():
    w = LW()
    w.press("analyze")
    w.fsm.light_confirmed(w.t)
    w.wait(0.6)
    while w.step == S.ANALYZING:
        w.answer(A="occupied", B="empty", RGB="empty")
    assert (w.step, w.fsm.light_on) == (S.WARNING, False)
    w.wait(3.2)
    w.press("exited")
    assert (w.step, w.fsm.light_on, w.fsm.light_waiting, w.fsm.confirm_id) == (S.ANALYZING, True, True, None)
    w.wait(10.2)
    assert (w.step, w.v.wizard.reason) == (S.STANDBY, "light_failed")   # 2차에서도 조명이 안 켜지면 같은 처리


def test_sos_while_waiting_for_light_turns_it_off():
    w = LW()
    w.press("analyze")
    w.wait(1.0)
    assert w.press("sos")
    assert (w.step, w.fsm.light_on, w.fsm.light_waiting) == (S.ALERT, False, False)
