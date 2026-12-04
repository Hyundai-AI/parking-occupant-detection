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
    motion_threshold: float = 2.0    # 연속 두 프레임의 평균 절대 차분(0~255)이 이 값 이상이면 움직임
    tail_s: float = 2.5              # 마지막 움직임 뒤 이 시간 동안은 계속 저장 (멈춘 사람도 추적이 끊기지 않게)
    max_fps: float = 15.0            # 저장 속도 상한 (카메라가 30 fps여도 15 fps만 저장)
    window_s: float = 120.0          # 버퍼가 보관하는 시간 (가장 새 프레임 기준). C exit_window_s(120)와 맞춘다
    max_frames: int = 1800           # 버퍼 최대 장 수 (window_s × max_fps)
    queue_size: int = 16             # 인코딩 대기 큐. 가득 차면 버리고 센다 (capture 스레드를 막지 않음)
    jpeg_quality: int = 80
    max_side: int = 640              # 저장 해상도의 긴 변 (px). 원본이 더 작으면 그대로
    flush_timeout_s: float = 0.5     # 동결 때 인코딩 큐가 빌 때까지 기다리는 최대 시간 (v2-freeze 스레드)
    freeze_needs_session: bool = False  # True: C가 세션 번호 없이 깨우면 터치로 보지 않는다 (psafe_v3 진입 확인)


@dataclass
class AnalysisConfig:
    """동결 구간 분석. 선별 초기값 = V2_FINAL_DESIGN.md §5.2 (8장 = 시간 4칸 × 칸당 2장)."""
    select_k: int = 8                # 분석할 프레임 수
    select_buckets: int = 4          # 구간을 시간으로 몇 칸으로 나눌지 (한 순간에 몰리지 않게)
    sharpness_weight: float = 0.7    # 점수 = 선명도 순위 × 이 값 + 움직임 순위 × (1 - 이 값)
    min_gap_s: float = 0.2           # 같은 칸에서 고른 프레임 사이 최소 간격 (거의 같은 장면 중복 방지)
    enabled: bool = True             # False면 녹화·동결만 하고 YOLO 분석은 하지 않는다
    # 분석 모델. None이면 노드 설정(model)과 같은 모델. 설계는 COCO 사전학습 nano (§5.2, 예: yolo11n 320·640)
    model_weights: str | None = None
    threads: int = 1                 # 분석 검출기 스레드. 현장 worker threads 3 + 1 = Pi 4 코어 4개. 12/05 실측 후 조정
    max_photos: int = 3              # 최소 인원을 보인 프레임에서 자를 사람 사진 수 (0 = 사진 없음)
    photo_pad: float = 0.1           # 박스 주변 여백 (psafe evidence와 같은 기본값)
    photo_max_side: int = 320
    photo_quality: int = 70
    # 선별 8장 디버그 팩 (sheet.jpg·timeline.png·frames/·result.json, debugpack.py). dump_dir가 있을 때만 쓴다
    debug_pack: bool = False
    # 분석 인원·사진을 C로 올린다 (psafe_v2/recap_client.py -> C /api/recap, hub.recap.enabled 필요).
    # 주소는 노드 설정 evidence.url의 서버(http://<C>:<port>)에 /api/recap을 붙여 쓴다
    upload: bool = False


@dataclass
class V2Config:
    recording: RecordingConfig = field(default_factory=RecordingConfig)
    analysis: AnalysisConfig = field(default_factory=AnalysisConfig)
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


def _check_analysis(a: AnalysisConfig) -> None:
    for name in ("select_k", "select_buckets"):
        v = getattr(a, name)
        if not isinstance(v, int) or isinstance(v, bool) or v < 1:
            raise ConfigError(f"config.analysis.{name}: must be a positive int, got {v!r}")
    w = a.sharpness_weight
    if not _number(w) or not 0.0 <= w <= 1.0:
        raise ConfigError(f"config.analysis.sharpness_weight: must be a number in [0, 1], got {w!r}")
    if not _number(a.min_gap_s) or a.min_gap_s < 0:
        raise ConfigError(f"config.analysis.min_gap_s: must be a number >= 0, got {a.min_gap_s!r}")
    for name in ("enabled", "debug_pack", "upload"):
        if not isinstance(getattr(a, name), bool):
            raise ConfigError(f"config.analysis.{name}: must be true or false, got {getattr(a, name)!r}")
    if a.model_weights is not None and (not isinstance(a.model_weights, str) or not a.model_weights.strip()):
        raise ConfigError(f"config.analysis.model_weights: must be a file path or null, got {a.model_weights!r}")
    for name, lo in (("threads", 1), ("max_photos", 0), ("photo_max_side", 1)):
        v = getattr(a, name)
        if not isinstance(v, int) or isinstance(v, bool) or v < lo:
            raise ConfigError(f"config.analysis.{name}: must be an int >= {lo}, got {v!r}")
    if not _number(a.photo_pad) or a.photo_pad < 0:
        raise ConfigError(f"config.analysis.photo_pad: must be a number >= 0, got {a.photo_pad!r}")
    q = a.photo_quality
    if not isinstance(q, int) or isinstance(q, bool) or not 1 <= q <= 100:
        raise ConfigError(f"config.analysis.photo_quality: must be an int 1..100, got {q!r}")


def parse_v2_config(data: dict[str, Any]) -> V2Config:
    cfg = build_dataclass(V2Config, data, "config")
    _check_recording(cfg.recording)
    if not isinstance(cfg.recording.freeze_needs_session, bool):
        raise ConfigError(f"recording.freeze_needs_session: must be true/false, got {cfg.recording.freeze_needs_session!r}")
    _check_analysis(cfg.analysis)
    if cfg.dump_dir is not None and (not isinstance(cfg.dump_dir, str) or not cfg.dump_dir.strip()):
        raise ConfigError(f"config.dump_dir: must be a folder path or null, got {cfg.dump_dir!r}")
    return cfg


def load_v2_config(path: str | Path) -> V2Config:
    return parse_v2_config(read_yaml(path))
