"""판정 Pi(C) 실행 (DESIGN.md §7.4, §7.5). 카메라·모델 없이 카메라 Pi들의 Report를 모아 판정한다.

    rx         Report 수신 -> decode -> PeerTracker            (tracker는 락으로 보호)
    heartbeat  heartbeat_ms마다: Aggregator.step -> Verdict -> 모든 VerdictOutput.show
               + 각 노드에 Control 송신 (판정에 쓴 confirm_id)
               위저드가 켜져 있으면: 쌓인 버튼 입력 처리 -> WizardFSM.step -> 위저드의 confirm_id 송신
               (+ active: 대기 화면이면 false = 노드 휴면, 이용자가 시작하면 true = 노드 기동)
    main       감독: 스레드 생존, Ctrl+C, 출력의 poll(), 지표 로그

종료할 때는 출력에 UNKNOWN(shutdown)을, 노드에는 confirm_id 없는 Control을 보낸다.
비정상 종료로 이것이 못 나가도 D의 1초 끊김 판정(빨간불)과 노드의 무응답 판정이 처리한다.
"""

import logging
import queue
import secrets
import threading
import wave
from collections import OrderedDict
from contextlib import ExitStack
from dataclasses import dataclass, field, replace
from pathlib import Path

from psafe.common.clock import Clock, FakeClock, RealClock
from psafe.common.config import parse_address, require_ip
from psafe.hub.config import HubAppConfig
from psafe.common.verdict import NodeView, Verdict, VerdictKind, WizardStep
from psafe.common.messages import MAX_SEQ, Control, Report, decode, encode, new_boot_id
from psafe.common.peer import PeerTracker
from psafe.common.transport import Address, Transport, UdpTransport
from psafe.common.output_api import VERDICT_OUTPUTS, VerdictOutput
from psafe.hub.aggregator import Aggregator
from psafe.hub.cycle import CycleFSM
from psafe.hub.evidence import EvidenceStore
from psafe.hub.exit_count import ExitCounter
from psafe.hub.extension import HubExtension
from psafe.hub.light import HttpLight, LightControl, NoLight
from psafe.hub.recap import RecapStore
from psafe.hub.wizard import ADMIN_CALL_STEPS, INBOUND_GO_HOLD, WizardFSM

log = logging.getLogger("psafe.hub")

# 기억할 Control 송신 시각 수. 200 ms마다 1개 -> 64개 = 12.8초. 이보다 오래된 Control을 echo하면
# 왕복 시간을 모르는 것으로 본다 (= 근거 나이를 모름 -> EMPTY 불가).
SENT_HISTORY = 64


# 처리를 기다리는 버튼 입력 수. 넘치면 새 입력을 받지 않는다 (HTTP 503 -> D가 다시 누르라고 안내)
MAX_PENDING_ACTIONS = 16


def wizard_voice_hold(voice_dir: str | None) -> dict[WizardStep | str, float]:
    """위저드 단계별 음성 길이(초). 출력 FSM(ui/output_fsm.py)이 그 단계에서 내는 음성 파일을 읽는다.
    파일이 없거나 읽지 못하면 그 단계는 기다리지 않는다 (시간 설정만)."""
    if not voice_dir:
        return {}
    from psafe.ui.output_fsm import DEFAULT_LOOKS, INBOUND_GO_VOICE, OutState   # ui는 C 안에서만 쓰므로 늦게 읽는다
    root = Path(voice_dir)
    if not root.is_absolute() and not root.is_dir():          # 저장소 밖에서 실행해도 저장소의 폴더를 찾는다
        alt = Path(__file__).resolve().parents[3] / voice_dir
        if alt.is_dir():
            root = alt
    hold: dict[WizardStep | str, float] = {}
    pairs: list[tuple[WizardStep | str, str | None]] = [(s, DEFAULT_LOOKS[OutState(s.value)].voice) for s in WizardStep]
    pairs.append((INBOUND_GO_HOLD, INBOUND_GO_VOICE))
    for step, name in pairs:
        if not name:
            continue
        path = root / f"{name}.wav"
        try:
            with wave.open(str(path), "rb") as w:
                hold[step] = w.getnframes() / float(w.getframerate())
        except (OSError, EOFError, wave.Error, ZeroDivisionError) as e:
            log.warning("wizard voice %s: %s (자동 전환은 시간 설정만 따른다)", path, e)
    log.info("wizard voice hold: %s", ", ".join(f"{getattr(s, 'value', s)} {t:.1f}s" for s, t in hold.items()) or "none")
    return hold


@dataclass
class ActionTicket:
    """버튼 입력 1개. HTTP 스레드가 넣고, heartbeat 스레드가 처리한 뒤 done을 켠다."""
    action: str
    token: int | None
    plate: str | None = None          # inbound(차량 번호 입력)일 때만. 기록하지 않는다
    done: threading.Event = field(default_factory=threading.Event)
    accepted: bool = False


@dataclass
class HubResult:
    verdicts: list[Verdict] = field(default_factory=list)   # record=True일 때만
    heartbeats: int = 0
    error: str | None = None


class Hub:
    """C의 부품 묶음. 수신 처리와 판정 1회를 함수로 제공한다 (Runner와 시뮬레이션이 공유)."""

    def __init__(self, cfg: HubAppConfig, clock: Clock, transport: Transport | None = None,
                 outputs: list[VerdictOutput] | None = None, first_confirm_id: int | None = None):
        h = cfg.hub
        self.cfg = cfg
        self.clock = clock
        self.node = h.node
        self.boot = new_boot_id()
        self.peers: dict[str, Address] = {n.name: parse_address(n.address) for n in h.nodes}
        if transport is None:             # 실제 UDP: 이름 주소는 보낼 때마다 조회되므로 IP만 받는다
            for name, addr in self.peers.items():
                require_ip(addr, f"hub.nodes[{name}].address")
        self.transport = transport or UdpTransport(require_ip(parse_address(h.bind), "hub.bind"))
        self.tracker: PeerTracker[Report] = PeerTracker(h.node_timeout_ms / 1000.0, expected=set(self.peers))
        self.wizard = None
        wizard_on = h.wizard is not None and h.wizard.enabled
        # 적외선 조명 (hub/light.py). hub.light.url이 있으면 조명 Pi에 HTTP로 켬/끔을 보내고, 위저드는 켜짐 답을 기다린다
        use_light = wizard_on and h.light.url is not None
        if wizard_on:
            self.wizard = WizardFSM(list(self.peers), h.wizard, h.confirm_timeout_s,
                                    h.max_evidence_age_ms, first_confirm_id=first_confirm_id,
                                    voice_hold_s=wizard_voice_hold(h.wizard.voice_dir),
                                    light_timeout_s=h.light.confirm_timeout_s if use_light else None)
        # 위저드가 켜져 있으면 확인 요청은 위저드만 보낸다. Aggregator는 노드별 실시간 상태만 만든다
        self.aggregator = Aggregator(
            list(self.peers), max_evidence_age_ms=h.max_evidence_age_ms,
            confirm_timeout_s=h.confirm_timeout_s, first_confirm_id=first_confirm_id,
            auto_confirm=self.wizard is None,
        )
        self.cycle = CycleFSM(list(self.peers), h.cycle) if (h.cycle is not None and h.cycle.enabled) else None
        self._actions: queue.Queue[ActionTicket] = queue.Queue(maxsize=MAX_PENDING_ACTIONS)
        # 탐지 근거 사진 (메모리 전용). 위저드가 있을 때만: 사진은 위저드의 검사 번호에 묶인다
        self.evidence = EvidenceStore(self.peers) if self.wizard is not None else None
        # RGB 하차 인원 (표시 전용). 위저드가 있고 exit_nodes가 있을 때만
        self.exit_counter = (ExitCounter(h.wizard.exit_nodes, h.wizard.exit_window_s)
                             if self.wizard is not None and h.wizard.exit_nodes else None)
        self._last_exit_count: int | None = None
        # 측면 인원은 exit 노드(RGB) 결과를 받지 않는다: 출입문 앞 운전자·행인이 "측면 인원"이 되면 경고가 과다해진다
        side = [n for n in self.peers if not (h.wizard is not None and n in h.wizard.exit_nodes)]
        self.recap = RecapStore(side, h.recap) if h.recap.enabled else None
        self._tick_latest: dict = {}                 # 이번 하트비트의 노드 최신 보고 (exit_count_now용)
        self.extension: HubExtension | None = None   # 확장 지점 (hub/extension.py). 기본 None = 예전과 같다
        # 위저드 단계가 바뀌어 켬/끔이 달라질 때만 보낸다 (_sync_light). 장치가 없으면 NoLight (켬 = 곧바로 확인)
        self.light: LightControl = (HttpLight(h.light.url, h.light.request_timeout_s, h.light.retry_s,
                                              clock=self.clock.now)
                                    if use_light else NoLight())
        if use_light:
            log.info("IR light: device %s (confirm timeout %.1fs)", h.light.url, h.light.confirm_timeout_s)
        self._light_on: bool | None = None
        self._light_failures = 0
        self._session: int | None = None
        self._next_session = 0
        # submit_action·put_evidence·get_evidence: 버튼 입력과 사진을 받는 출력(state_server)에 주입한다.
        # hub가 ui를 import하지 않게 함수로 넘긴다.
        # 위저드가 꺼져 있으면 None을 넘겨 상태 서버가 기존처럼 404(wizard·evidence)·501(sos)로 답하게 한다
        ev = self.evidence
        inject = {
            "clock": clock,
            "submit_action": self.submit_action if self.wizard is not None else None,
            "put_evidence": ev.put if ev is not None else None,
            "get_evidence": ev.get if ev is not None else None,
            "recap_store": self.recap,
        }
        self.outputs = outputs if outputs is not None else [
            VERDICT_OUTPUTS.create(o.name, inject, **o.options) for o in cfg.outputs
        ]
        self._lock = threading.Lock()
        # Control seq는 부팅마다 임의 값에서 시작한다: 재시작 전 seq에 대한 echo를 새 seq로 오인하지 않게
        self._seq = secrets.randbelow(2**31)
        self._sent: OrderedDict[int, float] = OrderedDict()   # Control seq -> 보낸 시각 (C 시계)
        self.counts: dict[str, int] = {"wrong_type": 0, "no_echo": 0}

    # ---- 수신 --------------------------------------------------------------

    def poll(self, timeout: float) -> bool:
        """데이터그램 1개를 처리한다. 받은 것이 없으면 False."""
        got = self.transport.recv(timeout)
        if got is None:
            return False
        msg = decode(got[0])
        if isinstance(msg, str):
            self._count(msg)
        elif not isinstance(msg, Report):
            self._count("wrong_type")
        else:
            now = self.clock.now()
            transit = self._transit(msg, now)
            with self._lock:
                r = self.tracker.feed(msg, now, transit)
            if r not in ("ok", "restart"):          # restart는 받아들인 것이다 (tracker.counts에 따로 있음)
                self._count(r)
        return True

    # ---- 버튼 입력 (위저드) -------------------------------------------------

    def queue_action(self, action: str, token: int | None, plate: str | None = None) -> ActionTicket | None:
        """버튼 입력을 쌓는다 (아무 스레드). 다음 tick()에서 처리된다. 위저드가 꺼져 있거나 큐가 차면 None."""
        if self.wizard is None:
            return None
        ticket = ActionTicket(action, token, plate)
        try:
            self._actions.put_nowait(ticket)
        except queue.Full:
            return None
        return ticket

    def submit_action(self, action: str, token: int | None, timeout_s: float = 1.0,
                      plate: str | None = None) -> bool | None:
        """버튼 입력 1개를 넣고 처리될 때까지 기다린다 (HTTP 스레드용).
        True = 받아들임, False = 무시함(위저드 꺼짐·단계나 token이 안 맞음), None = 처리되지 않음(큐가 참·C가 멈춤)."""
        if self.wizard is None:
            return False
        ticket = self.queue_action(action, token, plate)
        if ticket is None or not ticket.done.wait(timeout_s):
            return None
        return ticket.accepted

    def _apply_actions(self, now: float) -> None:
        assert self.wizard is not None
        while True:
            try:
                t = self._actions.get_nowait()
            except queue.Empty:
                return
            before = self.wizard.current
            t.accepted = self.wizard.handle(t.action, t.token, now, t.plate)
            if self.recap is not None:
                # 같은 틱에 초기화와 기동이 들어와도 이전 회차를 먼저 닫는다.
                if t.accepted and t.action == "admin_reset":
                    self._sync_recap_session(False)
                self._sync_recap_session(self.wizard.nodes_active)
            if not ({before, self.wizard.current} & ADMIN_CALL_STEPS or t.action == "sos"):   # 관리자 호출은 기록하지 않는다
                log.info("wizard action %s token=%s at %s -> %s",
                         t.action, t.token, before.value, "accepted" if t.accepted else "ignored")
            t.done.set()

    # ---- 판정 + 송신 --------------------------------------------------------

    def tick(self) -> Verdict:
        """하트비트 1회: 판정 -> 출력 -> Control 송신."""
        now = self.clock.now()
        with self._lock:
            latest = {n: self.tracker.latest(n, now) for n in self.peers}
        self._tick_latest = latest
        verdict = self.aggregator.step(latest, now)
        if self.extension is not None:
            self.extension.on_tick(self, latest, now)
        if self.wizard is not None:
            self._apply_actions(now)                 # 분석을 시작한 tick에 바로 confirm_id가 나간다
            verdict = self.wizard.step(verdict, latest, now)
            self._sync_light(self.wizard.light_on)
            if self.wizard.light_waiting and self.light.confirmed_on():
                at = getattr(self.light, "confirmed_at", None)
                self.wizard.light_confirmed(now if at is None else min(at, now))     # 조명 Pi가 켰다고 답함: 조명 안정 대기 뒤 분석 (안정 대기 0이면 바로)
            if self.wizard.light_failures != self._light_failures:
                self._light_failures = self.wizard.light_failures
                log.warning("IR light: light device did not confirm 'on' in time -> STANDBY (light_failed banner, %d so far)",
                            self._light_failures)
            confirm_id, active = self.wizard.confirm_id, self.wizard.nodes_active
            verdict = self._attach_evidence(verdict)
            verdict = self._attach_exit_count(verdict, latest, now)
        else:
            active = True                            # 위저드가 없으면 노드는 늘 판단한다
            if self.cycle is not None:
                verdict = self.cycle.step(verdict, latest, now)
                if self.cycle.take_confirm_reset():
                    self.aggregator.invalidate_confirm()
            confirm_id = self.aggregator.confirm_id
        if self.recap is not None:
            self._sync_recap_session(active)         # 하차 장면 세션은 위저드 세션에만 묶는다 (확장의 깨우기 제외)
            verdict = self._attach_recap(verdict)
        verdict = self._attach_exit_gap(verdict)
        if self.extension is not None:
            if self.extension.wake(now):
                active = True                        # 확장이 노드를 깨움 (예: 진입 때 탑승 인원 세기)
            verdict = self.extension.decorate(verdict, now)
        self.show_all(verdict)
        self.send_control(confirm_id, active)
        return verdict

    def _sync_light(self, on: bool) -> None:
        """조명 켬/끔이 바뀔 때만 장치에 보낸다. 장치 오류로 하트비트가 멈추지 않게 한다."""
        if on == self._light_on:
            return
        self._light_on = on
        try:
            self.light.set(on)
        except Exception:                            # noqa: BLE001 - 조명 실패가 판정·화면을 멈추면 안 된다
            log.exception("light %s failed", "on" if on else "off")

    def _attach_evidence(self, verdict: Verdict) -> Verdict:
        """위저드 단계에 맞춰 사진 보관함을 갱신하고(바뀌면 이전 사진 삭제), 받은 사진 목록을 판정에 붙인다."""
        assert self.wizard is not None and self.evidence is not None
        self.evidence.set_active(self.wizard.evidence_id)
        active, photos = self.evidence.listing()
        if verdict.wizard is None or active is None:
            return verdict
        return replace(verdict, wizard=replace(verdict.wizard, evidence_id=active, evidence=photos))

    def exit_count_now(self, now: float) -> int | None:
        """이번 하트비트에 받은 보고까지 반영한 RGB 하차 인원 (세션 밖·모르면 None). 확장이 읽는다."""
        if self.exit_counter is None:
            return None
        return self.exit_counter.current(self._tick_latest, now)

    def _attach_exit_count(self, verdict: Verdict, latest, now: float) -> Verdict:
        """RGB 하차 인원을 위저드 정보에 붙인다 (표시 전용). 값이 바뀔 때 로그 한 줄 (현장 기록용)."""
        if self.exit_counter is None or verdict.wizard is None:
            return verdict
        n = self.exit_counter.step(self.wizard.nodes_active, latest, now)
        if n != self._last_exit_count:
            if verdict.wizard.step not in ADMIN_CALL_STEPS:
                log.info("exit count %s -> %s (step %s)", self._last_exit_count, n, verdict.wizard.step.value)
            self._last_exit_count = n
        return replace(verdict, wizard=replace(verdict.wizard, exit_count=n))

    def _sync_recap_session(self, active: bool) -> None:
        assert self.recap is not None
        if active and self._session is None:
            self._session = self._next_session
            self._next_session = (self._next_session + 1) % (MAX_SEQ + 1)
            self.recap.set_active((self.boot, self._session))
        elif not active and self._session is not None:
            self.recap.set_active(None)
            self._session = None

    def _attach_recap(self, verdict: Verdict) -> Verdict:
        assert self.recap is not None
        w = verdict.wizard
        if w is None or self._session is None:
            return verdict
        return replace(verdict, wizard=replace(w, recap=self.recap.listing()))

    def _attach_exit_gap(self, verdict: Verdict) -> Verdict:
        """측면이 본 인원(recap)과 RGB 하차 인원(exit_count) 비교 (표시 전용, 판정에 쓰지 않는다).

        측면 인원은 "문이 열릴 때 보인 최소 인원"이다: 차 안에 남은 사람도 들어간다. 그래서 한 방향만 쓴다.
        측면 > 하차 -> exit_gap = 차이 ("남은 사람이 있을 수 있음"). 같거나 적으면 None: "모두 내렸다"는 뜻이 아니다.
        둘 중 하나라도 모르면 None.
        """
        w = verdict.wizard
        if w is None or w.recap is None or w.recap[0] is None or w.exit_count is None:
            return verdict
        gap = w.recap[0] - w.exit_count
        if gap < 1:
            return verdict
        return replace(verdict, wizard=replace(w, exit_gap=gap))

    def show_all(self, verdict: Verdict) -> None:
        for o in self.outputs:
            try:
                o.show(verdict)
            except Exception:
                log.exception("verdict output %s failed", type(o).__name__)

    def _transit(self, r: Report, now: float) -> float | None:
        """노드 -> C 전달 시간의 상한 = 왕복 시간 (E-21). 모두 C 시계의 길이로만 계산한다:
            RTT = (Report 받은 시각 - echo한 Control을 보낸 시각) - 노드가 들고 있던 시간
        한 방향 지연은 왕복 시간보다 클 수 없다. echo가 없거나 모르는 seq면 None (= 근거 나이를 모름)."""
        with self._lock:
            sent_at = None if r.echo_seq is None else self._sent.get(r.echo_seq)
        if sent_at is None:
            self._count("no_echo")
            return None
        rtt = (now - sent_at) - r.echo_hold_ms / 1000.0
        return max(0.0, rtt)

    def send_control(self, confirm_id: int | None, active: bool = True) -> None:
        with self._lock:
            self._seq = (self._seq + 1) % (MAX_SEQ + 1)
            seq = self._seq
            self._sent[seq] = self.clock.now()
            while len(self._sent) > SENT_HISTORY:
                self._sent.popitem(last=False)
        data = encode(Control(self.node, self.boot, seq, confirm_id, active, self._session if active else None))
        for addr in self.peers.values():
            self.transport.send(data, addr)

    def shutdown_verdict(self) -> Verdict:
        now = self.clock.now()
        views = tuple(NodeView(n, False, None, 0, "shutdown", None, None) for n in self.peers)
        return Verdict(VerdictKind.UNKNOWN, "shutdown", views, None, now)

    def snapshot_counts(self) -> tuple[dict[str, int], dict[str, int]]:
        """수신·거부 카운터의 스레드 안전한 스냅샷."""
        with self._lock:
            return dict(self.tracker.counts), dict(self.counts)

    def _count(self, key: str) -> None:
        with self._lock:
            self.counts[key] = self.counts.get(key, 0) + 1


class HubRunner:
    JOIN_TIMEOUT_S = 2.0

    def __init__(self, hub: Hub, record: bool = False, max_seconds: float | None = None):
        if isinstance(hub.clock, FakeClock):
            raise ValueError("HubRunner needs a real clock")
        self.hub = hub
        self.record = record
        self.max_seconds = max_seconds
        h = hub.cfg.hub
        self.period_s = h.heartbeat_ms / 1000.0
        self.metrics_interval_s = h.metrics_interval_s
        self.result = HubResult()
        self._stop = threading.Event()
        self._crashed: dict[str, str] = {}
        self._latest: Verdict | None = None

    def stop(self) -> None:
        self._stop.set()

    def run(self) -> HubResult:
        hub, r = self.hub, self.result
        with ExitStack() as stack:
            for o in hub.outputs:
                o.open()
                stack.callback(o.close)
            hub.transport.open()
            stack.callback(hub.transport.close)
            threads = [
                threading.Thread(target=self._guard("rx", self._rx_loop), name="hub-rx", daemon=True),
                threading.Thread(target=self._guard("heartbeat", self._heartbeat_loop), name="heartbeat", daemon=True),
            ]
            for t in threads:
                t.start()
            log.info("hub %s (boot %s) listening on %s, nodes %s",
                     hub.node, hub.boot, hub.cfg.hub.bind, ", ".join(f"{k}={v[0]}:{v[1]}" for k, v in hub.peers.items()))
            try:
                self._supervise(threads)
            except KeyboardInterrupt:
                log.info("interrupted")
            finally:
                self._stop.set()
                for t in threads:
                    t.join(self.JOIN_TIMEOUT_S)
                    if t.is_alive():
                        log.warning("thread %s did not stop; abandoning it", t.name)
                if hub.recap is not None:
                    hub._sync_recap_session(False)
                hub.show_all(hub.shutdown_verdict())
                try:
                    hub.light.close()                # 끝낼 때 조명 끔 (조명 Pi)
                except Exception:
                    log.exception("light close failed")
                try:
                    hub.send_control(None)
                except Exception:
                    log.exception("final control failed")
        rx_counts, rej_counts = hub.snapshot_counts()
        log.info("hub done: %d heartbeats, rx %s, rejected %s%s",
                 r.heartbeats, rx_counts, rej_counts, f", error: {r.error}" if r.error else "")
        return r

    def _guard(self, name, fn):
        def wrapped():
            try:
                fn()
            except Exception as e:
                log.exception("%s thread crashed", name)
                self._crashed[name] = f"{type(e).__name__}: {e}"
        return wrapped

    def _supervise(self, threads: list[threading.Thread]) -> None:
        hub, r = self.hub, self.result
        start = hub.clock.now()
        next_metrics = start + self.metrics_interval_s
        while not self._stop.is_set():
            if self._crashed:
                r.error = "; ".join(f"{k}: {v}" for k, v in self._crashed.items())
                log.error("stopping: %s", r.error)
                return
            if dead := [t.name for t in threads if not t.is_alive()]:
                r.error = f"thread(s) exited unexpectedly: {dead}"
                log.error("stopping: %s", r.error)
                return
            now = hub.clock.now()
            if self.max_seconds is not None and now - start >= self.max_seconds:
                return
            if now >= next_metrics:
                v = self._latest
                rx_counts, rej_counts = hub.snapshot_counts()
                log.info("status: %s | rx %s | rejected %s",
                         f"{v.kind.value} ({v.reason})" if v else "-", rx_counts, rej_counts)
                next_metrics = now + self.metrics_interval_s
            keep = True
            for o in hub.outputs:
                try:
                    keep = o.poll() and keep
                except Exception:
                    log.exception("verdict output %s.poll failed", type(o).__name__)
            if not keep:
                log.info("stop requested by output")
                return
            self._stop.wait(0.03)

    def _rx_loop(self) -> None:
        while not self._stop.is_set():
            self.hub.poll(0.05)

    def _heartbeat_loop(self) -> None:
        hub, r = self.hub, self.result
        next_t = hub.clock.now()
        while not self._stop.is_set():
            v = hub.tick()
            self._latest = v
            r.heartbeats += 1
            if self.record:
                r.verdicts.append(v)
            next_t += self.period_s
            delay = next_t - hub.clock.now()
            if delay < 0:
                next_t, delay = hub.clock.now(), 0.0
            self._stop.wait(delay)


def build_hub(cfg: HubAppConfig, clock: Clock | None = None, transport: Transport | None = None) -> Hub:
    return Hub(cfg, clock or RealClock(), transport)
