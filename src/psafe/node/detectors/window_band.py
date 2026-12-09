"""창문 위치에 맞춰 사람 검출 띠를 위아래로 옮기는 검출기 (카메라 Pi A·B, 2026-12-08).

차종·주차 위치마다 창문 높이가 달라서, 고정된 창문 띠(crop)는 특정 차에만 맞는다.
그래서 회차가 시작될 때 창문을 한 번 찾고, 그 높이에 맞춘 띠로 사람을 찾는다.

    입력 이미지 = 기본 영역 (Source crop, 현장: 1280x640 = 가로 전체 x 세로 y 216~856)

    회차 시작 (노드가 깨어날 때 = C의 Control.active false->true, 또는 부팅 직후)
      처음 window_frames장(기본 3장): 창문 모델(side_v2, 640x320)로 창문을 찾는다.
                                      그동안 사람은 기본 모델(640x320)로 찾고, 마지막 장에서 띠를 정한다
      -> 창문을 찾음:   창문 세로 가운데에 맞춘 띠(가로 전체 x 1280*192/640 = 384px)를 정하고
                       그 회차가 끝날 때까지 사람 모델 640x192로만 찾는다
      -> 창문을 못 찾음: 그 회차는 끝까지 기본 모델 640x320으로 기본 영역 전체를 본다
         단, fallback_y를 주면 (2026-12-09) 기본 모델 없이 고정 띠 [fallback_y, fallback_y+384)를
         사람 모델 640x192로 본다 (예전 12/07 고정 띠 = 원본 프레임 y 344~728 = 기본 영역 y 128~512).
         창문을 찾는 처음 몇 장도 이 고정 띠로 사람을 찾는다

    창문은 회차마다 한 번만 찾는다 (매 장면 찾으면 사람 검출 장수가 줄어든다).
    다음 회차(다시 깨어날 때)에 새로 찾는다.

검출 결과의 박스는 입력 이미지(기본 영역) 기준으로 되돌려서 내보낸다.
그래서 FSM의 ROI, 감지 근거 사진(evidence)은 따로 바꿀 것이 없다.

설정 예 (config/field/node_a.yaml):
    model:
      name: window_band
      options:
        window_weights: yoloModels/side_v2_yolo26n_320x640.onnx
        band_weights:   yoloModels/yolo26n_coco_192x640.onnx
        full_weights:   yoloModels/yolo26n_coco_320x640.onnx    # 또는 full_weights 대신 fallback_y: 128
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass

from psafe.common.packets import Detection, FrameDetections, FramePacket
from psafe.node.detectors.detector_api import DETECTORS, Detector
from psafe.node.detectors.yolo_onnx import YoloOnnxDetector

log = logging.getLogger("psafe.detector.window_band")


@dataclass(frozen=True)
class Band:
    """사람 모델에 넣을 띠: 입력 이미지의 세로 [y0, y0+h) 행, 가로 전체. 픽셀."""
    y0: int
    h: int
    window: tuple[int, int, int, int] | None   # 찾은 창문 (x1, y1, x2, y2) 입력 이미지 픽셀. 고정 띠면 None
    conf: float


def choose_band(windows: list[tuple[float, tuple[float, float, float, float]]], img_w: int, img_h: int,
                band_h: int, margin: float) -> Band | None:
    """한 장에서 찾은 창문 박스들(신뢰도, 정규화 xyxy) -> 띠. 없거나 띠에 안 들어가면 None.

    여러 조각(사람이 창문 가운데를 가린 경우 등)은 하나로 합친다.
    창문 위아래로 창문 높이 x margin씩 여유를 두고, 그 가운데에 띠를 맞춘다.
    여유를 둔 창문이 띠 높이보다 크면 띠로는 다 못 보므로 None (기본 영역 사용).
    """
    if not windows:
        return None
    x1 = min(b[0] for _, b in windows) * img_w
    y1 = min(b[1] for _, b in windows) * img_h
    x2 = max(b[2] for _, b in windows) * img_w
    y2 = max(b[3] for _, b in windows) * img_h
    pad = (y2 - y1) * margin
    top, bottom = y1 - pad, y2 + pad
    if bottom - top > band_h or band_h > img_h:
        return None
    center = (top + bottom) / 2
    y0 = int(round(center - band_h / 2))
    y0 = max(0, min(y0, img_h - band_h))
    return Band(y0, band_h, (int(x1), int(y1), int(x2), int(y2)), max(c for c, _ in windows))


@DETECTORS.register("window_band")
class WindowBandDetector(Detector):
    def __init__(
        self,
        window_weights: str,                  # 창문 모델 (side_v2, 클래스 side_window). 입력은 모델에서 읽음
        band_weights: str,                    # 창문을 찾았을 때 사람 모델 (640x192)
        full_weights: str | None = None,      # 창문을 못 찾았을 때 사람 모델 (640x320). fallback_y를 쓰면 필요 없음
        window_class: str = "side_window",
        window_conf: float = 0.30,            # 이 신뢰도 이상인 창문 박스만 쓴다 (12/08 시험: 0.3에서 F1 최고)
        window_frames: int = 3,               # 회차 시작 때 창문을 찾아 보는 장수 (가장 확실한 장을 고른다)
        margin: float = 0.15,                 # 창문 위아래 여유 (창문 높이 대비)
        conf_threshold: float = 0.20,         # 사람 검출 (yolo_onnx와 같은 뜻)
        iou_threshold: float = 0.45,
        classes: list[str] | None = None,     # 사람 모델에서 남길 클래스 (현장: [person])
        class_map: dict[str, str] | None = None,
        threads: int = 3,
        fallback_y: int | None = None,        # 창문을 못 찾았을 때 쓸 고정 띠의 위쪽 y (입력 이미지 픽셀). None = 기본 모델
        _factory=None,                        # 시험용: (weights, conf, classes, class_map) -> Detector
    ):
        if not 0.0 < window_conf <= 1.0:
            raise ValueError("window_conf must be in (0, 1]")
        if window_frames < 1:
            raise ValueError("window_frames must be >= 1")
        if not 0.0 <= margin <= 1.0:
            raise ValueError("margin must be in [0, 1]")
        if fallback_y is None and not full_weights:
            raise ValueError("window_band: set full_weights or fallback_y (what to use when no window is found)")
        if fallback_y is not None and (isinstance(fallback_y, bool) or not isinstance(fallback_y, int)
                                       or fallback_y < 0):
            raise ValueError("fallback_y must be an integer >= 0 (pixel row in the cropped image)")
        make = _factory or (lambda w, conf, cls, cmap: YoloOnnxDetector(
            weights=w, conf_threshold=conf, iou_threshold=iou_threshold, classes=cls, class_map=cmap,
            threads=threads))
        self.window_model = make(window_weights, window_conf, [window_class], None)
        self.band_model = make(band_weights, conf_threshold, classes, class_map)
        self.fallback_y = fallback_y
        # 고정 띠를 쓰면 기본 모델은 만들지도 읽지도 않는다 (Pi 메모리·시작 시간)
        self.full_model = make(full_weights, conf_threshold, classes, class_map) if fallback_y is None else None
        self.window_class = window_class
        self.window_conf = window_conf
        self.window_frames = window_frames
        self.margin = margin
        self.name = (f"window_band:{band_weights}|{full_weights}" if fallback_y is None
                     else f"window_band:{band_weights}|fixed@{fallback_y}")
        self.band: Band | None = None
        self._tries = 0                       # 이번 회차에 창문을 찾아 본 장수
        self._best: Band | None = None
        self.stats = {"sessions": 0, "found": 0, "not_found": 0}

    # ---- 생명주기 ----

    @property
    def _models(self):
        return tuple(m for m in (self.window_model, self.band_model, self.full_model) if m is not None)

    def load(self) -> None:
        for m in self._models:
            m.load()
        bh, bw = self._hw(self.band_model)
        self._band_ratio = bh / bw            # 띠 높이 / 너비 (640x192 -> 0.3)
        if self.full_model is not None:
            fh, fw = self._hw(self.full_model)
            log.info("window_band: window model, band %dx%d, full %dx%d, window_frames %d",
                     bw, bh, fw, fh, self.window_frames)
        else:
            log.info("window_band: window model, band %dx%d, no window -> fixed band from y %d, window_frames %d",
                     bw, bh, self.fallback_y, self.window_frames)
        self.reset()

    def warmup(self) -> None:
        for m in self._models:
            m.warmup()

    def close(self) -> None:
        for m in self._models:
            m.close()

    def reset(self) -> None:
        """새 회차: 창문을 다시 찾는다 (노드가 깨어날 때 ActivityGate가 부른다)."""
        self.band = None
        self._tries = 0
        self._best = None
        self.stats["sessions"] += 1

    @property
    def searching(self) -> bool:
        return self._tries < self.window_frames

    def current_band(self, w: int, h: int) -> Band | None:
        """지금 사람 모델에 넣는 띠: 찾은 창문 띠, 없으면 고정 띠(fallback_y), 그것도 없으면 None(기본 영역 전체)."""
        if self.band is not None:
            return self.band
        if self.fallback_y is None:
            return None
        bh = self._band_height(w, h)
        return Band(max(0, min(self.fallback_y, h - bh)), bh, None, 0.0)

    # ---- 추론 ----

    def predict(self, pkt: FramePacket) -> FrameDetections:
        t0 = time.perf_counter()
        img = pkt.image
        h, w = img.shape[:2]
        if self.searching:
            self._search_window(pkt, w, h)
        b = self.current_band(w, h)
        if b is None:
            dets = self.full_model.predict(pkt)
            objs, mode = dets.objects, "full"
        else:
            sub = FramePacket(pkt.seq, pkt.timestamp, pkt.source_id, img[b.y0:b.y0 + b.h], pkt.meta)
            dets = self.band_model.predict(sub)
            kind = "band" if b.window is not None else "fixed"
            objs, mode = tuple(self._to_full(o, b, h) for o in dets.objects), f"{kind}@{b.y0}"
        infer_ms = (time.perf_counter() - t0) * 1000
        return FrameDetections(pkt.seq, pkt.timestamp, tuple(objs), f"window_band:{mode}", infer_ms)

    def _search_window(self, pkt: FramePacket, w: int, h: int) -> None:
        self._tries += 1
        found = self.window_model.predict(pkt).objects
        wins = [(o.conf, o.bbox) for o in found if o.cls == self.window_class and o.conf >= self.window_conf]
        cand = choose_band(wins, w, h, self._band_height(w, h), self.margin)
        if cand is not None and (self._best is None or cand.conf > self._best.conf):
            self._best = cand
        if self.searching:
            return
        # 찾아 볼 장수를 다 채웠다: 이번 회차의 띠를 정한다
        self.band = self._best
        if self.band is None:
            self.stats["not_found"] += 1
            fb = self.current_band(w, h)
            if fb is None:
                log.info("window not found in %d frame(s) -> full input %dx%d for this session",
                         self.window_frames, w, h)
            else:
                log.info("window not found in %d frame(s) -> fixed band y %d..%d of %dx%d for this session",
                         self.window_frames, fb.y0, fb.y0 + fb.h, w, h)
        else:
            self.stats["found"] += 1
            b = self.band
            log.info("window %s conf %.2f -> band y %d..%d of %dx%d", b.window, b.conf, b.y0, b.y0 + b.h, w, h)

    def _band_height(self, w: int, h: int) -> int:
        return min(h, int(round(w * self._band_ratio)))

    @staticmethod
    def _to_full(o: Detection, b: Band, h: int) -> Detection:
        x1, y1, x2, y2 = o.bbox
        return Detection(o.cls, o.conf, (x1, (b.y0 + y1 * b.h) / h, x2, (b.y0 + y2 * b.h) / h))

    @staticmethod
    def _hw(m) -> tuple[int, int]:
        hw = getattr(m, "_hw", None)
        if not hw:
            raise ValueError(f"{getattr(m, 'weights', m)}: input size unknown after load()")
        return int(hw[0]), int(hw[1])
