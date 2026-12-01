"""RGB 노드용 차량 존재 + 출구 양방향(exit_total/enter_total) 추적기 (psafe.node.exit_tracker) 테스트 (DEC-012)."""

import pytest

from psafe.common.config import ConfigError
from psafe.node.config import ExitTrackerConfig, load_config, parse_config
from psafe.common.packets import Detection, FrameDetections
from psafe.node.exit_tracker import ExitTracker


def dets(objs: list[Detection], t: float, seq: int = 1) -> FrameDetections:
    return FrameDetections(seq=seq, timestamp=t, objects=tuple(objs), model_name="m", infer_ms=10.0)


def box(cx: float, cy: float, w: float = 0.1, h: float = 0.2) -> tuple[float, float, float, float]:
    return (cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2)


def test_car_present_checks_class_conf_and_roi():
    et = ExitTracker(ExitTrackerConfig(
        car_classes=["car", "truck"],
        car_conf_low=0.4,
        car_roi=[[0.2, 0.2], [0.8, 0.2], [0.8, 0.8], [0.2, 0.8]],
    ))
    assert et.step(dets([Detection("car", 0.3, box(0.5, 0.5))], 0.0)).car_present is False      # 신뢰도 미달
    assert et.step(dets([Detection("car", 0.8, box(0.05, 0.05, 0.04, 0.04))], 0.1)).car_present is False  # ROI 밖
    assert et.step(dets([Detection("truck", 0.6, box(0.5, 0.5))], 0.2)).car_present is True
    assert et.step(None).car_present is None                                                    # 카메라 이상 -> 모름


def test_exit_total_counts_distinct_people_monotonically():
    et = ExitTracker(ExitTrackerConfig(
        car_roi=[[0.1, 0.1], [0.9, 0.1], [0.9, 0.9], [0.1, 0.9]],
        exit_origin_roi=[[0.1, 0.2], [0.5, 0.2], [0.5, 0.8], [0.1, 0.8]],
        exit_axis="x", exit_line=0.5, exit_direction=1, exit_hysteresis=0.05,
        require_car_origin=True, max_match_dist=0.3, track_ttl_s=1.0,
    ))
    # 첫 번째 사람: 차량 문 영역(0.3) -> 출구선 바깥(0.58) -> +1
    assert et.step(dets([Detection("person", 0.8, box(0.3, 0.5))], 0.0)).exit_total == 0
    st1 = et.step(dets([Detection("person", 0.8, box(0.58, 0.5))], 0.2))
    assert (st1.exit_total, st1.enter_total) == (1, 0)
    # 두 번째 사람 (이전 트랙 만료 후): 0.3 -> 0.58 -> 누적 2
    assert et.step(dets([Detection("person", 0.8, box(0.3, 0.5))], 2.0)).exit_total == 1
    st2 = et.step(dets([Detection("person", 0.8, box(0.58, 0.5))], 2.2))
    assert (st2.exit_total, st2.enter_total) == (2, 0)
    # dets=None이어도 누적값 유지
    st_none = et.step(None)
    assert st_none.car_present is None and (st_none.exit_total, st_none.enter_total) == (2, 0)


def test_exit_line_jitter_net_count_stays_one():
    """🔴1 재현: 출구선(0.5) 근처 흔들림·왕복에도 순(net) 퇴장 인원은 1을 유지한다."""
    et = ExitTracker(ExitTrackerConfig(
        car_roi=[[0.1, 0.1], [0.9, 0.1], [0.9, 0.9], [0.1, 0.9]],
        exit_origin_roi=[[0.1, 0.2], [0.5, 0.2], [0.5, 0.8], [0.1, 0.8]],
        exit_axis="x", exit_line=0.5, exit_direction=1, exit_hysteresis=0.05,
        require_car_origin=True, max_match_dist=0.3,
    ))
    t = 0.0
    # 히스테리시스 구간(0.45..0.55) 안 흔들림 -> exit=0, enter=0
    for x in (0.30, 0.49, 0.51, 0.49, 0.51, 0.54, 0.46):
        st = et.step(dets([Detection("person", 0.8, box(x, 0.5))], t))
        assert (st.exit_total, st.enter_total) == (0, 0)
        t += 0.1

    # 바깥 경계(0.55) 넘음 -> exit=1, enter=0 (순 1)
    st = et.step(dets([Detection("person", 0.8, box(0.56, 0.5))], t))
    assert (st.exit_total, st.enter_total) == (1, 0)
    t += 0.1

    # 경계 근처(0.46..0.60)에서만 흔들릴 때는 추가 카운트 0
    for x in (0.49, 0.51, 0.58, 0.47, 0.60):
        st = et.step(dets([Detection("person", 0.8, box(x, 0.5))], t))
        assert (st.exit_total, st.enter_total) == (1, 0)
        t += 0.1

    # 완전히 차 문 쪽으로 들어갔다(0.40) 다시 나가기를(0.60) 반복해도 순(exit - enter)은 항상 1
    st = et.step(dets([Detection("person", 0.8, box(0.40, 0.5))], t))
    assert st.exit_total - st.enter_total == 0
    t += 0.1
    st = et.step(dets([Detection("person", 0.8, box(0.60, 0.5))], t))
    assert st.exit_total - st.enter_total == 1


def test_repro_ma_driver_round_trip_after_ttl_net_is_one():
    """🟠 [마] 재현: 운전자가 나간 뒤 1초 넘게 화면 밖에 있다 돌아와 짐을 챙겨 다시 나가도 순 인원은 1명이다."""
    et = ExitTracker(ExitTrackerConfig(
        car_roi=[[0.1, 0.1], [0.9, 0.1], [0.9, 0.9], [0.1, 0.9]],
        exit_origin_roi=[[0.2, 0.3], [0.5, 0.3], [0.5, 0.7], [0.2, 0.7]],
        exit_axis="x", exit_line=0.5, exit_direction=1, exit_hysteresis=0.05,
        require_car_origin=True, max_match_dist=0.3, track_ttl_s=1.0,
    ))
    # 1. 운전자 하차: 0.35 -> 0.60 (exit=1, enter=0, net=1)
    et.step(dets([Detection("person", 0.8, box(0.35, 0.5, 0.08, 0.15))], 0.0))
    st = et.step(dets([Detection("person", 0.8, box(0.60, 0.5, 0.08, 0.15))], 0.2))
    assert (st.exit_total, st.enter_total) == (1, 0)

    # 2. 2초 뒤(track_ttl_s 초과 -> 새 트랙) 짐 가지러 밖(0.65) -> 출구선(0.50) -> 차 문(0.35) 재진입 (enter=1, net=0)
    et.step(dets([Detection("person", 0.8, box(0.65, 0.5, 0.08, 0.15))], 2.5))
    et.step(dets([Detection("person", 0.8, box(0.50, 0.5, 0.08, 0.15))], 2.6))
    st = et.step(dets([Detection("person", 0.8, box(0.35, 0.5, 0.08, 0.15))], 2.7))
    assert (st.exit_total, st.enter_total) == (1, 1)

    # 3. 다시 하차: 0.35 -> 0.60 (exit=2, enter=1, 순 인원 = 2 - 1 = 1!)
    st = et.step(dets([Detection("person", 0.8, box(0.60, 0.5, 0.08, 0.15))], 2.9))
    assert (st.exit_total, st.enter_total) == (2, 1)
    assert st.exit_total - st.enter_total == 1


def test_repro_2b_and_2_tall_passersby_above_and_below_origin_roi_are_ignored():
    """🟠 [2]·[2b] 재현: node_rgb.yaml 기본 설정에서 세로로 긴 사람 박스의 머리나 상단이
    exit_origin_roi(y 0.3..0.7)에 겹쳐도, 발 위치(y2)가 영역 밖이면 퇴장·진입 모두 0명이다."""
    cfg = load_config("config/node_rgb.yaml")
    assert cfg.exit_tracker is not None and cfg.exit_tracker.exit_origin_roi is not None
    et = ExitTracker(cfg.exit_tracker)

    # [2b] 화면 아래쪽을 가로지르는 세로로 긴 행인: y1=0.60(차 문 영역과 겹침!), 발 y2=0.90(영역 밖)
    t = 0.0
    for x in (0.25, 0.42, 0.60, 0.42, 0.25):
        st = et.step(dets([Detection("person", 0.8, (x - 0.05, 0.60, x + 0.05, 0.90))], t))
        assert (st.exit_total, st.enter_total) == (0, 0)
        t += 0.1

    # [2] 화면 위쪽을 가로지르는 행인: 발 y2=0.25(영역 위쪽 밖) -> 양방향 모두 (0, 0)
    t = 2.0
    for x in (0.65, 0.45, 0.25, 0.45, 0.65):
        st = et.step(dets([Detection("person", 0.8, (x - 0.05, 0.02, x + 0.05, 0.25))], t))
        assert (st.exit_total, st.enter_total) == (0, 0)
        t += 0.1

    # 실제 탑승자: 발 위치 y2=0.55(exit_origin_roi [0.2..0.5 x 0.3..0.7] 내부)에서 출구선 통과 -> exit=1
    et.step(dets([Detection("person", 0.8, (0.30, 0.25, 0.40, 0.55))], 4.0))
    st = et.step(dets([Detection("person", 0.8, (0.53, 0.25, 0.63, 0.55))], 4.2))
    assert (st.exit_total, st.enter_total) == (1, 0)


def test_reentry_counts_even_when_origin_roi_reached_one_frame_after_line():
    """출구선 안쪽 경계(0.44)를 넘은 뒤 다음 프레임에 exit_origin_roi(0.35)에 닿아도 enter_total이 올라간다."""
    et = ExitTracker(ExitTrackerConfig(
        car_roi=[[0.1, 0.1], [0.9, 0.1], [0.9, 0.9], [0.1, 0.9]],
        exit_origin_roi=[[0.15, 0.3], [0.40, 0.3], [0.40, 0.7], [0.15, 0.7]],
        exit_axis="x", exit_line=0.5, exit_direction=1, exit_hysteresis=0.05,
        require_car_origin=True, max_match_dist=0.3,
    ))
    et.step(dets([Detection("person", 0.8, box(0.65, 0.5, 0.04, 0.06))], 0.0))
    assert et.step(dets([Detection("person", 0.8, box(0.44, 0.5, 0.04, 0.06))], 0.1)).enter_total == 0
    assert et.step(dets([Detection("person", 0.8, box(0.35, 0.5, 0.04, 0.06))], 0.2)).enter_total == 1


def test_require_car_origin_false_counts_any_crossing():
    et = ExitTracker(ExitTrackerConfig(
        car_roi=[[0.1, 0.3], [0.55, 0.3], [0.55, 0.7], [0.1, 0.7]],
        exit_axis="x", exit_line=0.5, exit_direction=1, exit_hysteresis=0.05,
        require_car_origin=False, max_match_dist=0.3,
    ))
    assert et.step(dets([Detection("person", 0.8, box(0.3, 0.1, 0.06, 0.06))], 0.0)).exit_total == 0
    assert et.step(dets([Detection("person", 0.8, box(0.58, 0.1, 0.06, 0.06))], 0.2)).exit_total == 1
    assert et.step(dets([Detection("person", 0.8, box(0.3, 0.1, 0.06, 0.06))], 0.4)).enter_total == 1


def test_node_rgb_config_loads_and_validates():
    cfg = load_config("config/node_rgb.yaml")
    assert cfg.link is not None and cfg.link.node == "RGB"
    assert cfg.exit_tracker is not None and cfg.exit_tracker.exit_axis == "x"
    assert cfg.exit_tracker.exit_hysteresis == 0.05 and cfg.exit_tracker.require_car_origin is True
    assert cfg.exit_tracker.exit_origin_roi is not None

    base = {"source": {"name": "dummy"}, "model": {"name": "dummy"}}
    for bad in (
        {"exit_axis": "z"},
        {"exit_line": 0.0},
        {"exit_direction": 0},
        {"exit_hysteresis": -0.01},
        {"exit_line": 0.5, "exit_hysteresis": 0.5},
        {"car_roi": [[0, 0], [1, 1]]},
        {"exit_origin_roi": [[0, 0], [1, 1]]},
    ):
        with pytest.raises(ConfigError):
            parse_config({**base, "exit_tracker": bad})
