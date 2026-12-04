"""측면이 본 인원(recap) vs RGB 하차 인원(exit_count) 비교 -> wizard.exit_gap (참고 경고, 판정에 쓰지 않음)."""

import json
import logging
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from psafe.common.verdict import Verdict, VerdictKind, WizardInfo, WizardStep
from psafe.hub.config import RecapConfig
from psafe.hub.recap import RecapStore
from psafe.hub.runner import Hub
from psafe_v2 import node as v2node
from psafe_v2.analysis.handler import AnalysisHandler

SCREEN = Path(__file__).resolve().parents[2] / "web" / "screen"
NODE = shutil.which("node")


def _verdict(recap, exit_count):
    w = WizardInfo(WizardStep.Q1, 1, False, 0, 3, "q1", recap=recap, exit_count=exit_count)
    return Verdict(VerdictKind.CHECKING, "q1", (), None, 0.0, wizard=w)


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


def test_recap_url_from_evidence_url():
    assert v2node.recap_url("http://192.168.20.30:8080/api/evidence") == "http://192.168.20.30:8080/api/recap"
    assert v2node.recap_url("http://C:8080/api/evidence/") == "http://C:8080/api/recap"


def test_build_uploader_needs_link_and_evidence(caplog):
    c = SimpleNamespace(link=None, cfg=SimpleNamespace(evidence=None))
    with caplog.at_level(logging.WARNING, "psafe_v2"):
        assert v2node.build_uploader(c) is None
    assert "NOT sent to C" in caplog.text


class _Uploader:
    def __init__(self):
        self.calls = []

    def submit(self, key, count, jpegs):
        self.calls.append((key, count, list(jpegs)))
        return True


def test_publisher_submits_with_given_key():
    up = _Uploader()
    r = SimpleNamespace(min_count=2, photos=[SimpleNamespace(jpeg=b"j0"), SimpleNamespace(jpeg=b"j1")])
    v2node._publisher(up)(r, ("boot", 7))
    assert up.calls == [(("boot", 7), 2, [b"j0", b"j1"])]


def _handler(min_count, publish, session=lambda: ("boot", 1), on_analyze=None):
    result = SimpleNamespace(min_count=min_count, selected=8, frames_in=40, errors=0, frames=[], elapsed_s=0.1,
                             photos=[])

    def analyze(frames):
        if on_analyze:
            on_analyze()
        return result
    return AnalysisHandler(SimpleNamespace(analyze=analyze), "A", publish=publish, session=session)


EV = SimpleNamespace(kind=SimpleNamespace(value="first"), session=1, frames=[])


def test_handler_publishes_known_counts_and_survives_publish_errors():
    sent = []
    _handler(2, lambda r, k: sent.append((r.min_count, k)))(EV)
    _handler(None, lambda r, k: sent.append((r.min_count, k)))(EV)       # 모름(None)은 보내지 않는다
    _handler(3, lambda r, k: sent.append((r.min_count, k)), session=lambda: None)(EV)   # 세션 없음
    assert sent == [(2, ("boot", 1))]

    def boom(r, k):
        raise RuntimeError("network")
    h = _handler(1, boom)
    h(EV)                                            # 예외가 분석·녹화를 멈추지 않는다
    assert h.count == 1


def test_handler_takes_session_key_before_analysis():
    # 회귀 (Gemini 리뷰): 분석 도중 C가 새 세션으로 넘어가도, 결과는 동결 때의 세션 키를 단다 (업로더가 stale로 거름)
    state = {"key": ("boot", 1)}
    sent = []
    h = _handler(2, lambda r, k: sent.append(k), session=lambda: state["key"],
                 on_analyze=lambda: state.update(key=("boot", 2)))
    h(EV)
    assert sent == [("boot", 1)]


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


def test_field_configs_turn_the_comparison_on():
    from psafe.common.config import read_yaml
    from psafe.hub.config import parse_hub_config
    from psafe_v2.config import load_v2_config
    root = Path(__file__).resolve().parents[2]
    hub = parse_hub_config(read_yaml(root / "config" / "field" / "hub_c.yaml")).hub
    assert hub.recap.enabled and hub.wizard.exit_nodes == ["RGB"]
    v2 = load_v2_config(root / "config" / "v2" / "recording.yaml")
    assert v2.analysis.upload and v2.recording.motion_threshold == 2.0
