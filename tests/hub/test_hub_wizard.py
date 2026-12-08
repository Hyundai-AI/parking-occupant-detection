"""C에 위저드를 연결한 흐름: 버튼 입력 큐 -> tick -> 위저드 confirm_id로 Control 송신 -> 노드 답 -> 단계 전이.
그리고 상태 서버 POST /api/wizard/<action> (HTTP 스레드 -> Hub.submit_action)."""

import json
import threading
import urllib.error
import urllib.request

import pytest

from psafe.common.clock import FakeClock, RealClock
from psafe.common.messages import Control, Report, decode, encode
from psafe.common.output_api import VerdictOutput
from psafe.common.packets import State
from psafe.common.transport import LoopbackNetwork
from psafe.common.verdict import VerdictKind as K
from psafe.common.verdict import WizardStep as S
from psafe.hub import Hub
from psafe.hub.config import parse_hub_config
from psafe.ui.console import format_verdict
from psafe.ui.state_server import StateServer

CID = 70


class Rec(VerdictOutput):
    def __init__(self):
        self.got = []

    def show(self, v):
        self.got.append(v)


def wizard_cfg(**wizard):
    return parse_hub_config({
        "hub": {
            "bind": "c:5005",
            "nodes": [{"name": "A", "address": "a:5006"}, {"name": "B", "address": "b:5007"}],
            "node_timeout_ms": 2500, "max_evidence_age_ms": 3000, "confirm_timeout_s": 8.0,
            "wizard": {"enabled": True, "light_settle_s": 0.0, **wizard},
        },
        "outputs": [],
    })


class Bench:
    """Hub + 루프백 노드 A·B. 노드는 마지막으로 받은 Control을 echo해 왕복 시간을 알려 준다."""

    def __init__(self, **wizard):
        self.clock = FakeClock()
        net = LoopbackNetwork(self.clock)
        self.ep = {"A": net.endpoint(("a", 5006)), "B": net.endpoint(("b", 5007))}
        for e in self.ep.values():
            e.open()
        self.rec = Rec()
        self.hub = Hub(wizard_cfg(**wizard), self.clock, transport=net.endpoint(("c", 5005)),
                       outputs=[self.rec], first_confirm_id=CID)
        self.hub.transport.open()
        self.ctl: dict[str, Control] = {}
        self.seq = 0

    def tick(self, dt=0.2):
        self.clock.advance(dt)
        v = self.hub.tick()
        for n, e in self.ep.items():
            while (m := e.recv(0)) is not None:
                self.ctl[n] = decode(m[0])
        return v

    def report(self, answers: dict[str, str | None], state=State.CLEAR, count=0):
        """노드가 보고한다. answers[n]은 지금 받은 confirm_id에 대한 답 (None = 확인 요청 없음)."""
        self.seq += 1
        for n, ans in answers.items():
            c = self.ctl.get(n)
            cid = None if ans is None or c is None else c.confirm_id
            echo = None if c is None else c.seq
            r = Report(n, "b" + n, self.seq, state, False, count, "r", 100, cid, ans, echo, 0)
            self.ep[n].send(encode(r), ("c", 5005))
        while self.hub.poll(0):
            pass

    def until_result(self, answers: dict[str, str | None], **kw):
        """분석 결과가 나올 때까지 (최대 4초) 매 틱 같은 답을 보고한다. 결과는 analysis_s(3초)를 채운 뒤에 나온다."""
        for _ in range(20):
            self.report(answers, **kw)
            v = self.tick()
            if v.wizard.step != S.ANALYZING:
                return v
        raise AssertionError("no result")

    def press(self, action, token="current", plate=None):
        tok = self.hub.wizard.token if token == "current" else token
        ticket = self.hub.queue_action(action, tok, plate)
        v = self.tick()
        assert ticket is not None and ticket.done.is_set()
        return ticket.accepted, v


def test_wizard_disables_auto_confirm_and_sends_its_own_confirm_id():
    b = Bench()
    b.tick()
    b.report({"A": None, "B": None})
    v = b.tick()
    # 모든 노드가 CLEAR여도 C는 스스로 확인 요청을 보내지 않는다 (대기 -> 인사 화면에서도 마찬가지)
    assert v.wizard.step == S.STANDBY and v.kind == K.CHECKING and b.ctl["A"].confirm_id is None
    assert not b.ctl["A"].active and not b.ctl["B"].active                  # 대기 화면: 노드 휴면 지시
    accepted, v = b.press("start")
    assert accepted and (v.wizard.step, v.wizard.reason) == (S.STANDBY, "welcome") and b.ctl["A"].confirm_id is None
    assert b.ctl["A"].active and b.ctl["B"].active                          # 터치 1을 받은 tick에 노드 기동
    accepted, v = b.press("analyze")
    assert accepted and v.wizard.step == S.ANALYZING
    assert b.ctl["A"].confirm_id == CID and b.ctl["B"].confirm_id == CID   # 터치 2를 받은 tick에 바로 나간다


def test_full_flow_over_loopback():
    b = Bench()
    b.tick()
    b.report({"A": None, "B": None})
    b.press("start")
    b.press("analyze")
    b.report({"A": "pending", "B": "pending"})
    assert b.tick().wizard.step == S.ANALYZING
    steps = []
    for _ in range(16):                                                    # 3초 동안 계속 empty
        b.report({"A": "empty", "B": "empty"} if b.ctl["A"].confirm_id is not None else {"A": None, "B": None})
        steps.append(b.tick().wizard.step)
    assert steps[:12] == [S.ANALYZING] * 12 and steps[-1] == S.SAFE        # 3초가 지나야 통과
    v = b.rec.got[-1]
    assert v.kind == K.EMPTY and not v.safe
    assert b.ctl["A"].confirm_id is None                                   # 분석이 끝나면 요청을 거둔다
    for _ in range(16):
        v = b.tick()
    assert v.wizard.step == S.SAFE and not v.safe                          # 저절로 번호 입력으로 넘어가지 않는다
    accepted, v = b.press("proceed")                                       # [차량 번호 입력]
    assert accepted and v.wizard.step == S.INBOUND and not v.safe
    accepted, v = b.press("inbound", plate="12가3456")
    assert accepted and v.wizard.reason == "inbound_go" and v.safe
    assert [x.wizard.step for x in b.rec.got][-1] == S.INBOUND


def test_occupied_answer_goes_to_warn_and_stale_click_ignored():
    b = Bench()
    b.tick()
    b.report({"A": None, "B": None})
    b.press("start")
    b.press("analyze")
    b.report({"A": "empty", "B": "occupied"}, count=1)
    assert b.tick().wizard.step == S.ANALYZING                            # 사람을 봐도 3초를 채운 뒤에 알린다
    v = b.until_result({"A": "empty", "B": "occupied"}, count=1)
    assert v.wizard.step == S.WARNING and v.kind == K.OCCUPIED and v.wizard.occupied_nodes == ("B",)
    accepted, _ = b.press("inbound", plate="12가3456")                    # 경고에서 입고로 건너뛸 수 없다 (I2)
    assert not accepted
    for _ in range(16):
        v = b.tick()
    assert v.wizard.step == S.WARNING                                     # 저절로 넘어가지 않는다 (2026-12-08)
    accepted, v = b.press("exited", token=v.wizard.token - 1)             # 이전 화면에서 누른 버튼 (I9)
    assert not accepted and v.wizard.step == S.WARNING


def test_actions_ignored_when_wizard_disabled():
    hub = Hub(parse_hub_config({"hub": {"bind": "c:5005", "nodes": [{"name": "A", "address": "a:1"}]},
                                "outputs": []}),
              FakeClock(), transport=LoopbackNetwork(FakeClock()).endpoint(("c", 5005)), outputs=[])
    assert hub.wizard is None and hub.queue_action("analyze", 0) is None and hub.submit_action("analyze", 0) is False


def test_console_line_shows_wizard():
    b = Bench()
    b.tick()
    b.report({"A": None, "B": None})
    b.press("start")
    _, v = b.press("analyze")
    assert "wizard=ANALYZING(analyzing) fail=0/2 token=2" in format_verdict(v)


# ---- 상태 서버 HTTP ---------------------------------------------------------------

def _post(port, path, body: bytes):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=body, method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=3) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


@pytest.fixture
def served():
    """실제 Hub에 상태 서버를 주입 경로(submit_action)로 붙이고, heartbeat를 스레드로 돌린다."""
    cfg = wizard_cfg()
    clock = RealClock()
    hub = Hub(cfg, clock, transport=LoopbackNetwork(FakeClock()).endpoint(("c", 5005)), outputs=[])
    hub.transport.open()
    server = StateServer(clock, bind="127.0.0.1:0", submit_action=hub.submit_action)
    hub.outputs.append(server)
    server.open()
    stop = threading.Event()

    def beat():
        while not stop.is_set():
            hub.tick()
            stop.wait(0.05)
    t = threading.Thread(target=beat, daemon=True)
    t.start()
    yield hub, server
    stop.set()
    t.join(2)
    server.close()


def test_http_wizard_action_accepted_then_duplicate_ignored(served):
    hub, server = served
    token = hub.wizard.token
    assert _post(server.port, "/api/wizard/start", json.dumps({"token": token}).encode()) == (200, {"accepted": True})
    assert hub.wizard.greeting
    assert _post(server.port, "/api/wizard/start", json.dumps({"token": token}).encode()) == (200, {"accepted": False})
    token = hub.wizard.token
    assert _post(server.port, "/api/wizard/analyze", json.dumps({"token": token}).encode()) == (200, {"accepted": True})
    assert hub.wizard.current == S.ANALYZING
    assert _post(server.port, "/api/wizard/analyze", json.dumps({"token": token}).encode()) == (200, {"accepted": False})


@pytest.mark.parametrize("body", [b"{bad", b"[1, 2]"])
def test_http_wizard_bad_body(served, body):
    _, server = served
    assert _post(server.port, "/api/wizard/analyze", body)[0] == 400


def test_http_wizard_bool_token_ignored(served):
    hub, server = served
    assert _post(server.port, "/api/wizard/start", b'{"token": false}') == (200, {"accepted": False})
    assert hub.wizard.current == S.STANDBY


def test_http_sos_goes_to_wizard(served):
    hub, server = served
    assert _post(server.port, "/api/sos", b"{}") == (200, {"accepted": True})    # 대기 로고 화면에서도 바로 (2026-12-08)
    assert hub.wizard.current == S.ALERT


def test_http_inbound_passes_plate_without_logging():
    got = []

    def submit(action, token, plate=None):
        got.append((action, token, plate))
        return True
    server = StateServer(RealClock(), bind="127.0.0.1:0", submit_action=submit)
    server.open()
    try:
        assert _post(server.port, "/api/wizard/inbound", '{"token": 5, "plate": "12가3456"}'.encode()) == (200, {"accepted": True})
        assert _post(server.port, "/api/wizard/inbound", b'{"token": 5}') == (400, {"accepted": False, "reason": "missing_plate"})
        assert _post(server.port, "/api/wizard/inbound", b'{"token": 5, "plate": 1234}')[0] == 400
        assert _post(server.port, "/api/wizard/exited", b'{"token": 6, "plate": "x"}') == (200, {"accepted": True})
    finally:
        server.close()
    assert got == [("inbound", 5, "12가3456"), ("exited", 6, None)]   # 번호는 inbound에만 넘긴다


def test_http_wizard_disabled_is_404():
    server = StateServer(RealClock(), bind="127.0.0.1:0")
    server.open()
    try:
        assert _post(server.port, "/api/wizard/analyze", b"{}") == (404, {"accepted": False, "reason": "wizard_disabled"})
        assert _post(server.port, "/api/sos", b"{}")[0] == 501                    # 위저드 없으면 기존과 같다
    finally:
        server.close()


def test_http_busy_when_hub_not_ticking():
    hub = Hub(wizard_cfg(), RealClock(), transport=LoopbackNetwork(FakeClock()).endpoint(("c", 5005)), outputs=[])
    server = StateServer(RealClock(), bind="127.0.0.1:0", submit_action=lambda a, t: hub.submit_action(a, t, 0.2))
    server.open()
    try:
        assert _post(server.port, "/api/wizard/analyze", b'{"token": 0}') == (503, {"accepted": False, "reason": "busy"})
    finally:
        server.close()


def test_field_hub_config_runs_wizard():
    from psafe.common.config import read_yaml
    cfg = parse_hub_config(read_yaml("config/field/hub_c.yaml"))
    h = cfg.hub
    assert h.wizard.enabled and h.cycle is None
    assert (h.wizard.max_retries, h.wizard.analysis_s) == (2, 3.0)      # 1차 경고 뒤 재분석 1회, 3초 분석
    assert (h.node_timeout_ms, h.max_evidence_age_ms, h.confirm_timeout_s) == (2500, 3000, 8.0)


# ---- Gemini 리뷰 단위 2 ----------------------------------------------------------

def test_hub_without_wizard_keeps_old_http_answers():
    # Hub가 만든 상태 서버(위저드 꺼짐)도 기존처럼 404 / 501로 답한다 (#1: 주입 경로로 만든 경우)
    from psafe.ui import register_server_outputs
    register_server_outputs()
    cfg = parse_hub_config({
        "hub": {"bind": "c:5005", "nodes": [{"name": "A", "address": "a:1"}]},
        "outputs": [{"name": "state_server", "options": {"bind": "127.0.0.1:0"}}],
    })
    hub = Hub(cfg, RealClock(), transport=LoopbackNetwork(FakeClock()).endpoint(("c", 5005)))
    server = hub.outputs[0]
    assert server.submit_action is None
    server.open()
    try:
        assert _post(server.port, "/api/wizard/analyze", b'{"token": 0}') == (404, {"accepted": False, "reason": "wizard_disabled"})
        assert _post(server.port, "/api/sos", b"{}")[0] == 501
    finally:
        server.close()


def test_hub_with_wizard_injects_submit_action():
    from psafe.common.config import ComponentConfig
    from psafe.ui import register_server_outputs
    register_server_outputs()
    cfg = wizard_cfg()
    cfg.outputs = [ComponentConfig("state_server", {"bind": "127.0.0.1:0"})]
    hub = Hub(cfg, RealClock(), transport=LoopbackNetwork(FakeClock()).endpoint(("c", 5005)))
    assert hub.outputs[0].submit_action == hub.submit_action


@pytest.mark.parametrize("body", [b"{}", b'{"token": null}', b""])
def test_http_missing_token_rejected(served, body):
    # token이 없으면 연타 방어(I9)가 꺼지므로 화면 버튼 경로로는 받지 않는다 (#2)
    hub, server = served
    assert _post(server.port, "/api/wizard/start", body) == (400, {"accepted": False, "reason": "missing_token"})
    assert hub.wizard.current == S.STANDBY


def test_http_sos_and_admin_reset_need_no_token(served):
    hub, server = served
    _post(server.port, "/api/wizard/start", json.dumps({"token": hub.wizard.token}).encode())
    assert _post(server.port, "/api/wizard/sos", b"{}") == (200, {"accepted": True})
    assert hub.wizard.current == S.ALERT
    assert _post(server.port, "/api/wizard/admin_reset", b"{}") == (200, {"accepted": True})
    assert hub.wizard.current == S.STANDBY


def test_admin_call_is_not_logged(caplog):
    # 관리자 호출은 시연용: ALERT·MANAGER 화면과 SOS 입력은 C 로그(콘솔·버튼 입력)에 남기지 않는다
    import logging
    from psafe.ui.console import ConsoleVerdictOutput
    b = Bench()
    console = ConsoleVerdictOutput()
    b.hub.outputs.append(console)
    b.tick()
    b.report({"A": None, "B": None})
    with caplog.at_level(logging.INFO):
        b.press("start")
        assert "wizard=STANDBY(welcome)" in caplog.text and "wizard action start" in caplog.text
        caplog.clear()
        accepted, v = b.press("sos")
        assert accepted and v.wizard.step == S.ALERT
        for _ in range(30):                                                 # ALERT 5초 -> MANAGER
            v = b.tick()
        assert v.wizard.step == S.MANAGER
        assert "ALERT" not in caplog.text and "MANAGER" not in caplog.text and "sos" not in caplog.text
        assert b.press("admin_reset", token=None)[0]
        assert "wizard=STANDBY" in caplog.text                              # 호출이 끝난 뒤에는 다시 남긴다


def test_auto_advance_waits_for_step_voice(tmp_path):
    # hub.wizard.voice_dir가 있으면 SAFE·WARNING·MANAGER의 자동 전환을 그 단계 음성이 끝날 때까지 미룬다
    import math, struct, wave
    from psafe.hub.runner import wizard_voice_hold
    def wav(name, secs):
        with wave.open(str(tmp_path / f"{name}.wav"), "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(22050)
            w.writeframes(b"".join(struct.pack("<h", int(3000 * math.sin(i / 9))) for i in range(int(22050 * secs))))
    wav("safe", 4.0); wav("warning", 7.0); wav("manager", 6.0)
    hold = wizard_voice_hold(str(tmp_path))
    assert hold == pytest.approx({S.SAFE: 4.0, S.WARNING: 7.0, S.ALERT: 6.0}, abs=0.01)    # manager.wav는 ALERT 음성   # 없는 파일은 기다리지 않음
    assert wizard_voice_hold(None) == {}
    b = Bench(voice_dir=str(tmp_path))
    assert b.hub.wizard.voice_hold_s == hold


# ---- 적외선 조명 (ESP32) 연동 (2026-12-07) ----

class FakeLight:
    """hub/light.py LightControl 대역. set() 기록, ok가 True일 때만 켬이 확인된다."""

    def __init__(self):
        self.calls: list[bool] = []
        self.ok = False
        self._want = False

    def set(self, on):
        self.calls.append(on)
        self._want = on

    def confirmed_on(self):
        return self._want and self.ok

    def close(self):
        pass


def light_bench(timeout_s=10.0):
    b = Bench()
    b.hub.light = FakeLight()
    b.hub.wizard.light_timeout_s = timeout_s
    b.tick()
    b.report({"A": None, "B": None})
    b.press("start")
    return b


def test_hub_turns_light_on_waits_for_esp32_then_sends_confirm_and_turns_off_at_result():
    b = light_bench()
    assert b.hub.light.calls == [False]                                    # C 시작 때 한 번 끔
    accepted, v = b.press("analyze")
    assert accepted and v.wizard.step == S.ANALYZING and b.hub.light.calls == [False, True]
    for _ in range(5):
        b.report({"A": None, "B": None})
        b.tick()
    assert b.ctl["A"].confirm_id is None                                   # ESP32 답 전에는 분석을 보내지 않는다
    b.hub.light.ok = True                                                  # ESP32: 켜짐
    b.tick()
    assert b.ctl["A"].confirm_id == CID and b.ctl["B"].confirm_id == CID   # (안정 대기 0) 바로 분석 시작
    v = b.until_result({"A": "empty", "B": "empty"})
    assert v.wizard.step == S.SAFE and b.hub.light.calls[-1] is False      # 결과 = 조명 끔


def test_hub_light_not_confirmed_in_time_goes_standby_with_banner_reason():
    b = light_bench(timeout_s=2.0)
    b.press("analyze")
    for _ in range(12):
        b.report({"A": None, "B": None})
        v = b.tick()
    assert (v.wizard.step, v.wizard.reason) == (S.STANDBY, "light_failed")
    assert b.hub.light.calls[-1] is False and b.ctl["A"].confirm_id is None and not b.ctl["A"].active
    assert b.hub._light_failures == 1
