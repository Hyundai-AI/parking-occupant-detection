"""D 화면의 터치 위저드: 상태 JSON wizard 블록(contract), 출력 FSM 매핑, 예시 JSON, 화면 JS(node로 실행)."""

import json
import re
import shutil
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from psafe.common.packets import State
from psafe.common.verdict import NodeView, Verdict, VerdictKind, WizardInfo, WizardStep
from psafe.ui.contract import (
    WIZARD_ACTIONS, WIZARD_STEPS, ContractError, Display, Signal, StateMessage, Voice, WizardMsg,
    from_json, to_json,
)
from psafe.ui.output_fsm import OutputFsm, OutState
from psafe.ui.samples import sample_messages
from psafe.ui.state_server import compose

SCREEN = Path("web/screen")
APP_JS = (SCREEN / "app.js").read_text(encoding="utf-8")
NODES = (NodeView("A", True, State.CLEAR, 0, "clear", 200.0, None),)


def info(step, permit=False, actions=()):
    return WizardInfo(step, 3, permit, 0, 3, "r", (), (), actions)


def msg(light, kind, step, permit=False):
    level = {"green": "IDLE", "yellow": "WARNING", "red": "BLOCKED", "off": "OFF"}[light]
    return StateMessage(1, "t", "S", Display(level, light, "t", "m"), Voice(None, 0), Signal(light, permit),
                        kind, "r", (), wizard=WizardMsg(step, 3, 0, 3, "r"))


# ---- contract ------------------------------------------------------------------

def test_wizard_block_round_trips():
    m = replace(msg("green", "EMPTY", "PASS_Q2"),
                wizard=WizardMsg("PASS_Q2", 9, 0, 3, "confirmed", ("q2_yes", "q2_no"), ("B",), ()))
    back = from_json(to_json(m))
    assert back.wizard == m.wizard


def test_old_message_without_wizard_still_valid():
    o = json.loads(to_json(msg("yellow", "CHECKING", "Q1")))
    del o["wizard"]
    assert from_json(json.dumps(o)).wizard is None


@pytest.mark.parametrize("light, kind, step, permit", [
    ("green", "EMPTY", "Q1", False),            # 검사 전 초록 금지 (I1)
    ("green", "EMPTY", "WARN_OCCUPIED", False),
    ("green", "EMPTY", "PASS_Q2", True),        # 허가는 PERMIT에서만
    ("yellow", "CHECKING", "NOPE", False),      # 모르는 단계
    ("off", "CHECKING", "Q1", False),           # 신호등 끔은 대기 화면에서만
    ("off", "CHECKING", "DETECTING", False),
])
def test_contract_rejects_wizard_rule_violations(light, kind, step, permit):
    with pytest.raises(ContractError):
        msg(light, kind, step, permit)


def test_light_off_only_on_standby_and_never_without_wizard():
    assert msg("off", "CHECKING", "STANDBY").signal.light == "off"
    with pytest.raises(ContractError, match="off"):
        StateMessage(1, "t", "S", Display("OFF", "off", "t", "m"), Voice(None, 0), Signal("off", False), "CHECKING", "r")


def test_contract_rejects_unknown_action():
    with pytest.raises(ContractError, match="actions"):
        replace(msg("yellow", "CHECKING", "Q1"), wizard=WizardMsg("Q1", 1, 0, 3, "q1", ("launch",)))


# ---- 출력 FSM -------------------------------------------------------------------

EXPECTED = {   # 위저드 단계 -> (판정 종류, 화면 색, 운행 허가)
    WizardStep.STANDBY: (VerdictKind.CHECKING, "off", False),        # 대기: 신호등 끔 (초록 아님, I1)
    WizardStep.Q1: (VerdictKind.CHECKING, "yellow", False),
    WizardStep.STAY: (VerdictKind.CHECKING, "yellow", False),
    WizardStep.DETECTING: (VerdictKind.CHECKING, "yellow", False),
    WizardStep.PASS_Q2: (VerdictKind.EMPTY, "green", False),
    WizardStep.Q3: (VerdictKind.CHECKING, "yellow", False),
    WizardStep.PERMIT: (VerdictKind.EMPTY, "green", True),
    WizardStep.CANCELLED: (VerdictKind.CHECKING, "yellow", False),
    WizardStep.WARN_OCCUPIED: (VerdictKind.OCCUPIED, "red", False),   # 기존 OCCUPIED(노랑)가 아니라 빨강 (SCENARIOS §1)
    WizardStep.WARN_UNKNOWN: (VerdictKind.UNKNOWN, "red", False),
    WizardStep.CALL_ADMIN: (VerdictKind.OCCUPIED, "red", False),
    WizardStep.ADMIN_WAIT: (VerdictKind.OCCUPIED, "red", False),
}


@pytest.mark.parametrize("step", list(WizardStep))
def test_output_fsm_maps_wizard_step(step):
    kind, color, permit = EXPECTED[step]
    v = Verdict(kind, "r", NODES, None, 0.0, wizard=info(step, permit=step == WizardStep.PERMIT))
    frame = OutputFsm().step(v, 0.0)
    assert (frame.state, frame.display.color, frame.permit) == (OutState(step.value), color, permit)
    m = compose(frame, v, 1, "t")
    assert m.wizard.step == step.value                                         # 규격 검사 통과


def test_permit_needs_wizard_permit_not_just_empty():
    # 판정이 EMPTY여도 위저드가 허가를 내지 않았으면(PASS_Q2) 허가 없음
    v = Verdict(VerdictKind.EMPTY, "confirmed", NODES, None, 0.0, wizard=info(WizardStep.PASS_Q2))
    assert OutputFsm().step(v, 0.0).permit is False


def test_shutdown_overrides_wizard():
    v = Verdict(VerdictKind.UNKNOWN, "shutdown", NODES, None, 0.0, wizard=info(WizardStep.PERMIT, permit=True))
    assert OutputFsm().step(v, 0.0).state == OutState.SHUTDOWN


def test_samples_buttons_match_real_wizard_fsm():
    from psafe.hub.wizard import _BUTTONS
    for name, m in sample_messages().items():
        if m.wizard is not None:
            assert m.wizard.actions == tuple(a.value for a in _BUTTONS[WizardStep(m.wizard.step)]), name


def test_app_js_wizard_constants_match_contract():
    for const, values in (("WIZARD_STEPS", WIZARD_STEPS), ("WIZARD_ACTIONS", WIZARD_ACTIONS)):
        m = re.search(rf"const {const} = \[([^\]]*)\];", APP_JS)
        assert tuple(a.strip().strip('"') for a in m.group(1).split(",")) == values


# ---- 화면 JS (node) --------------------------------------------------------------

NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="node가 없으면 화면 JS 실행 시험을 건너뛴다")


def run_js(body: str):
    """app.js를 node 모듈로 불러 body를 실행하고, out에 넣은 값을 JSON으로 받는다."""
    code = (f"const S = require({json.dumps(str((SCREEN / 'app.js').resolve()))});\n"
            f"(async () => {{ const out = {{}}; {body}\n console.log(JSON.stringify(out)); }})();")
    r = subprocess.run([NODE, "-e", code], capture_output=True, text=True, encoding="utf-8", timeout=20)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout.strip().splitlines()[-1])


@needs_node
def test_js_validates_wizard_samples_and_rejects_tampering():
    files = {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in (SCREEN / "samples").glob("wizard_*.json")}
    assert len(files) == 14
    out = run_js(f"""
      const files = {json.dumps(files)};
      out.ok = Object.values(files).map((m) => S.validate(m));
      const q1 = JSON.parse(JSON.stringify(files.wizard_q1));
      q1.display = {{ level: "IDLE", color: "green", title: "t", message: "m", action: null }};
      q1.signal = {{ light: "green", permit: false }}; q1.verdict.kind = "EMPTY";
      out.green_q1 = S.validate(q1);
      const p2 = JSON.parse(JSON.stringify(files.wizard_pass_q2)); p2.signal.permit = true;
      out.permit_q2 = S.validate(p2);
      const bad = JSON.parse(JSON.stringify(files.wizard_q1)); bad.wizard.actions = ["launch"];
      out.bad_action = S.validate(bad);
    """)
    assert out["ok"] == [None] * 14
    assert out["green_q1"] and out["permit_q2"] and out["bad_action"]


@needs_node
def test_js_buttons_follow_actions_and_hide_on_fault():
    warn_unknown = json.loads((SCREEN / "samples/wizard_warn_unknown.json").read_text(encoding="utf-8"))
    q1 = json.loads((SCREEN / "samples/wizard_q1.json").read_text(encoding="utf-8"))
    out = run_js(f"""
      out.q1 = S.wizardButtons({{ kind: "message", msg: {json.dumps(q1)} }}).map((b) => [b.action, b.text]);
      out.unknown = S.wizardButtons({{ kind: "message", msg: {json.dumps(warn_unknown)} }}).map((b) => b.text);
      out.fault = S.wizardButtons({{ kind: "fault", reason: "link_lost" }});
    """)
    assert out["q1"] == [["q1_yes", "예, 모두 내렸습니다"], ["q1_no", "아니오"]]
    assert out["unknown"] == ["예, 다시 확인합니다", "아니오"]                  # 확인 불가 화면의 재검사 문구
    assert out["fault"] == []                                                    # 연결이 끊기면 버튼 없음 (I7)


@needs_node
def test_js_evidence_only_from_c_and_only_on_warn_screens():
    warn = json.loads((SCREEN / "samples/wizard_warn_occupied.json").read_text(encoding="utf-8"))
    out = run_js(f"""
      const warn = {json.dumps(warn)};
      warn.wizard.evidence = ["/api/evidence/70/A/0", "/api/evidence/70/A/1"];
      out.valid = S.validate(warn);
      out.warn = S.wizardEvidence(warn.wizard);
      out.admin = S.wizardEvidence(Object.assign({{}}, warn.wizard, {{ step: "CALL_ADMIN" }}));
      out.q2 = S.wizardEvidence(Object.assign({{}}, warn.wizard, {{ step: "PASS_Q2" }}));
      out.old = S.wizardEvidence(Object.assign({{}}, warn.wizard, {{ evidence: undefined }}));
      const evil = JSON.parse(JSON.stringify(warn)); evil.wizard.evidence = ["http://evil.example/x.jpg"];
      out.evil = S.validate(evil);
    """)
    assert out["valid"] is None
    assert out["warn"] == out["admin"] == ["/api/evidence/70/A/0", "/api/evidence/70/A/1"]
    assert out["q2"] == [] and out["old"] == []                                  # 통과 화면·예전 C: 사진 없음
    assert out["evil"] == "wizard.evidence"                                      # C 밖 주소는 메시지 자체를 거부


@needs_node
def test_js_evidence_banner_key_is_inspection_and_cameras():
    # 배너는 검사 번호마다 한 번 자동으로 열린다 (같은 검사의 늦은 사진으로 다시 열리지 않게). 캡션은 카메라 이름
    out = run_js("""
      out.one = S.evidenceInfo(["/api/evidence/70/B/0"]);
      out.late = S.evidenceInfo(["/api/evidence/70/B/0", "/api/evidence/70/A/0", "/api/evidence/70/B/1"]);
      out.next = S.evidenceInfo(["/api/evidence/71/A/0"]);
      out.none = S.evidenceInfo([]);
      out.bad = S.evidenceInfo(["/api/evidence/x/A/0"]);
    """)
    assert out["one"] == {"cid": "70", "nodes": ["B"]}
    assert out["late"] == {"cid": "70", "nodes": ["B", "A"]}                     # 같은 검사 -> 같은 키
    assert out["next"]["cid"] == "71"                                            # 재검사 -> 새 키 (다시 연다)
    assert out["none"] is None and out["bad"] is None


def test_contract_rejects_foreign_evidence_url():
    m = msg("red", "OCCUPIED", "WARN_OCCUPIED")
    ok = replace(m, wizard=replace(m.wizard, evidence=("/api/evidence/1/A/0",)))
    assert from_json(to_json(ok)).wizard.evidence == ("/api/evidence/1/A/0",)
    with pytest.raises(ContractError, match="evidence"):                          # 만드는 쪽(C)에서 거부
        replace(m, wizard=replace(m.wizard, evidence=("http://evil/x.jpg",)))
    with pytest.raises(ContractError, match="evidence"):
        from_json(to_json(ok).replace("/api/evidence/1/A/0", "http://evil/x.jpg"))   # 읽는 쪽(D)에서도 거부


def test_contract_carries_lock_and_time_left():
    m = msg("yellow", "CHECKING", "STAY")
    locked = replace(m, wizard=replace(m.wizard, actions=("home",), locked=True, expires_in=7))
    back = from_json(to_json(locked)).wizard
    assert (back.locked, back.expires_in) == (True, 7)
    old = to_json(m).replace(',"locked":false,"expires_in":null', "")         # 예전 C: 두 키가 없다
    assert "locked" not in old and from_json(old).wizard.locked is False and from_json(old).wizard.expires_in is None
    with pytest.raises(ContractError, match="expires_in"):
        replace(m, wizard=replace(m.wizard, expires_in=-1))
    with pytest.raises((TypeError, ContractError)):
        from_json(to_json(locked).replace('"locked":true', '"locked":"yes"'))


def test_state_server_rounds_time_left_up():
    fsm = OutputFsm()
    for left, shown in ((7.0, 7), (6.2, 7), (0.05, 1), (0.0, 0), (None, None)):
        v = Verdict(VerdictKind.CHECKING, "not_ready", NODES, None, 0.0,
                    wizard=WizardInfo(WizardStep.STAY, 3, False, 0, 3, "not_ready", (), (), ("home",),
                                      locked=True, expires_in=left))
        m = compose(fsm.step(v, 0.0), v, 1, "t")
        assert (m.wizard.locked, m.wizard.expires_in) == (True, shown)


def test_admin_wait_after_unclosed_session_says_why():
    def look(reason):
        v = Verdict(VerdictKind.UNKNOWN, reason, NODES, None, 0.0,
                    wizard=WizardInfo(WizardStep.ADMIN_WAIT, 3, False, 0, 3, reason, (), (), ("home",), locked=True))
        return OutputFsm().step(v, 0.0).display
    assert look("unclosed_loop").message == "확인이 끝나지 않았습니다."
    assert look("sos").message == "차량 근처에서 기다려 주십시오."
    assert look("unclosed_loop").color == "red"


@needs_node
def test_js_lock_labels_countdown_and_validation():
    stay = json.loads((SCREEN / "samples" / "wizard_stay_locked.json").read_text(encoding="utf-8"))
    plain = json.loads((SCREEN / "samples" / "wizard_stay.json").read_text(encoding="utf-8"))
    out = run_js(f"""
      const L = {json.dumps(stay)}, P = {json.dumps(plain)};
      const btn = (m) => S.wizardButtons({{ kind: "message", msg: m }}).map((b) => [b.action, b.text]);
      out.locked = btn(L); out.plain = btn(P);
      const W = (o) => Object.assign({{}}, L.wizard, o);
      out.cd = [W({{}}), W({{ expires_in: 11 }}), W({{ expires_in: 0 }}), W({{ locked: false, expires_in: 3 }}),
                W({{ expires_in: null }}), null].map(S.wizardCountdown);
      out.bad = [S.validate(Object.assign({{}}, L, {{ wizard: W({{ locked: "yes" }}) }})),
                 S.validate(Object.assign({{}}, L, {{ wizard: W({{ expires_in: -1 }}) }})),
                 S.validate(Object.assign({{}}, L, {{ wizard: W({{ expires_in: 1.5 }}) }}))];
      const old = Object.assign({{}}, L.wizard); delete old.locked; delete old.expires_in;
      out.old = S.validate(Object.assign({{}}, L, {{ wizard: old }}));
    """)
    assert out["locked"] == [["home", "처음부터 다시 확인"]]                      # 잠금 중 STAY home -> Q1
    assert out["plain"] == [["home", "처음으로"]]
    assert out["cd"] == ["7초 안에 선택하지 않으면 관리자 확인으로 넘어갑니다", "",
                         "곧 관리자 확인으로 넘어갑니다", "", "", ""]
    assert out["bad"] == ["wizard.locked", "wizard.expires_in", "wizard.expires_in"]
    assert out["old"] is None                                                   # 예전 C 메시지도 받는다


@needs_node
def test_js_request_wizard_sends_token_and_reports_result():
    out = run_js("""
      const calls = [];
      const reply = (status, body) => async (url, opt) => { calls.push([url, opt.body]); return { ok: status < 300, status, json: async () => body }; };
      out.accepted = await S.requestWizard(reply(200, { accepted: true }), "q1_yes", 4, 1000);
      out.ignored = await S.requestWizard(reply(200, { accepted: false }), "q1_yes", 4, 1000);
      out.busy = await S.requestWizard(reply(503, { accepted: false, reason: "busy" }), "q1_yes", 4, 1000);
      out.timeout = await S.requestWizard(() => new Promise(() => {}), "q1_yes", 4, 50);
      out.calls = calls;
    """)
    assert out["accepted"] == {"ok": True, "accepted": True, "reason": ""}
    assert out["ignored"]["ok"] is True and out["ignored"]["accepted"] is False     # 무시됨: 다시 누르라고 하지 않는다
    assert out["busy"]["ok"] is False and out["busy"]["reason"] == "busy"          # 503 -> "다시 눌러 주세요"
    assert out["timeout"] == {"ok": False, "accepted": False, "reason": "timeout"}
    assert out["calls"][0] == ["/api/wizard/q1_yes", '{"token":4}']


# ---- C 전체 경로: Hub(위저드) -> 상태 서버 -> /api/state ----------------------------

def test_state_server_publishes_wizard_block_from_real_hub():
    import urllib.request
    from psafe.common.clock import FakeClock, RealClock
    from psafe.common.transport import LoopbackNetwork
    from psafe.hub import Hub
    from psafe.hub.config import parse_hub_config
    from psafe.ui.state_server import StateServer

    cfg = parse_hub_config({"hub": {"bind": "c:5005", "nodes": [{"name": "A", "address": "a:1"}],
                                    "wizard": {"enabled": True}}, "outputs": []})
    hub = Hub(cfg, RealClock(), transport=LoopbackNetwork(FakeClock()).endpoint(("c", 5005)), outputs=[])
    hub.transport.open()
    server = StateServer(RealClock(), bind="127.0.0.1:0", submit_action=hub.submit_action)
    hub.outputs.append(server)
    server.open()
    try:
        hub.tick()
        with urllib.request.urlopen(f"http://127.0.0.1:{server.port}/api/state", timeout=2) as r:
            m = from_json(r.read())
        assert (m.wizard.step, m.wizard.actions, m.signal.light, m.signal.permit) == ("STANDBY", ("start",), "off", False)
    finally:
        server.close()


# ---- 대기 화면 · 단계별 문구 (출력 FSM) ---------------------------------------------

def _frame(step, kind, reason="r", failures=0, zone=None):
    w = WizardInfo(step, 3, step == WizardStep.PERMIT, failures, 3, reason, (), (), (), zone=zone)
    v = Verdict(kind, reason, NODES, None, 0.0, wizard=w)
    return compose(OutputFsm().step(v, 0.0), v, 1, "t")


def test_standby_screen_turns_light_off_without_voice():
    m = _frame(WizardStep.STANDBY, VerdictKind.CHECKING, "standby")
    assert (m.display.level, m.display.color, m.signal.light, m.signal.permit) == ("OFF", "off", "off", False)
    assert (m.display.title, m.voice.name) == ("기계식 주차장", None)


def test_texts_follow_ui_spec():
    t = lambda *a, **k: _frame(*a, **k).display                      # noqa: E731
    assert t(WizardStep.DETECTING, VerdictKind.CHECKING).title == "승강기 내부의 인원을 파악하고 있습니다"
    d = t(WizardStep.PASS_Q2, VerdictKind.EMPTY, "confirmed")
    assert (d.title, d.message) == ("사람이 감지되지 않았습니다!", "승강기 이용이 가능합니다!")
    d = t(WizardStep.WARN_OCCUPIED, VerdictKind.OCCUPIED, "person_B", failures=1)
    assert (d.title, d.message) == ("사람이 감지되었습니다!", "승강기 이용을 중단합니다.")
    assert t(WizardStep.STAY, VerdictKind.CHECKING).message == "사람이 있으면 이용할 수 없습니다."
    assert t(WizardStep.Q3, VerdictKind.CHECKING).title == "정말 주차를 취소하시겠습니까?"
    assert t(WizardStep.CANCELLED, VerdictKind.CHECKING).title == "주차를 취소하였습니다"
    assert t(WizardStep.CALL_ADMIN, VerdictKind.OCCUPIED, "retries_exhausted", failures=3).title == "SOS 관리자 호출하시겠습니까?"


@pytest.mark.parametrize("reason, title", [
    ("parking_search", "빈 주차 공간을 탐색 중입니다"),
    ("parking_go", "B2 구역으로 주차 진행하겠습니다"),
    ("parking_done", "B2 구역에 주차를 완료하였습니다"),
])
def test_permit_phases_show_parking_texts(reason, title):
    m = _frame(WizardStep.PERMIT, VerdictKind.EMPTY, reason, zone="B2")
    assert m.display.title == title and m.signal.light == "green" and m.signal.permit


def test_no_window_texts_and_short_messages():
    # 유리창을 내리는 절차는 없앴다: 어느 단계에도 유리창 문구·open_window가 없고, 설명은 한 줄로 짧게
    for step in WizardStep:
        kind = (VerdictKind.OCCUPIED if step in (WizardStep.WARN_OCCUPIED, WizardStep.CALL_ADMIN) else
                VerdictKind.EMPTY if step in (WizardStep.PASS_Q2, WizardStep.PERMIT) else VerdictKind.CHECKING)
        d = _frame(step, kind, "person_B", failures=2).display
        assert "유리창" not in d.title + d.message and d.action != "open_window"
        assert len(d.message) <= 30, (step, d.message)
    d = _frame(WizardStep.WARN_UNKNOWN, VerdictKind.UNKNOWN, "confirm_timeout", failures=1).display
    assert (d.color, d.action) == ("red", "check_inside")


def test_admin_texts_never_claim_a_real_call():
    for step, reason, n in ((WizardStep.CALL_ADMIN, "retries_exhausted", 3), (WizardStep.ADMIN_WAIT, "sos", 0)):
        d = _frame(step, VerdictKind.UNKNOWN, reason, failures=n).display
        assert "호출했습니다" not in d.message and d.action == "call_admin"   # 실제 알림 기능이 없다 (DEC-008)
    assert "3회" in _frame(WizardStep.CALL_ADMIN, VerdictKind.OCCUPIED, "retries_exhausted", failures=3).display.message


@needs_node
def test_js_layouts_prompts_and_buttons():
    load = lambda n: json.loads((SCREEN / f"samples/{n}.json").read_text(encoding="utf-8"))
    names = ["wizard_standby", "wizard_q1", "wizard_detecting", "wizard_pass_q2", "wizard_warn_occupied",
             "wizard_warn_unknown", "wizard_call_admin", "wizard_admin_wait", "wizard_q3", "wizard_stay"]
    files = {n: load(n) for n in names}
    out = run_js(f"""
      const F = {json.dumps(files)};
      const m = (x) => ({{ kind: "message", msg: x }});
      out.tap = Object.fromEntries(Object.entries(F).map(([k, v]) => [k, S.startTapToken(m(v))]));
      out.fault_tap = S.startTapToken({{ kind: "fault", reason: "link_lost" }});
      out.layout = Object.fromEntries(Object.entries(F).map(([k, v]) => [k, S.layoutOf(m(v))]));
      out.fault_layout = S.layoutOf({{ kind: "fault", reason: "link_lost" }});
      out.prompt = Object.fromEntries(Object.entries(F).map(([k, v]) => [k, S.wizardPrompt(m(v))]));
      out.buttons = Object.fromEntries(Object.entries(F).map(([k, v]) => [k, S.wizardButtons(m(v)).map((b) => b.text)]));
      out.health_ok = S.idleHealth(F.wizard_standby);
      const dead = JSON.parse(JSON.stringify(F.wizard_standby)); dead.nodes[0].alive = false;
      out.health_dead = S.idleHealth(dead);
    """)
    assert out["tap"]["wizard_standby"] == files["wizard_standby"]["wizard"]["token"]
    assert all(v is None for k, v in out["tap"].items() if k != "wizard_standby") and out["fault_tap"] is None
    assert out["layout"]["wizard_standby"] == "idle" and out["layout"]["wizard_detecting"] == "loading"
    assert out["layout"]["wizard_q1"] == "card" and out["fault_layout"] == "card"    # 연결 끊김은 빨간 카드 (로고 아님)
    assert out["prompt"]["wizard_pass_q2"] == "주차하시겠습니까?"
    assert out["prompt"]["wizard_warn_occupied"] == "사람이 모두 내렸습니까?" and out["prompt"]["wizard_q1"] == ""
    b = out["buttons"]
    assert b["wizard_warn_occupied"] == ["예, 모두 내렸습니다", "아니오"]
    assert b["wizard_warn_unknown"] == ["예, 다시 확인합니다", "아니오"]
    assert b["wizard_call_admin"] == ["예, 관리자를 호출합니다", "아니오, 처음으로"]
    assert b["wizard_admin_wait"] == ["처음으로 (시연용)"] and b["wizard_stay"] == ["처음으로"]
    assert b["wizard_q3"] == ["예, 취소합니다", "아니오, 다시 확인합니다"]
    assert out["health_ok"]["ok"] and out["health_ok"]["text"] == "정상 가동 중"
    assert not out["health_dead"]["ok"] and "A 무응답" in out["health_dead"]["text"]
