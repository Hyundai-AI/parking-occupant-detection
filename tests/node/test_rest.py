"""노드 휴면·기동 (Control.active, 프로토콜 v4): C의 대기 화면 동안 추론을 쉬고, 깨면 처음부터 다시 본다."""

from psafe.common.clock import FakeClock
from psafe.common.messages import Control, decode, encode
from psafe.common.packets import State
from psafe.common.transport import Address, Transport
from psafe.node.app import build
from psafe.node.config import parse_config
from psafe.node.detectors.dummy import DummyDetector
from psafe.node.runners import SyncRunner
from psafe.node.sources.scenario import parse_scenario

HUB: Address = ("c", 5005)


class CountingDetector(DummyDetector):
    def __init__(self, clock):
        super().__init__(clock)
        self.calls = 0

    def predict(self, pkt):
        self.calls += 1
        return super().predict(pkt)


def node_cfg(timeline):
    cfg = parse_config({
        "source": {"name": "dummy", "options": {"scenario": "unused", "width": 64, "height": 48}},
        "model": {"name": "dummy", "options": {}},
        "outputs": [],
        "fsm": {"clear_time_s": 0.5, "clear_min_frames": 5},
        "runner": {"mode": "sync", "metrics_interval_s": 60},
        "link": {"node": "A", "hub": "c:5005", "confirm_frames": 5},
    })
    cfg.source.options["scenario"] = parse_scenario({"fps": 15, "timeline": timeline})
    return cfg


class SleepyHub(Transport):
    """wake_at 전까지 active=false(휴면)를 보내고, 그 뒤 true를 보내는 가짜 C. 받은 Report를 기록한다."""

    def __init__(self, clock, wake_at: float, sleep_again_at: float = 1e9, silent: bool = False):
        self.clock, self.wake_at, self.sleep_again_at, self.silent = clock, wake_at, sleep_again_at, silent
        self._next, self._seq = 0.0, 0
        self.reports = []

    def send(self, data, to):
        self.reports.append((self.clock.now(), decode(data)))

    def recv(self, timeout):
        now = self.clock.now()
        if self.silent or now < self._next:
            return None
        self._next, self._seq = now + 0.2, self._seq + 1
        active = self.wake_at <= now < self.sleep_again_at
        return encode(Control("C", "cb", self._seq, None, active)), HUB


def run(hub_kwargs, timeline=None, rest=True):
    cfg = node_cfg(timeline or [{"from": 0, "to": 4, "objects": []}])
    cfg.link.rest_on_standby = rest
    clock = FakeClock()
    hub = SleepyHub(clock, **hub_kwargs)
    c = build(cfg, clock=clock, transport=hub)
    c.detector = CountingDetector(clock)
    r = SyncRunner(c).run()
    return hub, c, r


def test_resting_node_skips_inference_and_reports_standby():
    hub, c, r = run({"wake_at": 2.0})
    resting = [rep for t, rep in hub.reports if 0.3 < t < 2.0]
    assert resting and all((rep.state, rep.reason, rep.safe) == (State.INIT, "standby", False) for rep in resting)
    assert all(rep.evidence_age_ms is None for rep in resting)        # 근거 없음
    frames_awake = r.frames
    assert 0 < c.detector.calls <= frames_awake                       # 쉬는 동안은 검출기를 부르지 않았다
    awake = [rep for t, rep in hub.reports if t > 2.0 and rep.reason != "shutdown"]
    states = [rep.state for rep in awake]
    assert State.FAULT not in states                                  # 쉬는 동안의 공백을 frame_gap으로 보지 않는다
    assert states[0] == State.VERIFYING and State.CLEAR in states     # 깨면 처음부터 다시 비어 있음 확인


def test_node_sleeps_again_when_c_returns_to_standby():
    hub, c, _ = run({"wake_at": 0.0, "sleep_again_at": 2.0})
    after = [rep for t, rep in hub.reports if 2.3 < t < 3.9]
    assert after and all(rep.reason == "standby" for rep in after)


def test_node_keeps_detecting_when_c_is_silent():
    # C 무응답이면 휴면 지시를 모르므로 스스로 판단을 계속한다 (기존 동작)
    hub, c, r = run({"wake_at": 1e9, "silent": True})
    assert c.detector.calls == r.frames > 0
    assert all(rep.reason != "standby" for _, rep in hub.reports)


def test_person_seen_right_after_wake_is_occupied():
    hub, _, _ = run({"wake_at": 2.0}, [{"from": 0, "to": 4, "objects": ["person"]}])
    resting = [rep for t, rep in hub.reports if 0.3 < t < 2.0]
    assert all(rep.state == State.INIT for rep in resting)            # 쉬는 동안은 사람을 보지 않는다 (N 유지)
    first_awake = next(rep for t, rep in hub.reports if t > 2.0)
    assert first_awake.state == State.OCCUPIED and first_awake.count == 1


def test_threaded_node_rests_then_wakes_and_answers_confirm():
    """실제 스레드(Pi에서 쓰는 실행기): 휴면 -> 깨어남 -> 검사 요청에 empty로 답한다."""
    import threading
    import time

    from psafe.common.clock import RealClock
    from psafe.common.transport import LoopbackNetwork
    from psafe.node.runners import ThreadedRunner

    node_addr: Address = ("a", 5006)
    cfg = node_cfg([{"from": 0, "to": 3.5, "objects": []}])
    cfg.runner.mode = "threaded"
    clock = RealClock()
    net = LoopbackNetwork(clock)
    hub = net.endpoint(HUB)
    hub.open()
    c = build(cfg, clock=clock, transport=net.endpoint(node_addr))
    c.detector = CountingDetector(clock)
    got: list[tuple[float, object]] = []
    stop = threading.Event()
    t0 = time.monotonic()

    def fake_c():
        seq = 0
        while not stop.is_set():
            seq += 1
            t = time.monotonic() - t0
            active = t > 1.2                                          # 1.2 s까지 대기 화면(휴면)
            cid = 7 if t > 1.6 else None                              # 그 뒤 Q1 '예'
            hub.send(encode(Control("C", "cb", seq, cid, active)), node_addr)
            while (m := hub.recv(0)) is not None:
                got.append((time.monotonic() - t0, decode(m[0])))
            stop.wait(0.1)

    th = threading.Thread(target=fake_c, daemon=True)
    th.start()
    r = ThreadedRunner(c).run()
    stop.set()
    th.join(1)
    hub.close()

    assert r.error is None
    resting = [rep for t, rep in got if 0.5 < t < 1.1]
    assert resting and all(rep.reason == "standby" and rep.state == State.INIT for rep in resting)
    assert "empty" in [rep.confirm for t, rep in got if t > 1.6]
    assert c.detector.calls == r.frames                               # 추론은 깨어 있는 동안 처리한 프레임에만


def test_rest_on_standby_false_keeps_inferring_while_c_is_in_standby():
    # RGB 하차 계수: 사람이 내리는 순간은 터치 전(대기)이므로 대기 중에도 검출기를 돌린다
    hub, c, r = run({"wake_at": 1e9}, [{"from": 0, "to": 4, "objects": ["person"]}], rest=False)
    assert c.detector.calls == r.frames > 0
    standby = [rep for t, rep in hub.reports if 0.3 < t < 3.9]
    assert standby and all(rep.reason != "standby" for rep in standby)
    assert any(rep.state == State.OCCUPIED for rep in standby)


def test_rest_on_standby_must_be_bool():
    import pytest

    from psafe.common.config import ConfigError
    with pytest.raises(ConfigError):
        parse_config({"source": {"name": "dummy"}, "model": {"name": "dummy"},
                      "link": {"node": "A", "hub": "c:5005", "rest_on_standby": "no"}})
