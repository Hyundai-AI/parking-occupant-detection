"""RGB 하차 인원 표시: RGB Report(exit_total) -> C(hub/exit_count.py) -> 상태 JSON wizard.exit_count -> 화면 문구."""

import json
from dataclasses import replace

import pytest

from psafe.common.clock import FakeClock
from psafe.common.config import ConfigError
from psafe.common.messages import Report, encode
from psafe.common.packets import State
from psafe.common.transport import LoopbackNetwork
from psafe.ui.contract import ContractError, WizardMsg, from_json, to_json

from tests.ui.test_wizard_screen import msg, needs_node, run_js


# ---- contract ------------------------------------------------------------------

def test_exit_count_round_trips_and_defaults_to_unknown():
    m = replace(msg("yellow", "CHECKING", "WARNING"), wizard=WizardMsg("WARNING", 3, 0, 2, "person_A", ("exited",),
                                                                         exit_count=2))
    assert from_json(to_json(m)).wizard.exit_count == 2
    o = json.loads(to_json(msg("yellow", "CHECKING", "WARNING")))
    del o["wizard"]["exit_count"]                                     # 예전 C: 필드 없음 -> 모름
    assert from_json(json.dumps(o)).wizard.exit_count is None
    with pytest.raises(ContractError):
        replace(m, wizard=replace(m.wizard, exit_count=-1))


# ---- 화면 JS ------------------------------------------------------------------

@needs_node
def test_js_shows_exit_count_only_when_known_and_on_session_screens():
    q1 = json.loads(open("web/screen/samples/wizard_welcome.json", encoding="utf-8").read())   # 인사 화면, 2명
    out = run_js(f"""
      const q1 = {json.dumps(q1)};
      out.valid = S.validate(q1);
      out.q1 = S.exitCountText(q1.wizard);
      out.standby = S.exitCountText(Object.assign({{}}, q1.wizard, {{ step: "STANDBY", reason: "standby" }}));
      out.detecting = S.exitCountText(Object.assign({{}}, q1.wizard, {{ step: "ANALYZING" }}));
      out.admin_wait = S.exitCountText(Object.assign({{}}, q1.wizard, {{ step: "MANAGER" }}));
      out.unknown = S.exitCountText(Object.assign({{}}, q1.wizard, {{ exit_count: null }}));
      out.zero = S.exitCountText(Object.assign({{}}, q1.wizard, {{ exit_count: 0 }}));
      const bad = JSON.parse(JSON.stringify(q1)); bad.wizard.exit_count = "2";
      out.bad = S.validate(bad);
      const neg = JSON.parse(JSON.stringify(q1)); neg.wizard.exit_count = -1;
      out.neg = S.validate(neg);
    """)
    assert out["valid"] is None
    assert out["q1"] == "출입문 하차 감지 2명 (참고)"                  # 예시 wizard_welcome은 2명
    assert out["standby"] == out["detecting"] == out["unknown"] == ""    # 모름은 0명이 아니다: 표시 안 함
    assert out["admin_wait"] == "출입문 하차 감지 2명 (참고)"            # 관리자 호출 완료 화면에서도 본다
    assert out["zero"] == "출입문 하차 감지 0명 (참고)"
    assert out["bad"] == out["neg"] == "wizard.exit_count"


# ---- C 전체 (루프백) ------------------------------------------------------------

def _hub(clock, net, exit_nodes=("RGB",)):
    from psafe.hub import Hub
    from psafe.hub.config import parse_hub_config
    cfg = parse_hub_config({"hub": {
        "bind": "c:5005",
        "nodes": [{"name": "A", "address": "a:5006"}, {"name": "RGB", "address": "r:5008"}],
        "wizard": {"enabled": True, "light_settle_s": 0.0, "exit_nodes": list(exit_nodes), "exit_window_s": 60},
    }, "outputs": []})
    hub = Hub(cfg, clock, transport=net.endpoint(("c", 5005)), outputs=[])
    hub.transport.open()
    return hub


def test_hub_puts_rgb_exit_count_on_the_wizard_after_touch():
    clock = FakeClock()
    net = LoopbackNetwork(clock)
    hub = _hub(clock, net)
    a, rgb = net.endpoint(("a", 5006)), net.endpoint(("r", 5008))
    a.open()
    rgb.open()
    seq = {"A": 0, "RGB": 0}

    def report(ep, node, ex=None):
        seq[node] += 1
        ep.send(encode(Report(node, "b" + node, seq[node], State.CLEAR, True, 0, "clear", 100, None, None,
                              exit_total=ex, enter_total=0 if ex is not None else None)), ("c", 5005))

    def beat(ex):
        report(a, "A")
        report(rgb, "RGB", ex)
        while hub.poll(0):
            pass
        v = hub.tick()
        clock.advance(0.2)
        return v

    for _ in range(5):
        assert beat(4).wizard.exit_count is None                      # 대기 화면: 표시 안 함
    clock.advance(5)
    beat(4)
    beat(6)                                                           # 차에서 2명 내림 (터치 전)
    assert hub.queue_action("start", hub.wizard.token) is not None   # 화면 터치 (다음 tick에 처리)
    v = beat(6)
    assert (v.wizard.step.value, v.wizard.reason) == ("STANDBY", "welcome") and v.wizard.exit_count == 2


def test_hub_without_exit_nodes_never_sets_exit_count():
    clock = FakeClock()
    hub = _hub(clock, LoopbackNetwork(clock), exit_nodes=())
    assert hub.exit_counter is None and hub.tick().wizard.exit_count is None


def test_hub_config_rejects_unknown_exit_node():
    from psafe.hub.config import parse_hub_config
    with pytest.raises(ConfigError):
        parse_hub_config({"hub": {"nodes": [{"name": "A", "address": "a:1"}],
                                  "wizard": {"enabled": True, "light_settle_s": 0.0, "exit_nodes": ["RGB"]}}, "outputs": []})
