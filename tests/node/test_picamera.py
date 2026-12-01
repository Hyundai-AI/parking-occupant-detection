"""Picamera2Source를 카메라 없이 검사한다: 가짜 picamera2·libcamera 모듈을 sys.modules에 넣는다."""

import sys
import time
import types

import numpy as np
import pytest

from psafe.common.clock import FakeClock, RealClock
from psafe.node.sources import SOURCES, SourceError
from psafe.node.sources.picamera import Picamera2Source


class FakeRequest:
    def __init__(self, img, sensor_ns):
        self.img, self.sensor_ns, self.released = img, sensor_ns, False

    def make_array(self, name):
        assert name == "main"
        return self.img.copy()

    def get_metadata(self):
        return {} if self.sensor_ns is None else {"SensorTimestamp": self.sensor_ns}

    def release(self):
        self.released = True


class FakePicamera2:
    instances: list = []

    def __init__(self, camera_num=0):
        self.camera_num = camera_num
        self.config = None
        self.started = self.closed = False
        self.age_s = 0.05            # 다음 프레임의 센서 시각을 이만큼 과거로
        self.sensor_ns_override = "auto"
        self.requests: list[FakeRequest] = []
        FakePicamera2.instances.append(self)

    def create_video_configuration(self, **kw):
        return kw

    def configure(self, cfg):
        self.config = cfg

    def start(self):
        self.started = True

    def capture_request(self):
        w, h = self.config["main"]["size"]
        img = np.arange(h * w * 3, dtype=np.uint32).astype(np.uint8).reshape(h, w, 3)
        if self.sensor_ns_override == "auto":
            ns = time.monotonic_ns() - int(self.age_s * 1e9)
        else:
            ns = self.sensor_ns_override
        r = FakeRequest(img, ns)
        self.requests.append(r)
        return r

    def stop(self):
        self.started = False

    def close(self):
        self.closed = True


@pytest.fixture
def fake_cam(monkeypatch):
    FakePicamera2.instances = []
    pc = types.ModuleType("picamera2")
    pc.Picamera2 = FakePicamera2
    lc = types.ModuleType("libcamera")
    lc.Transform = lambda hflip=False, vflip=False: ("T", hflip, vflip)
    monkeypatch.setitem(sys.modules, "picamera2", pc)
    monkeypatch.setitem(sys.modules, "libcamera", lc)
    return FakePicamera2


def make(**kw):
    kw.setdefault("settle_s", 0)
    return Picamera2Source(RealClock(), **kw)


def test_registered_under_config_name(fake_cam):
    assert "picamera2" in SOURCES.names()
    src = SOURCES.create("picamera2", inject={"clock": RealClock()}, settle_s=0, width=640, height=480)
    assert isinstance(src, Picamera2Source) and (src.width, src.height) == (640, 480)


def test_default_config_matches_cam_test_bench(fake_cam):
    src = make()
    src.open()
    cfg = fake_cam.instances[0].config
    assert cfg["sensor"] == {"output_size": (1296, 972), "bit_depth": 10}
    assert cfg["main"] == {"size": (1280, 960), "format": "RGB888"}
    assert cfg["controls"] == {"FrameDurationLimits": (33333, 33333)}   # 30 fps 고정
    assert cfg["queue"] is False                                        # 항상 최신 프레임
    assert fake_cam.instances[0].started


def test_flip_and_fps_passed_through(fake_cam):
    src = make(fps=15, hflip=True, vflip=True)
    src.open()
    cfg = fake_cam.instances[0].config
    assert cfg["transform"] == ("T", True, True)
    assert cfg["controls"]["FrameDurationLimits"] == (66667, 66667)


def test_timestamp_backdated_by_sensor_age(fake_cam):
    src = make()
    src.open()
    fake_cam.instances[0].age_s = 0.120
    before = time.monotonic()
    pkt = src.read()
    assert pkt is not None and pkt.seq == 0
    # 프레임 시각 = 센서 노출 시각 -> read 시각보다 약 120 ms 앞
    assert before - pkt.timestamp == pytest.approx(0.120, abs=0.03)
    assert src.last_sensor_age_ms == pytest.approx(120, abs=30)
    assert fake_cam.instances[0].requests[-1].released               # 버퍼는 반드시 돌려준다
    assert src.read().seq == 1


@pytest.mark.parametrize("sensor_ns", [None, 0, "future"])
def test_bad_or_missing_sensor_timestamp_falls_back_to_read_time(fake_cam, sensor_ns):
    src = make()
    src.open()
    cam = fake_cam.instances[0]
    cam.sensor_ns_override = time.monotonic_ns() + 10**9 if sensor_ns == "future" else sensor_ns
    before = time.monotonic()
    pkt = src.read()
    assert pkt.timestamp >= before                                    # 앞당기지 않음
    assert cam.requests[-1].released


def test_crop_returns_window_region(fake_cam):
    src = make(crop=[0, 216, 1280, 528])                              # 1280x960에서 데이터셋과 같은 1280x528 띠
    src.open()
    pkt = src.read()
    assert pkt.image.shape == (528, 1280, 3)
    assert pkt.image.flags["C_CONTIGUOUS"]
    full = fake_cam.instances[0].requests[-1].img
    assert np.array_equal(pkt.image, full[216:216 + 528, 0:1280])


@pytest.mark.parametrize("crop", [[0, 0, 1280], [0, 500, 1280, 528], [-1, 0, 10, 10], [0, 0, 0, 10]])
def test_invalid_crop_rejected_at_start(crop):
    with pytest.raises(ValueError):
        make(crop=crop)


@pytest.mark.parametrize("kw", [
    {"width": 0}, {"height": -1}, {"fps": 0}, {"fps": -30},
    {"settle_s": -0.5}, {"max_failures": 0}, {"sensor_size": [1296]}, {"sensor_size": [0, 972]},
])
def test_invalid_params_rejected_at_start(kw):
    with pytest.raises(ValueError):
        make(**kw)


def test_transient_capture_failure_retries_before_giving_up(fake_cam):
    src = make(max_failures=3)
    src.open()
    cam = fake_cam.instances[0]
    real_capture = cam.capture_request
    calls = {"n": 0}

    def flaky():
        calls["n"] += 1
        if calls["n"] < 3:
            raise RuntimeError("transient glitch")
        return real_capture()

    cam.capture_request = flaky
    pkt = src.read()
    assert pkt is not None and calls["n"] == 3


def test_capture_failure_raises_not_end_of_stream(fake_cam):
    # None(스트림 종료)이면 노드가 exit 0으로 끝나 systemd Restart=on-failure가 재시작하지 않는다
    src = make(max_failures=2)
    src.open()

    def boom():
        raise RuntimeError("camera unplugged")
    fake_cam.instances[0].capture_request = boom
    with pytest.raises(SourceError, match="2 captures failed"):
        src.read()


def test_close_stops_and_closes_camera(fake_cam):
    src = make()
    src.open()
    cam = fake_cam.instances[0]
    src.close()
    assert not cam.started and cam.closed
    src.close()                                                       # 두 번 불러도 안전


def test_live_source_rejects_fake_clock():
    with pytest.raises(ValueError, match="real clock"):
        Picamera2Source(FakeClock())
