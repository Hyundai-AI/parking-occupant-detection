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
            unknown: tuple[str, ...] = (), exit_count: int | None = None,
            recap: tuple[int | None, tuple[str, ...]] | None = None, exit_gap: int | None = None,
            plate: str | None = None) -> StateMessage:
    """위저드 화면 예시. actions는 hub/wizard.py의 _BUTTONS와 같게 적는다 (tests가 실제 FSM과 비교)."""
    permit = step == WizardStep.INBOUND and reason == "inbound_go"
    info = WizardInfo(step, 7, permit, failures, 2, reason, occupied, unknown, actions,
                      plate=plate, exit_count=exit_count, recap=recap, exit_gap=exit_gap)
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
        "wizard_welcome": _wizard(WizardStep.WELCOME, VerdictKind.CHECKING, "welcome", clear, 201, ("analyze",),
                                  exit_count=2),                     # RGB 하차 인원 표시 예시 ("출입문 하차 감지 2명")
        # 측면이 본 인원(3) > RGB 하차 인원(2): 남은 사람이 있을 수 있음 (참고 경고, docs/SIDE_EXIT_COMPARE.md)
        "wizard_welcome_gap": _wizard(WizardStep.WELCOME, VerdictKind.CHECKING, "welcome", clear, 202, ("analyze",),
                                      exit_count=2, recap=(3, ("b0/0/A/0",)), exit_gap=1),
        "wizard_analyzing": _wizard(WizardStep.ANALYZING, VerdictKind.CHECKING, "analyzing", clear, 203),
        "wizard_safe": _wizard(WizardStep.SAFE, VerdictKind.EMPTY, "confirmed", clear, 204, ("proceed",)),
        "wizard_inbound": _wizard(WizardStep.INBOUND, VerdictKind.EMPTY, "plate_input", clear, 205, ("inbound",)),
        "wizard_inbound_go": _wizard(WizardStep.INBOUND, VerdictKind.EMPTY, "inbound_go", clear, 206,
                                     plate="12가3456"),
        "wizard_warning": _wizard(WizardStep.WARNING, VerdictKind.OCCUPIED, "person_B", person_b, 207,
                                  failures=1, occupied=("B",)),
        "wizard_q1": _wizard(WizardStep.Q1, VerdictKind.OCCUPIED, "person_B", person_b, 208, ("exited", "home"),
                             failures=1, occupied=("B",)),
        "wizard_warn_unknown": _wizard(WizardStep.WARN_UNKNOWN, VerdictKind.UNKNOWN, "confirm_timeout",
                                       (_node("A", None), *clear[1:]), 209, ("recheck", "home"),
                                       failures=1, unknown=("A",)),
        "wizard_alert": _wizard(WizardStep.ALERT, VerdictKind.OCCUPIED, "retries_exhausted", person_b, 210,
                                failures=2, occupied=("B",)),
        "wizard_manager": _wizard(WizardStep.MANAGER, VerdictKind.OCCUPIED, "manager", person_b, 211,
                                  failures=2, occupied=("B",)),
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
