"""C 전체(루프백) + 진입 확인: 입구 문 -> 창문 안내 -> 탑승 N -> RGB 하차 M -> 터치 -> 검사 -> N = M 확인."""

import json
import urllib.request

import pytest

from psafe.common.clock import FakeClock
from psafe.common.messages import Control, Report, decode, encode
from psafe.common.packets import State
from psafe.common.transport import LoopbackNetwork
from psafe.common.verdict import WizardStep as S
from psafe.hub import Hub
from psafe.hub.config import parse_hub_config
from psafe.ui.output_fsm import OutputFsm
from psafe_v3.config import parse_v3_config
from psafe_v3.entry import EntryConfig
from psafe_v3.extension import EntryExtension
from psafe_v3.inputs import InputServer, InputState, parse_value

ADDR = {"A": ("a", 5006), "B": ("b", 5007), "RGB": ("r", 5008)}


class Bench:
    def __init__(self, **entry):
        self.clock = FakeClock()
        net = LoopbackNetwork(self.clock)
        cfg = parse_hub_config({"hub": {
            "bind": "c:5005",
            "nodes": [{"name": n, "address": f"{h}:{p}"} for n, (h, p) in ADDR.items()],
            "wizard": {"enabled": True, "light_settle_s": 0.0, "exit_nodes": ["RGB"], "max_retries": 3},
        }, "outputs": []})
        self.hub = Hub(cfg, self.clock, transport=net.endpoint(("c", 5005)), outputs=[])
        self.hub.transport.open()
        self.inputs = InputState()
        self.ext = EntryExtension(EntryConfig(**{"arrive_delay_s": 5, "reprompt_s": 10, "giveup_s": 20,
                                                 "settle_s": 1, "count_s": 3, **entry}), self.inputs)
        self.ext.attach(self.hub)
        self.eps = {n: net.endpoint(a) for n, a in ADDR.items()}
        for ep in self.eps.values():
            ep.open()
        self.seq = dict.fromkeys(ADDR, 0)
        self.inside = 0          # 차 안 사람 (검사 때 A·B가 occupied/empty로 답한다)
        self.side = {"A": 0, "B": 0}   # 진입 때 각 카메라가 세는 인원 (자기 쪽 좌석)
        self.exits = 0           # RGB 누적 하차
        self.out = OutputFsm()
        self.voices = []
        self._voice_seq = 0
        self.active = False
        self.echo = None          # 노드가 마지막으로 받은 Control seq (실제 노드처럼 echo: C가 근거 나이를 계산)

    def _report(self, node, awake):
        self.seq[node] += 1
        cid = self.hub.wizard.confirm_id
        echo = dict(echo_seq=self.echo, echo_hold_ms=0) if self.echo is not None else {}
        if node == "RGB":
            r = Report(node, "bR", self.seq[node], State.CLEAR, True, 0, "clear", 100, cid,
                       None if cid is None else "empty", exit_total=self.exits, enter_total=0, **echo)
        elif not awake:
            r = Report(node, "b" + node, self.seq[node], State.INIT, False, 0, "standby", None, None, None, **echo)
        else:
            occ = self.inside > 0
            st, safe = (State.OCCUPIED, False) if occ else (State.CLEAR, True)
            confirm = None if cid is None else ("occupied" if occ else "empty")
            r = Report(node, "b" + node, self.seq[node], st, safe, self.side[node], "person" if occ else "clear", 100,
                       cid, confirm, **echo)
        self.eps[node].send(encode(r), ("c", 5005))

    def beat(self, n=1):
        v = None
        for _ in range(n):
            for node in ADDR:
                self._report(node, self.active)
            while self.hub.poll(0):
                pass
            v = self.hub.tick()
            for ep in self.eps.values():                       # 노드가 받는 Control (active)
                while (got := ep.recv(0)) is not None:
                    m = decode(got[0])
                    if isinstance(m, Control):
                        self.active = m.active
                        self.echo = m.seq
            f = self.out.step(v, self.clock.now())
            if f.voice_seq != self._voice_seq:
                self._voice_seq = f.voice_seq
                self.voices.append(f.voice_name)
            self.clock.advance(0.2)
        return v

    def secs(self, s):
        return self.beat(int(round(s / 0.2)))

    def press(self, action):
        assert self.hub.queue_action(action, self.hub.wizard.token) is not None
        return self.beat()

    def enter_and_count(self, a, b=0):
        """입구 문 열림 -> 안내 -> 창문 내림 -> 세기 -> 창문 올림. a·b: 각 카메라 쪽 인원."""
        self.inside = a + b
        self.side = {"A": a, "B": b}
        self.inputs.set("door", True)
        self.secs(5.2)
        self.inputs.set("window", True)
        self.secs(0.4)
        assert self.active                                     # 위저드는 대기인데 노드가 깨어 있다
        self.secs(4.4)
        self.inputs.set("window", False)
        self.side = {"A": 0, "B": 0}


def test_counted_and_all_exited_passes():
    b = Bench()
    b.secs(1)
    assert not b.active                                        # 대기: 노드 휴면
    b.enter_and_count(1, 1)                                    # 운전자(A쪽) + 조수석(B쪽)
    v = b.beat()
    assert v.wizard.step == S.STANDBY and v.wizard.entry == "counted" and v.wizard.occupant_count == 2
    assert b.voices == ["window_down", "window_up_exit"]
    assert not b.active                                        # 다 셌으면 다시 휴면
    b.inside, b.exits = 0, 2                                   # 2명 내림 (RGB)
    b.secs(2)
    b.press("start")
    v = b.press("analyze")
    v = b.secs(3.4)                                            # 3초 분석
    assert v.wizard.step == S.SAFE and v.wizard.exit_count == 2


def test_mismatch_blocks_until_late_exit_is_counted():
    b = Bench()
    b.enter_and_count(1, 1)
    b.inside, b.exits = 0, 1                                   # 1명만 하차로 셈 (1명 남았을 수 있음)
    b.secs(1)
    b.press("start")
    b.press("analyze")
    v = b.secs(3.4)
    assert v.wizard.step == S.WARN_UNKNOWN and v.wizard.reason == "occupant_mismatch"
    frame = b.out.step(v, b.clock.now())
    assert "탑승 2명 · 하차 1명" in frame.display.message      # 화면 문구에 N·M
    b.press("recheck")
    v = b.secs(3.4)
    assert v.wizard.step == S.WARN_UNKNOWN                     # 빈 차 검사만으로는 풀리지 않는다
    b.exits = 2                                                # 남아 있던 사람이 내림 -> RGB가 셈
    b.secs(0.4)
    b.press("recheck")
    v = b.secs(3.4)
    assert v.wizard.step == S.SAFE


def test_ignored_window_prompt_never_auto_passes():
    b = Bench()
    b.inside, b.side = 1, {"A": 1, "B": 0}
    b.inputs.set("door", True)
    b.secs(36)                                                 # 안내 2번 무시
    assert b.voices == ["window_down", "window_down"]
    v = b.beat()
    assert v.wizard.entry == "unverified" and v.wizard.occupant_count is None
    b.inside, b.exits, b.side = 0, 1, {"A": 0, "B": 0}
    b.press("start")
    for _ in range(2):
        b.press("analyze" if b.hub.wizard.current == S.WELCOME else "recheck")
        v = b.secs(3.4)
        assert v.wizard.step == S.WARN_UNKNOWN and v.wizard.reason == "occupants_unverified"
    b.press("recheck")
    v = b.secs(3.4)
    assert v.wizard.step == S.WARN_UNKNOWN                     # 확인 불가는 실패로 세지 않는다: 통과도 호출도 없음


def test_touch_before_count_is_unverified_and_door_close_resets():
    b = Bench()
    b.inputs.set("door", True)
    b.secs(2)
    b.press("start")                                           # 운전자가 안내 전에 내려서 터치
    v = b.beat()
    assert v.wizard.entry == "unverified"
    b.inputs.set("door", False)
    v = b.beat()
    assert v.wizard.entry == "idle" and b.ext.fsm.door_opened_at is None


def test_exit_count_starts_at_door_open_not_before():
    b = Bench()
    b.exits = 3                                                # 앞 차량의 하차 (문 열림 전)
    b.secs(2)
    b.enter_and_count(1)
    b.inside, b.exits = 0, 4
    b.secs(1)
    v = b.press("start")
    assert v.wizard.exit_count == 1


def test_left_and_right_occupants_are_not_merged_into_one():
    """최악의 경우: 운전자(A쪽) + 오른쪽 뒤 아이(B쪽), 운전자만 내림. max면 N = M = 1로 통과해 버린다."""
    b = Bench()
    b.enter_and_count(1, 1)
    assert b.ext.fsm.occupants == 2                            # sum (기본)
    b.inside, b.exits = 0, 1        # 운전자만 내림. 아이는 남았지만 검사가 못 보는 최악을 가정 (모두 empty)
    b.secs(1)
    b.press("start")
    b.press("analyze")
    v = b.secs(3.4)
    assert v.wizard.step == S.WARN_UNKNOWN and v.wizard.reason == "occupant_mismatch"


def test_zero_occupants_is_unverified_not_counted():
    b = Bench()
    b.enter_and_count(0, 0)                                    # 창문을 안 내렸거나 못 봄
    v = b.beat()
    assert v.wizard.entry == "unverified" and v.wizard.occupant_count is None
    assert b.voices == ["window_down"]                         # "확인되었습니다"를 말하지 않는다
    b.secs(1)
    b.press("start")
    b.press("analyze")
    v = b.secs(3.4)
    assert v.wizard.step == S.WARN_UNKNOWN and v.wizard.reason == "occupants_unverified"


def test_gate_sees_exit_counted_in_the_same_heartbeat():
    """검사가 끝나는 하트비트에 마지막 사람의 하차가 들어와도 바로 N = M으로 통과 (한 하트비트 늦게 읽지 않는다)."""
    b = Bench()
    b.enter_and_count(1, 1)
    b.exits = 1
    b.secs(1)
    b.press("start")
    b.press("analyze")
    b.inside = 0
    b.exits = 2                                                # 검사 답과 같은 하트비트에 도착
    v = b.beat()
    while v.wizard.step == S.ANALYZING:
        v = b.beat()
    assert v.wizard.step == S.SAFE


def test_attach_requires_wizard_exit_nodes_and_known_count_nodes():
    clock = FakeClock()
    net = LoopbackNetwork(clock)
    cfg = parse_hub_config({"hub": {"bind": "c:5005", "nodes": [{"name": "A", "address": "a:5006"}],
                                    "wizard": {"enabled": True, "light_settle_s": 0.0}}, "outputs": []})
    hub = Hub(cfg, clock, transport=net.endpoint(("c", 5005)), outputs=[])
    with pytest.raises(ValueError, match="exit_nodes"):
        EntryExtension(EntryConfig(), InputState()).attach(hub)
    b = Bench()
    with pytest.raises(ValueError, match="count_nodes"):
        EntryExtension(EntryConfig(count_nodes=["A", "Z"]), InputState()).attach(b.hub)


@pytest.mark.parametrize("body, value", [(b"1", True), (b"0", False), (b' {"value": 1} ', True),
                                         (b'{"value": 0}', False)])
def test_parse_value(body, value):
    assert parse_value(body) is value


@pytest.mark.parametrize("body", [b"2", b"yes", b'{"value": 2}', b"[1]", b"", b'{"value": true}',
                                  b'{"value": 1.0}'])
def test_parse_value_rejects(body):
    with pytest.raises(ValueError):
        parse_value(body)


def test_input_server_round_trip():
    st = InputState()
    srv = InputServer(st, ("127.0.0.1", 0))
    srv.open()
    try:
        url = f"http://127.0.0.1:{srv.port}/api/input"
        req = urllib.request.Request(f"{url}/door", data=b"1", method="POST")
        with urllib.request.urlopen(req, timeout=3) as r:
            assert json.loads(r.read())["door"] == 1
        with urllib.request.urlopen(url, timeout=3) as r:
            assert json.loads(r.read()) == {"door": 1, "window": 0}
        bad = urllib.request.Request(f"{url}/door", data=b"7", method="POST")
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(bad, timeout=3)
        assert e.value.code == 400 and st.get("door")
        import http.client
        conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=3)
        conn.putrequest("POST", "/api/input/door")
        conn.putheader("Content-Length", "abc")
        conn.endheaders()
        assert conn.getresponse().status == 400
        conn.close()
    finally:
        srv.close()


def test_repo_v3_config_loads():
    from pathlib import Path
    import yaml
    root = Path(__file__).resolve().parents[2]
    cfg = parse_v3_config(yaml.safe_load((root / "config" / "v3" / "entry.yaml").read_text(encoding="utf-8")))
    assert cfg.entry.window_mode == "signal" and cfg.entry.fusion == "sum" and cfg.input_bind[1] == 8090
    with pytest.raises(ValueError):
        parse_v3_config({"entry": {"nope": 1}})
