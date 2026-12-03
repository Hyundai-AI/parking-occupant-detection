"""동결 이벤트 -> 분석 -> 로그·파일 (4단위: 화면에는 아직 보내지 않는다, V2_FINAL_DESIGN §5.4 관문 2).

    분석 결과 요약은 항상 로그에 한 줄로 남긴다 (사진 없음).
    out_dir이 있으면(현장 시험: dump_dir/analysis) JSON과 사람 사진을 파일로 저장한다.
    latest: 마지막 결과 (관문 4에서 C로 보낼 때 쓴다). 대기 화면 복귀(세션 종료) 때 지운다.

분석 모델은 노드 설정의 model과 같은 종류를 별도 인스턴스로 만든다. analysis.model_weights가 있으면
가중치를 바꾸고(예: COCO yolo11n) 노드 모델용 class_map·classes는 옮기지 않는다. .onnx면 검출기도 yolo_onnx로 바꾼다.
threads는 analysis.threads로 바꾼다 (§5.1 #4).
노드가 Coral(yolo_tflite + edgetpu)이면 장치가 하나라 같은 모델을 두 번 열 수 없다 -> model_weights(.onnx) 필수.
"""

import json
import logging
import threading
import time
from collections.abc import Callable
from pathlib import Path

from psafe.node.app import Components
from psafe.node.detectors.detector_api import DETECTORS, Detector
from psafe.node.roi import Roi
from psafe_v2.analysis.analyze import AnalysisResult, Analyzer
from psafe_v2.analysis.debugpack import write_pack
from psafe_v2.config import AnalysisConfig
from psafe_v2.recording.source import FreezeEvent

log = logging.getLogger("psafe_v2.analysis")

# threads 매개변수가 있는 검출기 (psafe.node.detectors.yolo_onnx · yolo_tflite)
THREADED_DETECTORS = ("yolo_onnx", "yolo_tflite")
TFLITE_ONLY_OPTIONS = ("delegate", "manifest", "delegate_lib", "engine")


def build_detector(c: Components, cfg: AnalysisConfig) -> Detector:
    """노드 모델 설정을 복사해 분석 전용 검출기를 만들고 load·warmup까지 한다 (시작할 때 한 번)."""
    name = c.cfg.model.name
    options = dict(c.cfg.model.options)
    if cfg.model_weights is not None:
        options["weights"] = cfg.model_weights
        for k in ("input_size", "class_map", "classes"):   # 다른 모델: 입력 크기는 파일에서, 클래스 매핑은 노드 모델 전용
            options.pop(k, None)
        w = cfg.model_weights.lower()
        if w.endswith(".onnx") and name != "yolo_onnx":
            name = "yolo_onnx"
            for k in TFLITE_ONLY_OPTIONS:
                options.pop(k, None)
        elif w.endswith(".tflite"):
            raise ValueError("analysis.model_weights: .tflite is not supported (one Coral device is used by the "
                             "real-time detector) - use an .onnx file")
    elif name == "yolo_tflite" and options.get("delegate", "edgetpu") == "edgetpu":
        raise ValueError("analysis: node model runs on the Coral Edge TPU (one device) - "
                         "set analysis.model_weights to an .onnx file (or analysis.enabled: false)")
    if name in THREADED_DETECTORS:
        options["threads"] = cfg.threads
    inject = {"clock": c.clock, "roi": c.cfg.fsm.roi, "person_conf_low": c.cfg.fsm.person_conf_low}
    det = DETECTORS.create(name, inject, **options)
    det.load()
    det.warmup()
    log.info("analysis detector ready: %s (threads=%s)", getattr(det, "name", name), options.get("threads", "-"))
    return det


class AnalysisHandler:
    def __init__(self, analyzer: Analyzer, node: str, out_dir: str | Path | None = None,
                 debug_pack: bool = False, motion_threshold: float | None = None,
                 publish: Callable[[AnalysisResult, object], None] | None = None,
                 session: Callable[[], object | None] | None = None):
        self.analyzer = analyzer
        # 결과를 C로 (node.py가 RecapUploader로 만든다). 실패해도 분석·녹화는 계속.
        # session: 분석 "전에" C 세션 키를 잡는다. 분석(수 초) 중 세션이 바뀌면 업로더가 stale로 거른다
        # (끝난 뒤에 읽으면 앞 세션 결과가 새 세션 키를 달고 올라갈 수 있다)
        self.publish = publish
        self.session = session
        self.node = node
        self.out_dir = Path(out_dir) if out_dir is not None else None
        # 디버그 팩은 out_dir(= dump_dir/analysis)가 있을 때만: <out_dir>/packs/<이름>/
        self.debug_pack = debug_pack and self.out_dir is not None
        self.motion_threshold = motion_threshold
        self._lock = threading.Lock()
        self._latest: tuple[FreezeEvent, AnalysisResult] | None = None
        self._gen = 0              # clear()마다 1 증가. 분석 도중 대기 복귀하면 끝난 결과를 버린다 (E14)
        self._closed = False
        self.count = 0
        self.discarded = 0

    @property
    def latest(self) -> tuple[FreezeEvent, AnalysisResult] | None:
        with self._lock:
            return self._latest

    def clear(self) -> None:
        """대기 복귀(capture 스레드)·종료 시. 진행 중인 분석의 결과도 저장되지 않게 세대를 올린다."""
        with self._lock:
            self._latest = None
            self._gen += 1

    def close(self) -> None:
        """분석 검출기를 닫는다. 여러 번 불러도 된다."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._latest = None
            self._gen += 1
        try:
            self.analyzer.detector.close()
        except Exception:
            log.exception("analysis detector close failed")

    def __call__(self, ev: FreezeEvent) -> None:
        with self._lock:
            gen = self._gen
        key = self.session() if self.publish is not None and self.session is not None else None
        r = self.analyzer.analyze(ev.frames)
        with self._lock:
            if gen != self._gen:              # 분석하는 동안 세션이 끝났다: 결과·사진을 남기지 않는다
                self.discarded += 1
                log.info("analysis %s s%d discarded (session ended during analysis)", ev.kind.value, ev.session)
                return
            self._latest = (ev, r)
            self.count += 1
        log.info("analysis %s s%d: min_count=%s (selected %d/%d, errors %d, infer %.0f ms, %.2f s total)",
                 ev.kind.value, ev.session, r.min_count, r.selected, r.frames_in, r.errors,
                 sum(f.infer_ms for f in r.frames), r.elapsed_s)
        if self.publish is not None and r.min_count is not None:
            try:
                if key is None:
                    log.info("analysis result not sent: no hub session at freeze (standby or C silent)")
                else:
                    self.publish(r, key)
            except Exception:
                log.exception("analysis publish failed")
        if self.out_dir is not None:
            self._write(ev, r)

    def _write(self, ev: FreezeEvent, r: AnalysisResult) -> None:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        base = f"{self.node}_s{ev.session:04d}_{ev.kind.value}_{stamp}"
        self.out_dir.mkdir(parents=True, exist_ok=True)
        photos = []
        for i, p in enumerate(r.photos):
            name = f"{base}_photo{i}.jpg"
            (self.out_dir / name).write_bytes(p.jpeg)
            photos.append(name)
        doc = {"node": self.node, "session": ev.session, "kind": ev.kind.value, "until": ev.until,
               "flushed": ev.flushed, "dropped_total": ev.dropped_total, **r.summary(), "photo_files": photos}
        (self.out_dir / f"{base}.json").write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
        if self.debug_pack:
            try:
                meta = {k: doc[k] for k in ("node", "session", "kind", "until", "flushed", "dropped_total")}
                write_pack(self.out_dir / "packs" / base, ev.frames, r, self.analyzer.roi.polygon, meta,
                           min(self.analyzer.cfg.select_buckets, self.analyzer.cfg.select_k),   # select.py와 같은 클램프
                           self.motion_threshold)
            except Exception:   # 디버그 기록 실패가 분석·녹화를 멈추면 안 된다
                log.exception("debug pack write failed (%s)", base)


def build_analysis(c: Components, cfg: AnalysisConfig, node: str, out_dir: str | Path | None,
                   motion_threshold: float | None = None) -> AnalysisHandler:
    analyzer = Analyzer(build_detector(c, cfg), Roi(c.cfg.fsm.roi), c.cfg.fsm.person_conf_low, cfg, source_id=node)
    return AnalysisHandler(analyzer, node, out_dir, cfg.debug_pack, motion_threshold)

