"""판정 콘솔: 검사 사이클(CycleFSM) 상태가 로그에 보이고, 사이클만 바뀌어도 한 줄 남기는지."""

import logging
from dataclasses import replace

from psafe.common.verdict import CycleInfo, CycleState, Verdict, VerdictKind
from psafe.ui.console import ConsoleVerdictOutput, format_cycle, format_verdict

V = Verdict(VerdictKind.EMPTY, "all_clear", (), None, 1.0)
INSPECT = CycleInfo(CycleState.INSPECTING, True, 2, 1, "exit_count_wait", permit_allowed=False)


def test_format_cycle_summary():
    assert format_cycle(INSPECT) == "cycle=INSPECTING(exit_count_wait) car=Y inside=2 exited=1 no_permit"
    unknown = CycleInfo(CycleState.STANDBY, None, 0, None, "standby", stuck=True)
    assert format_cycle(unknown) == "cycle=STANDBY(standby) car=- inside=0 exited=- STUCK"


def test_verdict_line_includes_cycle_only_when_enabled():
    assert "cycle=" not in format_verdict(V)
    assert "cycle=INSPECTING" in format_verdict(replace(V, cycle=INSPECT))


def test_cycle_change_alone_is_logged(caplog):
    out = ConsoleVerdictOutput()
    with caplog.at_level(logging.INFO, "psafe.ui.console"):
        out.show(replace(V, cycle=INSPECT))
        out.show(replace(V, cycle=INSPECT))                                   # 같음 -> 생략
        out.show(replace(V, cycle=replace(INSPECT, exited=2)))                # 퇴장 인원만 바뀜 -> 기록
    assert len(caplog.records) == 2
