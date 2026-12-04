"""psafe_v2 2단위: 동결 신호 · RecordingSource · 노드 연결 · 실행 진입점."""

import json
import logging
from pathlib import Path

import cv2
import numpy as np
import pytest

from psafe.common.clock import FakeClock
from psafe.common.messages import Control, encode
from psafe.common.packets import FramePacket
from psafe.common.transport import LoopbackNetwork
from psafe.node.app import build
from psafe.node.config import parse_config
from psafe.node.runners import SyncRunner
from psafe.node.sources.source_api import Source
from psafe_v2.__main__ import main
from psafe_v2.config import RecordingConfig, V2Config
from psafe_v2.node import attach_recording
from psafe_v2.recording.dump import DumpWriter
from psafe_v2.recording.recorder import Recorder
from psafe_v2.recording.source import RecordingSource
from psafe_v2.recording.trigger import FreezeKind, FreezeTrigger, LinkView

FPS = 30.0


def moving(i, w=320, h=240):
    img = np.full((h, w, 3), 30, np.uint8)
    x = (i * 20) % (w - 100)
    img[50:200, x:x + 100] = 255
    return img


# ---- 동결 신호 (순수 로직) ------------------------------------------------------

STANDBY = LinkView(hub_alive=True, active=False, requested=False)
AWAKE = LinkView(hub_alive=True, active=True, requested=False)
REQUEST = LinkView(hub_alive=True, active=True, requested=True)
DEAD = LinkView(hub_alive=False, active=True, requested=False)   # C 무응답이면 active()는 True


def run(trigger, views):
    return [trigger.step(v) for v in views]


def test_touch_after_standby_is_first_freeze_then_request_is_second():
    evs = run(FreezeTrigger(), [STANDBY, STANDBY, AWAKE, AWAKE, REQUEST, REQUEST, AWAKE])
    assert [e.standby for e in evs] == [True, False, False, False, False, False, False]
    assert [e.freeze for e in evs] == [None, None, FreezeKind.FIRST, None, FreezeKind.SECOND, None, None]
    assert evs[2].session == evs[4].session == 1


def test_boot_while_c_already_awake_does_not_freeze():
    """노드가 켜졌을 때 C가 이미 Q1·검사 중이면 터치를 보지 못했으므로 동결하지 않는다."""
    evs = run(FreezeTrigger(), [AWAKE, REQUEST, AWAKE])
    assert all(e.freeze is None for e in evs)


def test_hub_silence_never_looks_like_a_touch():
    evs = run(FreezeTrigger(), [STANDBY, DEAD, DEAD, STANDBY])
    assert all(e.freeze is None for e in evs) and not evs[3].standby   # 대기가 이어진 것이므로 다시 지우지 않는다


def test_wifi_gap_during_session_does_not_refreeze():
    evs = run(FreezeTrigger(), [STANDBY, AWAKE, DEAD, AWAKE, REQUEST])
    assert [e.freeze for e in evs] == [None, FreezeKind.FIRST, None, None, FreezeKind.SECOND]


def test_recheck_does_not_freeze_again_and_next_session_counts_up():
    t = FreezeTrigger()
    evs = run(t, [STANDBY, AWAKE, REQUEST, AWAKE, REQUEST, STANDBY, AWAKE])
    assert [e.freeze for e in evs] == [None, FreezeKind.FIRST, FreezeKind.SECOND, None, None, None, FreezeKind.FIRST]
    assert evs[5].standby and evs[6].session == 2


def test_touch_and_q1_yes_both_missed_during_wifi_gap_gives_single_freeze():
    """대기 -> (끊김 동안 터치·Q1 예) -> 복구 첫 프레임에 이미 검사 요청: 1차 동결 하나만 (빈 2차 없음)."""
    evs = run(FreezeTrigger(), [STANDBY, DEAD, DEAD, REQUEST, REQUEST, AWAKE, REQUEST])
    assert [e.freeze for e in evs] == [None, None, None, FreezeKind.FIRST, None, None, None]


def test_wake_without_session_is_not_a_touch_when_session_needed():
    """psafe_v3 진입 확인: C가 인원을 세려고 세션 번호 없이 깨운다 -> 동결·분석 없음. 진짜 터치는 세션 번호가 있다."""
    entry_wake = LinkView(hub_alive=True, active=True, requested=False, session=False)
    touch = LinkView(hub_alive=True, active=True, requested=False, session=True)
    evs = run(FreezeTrigger(needs_session=True), [STANDBY, entry_wake, entry_wake, STANDBY, touch])
    assert [e.freeze for e in evs] == [None, None, None, None, FreezeKind.FIRST]
    assert [e.standby for e in evs] == [True, False, False, False, False]   # 세기가 끝나도 버퍼를 비우지 않는다
    evs = run(FreezeTrigger(), [STANDBY, entry_wake])                        # 기본(False): 예전과 같다
    assert evs[-1].freeze == FreezeKind.FIRST


def test_request_before_any_standby_is_ignored():
    assert run(FreezeTrigger(), [REQUEST])[0].freeze is None


# ---- RecordingSource (가짜 링크) ----------------------------------------------------

class FramesSource(Source):
    """moving() 프레임을 30 fps 촬영 시각으로 낸다. hook(i)로 프레임마다 테스트 동작을 끼운다."""

    def __init__(self, clock, n, hook=None, source_id="cam"):
        super().__init__(clock, source_id)
        self.n, self.i, self.hook = n, 0, hook
        self.skipped = 7
        self.opened = self.closed = False

    def open(self):
        self.opened = True

    def read(self):
        if self.i >= self.n:
            return None
        i, self.i = self.i, self.i + 1
        if self.hook:
            self.hook(i)
        if i:
            self.clock.advance(1 / FPS)
        return FramePacket(i, self.clock.now(), self.source_id, moving(i), {"visible": ()})

    def close(self):
        self.closed = True


class FakeLink:
    def __init__(self):
        self.alive, self.awake, self.requested = True, False, False

    def hub_alive(self, now):
        return self.alive

    def active(self, now):
        return self.awake or not self.alive

    def request(self, now):
        return object() if self.requested and self.alive else None


def script(link, events):
    """events = {프레임 번호: (alive, awake, requested)}"""
    def hook(i):
        if i in events:
            link.alive, link.awake, link.requested = events[i]
    return hook


def make_source(n, events, inline=True, handlers=None, recording=None):
    clock, link = FakeClock(), FakeLink()
    inner = FramesSource(clock, n, script(link, events))
    rec = Recorder.from_config(recording or RecordingConfig(), threaded=not inline)
    got = []
    src = RecordingSource(inner, rec, link, clock, on_freeze=[got.append] + (handlers or []), inline=inline)
    return src, got, inner


def drain_source(src):
    src.open()
    pkts = []
    while (p := src.read()) is not None:
        pkts.append(p)
    src.close()
    return pkts


def test_first_and_second_freeze_split_frames_by_capture_time():
    # 0~59 대기(하차 장면 녹화) -> 60 터치 -> 90 검사 요청
    src, got, _ = make_source(120, {0: (True, False, False), 60: (True, True, False), 90: (True, True, True)})
    pkts = drain_source(src)
    assert len(pkts) == 120                                     # 카메라 프레임은 하나도 빠지지 않는다
    first, second = got
    assert (first.kind, second.kind) == (FreezeKind.FIRST, FreezeKind.SECOND)
    assert first.session == second.session == 1
    assert first.frames and max(f.timestamp for f in first.frames) <= first.until == pkts[60].timestamp
    assert second.frames and min(f.timestamp for f in second.frames) > first.until
    assert max(f.timestamp for f in second.frames) <= second.until == pkts[90].timestamp
    assert first.flushed and second.flushed


def test_standby_clears_previous_session_frames():
    # 터치(30) 뒤 세션 중 녹화 -> 대기 복귀(60)에서 삭제 -> 다시 터치(90): 1차 동결에는 대기 이후 프레임만
    src, got, _ = make_source(120, {0: (True, False, False), 30: (True, True, False),
                                    60: (True, False, False), 90: (True, True, False)})
    pkts = drain_source(src)
    assert [e.kind for e in got] == [FreezeKind.FIRST, FreezeKind.FIRST]
    assert [e.session for e in got] == [1, 2]
    assert min(f.timestamp for f in got[1].frames) >= pkts[60].timestamp


def test_hub_silence_records_but_never_freezes():
    src, got, _ = make_source(60, {0: (True, False, False), 20: (False, False, False)})
    drain_source(src)
    assert got == [] and src.recorder.stats().kept > 0


def test_recording_failure_never_blocks_camera_frames(monkeypatch, caplog):
    src, got, _ = make_source(10, {})
    monkeypatch.setattr(src.recorder, "offer", lambda pkt: 1 / 0)
    with caplog.at_level(logging.ERROR):
        assert len(drain_source(src)) == 10
    assert "recording failed" in caplog.text


def test_handler_failure_is_isolated():
    calls = []

    def bad(ev):
        raise RuntimeError("boom")

    src, got, _ = make_source(40, {0: (True, False, False), 20: (True, True, False)},
                              handlers=[bad, calls.append])
    drain_source(src)
    assert len(got) == 1 and len(calls) == 1                  # 앞 handler가 실패해도 다음 handler는 불린다


def test_threaded_mode_freezes_on_worker_thread_and_close_clears():
    src, got, inner = make_source(120, {0: (True, False, False), 60: (True, True, False)}, inline=False)
    drain_source(src)                                          # close()가 v2-freeze 스레드를 끝낸다
    assert len(got) == 1 and got[0].frames
    assert inner.opened and inner.closed
    assert src.recorder.stats().buffer.frames == 0             # 종료 시 RAM 프레임을 남기지 않는다


def test_pending_freezes_are_bounded_and_capture_never_waits():
    """처리(분석·저장)가 멈춰도 read()는 기다리지 않고, 넘친 동결은 세고 버린다."""
    import threading
    from psafe_v2.recording import source as source_mod
    release = threading.Event()

    def stuck(ev):
        release.wait(5)

    # 세션 6번(대기/터치 반복): 처리 중 1건 + 대기열 MAX_PENDING_FREEZES건, 나머지는 버림
    events = {}
    for k in range(8):
        events[10 * k] = (True, False, False)
        events[10 * k + 5] = (True, True, False)
    src, got, _ = make_source(90, events, inline=False, handlers=[stuck])
    src.open()
    try:
        while src.read() is not None:
            pass
        assert src.dropped_freezes >= 8 - 1 - source_mod.MAX_PENDING_FREEZES
    finally:
        release.set()
        src.close()


def test_open_failure_closes_camera(monkeypatch):
    src, _, inner = make_source(1, {}, inline=False)
    monkeypatch.setattr(src.recorder, "start", lambda: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        src.open()
    assert inner.opened and inner.closed


def test_wrapper_exposes_inner_attributes():
    src, _, inner = make_source(1, {})
    assert src.skipped == 7 and src.source_id == "cam"


def test_no_link_is_standalone_recording():
    clock = FakeClock()
    src = RecordingSource(FramesSource(clock, 30), Recorder.from_config(RecordingConfig(), threaded=False),
                          None, clock, inline=True)
    assert len(drain_source(src)) == 30 and src.freezes == 0


# ---- 디스크 저장 (현장 시험 전용) ----------------------------------------------------

def test_dump_writer_writes_jpegs_and_meta(tmp_path, caplog):
    with caplog.at_level(logging.WARNING):
        dump = DumpWriter(tmp_path, "A")
    assert "dump is ON" in caplog.text
    src, got, _ = make_source(60, {0: (True, False, False), 40: (True, True, False)}, handlers=[dump])
    drain_source(src)
    [d] = list(tmp_path.iterdir())
    assert d.name.startswith("A_s0001_first_")
    meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
    assert len(meta["frames"]) == len(got[0].frames) > 0
    img = cv2.imread(str(d / meta["frames"][0]["file"]))
    assert img is not None and img.shape == (240, 320, 3)


# ---- 실제 NodeLink + 기존 SyncRunner (psafe 무수정) -------------------------------------

NODE, HUB = ("a", 5006), ("c", 5005)


def test_end_to_end_with_real_node_link_and_sync_runner():
    clock = FakeClock()
    net = LoopbackNetwork(clock)
    hub = net.endpoint(HUB)
    hub.open()
    seq = iter(range(1, 10_000))

    def c_sends(i):        # C: 0~59 대기, 60~ 깨어남(Q1), 90~ 검사 요청 (200 ms보다 자주 보낸다)
        active = i >= 60
        hub.send(encode(Control("C", "cb", next(seq), 5 if i >= 90 else None, active)), NODE)

    cfg = parse_config({
        "source": {"name": "dummy", "options": {"scenario": "unused"}},
        "model": {"name": "dummy"},
        "outputs": [],
        "link": {"node": "A", "hub": "c:5005", "bind": "a:5006"},
        "runner": {"mode": "sync"},
    })
    cfg.source.options["scenario"] = {"fps": 10, "timeline": [{"from": 0, "to": 1, "objects": []}]}
    from psafe.node.sources.scenario import parse_scenario
    cfg.source.options["scenario"] = parse_scenario(cfg.source.options["scenario"])
    c = build(cfg, clock=clock, transport=net.endpoint(NODE))
    c.source = FramesSource(clock, 120, c_sends, source_id="A")     # 움직이는 프레임 소스로 교체
    got = []
    src = attach_recording(c, V2Config(), extra_handlers=[got.append])
    assert c.source is src and src.inline                            # runner.mode=sync -> 스레드 없이
    SyncRunner(c).run()
    assert [e.kind for e in got] == [FreezeKind.FIRST, FreezeKind.SECOND]
    assert all(e.frames for e in got)


# ---- 실행 진입점 -------------------------------------------------------------------

def write_video(path: Path, n=45):
    w = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), FPS, (320, 240))
    assert w.isOpened()
    for i in range(n):
        w.write(moving(i))
    w.release()


def test_main_runs_video_node_with_recording(tmp_path):
    video = tmp_path / "clip.avi"
    write_video(video)
    node = tmp_path / "node.yaml"
    node.write_text(
        "source: {name: video, options: {path: '%s'}}\n"
        "model: {name: dummy}\n"
        "outputs: []\n"
        "runner: {mode: sync}\n" % video.as_posix(), encoding="utf-8")
    # 더미 검출기는 정답(meta['visible'])이 필요하다 -> 영상 소스에서는 detector_error(FAULT)로 판정되지만
    # 실행 자체(녹화 연결·종료)는 끝까지 돌아야 한다
    rec = tmp_path / "rec.yaml"
    rec.write_text("recording: {max_fps: 15}\n", encoding="utf-8")
    assert main(["--config", str(node), "--recording", str(rec), "-q"]) == 0


def node_video_yaml(tmp_path, mode="sync", loop=False):
    video = tmp_path / "clip.avi"
    write_video(video)
    node = tmp_path / "node.yaml"
    node.write_text(
        "source: {name: video, options: {path: '%s', loop: %s}}\n"
        "model: {name: dummy}\n"
        "outputs: []\n"
        "runner: {mode: %s}\n" % (video.as_posix(), str(loop).lower(), mode), encoding="utf-8")
    return node


def test_main_rejects_blank_dump_dir(tmp_path):
    assert main(["--config", str(node_video_yaml(tmp_path)), "--dump-dir", "   ", "-q"]) == 2


@pytest.mark.slow
def test_main_threaded_real_run_starts_and_stops_cleanly(tmp_path):
    """실제 ThreadedRunner + RecordingSource (capture·worker·heartbeat·v2-encode·v2-freeze 스레드) 1.5초 실행."""
    import threading
    before = {t.name for t in threading.enumerate()}
    node = node_video_yaml(tmp_path, mode="threaded", loop=True)
    assert main(["--config", str(node), "--seconds", "1.5", "-q"]) == 0
    left = {t.name for t in threading.enumerate() if t.is_alive()} - before
    assert not ({"v2-encode", "v2-freeze"} & left)


def test_main_rejects_hub_config(tmp_path):
    hub = tmp_path / "hub.yaml"
    hub.write_text("hub: {}\n", encoding="utf-8")
    assert main(["--config", str(hub), "-q"]) == 2


def test_main_reports_bad_recording_config(tmp_path):
    node = tmp_path / "node.yaml"
    node.write_text("source: {name: dummy, options: {scenario: x}}\nmodel: {name: dummy}\n", encoding="utf-8")
    rec = tmp_path / "rec.yaml"
    rec.write_text("recording: {max_fps: 0}\n", encoding="utf-8")
    assert main(["--config", str(node), "--recording", str(rec), "-q"]) == 2
