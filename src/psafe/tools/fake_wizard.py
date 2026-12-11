"""터치 위저드 시연 (카메라 없이): 가짜 카메라 노드 A·B·RGB + **실제 판정 Pi(C) 코드**.

    python -m psafe.tools.fake_wizard                 (저장소 폴더에서. 노트북·Pi D 어디서나)
    python -m psafe.tools.fake_wizard --wifi field    (현장 Wi-Fi 지연 흉내: 한 방향 0.3~0.6초, 왕복 약 0.8초)
    브라우저: http://127.0.0.1:8080/     Pi D: python3 deploy/pi_d/app_kiosk.py --server http://<이 PC IP>:8080 (이때 --bind 0.0.0.0)

화면을 두 번 눌러 분석을 시작(대기 -> 인사 -> 분석)하고, 터미널 키로 "카메라가 지금 무엇을 보는지"를 바꾼다.
노드는 UDP 보고(Report)만 흉내 내고, 나머지는 실기와 같은 코드가 돈다:

    [키] 가짜 노드 -> 모의 네트워크(지연) -> 실제 Hub(수신·왕복 시간·Aggregator·WizardFSM)
         -> 실제 상태 서버(/api/events, POST /api/wizard/*) -> 화면 · Pi D

    키   카메라가 보는 것                       분석(ANALYZING)을 시작하면
    1    모두 비어 있음                         3초 뒤 초록 SAFE -> 차량 번호 입력
    2    B(실내)가 사람 1명                      빨강 WARNING [하차했습니다] (감지: B. 가짜 노드라 사진 없음)
    3    RGB(외부)가 사람 1명 (화면 앞 이용자 등)    빨강 WARNING (RGB roi에서 화면 앞 자리를 빼야 하는 이유)
    4    A 카메라 고장 (가림·암전)               3초 뒤 빨강 WARNING "내부를 확인할 수 없습니다" (사유 confirm_fault_A, 사진 없음)
    5    RGB 무응답 (Wi-Fi 끊김)                 8초 뒤 빨강 WARNING 확인 불가 (RGB 답을 제한 시간까지 기다린 뒤, confirm_timeout)
    6    A가 느림 (10장 확인에 5초)               5초 뒤 초록 SAFE
    7    카메라 모두 고장                        3초 뒤 빨강 WARNING 확인 불가. [하차했습니다] 뒤 또 확인 불가면 ALERT
         (확인 불가 = 차단. v1.0-demo는 4·5·7 모두 초록 SAFE였다)
    w    현장 Wi-Fi 지연 켜기/끄기
    0    C 멈춤/재개 (판정이 멈춘 상황)           화면이 1초 뒤 스스로 빨강 "연결이 끊겼습니다"
    h 도움말 · q 종료
"""

import argparse
import logging
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from psafe.common.clock import Clock, RealClock
from psafe.common.messages import Control, Report, decode, encode
from psafe.common.packets import State
from psafe.common.transport import LinkFault, LoopbackNetwork, LoopbackTransport
from psafe.common.verdict import Verdict
from psafe.hub import Hub
from psafe.hub.config import parse_hub_config
from psafe.tools.fake_hub import read_keys
from psafe.ui import register_server_outputs

HEARTBEAT_S = 0.2
HUB_ADDR = ("c", 5005)
NODE_ADDRS = {"A": ("a", 5006), "B": ("b", 5007), "RGB": ("rgb", 5008)}
CONFIRM_S = 2.0                  # 노드가 '요청 이후 깨끗한 프레임 10장'을 채우는 시간 (추론 약 5 fps)
SLOW_CONFIRM_S = 5.0
FIELD_WIFI = LinkFault(delay_s=0.3, jitter_s=0.3)   # 한 방향 0.3~0.6초 -> 왕복 약 0.6~1.2초 (현장 중앙값 약 0.8초)


@dataclass
class WizardNodeSim:
    """노드 하나의 흉내. 실제 노드의 ConfirmTracker처럼 '요청을 받은 뒤' 프레임만 센다.
    mode: clear | person | fault | timeout | slow"""
    name: str
    mode: str = "clear"
    seq: int = 0
    last_control: Control | None = None
    seen_confirm: int | None = None
    seen_at: float = 0.0

    def report(self, now: float) -> Report | None:
        if self.mode == "timeout":
            return None
        c = self.last_control
        cid = None if c is None else c.confirm_id
        if c is not None and not c.active:                     # C 대기 화면: 실제 노드처럼 추론을 쉰다
            self.seq += 1
            return Report(self.name, "sim-" + self.name, self.seq, State.INIT, False, 0, "standby", None,
                          None, None, c.seq, 0)
        state, count, reason, age = {
            "clear": (State.CLEAR, 0, "clear", 300),
            "slow": (State.CLEAR, 0, "clear", 300),
            "person": (State.OCCUPIED, 1, "person_in_roi", 300),
            "fault": (State.FAULT, 0, "too_dark", None),
        }[self.mode]
        answer = None
        if cid is not None:
            if cid != self.seen_confirm:
                self.seen_confirm, self.seen_at = cid, now
            if state == State.OCCUPIED:
                answer = "occupied"
            elif state == State.FAULT:
                answer = "fault"
            else:
                need = SLOW_CONFIRM_S if self.mode == "slow" else CONFIRM_S
                answer = "empty" if now - self.seen_at >= need else "pending"
        self.seq += 1
        return Report(self.name, "sim-" + self.name, self.seq, state, state == State.CLEAR, count, reason, age,
                      cid if answer else None, answer,
                      None if c is None else c.seq, None if c is None else 0)   # 받은 Control을 echo (왕복 시간)


SCENES = {
    "1": ("모두 비어 있음", {"A": "clear", "B": "clear", "RGB": "clear"}),
    "2": ("B(실내) 사람 1명", {"A": "clear", "B": "person", "RGB": "clear"}),
    "3": ("RGB(외부) 사람 1명", {"A": "clear", "B": "clear", "RGB": "person"}),
    "4": ("A 카메라 고장", {"A": "fault", "B": "clear", "RGB": "clear"}),
    "5": ("RGB 무응답", {"A": "clear", "B": "clear", "RGB": "timeout"}),
    "6": ("A 느림 (5초)", {"A": "slow", "B": "clear", "RGB": "clear"}),
    "7": ("카메라 모두 고장", {"A": "fault", "B": "fault", "RGB": "fault"}),
}


def hub_config(bind: str, static_dir: str) -> dict:
    """실기 config/field/hub_c.yaml과 같은 판정 값 (주소만 모의 네트워크)."""
    return {
        "hub": {
            "node": "C", "bind": f"{HUB_ADDR[0]}:{HUB_ADDR[1]}",
            "nodes": [{"name": n, "address": f"{a[0]}:{a[1]}"} for n, a in NODE_ADDRS.items()],
            "heartbeat_ms": 200, "node_timeout_ms": 2500, "max_evidence_age_ms": 3000, "confirm_timeout_s": 8.0,
            "wizard": {"enabled": True, "max_retries": 2, "analysis_s": 3.0, "light_settle_s": 0.5, "voice_dir": "assets/voice",
                       "input_timeout_s": 30.0},
        },
        "outputs": [{"name": "console", "options": {}},
                    {"name": "state_server", "options": {"bind": bind, "static_dir": static_dir}}],
    }


class FakeWizard:
    def __init__(self, clock: Clock, bind: str = "127.0.0.1:8080", static_dir: str = "web/screen"):
        register_server_outputs()
        self.clock = clock
        self.net = LoopbackNetwork(clock)
        cfg = parse_hub_config(hub_config(bind, static_dir))
        self.hub = Hub(cfg, clock, transport=self.net.endpoint(HUB_ADDR))   # 출력은 실제 주입 경로로 만든다
        self.server = next(o for o in self.hub.outputs if hasattr(o, "submit_action"))
        self.eps: dict[str, LoopbackTransport] = {n: self.net.endpoint(a) for n, a in NODE_ADDRS.items()}
        self.nodes = {n: WizardNodeSim(n) for n in NODE_ADDRS}
        self.scene = SCENES["1"][0]
        self.wifi = False
        self.paused = False
        self.running = True
        self.lock = threading.Lock()

    def open(self) -> None:
        self.hub.transport.open()
        for e in self.eps.values():
            e.open()
        for o in self.hub.outputs:
            o.open()

    def close(self) -> None:
        for o in self.hub.outputs:
            o.close()

    def step(self) -> Verdict:
        """하트비트 1회: 노드가 C의 Control을 받고 보고 -> C가 받고 판정."""
        now = self.clock.now()
        with self.lock:
            for n, ep in self.eps.items():
                while (m := ep.recv(0)) is not None:
                    msg = decode(m[0])
                    if isinstance(msg, Control):
                        self.nodes[n].last_control = msg
                r = self.nodes[n].report(now)
                if r is not None:
                    ep.send(encode(r), HUB_ADDR)
        while self.hub.poll(0):
            pass
        return self.hub.tick()

    def set_wifi(self, on: bool) -> None:
        self.wifi = on
        for a in NODE_ADDRS.values():
            for src, dst in ((a, HUB_ADDR), (HUB_ADDR, a)):
                self.net.set_fault(src, dst, FIELD_WIFI if on else None)

    def heartbeat(self) -> None:
        while self.running:
            if not self.paused:
                self.step()
            time.sleep(HEARTBEAT_S)

    def on_key(self, k: str) -> None:
        k = k.strip().lower()[:1]
        if not k:
            return
        with self.lock:
            if k in SCENES:
                self.scene, modes = SCENES[k]
                for n, mode in modes.items():
                    self.nodes[n].mode = mode
                print(f"\n[키 {k}] 카메라: {self.scene}", flush=True)
            elif k == "w":
                self.set_wifi(not self.wifi)
                print(f"[Wi-Fi] 현장 지연 {'켜짐 (왕복 약 0.8초)' if self.wifi else '꺼짐'}", flush=True)
            elif k == "0":
                self.paused = not self.paused
                print("[C 멈춤] 화면이 1초 뒤 스스로 빨강" if self.paused else "[C 재개]", flush=True)
            elif k == "h":
                print(__doc__.split("\n\n")[4], flush=True)          # 키 설명 표
            elif k == "q":
                self.running = False


def main() -> int:
    p = argparse.ArgumentParser(description="터치 위저드 시연: 가짜 카메라 노드 + 실제 C 코드")
    p.add_argument("--port", type=int, default=8080)
    p.add_argument("--bind", default="127.0.0.1", help="Pi D에서 접속하려면 0.0.0.0")
    p.add_argument("--static-dir", default="web/screen")
    p.add_argument("--wifi", choices=["lan", "field"], default="lan", help="field: 현장 Wi-Fi 지연 흉내")
    args = p.parse_args()
    if not (Path(args.static_dir) / "index.html").is_file():
        print(f"[오류] {args.static_dir}/index.html이 없습니다. 저장소 폴더에서 실행하세요.")
        return 1
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")

    fw = FakeWizard(RealClock(), bind=f"{args.bind}:{args.port}", static_dir=args.static_dir)
    fw.set_wifi(args.wifi == "field")
    try:
        fw.open()
    except OSError as e:
        print(f"[오류] 포트 {args.port}를 열 수 없습니다 ({e}). 이미 다른 상태 서버가 떠 있지 않은지 확인")
        return 1

    print("=" * 76)
    print(" 터치 위저드 시연: 가짜 카메라 A·B·RGB + 실제 C 코드 (Hub · WizardFSM · 상태 서버)")
    print(f" 화면: http://127.0.0.1:{args.port}/    Wi-Fi: {'현장 지연' if fw.wifi else '지연 없음'}")
    print(" 1 비어 있음  2 B 사람  3 RGB 사람  4 A 고장  5 RGB 무응답  6 A 느림  7 모두 고장  w Wi-Fi  0 C 멈춤  h  q")
    print("=" * 76, flush=True)

    threading.Thread(target=fw.heartbeat, daemon=True).start()
    try:
        read_keys(fw)
    except KeyboardInterrupt:
        pass
    fw.running = False
    time.sleep(0.3)
    fw.close()
    print("종료")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
