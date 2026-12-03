"""psafe_v2 3단위: 전처리 (동결 구간에서 분석할 프레임 선별)."""

import pytest

from psafe.common.config import ConfigError
from psafe_v2.analysis.select import _ranks, bucket_of, select_keyframes, select_uniform
from psafe_v2.config import AnalysisConfig, parse_v2_config
from psafe_v2.recording.buffer import BufferedFrame


def fr(t, sharp=1.0, motion=1.0, seq=None):
    return BufferedFrame(seq if seq is not None else round(t * 1000), t, b"j", 64, 48, motion, sharp)


def frames_15fps(seconds, sharp=lambda i: 1.0, motion=lambda i: 1.0):
    n = round(seconds * 15)
    return [fr(i / 15, sharp(i), motion(i), seq=i) for i in range(n)]


# ---- 순위 · 칸 ------------------------------------------------------------------

def test_ranks_scale_free_and_ties_averaged():
    assert _ranks([10, 1000, 20]) == [0.0, 1.0, 0.5]
    assert _ranks([5, 5, 9]) == [0.25, 0.25, 1.0]
    assert _ranks([3.0]) == [1.0]


def test_bucket_of_edges():
    assert [bucket_of(t, 0.0, 4.0, 4) for t in (0.0, 0.99, 1.0, 3.99, 4.0)] == [0, 0, 1, 3, 3]
    assert bucket_of(5.0, 5.0, 0.0, 4) == 0                # 구간 길이 0


# ---- 선별 -----------------------------------------------------------------------

def test_few_frames_returns_all_in_time_order():
    fs = [fr(0.3), fr(0.1), fr(0.2)]
    assert [s.frame.timestamp for s in select_keyframes(fs, k=8)] == [0.1, 0.2, 0.3]


def test_empty_input():
    assert select_keyframes([], k=8) == []


def test_picks_k_spread_over_time_buckets():
    sel = select_keyframes(frames_15fps(8.0), k=8, buckets=4)       # 8초 -> 칸당 2초
    assert len(sel) == 8
    assert [s.bucket for s in sel] == [0, 0, 1, 1, 2, 2, 3, 3]
    ts = [s.frame.timestamp for s in sel]
    assert ts == sorted(ts)


def test_prefers_sharp_frames_and_skips_blurred():
    # 4~5초 구간만 흐림(선명도 낮음). 같은 칸 안에서는 선명한 프레임을 고른다
    blurred = set(range(60, 75))
    sel = select_keyframes(frames_15fps(8.0, sharp=lambda i: 0.1 if i in blurred else 1.0 + i % 7),
                           k=8, buckets=4)
    assert not any(s.frame.seq in blurred for s in sel)


def test_motion_breaks_ties_between_equally_sharp_frames():
    # 선명도는 모두 같고, 칸 0에서 움직임이 큰 두 프레임(seq 5, 20)이 뽑혀야 한다
    sel = select_keyframes(frames_15fps(8.0, motion=lambda i: 50.0 if i in (5, 20) else 1.0), k=8, buckets=4)
    assert {s.frame.seq for s in sel if s.bucket == 0} == {5, 20}


def test_min_gap_avoids_near_duplicate_pair_in_same_bucket():
    # 칸 0의 최고 점수 두 장이 바로 붙어 있으면(1/15 s) 두 번째는 0.2 s 떨어진 차선으로 바꾼다
    sel = select_keyframes(frames_15fps(8.0, sharp=lambda i: 100.0 if i in (10, 11) else 1.0 + i % 5),
                           k=8, buckets=4, min_gap_s=0.2)
    b0 = sorted(s.frame.timestamp for s in sel if s.bucket == 0)
    assert len(b0) == 2 and b0[1] - b0[0] >= 0.2 - 1e-9
    assert any(s.frame.seq == 10 for s in sel)


def test_empty_bucket_quota_is_filled_from_other_buckets():
    # 움직임 저장 구간이 둘로 나뉨: 0~1 s, 7~8 s (가운데 칸 1·2는 비어 있음) -> 그래도 8장
    fs = [f for f in frames_15fps(8.0) if f.timestamp < 1.0 or f.timestamp >= 7.0]
    sel = select_keyframes(fs, k=8, buckets=4)
    assert len(sel) == 8 and {s.bucket for s in sel} == {0, 3}


def test_deterministic():
    fs = frames_15fps(6.0, sharp=lambda i: (i * 37) % 11, motion=lambda i: (i * 13) % 7)
    a = select_keyframes(fs, k=8, buckets=4)
    b = select_keyframes(list(reversed(fs)), k=8, buckets=4)
    assert [s.frame.seq for s in a] == [s.frame.seq for s in b]


@pytest.mark.parametrize("kw", [dict(k=0), dict(buckets=0), dict(sharpness_weight=1.5), dict(min_gap_s=-1)])
def test_bad_params(kw):
    with pytest.raises(ValueError):
        select_keyframes([fr(0.0)], **kw)


# ---- 비교 기준: 실시간 fps 흉내 ----------------------------------------------------------

def test_uniform_4fps_over_3s_of_15fps_gives_12_frames():
    sel = select_uniform(frames_15fps(3.0), fps=4.0)        # 0.00 ~ 2.93 s
    assert len(sel) == 12
    gaps = [b.timestamp - a.timestamp for a, b in zip(sel, sel[1:])]
    assert all(0.2 - 1e-9 <= g <= 0.27 for g in gaps)   # 15 fps 격자 위라 0.2 또는 0.267 s


def test_uniform_does_not_repeat_frames_across_gaps():
    fs = [fr(0.0, seq=0), fr(2.0, seq=1)]                     # 2초 공백
    assert [f.seq for f in select_uniform(fs, fps=4.0)] == [0, 1]


def test_uniform_bad_fps():
    with pytest.raises(ValueError):
        select_uniform([fr(0.0)], 0)


# ---- 설정 -----------------------------------------------------------------------

def test_analysis_config_defaults_match_design():
    assert parse_v2_config({}).analysis == AnalysisConfig(8, 4, 0.7, 0.2)


@pytest.mark.parametrize("bad", [
    {"analysis": {"select_k": 0}},
    {"analysis": {"select_buckets": 2.5}},
    {"analysis": {"sharpness_weight": 1.2}},
    {"analysis": {"min_gap_s": float("nan")}},
    {"analysis": {"typo": 1}},
])
def test_bad_analysis_config(bad):
    with pytest.raises(ConfigError):
        parse_v2_config(bad)


# ---- 3단위 리뷰 반영 ---------------------------------------------------------------

def test_min_gap_applies_across_bucket_boundary():
    # 칸 0 끝(1.93 s)과 칸 1 시작(2.0 s)이 최고 점수여도 둘 다 고르지 않는다 (8초 / 4칸 = 2초씩)
    top = {29, 30}
    sel = select_keyframes(frames_15fps(8.0, sharp=lambda i: 100.0 if i in top else 1.0 + i % 5), k=8, buckets=4)
    ts = sorted(s.frame.timestamp for s in sel)
    assert all(b - a >= 0.2 - 1e-9 for a, b in zip(ts, ts[1:]))
    assert len({29, 30} & {s.frame.seq for s in sel}) == 1


def test_fill_respects_gap_first_then_relaxes():
    # 칸 1·2가 비어 몫 4장을 채울 때도 먼저 간격 조건을 지킨다 (프레임이 충분하면)
    fs = [f for f in frames_15fps(8.0) if f.timestamp < 1.0 or f.timestamp >= 7.0]
    ts = sorted(s.frame.timestamp for s in select_keyframes(fs, k=8, buckets=4))
    assert all(b - a >= 0.2 - 1e-9 for a, b in zip(ts, ts[1:]))
    # 프레임이 촘촘해 간격을 못 지키면 장 수가 우선
    dense = [fr(i / 100, seq=i) for i in range(20)]           # 0.2초 안에 20장
    assert len(select_keyframes(dense, k=8, buckets=4)) == 8


def test_more_buckets_than_k_is_clamped():
    sel = select_keyframes(frames_15fps(8.0), k=3, buckets=10)
    assert len(sel) == 3 and len({s.bucket for s in sel}) == 3


def test_bucket_of_clamps_below_start():
    assert bucket_of(-1.0, 0.0, 4.0, 4) == 0
