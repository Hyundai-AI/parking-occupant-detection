"""psafe_v2 녹화 핵심 (1단위): 움직임 판정 · RAM 버퍼 · JPEG 인코더 · 설정."""

import threading
from pathlib import Path

import cv2
import numpy as np
import pytest

from psafe.common.config import ConfigError
from psafe.common.packets import FramePacket
from psafe_v2.config import RecordingConfig, load_v2_config, parse_v2_config
from psafe_v2.recording.buffer import BufferedFrame, FrameBuffer
from psafe_v2.recording.encoder import JpegEncoder, resize_max_side
from psafe_v2.recording.motion import MotionGate, sharpness, small_gray
from psafe_v2.recording.recorder import Recorder

ROOT = Path(__file__).resolve().parents[2]
FPS = 30.0


def still(w=640, h=480, value=100):
    return np.full((h, w, 3), value, np.uint8)


def moving(i, w=640, h=480):
    """i마다 위치가 바뀌는 흰 사각형 (움직임 점수가 임계값을 넘도록 크게)."""
    img = still(w, h, 30)
    x = (i * 40) % (w - 200)
    img[100:400, x:x + 200] = 255
    return img


def gate(**kw):
    cfg = dict(small_side=160, threshold=3.0, tail_s=2.5, max_fps=15.0) | kw
    return MotionGate(cfg["small_side"], cfg["threshold"], cfg["tail_s"], cfg["max_fps"])


# ---- 축소 · 선명도 ------------------------------------------------------------

@pytest.mark.parametrize("w,h", [(640, 480), (1280, 960)])
def test_small_gray_long_side_near_target(w, h):
    s = small_gray(still(w, h), 160)
    assert s.shape == (120, 160) and s.dtype == np.float32


def test_sharpness_lower_for_blur():
    img = small_gray(moving(3), 160)
    assert sharpness(cv2.GaussianBlur(img, (9, 9), 3)) < sharpness(img)


# ---- 움직임 판정 ----------------------------------------------------------------

def test_static_scene_never_kept():
    g = gate()
    assert not any(g.step(still(), i / FPS).keep for i in range(300))


def test_first_frame_is_not_motion():
    r = gate().step(moving(0), 0.0)
    assert r.motion == 0.0 and not r.moving and not r.keep


def test_motion_keeps_at_max_fps():
    g = gate()
    kept = [g.step(moving(i), i / FPS).keep for i in range(31)]   # 30 fps로 1초 + 첫 프레임
    assert sum(kept[1:]) == 15                                       # 15 fps 상한 -> 1초에 15장


def test_tail_keeps_still_frames_after_motion_then_stops():
    g = gate(tail_s=2.5)
    t = 0.0
    for i in range(5):                                # 움직임
        g.step(moving(i), t)
        t += 1 / FPS
    last_motion = t - 1 / FPS
    kept_times = []
    while t < last_motion + 4.0:                      # 멈춘 화면 4초
        if g.step(still(value=30), t).keep:
            kept_times.append(t)
        t += 1 / FPS
    # 움직임 직후 한 프레임(사각형이 사라짐)도 움직임이므로 tail은 그 시각부터 2.5초
    assert kept_times and kept_times[-1] <= last_motion + 1 / FPS + 2.5 + 1e-6
    assert kept_times[-1] >= last_motion + 2.5 - 2 / FPS
    gaps = np.diff(kept_times)
    assert gaps.max() < 0.1                           # tail 동안 공백 없이 15 fps


def test_threshold_respected():
    g = gate(threshold=1000.0)
    assert not any(g.step(moving(i), i / FPS).keep for i in range(30))


def test_reset_forgets_previous_frame():
    g = gate()
    g.step(moving(0), 0.0)
    g.reset()
    assert g.step(moving(5), 0.1).motion == 0.0


@pytest.mark.parametrize("img", [None, np.zeros((0, 0, 3), np.uint8)])
def test_empty_frame_is_skipped_without_touching_state(img):
    g = gate()
    g.step(moving(0), 0.0)
    r = g.step(img, 0.1)
    assert not r.keep and r.motion == 0.0
    assert g.step(moving(1), 0.2).moving            # 직전 정상 프레임과 비교가 이어진다


def test_backwards_timestamp_is_skipped():
    g = gate()
    g.step(moving(0), 1.0)
    assert g.step(moving(1), 0.5) == g.step(None, 0.0)   # SKIP
    assert g.step(moving(2), 1.1).moving


def test_camera_jitter_does_not_halve_saved_rate():
    """30 fps 카메라가 33.0 ms 간격으로 와도(66.0 < 66.7 ms) 15 fps 가까이 저장한다 (10 fps로 떨어지지 않음)."""
    g = gate()
    kept = sum(g.step(moving(i), i * 0.033).keep for i in range(1, 31))   # 약 1초
    assert kept == 15


def test_gate_rejects_bad_params():
    with pytest.raises(ValueError):
        gate(max_fps=0)


# ---- 버퍼 ---------------------------------------------------------------------

def bf(t, size=10, seq=0):
    return BufferedFrame(seq, t, b"x" * size, 64, 48, 5.0, 1.0)


def test_buffer_prunes_by_window():
    b = FrameBuffer(window_s=10.0, max_frames=1000)
    for i in range(30):
        b.add(bf(float(i)))
    s = b.stats()
    assert s.oldest == 19.0 and s.newest == 29.0 and s.frames == 11 and s.pruned == 19


def test_buffer_prunes_by_count_and_tracks_bytes():
    b = FrameBuffer(window_s=1e9, max_frames=5)
    for i in range(8):
        b.add(bf(float(i), size=100))
    s = b.stats()
    assert s.frames == 5 and s.bytes == 500 and s.oldest == 3.0


def test_buffer_drain_returns_in_order_and_empties():
    b = FrameBuffer(60.0, 100)
    for i in range(3):
        b.add(bf(float(i), seq=i))
    out = b.drain()
    assert [f.seq for f in out] == [0, 1, 2]
    assert b.stats().frames == 0 and b.stats().bytes == 0
    b.add(bf(5.0, seq=9))                            # 동결 뒤 프레임은 다음 동결 몫
    assert [f.seq for f in b.drain()] == [9]


def test_buffer_rejects_out_of_order_frame_separately_from_pruning():
    b = FrameBuffer(60.0, 100)
    b.add(bf(5.0, seq=1))
    b.add(bf(4.0, seq=2))
    s = b.stats()
    assert s.rejected == 1 and s.pruned == 0
    assert [f.seq for f in b.drain()] == [1]


def test_buffer_keeps_frame_exactly_at_window_edge_despite_float_rounding():
    b = FrameBuffer(window_s=60.0, max_frames=1000)
    b.add(bf(0.1, seq=1))
    b.add(bf(60.1, seq=2))                           # 60.1 - 60.0 = 0.10000000000000142
    assert [f.seq for f in b.drain()] == [1, 2]


def test_buffer_drain_until_leaves_later_frames_for_next_freeze():
    b = FrameBuffer(60.0, 100)
    for i in range(6):
        b.add(bf(float(i), seq=i))
    assert [f.seq for f in b.drain(until=2.0)] == [0, 1, 2]
    assert [f.seq for f in b.drain(until=10.0)] == [3, 4, 5]


def test_buffer_rejects_bad_params():
    with pytest.raises(ValueError):
        FrameBuffer(0, 10)


# ---- 인코더 -------------------------------------------------------------------

def test_resize_max_side_keeps_aspect_and_small_images():
    assert resize_max_side(still(1280, 960), 640).shape[:2] == (480, 640)
    assert resize_max_side(still(320, 240), 640).shape[:2] == (240, 320)


def test_sync_encoder_stores_decodable_jpeg():
    b = FrameBuffer(60.0, 100)
    e = JpegEncoder(b, quality=80, max_side=640, queue_size=4, threaded=False)
    assert e.submit(7, 1.5, moving(1, 1280, 960), 9.0, 3.0)
    [f] = b.drain()
    img = cv2.imdecode(np.frombuffer(f.jpeg, np.uint8), cv2.IMREAD_COLOR)
    assert img.shape == (480, 640, 3) and (f.width, f.height) == (640, 480)
    assert (f.seq, f.timestamp, f.motion, f.sharpness) == (7, 1.5, 9.0, 3.0)
    assert e.stats().encoded == 1


def test_threaded_encoder_drops_when_queue_full_without_blocking():
    gate_open = threading.Event()

    def slow_encode(img, q):
        gate_open.wait(5)
        return b"jpg"

    b = FrameBuffer(60.0, 100)
    e = JpegEncoder(b, quality=80, max_side=640, queue_size=2, threaded=True, encode=slow_encode)
    e.start()
    try:
        results = [e.submit(i, float(i), still(64, 48), 0.0, 0.0) for i in range(10)]
        # 1장은 인코딩 중, 2장은 큐에 -> 나머지는 즉시 버림 (submit은 막히지 않는다)
        assert results.count(True) <= 3 and e.stats().dropped >= 7
    finally:
        gate_open.set()
        e.stop()


def test_encoder_counts_failures():
    b = FrameBuffer(60.0, 100)
    e = JpegEncoder(b, 80, 640, 4, threaded=False, encode=lambda img, q: None)
    e.submit(1, 0.0, still(64, 48), 0.0, 0.0)
    assert e.stats().failed == 1 and b.stats().frames == 0


@pytest.mark.parametrize("kw", [dict(queue_size=0), dict(max_side=0), dict(quality=0), dict(quality=101)])
def test_encoder_rejects_bad_params(kw):
    args = dict(quality=80, max_side=640, queue_size=4) | kw
    with pytest.raises(ValueError):
        JpegEncoder(FrameBuffer(60.0, 10), **args)


def blocking_encoder(queue_size=2):
    release = threading.Event()
    started = threading.Event()

    def slow(img, q):
        started.set()
        release.wait(5)
        return b"jpg"

    b = FrameBuffer(60.0, 100)
    e = JpegEncoder(b, 80, 640, queue_size, threaded=True, encode=slow)
    e.start()
    return b, e, release, started


def test_stop_with_full_queue_ends_thread_and_refuses_new_work():
    b, e, release, started = blocking_encoder()
    for i in range(5):
        e.submit(i, float(i), still(64, 48), 0.0, 0.0)
    started.wait(5)
    t = e._thread
    release.set()
    e.stop(timeout=2.0)
    assert t is not None and not t.is_alive()
    assert e.submit(99, 99.0, still(64, 48), 0.0, 0.0) is False


def test_discard_drops_queued_and_in_flight_frames_of_old_session():
    b, e, release, started = blocking_encoder(queue_size=4)
    try:
        for i in range(3):
            e.submit(i, float(i), still(64, 48), 0.0, 0.0)
        started.wait(5)                              # 0번은 인코딩 중, 1·2번은 큐에
        e.discard()                                  # 대기 화면 복귀 (E14)
        e.submit(10, 10.0, still(64, 48), 0.0, 0.0)  # 새 세션 프레임
        release.set()
        assert e.flush(2.0)
        assert [f.seq for f in b.drain()] == [10]    # 이전 세션 프레임은 하나도 들어오지 않는다
        assert e.stats().discarded == 3
    finally:
        release.set()
        e.stop()


def test_flush_waits_for_in_flight_work():
    b, e, release, started = blocking_encoder()
    try:
        e.submit(1, 1.0, still(64, 48), 0.0, 0.0)
        started.wait(5)
        assert e.flush(0.05) is False                # 인코딩 중
        release.set()
        assert e.flush(2.0) is True and b.stats().frames == 1
    finally:
        release.set()
        e.stop()


def test_threaded_encoder_stop_is_idempotent():
    e = JpegEncoder(FrameBuffer(60.0, 10), 80, 640, 4, threaded=True)
    e.start()
    e.stop()
    e.stop()


# ---- 녹화기 (움직임 -> 인코딩 -> 버퍼) --------------------------------------------

def packets(images, fps=FPS):
    return [FramePacket(i, i / fps, "cam", img) for i, img in enumerate(images)]


def test_recorder_keeps_only_motion_segment():
    rec = Recorder.from_config(RecordingConfig(tail_s=0.5), threaded=False)
    imgs = [still()] * 60 + [moving(i) for i in range(30)] + [still(value=30)] * 90   # 2 s 정지, 1 s 움직임, 3 s 정지
    for p in packets(imgs):
        rec.offer(p)
    frames = rec.freeze().frames
    ts = [f.timestamp for f in frames]
    assert ts[0] >= 2.0 and ts[-1] <= 3.0 + 0.5 + 2 / FPS       # 움직임 구간 + tail만
    assert all(b > a for a, b in zip(ts, ts[1:]))                 # 원본 촬영 시각 순서 그대로
    s = rec.stats()
    assert s.offered == 180 and s.kept == len(frames) and s.buffer.frames == 0


def test_recorder_clear_resets_buffer_and_gate():
    rec = Recorder.from_config(RecordingConfig(), threaded=False)
    for p in packets([moving(i) for i in range(10)]):
        rec.offer(p)
    rec.clear()
    assert rec.stats().buffer.frames == 0
    assert rec.offer(FramePacket(99, 10.0, "cam", moving(3))).motion == 0.0   # 판정도 처음부터


def test_recorder_freeze_splits_first_and_second_freeze_by_capture_time():
    rec = Recorder.from_config(RecordingConfig(), threaded=False)
    for p in packets([moving(i) for i in range(60)]):     # 2초 동안 계속 움직임
        rec.offer(p)
    first = rec.freeze(until=1.0)                          # 1차 동결 (터치)
    second = rec.freeze(until=2.0)                         # 2차 동결 (검사 요청)
    assert first.flushed and second.flushed
    assert first.frames and max(f.timestamp for f in first.frames) <= 1.0
    assert second.frames and min(f.timestamp for f in second.frames) > 1.0


def test_recorder_threaded_freeze_includes_frames_still_encoding():
    rec = Recorder.from_config(RecordingConfig(), threaded=True)
    rec.start()
    try:
        for p in packets([moving(i) for i in range(31)]):
            rec.offer(p)
        frozen = rec.freeze(until=None, flush_timeout=5.0)
        assert frozen.flushed and len(frozen.frames) == rec.stats().kept
    finally:
        rec.stop()


# ---- 설정 ---------------------------------------------------------------------

def test_repo_recording_config_loads_with_design_defaults():
    cfg = load_v2_config(ROOT / "config" / "v2" / "recording.yaml")
    # 현장 설정은 freeze_needs_session만 기본값과 다르다 (C의 recap 세션 번호 전제, psafe_v3 진입 확인 대비)
    assert cfg.recording == RecordingConfig(freeze_needs_session=True)


def test_empty_config_uses_defaults():
    assert parse_v2_config({}).recording.max_fps == 15.0


@pytest.mark.parametrize("bad", [
    {"recording": {"max_fps": 0}},
    {"recording": {"window_s": float("inf")}},
    {"recording": {"motion_threshold": float("nan")}},
    {"recording": {"jpeg_quality": 101}},
    {"recording": {"max_frames": 1.5}},
    {"recording": {"tail_s": -1}},
    {"recording": {"small_side": True}},
    {"recording": {"typo_key": 1}},
    {"recordnig": {}},
])
def test_bad_config_rejected(bad):
    with pytest.raises(ConfigError):
        parse_v2_config(bad)
