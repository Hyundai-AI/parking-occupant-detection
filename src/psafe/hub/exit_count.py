"""RGB 하차 인원 (C, 순수 로직). 화면의 "출입문 하차 감지 N명 (참고)" 표시 전용: 판정·허가에는 쓰지 않는다.
현장 미사용 (2026-12-07 RGB Pi 제외 이후): 보드 간 보고 형식과 묶여 있어 12/10 뒤에 정리한다 (docs/ARCHITECTURE.md §6.1).

RGB 노드의 exit_tracker는 부팅 이후 누적값(exit_total·enter_total)을 Report에 실어 보낸다. C는 그 값이
바뀔 때마다 (시각, 노드, +퇴장, +재진입) 사건으로 기록하고, 세션마다 이렇게 센다.

    세션     = 노드가 깨어 있는 동안 (위저드 터치 1 뒤 ~ 대기 로고 화면 복귀). 대기 로고 화면이면 None (화면에 안 보임)
    센 구간  = [max(세션 시작(화면 터치) - window_s, 앞 세션이 끝난 시각), 지금]
               사람이 내리는 장면은 터치 전이다. window_s(잠정 120초)는 "내린 뒤 화면을 누르기까지"의 상한.
               대기 화면이 오래 켜져 있던 동안 지나간 사람(오래전 사건)은 빠진다.
               앞 세션이 끝난 시각 이전은 앞 차량의 하차다: 다음 차량에 더하지 않는다 (과다 계수 = 위험 방향)
    순 인원  = 퇴장 - 재진입 (내렸다 다시 차로 돌아가면 상쇄), 음수면 0

모름(None)으로 내는 경우 (0명과 다르다: 화면은 표시하지 않는다)
    * exit 노드가 무응답이거나 exit_total을 보내지 않음 (exit_tracker 꺼짐)
    * 센 구간 안에 그 노드의 기록이 끊김: 노드 재부팅(누적값 초기화)·누적값이 줄어듦.
      그 사이 내린 사람을 놓쳤을 수 있다

C가 노드를 처음 본 시각은 끊김으로 보지 않는다: 그 전 하차를 모를 뿐이라 적게 셀 수는 있어도 더 세지는 않는다
(적게 세면 운전자가 아는 인원과 어긋나 이상하다고 느끼는 쪽). C·RGB를 켜자마자 시험해도 숫자가 뜬다.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from psafe.common.messages import Report
from psafe.common.peer import Received


@dataclass
class _Node:
    boot: str
    exit_total: int
    enter_total: int
    gap_at: float          # 기록이 끊긴 마지막 시각 (재부팅·누적 감소). 이 시각 이전 사건은 모른다


@dataclass(frozen=True, slots=True)
class ExitEvent:
    t: float
    node: str
    exits: int
    enters: int


class ExitCounter:
    def __init__(self, nodes: Sequence[str], window_s: float = 120.0):
        if window_s <= 0:
            raise ValueError("window_s must be > 0")
        self.nodes = list(nodes)
        self.window_s = window_s
        self._state: dict[str, _Node] = {}
        self.events: list[ExitEvent] = []
        self._anchor: float | None = None      # 세션 시작 시각 (STANDBY를 벗어난 순간)
        self._session_end: float | None = None  # 앞 세션이 끝난 시각 (STANDBY로 돌아온 순간). 그 전은 앞 차량
        # 센 구간 시작 시각 (확장 훅, 기본 None = 터치 - window_s). 예: 입구 문이 열린 시각.
        # 값을 주면 window_s 대신 그 시각부터 센다 (앞 세션 끝 이전은 여전히 빼고, 대기 중에도 그 시각 뒤 사건은 남긴다)
        self.since_override: Callable[[], float | None] | None = None

    def observe(self, latest: Mapping[str, Received[Report] | None], now: float) -> None:
        """하트비트마다: 노드 누적값의 변화를 사건으로 기록한다."""
        for n in self.nodes:
            rec = latest.get(n)
            if rec is None or rec.msg.exit_total is None:
                continue
            m = rec.msg
            ex, en = m.exit_total, m.enter_total or 0
            st = self._state.get(n)
            if st is None:
                self._state[n] = _Node(m.boot, ex, en, float("-inf"))   # 처음 봄: 끊김 아님 (그 전은 셀 수 없을 뿐)
                continue
            d_ex, d_en = ex - st.exit_total, en - st.enter_total
            if m.boot != st.boot or d_ex < 0 or d_en < 0:
                st.gap_at = now                                       # 재부팅·초기화: 그 사이 사건을 잃었다
            elif d_ex or d_en:
                self.events.append(ExitEvent(now, n, d_ex, d_en))
            st.boot, st.exit_total, st.enter_total = m.boot, ex, en

    def step(self, active: bool, latest: Mapping[str, Received[Report] | None], now: float) -> int | None:
        """하트비트마다: 기록을 갱신하고 지금 보여 줄 하차 인원(모르면 None)을 돌려준다.
        active = 세션 중인가 (위저드 nodes_active: 터치 1 뒤부터 대기 로고 화면으로 돌아갈 때까지)."""
        self.observe(latest, now)
        override = self.since_override() if self.since_override is not None else None
        if not active:
            if self._anchor is not None:
                self._session_end = now                               # 세션 끝: 여기까지는 이 차량
            self._anchor = None
            self._prune(now - self.window_s if override is None else min(override, now - self.window_s))
            return None
        if self._anchor is None:
            self._anchor = now
        since = self._since(override)
        self._prune(since)
        return self._count(latest, since)

    def current(self, latest: Mapping[str, Received[Report] | None], now: float) -> int | None:
        """세션 중 '지금' 값 (같은 하트비트에 막 바뀐 누적값까지). 세션 밖이면 None. step과 달리 세션 경계를 바꾸지 않는다.
        확장이 검사 결과를 낼 때 읽는다: step은 위저드 다음에 돌므로 한 하트비트 늦다."""
        self.observe(latest, now)
        if self._anchor is None:
            return None
        return self._count(latest, self._since(self.since_override() if self.since_override is not None else None))

    def _since(self, override: float | None) -> float:
        assert self._anchor is not None
        since = self._anchor - self.window_s if override is None else override
        return since if self._session_end is None else max(since, self._session_end)

    def _count(self, latest: Mapping[str, Received[Report] | None], since: float) -> int | None:
        if not self.nodes:
            return None
        for n in self.nodes:
            rec, st = latest.get(n), self._state.get(n)
            if rec is None or rec.msg.exit_total is None or st is None or st.gap_at > since:
                return None
        return max(0, sum(e.exits - e.enters for e in self.events if e.t >= since))

    def _prune(self, before: float) -> None:
        if self.events and self.events[0].t < before:
            self.events = [e for e in self.events if e.t >= before]
