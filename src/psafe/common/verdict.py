"""C의 최종 판정 계약 (DESIGN.md §7.5.2). Aggregator -> VerdictOutput들.

A·B의 Decision(packets.py)과 같은 역할을 C에서 맡는다. 화면·LED 구현체는
이 타입만 알면 된다.
"""

from dataclasses import dataclass
from enum import Enum

from psafe.common.packets import State


class VerdictKind(str, Enum):
    EMPTY = "EMPTY"            # 비었음 확정 (A·B 모두 확인 완료)
    OCCUPIED = "OCCUPIED"      # 사람 있음 (어느 한쪽이라도)
    CHECKING = "CHECKING"      # 사람은 안 보이지만 아직 확정 전
    UNKNOWN = "UNKNOWN"        # 판단 불가 (무응답, 카메라 이상, 근거가 오래됨, 확인 실패)


class CycleState(str, Enum):
    """상위 차량 검사 사이클 상태 (hub/cycle.py). 검사 전(STANDBY)과 검사 후(CONFIRMED)의 선을 긋는다."""
    STANDBY = "STANDBY"        # 검사 전: 차 없음 (대기)
    INSPECTING = "INSPECTING"  # 검사 중: 차 진입 또는 사람 감지 (안전 관문 + 퇴장 교차검증 대기)
    CONFIRMED = "CONFIRMED"    # 검사 후: 이번 차가 모든 관문을 통과함 (입고 허가)


@dataclass(frozen=True, slots=True)
class CycleInfo:
    """상위 사이클 FSM(CycleFSM)의 결과 스냅샷."""
    state: CycleState
    car_present: bool | None   # 관측된 차량 존재 여부 (차량 신호가 없으면 None)
    peak_inside: int           # 이번 사이클에서 내부 카메라가 본 최대 인원 (max, 합산 금지)
    exited: int | None         # 이번 사이클에서 RGB가 관측한 퇴장 인원 (미수신·재시작이면 None)
    reason: str                # 예: standby, car_entered, person_detected, exit_count_wait, exit_count_mismatch, confirmed
    stuck: bool = False        # 무한 미닫힘 감지 플래그 (TODO: 휴리스틱 복구 정책 슬롯)
    permit_allowed: bool = True  # 이 사이클 상태에서 허가 허용 여부 (INSPECTING=False, CONFIRMED=True, STANDBY=설정)


@dataclass(frozen=True, slots=True)
class NodeView:
    """C가 본 노드 하나의 상태. 화면에 노드별로 보여 줄 내용."""
    node: str
    alive: bool                       # 무응답이 아님
    state: State | None               # 그 노드의 FSM 상태 (무응답이면 None)
    count: int                        # 그 노드가 본 사람 수 (무응답이면 0)
    reason: str                       # 그 노드의 reason, 무응답이면 "timeout"
    evidence_age_ms: float | None     # C 시계 기준 근거 나이 (§7.4.3). 모르면 None
    confirm: str | None               # 현재 confirm_id에 대한 그 노드의 답. 다른 번호에 대한 답이면 None
    transit_ms: float | None = None   # 노드 -> C 전달 시간 상한 (왕복 시간). 근거 나이에 이미 포함됨. 모르면 None


@dataclass(frozen=True, slots=True)
class Verdict:
    kind: VerdictKind
    reason: str                       # 예: confirmed, person_A, A_timeout, confirm_timeout
    nodes: tuple[NodeView, ...]       # 설정에 적힌 노드 순서
    confirm_id: int | None            # 현재 확인 번호 (A·B에게 보내는 값)
    decided_at: float                 # C의 Clock 기준
    cycle: CycleInfo | None = None    # 상위 차량 검사 사이클 정보 (CycleFSM 활성화 시)

    @property
    def safe(self) -> bool:
        return self.kind == VerdictKind.EMPTY and (self.cycle is None or self.cycle.permit_allowed)


# ---- ESP32 연결 (DESIGN.md §7.4.6 매핑) -------------------------------------
# 순수한 데이터 변환이라 여기에 둔다. outputs(브리지)와 safety가 서로 import하지 않게 하기 위해서다.

VERDICT_STATES: dict[VerdictKind, State] = {
    VerdictKind.EMPTY: State.CLEAR,
    VerdictKind.OCCUPIED: State.OCCUPIED,
    VerdictKind.CHECKING: State.VERIFYING,
    VerdictKind.UNKNOWN: State.FAULT,
}


def to_protocol(v: Verdict) -> tuple[State, bool]:
    """Verdict -> ESP32 프로토콜 v1의 (STATE, SAFE). Y는 EMPTY + 사이클 허가일 때만."""
    return VERDICT_STATES[v.kind], v.safe
