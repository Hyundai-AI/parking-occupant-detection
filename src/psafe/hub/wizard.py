"""터치 위저드 (docs/SCENARIOS.md). 순수 로직: 입출력 없음, 시각은 인자로 받는다.

시작은 이용자가 D 화면을 두 번 눌러 선언하고, C는 그때마다 적외선 조명을 켜고(조명 Pi가 켜졌다고 답할 때까지),
조명 안정 대기(light_settle_s, 0.5초) 뒤 analysis_s(3초) 동안 한 번 분석한다.

    STANDBY(대기, LED·조명 끔, 노드 휴면) ──start(터치 1)──► STANDBY 그대로, 인사 화면 (reason welcome, 노드 기동)
      STANDBY(인사) ──analyze(터치 2)──► ANALYZING "잔류인원 감지 AI 분석중입니다" (노랑, 적외선 조명 켬 요청)
            ├─ 조명 Pi가 light_timeout_s(10초) 안에 켜졌다고 답하지 않음 ──► STANDBY (reason light_failed:
            │     D 대기 화면에 "적외선 조명이 켜지지 않아 시스템 점검이 필요합니다!" 배너, 분석하지 않음)
            ├─ 카메라 3대 모두 3초 동안 미검출 ──► SAFE "사람이 감지되지 않았습니다!" (초록, 조명 끔)
            │     SAFE ──notice_s──► INBOUND 차량 번호 입력 ──inbound(번호)──► 입고 진행 안내 (허가) ──notice_s──► STANDBY
            ├─ 한 대라도 감지 (1차) ──► WARNING 하차 확인 경고 + 감지 사진 (빨강) ──notice_s──► Q1 "사람이 전부 하차했나요?"
            │     Q1 ──exited(하차했습니다)──► ANALYZING (2차)        Q1 ──home(첫 화면으로)──► STANDBY
            ├─ 한 대라도 미검출이고 나머지가 fault·무응답 ──► SAFE (confirmed_without_<노드>, 2026-12-05)
            ├─ 모든 카메라가 fault·무응답·시간 초과 (몇 차든) ──► SAFE (confirmed_without_<노드>, 2026-12-05 팀 결정, 시연용)
            └─ 사람 감지로 끝난 분석이 max_retries(2)회 ──► ALERT "관리자 호출중" ──alert_s──► MANAGER ──manager_s──► STANDBY
    2차 분석에서 사람이 없거나 확인 불가면 SAFE. 관리자 호출은 사람이 다시 감지됐을 때만 (2026-12-05).
    화면의 SOS 버튼(sos)은 STANDBY를 뺀 어느 단계에서든 ALERT로 간다 (허가 없음). admin_reset(관리 도구)은 어디서든 STANDBY로.
    무조작 시간 초과: STANDBY 인사 화면 · Q1 (input_timeout_s), INBOUND 번호 입력 (inbound_timeout_s) -> STANDBY.
    관리자 호출은 시연용이다: 실제 알림·기록이 없고, C 로그에도 남기지 않는다 (ADMIN_CALL_STEPS, DEC-014).

노드 기동 (nodes_active): STANDBY 로고 화면(reason standby)에서만 False. 터치 1(인사 화면)로 깨어나 인사 화면을 읽는 동안 준비된다.
적외선 조명 (light_on, 2026-12-07): ANALYZING에서만 켠다. 분석 결과(SAFE · WARNING · ALERT)가 나오거나 SOS·초기화로
ANALYZING을 떠나는 순간 끈다 (2차 분석은 Q1 '하차했습니다'로 ANALYZING에 다시 들어갈 때 다시 켠다).
C의 Hub가 값이 바뀔 때 조명 Pi에 HTTP로 보내고 (hub/light.py), 조명 Pi가 켜졌다고 답하면 light_confirmed()를 부른다.
그때부터 light_settle_s를 센 뒤 노드에 분석(confirm_id)을 보낸다. 조명 장치가 없으면(light_timeout_s=None)
기다리지 않고 ANALYZING에 들어간 때부터 light_settle_s를 센다 (예전 동작).

두 부분으로 나뉜다.
    Inspection  분석 1회. 현재 confirm_id에 대한 노드의 답(Report.confirm)만 본다 (SCENARIOS I3).
                노드의 평소 상태(Report.state, count)는 쓰지 않는다: 터치 직전 프레임의 잔상 방지.
                받은 답은 노드별로 기억한다: 통신이 잠깐 끊겨도 이미 받은 답을 잃지 않는다.
                단 'empty'는 그 노드가 계속 살아 있고(같은 boot) 지금도 'empty'라고 말할 때만 유효하다 (E2·E4).
                결과(감지·통과·확인 불가)는 시작부터 window_s(3초)가 지난 뒤에만 낸다. 통과(EMPTY)는 그때
                모든 노드의 지금 답이 'empty'일 때만.
    WizardFSM   화면 흐름. 분석 결과를 받으면 그 단계에 고정한다 (I6): 이후 통신이 흔들려도
                화면은 이용자 입력이나 시간 제한으로만 바뀐다.
"""

import re
import secrets
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import Enum

from psafe.common.messages import MAX_SEQ, Report
from psafe.common.peer import Received
from psafe.common.verdict import Verdict, VerdictKind, WizardInfo, WizardStep
from psafe.hub.aggregator import MAX_EVIDENCE_AGE_MS, evidence_age_ms
from psafe.hub.config import WizardConfig

_FINAL = ("empty", "occupied", "fault")


@dataclass(frozen=True, slots=True)
class InspectionOutcome:
    kind: VerdictKind                  # EMPTY / OCCUPIED / UNKNOWN
    reason: str                        # confirmed / confirmed_without_<nodes> / person_<node> / confirm_fault_<node> / confirm_timeout
    occupied_nodes: tuple[str, ...] = ()
    unknown_nodes: tuple[str, ...] = ()


class Inspection:
    """confirm_id 하나에 대한 검사 1회.

    결과는 시작부터 window_s(3초)가 지난 뒤에만 낸다. 그 전에 'occupied'가 와도 답만 기억해 두고 3초 동안
    탐지를 계속한 뒤 알린다 (2026-12-05 팀 결정: 3초 분석을 다 돌린 뒤 결과 출력). 판정 규칙은 그대로다:
    3초 안에 한 장이라도 사람이 보였으면 OCCUPIED. 3초 동안 사람을 본 카메라는 모두 occupied_nodes에 들어간다.

    결과 (window_s가 지난 뒤, 위가 먼저, I5):
        OCCUPIED  한 노드라도 'occupied' (3초 안에 한 번이라도 사람을 봄)
        EMPTY     모든 노드의 지금 답이 'empty' (I4) -> 사유 confirmed
        EMPTY     한 노드라도 'empty'이고 나머지는 'fault'이거나 timeout_s까지 답하지 않음 -> 사유
                  confirmed_without_<노드> (2026-12-05 팀 결정: 확인 불가가 잦아 '한 대라도 정상이면 통과'.
                  답하지 않은 노드는 사람을 볼 수도 있으므로 timeout_s까지는 기다린다)
        UNKNOWN   'empty'인 노드가 하나도 없이 'fault'뿐이거나, timeout_s까지 아무도 'empty'를 주지 않음
                  -> "카메라 3대가 3초 동안 사람을 한 번도 보지 않음". 그 사이 한 대라도 사람을 보면
                     노드의 답이 'occupied'로 바뀌어 OCCUPIED가 된다 (node/confirm.py: empty -> occupied)
    'fault'만으로는 바로 확정하지 않는다: 다른 노드가 'occupied'라고 답할 수 있어서다.

    'empty'는 받는 순간 근거 나이가 max_evidence_age_ms 이하일 때만 받는다 (나이를 모르면 받지 않음).
    통신에 묵었다 도착한 답으로 통과시키지 않기 위해서다. 노드는 200 ms마다 다시 보고하므로 다음 보고를
    기다리면 된다. 한 번 받은 답은 나중에 나이로 다시 무효로 만들지 않는다 (통신이 흔들릴 때마다 결과가
    흔들리던 P4로 돌아가지 않기 위해서). 'occupied'·'fault'는 안전한 쪽이라 나이와 관계없이 받는다.

    저장한 'empty'는 매 틱 다시 확인해 아래 중 하나면 버린다 (그 노드는 새로 답할 때까지 '답 없음'):
        * 그 노드가 무응답 (latest가 None = node_timeout_ms 넘게 보고 없음. 그보다 짧은 끊김은 영향 없음)
        * boot가 바뀜 (재부팅: 끊긴 동안 본 것을 알 수 없다)
        * 같은 confirm_id에 대한 지금 답이 'empty'가 아님 (재부팅·C 무응답 뒤 'pending'으로 되돌아감)
    끊긴 동안 사람이 보였어도 C는 알 수 없으므로, 예전 'empty'를 통과 근거로 쓰지 않는다.
    저장한 'occupied'는 같은 검사 안에서 바뀌지 않는다 (노드도 그 confirm_id 동안 'occupied'를 유지한다: node/confirm.py).
    결과를 3초 뒤에 내므로, 그 사이 다른 답이 와도 한 번 본 사람을 잃지 않기 위해서다.
    저장한 'fault'는 같은 검사 안에서 'empty'로 바뀌지 않는다 ('occupied'로만 바뀐다). 장애를 낸 노드가
    재부팅·복구 뒤 'empty'를 보내도 이 검사는 확인 불가로 끝난다 (다시 검사에서 새로 확인한다).

    제한 시간(timeout_s)이 지난 뒤에는 새 'empty'를 받지 않는다. 'occupied'·'fault'는 그때도 받는다
    (막는 쪽이고, 시간 초과보다 '사람 감지'가 이용자에게 더 정확한 안내다).
    """

    def __init__(
        self,
        nodes: Sequence[str],
        confirm_id: int,
        started: float,
        timeout_s: float,
        max_evidence_age_ms: float = MAX_EVIDENCE_AGE_MS,
        window_s: float = 0.0,
    ):
        self.nodes = tuple(nodes)
        self.confirm_id = confirm_id
        self.started = started
        self.timeout_s = timeout_s
        self.window_s = window_s                          # 통과 전에 반드시 지나야 하는 분석 시간 (3초)
        self.max_evidence_age_ms = max_evidence_age_ms
        self.answers: dict[str, str] = {}
        self._empty_boot: dict[str, str] = {}             # 'empty'를 보낸 노드의 boot (재부팅 감지용)

    def step(self, latest: Mapping[str, Received[Report] | None], now: float) -> InspectionOutcome | None:
        late = now - self.started > self.timeout_s
        for n in self.nodes:
            rec = latest.get(n)
            msg = rec.msg if rec is not None and rec.msg.confirm_id == self.confirm_id else None
            if self.answers.get(n) == "empty" and (
                    msg is None or msg.boot != self._empty_boot[n] or msg.confirm != "empty"):
                del self.answers[n]                        # 끊김·재부팅·pending 복귀: 예전 empty를 쓰지 않는다
            if msg is None or msg.confirm not in _FINAL:
                continue
            if self.answers.get(n) == "occupied":
                continue                                   # 한 번 본 사람은 3초가 끝날 때까지 유지 (empty·fault로 덮지 않는다)
            if msg.confirm == "empty":
                if self.answers.get(n) == "empty":
                    continue                               # 이미 받은 empty: 나이로 다시 무효로 만들지 않는다
                if self.answers.get(n) == "fault":
                    continue                               # 저장한 fault를 empty로 덮지 않는다 (막는 쪽 유지)
                if late:
                    continue                               # 제한 시간이 지난 뒤의 새 empty는 받지 않는다
                age = evidence_age_ms(rec, now)
                if age is None or age > self.max_evidence_age_ms:
                    continue
                self._empty_boot[n] = msg.boot
            self.answers[n] = msg.confirm

        if now - self.started < self.window_s:
            return None                                    # 분석 시간(3초)을 다 채운 뒤에 결과를 낸다 (2026-12-05)
        occupied = tuple(n for n in self.nodes if self.answers.get(n) == "occupied")
        faults = tuple(n for n in self.nodes if self.answers.get(n) == "fault")
        missing = tuple(n for n in self.nodes if n not in self.answers)
        ok = tuple(n for n in self.nodes if self.answers.get(n) == "empty")
        if occupied:
            return InspectionOutcome(VerdictKind.OCCUPIED, f"person_{occupied[0]}", occupied, faults)
        if not missing:
            if not faults:
                return InspectionOutcome(VerdictKind.EMPTY, "confirmed")
            if ok:
                return self._partial_pass(faults)
            return InspectionOutcome(VerdictKind.UNKNOWN, f"confirm_fault_{faults[0]}", (), faults)
        if late:
            if ok:
                return self._partial_pass(faults + missing)
            reason = f"confirm_fault_{faults[0]}" if faults else "confirm_timeout"
            return InspectionOutcome(VerdictKind.UNKNOWN, reason, (), faults + missing)
        return None                                        # 답하지 않은 노드는 제한 시간까지 기다린다 (사람을 볼 수도 있다)

    @staticmethod
    def _partial_pass(bad: tuple[str, ...]) -> InspectionOutcome:
        """한 대라도 3초 동안 사람을 보지 않았으면, 오류·무응답 카메라를 빼고 통과 (2026-12-05 팀 결정).
        사유에 빠진 카메라를 남긴다 (C 로그의 wizard=SAFE(confirmed_without_A)로 보인다)."""
        return InspectionOutcome(VerdictKind.EMPTY, "confirmed_without_" + "_".join(bad), (), bad)


class WizardAction(str, Enum):
    START = "start"                  # STANDBY 로고: 화면 터치 1 -> STANDBY 인사 (reason welcome)
    ANALYZE = "analyze"              # STANDBY 인사: 화면 터치 2 -> ANALYZING
    EXITED = "exited"                # Q1: "하차했습니다" -> ANALYZING (2차)
    HOME = "home"                    # Q1: "첫 화면으로" -> STANDBY
    PROCEED = "proceed"              # SAFE: "차량 번호 입력" -> INBOUND (자동 전환을 기다리지 않고 바로)
    INBOUND = "inbound"              # INBOUND: 차량 번호 입력 완료 (plate 필요) -> 입고 진행 안내 (허가)
    SOS = "sos"
    ADMIN_RESET = "admin_reset"


_S, _A = WizardStep, WizardAction
# sos(화면 위 SOS 버튼)와 admin_reset(관리 도구)은 아래 표와 별도로 받는다 (handle 참고)
_ALLOWED: dict[WizardStep, frozenset[WizardAction]] = {
    _S.STANDBY: frozenset({_A.START, _A.ANALYZE}),   # 로고 화면은 start, 인사 화면은 analyze만 (handle 참고)
    _S.ANALYZING: frozenset(),
    _S.SAFE: frozenset({_A.PROCEED}),
    _S.INBOUND: frozenset({_A.INBOUND}),
    _S.WARNING: frozenset(),
    _S.Q1: frozenset({_A.EXITED, _A.HOME}),
    _S.ALERT: frozenset(),
    _S.MANAGER: frozenset(),
}

# 단계별 화면 버튼 (그리는 순서). 화면은 이 목록만 그린다 (판정 규칙을 화면에 두지 않는다)
_BUTTONS: dict[WizardStep, tuple[WizardAction, ...]] = {
    _S.STANDBY: (_A.START,),                     # 화면은 이 버튼 말고 빈 곳을 눌러도 start를 보낸다 (인사 화면은 _buttons)
    _S.ANALYZING: (),
    _S.SAFE: (_A.PROCEED,),                      # 누르지 않아도 safe 음성이 끝나면(notice_s 이상) INBOUND
    _S.INBOUND: (_A.INBOUND,),                   # 화면은 번호 키패드를 그리고, 입력이 끝나면 번호와 함께 보낸다
    _S.WARNING: (),
    _S.Q1: (_A.EXITED, _A.HOME),
    _S.ALERT: (),
    _S.MANAGER: (),
}
assert set(_ALLOWED) == set(_BUTTONS) == set(WizardStep)
assert all(set(b) <= _ALLOWED[s] for s, b in _BUTTONS.items())

# 이용자 입력이 없으면 대기로 돌아가는 단계 (input_timeout_s). INBOUND 번호 입력은 inbound_timeout_s
_INPUT_TIMEOUT = frozenset({_S.Q1})          # STANDBY 인사 화면도 (_expire)
# STANDBY 안의 인사 화면 (터치 1 뒤, 노드 기동). 단계는 STANDBY 그대로이고 reason으로 나눈다
GREETING = "welcome"
# 적외선 조명(조명 Pi)을 켜 두는 단계: 분석 중에만. 결과가 나오면 끈다 (2026-12-07 팀 결정)
LIGHT_ON = frozenset({_S.ANALYZING})
# 조명 Pi가 켜졌다고 답하지 않아 분석하지 못하고 대기로 돌아왔을 때의 STANDBY reason (D가 점검 배너를 띄운다)
LIGHT_FAILED = "light_failed"
# voice_hold_s에서 입고 진행(INBOUND inbound_go) 음성 길이의 키 (단계 안의 전환이라 단계 대신 이 이름)
INBOUND_GO_HOLD = "inbound_go"
# 관리자 호출 화면 (시연용). 기록을 남기지 않으므로 C의 로그(콘솔·버튼 입력)에도 찍지 않는다
ADMIN_CALL_STEPS = frozenset({_S.ALERT, _S.MANAGER})
# 감지 사진을 보여 주는 단계 (마지막 분석이 사람 감지로 끝났을 때만)
# 관리자 호출 완료(MANAGER)에는 사진을 두지 않는다 (2026-12-05 팀 검토)
EVIDENCE_STEPS = frozenset({_S.WARNING, _S.Q1, _S.ALERT})
# 차량 번호: 숫자 2~3자리 + 한글 1자 + 숫자 4자리 (예: 12가3456, 123가4567)
_PLATE_RE = re.compile(r"[0-9]{2,3}[가-힣][0-9]{4}")


def valid_plate(plate: object) -> bool:
    return isinstance(plate, str) and _PLATE_RE.fullmatch(plate) is not None


class WizardFSM:
    def __init__(
        self,
        nodes: Sequence[str],
        cfg: WizardConfig,
        confirm_timeout_s: float,
        max_evidence_age_ms: float = MAX_EVIDENCE_AGE_MS,
        first_confirm_id: int | None = None,
        voice_hold_s: Mapping[WizardStep | str, float] | None = None,
        light_timeout_s: float | None = None,
    ):
        if not nodes or len(set(nodes)) != len(nodes):
            raise ValueError(f"nodes must be non-empty and unique, got {nodes!r}")
        self.nodes = tuple(nodes)
        self.cfg = cfg
        self.confirm_timeout_s = confirm_timeout_s
        self.max_evidence_age_ms = max_evidence_age_ms
        # 단계 음성의 길이 (D가 재생하는 assets/voice/*.wav). 자동으로 넘어가는 단계는 음성이 끝날 때까지 기다린다
        self.voice_hold_s: dict[WizardStep | str, float] = dict(voice_hold_s or {})
        # 조명 Pi가 조명을 켰다고 답하기를 기다리는 최대 시간 (hub.light.confirm_timeout_s). None = 조명 장치 없음, 기다리지 않음
        self.light_timeout_s = light_timeout_s
        self.light_failures = 0                                   # 조명 확인 실패로 대기로 돌아간 횟수 (로그용)
        self._next_id = secrets.randbelow(2**31) if first_confirm_id is None else first_confirm_id
        self.home = WizardStep.STANDBY                            # 시작·복귀 지점 (C가 재시작해도 여기부터: E6)
        self.current = self.home
        self.token = 0
        self.failures = 0
        self._entered_at = 0.0
        self._reason = "standby"
        self._plate: str | None = None                            # 입력한 차량 번호 (안내 문구용, 대기로 가면 지운다)
        self._inspection: Inspection | None = None
        self._settle_until: float | None = None                   # ANALYZING: 조명 안정 대기가 끝나는 시각 (그 뒤 분석 시작)
        self._light_wait_since: float | None = None               # ANALYZING: 조명 Pi 켜짐 답을 기다리기 시작한 시각
        self._outcome: InspectionOutcome | None = None
        self._outcome_id: int | None = None                       # _outcome을 낸 분석의 confirm_id

    @property
    def confirm_id(self) -> int | None:
        """노드에게 보낼 confirm_id. ANALYZING에서 조명 안정 대기(light_settle_s)가 끝난 뒤에만 있다."""
        return self._inspection.confirm_id if self._inspection is not None else None

    @property
    def nodes_active(self) -> bool:
        """노드가 카메라 추론을 돌려야 하는가. 대기 로고 화면(STANDBY, 인사 전) 중에만 쉰다."""
        return self.current != _S.STANDBY or self._reason == GREETING

    @property
    def greeting(self) -> bool:
        """STANDBY 안의 인사 화면인가 (터치 1 뒤, 터치 2 전)."""
        return self.current == _S.STANDBY and self._reason == GREETING

    @property
    def light_on(self) -> bool:
        """적외선 조명(조명 Pi)을 켜야 하는가 (hub/light.py). ANALYZING에서만 켠다 (결과가 나오면 끔)."""
        return self.current in LIGHT_ON

    @property
    def light_waiting(self) -> bool:
        """ANALYZING에서 조명 Pi가 조명을 켰다고 답하기를 기다리는 중인가."""
        return self._light_wait_since is not None

    def light_confirmed(self, now: float) -> None:
        """조명 Pi가 조명을 켰다고 답했다 (Hub가 부른다, now = 답을 받은 시각). 기다리던 중이면 이때부터 light_settle_s를 센다."""
        if self.current != _S.ANALYZING or self._light_wait_since is None:
            return
        self._light_wait_since = None
        self._settle_until = now + self.cfg.light_settle_s
        if self.cfg.light_settle_s <= 0:
            self._begin_inspection(now)

    @property
    def evidence_id(self) -> int | None:
        """탐지 근거 사진을 받고 보여 줄 분석 번호 (hub/evidence.py). ANALYZING이면 진행 중인 분석,
        WARNING·Q1·ALERT·MANAGER이고 마지막 분석이 사람 감지(OCCUPIED)로 끝났으면 그 분석. 그 밖은 None -> 사진을 지운다."""
        if self._inspection is not None:
            return self._inspection.confirm_id
        if self.current in EVIDENCE_STEPS and self._outcome is not None and self._outcome.kind == VerdictKind.OCCUPIED:
            return self._outcome_id
        return None

    # ---- 이용자 입력 --------------------------------------------------------

    def handle(self, action: WizardAction | str, token: int | None, now: float, plate: str | None = None) -> bool:
        """버튼 입력 1개. 받아들였으면 True.
        token이 지금 값과 다르면(이미 화면이 바뀐 뒤의 입력) 무시한다. None이면 확인하지 않는다 (관리 도구용).
        제한 시간이 이미 지났으면 그 전이(대기 복귀 등)를 먼저 적용한다: 마감 시각에 도착한 입력은 바뀐 token 때문에
        무시된다 (M7). inbound는 올바른 차량 번호(plate)가 있어야 받는다."""
        self._expire(now)
        try:
            action = WizardAction(action)
        except ValueError:
            return False
        if token is not None and (type(token) is not int or token != self.token):   # JSON false == 0 방지
            return False

        if action == _A.SOS:                                       # 화면 위 SOS: 대기 화면 말고 어디서든 관리자 호출
            if self.current == _S.STANDBY and not self.greeting:
                return False                                       # 대기 로고 화면에는 SOS 버튼이 없다
            if self.current not in (_S.ALERT, _S.MANAGER):         # 이미 호출 중이면 그대로 (화면에 "받음")
                self._go(_S.ALERT, now, "sos", keep_outcome=True)  # 허가 없음 (I8, DEC-008). 감지 사진은 유지
            return True
        if action == _A.ADMIN_RESET:                               # 관리 도구: 어디서든 처음으로
            if self.current == self.home and self._reason == "standby":
                return False
            self._reset(now)
            return True
        if action not in _ALLOWED[self.current]:
            return False
        if self.current == _S.STANDBY and (action == _A.ANALYZE) != self.greeting:
            return False                                           # 로고 화면은 start만, 인사 화면은 analyze만

        if action == _A.START:
            self._go(_S.STANDBY, now, GREETING)                   # 같은 단계 안의 인사 화면 (노드 기동)
        elif action == _A.ANALYZE:
            self.failures = 0
            self._start_inspection(now)
        elif action == _A.EXITED:
            self._start_inspection(now)
        elif action == _A.HOME:
            self._reset(now)
        elif action == _A.PROCEED:
            self._go(_S.INBOUND, now, "plate_input")
        elif action == _A.INBOUND:
            if self._reason != "plate_input" or not valid_plate(plate):
                return False                                       # 이미 입고 진행 중이거나 번호 형식이 틀림
            self._plate = plate
            self._go(_S.INBOUND, now, "inbound_go")                # 허가 (I1): 안내를 notice_s 보여 준 뒤 대기
        return True

    # ---- 하트비트 -----------------------------------------------------------

    def step(self, live: Verdict, latest: Mapping[str, Received[Report] | None], now: float) -> Verdict:
        """하트비트 1회. live는 auto_confirm=False Aggregator의 실시간 판정 (노드별 상태 표시용)."""
        if self.current == _S.ANALYZING:
            if (self._light_wait_since is not None and self.light_timeout_s is not None
                    and now - self._light_wait_since >= self.light_timeout_s):
                self.light_failures += 1
                self._reset(now, LIGHT_FAILED)                    # 조명이 안 켜짐: 분석하지 않고 대기 + 점검 배너
                return self._compose(live, now)
            if self._inspection is None and self._settle_until is not None and now >= self._settle_until:
                self._begin_inspection(now)                       # 조명이 안정됐다: 이 시각부터 analysis_s를 센다
            if self._inspection is not None:
                outcome = self._inspection.step(latest, now)
                if outcome is not None:
                    self._finish_inspection(outcome, now)
        else:
            self._expire(now)
        return self._compose(live, now)

    # ---- 내부 함수 ---------------------------------------------------------

    def _expire(self, now: float) -> None:
        """시간 제한에 의한 전이. step()과 handle() 모두 먼저 부른다 (입력이 먼저 처리되는 틱에도 같은 결과)."""
        step, elapsed, cfg = self.current, now - self._entered_at, self.cfg
        hold = self.voice_hold_s.get(step, 0.0)                   # 자동 전환은 그 단계의 음성이 끝난 뒤에
        if (step in _INPUT_TIMEOUT or self.greeting) and elapsed >= cfg.input_timeout_s:
            self._reset(now)                                      # 무조작 -> 대기 (관리자 대기로 가지 않는다)
        elif step == _S.SAFE and elapsed >= max(cfg.notice_s, hold):
            self._go(_S.INBOUND, now, "plate_input")
        elif step == _S.WARNING and elapsed >= max(cfg.notice_s, hold):
            self._go(_S.Q1, now, "exit_check", keep_outcome=True)  # 감지 결과·사진은 Q1에서도 보여 준다
        elif step == _S.INBOUND:
            # 번호 입력 안내 음성은 INBOUND에 들어갈 때, 입고 진행 음성은 번호를 입력했을 때 (끝날 때까지 기다림)
            limit = (max(cfg.notice_s, self.voice_hold_s.get(INBOUND_GO_HOLD, 0.0)) if self._reason == "inbound_go"
                     else cfg.inbound_timeout_s)
            if elapsed >= limit:
                self._reset(now)                                  # 입고 진행 안내 끝 / 번호 입력 무조작 -> 대기
        elif step == _S.ALERT and elapsed >= max(cfg.alert_s, hold):
            self._go(_S.MANAGER, now, "manager", keep_outcome=True)
        elif step == _S.MANAGER and elapsed >= max(cfg.manager_s, hold):
            self._reset(now)

    def _start_inspection(self, now: float) -> None:
        """ANALYZING으로 간다. 조명이 켜진 뒤 light_settle_s를 기다렸다가 분석(confirm_id)을 시작한다.
        조명 장치가 있으면(light_timeout_s) 조명 Pi의 켜짐 답(light_confirmed)을 먼저 기다린다."""
        self._outcome = None
        self._outcome_id = None
        self._go(_S.ANALYZING, now, "analyzing")
        if self.light_timeout_s is not None:
            self._light_wait_since = now                          # Hub가 켬을 보내고 답이 오면 light_confirmed()
            return
        self._settle_until = now + self.cfg.light_settle_s
        if self.cfg.light_settle_s <= 0:
            self._begin_inspection(now)

    def _begin_inspection(self, now: float) -> None:
        cid = self._next_id
        self._next_id = (self._next_id + 1) % (MAX_SEQ + 1)
        self._settle_until = None
        self._light_wait_since = None
        self._inspection = Inspection(self.nodes, cid, now, self.confirm_timeout_s, self.max_evidence_age_ms,
                                      window_s=self.cfg.analysis_s)

    def _finish_inspection(self, outcome: InspectionOutcome, now: float) -> None:
        assert self._inspection is not None
        self._outcome_id = self._inspection.confirm_id
        self._inspection = None
        if outcome.kind == VerdictKind.UNKNOWN:
            # 카메라 확인 불가(fault·무응답·시간 초과)는 통과로 처리한다 (2026-12-05 팀 결정, 시연용 임의 수정).
            # 원칙은 '확인 불가 = 차단'이다. 현장 실측 테스트에서 확인 불가가 잦아 시연 흐름을 보려고 둔 임시 처리이며,
            # 실제 운영 전에는 반드시 이 변환을 지워 차단(UNKNOWN)으로 되돌린다 (docs/FSM_FLOW.md 시연용 임의 수정).
            # 대가: 카메라가 전부 고장·끊김이어도 검사 없이 통과한다. 빠진 카메라는 사유로 C 로그에만 남는다
            outcome = InspectionOutcome(VerdictKind.EMPTY, "confirmed_without_" + "_".join(outcome.unknown_nodes),
                                        (), outcome.unknown_nodes)
        self._outcome = outcome
        if outcome.kind == VerdictKind.EMPTY:
            self.failures = 0
            self._go(_S.SAFE, now, outcome.reason)            # confirmed 또는 confirmed_without_<노드>
            return
        self.failures += 1
        if self.failures >= self.cfg.max_retries:
            self._go(_S.ALERT, now, "retries_exhausted", keep_outcome=True)   # 2차 분석에서도 사람 감지
        else:
            self._go(_S.WARNING, now, outcome.reason, keep_outcome=True)

    def _reset(self, now: float, reason: str = "standby") -> None:
        """처음으로 (대기 화면). 입고 안내 완료, 호출 완료, 첫 화면으로, 무조작, admin_reset, 조명 확인 실패(light_failed)."""
        self.failures = 0
        self._plate = None
        self._inspection = None
        self._outcome = None
        self._outcome_id = None
        self._go(self.home, now, reason)

    def _go(self, step: WizardStep, now: float, reason: str, keep_outcome: bool = False) -> None:
        if step != _S.ANALYZING:
            self._inspection = None
            self._settle_until = None
            self._light_wait_since = None
        if not keep_outcome and step not in (_S.ANALYZING, _S.SAFE, _S.INBOUND):
            self._outcome = self._outcome_id = None                # 결과와 무관한 단계(인사·SOS 등)에서는 지운다
        self.current = step
        self.token += 1
        self._entered_at = now
        self._reason = reason

    def _compose(self, live: Verdict, now: float) -> Verdict:
        step, out = self.current, self._outcome
        if step in (_S.SAFE, _S.INBOUND):
            kind, reason = VerdictKind.EMPTY, "confirmed"
        elif step in (_S.WARNING, _S.Q1) and out is not None:   # 분석 결과에 고정 (I6)
            kind, reason = out.kind, out.reason
        elif step in (_S.ALERT, _S.MANAGER):
            # 감지로 끝났으면 OCCUPIED를 유지해 가장 확실한 정보를 보여 준다. 그 밖(SOS)은 UNKNOWN
            kind = VerdictKind.OCCUPIED if out is not None and out.kind == VerdictKind.OCCUPIED else VerdictKind.UNKNOWN
            reason = self._reason
        else:                                                     # 대기·인사·분석 중
            kind, reason = VerdictKind.CHECKING, self._reason
        show_nodes = step in (_S.WARNING, _S.Q1, _S.ALERT, _S.MANAGER) and out is not None
        info = WizardInfo(
            step=step,
            token=self.token,
            permit=step == _S.INBOUND and self._reason == "inbound_go",    # I1: 번호 입력을 마친 뒤에만
            failures=self.failures,
            max_retries=self.cfg.max_retries,
            reason=self._reason,
            occupied_nodes=out.occupied_nodes if show_nodes else (),
            unknown_nodes=out.unknown_nodes if show_nodes else (),
            actions=tuple(a.value for a in self._buttons()),
            plate=self._plate if step == _S.INBOUND and self._reason == "inbound_go" else None,
        )
        return Verdict(kind, reason, live.nodes, self.confirm_id, now, wizard=info)

    def _buttons(self) -> tuple[WizardAction, ...]:
        if self.current == _S.INBOUND and self._reason != "plate_input":
            return ()                                             # 입고 진행 안내 중에는 버튼 없음
        if self.greeting:
            return (_A.ANALYZE,)                                  # 인사 화면: 화면은 빈 곳을 눌러도 analyze를 보낸다
        return _BUTTONS[self.current]
