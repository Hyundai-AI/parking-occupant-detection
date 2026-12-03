"""카메라 노드(A·B·RGB)에 녹화를 끼운다. psafe 노드 코드는 그대로다 (V2_FINAL_DESIGN §3 원칙 1).

    c = psafe.node.app.build(node_cfg)
    attach_recording(c, v2_cfg)       # c.source만 RecordingSource로 바뀐다
    ThreadedRunner(c).run()
"""

import logging
from pathlib import Path

from psafe.node.app import Components
from psafe_v2.analysis.handler import AnalysisHandler, build_analysis
from psafe_v2.config import V2Config
from psafe_v2.recap_client import RecapUploader, hub_session
from psafe_v2.recording.dump import DumpWriter
from psafe_v2.recording.recorder import Recorder
from psafe_v2.recording.source import FreezeHandler, RecordingSource

log = logging.getLogger("psafe_v2")


def attach_recording(
    c: Components,
    cfg: V2Config,
    extra_handlers: list[FreezeHandler] | None = None,
    sync: bool | None = None,
    analysis: AnalysisHandler | None = None,
) -> RecordingSource:
    """sync=True면 스레드 없이 read() 안에서 인코딩·동결한다 (SyncRunner·테스트). None이면 runner.mode를 따른다.

    analysis: 주지 않으면 cfg.analysis.enabled일 때 노드 모델 설정으로 분석 검출기를 만든다 (load·warmup 포함).
    결과 파일은 dump_dir이 있을 때만 <dump_dir>/analysis에 쓴다 (없으면 로그 한 줄만)."""
    if sync is None:
        sync = c.cfg.runner.mode == "sync"
    node = c.cfg.link.node if c.cfg.link is not None else c.source.source_id
    handlers: list[FreezeHandler] = []
    if cfg.dump_dir is not None:
        handlers.append(DumpWriter(cfg.dump_dir, node))
    if cfg.analysis.debug_pack and cfg.dump_dir is None:
        log.warning("analysis.debug_pack is true but dump_dir is null -> debug packs are NOT written (E14)")
    if analysis is None and cfg.analysis.enabled:
        out = Path(cfg.dump_dir) / "analysis" if cfg.dump_dir is not None else None
        analysis = build_analysis(c, cfg.analysis, node, out, cfg.recording.motion_threshold)
    uploader = None
    if analysis is not None and cfg.analysis.upload:
        uploader = build_uploader(c)
        if uploader is not None:
            analysis.session = lambda: hub_session(c.link, c.clock.now())
            analysis.publish = _publisher(uploader)
    if analysis is not None:
        handlers.append(analysis)
    handlers.extend(extra_handlers or [])
    src = RecordingSource(
        c.source,
        Recorder.from_config(cfg.recording, threaded=not sync),
        link=c.link,
        clock=c.clock,
        on_freeze=handlers,
        flush_timeout_s=cfg.recording.flush_timeout_s,
        freeze_needs_session=cfg.recording.freeze_needs_session,
        inline=sync,
        on_standby=[analysis.clear] if analysis is not None else None,
        on_close=([analysis.close] if analysis is not None else []) + ([uploader.close] if uploader is not None else []),
    )
    c.source = src
    src.analysis = analysis
    src.uploader = uploader
    log.info("recording attached to node %s (%s, analysis=%s, upload=%s, dump=%s)", node,
             "sync" if sync else "threaded", "on" if analysis is not None else "off",
             uploader.url if uploader is not None else "off", cfg.dump_dir)
    return src


def recap_url(evidence_url: str) -> str:
    """노드 evidence.url (http://<C>:<port>/api/evidence)의 서버에 /api/recap을 붙인다."""
    scheme, _, rest = evidence_url.partition("://")
    return f"{scheme}://{rest.split('/', 1)[0]}/api/recap"


def build_uploader(c: Components) -> RecapUploader | None:
    """analysis.upload: C로 올릴 업로더. link·evidence.url이 없으면 경고하고 올리지 않는다 (분석은 계속)."""
    if c.link is None or c.cfg.evidence is None:
        log.warning("analysis.upload is true but the node has no link/evidence.url -> results are NOT sent to C")
        return None
    up = RecapUploader(c.link, recap_url(c.cfg.evidence.url))
    up.open()
    return up


def _publisher(uploader: RecapUploader):
    """분석 결과 -> 분석 전에 잡은 C 세션 키로 업로드 대기열 (handler가 키를 잡는다)."""
    def publish(r, key) -> None:
        uploader.submit(key, r.min_count, (p.jpeg for p in r.photos))
    return publish
