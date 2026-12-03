"""동결 구간 분석: 선별 -> JPEG 디코딩 -> YOLO -> ROI 안 사람 수 · 최소 인원 · 사진 (V2_FINAL_DESIGN §5 · §5.3).

판정 규칙은 psafe와 같다: 사람 = cls "person"이고 신뢰도 >= person_conf_low이고 ROI에 닿는 박스
(psafe.node.evidence.pick_persons, FSM과 같은 기준). 그래서 "녹화 분석이 본 사람"과 "실시간 검사가 본 사람"이
같은 기준으로 세어진다.

최소 인원(min_count) = 고른 프레임 중 한 장에 같이 찍힌 사람 수의 최댓값.
    사람들이 시차를 두고 내리면 한 장에 모두 찍히지 않으므로 이것은 **하한**이다 ("최소 N명 (참고)").
    적게 세는 쪽으로만 틀리므로 안전 쪽이다 (경고가 늘 뿐). 통과 판정에는 쓰지 않는다 (§5.1 #6).

검출기는 실시간 worker와 공유하지 않는 별도 인스턴스다 (§5.1 #4: ONNX Runtime 스레드 경합 방지).
"""

import logging
import time
from collections.abc import Sequence
from dataclasses import dataclass, field

import cv2
import numpy as np

from psafe.common.packets import FramePacket
from psafe.node.detectors.detector_api import Detector
from psafe.node.evidence import crop, encode_jpeg, pick_persons
from psafe.node.roi import Roi
from psafe_v2.analysis.select import select_keyframes
from psafe_v2.config import AnalysisConfig
from psafe_v2.recording.buffer import BufferedFrame

log = logging.getLogger("psafe_v2.analysis")

MAX_PERSONS_PER_FRAME = 64      # pick_persons 상한 (사실상 전부)
NEAR_CONF = 0.10                # 디버그용 '못 센 사람 후보' 하한 (판정에는 쓰지 않음).
                                # 실제로 보이는 하한은 max(NEAR_CONF, 검출기 conf_threshold): 현장 노드 검출기는
                                # 0.20에서 이미 자른다. lab --pack은 검출기를 0.10으로 만들어 0.10~0.19도 보이게 한다

Box = tuple[float, float, float, float, float]      # 정규화 x1, y1, x2, y2 + 신뢰도


@dataclass(frozen=True, slots=True)
class FrameResult:
    seq: int
    timestamp: float
    persons: int                            # ROI 안 사람 수 (psafe 기준)
    confs: tuple[float, ...]                # 그 사람들의 신뢰도 (높은 순)
    infer_ms: float
    error: str | None = None                # 디코딩·추론 실패 사유
    # 디버그 팩용 (판정에는 쓰지 않음)
    bucket: int = -1                        # 선별 시간 칸
    score: float = 0.0                      # 선별 점수 0~1
    boxes: tuple[Box, ...] = ()             # 센 사람 (psafe 기준)
    near: tuple[Box, ...] = ()              # 못 센 사람 후보: 신뢰도 NEAR_CONF~기준 미만, 또는 ROI 밖


@dataclass(frozen=True, slots=True)
class Photo:
    seq: int
    conf: float
    jpeg: bytes


@dataclass(frozen=True, slots=True)
class AnalysisResult:
    frames_in: int                          # 동결 구간 프레임 수
    selected: int                           # 분석한 프레임 수
    min_count: int | None                   # 최소 인원 (하한). None = 모름 (아래 analyze 참고)
    best_seq: int | None                    # 최소 인원을 보인 프레임 (같으면 신뢰도 합이 큰 것)
    frames: tuple[FrameResult, ...]
    photos: tuple[Photo, ...] = field(default=())    # best 프레임의 사람 사진 (신뢰도 높은 순)
    elapsed_s: float = 0.0
    errors: int = 0

    def summary(self) -> dict:
        """로그·JSON용 (사진 바이트 제외)."""
        return {
            "frames_in": self.frames_in, "selected": self.selected,
            "min_count": self.min_count, "best_seq": self.best_seq,
            "errors": self.errors, "elapsed_s": round(self.elapsed_s, 3),
            "infer_ms_total": round(sum(f.infer_ms for f in self.frames), 1),
            "per_frame": [{"seq": f.seq, "t": round(f.timestamp, 3), "persons": f.persons,
                           "confs": [round(c, 3) for c in f.confs], "infer_ms": round(f.infer_ms, 1),
                           "bucket": f.bucket, "score": round(f.score, 3),
                           "boxes": [[round(v, 4) for v in b] for b in f.boxes],
                           "near": [[round(v, 4) for v in b] for b in f.near],
                           **({"error": f.error} if f.error else {})} for f in self.frames],
            "photos": [{"seq": p.seq, "conf": round(p.conf, 3), "bytes": len(p.jpeg)} for p in self.photos],
        }


def _box(o) -> Box:
    """검출기가 numpy float32를 줄 수 있다 -> JSON에 쓸 수 있게 파이썬 float로."""
    x1, y1, x2, y2 = o.bbox
    return (float(x1), float(y1), float(x2), float(y2), float(o.conf))


def decode(f: BufferedFrame) -> np.ndarray | None:
    img = cv2.imdecode(np.frombuffer(f.jpeg, np.uint8), cv2.IMREAD_COLOR)
    return img if img is not None and img.size else None


class Analyzer:
    def __init__(
        self,
        detector: Detector,
        roi: Roi,
        person_conf_low: float,
        cfg: AnalysisConfig,
        source_id: str = "v2",
    ):
        self.detector = detector
        self.roi = roi
        self.person_conf_low = person_conf_low
        self.cfg = cfg
        self.source_id = source_id

    def analyze(self, frames: Sequence[BufferedFrame]) -> AnalysisResult:
        t0 = time.perf_counter()
        cfg = self.cfg
        chosen = select_keyframes(frames, cfg.select_k, cfg.select_buckets, cfg.sharpness_weight, cfg.min_gap_s)
        results: list[FrameResult] = []
        best: tuple[int, float, int, np.ndarray, list] | None = None     # (사람 수, 신뢰도 합, seq, 이미지, 사람들)
        for s in chosen:
            f = s.frame
            img = decode(f)
            if img is None:
                results.append(FrameResult(f.seq, f.timestamp, 0, (), 0.0, "decode_failed", s.bucket, s.score))
                continue
            try:
                dets = self.detector.predict(FramePacket(f.seq, f.timestamp, self.source_id, img))
            except Exception as e:
                log.exception("analysis detector failed (frame %d)", f.seq)
                results.append(FrameResult(f.seq, f.timestamp, 0, (), 0.0, f"detector_error:{type(e).__name__}",
                                           s.bucket, s.score))
                continue
            persons = pick_persons(dets, self.roi, self.person_conf_low, MAX_PERSONS_PER_FRAME)
            confs = tuple(float(p.conf) for p in persons)
            counted = {id(p) for p in persons}
            near = tuple(_box(o) for o in dets.objects
                         if o.cls == "person" and o.conf >= NEAR_CONF and id(o) not in counted)
            results.append(FrameResult(f.seq, f.timestamp, len(persons), confs, dets.infer_ms, None,
                                       s.bucket, s.score, tuple(_box(p) for p in persons), near))
            key = (len(persons), sum(confs))
            if best is None or key > best[:2]:
                best = (len(persons), sum(confs), f.seq, img, persons)

        ok = [r for r in results if r.error is None]
        seen = max((r.persons for r in ok), default=0)
        # 0명은 고른 프레임을 모두 분석했을 때만 말한다. 실패한 장이 하나라도 있으면 0명 대신 None(모름):
        # 화면이 "안전한 0명"으로 오해하지 않게. 1명 이상이면 실패가 있어도 하한으로 유효하다.
        min_count = seen if seen > 0 or (ok and len(ok) == len(results)) else None
        photos: tuple[Photo, ...] = ()
        if best is not None and best[0] > 0 and cfg.max_photos > 0:
            out = []
            for p in best[4][:cfg.max_photos]:
                c = crop(best[3], p, cfg.photo_pad, cfg.photo_max_side)
                data = encode_jpeg(c, cfg.photo_quality) if c is not None else None
                if data:
                    out.append(Photo(best[2], float(p.conf), data))
            photos = tuple(out)
        return AnalysisResult(
            frames_in=len(frames),
            selected=len(chosen),
            min_count=min_count,
            best_seq=best[2] if best is not None else None,
            frames=tuple(results),
            photos=photos,
            elapsed_s=time.perf_counter() - t0,
            errors=len(results) - len(ok),
        )
