"""판정 콘솔 (Pi C). 최종 판정을 로그로 남긴다. 화면이 없을 때·개발할 때 쓴다.

    outputs:
      - name: console
        options: { every: false }     # true면 하트비트마다, false면 (판정, 사유, 노드별 인원, 검사 사이클, 위저드)이 바뀔 때만
"""

import logging

from psafe.common.output_api import VERDICT_OUTPUTS, VerdictOutput
from psafe.common.packets import State
from psafe.common.verdict import CycleInfo, Verdict, VerdictKind, WizardInfo, WizardStep

log = logging.getLogger("psafe.ui.console")

# 관리자 호출 화면 (시연용, hub/wizard.py ADMIN_CALL_STEPS와 같음): 기록을 남기지 않는다
_NO_LOG_STEPS = frozenset({WizardStep.ALERT, WizardStep.MANAGER})

_LABELS = {
    VerdictKind.EMPTY: "비었음 확인",
    VerdictKind.OCCUPIED: "사람 있음",
    VerdictKind.CHECKING: "확인 중",
    VerdictKind.UNKNOWN: "판단 불가",
}


@VERDICT_OUTPUTS.register("console")
class ConsoleVerdictOutput(VerdictOutput):
    def __init__(self, every: bool = False):
        self.every = every
        self._last: tuple | None = None

    def show(self, verdict: Verdict) -> None:
        c = verdict.cycle
        cycle_key = None if c is None else (c.state, c.reason, c.car_present, c.peak_inside, c.exited, c.stuck)
        w = verdict.wizard
        wizard_key = None if w is None else (w.step, w.token)
        key = (verdict.kind, verdict.reason, tuple((n.node, n.alive, n.count) for n in verdict.nodes),
               cycle_key, wizard_key)
        if not self.every and key == self._last:
            return
        self._last = key
        if w is not None and w.step in _NO_LOG_STEPS:
            return                                       # 관리자 호출(시연용)은 기록하지 않는다
        log.info("%s", format_verdict(verdict))


def format_verdict(v: Verdict) -> str:
    """한 줄 요약. 노드별 인원은 더하지 않는다 (겹치는 구역에서 두 번 세어질 수 있다)."""
    parts = []
    for n in v.nodes:
        if not n.alive or n.state is None:
            parts.append(f"{n.node}: 무응답")
        else:
            age = "-" if n.evidence_age_ms is None else f"{n.evidence_age_ms:.0f}ms"
            why = "" if n.state in (State.CLEAR, State.VERIFYING, State.OCCUPIED) else f"({n.reason}) "
            parts.append(f"{n.node}: {n.count}명 {n.state.value} {why}{age}")
    cid = "-" if v.confirm_id is None else str(v.confirm_id)
    cycle = "" if v.cycle is None else f" | {format_cycle(v.cycle)}"
    wizard = "" if v.wizard is None else f" | {format_wizard(v.wizard)}"
    return (f"[{v.kind.value:<8}] {_LABELS[v.kind]} ({v.reason}) | {' | '.join(parts)}{cycle}{wizard}"
            f" | confirm={cid} t={v.decided_at:.2f}")


def format_wizard(w: WizardInfo) -> str:
    """위저드 요약. 예: wizard=WARNING(person_B) fail=1/2 token=4 occupied=B (차량 번호는 출력하지 않는다)"""
    extra = ""
    if w.occupied_nodes:
        extra += f" occupied={','.join(w.occupied_nodes)}"
    if w.unknown_nodes:
        extra += f" unknown={','.join(w.unknown_nodes)}"
    permit = " PERMIT" if w.permit else ""
    return f"wizard={w.step.value}({w.reason}) fail={w.failures}/{w.max_retries} token={w.token}{extra}{permit}"


def format_cycle(c: CycleInfo) -> str:
    """검사 사이클 요약. 예: cycle=INSPECTING(exit_count_wait) car=Y inside=2 exited=1"""
    car = "-" if c.car_present is None else ("Y" if c.car_present else "N")
    exited = "-" if c.exited is None else str(c.exited)
    stuck = " STUCK" if c.stuck else ""
    permit = "" if c.permit_allowed else " no_permit"
    return f"cycle={c.state.value}({c.reason}) car={car} inside={c.peak_inside} exited={exited}{permit}{stuck}"
