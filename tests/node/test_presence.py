"""RGB 노드의 화면 변화 기반 "무언가 들어왔다"(presence: change) 검사. 카메라 없이 합성 프레임으로."""

import numpy as np
import pytest

from psafe.common.packets import Detection, FrameDetections
from psafe.node.config import ConfigError, ExitTrackerConfig, parse_config
from psafe.node.exit_tracker import ExitTracker
from psafe.node.presence import ChangePresence

FULL = [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]]
LEFT_HALF = [[0.0, 0.0], [0.5, 0.0], [0.5, 1.0], [0.0, 1.0]]


def empty_frame(h=240, w=320, level=90, seed=0):
    rng = np.random.default_rng(seed)
    return np.clip(level + rng.normal(0, 2, (h, w, 3)), 0, 255).astype(np.uint8)


def with_block(img, x0, y0, x1, y1, value=220):
    out = img.copy()
    out[y0:y1, x0:x1] = value
    return out


def warm(p, frames=5, t0=0.0, dt=0.1):
    t = t0
    for i in range(frames):
        s = p.update(empty_frame(seed=i), t)
        t += dt
    return t, s


def make(**kw):
    kw.setdefault("warmup_frames", 5)
    return ChangePresence(kw.pop("roi", FULL), **kw)


def test_warmup_reports_unknown_then_empty():
    p = make()
    for i in range(4):
        assert p.update(empty_frame(seed=i), i * 0.1).present is None   # 배경을 만드는 동안 = 모름
    assert p.update(empty_frame(seed=4), 0.4).present is False


def test_object_entering_roi_is_present():
    p = make()
    t, _ = warm(p)
    s = p.update(with_block(empty_frame(seed=9), 60, 60, 260, 200), t)   # 화면의 약 35%
    assert s.present is True and s.changed_ratio > 0.3


def test_parked_object_stays_present_far_beyond_hold():
    # 들어와서 멈춘 차: 배경을 고정하므로 hold_s(1초)를 훨씬 넘겨도 계속 "있음"
    p = make(hold_s=1.0, learn_s=2.0)
    t, _ = warm(p)
    car = with_block(empty_frame(seed=9), 60, 60, 260, 200)
    for _ in range(200):                                   # 20초
        s = p.update(car, t)
        t += 0.1
    assert s.present is True


def test_leaving_keeps_present_for_hold_then_clears():
    p = make(hold_s=2.0)
    t, _ = warm(p)
    p.update(with_block(empty_frame(seed=9), 60, 60, 260, 200), t)
    left_at = t
    states = []
    for i in range(40):                                    # 떠난 뒤 4초
        t += 0.1
        states.append((t - left_at, p.update(empty_frame(seed=20 + i), t).present))
    assert all(present for dt, present in states if dt <= 2.0 - 1e-9)   # 넉넉히: hold 동안 유지
    assert all(not present for dt, present in states if dt > 2.0 + 1e-9)


def test_small_change_below_area_is_ignored():
    p = make(area=0.05)
    t, _ = warm(p)
    s = p.update(with_block(empty_frame(seed=9), 10, 10, 30, 30), t)    # 약 0.5%
    assert s.present is False and 0 < s.changed_ratio < 0.05


def test_change_outside_roi_is_ignored():
    p = make(roi=LEFT_HALF)
    t, _ = warm(p)
    s = p.update(with_block(empty_frame(seed=9), 200, 20, 320, 220), t)  # 오른쪽 절반에만 변화
    assert s.present is False


def test_slow_lighting_drift_is_learned_while_empty():
    p = make(learn_s=1.0, diff=25)
    t, _ = warm(p)
    for i in range(100):                                   # 10초 동안 밝기 90 -> 130 (천천히)
        level = 90 + 40 * i / 100
        s = p.update(empty_frame(level=level, seed=100 + i), t)
        t += 0.1
    assert s.present is False


def test_missing_image_is_unknown_and_resolution_change_restarts_background():
    p = make()
    t, _ = warm(p)
    assert p.update(None, t).present is None
    # 화면 비율이 바뀌면(축소 후 크기가 달라지면) 배경을 다시 만든다. 320x240과 160x120은 축소하면 같아서 그대로 둔다
    assert p.update(empty_frame(h=120, w=160), t).present is False
    assert p.update(empty_frame(h=200, w=160), t).present is None


# ---- ExitTracker 연결 ----------------------------------------------------------

def dets(ts, objs=()):
    return FrameDetections(0, ts, tuple(objs), "t", 1.0)


def test_exit_tracker_change_mode_uses_image_not_car_class():
    cfg = ExitTrackerConfig(presence="change", change_warmup_frames=3, change_hold_s=1.0)
    tr = ExitTracker(cfg)
    for i in range(3):
        tr.step(dets(i * 0.1), empty_frame(seed=i))
    car_box = Detection("car", 0.9, (0.1, 0.1, 0.9, 0.9))
    assert tr.step(dets(0.3, [car_box]), empty_frame(seed=5)).car_present is False   # 차 검출만으로는 아님
    assert tr.step(dets(0.4), with_block(empty_frame(seed=6), 60, 60, 260, 200)).car_present is True
    assert tr.step(dets(0.5), None).car_present is None            # 이미지가 없으면 모름
    assert tr.last_changed_ratio is not None


def test_exit_tracker_detector_mode_unchanged():
    tr = ExitTracker(ExitTrackerConfig())                          # 기본 presence: detector
    car = Detection("car", 0.9, (0.2, 0.2, 0.8, 0.8))
    assert tr.presence is None
    assert tr.step(dets(0.0, [car])).car_present is True
    assert tr.step(dets(0.1)).car_present is False


@pytest.mark.parametrize("field, value", [("presence", "motion"), ("change_area", 0.0), ("change_diff", 300),
                                          ("change_warmup_frames", 0), ("change_hold_s", -1)])
def test_invalid_presence_config_rejected(field, value):
    data = {"source": {"name": "dummy"}, "model": {"name": "dummy"},
            "exit_tracker": {field: value}}
    with pytest.raises(ConfigError):
        parse_config(data)
