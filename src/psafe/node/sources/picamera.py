"""Picamera2Source: 라즈베리파이 CSI 카메라(NoIR imx708 등)를 picamera2로 읽는다.

Bookworm 이후의 libcamera 스택은 cv2.VideoCapture로 열 수 없어서(webcam.py 참고) 따로 둔다.
picamera2는 apt 패키지(python3-picamera2)라 pip로 설치되지 않는다. 카메라 Pi의 venv는
`python3 -m venv --system-site-packages`로 만들어야 이 모듈이 picamera2를 찾는다.

기본 설정은 PR #24(cam_test_bench)의 측정 조건과 같다:
센서 1296x972(10비트) -> main 1280x960 RGB888, 30 fps 고정, queue=False(항상 최신 프레임).

프레임 시각: 센서가 노출을 끝낸 시각(SensorTimestamp, CLOCK_MONOTONIC ns)을 써서
FramePacket.timestamp를 그만큼 앞당긴다. 그래서 노드가 보고하는 근거 나이(evidence_age_ms)에
노출·ISP·버퍼 대기 시간이 포함된다 (가짜 화면 dummy는 이 몫이 0이라 실제보다 짧게 나온다).
"""

import logging
import time

import numpy as np

from psafe.common.clock import Clock, FakeClock
from psafe.common.packets import FramePacket
from psafe.node.sources.source_api import SOURCES, Source, SourceError

log = logging.getLogger("psafe.source.picamera2")

MAX_SENSOR_AGE_S = 2.0   # 이보다 오래됐거나 음수면 시계가 다른 것으로 보고 SensorTimestamp를 쓰지 않는다


def _sensor_age_s(sensor_ns: int) -> float | None:
    """SensorTimestamp(ns)의 경과 시간(초). libcamera는 Linux에서 CLOCK_BOOTTIME을 쓰며,
    절전 이력이 없으면 CLOCK_MONOTONIC과 같다. 둘 다 확인해 [0, MAX_SENSOR_AGE_S] 안의 값을 채택한다."""
    age_mono = (time.monotonic_ns() - sensor_ns) / 1e9
    if 0.0 <= age_mono <= MAX_SENSOR_AGE_S:
        return age_mono
    if hasattr(time, "CLOCK_BOOTTIME"):
        age_boot = (time.clock_gettime_ns(time.CLOCK_BOOTTIME) - sensor_ns) / 1e9
        if 0.0 <= age_boot <= MAX_SENSOR_AGE_S:
            return age_boot
    return None


@SOURCES.register("picamera2")
class Picamera2Source(Source):
    def __init__(
        self,
        clock: Clock,
        width: int = 1280,
        height: int = 960,
        sensor_size: list[int] | None = None,   # 센서 모드 [너비, 높이]. 기본 [1296, 972] (imx708 2x2 binning)
        fps: float = 30.0,
        hflip: bool = False,
        vflip: bool = False,
        crop: list[int] | None = None,          # 받은 프레임에서 잘라낼 영역 [x, y, 너비, 높이] (예: 창문만)
        settle_s: float = 2.0,                  # 시작 후 자동 노출이 자리 잡을 때까지 기다리는 시간
        max_failures: int = 3,                  # 일시적 캡처 오류 재시도 횟수 (초과 시 SourceError -> 노드 exit 1)
        camera_num: int = 0,
        source_id: str = "picamera2",
    ):
        if isinstance(clock, FakeClock):
            raise ValueError("picamera2 is live; it needs a real clock (use runner.mode: threaded)")
        if width <= 0 or height <= 0:
            raise ValueError(f"width and height must be positive, got {width}x{height}")
        if fps <= 0:
            raise ValueError(f"fps must be positive, got {fps!r}")
        if settle_s < 0:
            raise ValueError(f"settle_s must be >= 0, got {settle_s!r}")
        if max_failures < 1:
            raise ValueError(f"max_failures must be >= 1, got {max_failures!r}")
        if sensor_size is not None:
            if len(sensor_size) != 2 or sensor_size[0] <= 0 or sensor_size[1] <= 0:
                raise ValueError(f"sensor_size must be [width, height] of positive ints, got {sensor_size!r}")
        super().__init__(clock, source_id)
        self.width, self.height, self.fps = width, height, fps
        self.sensor_size = (int(sensor_size[0]), int(sensor_size[1])) if sensor_size else (1296, 972)
        self.hflip, self.vflip = hflip, vflip
        if crop is not None:
            if len(crop) != 4 or crop[2] <= 0 or crop[3] <= 0:
                raise ValueError(f"crop must be [x, y, width, height], got {crop!r}")
            x, y, w, h = crop
            if x < 0 or y < 0 or x + w > width or y + h > height:
                raise ValueError(f"crop {crop} is outside the {width}x{height} frame")
        self.crop = tuple(crop) if crop else None
        self.settle_s = settle_s
        self.max_failures = max_failures
        self.camera_num = camera_num
        self._cam = None
        self._seq = 0
        self._bad_ts_warned = False
        self.last_sensor_age_ms: float | None = None   # 마지막 프레임의 센서 시각 -> read() 반환까지 (측정용)

    def open(self) -> None:
        # 여기서 import해야 picamera2가 없는 PC·CI에서도 패키지가 동작한다
        from libcamera import Transform
        from picamera2 import Picamera2

        cam = Picamera2(self.camera_num)
        frame_us = int(round(1_000_000 / self.fps))
        cam.configure(cam.create_video_configuration(
            sensor={"output_size": self.sensor_size, "bit_depth": 10},
            main={"size": (self.width, self.height), "format": "RGB888"},  # numpy 배열은 BGR 순서 (OpenCV와 같음)
            transform=Transform(hflip=self.hflip, vflip=self.vflip),
            controls={"FrameDurationLimits": (frame_us, frame_us)},
            queue=False,
        ))
        cam.start()
        self._cam = cam
        self._seq = 0
        if self.settle_s > 0:
            self.clock.sleep(self.settle_s)
        log.info("picamera2 %d opened: sensor %s -> %dx%d @ %.0f fps, crop %s",
                 self.camera_num, self.sensor_size, self.width, self.height, self.fps, self.crop)

    def read(self) -> FramePacket | None:
        assert self._cam is not None, "open() first"
        request = None
        for attempt in range(self.max_failures):
            try:
                request = self._cam.capture_request()
                break
            except Exception:
                log.warning("picamera2 capture failed (%d/%d)", attempt + 1, self.max_failures, exc_info=True)
                if attempt + 1 < self.max_failures:
                    self.clock.sleep(0.05)
        if request is None:
            # 카메라 사라짐: 오류로 끝내야 systemd가 재시작한다 (None은 정상 종료로 처리됨)
            raise SourceError(f"picamera2 {self.camera_num}: {self.max_failures} captures failed in a row")
        try:
            img = request.make_array("main")
            sensor_ns = request.get_metadata().get("SensorTimestamp")
        finally:
            request.release()

        now = self.clock.now()
        ts = now
        if sensor_ns is not None:
            age_s = _sensor_age_s(int(sensor_ns))
            if age_s is not None:
                ts = now - age_s
                self.last_sensor_age_ms = age_s * 1000
            elif not self._bad_ts_warned:
                raw_age = (time.monotonic_ns() - int(sensor_ns)) / 1e9
                log.warning("SensorTimestamp is %.3f s from monotonic clock; using read time instead", raw_age)
                self._bad_ts_warned = True

        if self.crop is not None:
            x, y, w, h = self.crop
            img = np.ascontiguousarray(img[y:y + h, x:x + w])
        pkt = FramePacket(self._seq, ts, self.source_id, img)
        self._seq += 1
        return pkt

    def close(self) -> None:
        if self._cam is not None:
            try:
                self._cam.stop()
                self._cam.close()
            finally:
                self._cam = None
