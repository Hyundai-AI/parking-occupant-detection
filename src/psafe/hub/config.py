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
class WizardConfig:
    """터치 위저드 설정 (docs/SCENARIOS.md). enabled=True면 C가 확인 요청을 스스로 보내지 않고,
    D의 Q1 '예'를 받을 때만 검사한다. CycleFSM과 함께 켤 수 없다.
    수치는 잠정값이다: 추후 실제 출처를 찾아 반드시 반영할 것 (SCENARIOS §5)."""
    enabled: bool = False
    # 대기 화면(STANDBY) 사용. True면 시작·복귀 지점이 STANDBY("화면을 눌러 시작")이고, 화면을 눌러야 Q1이 된다.
    # False면 예전처럼 Q1이 시작·복귀 지점이다 (Q1 무조작 시간 초과 없음)
    start_screen: bool = True
    max_retries: int = 3               # 최초 검사 포함 연속 실패 횟수가 이 값이 되면 CALL_ADMIN (= 재검사 2회)
    # 무조작 시간 초과 (그 단계에 들어온 시각 기준. 이 단계들에서는 버튼을 누르면 단계가 바뀐다).
    # Q1(start_screen일 때) · STAY · PASS_Q2 · Q3 -> 대기 (lock_unclosed면 잠금 중에는 ADMIN_WAIT)
    input_timeout_s: float = 30.0
    parking_step_s: float = 3.0        # 주차 안내(탐색 -> 진행 -> 완료) 문구 간격. 완료 문구 뒤 같은 시간이 지나면 대기로
    parking_zone: str = "A1"           # 주차 안내에 쓰는 구역 이름 (시연용 고정값)
    notice_s: float = 3.0              # "주차를 취소하였습니다" 안내를 보여 주는 시간
    # 미완료 세션 잠금 (트랙 1). True면 화면 터치(start)부터 정상 종료(주차 완료·취소 완료)나 관리자 초기화
    # (admin_reset)까지 대기 화면으로 돌아가지 않는다: 무조작 -> ADMIN_WAIT(unclosed_loop), 처음으로 -> Q1.
    # start_screen=True 필요. 해제는 관리자만 (차량 신호로 자동 해제하지 않는다: 현장 노드는 car_present가 없다)
    lock_unclosed: bool = False
    # RGB 하차 인원 표시 (hub/exit_count.py). exit_tracker를 켠 노드 이름 (예: [RGB]). 비어 있으면 표시 안 함.
    # 표시 전용: 판정·허가에 쓰지 않는다
    exit_nodes: list[str] = field(default_factory=list)
    exit_window_s: float = 120.0       # 터치 전 이 시간 안의 하차만 센다 (내린 뒤 화면을 누르기까지의 상한, 잠정값)


@dataclass
class RecapConfig:
    """하차 장면 요약 통신 설정. 사진은 허브 메모리에만 둔다."""
    enabled: bool = False
    max_photos_per_node: int = 4
    max_photo_bytes: int = 256 * 1024

    def __post_init__(self) -> None:
        if type(self.enabled) is not bool:
            raise ConfigError("config.hub.recap.enabled: must be true or false")
        for k in ("max_photos_per_node", "max_photo_bytes"):
            value = getattr(self, k)
            if type(value) is not int or value < 1:
                raise ConfigError(f"config.hub.recap.{k}: must be an int >= 1")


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
    wizard: WizardConfig | None = None
    recap: RecapConfig = field(default_factory=RecapConfig)

    def __post_init__(self) -> None:
        if self.recap.enabled and (self.wizard is None or not self.wizard.enabled):
            raise ConfigError("config.hub.recap.enabled: requires wizard.enabled")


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
    if h.wizard is not None:
        _check_wizard(h.wizard)
        unknown = [n for n in h.wizard.exit_nodes if n not in set(names)]
        if unknown:
            raise ConfigError(f"config.hub.wizard.exit_nodes: unknown node(s) {unknown} (known: {sorted(names)})")
        if h.wizard.enabled and h.cycle is not None and h.cycle.enabled:
            raise ConfigError("config.hub: wizard and cycle cannot both be enabled")
    return cfg


def _check_wizard(w: WizardConfig) -> None:
    v = w.max_retries
    if not isinstance(v, int) or isinstance(v, bool) or v < 1:
        raise ConfigError("config.hub.wizard.max_retries: must be an int >= 1")
    if not isinstance(w.start_screen, bool):
        raise ConfigError("config.hub.wizard.start_screen: must be true or false")
    if not isinstance(w.lock_unclosed, bool):
        raise ConfigError("config.hub.wizard.lock_unclosed: must be true or false")
    if w.lock_unclosed and not w.start_screen:
        raise ConfigError("config.hub.wizard.lock_unclosed: requires start_screen: true "
                          "(a session starts with the screen touch)")
    if not isinstance(w.parking_zone, str) or not 1 <= len(w.parking_zone) <= 8:
        raise ConfigError("config.hub.wizard.parking_zone: must be a short text (1..8 chars), e.g. A1")
    for k in ("input_timeout_s", "parking_step_s", "notice_s", "exit_window_s"):
        if getattr(w, k) <= 0:
            raise ConfigError(f"config.hub.wizard.{k}: must be > 0")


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
