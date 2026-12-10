"""PC 화면 시험용 가짜 판정 Pi(C). 라즈베리파이 없이 숫자 키로 판정을 바꿔 화면을 확인한다.

    python -m psafe.tools.fake_hub --open          (저장소 폴더에서. pip install -e . 후)
      -> 브라우저에서 http://127.0.0.1:8080/?testkeys=1&debug=1 이 열린다

개발 PC 전용이다. Pi에 배포하는 실행 경로(python -m psafe --config ...)는 이 모듈을 import하지 않는다.

카메라 노드와 Aggregator만 숫자 키로 대신한다. 나머지는 실제 코드 그대로다:

    [숫자 키] -> Verdict -> 실제 출력 FSM(OutputFsm) -> 실제 상태 서버(StateServer) -> /api/events (SSE)
                                                                                 -> 실제 화면(web/screen/)

그래서 화면에 나오는 색·제목·문구·요청 행동은 Pi C에서 나오는 것과 같다.
키는 이 터미널에서 눌러도 되고, 브라우저 화면을 클릭한 뒤 눌러도 된다 (?testkeys=1).

    1 비었음(EMPTY)            -> 초록 "대기 중입니다" (4로 사람을 본 뒤면 "확인이 끝났습니다")
    2 확인 중(A VERIFYING)     -> 노랑 "확인 중입니다"
    3 재확인 중(confirming)    -> 노랑 "확인 중입니다"
    4 사람 있음(B가 1명)        -> 노랑 "차량 안에 사람이 있습니다" + 요청 "차량 내부 확인"
    5 판단 불가(A 무응답)       -> 빨강 "확인할 수 없습니다"
    6 판단 불가(B 카메라 가림)  -> 빨강
    7 판단 불가(RGB 무응답)     -> 빨강
    8 판정 Pi 종료(shutdown)   -> 빨강 "시스템이 멈췄습니다"
    0 송신 멈춤/재개            -> 멈추면 화면이 1초 뒤 스스로 빨강 "화면 연결 끊김" (C가 죽은 상황)
    a 자동 시나리오 켜기/끄기   s SOS 응답 바꾸기 (501 미구현 <-> 성공)   h 도움말   q 종료

터치는 마우스 클릭으로 확인한다: [자주 묻는 질문], [관리자 호출] 버튼.
필요한 것: Python 3.11+, 저장소 폴더에서 pip install -e .   (numpy, pyyaml)
"""

import argparse
import json
import os
import sys
import threading
import time
import webbrowser
from http.server import ThreadingHTTPServer
from pathlib import Path

from psafe.common.clock import RealClock
from psafe.common.packets import State
from psafe.common.verdict import NodeView, Verdict, VerdictKind
from psafe.ui import state_server
from psafe.ui.state_server import StateServer

HEARTBEAT_S = 0.2                                # 실제 허브와 같은 200 ms


# ---- 판정 장면 (카메라 노드 + Aggregator 대신) ---------------------------------------

def nv(node, state, count=0, reason="clear", age=200.0, confirm=None):
    alive = state is not None
    return NodeView(node, alive, state, count, reason if alive else "timeout", age if alive else None,
                    confirm, 20.0 if alive else None)


CLEAR = State.CLEAR
SCENES = {
    # 키를 누르기 전: 실제 허브가 막 켜졌을 때처럼 카메라 노드 보고가 아직 없음 (키로는 고를 수 없음)
    "boot": ("시작 직후 (카메라 노드 보고 전)", VerdictKind.UNKNOWN, "A_timeout",
             lambda: (nv("A", None), nv("B", None), nv("RGB", None))),
    "1": ("비었음 (EMPTY, 재확인 통과)", VerdictKind.EMPTY, "confirmed",
          lambda: (nv("A", CLEAR, confirm="empty"), nv("B", CLEAR, confirm="empty"), nv("RGB", CLEAR, confirm="empty"))),
    "2": ("확인 중 (A가 아직 VERIFYING)", VerdictKind.CHECKING, "A_verifying",
          lambda: (nv("A", State.VERIFYING, reason="verifying"), nv("B", CLEAR), nv("RGB", CLEAR))),
    "3": ("재확인 중 (CONFIRM 진행)", VerdictKind.CHECKING, "confirming",
          lambda: (nv("A", CLEAR, confirm="pending"), nv("B", CLEAR, confirm="empty"), nv("RGB", CLEAR, confirm="pending"))),
    "4": ("사람 있음 (B 카메라가 1명)", VerdictKind.OCCUPIED, "person_B",
          lambda: (nv("A", CLEAR), nv("B", State.OCCUPIED, 1, "person_in_roi"), nv("RGB", CLEAR))),
    "5": ("판단 불가 (A 무응답)", VerdictKind.UNKNOWN, "A_timeout",
          lambda: (nv("A", None), nv("B", CLEAR), nv("RGB", CLEAR))),
    "6": ("판단 불가 (B 카메라 가림)", VerdictKind.UNKNOWN, "B_fault",
          lambda: (nv("A", CLEAR), nv("B", State.FAULT, reason="blackout"), nv("RGB", CLEAR))),
    "7": ("판단 불가 (RGB 무응답, Wi-Fi 끊김)", VerdictKind.UNKNOWN, "RGB_timeout",
          lambda: (nv("A", CLEAR), nv("B", CLEAR), nv("RGB", None))),
    "8": ("판정 Pi 종료 (shutdown)", VerdictKind.UNKNOWN, "shutdown",
          lambda: tuple(NodeView(n, False, None, 0, "shutdown", None, None) for n in ("A", "B", "RGB"))),
}

KEYS_HELP = "\n".join(f"  {k} {v[0]}" for k, v in SCENES.items() if len(k) == 1) + (
    "\n  0 송신 멈춤/재개 (C가 죽은 상황)\n  a 자동 시나리오\n  s SOS 응답 전환 (501 <-> 성공)\n  q 종료")

def make_verdict(key: str, now: float) -> Verdict:
    """키 하나 -> 실제 허브가 내는 것과 같은 형태의 Verdict."""
    _, kind, reason, nodes = SCENES[key]
    return Verdict(kind, reason, nodes(), None, now)


# 자동 시나리오: 차가 들어와 운전자가 내리고, 동승자가 남았다가 내리는 흐름 (키, 초)
AUTO = [("2", 3), ("3", 1), ("1", 4), ("4", 5), ("2", 3), ("3", 1), ("1", 4), ("6", 3), ("2", 3), ("3", 1), ("1", 4)]


class FakeHub:
    def __init__(self, server: StateServer):
        self.server = server
        self.clock = server.clock
        self.lock = threading.Lock()
        self.key = "boot"            # 실제 허브처럼 켜자마자 200 ms마다 판정을 보낸다 (노드 보고 전 = 판단 불가)
        self.paused = False
        self.auto = False
        self.sos_accept = False
        self.running = True

    # 실제 허브의 heartbeat와 같은 일: 200 ms마다 판정 -> 출력
    def heartbeat(self) -> None:
        last_line = None
        while self.running:
            with self.lock:
                key, paused = self.key, self.paused
            if not paused:
                label = SCENES[key][0]
                self.server.show(make_verdict(key, self.clock.now()))
                msg = json.loads(self.server.latest())
                line = (f"[C -> 화면] {label:28s} | 출력 상태 {msg['state']:16s} "
                        f"{msg['display']['color']:6s} \"{msg['display']['title']}\"")
                if line != last_line:
                    print(line, flush=True)
                    last_line = line
            time.sleep(HEARTBEAT_S)

    def auto_loop(self) -> None:
        i = 0
        while self.running:
            if not self.auto:
                time.sleep(0.1)
                continue
            key, dur = AUTO[i % len(AUTO)]
            with self.lock:
                self.key = key
            end = time.monotonic() + dur
            while self.running and self.auto and time.monotonic() < end:
                time.sleep(0.1)
            i += 1

    def on_key(self, k: str) -> None:
        k = k.strip().lower()[:1]
        if not k:
            return
        with self.lock:
            if k in SCENES and k != "boot":
                self.key, self.auto = k, False
            elif k == "0":
                self.paused = not self.paused
                print("[송신 멈춤] 판정 Pi가 죽은 상황 -> 화면이 1초 뒤 빨강이 되어야 함" if self.paused
                      else "[송신 재개]", flush=True)
            elif k == "a":
                self.auto = not self.auto
                print(f"[자동 시나리오 {'시작' if self.auto else '끝'}]", flush=True)
            elif k == "s":
                self.sos_accept = not self.sos_accept
                print(f"[SOS 응답] {'성공 {accepted: true}' if self.sos_accept else '501 미구현 (실제 서버와 같음)'}",
                      flush=True)
            elif k == "h":
                print(KEYS_HELP, flush=True)
            elif k == "q":
                self.running = False


class _QuietHTTPServer(ThreadingHTTPServer):
    """브라우저 탭을 닫을 때 생기는 연결 끊김 오류는 출력하지 않는다."""
    def handle_error(self, request, client_address):
        if isinstance(sys.exc_info()[1], (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)):
            return
        super().handle_error(request, client_address)


class KeyedStateServer(StateServer):
    """실제 상태 서버에 시험용 경로 2개만 더한다. 판정·화면 내용은 건드리지 않는다.

    POST /api/test/key   브라우저에서 누른 키 (화면 주소에 ?testkeys=1일 때만 화면이 보낸다)
    POST /api/sos        s 키로 성공 응답을 시험할 수 있게 한다 (기본은 실제 서버처럼 501)
    """
    hub: FakeHub = None

    def open(self) -> None:
        base = state_server._handler(self)
        srv = self

        class Handler(base):
            def do_POST(self):
                path = self.path.split("?", 1)[0]
                if path == "/api/test/key":
                    n = int(self.headers.get("Content-Length") or 0)
                    srv.hub.on_key(self.rfile.read(n).decode("utf-8", "replace"))
                    self._send(200, b"{}", "application/json")
                elif path == "/api/sos" and srv.hub.sos_accept:
                    self._drain_body()
                    print("[SOS] 화면에서 관리자 호출 요청 받음 -> accepted", flush=True)
                    self._send(200, b'{"accepted": true}', "application/json; charset=utf-8")
                else:
                    if path == "/api/sos":
                        print("[SOS] 화면에서 관리자 호출 요청 받음 -> 501 (미구현)", flush=True)
                    super().do_POST()

        self._httpd = _QuietHTTPServer(self.address, Handler)
        self._httpd.daemon_threads = True
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()


def read_keys(hub: FakeHub) -> None:
    """터미널 키 입력. Windows는 msvcrt, macOS·Linux는 cbreak 모드. 터미널이 아니면 줄 단위."""
    if os.name == "nt":
        import msvcrt
        while hub.running:
            if msvcrt.kbhit():
                hub.on_key(msvcrt.getwch())
            time.sleep(0.03)
        return
    if not sys.stdin.isatty():
        for line in sys.stdin:
            hub.on_key(line)
            if not hub.running:
                return
        return
    import select, termios, tty
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    try:
        tty.setcbreak(fd)
        while hub.running:
            if select.select([sys.stdin], [], [], 0.1)[0]:
                hub.on_key(sys.stdin.read(1))
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)


def main() -> int:
    p = argparse.ArgumentParser(description="PC 화면 시험용 가짜 판정 Pi(C)")
    p.add_argument("--port", type=int, default=8080)
    p.add_argument("--bind", default="127.0.0.1", help="다른 기기(태블릿 등)에서 보려면 0.0.0.0")
    p.add_argument("--open", action="store_true", help="브라우저 자동으로 열기")
    p.add_argument("--static-dir", default="web/screen", help="화면 파일 폴더 (기본: 저장소 폴더 기준 web/screen)")
    p.add_argument("--occupied-block-s", type=float, default=None,
                   help="사람 있음이 이 시간(초) 계속되면 빨강 '운행할 수 없습니다' (실제 설정은 아직 미정 -> 기본 끔)")
    args = p.parse_args()

    if not (Path(args.static_dir) / "index.html").is_file():
        print(f"[오류] {args.static_dir}/index.html이 없습니다. 저장소 폴더에서 실행하세요 (또는 --static-dir).")
        return 1
    clock = RealClock()
    server = KeyedStateServer(clock, bind=f"{args.bind}:{args.port}", static_dir=args.static_dir,
                             exterior=["RGB"], occupied_block_s=args.occupied_block_s)
    hub = FakeHub(server)
    server.hub = hub
    try:
        server.open()
    except OSError as e:
        print(f"[오류] 포트 {args.port}를 열 수 없습니다 ({e}). 다른 포트: --port 8081")
        return 1

    url = f"http://127.0.0.1:{args.port}/?testkeys=1&debug=1"
    print("=" * 72)
    print(" 가짜 판정 Pi(C) - PC 화면 시험")
    print(f" 화면 주소: {url}")
    print(" 키: 1 비었음  2 확인 중  3 재확인  4 사람 있음  5~7 판단 불가  8 C 종료")
    print("     0 송신 멈춤/재개  a 자동 시나리오  s SOS 응답 전환  h 도움말  q 종료")
    print(" 키를 누르기 전에는 실제 허브가 막 켜졌을 때처럼 '확인할 수 없습니다'(빨강)입니다.")
    print("=" * 72, flush=True)
    if args.open:
        webbrowser.open(url)

    threading.Thread(target=hub.heartbeat, daemon=True).start()
    threading.Thread(target=hub.auto_loop, daemon=True).start()
    try:
        read_keys(hub)
    except KeyboardInterrupt:
        pass
    hub.running = False
    server.show(make_verdict("8", clock.now()))
    time.sleep(0.3)
    server.close()
    print("종료")
    return 0


if __name__ == "__main__":
    sys.exit(main())
