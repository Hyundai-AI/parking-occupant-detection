"""출력 FSM (Pi C). 최종 판정(Verdict) -> 화면·음성·신호등에 낼 내용 (docs/UI_SCREEN.md §3.2).

판정은 hub가 하고, 이 FSM은 "어떻게 보여 줄지"만 정한다. D는 결과를 그대로 출력한다.

    상태               들어가는 조건                    화면      신호등  운행 허가  음성
    STARTING           첫 판정 전                       BLOCKED   red     X          -
    IDLE               판정 EMPTY, 켜진 뒤 아직 사람을 못 봄  IDLE      green   O          -
    CONFIRMED          판정 EMPTY, 사람을 본 뒤 재확인 통과  IDLE      green   O          confirmed
    CHECKING           판정 CHECKING                    WARNING   yellow  X          checking
    OCCUPIED           판정 OCCUPIED                    WARNING   yellow  X          occupied
    OCCUPIED_BLOCKED   OCCUPIED가 occupied_block_s 이상  BLOCKED   red     X          blocked
    UNKNOWN            판정 UNKNOWN                     BLOCKED   red     X          unknown
    SHUTDOWN           C 종료 (판정 사유 shutdown)       BLOCKED   red     X          -

    터치 위저드(Verdict.wizard)가 있으면 판정 종류 대신 위저드 단계로 고른다 (docs/SCENARIOS.md §1):
    STANDBY            멈춰 시스템 (로고, 화면 터치)       OFF       off     X          -
     (reason welcome)  안녕하세요 (인사, 화면 터치)          OFF       off     X          welcome
    ANALYZING          잔류인원 감지 AI 분석중입니다         WARNING   yellow  X          analysis
    SAFE               사람이 감지되지 않았습니다!           IDLE      green   X          safe
    INBOUND            차량 번호 입력 -> 입고 진행 안내      IDLE      green   O(입력 뒤) inbound_car_num -> inbound
    WARNING            경고! 차량 내에 사람이 탐지되었습니다!   BLOCKED   red     X          warning
    ALERT              관리자 호출중입니다 (시연용)          BLOCKED   red     X          manager
    MANAGER            관리자 호출 완료                    BLOCKED   red     X          -

규칙
    1. 운행 허가는 **판정이 EMPTY일 때만** 나간다. 표시 설정(looks)을 바꿔도 이 조건은 바뀌지 않는다.
       IDLE과 CONFIRMED는 판정이 같고(EMPTY) 이름·문구만 다르다. 시스템은 차가 들어왔는지 모르므로
       "사람을 본 적이 있는가"로 나눈다: 켜진 뒤 처음 = 대기(IDLE), 사람이 나간 뒤 = 검사 완료(CONFIRMED).
       confirmed_hold_s를 주면 CONFIRMED가 그만큼 이어진 뒤 IDLE로 돌아간다 (차가 떠났다고 봄). 기본은 다음 사람까지 유지.
    2. 더 엄격한 쪽으로는 즉시 바뀐다. 풀어 주는 쪽은 판정을 그대로 따른다 (판정이 이미 느리게 푼다).
    3. 음성은 C가 "언제 말할지"까지 정한다. 새로 말할 때마다 voice_seq를 올리고, D는 바뀔 때만 재생한다.
       - 더 엄격해질 때: 즉시
       - 풀어질 때·같은 수준으로 바뀔 때: 마지막 음성에서 voice_gap_s가 지난 뒤 (빠르게 오갈 때 겹치지 않게)
       - 같은 상태가 계속될 때: voice_repeat_s[상태]마다 반복 (설정한 상태만)
       - 위저드 단계: 단계가 바뀔 때마다 즉시 (화면과 동시에. D는 재생 중인 이전 음성을 끊는다).
         C의 위저드는 자동으로 넘어가는 단계를 그 단계 음성이 끝날 때까지 유지한다 (hub.wizard.voice_dir)
       - 입고 진행(INBOUND inbound_go)은 같은 단계 안이지만 inbound 음성을 새로 낸다
       - 음성이 없는 위저드 단계(STANDBY·MANAGER)에 들어가면 voice.name=null로
         seq를 올린다: D는 재생 중인 이전 단계 음성을 멈춘다 (화면은 바뀌었는데 이전 안내가 계속 나오지 않게)
"""

from dataclasses import dataclass, field
from enum import Enum

from psafe.common.verdict import CycleState, Verdict, VerdictKind
from psafe.ui.contract import LEVEL_COLORS, Display


class OutState(str, Enum):
    STARTING = "STARTING"
    IDLE = "IDLE"                # 사람 없음 재확인. 켜진 뒤 아직 사람을 본 적 없음 (차 진입 전 대기)
    CONFIRMED = "CONFIRMED"      # 사람 없음 재확인. 사람을 본 뒤 (사람이 내리고 나간 뒤 = 검사 완료)
    CHECKING = "CHECKING"
    OCCUPIED = "OCCUPIED"
    OCCUPIED_BLOCKED = "OCCUPIED_BLOCKED"
    UNKNOWN = "UNKNOWN"
    SHUTDOWN = "SHUTDOWN"
    # 터치 위저드 단계 (WizardStep과 같은 이름)
    STANDBY = "STANDBY"
    ANALYZING = "ANALYZING"
    SAFE = "SAFE"
    INBOUND = "INBOUND"
    WARNING = "WARNING"
    ALERT = "ALERT"
    MANAGER = "MANAGER"


# 운행 허가를 낼 수 있는 표시 상태 (판정 쪽 조건 Verdict.safe와 둘 다 맞아야 한다)
PERMIT_STATES = (OutState.IDLE, OutState.CONFIRMED, OutState.INBOUND)

# 엄격한 정도. 클수록 더 막는 쪽.
SEVERITY: dict[OutState, int] = {
    OutState.IDLE: 0,
    OutState.CONFIRMED: 0,
    OutState.CHECKING: 1,
    OutState.OCCUPIED: 2,
    OutState.OCCUPIED_BLOCKED: 3,
    OutState.UNKNOWN: 3,
    OutState.STARTING: 3,
    OutState.SHUTDOWN: 3,
    OutState.STANDBY: 1,
    OutState.ANALYZING: 1,
    OutState.SAFE: 0,
    OutState.INBOUND: 0,
    OutState.WARNING: 3,
    OutState.ALERT: 3,
    OutState.MANAGER: 3,
}


@dataclass(frozen=True, slots=True)
class Look:
    """한 상태의 표시 내용. 문구는 DEC-006에서 확정되면 여기(또는 설정)만 고친다."""
    level: str
    title: str
    message: str
    action: str | None = None
    voice: str | None = None


# 문구는 초안이다 (DEC-006). "출발하세요"처럼 허가로 읽히는 표현은 쓰지 않는다 (DEC-007).
DEFAULT_LOOKS: dict[OutState, Look] = {
    OutState.STARTING: Look("BLOCKED", "확인할 수 없습니다", "시스템을 시작하는 중입니다."),
    # 둘 다 표시 단계 IDLE(DEC-007, 초록). 판정은 같고 이력만 다르다 (docs/FSM_FLOW.md)
    OutState.IDLE: Look("IDLE", "대기 중입니다", "승하차장 안에 사람이 없습니다."),
    OutState.CONFIRMED: Look("IDLE", "확인이 끝났습니다", "승하차장 안에 사람이 없습니다.", voice="confirmed"),
    OutState.CHECKING: Look("WARNING", "확인 중입니다", "잠시만 기다려 주세요.", voice="checking"),
    OutState.OCCUPIED: Look("WARNING", "차량 안에 사람이 있습니다", "차량 내부를 확인해 주세요.",
                            action="check_inside", voice="occupied"),
    OutState.OCCUPIED_BLOCKED: Look("BLOCKED", "운행할 수 없습니다", "차량 안에 사람이 있습니다. 관리자를 기다려 주세요.",
                                    action="call_admin", voice="blocked"),
    # action은 비워 둔다: 관리자 호출은 미정 (DEC-004, DEC-007). 실제로 호출하지 않았는데
    # "관리자를 호출했습니다"를 띄우면 안 된다.
    OutState.UNKNOWN: Look("BLOCKED", "확인할 수 없습니다", "차량 내부를 확인할 수 없습니다. 잠시 기다려 주세요.",
                           voice="unknown"),
    OutState.SHUTDOWN: Look("BLOCKED", "확인할 수 없습니다", "시스템이 멈췄습니다. 관리자에게 문의해 주세요."),
    # ---- 터치 위저드 (문구: 2026-12-04 UI 상태 로직). 음성은 기존 녹음만 쓴다
    # 대기·인사 화면은 신호등을 끈다 (초록 아님, 허가 없음). 대기 화면은 로고 레이아웃으로 따로 그린다 (web/screen)
    OutState.STANDBY: Look("OFF", "멈춰 시스템", "화면을 터치하면 시작합니다."),
    OutState.ANALYZING: Look("WARNING", "잔류인원 감지 AI 분석중입니다.", "잠시만 기다려주십시오.", voice="analysis"),
    OutState.SAFE: Look("IDLE", "사람이 감지되지 않았습니다!", "승강기 이용이 가능합니다!", voice="safe"),
    OutState.INBOUND: Look("IDLE", "차량 번호를 입력해 주세요", "입력하면 입고를 진행합니다.", voice="inbound_car_num"),
    # 사람 감지 경고 + [하차했습니다] 한 화면 (예전 하차 확인 질문 Q1을 합침, 2026-12-08). 화면은 제목 앞 "경고!"를 크게 그린다.
    # "2회"는 현장 max_retries(2)와 같아야 한다 (2차 분석에서도 감지되면 관리자 호출)
    OutState.WARNING: Look("BLOCKED", "경고! 차량 내에 사람이 탐지되었습니다!",
                           "2회 검출 시, 관리자가 호출됩니다. 모든 인원이 하차한 뒤에 버튼을 눌러주세요.",
                           action="check_inside", voice="warning"),
    # 확인 불가 경고 (WARNING + 판정 UNKNOWN: 카메라 고장·무응답)는 _look_for가 UNKNOWN_WARNING_LOOK으로 바꾼다
    # 관리자 호출은 시연용이다 (DEC-008): 실제 알림·기록이 없다
    # 관리자 음성(manager.wav, 팀 녹음)은 호출중(ALERT)에서 낸다. 완료(MANAGER)는 무음 (2026-12-05 팀 검토)
    OutState.ALERT: Look("BLOCKED", "관리자 호출중입니다.", "차량 근처에 대기해주세요.", action="call_admin",
                         voice="manager"),
    # 호출 완료: 사진도 요청 카드도 없이 상태 카드 하나 (곧 처음 화면으로 돌아간다)
    OutState.MANAGER: Look("BLOCKED", "관리자 호출 완료", "처음 화면으로 돌아갑니다."),
}

# 확인 불가 경고: 위저드 WARNING인데 분석 결과가 UNKNOWN (카메라 고장·무응답·시간 초과, 사진 없음).
# 사람 감지와 같은 경고·재검사 흐름이다 (확인 불가 = 차단). 다음 분석에서 감지 또는 확인 불가면 관리자 호출이므로
# "2회 확인 불가 시"라고 쓰지 않는다 (1차 확인 불가 -> 2차 감지도 호출). 음성은 하차 확인 안내(warning) 그대로
UNKNOWN_WARNING_LOOK = Look("BLOCKED", "경고! 차량 내부를 확인할 수 없습니다!",
                            "다시 확인되지 않으면 관리자가 호출됩니다. 모든 인원이 하차한 뒤에 버튼을 눌러주세요.",
                            action="check_inside", voice="warning")

# 단계와 무관한 안내 음성 (WizardInfo.announce, 확장이 낸다). 이름 -> make_voice 문구
ANNOUNCE_VOICES = ("window_down", "window_up_exit")

WIZARD_OUT_STATES = frozenset({"STANDBY", "ANALYZING", "SAFE", "INBOUND", "WARNING",
                               "ALERT", "MANAGER"})
_WIZARD_STATES = {s: OutState(s) for s in WIZARD_OUT_STATES}


# 번호 입력 뒤 입고 진행 안내 음성 ("입고를 진행합니다."). 같은 INBOUND 단계 안의 전환이라 따로 낸다
INBOUND_GO_VOICE = "inbound"

# STANDBY 안의 인사 화면 (터치 1 뒤, reason welcome). 같은 STANDBY 단계 안의 전환이라 음성을 따로 낸다
GREETING_REASON = "welcome"
GREETING_LOOK = Look("OFF", "안녕하세요.", "기계식 주차 시스템 내 잔류 인원을 감지하는 멈춰 솔루션입니다.", voice="welcome")


def inbound_look(plate: str | None) -> Look:
    """INBOUND에서 차량 번호를 입력한 뒤의 입고 진행 안내 (허가가 나가는 동안)."""
    head = f"{plate} " if plate else ""
    return Look("IDLE", f"{head}입고를 진행합니다", "차량에서 떨어져 주십시오.", voice=INBOUND_GO_VOICE)


@dataclass
class OutputFsmConfig:
    # OCCUPIED가 이 시간 이상 계속되면 OCCUPIED_BLOCKED. None = 사용 안 함 (DEC-007 미정 -> WARNING만)
    occupied_block_s: float | None = None
    # 같은 상태가 계속될 때 음성을 반복할 간격 (초). 예: {"OCCUPIED": 10}. 없는 상태는 반복하지 않는다
    voice_repeat_s: dict[str, float] = field(default_factory=dict)
    # 풀어지거나 같은 수준으로 바뀔 때, 마지막 음성 뒤 최소 간격 (초)
    voice_gap_s: float = 3.0
    # CONFIRMED(검사 완료)가 이 시간 이어지면 IDLE(대기)로 돌아간다. None = 다음 사람이 나타날 때까지 유지
    confirmed_hold_s: float | None = None

    def __post_init__(self) -> None:
        if self.occupied_block_s is not None and self.occupied_block_s < 0:
            raise ValueError("occupied_block_s must be >= 0 or None")
        if self.voice_gap_s < 0:
            raise ValueError("voice_gap_s must be >= 0")
        if self.confirmed_hold_s is not None and self.confirmed_hold_s <= 0:
            raise ValueError("confirmed_hold_s must be > 0 or None")
        for k, v in self.voice_repeat_s.items():
            if k not in OutState.__members__:
                raise ValueError(f"voice_repeat_s: unknown state {k!r}")
            if v <= 0:
                raise ValueError(f"voice_repeat_s[{k}] must be > 0")


@dataclass(frozen=True, slots=True)
class Frame:
    """FSM 한 단계의 결과. contract.StateMessage로 바꿔 D에 보낸다."""
    state: OutState
    display: Display
    voice_name: str | None
    voice_seq: int
    permit: bool


class OutputFsm:
    def __init__(
        self,
        cfg: OutputFsmConfig | None = None,
        looks: dict[OutState, Look] | None = None,
        exterior: frozenset[str] | set[str] | tuple[str, ...] = (),
    ):
        self.cfg = cfg or OutputFsmConfig()
        self.looks = {**DEFAULT_LOOKS, **(looks or {})}
        self.exterior = frozenset(exterior)
        self.state = OutState.STARTING
        self.since: float | None = None            # 현재 상태에 들어간 시각
        self._occupied_since: float | None = None
        self._seen_person = False                  # CycleFSM이 없을 때만 쓰는 보조 이력 (DEC-012)
        self._voice_seq = 0
        self._voice_name: str | None = None
        self._voice_at: float | None = None        # 마지막으로 말한 시각
        self._pending = False                      # 간격 때문에 미룬 음성이 있음
        self._announce_id: int | None = None       # 마지막으로 말한 안내 음성 회차 (WizardInfo.announce)
        self._inbound_go = False                   # INBOUND에서 입고 진행(inbound_go) 음성을 이미 냈는가
        self._greeting = False                     # STANDBY 인사 화면(reason welcome)에 있는가

    def frame(self, permit: bool = False, look: Look | None = None) -> Frame:
        look = look or self.looks[self.state]
        display = Display(look.level, LEVEL_COLORS[look.level], look.title, look.message, look.action)
        return Frame(self.state, display, self._voice_name, self._voice_seq, permit)

    def step(self, verdict: Verdict, now: float) -> Frame:
        target = self._target(verdict, now)
        if target != self.state:
            old = self.state
            self.state, self.since = target, now
            self._on_enter(old, now)
        else:
            self._on_stay(now)
        go = verdict.wizard is not None and self.state == OutState.INBOUND and verdict.wizard.reason == "inbound_go"
        if go and not self._inbound_go:
            self._speak_name(INBOUND_GO_VOICE, now)  # "입고를 진행합니다." (번호 입력 안내 음성은 끊긴다)
        self._inbound_go = go
        greet = verdict.wizard is not None and self.state == OutState.STANDBY and verdict.wizard.reason == GREETING_REASON
        if greet and not self._greeting:
            self._speak_name(GREETING_LOOK.voice, now)  # 인사 음성 (같은 STANDBY 단계 안)
        elif self._greeting and not greet and self.state == OutState.STANDBY:
            self._silence()                        # 인사 화면 -> 로고 화면 (무조작): 인사 음성을 멈춘다
        self._greeting = greet
        # 규칙 1: 허가는 판정 쪽 조건(Verdict.safe = EMPTY + 사이클 허가 + 위저드 입고 허가)과
        # 표시 상태가 둘 다 맞을 때만. 표시 설정과 무관하게 고정.
        permit = verdict.safe and self.state in PERMIT_STATES
        self._announce(verdict, now)
        return self.frame(permit, self._look_for(verdict))

    def _announce(self, v: Verdict, now: float) -> None:
        """단계와 무관한 안내 음성: 회차가 바뀔 때 한 번 말한다 (간격 규칙 없이 바로)."""
        a = v.wizard.announce if v.wizard is not None else None
        if a is None or a[1] == self._announce_id:
            return
        self._announce_id = a[1]
        self._pending = False
        self._voice_seq += 1
        self._voice_name = a[0]
        self._voice_at = now

    # ---- 상태 결정 ----------------------------------------------------------

    def _target(self, v: Verdict, now: float) -> OutState:
        if v.wizard is not None and v.reason != "shutdown":
            self._occupied_since = None
            return _WIZARD_STATES[v.wizard.step.value]   # 위저드 단계가 곧 화면 (경고 단계는 모두 빨강)
        if v.kind != VerdictKind.OCCUPIED:
            self._occupied_since = None
        if v.kind == VerdictKind.EMPTY:
            if v.cycle is not None:
                # 상위 CycleFSM이 활성화된 경우 도메인 추측(_seen_person)을 하지 않고 그대로 따른다.
                if v.cycle.state == CycleState.STANDBY:
                    return OutState.IDLE
                if v.cycle.state == CycleState.CONFIRMED:
                    return OutState.CONFIRMED
                return OutState.CHECKING
            if not self._seen_person:
                return OutState.IDLE
            hold = self.cfg.confirmed_hold_s
            if hold is not None and self.state == OutState.CONFIRMED and now - self.since >= hold:
                self._seen_person = False          # 차가 떠났다고 본다 -> 다음 차까지 대기
                return OutState.IDLE
            return OutState.CONFIRMED
        if v.kind == VerdictKind.CHECKING:
            return OutState.CHECKING
        if v.kind == VerdictKind.UNKNOWN:
            return OutState.SHUTDOWN if v.reason == "shutdown" else OutState.UNKNOWN
        self._seen_person = True
        if self._occupied_since is None:
            self._occupied_since = now
        block = self.cfg.occupied_block_s
        if block is not None and now - self._occupied_since >= block:
            return OutState.OCCUPIED_BLOCKED
        return OutState.OCCUPIED

    def _look_for(self, v: Verdict) -> Look:
        """판정 사유·카메라 역할에 맞춘 문구 보정. 표시 단계(level)는 바꾸지 않는다."""
        base = self.looks[self.state]
        w = v.wizard
        if w is not None:
            if self.state == OutState.INBOUND and w.reason == "inbound_go":
                return inbound_look(w.plate)
            if self.state == OutState.STANDBY and w.reason == GREETING_REASON:
                return GREETING_LOOK
            if self.state == OutState.WARNING and v.kind == VerdictKind.UNKNOWN:
                return UNKNOWN_WARNING_LOOK                     # 확인 불가 경고 (사유 문자열이 아니라 판정 종류로 가른다)
            return base
        if self.state == OutState.CHECKING and v.reason == "exit_count_wait":
            return Look(base.level, "하차 인원 확인 중입니다", "잠시만 기다려 주세요.", base.action, base.voice)
        if self.state == OutState.UNKNOWN and v.reason == "exit_count_mismatch":
            return Look(base.level, "하차 인원이 맞지 않습니다",
                        "차량 내부를 확인하고 관리자를 호출해 주세요.", action="call_admin", voice=base.voice)
        if self.state == OutState.OCCUPIED and v.reason.startswith("person_") and v.reason[7:] in self.exterior:
            # 외부(RGB) 감지는 차량 주변 안내이므로 "차량 내부 확인(check_inside)" 액션을 붙이지 않는다.
            return Look(base.level, "차량 주변에 사람이 있습니다", "차량 주변을 확인해 주세요.",
                        None, base.voice)
        return base

    # ---- 음성 ---------------------------------------------------------------

    def _on_enter(self, old: OutState, now: float) -> None:
        self._pending = False
        if self.looks[self.state].voice is None:
            if self.state.value in WIZARD_OUT_STATES and self._voice_seq > 0:
                self._silence()                    # 음성 없는 위저드 단계: 이전 단계 음성을 멈춘다
            return
        # 위저드 단계는 화면과 동시에 말한다 (이용자가 넘기는 단계라 빠르게 오가며 겹칠 일이 없고, 늦게 말하면 화면과 어긋난다)
        if self.state.value in WIZARD_OUT_STATES or SEVERITY[self.state] > SEVERITY[old] or self._gap_ok(now):
            self._speak(now)
        else:
            self._pending = True

    def _on_stay(self, now: float) -> None:
        if self._pending:
            if self._gap_ok(now):
                self._speak(now)
            return
        repeat = self.cfg.voice_repeat_s.get(self.state.value)
        if repeat and self.looks[self.state].voice and self._voice_at is not None and now - self._voice_at >= repeat:
            self._speak(now)

    def _gap_ok(self, now: float) -> bool:
        return self._voice_at is None or now - self._voice_at >= self.cfg.voice_gap_s

    def _silence(self) -> None:
        """D에게 '지금 나오는 음성을 멈춰라'를 보낸다 (voice.name=null, seq 증가)."""
        self._pending = False
        self._voice_seq += 1
        self._voice_name = None

    def _speak_name(self, name: str, now: float) -> None:
        self._pending = False
        self._voice_seq += 1
        self._voice_name = name
        self._voice_at = now

    def _speak(self, now: float) -> None:
        self._pending = False
        self._voice_seq += 1
        self._voice_name = self.looks[self.state].voice
        self._voice_at = now

