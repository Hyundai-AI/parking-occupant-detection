"""psafe_v2 설정 (config/v2/recording.yaml).

기존 노드 설정(config/field/node_*.yaml)은 알 수 없는 키를 거부하므로 건드리지 않는다.
v2 설정은 별도 파일로 두고 psafe의 build_dataclass로 같은 규칙(오타 즉시 오류)을 적용한다.
"""

import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from psafe.common.config import ConfigError, build_dataclass, read_yaml


@dataclass
class RecordingConfig:
    """녹화 초기값 = V2_FINAL_DESIGN.md §5.2 (현장 실측으로 조정)."""
    small_side: int = 160            # 움직임 계산용 흑백 축소의 긴 변 (px). 원본 해상도와 무관하게 이 크기 근처로 줄인다
    motion_threshold: float = 3.0    # 연속 두 프레임의 평균 절대 차분(0~255)이 이 값 이상이면 움직임
    tail_s: float = 2.5              # 마지막 움직임 뒤 이 시간 동안은 계속 저장 (멈춘 사람도 추적이 끊기지 않게)
    max_fps: float = 15.0            # 저장 속도 상한 (카메라가 30 fps여도 15 fps만 저장)
    window_s: float = 60.0           # 버퍼가 보관하는 시간 (가장 새 프레임 기준)
    max_frames: int = 900            # 버퍼 최대 장 수 (window_s × max_fps)
    queue_size: int = 16             # 인코딩 대기 큐. 가득 차면 버리고 센다 (capture 스레드를 막지 않음)
    jpeg_quality: int = 80
    max_side: int = 640              # 저장 해상도의 긴 변 (px). 원본이 더 작으면 그대로
    flush_timeout_s: float = 0.5     # 동결 때 인코딩 큐가 빌 때까지 기다리는 최대 시간 (v2-freeze 스레드)


@dataclass
class V2Config:
    recording: RecordingConfig = field(default_factory=RecordingConfig)
    # 동결 구간을 디스크에 저장할 폴더. 현장 시험 전용이며 기본 None(저장 안 함, E14 RAM 전용)
    dump_dir: str | None = None


def _number(v: Any) -> bool:
    """bool이 아닌 유한한 수 (YAML의 .inf · .nan 거부)."""
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _check_recording(r: RecordingConfig) -> None:
    def positive(name: str, v: Any, kind: type = float) -> None:
        ok = _number(v) and v > 0
        if kind is int:
            ok = ok and isinstance(v, int)
        if not ok:
            raise ConfigError(f"config.recording.{name}: must be a positive {kind.__name__}, got {v!r}")

    for name in ("small_side", "max_frames", "queue_size", "max_side"):
        positive(name, getattr(r, name), int)
    for name in ("max_fps", "window_s", "flush_timeout_s"):
        positive(name, getattr(r, name))
    for name in ("motion_threshold", "tail_s"):
        v = getattr(r, name)
        if not _number(v) or v < 0:
            raise ConfigError(f"config.recording.{name}: must be a number >= 0, got {v!r}")
    q = r.jpeg_quality
    if not isinstance(q, int) or isinstance(q, bool) or not 1 <= q <= 100:
        raise ConfigError(f"config.recording.jpeg_quality: must be an int 1..100, got {q!r}")


def parse_v2_config(data: dict[str, Any]) -> V2Config:
    cfg = build_dataclass(V2Config, data, "config")
    _check_recording(cfg.recording)
    if cfg.dump_dir is not None and (not isinstance(cfg.dump_dir, str) or not cfg.dump_dir.strip()):
        raise ConfigError(f"config.dump_dir: must be a folder path or null, got {cfg.dump_dir!r}")
    return cfg


def load_v2_config(path: str | Path) -> V2Config:
    return parse_v2_config(read_yaml(path))
