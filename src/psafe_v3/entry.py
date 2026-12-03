"""진입 확인 (C, 순수 로직: 입출력 없음, 시각은 인자로 받는다). docs/ENTRY_WINDOW_CHECK.md

차가 주차타워 입구 문으로 들어와 멈춘 뒤, 운전자가 아직 차 안(시동 ON)에 있을 때 창문을 내리게 해서
측면 카메라(A·B)로 탑승 인원 N을 센다. 창문은 세는 몇 초만 열고 바로 올린다 (다시 탈 필요 없음).
N은 나중에 RGB 하차 인원 M과 비교한다 (extension.py의 pass_gate): N = M이어야 자동 통과.

    IDLE ──문 열림──► ARRIVED ──arrive_delay_s──► PROMPT  음성 ① "창문을 모두 내려 주세요"
      PROMPT ──창문 열림 (signal: 주입값 1 / timer: 첫 안내 후 window_timer_s)──► COUNTING (노드 깨움)
      PROMPT ──reprompt_s 동안 창문 그대로──► 음성 ② (마지막)
      PROMPT ──음성 ② 뒤 giveup_s──► UNVERIFIED (안내를 무시함: N 모름)
      COUNTING ──settle_s + count_s──► COUNTED (N >= 1) 음성 "확인되었습니다. 창문을 올리고 ... 내려 주세요"
                                   └─► UNVERIFIED (세는 동안 보고가 없는 카메라가 있음, 또는 N = 0: 못 본 것)
      화면 터치(세션 시작) 때 COUNTED가 아니면 ──► UNVERIFIED (운전자가 이미 내렸다)
    어느 단계든 ──문 닫힘──► IDLE (차가 타워로 들어갔거나 나감: N·기록을 지운다)

window_mode
    signal  창문 열림을 주입받는다 (지금: HTTP·시험 도구 / 나중에: 카메라 변화 감지 등). 기본. 확인이 안 되면
            N = 모름 -> 자동 통과 없음.
    timer   첫 안내 후 window_timer_s가 지나면 "내렸다고 가정"하고 센다. 시연용: 안내를 무시하면 닫힌 창문 너머를
            세게 되어 뒷좌석 선팅 너머 사람을 놓칠 수 있다 (N이 적게 나와 N = M으로 통과할 위험)
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum


class EntryStep(str, Enum):
    IDLE = "idle"                # 입구 문 닫힘 (차 없음)
    ARRIVED = "arrived"          # 문 열림, 차가 들어와 멈추기를 기다림 (arrive_delay_s)
    PROMPT = "prompt"            # 창문 안내 중
    COUNTING = "counting"        # 노드를 깨워 탑승 인원을 세는 중
    COUNTED = "counted"          # N 확정
    UNVERIFIED = "unverified"    # N 모름 (안내 무시·카메라 무응답·세기 전에 내림)


WINDOW_MODES = ("signal", "timer")
FUSIONS = ("max", "sum")
VOICE_WINDOW_DOWN = "window_down"
VOICE_WINDOW_UP = "window_up_exit"


@dataclass
class EntryConfig:
    arrive_delay_s: float = 5.0      # 문 열림 -> 첫 안내 (차가 들어와 멈출 시간, 12/05 실측으로 조정)
    reprompt_s: float = 10.0         # 첫 안내 뒤 창문이 그대로면 두 번째 안내
    giveup_s: float = 20.0           # 두 번째 안내 뒤 이 시간이 지나면 미확인
    window_mode: str = "signal"
    window_timer_s: float = 8.0      # timer 모드: 첫 안내 후 이 시간 뒤 내렸다고 가정
    settle_s: float = 1.0            # 노드를 깨운 뒤 세기 시작까지 (첫 추론 준비)
    count_s: float = 3.0             # 세는 시간 (그동안 노드별 최댓값)
    # 노드 합치기. 기준은 비대칭: 적게 세면(N < 실제) 남은 사람이 있어도 N = M으로 통과할 수 있다 (최악).
    # 많이 세면 N > M으로 막혀 재검사·관리자로 간다 (불편하지만 안전). 그래서 기본은 sum.
    # max는 좌우에 따로 앉은 사람을 1명으로 센다 (예: 운전자 + 오른쪽 뒤 아이 -> 1, 운전자만 내리면 통과).
    # 좌석 합집합(같은 사람을 한 번만)은 12/05 데이터를 보고 정한다
    fusion: str = "sum"
    count_nodes: list[str] = field(default_factory=lambda: ["A", "B"])

    def __post_init__(self) -> None:
        for k in ("arrive_delay_s", "reprompt_s", "giveup_s", "window_timer_s", "count_s"):
            v = getattr(self, k)
            if isinstance(v, bool) or not isinstance(v, (int, float)) or v <= 0:
                raise ValueError(f"entry.{k}: must be a number > 0, got {v!r}")
        if isinstance(self.settle_s, bool) or not isinstance(self.settle_s, (int, float)) or self.settle_s < 0:
            raise ValueError(f"entry.settle_s: must be a number >= 0, got {self.settle_s!r}")
        if self.window_mode not in WINDOW_MODES:
            raise ValueError(f"entry.window_mode: must be one of {WINDOW_MODES}, got {self.window_mode!r}")
        if self.fusion not in FUSIONS:
            raise ValueError(f"entry.fusion: must be one of {FUSIONS}, got {self.fusion!r}")
        if (not isinstance(self.count_nodes, list) or not self.count_nodes
                or not all(isinstance(n, str) and n for n in self.count_nodes)
                or len(set(self.count_nodes)) != len(self.count_nodes)):
            raise ValueError(f"entry.count_nodes: must be a non-empty list of unique names, got {self.count_nodes!r}")


class EntryFSM:
    def __init__(self, cfg: EntryConfig):
        self.cfg = cfg
        self.step = EntryStep.IDLE
        self.door_opened_at: float | None = None    # 하차 센 구간의 시작 (ExitCounter.since_override)
        self.occupants: int | None = None           # N (COUNTED일 때만)
        self.unverified_reason: str | None = None   # ignored / no_report / zero_occupants / touched_early
        self.announce: tuple[str, int] | None = None
        self._announce_seq = 0
        self._entered_at = 0.0
        self._prompts = 0
        self._seen: dict[str, int] = {}             # 세는 동안 노드별 최댓값

    # ---- 입력 ----------------------------------------------------------------

    def update(self, door_open: bool, window_open: bool, counts: Mapping[str, int | None], now: float) -> None:
        """하트비트마다. counts: 노드별 지금 인원 (깨어 있고 정상 보고일 때만 값, 아니면 None)."""
        if not door_open:
            if self.step != EntryStep.IDLE:
                self._reset()
            return
        s = self.step
        if s == EntryStep.IDLE:
            self.door_opened_at = now
            self._go(EntryStep.ARRIVED, now)
        elif s == EntryStep.ARRIVED:
            if now - self._entered_at >= self.cfg.arrive_delay_s:
                self._go(EntryStep.PROMPT, now)
                self._say(VOICE_WINDOW_DOWN)
                self._prompts = 1
                self._prompt_at = now
        elif s == EntryStep.PROMPT:
            if self._window_ok(window_open, now):
                self._seen = {}
                self._go(EntryStep.COUNTING, now)
            elif self._prompts == 1 and now - self._prompt_at >= self.cfg.reprompt_s:
                self._say(VOICE_WINDOW_DOWN)
                self._prompts = 2
                self._prompt_at = now
            elif self._prompts >= 2 and now - self._prompt_at >= self.cfg.giveup_s:
                self._unverified("ignored", now)
        elif s == EntryStep.COUNTING:
            t = now - self._entered_at
            if t >= self.cfg.settle_s:
                for n in self.cfg.count_nodes:
                    c = counts.get(n)
                    if c is not None:
                        self._seen[n] = max(c, self._seen.get(n, 0))
            if t >= self.cfg.settle_s + self.cfg.count_s:
                if any(n not in self._seen for n in self.cfg.count_nodes):
                    self._unverified("no_report", now)
                else:
                    vals = [self._seen[n] for n in self.cfg.count_nodes]
                    n_total = max(vals) if self.cfg.fusion == "max" else sum(vals)
                    if n_total == 0:
                        # 차가 들어왔는데 0명일 수 없다 (운전자). 창문을 안 내렸거나 못 본 것: 0으로 확정하면
                        # RGB도 0일 때 N = M = 0으로 통과해 버린다
                        self._unverified("zero_occupants", now)
                    else:
                        self.occupants = n_total
                        self._go(EntryStep.COUNTED, now)
                        self._say(VOICE_WINDOW_UP)

    def session_started(self, now: float) -> None:
        """화면 터치(위저드 세션 시작). 아직 N을 못 셌으면 운전자가 이미 내린 것: 미확인으로 굳힌다."""
        if self.step in (EntryStep.ARRIVED, EntryStep.PROMPT, EntryStep.COUNTING):
            self._unverified("touched_early", now)

    # ---- 출력 ----------------------------------------------------------------

    @property
    def wake(self) -> bool:
        return self.step == EntryStep.COUNTING

    # ---- 내부 ----------------------------------------------------------------

    def _window_ok(self, window_open: bool, now: float) -> bool:
        if self.cfg.window_mode == "signal":
            return window_open
        return now - self._first_prompt_at() >= self.cfg.window_timer_s

    def _first_prompt_at(self) -> float:
        return self._entered_at                    # PROMPT에 들어온 시각 = 첫 안내

    def _say(self, name: str) -> None:
        self._announce_seq += 1
        self.announce = (name, self._announce_seq)

    def _unverified(self, why: str, now: float) -> None:
        self.occupants = None
        self.unverified_reason = why
        self._go(EntryStep.UNVERIFIED, now)

    def _go(self, step: EntryStep, now: float) -> None:
        self.step = step
        self._entered_at = now

    def _reset(self) -> None:
        self.step = EntryStep.IDLE
        self.door_opened_at = None
        self.occupants = None
        self.unverified_reason = None
        self._prompts = 0
        self._seen = {}
        # announce는 지우지 않는다: 회차(seq)는 계속 오른다 (같은 회차를 두 번 말하지 않게)


def node_counts(latest: Mapping[str, object], nodes: Sequence[str]) -> dict[str, int | None]:
    """C가 받은 최신 Report에서 노드별 '지금 인원'. 깨어 있고 정상 판단 중일 때만 값 (휴면 INIT·고장은 None)."""
    from psafe.common.packets import State
    out: dict[str, int | None] = {}
    for n in nodes:
        rec = latest.get(n)
        m = getattr(rec, "msg", None)
        ok = m is not None and m.state not in (State.INIT, State.FAULT)
        out[n] = m.count if ok else None
    return out
