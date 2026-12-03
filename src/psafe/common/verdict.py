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


class WizardStep(str, Enum):
    """터치 위저드 단계 (hub/wizard.py, docs/SCENARIOS.md §1). D 화면은 이 값으로 그린다."""
    # 대기 화면. 이름이 IDLE이 아닌 이유: 출력 상태 IDLE(초록·허가 가능, ui/output_fsm.py)과 섞이면 안 된다
    STANDBY = "STANDBY"                # 로고 + "기계식 주차장" (LED 끔, 허가 없음, 노드 휴면). start -> Q1
    Q1 = "Q1"                          # "사람이 모두 내렸습니까?" (노랑)
    STAY = "STAY"                      # Q1 아니오: "사람이 있으면 이용할 수 없습니다" + 처음으로 (노랑)
    DETECTING = "DETECTING"            # Q1 예 이후 새 프레임으로 검사 중 (노랑, 로딩 화면)
    PASS_Q2 = "PASS_Q2"                # 모든 카메라 empty -> "사람이 감지되지 않았습니다 / 주차하시겠습니까?" (초록, 허가 없음)
    Q3 = "Q3"                          # Q2 아니오: "정말 주차를 취소하시겠습니까?" (노랑)
    PERMIT = "PERMIT"                  # Q2 예 -> 주차 진행 안내 3단계 (초록, 허가)
    CANCELLED = "CANCELLED"            # Q3 예: "주차를 취소하였습니다" -> 잠시 뒤 대기 (노랑)
    WARN_OCCUPIED = "WARN_OCCUPIED"    # 한 대라도 감지 -> "사람이 감지되었습니다" + Q1 다시 (빨강)
    WARN_UNKNOWN = "WARN_UNKNOWN"      # 확인 불가 (고장·무응답·시간 초과) + Q1 다시 (빨강)
    CALL_ADMIN = "CALL_ADMIN"          # 연속 실패 한도 도달: "SOS 관리자 호출하시겠습니까?" (빨강)
    ADMIN_WAIT = "ADMIN_WAIT"          # 관리자 확인 대기 (SOS 버튼 또는 호출 '예') + 시연용 처음으로 (빨강)


@dataclass(frozen=True, slots=True)
class WizardInfo:
    """위저드 스냅샷. token은 상태가 바뀔 때마다 1씩 오른다: D는 버튼을 누를 때 본 token을
    함께 보내고, C는 token이 다르면 그 입력을 무시한다 (연타·늦은 중복 입력, SCENARIOS I9)."""
    step: WizardStep
    token: int
    permit: bool                       # PERMIT에서만 True
    failures: int                      # 최초 검사 포함 연속 실패 횟수 (PASS_Q2·취소·리셋에서 0)
    max_retries: int                   # failures가 이 값에 닿으면 CALL_ADMIN
    reason: str                        # 예: standby, q1, not_ready, inspecting, confirmed, person_A, confirm_timeout,
                                       #     cancel_ask, cancelled, parking_search/go/done, retries_exhausted, admin_called, sos
    occupied_nodes: tuple[str, ...] = ()   # 이번 검사에서 'occupied'로 답한 노드
    unknown_nodes: tuple[str, ...] = ()    # 이번 검사에서 fault이거나 시간 안에 답하지 않은 노드
    actions: tuple[str, ...] = ()          # 화면에 그릴 버튼 (순서대로). sos는 화면에 늘 있으므로 넣지 않는다
    zone: str | None = None                # 주차 구역 (PERMIT의 안내 문구용, 예: A1). 그 밖에는 None
    evidence_id: int | None = None         # 탐지 근거 사진의 검사 번호 (hub/evidence.py). 사진이 없으면 None
    evidence: tuple[str, ...] = ()         # 받은 사진 "노드/번호" (예: "A/0"). C의 Hub.tick이 채운다
    exit_count: int | None = None          # RGB 하차 인원 (hub/exit_count.py, 표시 전용). 모르면 None. C의 Hub.tick이 채운다
    # 하차 장면 요약 (hub/recap.py, 기본 OFF): (측면 노드 인원의 합 또는 None, 사진 "boot/session/노드/번호").
    # 켜져 있고 세션이 열려 있을 때만 C의 Hub.tick이 채운다. 판정에는 쓰지 않는다
    recap: tuple[int | None, tuple[str, ...]] | None = None
    # 측면이 본 인원 - RGB 하차 인원 (1 이상일 때만, hub/runner.py _attach_exit_gap). "남았을 수 있음" 참고 경고
    exit_gap: int | None = None
    # ---- 진입 확인 (psafe_v3, 기본 없음: 확장이 없으면 늘 None) ----
    occupant_count: int | None = None      # 진입 때 창문을 내리고 센 탑승 인원 N. 모르면 None
    entry: str | None = None               # 진입 확인 단계 이름 (예: prompt, counting, counted, unverified). 없으면 None
    announce: tuple[str, int] | None = None    # 단계와 무관한 안내 음성 (음성 이름, 회차). 회차가 바뀔 때만 말한다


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
    wizard: WizardInfo | None = None  # 터치 위저드 정보 (WizardFSM 활성화 시)

    @property
    def safe(self) -> bool:
        return (
            self.kind == VerdictKind.EMPTY
            and (self.cycle is None or self.cycle.permit_allowed)
            and (self.wizard is None or self.wizard.permit)
        )

