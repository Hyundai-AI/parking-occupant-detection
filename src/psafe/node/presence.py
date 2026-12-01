"""RGB 노드용 "무언가 들어왔다" 감지 (화면 변화 기반 차량 존재, DEC-012 car_present 대체 수단).

차 검출 모델(COCO car·truck·bus) 없이 car_present를 만든다. 차인지 사람인지 짐인지 가리지 않고
**비어 있는 입구 배경과 달라진 것**이 car_roi 안에 충분히 보이면 "무언가 있음"으로 본다.
검사 사이클(hub/cycle.py)에서 car_present는 "검사를 시작할 근거"이므로, 넉넉히(오탐 쪽으로) 잡는다.

    배경    처음 warmup_frames장을 평균해 "빈 입구" 배경을 만든다 (그동안은 None = 모름).
            그 뒤에는 **비어 있다고 판단될 때만** learn_s 시간상수로 천천히 따라간다 (조명 변화 흡수).
            무언가 있는 동안은 배경을 고정한다 -> 들어와서 멈춰 선 차도 계속 "있음"으로 남는다.
    판정    회색조로 줄인 프레임과 배경의 차이가 diff(밝기 0..255)보다 큰 화소가
            car_roi 화소의 area 비율 이상이면 "변화 있음".
    유지    마지막 "변화 있음" 뒤 hold_s 동안은 계속 "있음" (넉넉히 잡기). 문이 열리고 닫히거나
            사람이 잠깐 가려도 존재가 끊기지 않게 한다.

알려진 한계: 무언가 있는 동안 조명이 크게 바뀌면 배경이 따라가지 못해 "있음"이 계속될 수 있다.
그 경우 사이클이 STANDBY로 돌아가지 않을 뿐(허가는 여전히 안전 코어 EMPTY + 퇴장 교차검증이 필요),
허가 쪽으로 틀리지는 않는다.
"""

from dataclasses import dataclass

import cv2
import numpy as np


@dataclass(frozen=True, slots=True)
class PresenceSample:
    present: bool | None       # None = 아직 배경을 만드는 중(또는 프레임 없음)
    changed_ratio: float       # car_roi 화소 중 배경과 달라진 비율 (측정·튜닝용)


class ChangePresence:
    def __init__(
        self,
        roi: list[list[float]],
        diff: float = 25.0,
        area: float = 0.02,
        hold_s: float = 10.0,
        learn_s: float = 30.0,
        warmup_frames: int = 15,
        scale_width: int = 160,
    ):
        self.roi = [(float(x), float(y)) for x, y in roi]
        self.diff, self.area, self.hold_s, self.learn_s = diff, area, hold_s, learn_s
        self.warmup_frames, self.scale_width = warmup_frames, scale_width
        self._bg: np.ndarray | None = None        # float32 회색조 배경
        self._mask: np.ndarray | None = None      # car_roi 마스크 (bool)
        self._shape: tuple[int, int] | None = None
        self._warm: list[np.ndarray] = []
        self._last_change_t: float | None = None
        self._last_t: float | None = None

    def _prepare(self, image: np.ndarray) -> np.ndarray:
        gray = image if image.ndim == 2 else cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        h, w = gray.shape[:2]
        sw = min(self.scale_width, w)
        sh = max(1, round(h * sw / w))
        small = cv2.resize(gray, (sw, sh), interpolation=cv2.INTER_AREA) if (sw, sh) != (w, h) else gray
        small = cv2.GaussianBlur(small, (5, 5), 0)
        return small.astype(np.float32)

    def _build_mask(self, shape: tuple[int, int]) -> np.ndarray:
        h, w = shape
        pts = np.array([[round(x * (w - 1)), round(y * (h - 1))] for x, y in self.roi], np.int32)
        m = np.zeros((h, w), np.uint8)
        cv2.fillPoly(m, [pts], 1)
        return m.astype(bool)

    def reset(self) -> None:
        """배경을 버리고 다시 만든다 (카메라가 바뀌었거나 다시 시작할 때)."""
        self._bg = self._mask = self._shape = None
        self._warm = []
        self._last_change_t = self._last_t = None

    def update(self, image: np.ndarray | None, ts: float) -> PresenceSample:
        if image is None:
            return PresenceSample(None, 0.0)
        frame = self._prepare(image)
        if self._shape != frame.shape:            # 첫 프레임이거나 해상도가 바뀜 -> 처음부터
            self.reset()
            self._shape = frame.shape
            self._mask = self._build_mask(frame.shape)

        if self._bg is None:
            self._warm.append(frame)
            self._last_t = ts
            if len(self._warm) < self.warmup_frames:
                return PresenceSample(None, 0.0)
            self._bg = np.mean(self._warm, axis=0).astype(np.float32)
            self._warm = []
            return PresenceSample(False, 0.0)

        assert self._mask is not None
        changed = np.abs(frame - self._bg) > self.diff
        n = int(self._mask.sum())
        ratio = float(changed[self._mask].sum()) / n if n else 0.0
        if ratio >= self.area:
            self._last_change_t = ts
        present = self._last_change_t is not None and ts - self._last_change_t <= self.hold_s

        if not present and self.learn_s > 0:      # 비어 있을 때만 배경을 천천히 따라감
            dt = max(0.0, ts - (self._last_t if self._last_t is not None else ts))
            alpha = min(1.0, dt / self.learn_s)
            if alpha > 0:
                cv2.accumulateWeighted(frame, self._bg, alpha)
        self._last_t = ts
        return PresenceSample(present, ratio)
