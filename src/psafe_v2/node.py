"""카메라 노드(A·B·RGB)에 녹화를 끼운다. psafe 노드 코드는 그대로다 (V2_FINAL_DESIGN §3 원칙 1).

    c = psafe.node.app.build(node_cfg)
    attach_recording(c, v2_cfg)       # c.source만 RecordingSource로 바뀐다
    ThreadedRunner(c).run()
"""

import logging

from psafe.node.app import Components
from psafe_v2.config import V2Config
from psafe_v2.recording.dump import DumpWriter
from psafe_v2.recording.recorder import Recorder
from psafe_v2.recording.source import FreezeHandler, RecordingSource

log = logging.getLogger("psafe_v2")


def attach_recording(
    c: Components,
    cfg: V2Config,
    extra_handlers: list[FreezeHandler] | None = None,
    sync: bool | None = None,
) -> RecordingSource:
    """sync=True면 스레드 없이 read() 안에서 인코딩·동결한다 (SyncRunner·테스트). None이면 runner.mode를 따른다."""
    if sync is None:
        sync = c.cfg.runner.mode == "sync"
    node = c.cfg.link.node if c.cfg.link is not None else c.source.source_id
    handlers: list[FreezeHandler] = []
    if cfg.dump_dir is not None:
        handlers.append(DumpWriter(cfg.dump_dir, node))
    handlers.extend(extra_handlers or [])
    src = RecordingSource(
        c.source,
        Recorder.from_config(cfg.recording, threaded=not sync),
        link=c.link,
        clock=c.clock,
        on_freeze=handlers,
        flush_timeout_s=cfg.recording.flush_timeout_s,
        inline=sync,
    )
    c.source = src
    log.info("recording attached to node %s (%s, dump=%s)", node, "sync" if sync else "threaded", cfg.dump_dir)
    return src
