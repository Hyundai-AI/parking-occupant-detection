"""전처리: 동결 구간(수십~수백 장)에서 YOLO에 넣을 프레임을 고른다. 순수 로직 (V2_FINAL_DESIGN §5.2).

Pi 4에서 nano 640은 장당 약 470 ms다. 동결 구간 전부를 추론할 수 없으므로 k장(기본 8)만 고른다.

    1. 구간을 시간으로 n등분한다 (기본 4). 한 순간(예: 문이 열린 0.5초)에 k장이 몰리지 않게
    2. 각 프레임 점수 = 선명도 순위 × sharpness_weight + 움직임 순위 × (1 - sharpness_weight)
         - 순위(0~1)로 바꾸는 이유: 라플라시안 분산·차분 값의 크기는 장면·조명마다 달라 그대로 더할 수 없다
         - 선명도: 흔들려 흐린 프레임 제외.  움직임: 사람이 움직이는 순간(하차)을 우선
    3. 칸마다 k/n장씩 점수 높은 순으로 고른다. 이미 고른 프레임(칸 경계 너머 포함)과 min_gap_s 이상 떨어져야 한다
       (거의 같은 연속 두 장을 고르지 않게)
    4. 빈 칸이 있거나 간격 조건 때문에 덜 고른 몫은 전체에서 점수 순으로 채운다.
       먼저 간격 조건을 지키며 채우고, 그래도 모자라면 간격 조건 없이 채운다 (장 수 우선)
    칸 수가 k보다 많으면 k칸으로 줄인다 (몫이 0인 칸이 생기지 않게)

select_uniform()은 비교 기준이다: 실시간 추론(예: 4 fps)이 같은 구간에서 봤을 프레임을 흉내 낸다
(5단위 psafe_lab에서 "선별 8장 vs 실시간 12장" 비교, V2_FINAL_DESIGN §5.4 관문 1).
"""

import math
from collections.abc import Sequence
from dataclasses import dataclass

from psafe_v2.recording.buffer import BufferedFrame
from psafe_v2.recording.motion import TIME_EPS


@dataclass(frozen=True, slots=True)
class Selected:
    frame: BufferedFrame
    bucket: int         # 몇 번째 시간 칸 (0부터). 채우기로 고른 프레임도 자기 시각의 칸 번호
    score: float        # 0~1


def _ranks(values: Sequence[float]) -> list[float]:
    """값 -> 0~1 순위 (같은 값은 평균 순위). 1장이면 1.0."""
    n = len(values)
    if n == 1:
        return [1.0]
    order = sorted(range(n), key=lambda i: values[i])
    ranks = [0.0] * n
    i = 0
    while i < n:
        j = i
        while j + 1 < n and values[order[j + 1]] == values[order[i]]:
            j += 1
        r = (i + j) / 2 / (n - 1)
        for k in range(i, j + 1):
            ranks[order[k]] = r
        i = j + 1
    return ranks


def scores(frames: Sequence[BufferedFrame], sharpness_weight: float) -> list[float]:
    sharp = _ranks([f.sharpness for f in frames])
    motion = _ranks([f.motion for f in frames])
    return [sharpness_weight * s + (1 - sharpness_weight) * m for s, m in zip(sharp, motion)]


def bucket_of(t: float, t0: float, span: float, n: int) -> int:
    if span <= 0:
        return 0
    return max(0, min(n - 1, int((t - t0) / span * n)))


def select_keyframes(
    frames: Sequence[BufferedFrame],
    k: int = 8,
    buckets: int = 4,
    sharpness_weight: float = 0.7,
    min_gap_s: float = 0.2,
) -> list[Selected]:
    """촬영 시각 순으로 정렬된 결과. 프레임이 k장 이하면 전부."""
    if k < 1 or buckets < 1 or not 0.0 <= sharpness_weight <= 1.0 or min_gap_s < 0:
        raise ValueError("k >= 1, buckets >= 1, 0 <= sharpness_weight <= 1, min_gap_s >= 0")
    if not frames:
        return []
    buckets = min(buckets, k)
    frames = sorted(frames, key=lambda f: f.timestamp)
    sc = scores(frames, sharpness_weight)
    t0, span = frames[0].timestamp, frames[-1].timestamp - frames[0].timestamp
    which = [bucket_of(f.timestamp, t0, span, buckets) for f in frames]
    if len(frames) <= k:
        return [Selected(f, b, s) for f, b, s in zip(frames, which, sc)]

    # 점수 높은 순, 같으면 이른 프레임 먼저 (결과가 매번 같도록)
    by_score = sorted(range(len(frames)), key=lambda i: (-sc[i], frames[i].timestamp))
    quota = [k // buckets + (1 if b < k % buckets else 0) for b in range(buckets)]
    chosen: set[int] = set()

    def spaced(i: int) -> bool:
        t = frames[i].timestamp
        return all(abs(t - frames[j].timestamp) >= min_gap_s - TIME_EPS for j in chosen)

    for i in by_score:                                         # 1단계: 칸별 몫 + 간격 조건
        b = which[i]
        if quota[b] > 0 and spaced(i):
            chosen.add(i)
            quota[b] -= 1

    for need_gap in (True, False):                             # 2단계: 남은 몫 (간격 지키며 -> 장 수 우선)
        for i in by_score:
            if len(chosen) >= k:
                break
            if i not in chosen and (not need_gap or spaced(i)):
                chosen.add(i)

    return [Selected(frames[i], which[i], sc[i]) for i in sorted(chosen)]


def select_uniform(frames: Sequence[BufferedFrame], fps: float) -> list[BufferedFrame]:
    """비교 기준: 실시간 추론이 fps 속도로 처리했다면 본 프레임들.
    시각 t0, t0 + 1/fps, ...마다 그 시각 이후 첫 프레임을 고른다 (같은 프레임은 한 번만)."""
    if fps <= 0:
        raise ValueError("fps must be > 0")
    if not frames:
        return []
    frames = sorted(frames, key=lambda f: f.timestamp)
    out: list[BufferedFrame] = []
    step = 1.0 / fps
    t0, t_end = frames[0].timestamp, frames[-1].timestamp
    i = 0
    for n in range(math.floor((t_end - t0) / step + TIME_EPS) + 1):
        due = t0 + n * step
        while i < len(frames) and frames[i].timestamp < due - TIME_EPS:
            i += 1
        if i == len(frames):
            break
        if not out or out[-1] is not frames[i]:
            out.append(frames[i])
    return out
