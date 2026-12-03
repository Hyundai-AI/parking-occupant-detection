"""동결 신호 판정 (순수 로직: 입출력 없음). V2_FINAL_DESIGN §5 · §5.1 #2.

C의 위저드 상태는 기존 Control로 이미 노드에 온다. 새 메시지 없이 그 변화만 본다.

    C 상태          노드가 보는 것 (NodeLink 공개 API)          이벤트
    STANDBY         hub_alive and not active                   STANDBY   (앞 세션 프레임 삭제, 녹화는 계속)
    터치 -> Q1       STANDBY를 본 뒤 hub_alive and active        FIRST     (1차 동결: 터치 전 하차 장면)
    Q1 예 -> 검사    세션 중 처음으로 request(now)가 생김         SECOND    (2차 동결: 터치 ~ 검사 요청 사이)

가짜 동결 방지 (R2 Q4): C가 무응답이면 NodeLink.active()는 True를 돌려준다. 그것을 "터치"로 오인하지
않도록 hub_alive가 참일 때만 판단하고, C 무응답 동안은 아무 이벤트도 내지 않는다 (녹화는 계속된다).
C가 재시작하면 대기 화면(STANDBY)부터 다시 보내므로(SCENARIOS E6) 그때 정상 흐름으로 돌아온다.
"""

from dataclasses import dataclass
from enum import Enum


class FreezeKind(str, Enum):
    FIRST = "first"         # 터치 순간
    SECOND = "second"       # 검사 요청 순간


@dataclass(frozen=True, slots=True)
class LinkView:
    """프레임 1장 시점에 NodeLink에서 읽은 값."""
    hub_alive: bool
    active: bool
    requested: bool         # request(now) is not None (현재 검사 요청이 있음)
    session: bool = True    # C의 Control에 하차 장면 세션 번호가 있음 (needs_session일 때만 본다)


@dataclass(frozen=True, slots=True)
class TriggerEvent:
    standby: bool = False                   # 대기 화면에 들어감 -> 저장된 프레임 삭제
    freeze: FreezeKind | None = None
    session: int = 0                        # FIRST마다 1씩 증가 (로그·파일 이름용)


NONE = TriggerEvent()


class FreezeTrigger:
    def __init__(self, needs_session: bool = False) -> None:
        # True면 세션 번호 없는 깨어남(active=true, session 없음)을 대기로 본다: 터치가 아니다.
        # 예: psafe_v3 진입 확인이 탑승 인원을 세려고 노드를 깨울 때 (C의 위저드는 아직 대기).
        # C의 hub.recap이 꺼져 있으면 세션 번호가 늘 없으므로 동결하지 않는다 (그때는 업로드도 못 한다)
        self.needs_session = needs_session
        self.session = 0
        self._in_standby = False        # 마지막으로 확인된 C 상태가 대기였나
        self._in_session = False        # 1차 동결 뒤, 다음 대기 전까지
        self._second_done = False

    def step(self, v: LinkView) -> TriggerEvent:
        if not v.hub_alive:
            return NONE                                     # C 무응답: 판단 보류 (녹화는 계속)
        if not v.active or (self.needs_session and not v.session):
            entered = not self._in_standby
            self._in_standby, self._in_session = True, False
            return TriggerEvent(standby=True, session=self.session) if entered else NONE
        if self._in_standby:                                # 대기 -> 깨어남 = 터치
            self._in_standby = False
            # Wi-Fi가 끊긴 사이 터치와 Q1 '예'가 모두 지나갔으면(복구 첫 프레임에 이미 검사 요청) 1차 동결이
            # 검사 요청 시점까지 담는다 -> 바로 뒤 빈 2차 동결을 내지 않는다
            self._in_session, self._second_done = True, v.requested
            self.session += 1
            return TriggerEvent(freeze=FreezeKind.FIRST, session=self.session)
        if self._in_session and not self._second_done and v.requested:
            self._second_done = True
            return TriggerEvent(freeze=FreezeKind.SECOND, session=self.session)
        return NONE
