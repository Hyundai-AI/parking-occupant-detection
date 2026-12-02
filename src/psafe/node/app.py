"""AppConfig로부터 파이프라인 부품을 생성한다. 설정의 이름을 클래스로 바꾸는
유일한 곳이므로, Runner는 구현체에 의존하지 않는다."""

from dataclasses import dataclass
from urllib.parse import urlsplit

from psafe.common.clock import Clock, FakeClock, RealClock
from psafe.common.config import ConfigError, parse_address, require_ip
from psafe.node.config import AppConfig
from psafe.node.link import NodeLink
from psafe.common.transport import Transport, UdpTransport
from psafe.node.confirm import ConfirmTracker
from psafe.node.evidence import EvidenceReporter, build_reporter
from psafe.node.exit_tracker import ExitTracker
from psafe.node.fsm import SafetyFSM
from psafe.node.health import HealthMonitor
from psafe.node.detectors import DETECTORS, Detector
from psafe.node.outputs import OUTPUTS, Output
from psafe.node.sources import SOURCES, Source


@dataclass
class Components:
    cfg: AppConfig
    clock: Clock
    source: Source
    detector: Detector
    health: HealthMonitor
    fsm: SafetyFSM
    outputs: list[Output]
    link: NodeLink | None = None           # C와 통신 (cfg.link가 있을 때만)
    confirm: ConfirmTracker | None = None  # link와 항상 함께 있다
    exit_tracker: ExitTracker | None = None  # RGB 노드용 차량 존재 + 출구 퇴장 추적기 (선택)
    evidence: EvidenceReporter | None = None  # 탐지 근거 사진 업로드 (cfg.evidence가 있을 때만, link 필요)


def make_clock(cfg: AppConfig) -> Clock:
    kind = cfg.runner.clock
    if kind == "auto":
        kind = "fake" if cfg.runner.mode == "sync" else "real"
    return FakeClock() if kind == "fake" else RealClock()


def build(cfg: AppConfig, clock: Clock | None = None, transport: Transport | None = None) -> Components:
    """transport: 테스트에서 가짜 네트워크를 넣을 때. 없으면 cfg.link.bind로 UDP를 쓴다."""
    clock = clock or make_clock(cfg)
    # 실행 중에 정해지는 값. 부품은 생성자에 같은 이름의 매개변수를 선언하면 받는다.
    inject = {"clock": clock, "roi": cfg.fsm.roi, "person_conf_low": cfg.fsm.person_conf_low}
    link = confirm = None
    if cfg.link is not None:
        lc = cfg.link
        hub = parse_address(lc.hub)
        if transport is None:             # 실제 UDP: 이름 주소는 보낼 때마다 조회되므로 IP만 받는다
            require_ip(hub, "link.hub")
            if cfg.evidence is not None:  # 같은 기준: C_IP 같은 자리표시자를 남기면 시작 전에 멈춘다
                require_ip(_url_address(cfg.evidence.url), "evidence.url")
            transport = UdpTransport(require_ip(parse_address(lc.bind), "link.bind"))
        link = NodeLink(
            lc.node, transport, hub, clock,
            hub_node=lc.hub_node, timeout_s=lc.node_timeout_ms / 1000.0,
        )
        confirm = ConfirmTracker(lc.confirm_frames)
    evidence = None
    if cfg.evidence is not None and cfg.link is not None:
        evidence = build_reporter(cfg.link.node, cfg.evidence, cfg.fsm.roi, cfg.fsm.person_conf_low)
    return Components(
        cfg=cfg,
        clock=clock,
        source=SOURCES.create(cfg.source.name, inject, **cfg.source.options),
        detector=DETECTORS.create(cfg.model.name, inject, **cfg.model.options),
        health=HealthMonitor(cfg.health),
        fsm=SafetyFSM(cfg.fsm),
        outputs=[OUTPUTS.create(o.name, inject, **o.options) for o in cfg.outputs],
        link=link,
        confirm=confirm,
        exit_tracker=ExitTracker(cfg.exit_tracker) if cfg.exit_tracker is not None else None,
        evidence=evidence,
    )


def _url_address(url: str) -> tuple[str, int]:
    """evidence.url의 (호스트, 포트). 호스트 검사는 require_ip()가 한다."""
    try:
        parts = urlsplit(url)
        return parts.hostname or "", parts.port or 80
    except ValueError as e:
        raise ConfigError(f"evidence.url: bad address {url!r}: {e}") from None
