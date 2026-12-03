"""저장할 프레임 고르기 (순수 로직: 입출력 없음, 시각은 프레임 촬영 시각을 쓴다).

카메라는 대기 중에도 계속 찍는다 (psafe.node.pipeline.ActivityGate). 그중 "움직임이 있는 구간"만
저장하면 문 열림·하차 장면은 남고, 아무도 없는 긴 대기 시간은 메모리를 쓰지 않는다.

    점수   = 연속 두 프레임의 축소 흑백 평균 절대 차분 (0~255). psafe.node.health와 같은 방식
    움직임 = 점수 >= motion_threshold
    저장   = 마지막 움직임 뒤 tail_s 안이고, 직전 저장 뒤 최소 간격(1/max_fps, 허용 오차 아래 참고)이 지났을 때

tail_s가 필요한 이유: 사람이 문 앞에서 잠깐 멈추면 점수가 떨어진다. 그 프레임을 버리면 시간 공백이 생겨
나중에 ExitTracker가 트랙을 잃는다 (track_ttl_s 1.0 s, V2_PIVOT_DESIGN_PROPOSAL R2 Q3).

간격 허용 오차(INTERVAL_SLACK): 실제 카메라 간격은 조금씩 흔들린다. 30 fps에서 두 프레임이 66.0 ms로 오면
1/15 s(66.7 ms)에 못 미쳐 한 장을 더 건너뛰고 실효 10 fps가 된다. 그래서 최소 간격의 75%만 지나면 저장한다.
대가: 입력이 max_fps의 2배보다 훨씬 빠르면(예: 60 fps 입력) 저장 속도가 max_fps를 최대 1/0.75배까지 넘을 수 있다.

방어: 빈 프레임·촬영 시각이 거꾸로 온 프레임은 저장하지 않고 상태도 바꾸지 않는다
(capture 스레드에서 돌므로 예외로 노드를 죽이지 않는다. psafe.node.health도 빈 프레임을 같은 이유로 막는다).
"""

import math
from dataclasses import dataclass

import cv2
import numpy as np

# 실수 시각 비교 허용 오차 (psafe.node.fsm.TIME_EPS와 같은 이유: 1/15 s 간격이 반올림으로 빠지지 않게)
TIME_EPS = 1e-6
INTERVAL_SLACK = 0.25        # 최소 간격의 이 비율만큼 일찍 와도 저장한다 (카메라 간격 흔들림)


def small_gray(img: np.ndarray, small_side: int) -> np.ndarray:
    """긴 변이 small_side 근처가 되도록 일정 간격으로 픽셀을 뽑은 흑백(float32).
    640x480 -> 160x120, 1280x960 -> 160x120. resize보다 훨씬 싸다 (capture 스레드에서 호출)."""
    h, w = img.shape[:2]
    step = max(1, math.ceil(max(h, w) / small_side))
    sub = img[::step, ::step]
    if sub.ndim == 3:
        return sub.astype(np.float32).mean(axis=2)
    return sub.astype(np.float32)


def sharpness(gray: np.ndarray) -> float:
    """선명도 = 라플라시안 분산. 흔들려 흐린 프레임일수록 작다. 선별(3단위)에서 쓴다."""
    return float(cv2.Laplacian(gray, cv2.CV_32F).var())


@dataclass(frozen=True, slots=True)
class GateResult:
    keep: bool          # 이 프레임을 저장할까
    motion: float       # 직전 프레임 대비 차분 점수 (첫 프레임·크기 변경 시 0)
    sharpness: float    # 0 = 계산하지 않음 (keep=False인 프레임은 계산을 생략한다)
    moving: bool        # 점수가 임계값 이상이었나 (튜닝 로그용)


SKIP = GateResult(False, 0.0, 0.0, False)


class MotionGate:
    def __init__(self, small_side: int, threshold: float, tail_s: float, max_fps: float):
        if small_side < 1 or max_fps <= 0 or tail_s < 0 or threshold < 0:
            raise ValueError("small_side >= 1, max_fps > 0, tail_s >= 0, threshold >= 0")
        self.small_side = small_side
        self.threshold = threshold
        self.tail_s = tail_s
        self.min_interval = 1.0 / max_fps
        self.reset()

    def reset(self) -> None:
        self._prev: np.ndarray | None = None
        self._active_until = -math.inf     # 이 시각까지 저장 구간
        self._last_kept = -math.inf
        self._last_ts = -math.inf

    def step(self, img: np.ndarray | None, timestamp: float) -> GateResult:
        if img is None or img.size == 0 or timestamp < self._last_ts:
            return SKIP
        self._last_ts = timestamp
        small = small_gray(img, self.small_side)
        prev, self._prev = self._prev, small
        score = float(np.abs(small - prev).mean()) if prev is not None and prev.shape == small.shape else 0.0

        moving = score >= self.threshold and prev is not None
        if moving:
            self._active_until = max(self._active_until, timestamp + self.tail_s)
        in_window = timestamp <= self._active_until + TIME_EPS
        spaced = timestamp - self._last_kept >= self.min_interval * (1 - INTERVAL_SLACK) - TIME_EPS
        keep = in_window and spaced
        if keep:
            self._last_kept = timestamp
        return GateResult(keep, score, sharpness(small) if keep else 0.0, moving)
