"""판정 Pi(C) -> 출력 Pi(D) 상태 메시지 규격 v1 (docs/UI_SCREEN.md §3).

C의 상태 서버가 만들고, D의 출력 프로그램이 해석한다. 화면 JS도 같은 JSON을 읽는다.
**형식은 이 파일에만 둔다.** 만드는 쪽과 읽는 쪽이 같은 코드를 쓰게 하기 위해서다.

    display   화면(JS)이 그린다       level · color · title · message · action
    voice     음성 출력이 재생한다     name · seq   (seq가 바뀔 때만 재생)
    signal    신호등 출력이 내보낸다   light · permit

출력은 자기 블록만 보고, 판정(verdict)이나 카메라별 상태(nodes)로 다시 계산하지 않는다.

안전 규칙은 해석할 때도 검사한다(from_json). 어긋난 메시지는 ContractError가 되고, D는 그것을
"받지 못한 것"과 같이 빨간 표시로 처리한다:
    - 초록(IDLE)은 판정이 EMPTY일 때만, 운행 허가(permit)는 EMPTY이고 초록일 때만
    - 화면 level과 color, 신호등 light는 서로 맞아야 한다 (IDLE=green, WARNING=yellow, BLOCKED=red, OFF=off)
    - wizard 블록이 있으면(터치 위저드, docs/SCENARIOS.md): 초록은 SAFE·INBOUND에서만, 허가는 INBOUND(번호 입력 뒤)에서만, 꺼짐은 STANDBY·WELCOME에서만
    - 신호등 끔(off)은 위저드 대기 화면(STANDBY)에서만. 끔은 허가가 아니다 (permit=false)

wizard는 선택 블록이다 (없으면 null). 버전은 그대로 1: 예전 D는 모르는 필드를 무시한다.
wizard.evidence(선택, 기본 [])는 탐지 근거 사진 주소 목록이다 (C의 /api/evidence/...). 판정과 관계없는 표시용이다.
wizard.exit_count(선택, 기본 null)는 RGB 하차 인원이다 (hub/exit_count.py, docs/RGB_EXIT_COUNT.md). 표시용이며 null = 모름.
wizard.recap(선택)은 측면 하차 장면의 인원(문 열릴 때 보인 최소 인원)과 사진 주소 목록이다 (C의 /api/recap/...). 화면 참고용이다.
wizard.occupant_count(선택, 기본 null)는 진입 때 창문을 내리고 센 탑승 인원, wizard.entry(선택, 기본 null)는
진입 확인 단계 이름이다 (psafe_v3, 확장이 없으면 늘 null). 표시용이다.
wizard.exit_gap(선택, 기본 null)은 측면이 본 인원 - RGB 하차 인원 (1 이상일 때만). "남은 사람이 있을 수 있음" 참고 경고용이다.
"""

import json
from dataclasses import dataclass
from typing import Any

VERSION = 1

LEVEL_COLORS: dict[str, str] = {"IDLE": "green", "WARNING": "yellow", "BLOCKED": "red", "OFF": "off"}
ACTIONS: tuple[str | None, ...] = (None, "check_inside", "call_admin")
VERDICT_KINDS = ("EMPTY", "OCCUPIED", "CHECKING", "UNKNOWN")
ROLES = ("interior", "exterior")
WIZARD_STEPS = ("STANDBY", "WELCOME", "ANALYZING", "SAFE", "INBOUND", "WARNING", "Q1", "WARN_UNKNOWN",
                "ALERT", "MANAGER")
WIZARD_ACTIONS = ("start", "analyze", "exited", "recheck", "home", "proceed", "inbound", "sos", "admin_reset")
WIZARD_GREEN = ("SAFE", "INBOUND")
WIZARD_OFF = ("STANDBY", "WELCOME")
EVIDENCE_PREFIX = "/api/evidence/"     # wizard.evidence 항목은 C의 이 경로만 (화면이 다른 곳을 불러오지 않게)
RECAP_PREFIX = "/api/recap/"
# 진입 확인 단계 (psafe_v3 entry.py와 같다). 대기 -> 문 열림 -> 창문 안내 -> 세는 중 -> 셈 끝 / 미확인
ENTRY_STEPS = ("idle", "arrived", "prompt", "counting", "counted", "unverified")

# D가 스스로 만드는 표시 (C의 메시지가 없을 때). 화면 JS도 같은 문구를 쓴다 (UI_SCREEN §4).
FAILSAFE_VOICE = "link_lost"


class ContractError(ValueError):
    """규격에 맞지 않는 메시지."""


@dataclass(frozen=True, slots=True)
class Display:
    level: str
    color: str
    title: str
    message: str
    action: str | None = None


@dataclass(frozen=True, slots=True)
class Voice:
    name: str | None      # 재생할 녹음 이름. None = 말하지 않음
    seq: int              # 새로 말해야 할 때마다 C가 1씩 올린다


@dataclass(frozen=True, slots=True)
class Signal:
    light: str            # green | yellow | red | off (위저드 대기 화면에서만)
    permit: bool          # 운행 허가 (모의 운행 제한 신호). EMPTY + green일 때만 True


@dataclass(frozen=True, slots=True)
class NodeInfo:
    name: str
    role: str                         # interior | exterior
    alive: bool
    state: str | None                 # 카메라 Pi의 FSM 상태. 무응답이면 None
    count: int
    reason: str
    evidence_age_ms: float | None


@dataclass(frozen=True, slots=True)
class Estimate:
    interior: int | None              # 내부 인원 추정 (표시 전용). 모르면 None
    exterior: int | None              # 외부 인원 추정 (표시 전용). 모르면 None


@dataclass(frozen=True, slots=True)
class RecapMsg:
    count: int | None                  # 수신한 측면 노드 인원의 합 (넉넉하게 센다). 수신 전에는 None
    photos: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class WizardMsg:
    """터치 위저드 (C의 WizardInfo). 화면은 actions의 버튼만 그리고, 누를 때 token을 함께 보낸다."""
    step: str
    token: int
    failures: int
    max_retries: int
    reason: str
    actions: tuple[str, ...] = ()
    occupied_nodes: tuple[str, ...] = ()
    unknown_nodes: tuple[str, ...] = ()
    evidence: tuple[str, ...] = ()    # 탐지 근거 사진 주소 ("/api/evidence/<검사번호>/<노드>/<번호>")
    exit_count: int | None = None     # RGB 하차 인원 (표시 전용, "출입문 하차 감지 N명"). 모르면 None = 표시 안 함
    recap: RecapMsg | None = None     # 측면 하차 장면 요약 (인원·사진). 기능이 꺼져 있거나 세션 밖이면 None
    exit_gap: int | None = None       # 측면이 본 인원 - RGB 하차 인원 (>= 1일 때만). 그 밖에는 None = 경고 없음
    occupant_count: int | None = None  # 진입 확인의 탑승 인원 N (psafe_v3). 모르면 None
    entry: str | None = None           # 진입 확인 단계 (psafe_v3). 없으면 None
    plate: str | None = None           # 입력한 차량 번호 (INBOUND 입고 진행 안내 때만). 기록하지 않는다


@dataclass(frozen=True, slots=True)
class StateMessage:
    seq: int
    sent_at: str                      # ISO 8601, C의 벽시계. 표시용 ("마지막 갱신")
    state: str                        # C 출력 FSM의 상태 이름 (디버그용)
    display: Display
    voice: Voice
    signal: Signal
    verdict_kind: str
    verdict_reason: str
    nodes: tuple[NodeInfo, ...] = ()
    estimate: Estimate = Estimate(None, None)
    wizard: WizardMsg | None = None

    def __post_init__(self) -> None:
        check(self)


def check(m: StateMessage) -> None:
    """안전 규칙과 값의 범위를 검사한다. 만들 때(C)와 읽을 때(D) 모두 쓴다."""
    d, s = m.display, m.signal
    if d.level not in LEVEL_COLORS:
        raise ContractError(f"display.level: {d.level!r}")
    if d.color != LEVEL_COLORS[d.level]:
        raise ContractError(f"display.color {d.color!r} does not match level {d.level}")
    if s.light != d.color:
        raise ContractError(f"signal.light {s.light!r} does not match display.color {d.color!r}")
    if d.action not in ACTIONS:
        raise ContractError(f"display.action: {d.action!r}")
    if m.verdict_kind not in VERDICT_KINDS:
        raise ContractError(f"verdict.kind: {m.verdict_kind!r}")
    if s.light == "green" and m.verdict_kind != "EMPTY":
        raise ContractError("green is only allowed with verdict EMPTY")
    if s.permit and not (s.light == "green" and m.verdict_kind == "EMPTY"):
        raise ContractError("signal.permit is only allowed with light=green and verdict EMPTY")
    for n in m.nodes:
        if n.role not in ROLES:
            raise ContractError(f"nodes[{n.name}].role: {n.role!r}")
    w = m.wizard
    if w is not None:
        if w.step not in WIZARD_STEPS:
            raise ContractError(f"wizard.step: {w.step!r}")
        if w.token < 0:
            raise ContractError("wizard.token must be >= 0")
        if any(a not in WIZARD_ACTIONS for a in w.actions):
            raise ContractError(f"wizard.actions: {w.actions!r}")
        if s.light == "green" and w.step not in WIZARD_GREEN:
            raise ContractError(f"green is only allowed in wizard steps {WIZARD_GREEN}, got {w.step}")
        if s.permit and w.step != "INBOUND":
            raise ContractError("signal.permit is only allowed in wizard step INBOUND (after the plate is entered)")
        if w.plate is not None and w.step != "INBOUND":
            raise ContractError("wizard.plate is only allowed in wizard step INBOUND")
        if w.exit_count is not None and w.exit_count < 0:
            raise ContractError(f"wizard.exit_count must be >= 0 or null, got {w.exit_count}")
        if w.occupant_count is not None and not 0 <= w.occupant_count <= 99:
            raise ContractError(f"wizard.occupant_count must be in [0, 99] or null, got {w.occupant_count}")
        if w.entry is not None and w.entry not in ENTRY_STEPS:
            raise ContractError(f"wizard.entry must be one of {ENTRY_STEPS} or null, got {w.entry!r}")
        if w.exit_gap is not None and w.exit_gap < 1:
            raise ContractError(f"wizard.exit_gap must be >= 1 or null, got {w.exit_gap}")
        if w.recap is not None:
            count = w.recap.count
            if count is not None and (type(count) is not int or not 0 <= count <= 99):
                raise ContractError("wizard.recap.count must be null or an int in [0, 99]")
            if any(not isinstance(p, str) or not p.startswith(RECAP_PREFIX) for p in w.recap.photos):
                raise ContractError(f"wizard.recap.photos must start with {RECAP_PREFIX}")
        if any(not e.startswith(EVIDENCE_PREFIX) for e in w.evidence):
            raise ContractError(f"wizard.evidence must start with {EVIDENCE_PREFIX}: {w.evidence!r}")
    if s.light == "off" and (w is None or w.step not in WIZARD_OFF):
        raise ContractError(f"light off is only allowed in wizard steps {WIZARD_OFF}")


# ---- JSON ------------------------------------------------------------------

def to_dict(m: StateMessage) -> dict[str, Any]:
    d, v, s, e = m.display, m.voice, m.signal, m.estimate
    return {
        "v": VERSION,
        "seq": m.seq,
        "sent_at": m.sent_at,
        "state": m.state,
        "display": {"level": d.level, "color": d.color, "title": d.title, "message": d.message, "action": d.action},
        "voice": {"name": v.name, "seq": v.seq},
        "signal": {"light": s.light, "permit": s.permit},
        "verdict": {"kind": m.verdict_kind, "reason": m.verdict_reason},
        "nodes": [
            {"name": n.name, "role": n.role, "alive": n.alive, "state": n.state, "count": n.count,
             "reason": n.reason, "evidence_age_ms": n.evidence_age_ms}
            for n in m.nodes
        ],
        "estimate": {"interior": e.interior, "exterior": e.exterior},
        "wizard": None if m.wizard is None else {
            "step": m.wizard.step, "token": m.wizard.token, "failures": m.wizard.failures,
            "max_retries": m.wizard.max_retries, "reason": m.wizard.reason, "actions": list(m.wizard.actions),
            "occupied_nodes": list(m.wizard.occupied_nodes), "unknown_nodes": list(m.wizard.unknown_nodes),
            "evidence": list(m.wizard.evidence), "exit_count": m.wizard.exit_count,
            "exit_gap": m.wizard.exit_gap,
            **({} if m.wizard.occupant_count is None and m.wizard.entry is None else
               {"occupant_count": m.wizard.occupant_count, "entry": m.wizard.entry}),
            **({} if m.wizard.recap is None else
               {"recap": {"count": m.wizard.recap.count, "photos": list(m.wizard.recap.photos)}}),
            **({} if m.wizard.plate is None else {"plate": m.wizard.plate}),
        },
    }


def to_json(m: StateMessage) -> str:
    """한 줄 JSON (SSE data 한 줄)."""
    return json.dumps(to_dict(m), ensure_ascii=False, separators=(",", ":"))


def from_json(text: str | bytes) -> StateMessage:
    """JSON -> StateMessage. 형식·버전·안전 규칙이 어긋나면 ContractError. 모르는 필드는 무시한다."""
    try:
        o = json.loads(text)
    except (ValueError, UnicodeDecodeError) as e:
        raise ContractError(f"not JSON: {e}") from None
    if not isinstance(o, dict):
        raise ContractError("not an object")
    if o.get("v") != VERSION:
        raise ContractError(f"version {o.get('v')!r} != {VERSION}")
    try:
        d, v, s, vd, e = (_obj(o, k) for k in ("display", "voice", "signal", "verdict", "estimate"))
        return StateMessage(
            seq=_int(o["seq"]),
            sent_at=_str(o["sent_at"]),
            state=_str(o["state"]),
            display=Display(_str(d["level"]), _str(d["color"]), _str(d["title"]), _str(d["message"]),
                            _opt(d.get("action"), str)),
            voice=Voice(_opt(v.get("name"), str), _int(v["seq"])),
            signal=Signal(_str(s["light"]), _bool(s["permit"])),
            verdict_kind=_str(vd["kind"]),
            verdict_reason=_str(vd["reason"]),
            nodes=tuple(
                NodeInfo(_str(n["name"]), _str(n["role"]), _bool(n["alive"]), _opt(n.get("state"), str),
                         _int(n["count"]), _str(n["reason"]), _opt_num(n.get("evidence_age_ms")))
                for n in _list(o.get("nodes", []))
            ),
            estimate=Estimate(_opt(e.get("interior"), int), _opt(e.get("exterior"), int)),
            wizard=_wizard(o.get("wizard")),
        )
    except (KeyError, TypeError) as e:
        raise ContractError(f"bad field: {e}") from None


def _wizard(w: Any) -> WizardMsg | None:
    if w is None:
        return None
    if not isinstance(w, dict):
        raise TypeError("wizard must be an object")
    recap = None
    if w.get("recap") is not None:
        r = _obj(w, "recap")
        recap = RecapMsg(_opt(r["count"], int), tuple(_str(p) for p in _strs(r["photos"])))
    return WizardMsg(
        _str(w["step"]), _int(w["token"]), _int(w["failures"]), _int(w["max_retries"]), _str(w["reason"]),
        tuple(_str(a) for a in _strs(w.get("actions", []))),
        tuple(_str(a) for a in _strs(w.get("occupied_nodes", []))),
        tuple(_str(a) for a in _strs(w.get("unknown_nodes", []))),
        tuple(_str(a) for a in _strs(w.get("evidence", []))),
        _opt(w.get("exit_count"), int),
        recap,
        _opt(w.get("exit_gap"), int),
        _opt(w.get("occupant_count"), int),
        _opt(w.get("entry"), str),
        _opt(w.get("plate"), str),
    )


def _strs(x: Any) -> list:
    if not isinstance(x, list):
        raise TypeError("expected a list")
    return x


def _obj(o: dict, key: str) -> dict:
    x = o[key]
    if not isinstance(x, dict):
        raise TypeError(f"{key} must be an object")
    return x


def _list(x: Any) -> list:
    if not isinstance(x, list):
        raise TypeError("nodes must be a list")
    return [n if isinstance(n, dict) else _raise("node must be an object") for n in x]


def _str(x: Any) -> str:
    return x if isinstance(x, str) else _raise(f"expected string, got {x!r}")


def _int(x: Any) -> int:
    return x if isinstance(x, int) and not isinstance(x, bool) else _raise(f"expected int, got {x!r}")


def _bool(x: Any) -> bool:
    return x if isinstance(x, bool) else _raise(f"expected bool, got {x!r}")


def _opt(x: Any, t: type) -> Any:
    if x is None:
        return None
    return _int(x) if t is int else _str(x)


def _opt_num(x: Any) -> float | None:
    if x is None:
        return None
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        _raise(f"expected number, got {x!r}")
    return float(x)


def _raise(msg: str):
    raise TypeError(msg)
