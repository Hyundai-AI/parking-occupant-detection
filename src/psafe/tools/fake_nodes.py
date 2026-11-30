"""판정 규칙 시험용: 가짜 카메라 노드(A·B) + **실제 판정 Pi(C) 코드**. 숫자 키로 노드 상태를 바꾼다.

    python -m psafe.tools.fake_nodes                (저장소 폴더에서, Pi D에서도 됨)
    python3 deploy/pi_d/app_kiosk.py --server http://127.0.0.1:8080     (다른 창에서: 화면·음성·LED)

fake_hub는 판정(Verdict)을 직접 만들지만, 이 도구는 카메라 노드의 보고(Report)만 흉내 내고
판정은 실제 hub/aggregator.py의 Aggregator.step()이 내린다. 그래서 ARCHITECTURE의 판정 표
①~⑥이 실제 코드대로 화면·음성·LED까지 이어지는지 확인할 수 있다.

    [키] -> 가짜 노드 A·B의 Report -> 실제 Aggregator.step() -> 실제 출력 FSM -> 실제 상태 서버 -> Pi D

    키   노드 상태                                  기대 판정 (표)
    1    A·B 모두 사람 없음, 재확인에 0.7초 뒤 empty    ④ 재확인 중(CHECKING) -> ⑤ EMPTY
    2    A가 아직 VERIFYING                         ③ CHECKING (A_verifying)
    3    B가 사람 1명                               ① OCCUPIED (person_B)
    4    A 무응답                                   ② UNKNOWN (A_timeout)
    5    B FAULT (카메라 가림)                       ② UNKNOWN (B_fault)
    6    A INIT (켜지는 중)                          ② UNKNOWN (A_init)
    7    A 근거가 1.5초 묵음                         ② UNKNOWN (A_stale)
    8    둘 다 CLEAR인데 B가 재확인에 fault           ④ -> ⑥ UNKNOWN (confirm_fault_B)
    9    둘 다 CLEAR인데 B가 재확인에 답 없음          ④ 3초 -> ⑥ UNKNOWN (confirm_timeout)
    p    A 사람 + B 무응답 (우선순위)                 ① OCCUPIED (사람이 판단 불가보다 먼저)
    0    송신 멈춤/재개 (C가 멈춘 상황)               D가 1초 뒤 스스로 빨강 + link_lost
    s SOS 응답 전환 · h 도움말 · q 종료
"""

import argparse
import json
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from psafe.common.clock import RealClock
from psafe.common.messages import Report
from psafe.common.packets import State
from psafe.common.peer import Received
from psafe.common.verdict import VerdictKind
from psafe.hub.aggregator import Aggregator
from psafe.tools.fake_hub import KeyedStateServer, read_keys

HEARTBEAT_S = 0.2
TRANSIT_S = 0.02                 # 왕복 시간 (근거 나이 계산용)


@dataclass
class NodeSim:
    """노드 하나의 흉내. mode: clear verifying person timeout fault init stale"""
    name: str
    mode: str = "clear"
    confirm: str = "auto"        # auto(0.7초 뒤 empty) | fault | silent(답 없음)
    seq: int = 0
    seen_confirm: int | None = None
    seen_at: float = 0.0

    def report(self, confirm_id: int | None, now: float, confirm_delay_s: float) -> Received[Report] | None:
        if self.mode == "timeout":
            return None
        state, count, reason, age = {
            "clear": (State.CLEAR, 0, "clear", 150),
            "verifying": (State.VERIFYING, 0, "verifying", 150),
            "person": (State.OCCUPIED, 1, "person_in_roi", 150),
            "fault": (State.FAULT, 0, "blackout", None),
            "init": (State.INIT, 0, "init", None),
            "stale": (State.CLEAR, 0, "clear", 1500),
        }[self.mode]
        answer = None
        if confirm_id is not None:
            if confirm_id != self.seen_confirm:
                self.seen_confirm, self.seen_at = confirm_id, now      # 요청 이후 프레임만 센다
            if state == State.OCCUPIED:
                answer = "occupied"
            elif state != State.CLEAR:
                answer = "pending"
            elif self.confirm == "fault":
                answer = "fault"
            elif self.confirm == "silent" or now - self.seen_at < confirm_delay_s:
                answer = "pending"
            else:
                answer = "empty"
        self.seq += 1
        r = Report(self.name, "sim", self.seq, state, state == State.CLEAR and age is not None and count == 0,
                   count, reason, age, confirm_id if answer else None, answer)
        return Received(r, now, TRANSIT_S)


SCENES = {
    "1": ("A·B 사람 없음 (정상)", {"A": ("clear", "auto"), "B": ("clear", "auto")}),
    "2": ("A 아직 확인 중 (VERIFYING)", {"A": ("verifying", "auto"), "B": ("clear", "auto")}),
    "3": ("B 사람 1명", {"A": ("clear", "auto"), "B": ("person", "auto")}),
    "4": ("A 무응답", {"A": ("timeout", "auto"), "B": ("clear", "auto")}),
    "5": ("B 카메라 고장 (FAULT)", {"A": ("clear", "auto"), "B": ("fault", "auto")}),
    "6": ("A 켜지는 중 (INIT)", {"A": ("init", "auto"), "B": ("clear", "auto")}),
    "7": ("A 근거 오래됨 (1.5초)", {"A": ("stale", "auto"), "B": ("clear", "auto")}),
    "8": ("B 재확인에 fault 응답", {"A": ("clear", "auto"), "B": ("clear", "fault")}),
    "9": ("B 재확인에 답 없음", {"A": ("clear", "auto"), "B": ("clear", "silent")}),
    "p": ("A 사람 + B 무응답 (우선순위)", {"A": ("person", "auto"), "B": ("timeout", "auto")}),
}


def table_row(kind: VerdictKind, reason: str) -> str:
    """판정 -> ARCHITECTURE 판정 표 번호."""
    if kind == VerdictKind.OCCUPIED:
        return "①"
    if kind == VerdictKind.UNKNOWN:
        return "⑥" if reason.startswith("confirm_") else "②"
    if kind == VerdictKind.CHECKING:
        return "④" if reason == "confirming" else "③"
    return "⑤"


class NodeSimHub:
    def __init__(self, server: KeyedStateServer, confirm_delay_s: float = 0.7):
        self.server = server
        self.clock = server.clock
        self.agg = Aggregator(["A", "B"])
        self.nodes = {"A": NodeSim("A", "init"), "B": NodeSim("B", "init")}   # 켜진 직후
        self.scene = "켜진 직후 (A·B INIT)"
        self.confirm_delay_s = confirm_delay_s
        self.lock = threading.Lock()
        self.paused = False
        self.sos_accept = False
        self.running = True
        self.last_line = None
        self.last_voice_seq = None

    def step(self) -> dict:
        now = self.clock.now()
        with self.lock:
            latest = {n: s.report(self.agg.confirm_id, now, self.confirm_delay_s) for n, s in self.nodes.items()}
        verdict = self.agg.step(latest, now)                 # <- 실제 판정 코드
        self.server.show(verdict)
        msg = json.loads(self.server.latest())
        line = (f"[{self.scene}] {table_row(verdict.kind, verdict.reason)} {verdict.kind.value:8s} "
                f"({verdict.reason}) -> 화면·LED {msg['display']['color']} \"{msg['display']['title']}\"")
        if line != self.last_line:
            print(line, flush=True)
            self.last_line = line
        v = msg["voice"]
        if v["name"] and v["seq"] != self.last_voice_seq:      # 새 음성 (풀어지는 쪽은 voice_gap_s 뒤에 나옴)
            print(f"      └ 음성: {v['name']}", flush=True)
        self.last_voice_seq = v["seq"]
        return msg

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
                for n, (mode, confirm) in modes.items():
                    self.nodes[n].mode, self.nodes[n].confirm = mode, confirm
                print(f"\n[키 {k}] {self.scene}", flush=True)
            elif k == "0":
                self.paused = not self.paused
                print("[송신 멈춤] C가 멈춘 상황 -> D가 1초 뒤 빨강 + link_lost" if self.paused else "[송신 재개]",
                      flush=True)
            elif k == "s":
                self.sos_accept = not self.sos_accept
                print(f"[SOS 응답] {'성공' if self.sos_accept else '501 미구현'}", flush=True)
            elif k == "h":
                print(__doc__.split("\n\n")[4], flush=True)
            elif k == "q":
                self.running = False


def main() -> int:
    p = argparse.ArgumentParser(description="가짜 카메라 노드 + 실제 Aggregator (판정 규칙 시험)")
    p.add_argument("--port", type=int, default=8080)
    p.add_argument("--bind", default="127.0.0.1")
    p.add_argument("--static-dir", default="web/screen")
    p.add_argument("--occupied-block-s", type=float, default=None)
    p.add_argument("--confirm-delay", type=float, default=0.7,
                   help="노드가 재확인에 empty로 답하기까지 (실제: 깨끗한 프레임 10장, 15 FPS면 약 0.7초)")
    args = p.parse_args()
    if not (Path(args.static_dir) / "index.html").is_file():
        print(f"[오류] {args.static_dir}/index.html이 없습니다. 저장소 폴더에서 실행하세요.")
        return 1

    server = KeyedStateServer(RealClock(), bind=f"{args.bind}:{args.port}", static_dir=args.static_dir,
                              occupied_block_s=args.occupied_block_s)
    hub = NodeSimHub(server, args.confirm_delay)
    server.hub = hub
    try:
        server.open()
    except OSError as e:
        print(f"[오류] 포트 {args.port}를 열 수 없습니다 ({e}). 이미 fake_hub나 hub_c가 떠 있지 않은지 확인")
        return 1

    print("=" * 76)
    print(" 가짜 카메라 노드 A·B + 실제 판정 코드(Aggregator) -> 화면·음성·LED")
    print(f" 상태 서버: http://127.0.0.1:{args.port}/   (Pi D: app_kiosk.py --server 로 연결)")
    print(" 1 정상→EMPTY  2 VERIFYING  3 사람  4 무응답  5 FAULT  6 INIT  7 근거 오래됨")
    print(" 8 재확인 fault  9 재확인 무응답  p 우선순위  0 송신 멈춤  s SOS  h 도움말  q 종료")
    print("=" * 76, flush=True)

    threading.Thread(target=hub.heartbeat, daemon=True).start()
    try:
        read_keys(hub)
    except KeyboardInterrupt:
        pass
    hub.running = False
    time.sleep(0.3)
    server.close()
    print("종료")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
