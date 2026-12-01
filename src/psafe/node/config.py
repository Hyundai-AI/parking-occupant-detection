"""카메라 Pi(A·B·RGB) 설정 스키마 (psafe.node.config).

공용 빌더·검증기는 psafe.common.config를 사용한다.
"""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from psafe.common.config import (
    ComponentConfig,
    ConfigError,
    build_dataclass,
    parse_address,
    read_yaml,
    validate_node_name,
)


@dataclass
class FsmConfig:
    person_conf_low: float = 0.30
    clear_time_s: float = 3.0
    clear_min_frames: int = 10
    # 프레임 정보의 유효 기간. 두 곳에서 같은 의미로 쓴다:
    #   FSM    - 도착한 프레임이 이보다 오래되었으면 FAULT (stale_frame)
    #   Runner - 이 시간 동안 새 프레임이 없으면 마지막 정보가 만료된 것이므로 FAULT (no_frame)
    max_frame_age_ms: float = 500.0
    fault_recover_frames: int = 5
    roi: list[list[float]] = field(
        default_factory=lambda: [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]]
    )


@dataclass
class HealthConfig:
    min_brightness: float = 10.0
    max_brightness: float = 245.0
    freeze_diff_threshold: float = 0.5   # 픽셀 평균 절대 차이가 이 값 미만이면 "같은 프레임"
    freeze_frames: int = 1               # 같은 프레임이 몇 장 연속이면 FAULT (1 = 가장 엄격)


@dataclass
class RunnerConfig:
    mode: str = "sync"            # sync | threaded
    clock: str = "auto"           # auto | real | fake  (auto: sync면 fake, threaded면 real)
    heartbeat_ms: float = 200.0
    max_decision_age_ms: float = 600.0   # heartbeat가 보낼 판단이 이보다 오래되면 N (worker 멈춤 감지)
    metrics_interval_s: float = 5.0
    # worker가 이 시간 동안 판단을 하나도 새로 내지 못하면(예: Coral invoke() hang) 실행을 오류로 끝낸다
    # -> 종료 코드 1 -> systemd가 재시작. 그동안 N은 max_decision_age_ms가 이미 보장한다 (복구용, 안전용 아님).
    # 카메라 고장·암전 중에는 worker가 매번 새 FAULT 판단을 내므로 발동하지 않는다. None = 끔.
    fatal_stale_s: float | None = None


@dataclass
class LinkConfig:
    """카메라 Pi(A·B·RGB)가 C와 통신할 때. 없으면 단독 실행."""
    node: str                          # 이 노드 이름: "A" / "B" / "RGB"
    hub: str                           # C의 수신 주소 "호스트:포트" (예: "192.168.20.30:5005")
    bind: str = "0.0.0.0:5006"         # 이 노드가 Control을 받는 주소
    hub_node: str = "C"
    node_timeout_ms: float = 500.0     # C가 이 시간 동안 조용하면 확인 요청을 버린다
    confirm_frames: int = 10           # CONFIRM에서 '비었음'에 필요한 요청 이후 깨끗한 프레임 수


@dataclass
class ExitTrackerConfig:
    """RGB 노드용 차량 존재(car_present) + 출구 양방향(exit_total/enter_total) 추적 설정 (DEC-012)."""
    car_classes: list[str] = field(default_factory=lambda: ["car", "truck", "bus"])
    car_conf_low: float = 0.35
    car_roi: list[list[float]] = field(
        default_factory=lambda: [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]]
    )
    # 퇴장 출발·재진입 판정에 쓰는 차 문 근처 좁은 영역. None이면 car_roi를 그대로 쓴다.
    exit_origin_roi: list[list[float]] | None = None
    person_conf_low: float = 0.25         # 퇴장 추적용 사람 신뢰도 (낮춰서 퇴장 미검출을 줄임)
    exit_axis: str = "x"                  # "x" (수직선 통과) | "y" (수평선 통과)
    exit_line: float = 0.5                # 정규화 좌표 (0..1)
    exit_direction: int = 1               # 1: 좌표 증가 방향이 퇴장, -1: 감소 방향이 퇴장
    exit_hysteresis: float = 0.05         # 출구선 앞뒤 흔들림(지터) 방지 밴드 반폭 (정규화 좌표)
    require_car_origin: bool = True       # exit_origin_roi(차 문 영역)를 거친 추적만 퇴장·재진입으로 인정
    max_match_dist: float = 0.25          # 프레임 간 최근접 추적 최대 거리 (정규화 좌표)
    track_ttl_s: float = 1.0              # 사라진 트랙을 유지할 시간 (초)
    # car_present를 만드는 방법:
    #   detector  검출기가 car_classes를 car_roi 안에서 찾을 때 (COCO 모델 필요)
    #   change    car_roi 안 화면이 빈 입구 배경과 달라졌을 때 = "무언가 들어왔다" (모델 무관, node/presence.py)
    presence: str = "detector"
    change_diff: float = 25.0             # change: 배경과 이만큼(밝기 0..255) 넘게 다르면 바뀐 화소
    change_area: float = 0.02             # change: car_roi 화소 중 바뀐 비율이 이 이상이면 "무언가 있음"
    change_hold_s: float = 10.0           # change: 마지막 변화 뒤에도 이 시간 동안 "있음" 유지 (넉넉히)
    change_learn_s: float = 30.0          # change: 비어 있을 때 배경이 따라가는 시간상수 (조명 변화 흡수)
    change_warmup_frames: int = 15        # change: 시작 후 배경을 만드는 프레임 수 (그동안 car_present=None)


@dataclass
class AppConfig:
    source: ComponentConfig
    model: ComponentConfig
    outputs: list[ComponentConfig] = field(default_factory=lambda: [ComponentConfig("console")])
    fsm: FsmConfig = field(default_factory=FsmConfig)
    health: HealthConfig = field(default_factory=HealthConfig)
    runner: RunnerConfig = field(default_factory=RunnerConfig)
    link: LinkConfig | None = None
    exit_tracker: ExitTrackerConfig | None = None


def parse_config(data: dict[str, Any]) -> AppConfig:
    cfg = build_dataclass(AppConfig, data, "config")
    if cfg.runner.mode not in ("sync", "threaded"):
        raise ConfigError(f"config.runner.mode: must be sync|threaded, got {cfg.runner.mode!r}")
    if cfg.runner.clock not in ("auto", "real", "fake"):
        raise ConfigError(f"config.runner.clock: must be auto|real|fake, got {cfg.runner.clock!r}")
    if len(cfg.fsm.roi) < 3:
        raise ConfigError("config.fsm.roi: polygon needs at least 3 points")
    fs = cfg.runner.fatal_stale_s
    if fs is not None and (not isinstance(fs, (int, float)) or fs * 1000 <= cfg.runner.max_decision_age_ms):
        raise ConfigError("config.runner.fatal_stale_s: must be a number larger than max_decision_age_ms "
                          f"({cfg.runner.max_decision_age_ms} ms), got {fs!r}")
    if cfg.link is not None:
        _check_link(cfg.link)
    if cfg.exit_tracker is not None:
        _check_exit_tracker(cfg.exit_tracker)
    return cfg


def _check_exit_tracker(et: ExitTrackerConfig) -> None:
    if len(et.car_roi) < 3:
        raise ConfigError("config.exit_tracker.car_roi: polygon needs at least 3 points")
    if et.exit_origin_roi is not None and len(et.exit_origin_roi) < 3:
        raise ConfigError("config.exit_tracker.exit_origin_roi: polygon needs at least 3 points")
    if et.exit_axis not in ("x", "y"):
        raise ConfigError(f"config.exit_tracker.exit_axis: must be x|y, got {et.exit_axis!r}")
    if not (0.0 < et.exit_line < 1.0):
        raise ConfigError(f"config.exit_tracker.exit_line: must be in (0, 1), got {et.exit_line!r}")
    if et.exit_direction not in (1, -1):
        raise ConfigError(f"config.exit_tracker.exit_direction: must be 1|-1, got {et.exit_direction!r}")
    if et.exit_hysteresis < 0.0 or et.exit_hysteresis >= min(et.exit_line, 1.0 - et.exit_line):
        raise ConfigError(f"config.exit_tracker.exit_hysteresis: out of range, got {et.exit_hysteresis!r}")
    if et.max_match_dist <= 0 or et.track_ttl_s <= 0:
        raise ConfigError("config.exit_tracker: max_match_dist and track_ttl_s must be > 0")
    if et.presence not in ("detector", "change"):
        raise ConfigError(f"config.exit_tracker.presence: must be detector|change, got {et.presence!r}")
    if not (0.0 < et.change_diff < 255.0):
        raise ConfigError(f"config.exit_tracker.change_diff: must be in (0, 255), got {et.change_diff!r}")
    if not (0.0 < et.change_area <= 1.0):
        raise ConfigError(f"config.exit_tracker.change_area: must be in (0, 1], got {et.change_area!r}")
    if et.change_hold_s < 0 or et.change_learn_s < 0 or et.change_warmup_frames < 1:
        raise ConfigError("config.exit_tracker: change_hold_s, change_learn_s must be >= 0 "
                          "and change_warmup_frames >= 1")


def _check_link(link: LinkConfig) -> None:
    validate_node_name(link.node, "config.link.node")
    validate_node_name(link.hub_node, "config.link.hub_node")
    if link.node == link.hub_node:
        raise ConfigError("config.link.node: must differ from hub_node")
    parse_address(link.hub)
    parse_address(link.bind)
    if link.node_timeout_ms <= 0:
        raise ConfigError("config.link.node_timeout_ms: must be > 0")
    if not isinstance(link.confirm_frames, int) or link.confirm_frames < 1:
        raise ConfigError("config.link.confirm_frames: must be an int >= 1")


def load_config(path: str | Path) -> AppConfig:
    return parse_config(read_yaml(path))
