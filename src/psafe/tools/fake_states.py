"""Pi C 대용 시험 서버: 숫자 키로 **출력 상태 8종**을 골라 Pi D(화면·음성·LED)에 보낸다.

    Pi C:  python3 -m psafe.tools.fake_states --bind 0.0.0.0:8080
    Pi D:  python3 deploy/pi_d/app_kiosk.py --server http://<C IP>:8080 --timing

    부팅 자동 실행(키보드 없음): --headless  (deploy/pi_c/exitguard-c.service)
      이때 키는 HTTP로 보낸다:  curl -d 4 http://<C IP>:8080/api/test/key
      또는 Pi D 실행기를 --testkeys로 띄우고 Pi D에 꽂은 키보드로 누른다.

판정(Aggregator)과 출력 FSM의 상태 결정을 건너뛰고, 출력 상태를 직접 고른다. 나머지(상태 메시지
규격 v1, 실제 상태 서버의 HTTP·SSE, 화면 파일 제공)는 실제 Pi C 코드 그대로다. 그래서 D 쪽은
실기와 똑같은 경로로 받는다. 화면 문구·색·음성 이름은 ui/output_fsm.py의 DEFAULT_LOOKS를 쓴다.

    키  출력 상태          화면·LED   음성
    1   STARTING          빨강       (없음)
    2   CONFIRMED         초록       confirmed  운행 허가 O (검사 완료)
    3   CHECKING          노랑       checking
    4   OCCUPIED          노랑       occupied   + 요청 카드 "차량 내부 확인"
    5   OCCUPIED_BLOCKED  빨강       blocked
    6   UNKNOWN           빨강       unknown
    7   SHUTDOWN          빨강       (없음)
    8   IDLE              초록       (없음)     운행 허가 O (차 진입 전 대기)
    0   송신 멈춤/재개 (C가 멈춘 상황: D가 1초 뒤 스스로 빨강 + link_lost)
    a   자동 순환 (1~8을 4초씩)    s SOS 응답 전환    h 도움말    q 종료

실제 출력 FSM과 다른 점: 키를 누를 때마다 음성을 바로 낸다 (voice_gap_s 간격을 두지 않음). 같은 키를
다시 누르면 같은 음성을 다시 낸다. 장치 시험이 목적이기 때문이다.
"""

import argparse
import threading
import time
from datetime import datetime
from pathlib import Path

from psafe.common.clock import RealClock
from psafe.common.packets import State
from psafe.common.verdict import NodeView, Verdict, VerdictKind
from psafe.tools.fake_hub import KeyedStateServer, read_keys
from psafe.ui.contract import LEVEL_COLORS, Display, to_json
from psafe.ui.output_fsm import DEFAULT_LOOKS, Frame, OutState
from psafe.ui.state_server import _offer, compose, wall_time

HEARTBEAT_S = 0.2

KEYS: dict[str, OutState] = {
    "1": OutState.STARTING,
    "2": OutState.CONFIRMED,
    "3": OutState.CHECKING,
    "4": OutState.OCCUPIED,
    "5": OutState.OCCUPIED_BLOCKED,
    "6": OutState.UNKNOWN,
    "7": OutState.SHUTDOWN,
    "8": OutState.IDLE,
}

# 출력 상태 -> 그 상태를 만드는 판정 (상태 메시지의 verdict 블록과 안전 규칙 검사용)
_VERDICTS = {
    OutState.IDLE: (VerdictKind.EMPTY, "confirmed", State.CLEAR, 0),
    OutState.CONFIRMED: (VerdictKind.EMPTY, "confirmed", State.CLEAR, 0),
    OutState.CHECKING: (VerdictKind.CHECKING, "A_verifying", State.VERIFYING, 0),
    OutState.OCCUPIED: (VerdictKind.OCCUPIED, "person_A", State.OCCUPIED, 1),
    OutState.OCCUPIED_BLOCKED: (VerdictKind.OCCUPIED, "person_A", State.OCCUPIED, 1),
    OutState.UNKNOWN: (VerdictKind.UNKNOWN, "A_timeout", None, 0),
    OutState.SHUTDOWN: (VerdictKind.UNKNOWN, "shutdown", None, 0),
}

AUTO_S = 4.0


def stamp() -> str:
    return datetime.now().strftime("%H:%M:%S.%f")[:-3]


def make_verdict(state: OutState, now: float) -> Verdict | None:
    """STARTING은 판정 전이라 None."""
    if state == OutState.STARTING:
        return None
    kind, reason, a_state, count = _VERDICTS[state]
    if a_state is None:
        a = NodeView("A", False, None, 0, "shutdown" if state == OutState.SHUTDOWN else "timeout", None, None)
    else:
        a = NodeView("A", True, a_state, count, reason, 150.0, "empty" if kind == VerdictKind.EMPTY else None, 20.0)
    b = NodeView("B", True, State.CLEAR, 0, "clear", 150.0, "empty" if kind == VerdictKind.EMPTY else None, 20.0)
    if state == OutState.SHUTDOWN:
        b = NodeView("B", False, None, 0, "shutdown", None, None)
    return Verdict(kind, reason, (a, b), None, now)


class StatePublisher:
    """고른 출력 상태를 200 ms마다 실제 상태 서버로 내보낸다."""

    def __init__(self, server: KeyedStateServer):
        self.server = server
        self.clock = server.clock
        self.lock = threading.Lock()
        self.state = OutState.STARTING
        self.voice_name: str | None = None
        self.voice_seq = 0
        self.paused = False
        self.auto = False
        self.sos_accept = False
        self.running = True

    def select(self, state: OutState) -> None:
        with self.lock:
            self.state = state
            voice = DEFAULT_LOOKS[state].voice
            if voice:                                  # 키를 누를 때마다 음성 1번
                self.voice_seq += 1
                self.voice_name = voice
        look = DEFAULT_LOOKS[state]
        print(f"{stamp()} [C 송신] {state.value:16s} {LEVEL_COLORS[look.level]:6s} \"{look.title}\""
              f"{'  음성 ' + voice if voice else ''}", flush=True)

    def message(self) -> str:
        with self.lock:
            state, vname, vseq = self.state, self.voice_name, self.voice_seq
        look = DEFAULT_LOOKS[state]
        display = Display(look.level, LEVEL_COLORS[look.level], look.title, look.message, look.action)
        frame = Frame(state, display, vname, vseq, permit=state in (OutState.IDLE, OutState.CONFIRMED))
        with self.server._lock:
            self.server._seq += 1
            seq = self.server._seq
        return to_json(compose(frame, make_verdict(state, self.clock.now()), seq, wall_time(), frozenset()))

    def publish(self) -> None:
        text = self.message()                          # contract 규칙 검사를 통과해야 만들어진다
        with self.server._lock:
            self.server._latest = text
            clients = list(self.server._clients)
        for q in clients:
            _offer(q, text)

    def heartbeat(self) -> None:
        while self.running:
            if not self.paused:
                self.publish()
            time.sleep(HEARTBEAT_S)

    def auto_loop(self) -> None:
        i = 0
        while self.running:
            if self.auto:
                self.select(KEYS[str(i % len(KEYS) + 1)])
                i += 1
                end = time.monotonic() + AUTO_S
                while self.running and self.auto and time.monotonic() < end:
                    time.sleep(0.1)
            else:
                time.sleep(0.1)

    def on_key(self, k: str) -> None:
        k = k.strip().lower()[:1]
        if k in KEYS:
            self.auto = False
            self.select(KEYS[k])
        elif k == "0":
            self.paused = not self.paused
            print(f"{stamp()} [C] 송신 {'멈춤 -> D는 1초 뒤 빨강 + link_lost' if self.paused else '재개'}", flush=True)
        elif k == "a":
            self.auto = not self.auto
            print(f"[C] 자동 순환 {'시작 (4초마다 1->8)' if self.auto else '끝'}", flush=True)
        elif k == "s":
            self.sos_accept = not self.sos_accept
            print(f"[C] SOS 응답: {'성공' if self.sos_accept else '501 미구현'}", flush=True)
        elif k == "h":
            print(__doc__.split("\n\n")[3], flush=True)
        elif k == "q":
            self.running = False


def main() -> int:
    p = argparse.ArgumentParser(description="Pi C 대용: 출력 상태 8종을 숫자 키로 Pi D에 보냄")
    p.add_argument("--bind", default="0.0.0.0:8080", help="Pi D가 접속할 주소 (기본 0.0.0.0:8080)")
    p.add_argument("--static-dir", default="web/screen")
    p.add_argument("--headless", action="store_true",
                   help="키보드 없이 실행 (부팅 자동 실행용). 키는 POST /api/test/key 로. 종료는 SIGTERM")
    p.add_argument("--start", default="1",
                   help="STARTING 다음에 넘어갈 상태 키 (기본 1=그대로, 2=IDLE, a=자동 순환)")
    p.add_argument("--start-delay", type=float, default=3.0, help="--start 키를 누르기까지 초 (기본 3)")
    args = p.parse_args()
    if not (Path(args.static_dir) / "index.html").is_file():
        print(f"[오류] {args.static_dir}/index.html이 없습니다. 저장소 폴더에서 실행하세요.")
        return 1

    server = KeyedStateServer(RealClock(), bind=args.bind, static_dir=args.static_dir, exterior=[])
    pub = StatePublisher(server)
    server.hub = pub
    try:
        server.open()
    except OSError as e:
        print(f"[오류] {args.bind}를 열 수 없습니다 ({e}). hub_c나 다른 시험 서버가 떠 있지 않은지 확인")
        return 1

    print("=" * 72)
    print(" Pi C 시험 서버: 출력 상태 8종 -> Pi D (화면 · 음성 · LED)")
    print(f" 주소: http://{args.bind}   (Pi D: app_kiosk.py --server http://<이 Pi의 IP>:{server.port})")
    print(" 1 STARTING  2 CONFIRMED  3 CHECKING  4 OCCUPIED  5 OCCUPIED_BLOCKED  6 UNKNOWN  7 SHUTDOWN  8 IDLE")
    print(" 0 송신 멈춤/재개   a 자동 순환   s SOS   h 도움말   q 종료")
    print("=" * 72, flush=True)
    pub.select(OutState.STARTING)
    threading.Thread(target=pub.heartbeat, daemon=True).start()
    threading.Thread(target=pub.auto_loop, daemon=True).start()
    if args.start != "1":               # 부팅 직후 STARTING을 잠깐 보인 뒤 넘어감
        threading.Timer(args.start_delay, pub.on_key, (args.start,)).start()
    try:
        if args.headless:
            # systemd가 끌 때(SIGTERM)도 SHUTDOWN을 보내고 닫는다
            import signal
            signal.signal(signal.SIGTERM, lambda *_: setattr(pub, "running", False))
            print(f" 키보드 없음: curl -d <키> http://<이 Pi의 IP>:{server.port}/api/test/key", flush=True)
            while pub.running:
                time.sleep(0.2)
        else:
            read_keys(pub)
    except KeyboardInterrupt:
        pass
    pub.running = False
    pub.select(OutState.SHUTDOWN)
    pub.publish()
    time.sleep(0.3)
    server.close()
    print("종료")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
