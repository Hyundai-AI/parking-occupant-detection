"""화면 개발용 예시 JSON (web/screen/samples/). 화면 담당이 판정 Pi 없이 화면만 만들 때 쓴다.

실제 코드(출력 FSM + compose)로 만들기 때문에 규격과 어긋나지 않는다. 규격이 바뀌면 다시 만든다:
    python -m psafe.ui.samples            (web/screen/samples/ 에 쓴다)
tests/ui/test_samples.py가 파일이 최신인지 검사한다.
"""

import sys
from pathlib import Path

from psafe.common.packets import State
from psafe.common.verdict import NodeView, Verdict, VerdictKind, WizardInfo, WizardStep
from psafe.ui.contract import StateMessage, to_dict
from psafe.ui.output_fsm import OutputFsm
from psafe.ui.state_server import compose

SENT_AT = "2026-12-03T14:03:21.120+09:00"
EXTERIOR = frozenset({"RGB"})
DEFAULT_DIR = Path("web/screen/samples")


def _node(name: str, state: State | None, count: int = 0, reason: str = "clear", age: float | None = 200.0) -> NodeView:
    if state is None:
        return NodeView(name, False, None, 0, "timeout", None, None)
    return NodeView(name, True, state, count, reason, age, None)


def _msg(kind: VerdictKind, reason: str, nodes: tuple[NodeView, ...], seq: int, seen_person: bool = False) -> StateMessage:
    fsm = OutputFsm()
    if seen_person:                       # 사람을 본 뒤의 상태 (예: 검사 완료 CONFIRMED)
        fsm.step(Verdict(VerdictKind.OCCUPIED, "person_A", nodes, None, 0.0), 0.0)
    now = 10.0 if seen_person else 0.0    # voice_gap_s(3초) 이후: CONFIRMED 음성이 "confirmed"로 나오게
    v = Verdict(kind, reason, nodes, None, now)
    return compose(fsm.step(v, now), v, seq, SENT_AT, EXTERIOR)


def _wizard(step: WizardStep, kind: VerdictKind, reason: str, nodes: tuple[NodeView, ...], seq: int,
            actions: tuple[str, ...] = (), failures: int = 0, occupied: tuple[str, ...] = (),
            unknown: tuple[str, ...] = (), locked: bool = False, expires_in: float | None = None) -> StateMessage:
    """위저드 화면 예시. actions는 hub/wizard.py의 _BUTTONS와 같게 적는다 (tests가 실제 FSM과 비교)."""
    info = WizardInfo(step, 7, step == WizardStep.PERMIT, failures, 3, reason, occupied, unknown, actions,
                      zone="A1" if step == WizardStep.PERMIT else None, locked=locked, expires_in=expires_in)
    v = Verdict(kind, reason, nodes, None, 0.0, wizard=info)
    return compose(OutputFsm().step(v, 0.0), v, seq, SENT_AT, EXTERIOR)


def sample_messages() -> dict[str, StateMessage]:
    clear = (_node("A", State.CLEAR), _node("B", State.CLEAR), _node("RGB", State.CLEAR, age=340.0))   # CLEAR면 count는 0 (Report 규칙)
    standby = (_node("A", State.INIT, reason="standby", age=None), _node("B", State.INIT, reason="standby", age=None),
               _node("RGB", State.INIT, reason="standby", age=None))                                   # 노드 휴면 중
    person_b = (clear[0], _node("B", State.OCCUPIED, 1, "person_in_roi"), clear[2])
    starting = compose(OutputFsm().frame(), None, 0, SENT_AT, EXTERIOR)
    return {
        "starting": starting,
        "idle": _msg(VerdictKind.EMPTY, "confirmed", clear, 101),                        # 차 진입 전 대기
        "confirmed": _msg(VerdictKind.EMPTY, "confirmed", clear, 106, seen_person=True),  # 사람이 나간 뒤 검사 완료
        "checking": _msg(VerdictKind.CHECKING, "A_verifying",
                         (_node("A", State.VERIFYING), *clear[1:]), 102),
        "occupied": _msg(VerdictKind.OCCUPIED, "person_B", person_b, 103),
        "unknown": _msg(VerdictKind.UNKNOWN, "A_timeout", (_node("A", None), *clear[1:]), 104),
        "rgb_lost": _msg(VerdictKind.UNKNOWN, "RGB_timeout", (*clear[:2], _node("RGB", None)), 105),
        # ---- 터치 위저드 (docs/SCENARIOS.md) ----
        "wizard_standby": _wizard(WizardStep.STANDBY, VerdictKind.CHECKING, "standby", standby, 200, ("start",)),
        "wizard_q1": _wizard(WizardStep.Q1, VerdictKind.CHECKING, "q1", clear, 201, ("q1_yes", "q1_no")),
        "wizard_stay": _wizard(WizardStep.STAY, VerdictKind.CHECKING, "not_ready", clear, 209, ("home",)),
        "wizard_detecting": _wizard(WizardStep.DETECTING, VerdictKind.CHECKING, "inspecting", clear, 202),
        "wizard_pass_q2": _wizard(WizardStep.PASS_Q2, VerdictKind.EMPTY, "confirmed", clear, 203, ("q2_yes", "q2_no")),
        "wizard_q3": _wizard(WizardStep.Q3, VerdictKind.CHECKING, "cancel_ask", clear, 210, ("q3_yes", "q3_no")),
        "wizard_permit": _wizard(WizardStep.PERMIT, VerdictKind.EMPTY, "parking_go", clear, 204),
        "wizard_cancelled": _wizard(WizardStep.CANCELLED, VerdictKind.CHECKING, "cancelled", clear, 211),
        "wizard_warn_occupied": _wizard(WizardStep.WARN_OCCUPIED, VerdictKind.OCCUPIED, "person_B", person_b, 205,
                                        ("recheck", "q1_no"), failures=1, occupied=("B",)),
        "wizard_warn_unknown": _wizard(WizardStep.WARN_UNKNOWN, VerdictKind.UNKNOWN, "confirm_timeout",
                                       (_node("A", None), *clear[1:]), 206, ("recheck", "q1_no"),
                                       failures=1, unknown=("A",)),
        "wizard_call_admin": _wizard(WizardStep.CALL_ADMIN, VerdictKind.OCCUPIED, "retries_exhausted", person_b, 207,
                                     ("sos_yes", "home"), failures=3, occupied=("B",)),
        "wizard_admin_wait": _wizard(WizardStep.ADMIN_WAIT, VerdictKind.OCCUPIED, "admin_called", person_b, 212,
                                     ("home",), failures=3, occupied=("B",)),
        # 미완료 세션 잠금 (lock_unclosed, PR #44): STAY의 처음으로는 Q1로 ("처음부터 다시 확인"), 남은 시간 안내
        "wizard_stay_locked": _wizard(WizardStep.STAY, VerdictKind.CHECKING, "not_ready", clear, 213, ("home",),
                                      locked=True, expires_in=7.0),
        # 확인을 끝내지 않고 떠나 무조작 시간 초과 -> 관리자 확인 대기 (reason unclosed_loop)
        "wizard_admin_unclosed": _wizard(WizardStep.ADMIN_WAIT, VerdictKind.UNKNOWN, "unclosed_loop", clear, 214,
                                         ("home",), locked=True),
    }


def render(m: StateMessage) -> str:
    import json
    return json.dumps(to_dict(m), ensure_ascii=False, indent=2) + "\n"


def write(directory: Path = DEFAULT_DIR) -> list[Path]:
    directory.mkdir(parents=True, exist_ok=True)
    out = []
    for name, m in sample_messages().items():
        p = directory / f"{name}.json"
        p.write_text(render(m), encoding="utf-8", newline="\n")
        out.append(p)
    return out


if __name__ == "__main__":
    for p in write(Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_DIR):
        print(p)
