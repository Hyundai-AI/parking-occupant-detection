"""카메라 Pi 실행기 통합 진입점 (facade).

세부 구현은 역할별 모듈로 분리했다:
    * pipeline.py        프레임 처리·만료·보고 헬퍼, RunResult, BoardSnapshot, DecisionBoard
    * sync_runner.py     SyncRunner (단일 루프 결정적 실행)
    * threaded_runner.py ThreadedRunner (capture/worker/heartbeat/link-rx 실시간 실행)

기존 `from psafe.node.runners import ...` 경로 호환을 위해 공개 심볼을 그대로 re-export한다.
"""

from psafe.node.pipeline import (
    BoardSnapshot,
    DecisionBoard,
    RunResult,
    expire_decision,
    expired_confirm,
    notify_frame,
    open_all,
    poll_outputs,
    process_frame,
    send_report,
    step_confirm,
    step_exit_tracker,
)
from psafe.node.sync_runner import SyncRunner
from psafe.node.threaded_runner import ThreadedRunner

__all__ = [
    "BoardSnapshot",
    "DecisionBoard",
    "RunResult",
    "SyncRunner",
    "ThreadedRunner",
    "expire_decision",
    "expired_confirm",
    "notify_frame",
    "open_all",
    "poll_outputs",
    "process_frame",
    "send_report",
    "step_confirm",
    "step_exit_tracker",
]
