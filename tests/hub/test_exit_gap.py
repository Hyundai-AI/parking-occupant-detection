"""측면이 본 인원(recap) vs RGB 하차 인원(exit_count) 비교 -> wizard.exit_gap (참고 경고, 판정에 쓰지 않음)."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from psafe.common.verdict import Verdict, VerdictKind, WizardInfo, WizardStep
from psafe.hub.config import RecapConfig
from psafe.hub.recap import RecapStore
from psafe.hub.runner import Hub

SCREEN = Path(__file__).resolve().parents[2] / "web" / "screen"
NODE = shutil.which("node")


def _verdict(recap, exit_count):
    w = WizardInfo(WizardStep.WARNING, 1, False, 0, 3, "person_A", recap=recap, exit_count=exit_count)
    return Verdict(VerdictKind.CHECKING, "person_A", (), None, 0.0, wizard=w)


@pytest.mark.parametrize("recap, exit_count, gap", [
    ((3, ()), 2, 1),              # 측면 3명 봄, 2명 내림 -> 1명 남았을 수 있음
    ((4, ()), 0, 4),
    ((2, ()), 2, None),           # 같음 -> 경고 없음 ("모두 내림"이라는 뜻은 아니다)
    ((1, ()), 3, None),           # 측면이 덜 봄 -> 경고 없음 (측면은 하한)
    ((None, ()), 2, None),        # 측면 결과 아직 없음
    ((3, ()), None, None),        # RGB 모름
    (None, 2, None),              # recap 꺼짐
])
def test_exit_gap_only_when_side_saw_more_than_exited(recap, exit_count, gap):
    v = Hub._attach_exit_gap(None, _verdict(recap, exit_count))
    assert v.wizard.exit_gap == gap


def test_exit_gap_ignores_verdict_without_wizard():
    v = Verdict(VerdictKind.CHECKING, "checking", (), None, 0.0)
    assert Hub._attach_exit_gap(None, v) is v


def test_recap_count_is_side_sum_of_per_node_session_max():
    # FIRST(터치) 3명 -> SECOND(검사 요청) 1명: 늦은 적은 값이 앞서 본 인원을 지우지 않는다
    store = RecapStore(["A", "B"], RecapConfig(enabled=True))
    store.set_active(("b", 0))
    assert store.put_count(("b", 0), "A", 3) == "ok"
    assert store.put_count(("b", 0), "A", 1) == "ok"
    assert store.listing()[0] == 3
    store.put_count(("b", 0), "B", 2)
    assert store.listing()[0] == 5                   # A 3 + B 2: 측면은 합 (양쪽으로 내리면 최댓값은 한쪽만 센다)
    for _ in range(40):
        store.put_count(("b", 0), "A", 99)
    store.put_count(("b", 0), "B", 99)
    assert store.listing()[0] == 99                  # 계약 상한
    store.set_active(("b", 1))                       # 새 세션: 처음부터
    assert store.listing()[0] is None


def test_hub_recap_ignores_exit_nodes():
    # RGB(exit 노드)가 올린 인원은 측면 인원이 아니다 (출입문 앞 운전자·행인 -> 경고 과다)
    from psafe.common.clock import FakeClock
    from psafe.common.transport import LoopbackNetwork
    from psafe.hub.config import parse_hub_config
    clock = FakeClock()
    cfg = parse_hub_config({
        "hub": {"nodes": [{"name": "A", "address": "a:5006"}, {"name": "RGB", "address": "r:5008"}],
                "wizard": {"enabled": True, "light_settle_s": 0.0, "exit_nodes": ["RGB"]}, "recap": {"enabled": True}},
        "outputs": [],
    })
    hub = Hub(cfg, clock, transport=LoopbackNetwork(clock).endpoint(("c", 5005)))
    assert hub.recap.nodes == frozenset({"A"})


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_js_adds_side_warning_only_with_gap():
    q1 = json.loads((SCREEN / "samples" / "wizard_welcome.json").read_text(encoding="utf-8"))
    gap = json.loads((SCREEN / "samples" / "wizard_welcome_gap.json").read_text(encoding="utf-8"))
    code = (f"const S = require({json.dumps(str((SCREEN / 'app.js').resolve()))});\n"
            f"const q1 = {json.dumps(q1)}, gap = {json.dumps(gap)};\n"
            "const bad = JSON.parse(JSON.stringify(gap)); bad.wizard.exit_gap = 0;\n"
            "const badurl = JSON.parse(JSON.stringify(gap)); badurl.wizard.recap.photos = ['http://x/a.jpg'];\n"
            "console.log(JSON.stringify([S.exitCountText(q1.wizard), S.exitCountText(gap.wizard),"
            " S.validate(gap), S.validate(bad), S.validate(badurl)]));")
    r = subprocess.run([NODE, "-e", code], capture_output=True, text=True, encoding="utf-8", timeout=20)
    assert r.returncode == 0, r.stderr
    plain, warn, ok, bad, badurl = json.loads(r.stdout.strip().splitlines()[-1])
    assert plain == "출입문 하차 감지 2명 (참고)"
    assert warn == "출입문 하차 감지 2명 (참고) · 측면 카메라에 3명 보임: 차 안을 다시 살펴 주세요"
    assert ok is None and bad == "wizard.exit_gap" and badurl == "wizard.recap.photos"
