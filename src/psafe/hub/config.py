"""판정 Pi(C) 허브 설정 스키마 (psafe.hub.config).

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
class HubNodeConfig:
    name: str                          # "A" / "B" / "RGB"
    address: str                       # 그 노드가 Control을 받는 주소 "호스트:포트"


@dataclass
class CycleConfig:
    """판정 Pi(C) 상위 차량 검사 사이클 FSM 설정 (DEC-012).
    enabled=False면 기존처럼 Aggregator 판정만 내보낸다."""
    enabled: bool = False
    car_nodes: list[str] = field(default_factory=list)       # 차량 유무를 보고하는 노드 (비어 있으면 보고하는 모든 노드)
    exit_nodes: list[str] = field(default_factory=list)      # 퇴장 인원(exit_total)을 보고하는 노드 (예: ["RGB"])
    interior_nodes: list[str] = field(default_factory=list)  # 내부 최대 인원(peak_inside)을 집계할 노드 (비어 있으면 exit_nodes 외 전부)
    car_enter_ticks: int = 2           # car_present=True가 이 판정 주기(200 ms) 횟수 연속이면 STANDBY -> INSPECTING
    car_leave_s: float = 3.0           # CONFIRMED에서 car_present=False가 이 시간 연속이면 STANDBY 복귀
    require_exit_match: bool = True    # INSPECTING -> CONFIRMED에 exited >= max(min_exits, peak_inside) 요구
    min_exits: int = 1                 # 차 진입 시 최소 퇴장 인원 (기본 1 = 운전자)
    stuck_timeout_s: float = 15.0      # EMPTY인데 카운트 불일치가 이 시간 지속되면 UNKNOWN(exit_count_mismatch) (TODO 휴리스틱 지점)
    standby_permit: bool = False       # STANDBY(검사 전 대기)에서 허가 여부. 기본 False(검사 완료 CONFIRMED에서만 허가)


@dataclass
class HubConfig:
    """C (허브) 설정. 카메라·모델이 없다."""
    nodes: list[HubNodeConfig]
    bind: str = "0.0.0.0:5005"         # C가 Report를 받는 주소
    node: str = "C"                    # C 자신의 이름 (Control의 node 필드)
    heartbeat_ms: float = 200.0
    node_timeout_ms: float = 500.0
    max_evidence_age_ms: float = 1000.0
    confirm_timeout_s: float = 3.0
    metrics_interval_s: float = 5.0
    cycle: CycleConfig | None = None


@dataclass
class HubAppConfig:
    hub: HubConfig
    outputs: list[ComponentConfig] = field(default_factory=lambda: [ComponentConfig("console")])


def parse_hub_config(data: dict[str, Any]) -> HubAppConfig:
    cfg = build_dataclass(HubAppConfig, data, "config")
    h = cfg.hub
    names = [n.name for n in h.nodes]
    if not names or len(set(names)) != len(names):
        raise ConfigError(f"config.hub.nodes: need at least one node with unique names, got {names}")
    for n in [*names, h.node]:
        validate_node_name(n, "config.hub")
    if h.node in names:
        raise ConfigError("config.hub.node: must differ from the node names")
    parse_address(h.bind)
    for n in h.nodes:
        parse_address(n.address)
    for k in ("heartbeat_ms", "node_timeout_ms", "max_evidence_age_ms", "confirm_timeout_s"):
        if getattr(h, k) <= 0:
            raise ConfigError(f"config.hub.{k}: must be > 0")
    if h.cycle is not None:
        _check_cycle(h.cycle, set(names))
    return cfg


def _check_cycle(cy: CycleConfig, known_nodes: set[str]) -> None:
    for field_name in ("car_nodes", "exit_nodes", "interior_nodes"):
        vals = getattr(cy, field_name)
        unknown = [n for n in vals if n not in known_nodes]
        if unknown:
            raise ConfigError(f"config.hub.cycle.{field_name}: unknown node(s) {unknown} (known: {sorted(known_nodes)})")
    if not isinstance(cy.car_enter_ticks, int) or isinstance(cy.car_enter_ticks, bool) or cy.car_enter_ticks < 1:
        raise ConfigError("config.hub.cycle.car_enter_ticks: must be an int >= 1")
    if cy.car_leave_s <= 0:
        raise ConfigError("config.hub.cycle.car_leave_s: must be > 0")
    if not isinstance(cy.min_exits, int) or isinstance(cy.min_exits, bool) or cy.min_exits < 0:
        raise ConfigError("config.hub.cycle.min_exits: must be an int >= 0")
    if cy.stuck_timeout_s <= 0:
        raise ConfigError("config.hub.cycle.stuck_timeout_s: must be > 0")


def load_hub_config(path: str | Path) -> HubAppConfig:
    return parse_hub_config(read_yaml(path))
