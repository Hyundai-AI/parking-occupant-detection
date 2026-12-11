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


def info(step, permit=False, actions=(), reason="r", plate=None):
    return WizardInfo(step, 3, permit, 0, 2, reason, (), (), actions, plate=plate)


def msg(light, kind, step, permit=False):
    level = {"green": "IDLE", "yellow": "WARNING", "red": "BLOCKED", "off": "OFF"}[light]
    return StateMessage(1, "t", "S", Display(level, light, "t", "m"), Voice(None, 0), Signal(light, permit),
                        kind, "r", (), wizard=WizardMsg(step, 3, 0, 3, "r"))


# ---- contract ------------------------------------------------------------------

def test_wizard_block_round_trips():
    m = replace(msg("green", "EMPTY", "INBOUND", permit=True),
                wizard=WizardMsg("INBOUND", 9, 0, 2, "inbound_go", (), ("B",), (), plate="12가3456"))
    back = from_json(to_json(m))
    assert back.wizard == m.wizard and back.wizard.plate == "12가3456"
    plain = json.loads(to_json(msg("yellow", "CHECKING", "WARNING")))
    assert "plate" not in plain["wizard"]                                     # 번호는 입고 진행 안내 때만


def test_old_message_without_wizard_still_valid():
    o = json.loads(to_json(msg("yellow", "CHECKING", "WARNING")))
    del o["wizard"]
    assert from_json(json.dumps(o)).wizard is None


@pytest.mark.parametrize("light, kind, step, permit", [
    ("green", "EMPTY", "STANDBY", False),       # 분석 전 초록 금지 (I1)
    ("green", "EMPTY", "WARNING", False),
    ("green", "EMPTY", "SAFE", True),           # 허가는 INBOUND(번호 입력 뒤)에서만
    ("yellow", "CHECKING", "NOPE", False),      # 모르는 단계
    ("yellow", "CHECKING", "PASS_Q2", False),   # 예전 흐름의 단계는 이제 없다
    ("off", "CHECKING", "WARNING", False),      # 신호등 끔은 대기·인사 화면에서만
    ("red", "OCCUPIED", "Q1", False),           # 하차 확인 질문 단계는 없앴다 (2026-12-08)
    ("off", "CHECKING", "ANALYZING", False),
])
def test_contract_rejects_wizard_rule_violations(light, kind, step, permit):
    with pytest.raises(ContractError):
        msg(light, kind, step, permit)


def test_contract_plate_only_on_inbound():
    m = msg("yellow", "CHECKING", "WARNING")
    with pytest.raises(ContractError, match="plate"):
        replace(m, wizard=replace(m.wizard, plate="12가3456"))


def test_light_off_only_on_standby_welcome_and_never_without_wizard():
    assert msg("off", "CHECKING", "STANDBY").signal.light == "off"
    with pytest.raises(ContractError, match="off"):
        StateMessage(1, "t", "S", Display("OFF", "off", "t", "m"), Voice(None, 0), Signal("off", False), "CHECKING", "r")


def test_contract_rejects_unknown_action():
    with pytest.raises(ContractError, match="actions"):
        replace(msg("yellow", "CHECKING", "WARNING"), wizard=WizardMsg("WARNING", 1, 0, 2, "person_A", ("home",)))


# ---- 출력 FSM -------------------------------------------------------------------

EXPECTED = {   # 위저드 단계 -> (판정 종류, 화면 색, 운행 허가)
    WizardStep.STANDBY: (VerdictKind.CHECKING, "off", False),        # 대기: 신호등 끔 (초록 아님, I1)
    WizardStep.ANALYZING: (VerdictKind.CHECKING, "yellow", False),
    WizardStep.SAFE: (VerdictKind.EMPTY, "green", False),
    WizardStep.INBOUND: (VerdictKind.EMPTY, "green", True),          # info(permit=True): 번호 입력 뒤
    WizardStep.WARNING: (VerdictKind.OCCUPIED, "red", False),
    WizardStep.ALERT: (VerdictKind.OCCUPIED, "red", False),
    WizardStep.MANAGER: (VerdictKind.OCCUPIED, "red", False),
}


@pytest.mark.parametrize("step", list(WizardStep))
def test_output_fsm_maps_wizard_step(step):
    kind, color, permit = EXPECTED[step]
    inbound = step == WizardStep.INBOUND
    v = Verdict(kind, "r", NODES, None, 0.0, wizard=info(step, permit=inbound, reason="inbound_go" if inbound else "r",
                                                         plate="12가3456" if inbound else None))
    frame = OutputFsm().step(v, 0.0)
    assert (frame.state, frame.display.color, frame.permit) == (OutState(step.value), color, permit)
    m = compose(frame, v, 1, "t")
    assert m.wizard.step == step.value                                         # 규격 검사 통과


def test_permit_needs_wizard_permit_not_just_empty():
    # 판정이 EMPTY여도 위저드가 허가를 내지 않았으면(SAFE, 번호 입력 중) 허가 없음
    for step, reason in ((WizardStep.SAFE, "confirmed"), (WizardStep.INBOUND, "plate_input")):
        v = Verdict(VerdictKind.EMPTY, "confirmed", NODES, None, 0.0, wizard=info(step, reason=reason))
        assert OutputFsm().step(v, 0.0).permit is False


def test_shutdown_overrides_wizard():
    v = Verdict(VerdictKind.UNKNOWN, "shutdown", NODES, None, 0.0,
                wizard=info(WizardStep.INBOUND, permit=True, reason="inbound_go"))
    assert OutputFsm().step(v, 0.0).state == OutState.SHUTDOWN


def test_samples_buttons_match_real_wizard_fsm():
    from psafe.hub.wizard import _BUTTONS
    for name, m in sample_messages().items():
        if m.wizard is not None:
            expected = tuple(a.value for a in _BUTTONS[WizardStep(m.wizard.step)])
            if m.wizard.reason == "inbound_go":
                expected = ()                                                   # 입고 진행 안내 중에는 버튼 없음
            if m.wizard.step == "STANDBY" and m.wizard.reason == "welcome":
                expected = ("analyze",)                                         # STANDBY 안의 인사 화면
            assert m.wizard.actions == expected, name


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
    assert len(files) == 10                      # wizard_welcome_gap: 측면 > 하차 경고 예시 (wizard_q1은 없앴다)
    out = run_js(f"""
      const files = {json.dumps(files)};
      out.ok = Object.values(files).map((m) => S.validate(m));
      const w = JSON.parse(JSON.stringify(files.wizard_welcome));
      w.display = {{ level: "IDLE", color: "green", title: "t", message: "m", action: null }};
      w.signal = {{ light: "green", permit: false }}; w.verdict.kind = "EMPTY";
      out.green_welcome = S.validate(w);
      const safe = JSON.parse(JSON.stringify(files.wizard_safe)); safe.signal.permit = true;
      out.permit_safe = S.validate(safe);
      const bad = JSON.parse(JSON.stringify(files.wizard_warning)); bad.wizard.actions = ["launch"];
      out.bad_action = S.validate(bad);
      const home = JSON.parse(JSON.stringify(files.wizard_warning)); home.wizard.actions = ["exited", "home"];
      out.home_action = S.validate(home);                                    // '첫 화면으로'는 없앴다
      const q1 = JSON.parse(JSON.stringify(files.wizard_warning)); q1.wizard.step = "Q1";
      out.q1_step = S.validate(q1);
      const plate = JSON.parse(JSON.stringify(files.wizard_warning)); plate.wizard.plate = "12가3456";
      out.plate_warning = S.validate(plate);
    """)
    assert out["ok"] == [None] * len(files)
    assert out["green_welcome"] and out["permit_safe"] and out["bad_action"] and out["plate_warning"] == "wizard.plate"
    assert out["home_action"] == "wizard.actions" and out["q1_step"] == "wizard.step"


@needs_node
def test_js_buttons_follow_actions_and_hide_on_fault():
    warn = json.loads((SCREEN / "samples/wizard_warning.json").read_text(encoding="utf-8"))
    out = run_js(f"""
      out.warn = S.wizardButtons({{ kind: "message", msg: {json.dumps(warn)} }}).map((b) => [b.action, b.text, b.icon]);
      out.fault = S.wizardButtons({{ kind: "fault", reason: "link_lost" }});
    """)
    assert out["warn"] == [["exited", "하차했습니다", "i-idle"]]                # 경고 화면의 버튼은 하나 (첫 화면으로 없음)
    assert out["fault"] == []                                                    # 연결이 끊기면 버튼 없음 (I7)


@needs_node
def test_js_evidence_only_from_c_and_only_on_detection_screens():
    warn = json.loads((SCREEN / "samples/wizard_warning.json").read_text(encoding="utf-8"))
    out = run_js(f"""
      const warn = {json.dumps(warn)};
      warn.wizard.evidence = ["/api/evidence/70/A/0", "/api/evidence/70/A/1"];
      out.valid = S.validate(warn);
      out.warn = S.wizardEvidence(warn.wizard);
      const on = (step) => S.wizardEvidence(Object.assign({{}}, warn.wizard, {{ step }}));
      out.alert = on("ALERT"); out.manager = on("MANAGER");
      out.safe = on("SAFE");
      out.old = S.wizardEvidence(Object.assign({{}}, warn.wizard, {{ evidence: undefined }}));
      const evil = JSON.parse(JSON.stringify(warn)); evil.wizard.evidence = ["http://evil.example/x.jpg"];
      out.evil = S.validate(evil);
    """)
    two = ["/api/evidence/70/A/0", "/api/evidence/70/A/1"]
    assert out["valid"] is None
    assert out["warn"] == out["alert"] == two                                    # 경고·호출중 화면
    assert out["safe"] == out["old"] == out["manager"] == []                     # 통과·예전 C·호출 완료: 사진 없음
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
    m = msg("yellow", "OCCUPIED", "WARNING")
    ok = replace(m, wizard=replace(m.wizard, evidence=("/api/evidence/1/A/0",)))
    assert from_json(to_json(ok)).wizard.evidence == ("/api/evidence/1/A/0",)
    with pytest.raises(ContractError, match="evidence"):                          # 만드는 쪽(C)에서 거부
        replace(m, wizard=replace(m.wizard, evidence=("http://evil/x.jpg",)))
    with pytest.raises(ContractError, match="evidence"):
        from_json(to_json(ok).replace("/api/evidence/1/A/0", "http://evil/x.jpg"))   # 읽는 쪽(D)에서도 거부


@needs_node
def test_js_request_wizard_sends_token_plate_and_reports_result():
    out = run_js("""
      const calls = [];
      const reply = (status, body) => async (url, opt) => { calls.push([url, opt.body]); return { ok: status < 300, status, json: async () => body }; };
      out.accepted = await S.requestWizard(reply(200, { accepted: true }), "exited", 4, 1000);
      out.ignored = await S.requestWizard(reply(200, { accepted: false }), "exited", 4, 1000);
      out.busy = await S.requestWizard(reply(503, { accepted: false, reason: "busy" }), "exited", 4, 1000);
      out.timeout = await S.requestWizard(() => new Promise(() => {}), "exited", 4, 50);
      await S.requestWizard(reply(200, { accepted: true }), "inbound", 5, 1000, { plate: "12가3456" });
      out.calls = calls;
    """)
    assert out["accepted"] == {"ok": True, "accepted": True, "reason": ""}
    assert out["ignored"]["ok"] is True and out["ignored"]["accepted"] is False     # 무시됨: 다시 누르라고 하지 않는다
    assert out["busy"]["ok"] is False and out["busy"]["reason"] == "busy"          # 503 -> "다시 눌러 주세요"
    assert out["timeout"] == {"ok": False, "accepted": False, "reason": "timeout"}
    assert out["calls"][0] == ["/api/wizard/exited", '{"token":4}']
    assert out["calls"][-1] == ["/api/wizard/inbound", '{"token":5,"plate":"12가3456"}']


def test_unknown_warning_keeps_red_blocked_and_no_permit():
    m = _frame(WizardStep.WARNING, VerdictKind.UNKNOWN, "confirm_fault_A", failures=1)
    assert (m.display.level, m.signal.light, m.signal.permit) == ("BLOCKED", "red", False)


@needs_node
def test_js_info_line_counts_warnings_not_detections():
    # 확인 불가 경고 아래 줄에 "분석 1/2회 감지"가 나오면 위 제목과 모순된다: 횟수는 "경고 n/m회"로 센다
    out = run_js("""
      const w = (step, failures, occ, unk) => ({ step, failures, max_retries: 2, occupied_nodes: occ, unknown_nodes: unk });
      out.unknown = S.wizardInfoText(w("WARNING", 1, [], ["A"]));
      out.person = S.wizardInfoText(w("WARNING", 1, ["B"], []));
      out.alert = S.wizardInfoText(w("ALERT", 2, ["B"], []));
      out.manager = S.wizardInfoText(w("MANAGER", 2, [], []));
    """)
    assert out["unknown"] == "확인 불가: 실내 카메라 A · 경고 1/2회"
    assert out["person"] == "감지: 실내 카메라 B · 경고 1/2회"
    assert out["alert"] == "감지: 실내 카메라 B · 경고 2/2회"
    assert out["manager"] == ""

@needs_node
def test_js_plate_keypad_rules():
    out = run_js("""
      const steps = (keys) => { let p = ""; const ok = []; for (const k of keys) { ok.push(S.plateKeyAllowed(p, k)); if (ok[ok.length - 1]) p += k; } return [p, ok]; };
      out.a = steps(["가", "1", "2", "가", "3", "4", "5", "6", "7"]);
      out.b = steps(["1", "2", "3", "4", "하", "5", "6", "7", "8"]);
      out.valid = ["12가3456", "123가4567", "12가345", "1가2345", "12가34567"].map(S.validPlate);
      out.letters = S.PLATE_LETTERS.length;
    """)
    assert out["a"] == ["12가3456", [False, True, True, True, True, True, True, True, False]]   # 글자는 숫자 2자리 뒤, 뒤 숫자는 4자리까지
    assert out["b"] == ["123하5678", [True, True, True, False, True, True, True, True, True]]  # 앞 숫자는 3자리까지
    assert out["valid"] == [True, True, False, False, False]
    assert out["letters"] == 40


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


# ---- 단계별 문구 (출력 FSM) ---------------------------------------------------------

def _frame(step, kind, reason="r", failures=0, plate=None):
    permit = step == WizardStep.INBOUND and reason == "inbound_go"
    w = WizardInfo(step, 3, permit, failures, 2, reason, (), (), (), plate=plate)
    v = Verdict(kind, reason, NODES, None, 0.0, wizard=w)
    return compose(OutputFsm().step(v, 0.0), v, 1, "t")


def test_standby_and_welcome_turn_light_off():
    for reason in ("standby", "welcome"):                            # 대기 로고 화면 · 인사 화면 (둘 다 STANDBY)
        m = _frame(WizardStep.STANDBY, VerdictKind.CHECKING, reason)
        assert (m.display.level, m.signal.light, m.signal.permit) == ("OFF", "off", False)
        assert m.voice.name == ("welcome" if reason == "welcome" else None)   # 인사 음성은 첫 터치 뒤


def test_texts_follow_ui_spec():
    t = lambda *a, **k: _frame(*a, **k).display
    assert t(WizardStep.STANDBY, VerdictKind.CHECKING, "welcome").message == "기계식 주차 시스템 내 잔류 인원을 감지하는 멈춰 솔루션입니다."
    assert t(WizardStep.STANDBY, VerdictKind.CHECKING).title == "멈춰 시스템"
    assert t(WizardStep.ANALYZING, VerdictKind.CHECKING).title == "잔류인원 감지 AI 분석중입니다."
    d = t(WizardStep.SAFE, VerdictKind.EMPTY, "confirmed")
    assert (d.title, d.message) == ("사람이 감지되지 않았습니다!", "승강기 이용이 가능합니다!")
    d = t(WizardStep.WARNING, VerdictKind.OCCUPIED, "person_B", failures=1)
    assert (d.title, d.message) == ("경고! 차량 내에 사람이 탐지되었습니다!",
                                    "2회 검출 시, 관리자가 호출됩니다. 모든 인원이 하차한 뒤에 버튼을 눌러주세요.")
    d = t(WizardStep.WARNING, VerdictKind.UNKNOWN, "confirm_fault_A", failures=1)        # 확인 불가 경고
    assert (d.title, d.message) == ("경고! 차량 내부를 확인할 수 없습니다!",
                                    "다시 확인되지 않으면 관리자가 호출됩니다. 모든 인원이 하차한 뒤에 버튼을 눌러주세요.")
    assert t(WizardStep.WARNING, VerdictKind.UNKNOWN, "confirm_timeout", failures=1).title == d.title
    d = t(WizardStep.ALERT, VerdictKind.OCCUPIED, "retries_exhausted", failures=2)
    assert (d.title, d.message) == ("관리자 호출중입니다.", "차량 근처에 대기해주세요.")
    assert t(WizardStep.MANAGER, VerdictKind.OCCUPIED, "manager").title == "관리자 호출 완료"
    assert t(WizardStep.INBOUND, VerdictKind.EMPTY, "plate_input").title == "차량 번호를 입력해 주세요"
    assert t(WizardStep.INBOUND, VerdictKind.EMPTY, "inbound_go", plate="12가3456").title == "12가3456 입고를 진행합니다"


def test_voices_per_step():
    v = lambda *a, **k: _frame(*a, **k).voice.name
    assert v(WizardStep.STANDBY, VerdictKind.CHECKING, "welcome") == "welcome"
    assert v(WizardStep.ANALYZING, VerdictKind.CHECKING) == "analysis"
    assert v(WizardStep.SAFE, VerdictKind.EMPTY, "confirmed") == "safe"
    assert v(WizardStep.INBOUND, VerdictKind.EMPTY, "plate_input") == "inbound_car_num"
    assert v(WizardStep.INBOUND, VerdictKind.EMPTY, "inbound_go", plate="12가3456") == "inbound"   # 입고 진행
    assert v(WizardStep.WARNING, VerdictKind.OCCUPIED, "person_B") == "warning"
    assert v(WizardStep.WARNING, VerdictKind.UNKNOWN, "confirm_fault_A") == "warning"   # 확인 불가 경고도 하차 확인 안내
    assert v(WizardStep.ALERT, VerdictKind.OCCUPIED, "retries_exhausted") == "manager"   # 관리자 음성은 호출중에서
    assert v(WizardStep.MANAGER, VerdictKind.OCCUPIED, "manager") is None
    assert v(WizardStep.STANDBY, VerdictKind.CHECKING) is None


def test_wizard_voice_plays_on_every_step_change_without_gap():
    # 위저드 단계는 voice_gap_s(3초)와 관계없이 바뀔 때마다 바로 말한다 (화면과 동시에)
    fsm, t, said = OutputFsm(), 0.0, []
    for step, kind, reason in [(WizardStep.STANDBY, VerdictKind.CHECKING, "standby"),
                               (WizardStep.STANDBY, VerdictKind.CHECKING, "welcome"),      # 인사 화면 (같은 단계)
                               (WizardStep.ANALYZING, VerdictKind.CHECKING, "r"), (WizardStep.SAFE, VerdictKind.EMPTY, "r"),
                               (WizardStep.INBOUND, VerdictKind.EMPTY, "r")]:
        t += 0.5
        w = WizardInfo(step, 1, False, 0, 2, reason, (), (), ())
        f = fsm.step(Verdict(kind, reason, NODES, None, t, wizard=w), t)
        said.append((f.voice_name, f.voice_seq))
    assert [n for n, _ in said] == [None, "welcome", "analysis", "safe", "inbound_car_num"]
    assert [s for _, s in said] == [0, 1, 2, 3, 4]


@needs_node
def test_js_layouts_tap_actions_prompts_and_buttons():
    files = {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in (SCREEN / "samples").glob("wizard_*.json")}
    out = run_js(f"""
      const F = {json.dumps(files)};
      const m = (x) => ({{ kind: "message", msg: x }});
      out.tap = Object.fromEntries(Object.entries(F).map(([k, v]) => [k, S.tapAction(m(v))]));
      out.layout = Object.fromEntries(Object.entries(F).map(([k, v]) => [k, S.layoutOf(m(v))]));
      out.prompt = Object.fromEntries(Object.entries(F).map(([k, v]) => [k, S.wizardPrompt(m(v))]));
      out.mascot = Object.fromEntries(Object.entries(F).map(([k, v]) => [k, S.mascotOf(m(v))]));
      out.fault_mascot = S.mascotOf({{ kind: "fault", reason: "link_lost" }});
      out.kicker = Object.fromEntries(Object.entries(F).map(([k, v]) => [k, S.splitKicker(v.display.title)]));
      out.buttons = Object.fromEntries(Object.entries(F).map(([k, v]) => [k, S.wizardButtons(m(v)).map((b) => b.text)]));
      out.fault_tap = S.tapAction({{ kind: "fault", reason: "link_lost" }});
      out.fault_layout = S.layoutOf({{ kind: "fault", reason: "link_lost" }});
    """)
    tok = lambda n: files[n]["wizard"]["token"]
    assert out["tap"]["wizard_standby"] == {"action": "start", "token": tok("wizard_standby")}       # 터치 1
    assert out["tap"]["wizard_welcome"] == {"action": "analyze", "token": tok("wizard_welcome")}     # 터치 2
    assert all(v is None for k, v in out["tap"].items() if k not in ("wizard_standby", "wizard_welcome", "wizard_welcome_gap"))
    assert out["fault_tap"] is None
    L = out["layout"]
    assert (L["wizard_standby"], L["wizard_analyzing"], L["wizard_inbound"]) == ("idle", "loading", "inbound")
    assert L["wizard_welcome"] == L["wizard_welcome_gap"] == "welcome"                   # 인사 카드 없이 버튼만 가운데
    assert (L["wizard_safe"], L["wizard_warning"]) == ("safe", "warning")                 # 좌우 분할 · 경고 화면
    assert L["wizard_inbound_go"] == L["wizard_alert"] == out["fault_layout"] == "card"
    assert out["prompt"]["wizard_welcome"].startswith("화면을 터치하면") and out["prompt"]["wizard_warning"] == ""
    assert out["buttons"]["wizard_welcome"] == ["AI 분석 시작"]                          # 안내 문구 + 큰 버튼 하나
    # 상태 카드 캐릭터: 사람 없음 = 손 흔들기, 입고 진행 = 우주인. 경고·호출·연결 끊김에는 두지 않는다
    assert out["mascot"]["wizard_safe"] == "assets/mascot_wave.png"
    assert all(v is None for k, v in out["mascot"].items() if k != "wizard_safe")   # 입고 진행 안내도 예전 그대로 (아이콘)
    assert out["fault_mascot"] is None
    for name in ("mascot_wave", "mascot_laptop", "mascot_hello"):
        assert (SCREEN / "assets" / f"{name}.png").is_file()                     # 화면이 부르는 그림이 저장소에 있다
    assert out["buttons"]["wizard_safe"] == ["차량 번호 입력"]
    assert out["buttons"]["wizard_warning"] == ["하차했습니다"]
    assert out["buttons"]["wizard_inbound"] == []                    # 입고 버튼은 키패드가 그린다
    assert out["buttons"]["wizard_alert"] == out["buttons"]["wizard_manager"] == []
    # 제목이 "경고!"로 시작할 때만 그 낱말을 떼어 크게 그린다
    assert out["kicker"]["wizard_warning"] == {"kicker": "경고!", "title": "차량 내에 사람이 탐지되었습니다!"}
    assert out["kicker"]["wizard_safe"] == {"kicker": "", "title": "사람이 감지되지 않았습니다!"}


def test_voiceless_wizard_steps_stop_previous_voice():
    # 분석 음성 중 ALERT -> 관리자 음성, MANAGER·STANDBY -> 이전 음성을 멈추는 신호(null), 번호 입력 뒤 -> 입고 진행 음성
    fsm, t, out = OutputFsm(), 0.0, []
    seq = [(WizardStep.STANDBY, "welcome"), (WizardStep.ANALYZING, "analyzing"), (WizardStep.ALERT, "sos"),
           (WizardStep.MANAGER, "manager"), (WizardStep.STANDBY, "standby"), (WizardStep.STANDBY, "welcome"),
           (WizardStep.ANALYZING, "analyzing"), (WizardStep.SAFE, "confirmed"), (WizardStep.INBOUND, "plate_input"),
           (WizardStep.INBOUND, "inbound_go"), (WizardStep.INBOUND, "inbound_go"), (WizardStep.STANDBY, "standby")]
    for step, reason in seq:
        t += 0.4
        permit = reason == "inbound_go"
        w = WizardInfo(step, 1, permit, 0, 2, reason, (), (), ())
        kind = VerdictKind.EMPTY if step in (WizardStep.SAFE, WizardStep.INBOUND) else VerdictKind.CHECKING
        f = fsm.step(Verdict(kind, reason, NODES, None, t, wizard=w), t)
        out.append((f.voice_name, f.voice_seq))
    assert out == [("welcome", 1), ("analysis", 2), ("manager", 3), (None, 4), (None, 5), ("welcome", 6),
                   ("analysis", 7), ("safe", 8), ("inbound_car_num", 9), ("inbound", 10), ("inbound", 10), (None, 11)]


def test_sos_button_is_immediate_and_always_on_top():
    # 관리자 호출은 안전 버튼: 확인 창 없이 바로 보내고(2026-12-08), 대기 화면·창 위에 보인다
    html = (SCREEN / "index.html").read_text(encoding="utf-8")
    css = (SCREEN / "style.css").read_text(encoding="utf-8")
    assert 'id="modal-sos"' not in html and "btn-sos-yes" not in html                # 확인 창 없음
    assert 'id="btn-sos"' in html and html.index('id="btn-sos"') < html.index('id="idle-view"')
    sos = re.search(r"\.btn-sos \{([^}]*)\}", css).group(1)
    z = int(re.search(r"z-index:\s*(\d+)", sos).group(1))
    zof = lambda sel: int(re.search(re.escape(sel) + r" \{[^}]*z-index:\s*(\d+)", css).group(1))
    assert "position: relative" in sos and zof(".idle-view") < zof(".modal") < z < zof(".frozen")
    assert "requestSos(fetch.bind(window), SOS_TIMEOUT_MS)" in APP_JS and "openModal(\"modal-sos\"" not in APP_JS


@needs_node
def test_js_light_failed_banner_only_on_standby_light_failed():
    # 적외선 조명(ESP32)이 켜지지 않아 대기로 돌아왔을 때만 대기 화면에 점검 배너 (2026-12-07)
    out = run_js("""
      out.lf = S.lightFailed({ step: "STANDBY", reason: "light_failed" });
      out.std = S.lightFailed({ step: "STANDBY", reason: "standby" });
      out.wel = S.lightFailed({ step: "STANDBY", reason: "welcome" });
      out.ana = S.lightFailed({ step: "ANALYZING", reason: "light_failed" });
      out.none = S.lightFailed(null);
      out.text = S.LIGHT_FAILED_TEXT;
    """)
    assert (out["lf"], out["std"], out["wel"], out["ana"], out["none"]) == (True, False, False, False, False)
    assert out["text"] == "적외선 조명이 켜지지 않아 시스템 점검이 필요합니다!"


def test_index_has_light_failed_banner_element():
    html = (Path(__file__).resolve().parents[2] / "web/screen/index.html").read_text(encoding="utf-8")
    assert 'id="idle-alert"' in html and 'id="idle-alert-text"' in html and "적외선 조명이 켜지지 않아" in html
