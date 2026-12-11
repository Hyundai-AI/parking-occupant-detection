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
    require_ip,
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
    D 화면의 두 번째 터치(STANDBY 인사 화면)·'하차했습니다'(WARNING)를 받을 때만 분석한다.
    CycleFSM과 함께 켤 수 없다. 수치는 잠정값이다: 현장에서 실측해 반영할 것."""
    enabled: bool = False
    # 사람 감지 또는 확인 불가로 끝난 분석이 이 횟수가 되면 ALERT (둘을 같은 횟수로 센다, 2026-12-11). 2 = 1차 경고 -> 하차 확인 -> 2차에서도 감지·확인 불가면 호출
    max_retries: int = 2
    analysis_s: float = 3.0            # 분석 시간: 이 시간을 다 채운 뒤 결과를 낸다. 한 번이라도 사람을 보면 감지, 한 번도 안 보면 SAFE
    # 적외선 조명이 켜진 뒤 카메라 노출이 맞을 때까지 기다리는 시간. 이 시간이 지나야 분석(confirm_id)을 시작한다.
    # hub.light.url이 있으면 조명 Pi가 켜졌다고 답한 때부터, 없으면 ANALYZING에 들어간 때부터 센다
    light_settle_s: float = 0.5
    # 단계 음성 폴더 (D와 같은 assets/voice). 있으면 ALERT·MANAGER·입고 진행 안내의 자동 전환을 그 단계 음성이
    # 끝날 때까지 미룬다 (화면과 음성을 맞춘다). 없음(null)이면 시간 설정만 쓴다
    voice_dir: str | None = None
    # 무조작 시간 초과 -> STANDBY (그 단계에 들어온 시각 기준): STANDBY 인사 화면 · SAFE. 사람 감지 WARNING은 시간 초과 없음 (2026-12-09)
    input_timeout_s: float = 30.0
    inbound_timeout_s: float = 60.0    # INBOUND 번호 입력 무조작 시간 초과 -> STANDBY (허가 없음)
    notice_s: float = 3.0              # 자동으로 넘기는 안내 시간: 입고 진행 안내 -> STANDBY (SAFE·WARNING은 버튼으로만 넘어간다)
    alert_s: float = 5.0               # ALERT "관리자 호출중" -> MANAGER (시연용: 실제 호출·기록 없음)
    manager_s: float = 5.0             # MANAGER "관리자 호출 완료" -> STANDBY
    # RGB 하차 인원 표시 (hub/exit_count.py). exit_tracker를 켠 노드 이름 (예: [RGB]). 비어 있으면 표시 안 함.
    # 표시 전용: 판정·허가에 쓰지 않는다
    exit_nodes: list[str] = field(default_factory=list)
    exit_window_s: float = 120.0       # 터치 전 이 시간 안의 하차만 센다 (내린 뒤 화면을 누르기까지의 상한, 잠정값)


@dataclass
class LightConfig:
    """적외선 조명 (조명 Pi E, HTTP. hub/light.py, 서버 src/psafe/light/. ESP32 펌웨어 deploy/esp32_ir_light/도 같은 규격). url이 없으면 조명 장치 없음:
    분석을 예전처럼 바로(light_settle_s 뒤) 시작한다. 위저드가 켜져 있을 때만 쓴다."""
    url: str | None = None             # 예: http://192.168.20.30:8090  (조명 Pi E의 IP:포트. ESP32면 http://IP)
    # ANALYZING에서 조명 Pi가 켜졌다고 답하기를 기다리는 최대 시간. 넘으면 분석하지 않고 STANDBY로 돌아가
    # D 화면에 "적외선 조명이 켜지지 않아 시스템 점검이 필요합니다!" 배너를 띄운다 (wizard.reason light_failed)
    confirm_timeout_s: float = 10.0
    request_timeout_s: float = 2.0     # HTTP 요청 1회의 응답 대기 (하트비트와 별도 스레드). 핫스팟 지연 여유
    retry_s: float = 0.5               # 실패한 뒤 다시 보낼 때까지 기다리는 시간

    def __post_init__(self) -> None:
        if self.url is not None:
            from urllib.parse import urlsplit
            if not isinstance(self.url, str):
                raise ConfigError("config.hub.light.url: must be a string like http://<light Pi IP>:8090 or null")
            u = urlsplit(self.url)
            if u.scheme != "http" or not u.hostname:
                raise ConfigError(f"config.hub.light.url: must be http://<light Pi IP>:8090, got {self.url!r}")
            try:
                require_ip((u.hostname, u.port or 80), "config.hub.light.url")
            except ConfigError:
                raise ConfigError(f"config.hub.light.url: host must be an IP address (조명 Pi IP를 채워 주세요), "
                                  f"got {u.hostname!r}") from None
            if u.path.rstrip("/") not in ("", "/light") or u.query:
                raise ConfigError(f"config.hub.light.url: give only http://<light Pi IP>:<port> (C adds /light), "
                                  f"got {self.url!r}")
        for k, hi in (("confirm_timeout_s", 60.0), ("request_timeout_s", 10.0), ("retry_s", 10.0)):
            v = getattr(self, k)
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 < v <= hi:
                raise ConfigError(f"config.hub.light.{k}: must be a number in (0, {hi:g}]")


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
    light: LightConfig = field(default_factory=LightConfig)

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
        if h.wizard.enabled and h.confirm_timeout_s < h.wizard.analysis_s:
            # 분석 시간이 끝나기 전에 판정 대기가 끝나면 통과할 수 없다. 현장은 여유를 둔다 (8초 > 3초)
            raise ConfigError(f"config.hub.confirm_timeout_s: must be >= wizard.analysis_s ({h.wizard.analysis_s})")
    return cfg


def _check_wizard(w: WizardConfig) -> None:
    v = w.max_retries
    if not isinstance(v, int) or isinstance(v, bool) or v < 1:
        raise ConfigError("config.hub.wizard.max_retries: must be an int >= 1")
    for k in ("analysis_s", "input_timeout_s", "inbound_timeout_s", "notice_s", "alert_s", "manager_s",
              "exit_window_s"):
        if getattr(w, k) <= 0:
            raise ConfigError(f"config.hub.wizard.{k}: must be > 0")
    if w.voice_dir is not None and (not isinstance(w.voice_dir, str) or not w.voice_dir.strip()):
        raise ConfigError("config.hub.wizard.voice_dir: must be a non-empty string or null")
    s = w.light_settle_s
    if isinstance(s, bool) or not isinstance(s, (int, float)) or not 0 <= s <= 10:
        raise ConfigError("config.hub.wizard.light_settle_s: must be a number in [0, 10]")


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
