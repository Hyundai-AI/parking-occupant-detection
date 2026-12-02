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
    level = {"green": "IDLE", "yellow": "WARNING", "red": "BLOCKED"}[light]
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
])
def test_contract_rejects_wizard_rule_violations(light, kind, step, permit):
    with pytest.raises(ContractError):
        msg(light, kind, step, permit)


def test_contract_rejects_unknown_action():
    with pytest.raises(ContractError, match="actions"):
        replace(msg("yellow", "CHECKING", "Q1"), wizard=WizardMsg("Q1", 1, 0, 3, "q1", ("launch",)))


# ---- 출력 FSM -------------------------------------------------------------------

EXPECTED = {   # 위저드 단계 -> (판정 종류, 화면 색, 운행 허가)
    WizardStep.STANDBY: (VerdictKind.CHECKING, "yellow", False),     # 대기 화면도 초록이 아니다 (I1)
    WizardStep.Q1: (VerdictKind.CHECKING, "yellow", False),
    WizardStep.DETECTING: (VerdictKind.CHECKING, "yellow", False),
    WizardStep.PASS_Q2: (VerdictKind.EMPTY, "green", False),
    WizardStep.PERMIT: (VerdictKind.EMPTY, "green", True),
    WizardStep.WARN_OCCUPIED: (VerdictKind.OCCUPIED, "red", False),   # 기존 OCCUPIED(노랑)가 아니라 빨강 (SCENARIOS §1)
    WizardStep.WARN_UNKNOWN: (VerdictKind.UNKNOWN, "red", False),
    WizardStep.CALL_ADMIN: (VerdictKind.OCCUPIED, "red", False),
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
    assert len(files) == 9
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
    assert out["ok"] == [None] * 9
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
    assert out["unknown"] == ["다시 검사", "취소"]
    assert out["fault"] == []                                                    # 연결이 끊기면 버튼 없음 (I7)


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
        assert (m.wizard.step, m.wizard.actions, m.signal.light, m.signal.permit) == ("STANDBY", ("start",), "yellow", False)
    finally:
        server.close()


# ---- 대기 화면 · 연속 감지 안내 (출력 FSM 문구) -------------------------------------

def _frame(step, kind, reason="r", failures=0, window_hint=False):
    w = WizardInfo(step, 3, False, failures, 3, reason, (), (), (), window_hint)
    v = Verdict(kind, reason, NODES, None, 0.0, wizard=w)
    return compose(OutputFsm().step(v, 0.0), v, 1, "t")


def test_standby_screen_is_yellow_without_voice():
    m = _frame(WizardStep.STANDBY, VerdictKind.CHECKING, "standby")
    assert (m.display.color, m.display.title, m.voice.name, m.signal.permit) == ("yellow", "화면을 눌러 시작해 주세요", None, False)


def test_window_hint_changes_warn_occupied_look():
    plain = _frame(WizardStep.WARN_OCCUPIED, VerdictKind.OCCUPIED, "person_B", failures=1)
    hint = _frame(WizardStep.WARN_OCCUPIED, VerdictKind.OCCUPIED, "person_B", failures=2, window_hint=True)
    assert plain.display.action == "check_inside"
    assert hint.display.action == "open_window" and "유리창" in hint.display.message
    assert hint.display.color == "red" and hint.voice.name == "occupied" and not hint.signal.permit


def test_call_admin_look_depends_on_reason():
    exhausted = _frame(WizardStep.CALL_ADMIN, VerdictKind.OCCUPIED, "retries_exhausted", failures=3)
    sos = _frame(WizardStep.CALL_ADMIN, VerdictKind.UNKNOWN, "sos")
    assert "유리창" in exhausted.display.message and "SOS" in exhausted.display.message
    assert "유리창" not in sos.display.message                      # SOS로 온 경우는 기존 문구
    assert exhausted.display.action == sos.display.action == "call_admin"
    assert "호출했습니다" not in exhausted.display.message           # 실제 알림 기능이 없다 (DEC-008)


@needs_node
def test_js_start_tap_only_on_standby_and_recheck_label_for_window_hint():
    load = lambda n: json.loads((SCREEN / f"samples/{n}.json").read_text(encoding="utf-8"))
    standby, q1, window, occupied = load("wizard_standby"), load("wizard_q1"), load("wizard_warn_window"), load("wizard_warn_occupied")
    out = run_js(f"""
      const m = (x) => ({{ kind: "message", msg: x }});
      out.standby = S.startTapToken(m({json.dumps(standby)}));
      out.q1 = S.startTapToken(m({json.dumps(q1)}));
      out.fault = S.startTapToken({{ kind: "fault", reason: "link_lost" }});
      out.standby_buttons = S.wizardButtons(m({json.dumps(standby)})).map((b) => [b.action, b.text]);
      out.window = S.wizardButtons(m({json.dumps(window)})).map((b) => b.text);
      out.occupied = S.wizardButtons(m({json.dumps(occupied)})).map((b) => b.text);
    """)
    assert out["standby"] == standby["wizard"]["token"]
    assert out["q1"] is None and out["fault"] is None                 # 다른 단계 · 연결 끊김에서는 눌러도 시작하지 않는다
    assert out["standby_buttons"] == [["start", "시작하기"]]
    assert out["window"] == ["다시 검사", "취소"]
    assert out["occupied"] == ["확인했습니다 · 다시 검사", "취소"]
