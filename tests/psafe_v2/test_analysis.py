"""psafe_v2 4단위: 동결 구간 YOLO 분석 (선별 -> 디코딩 -> 검출 -> 최소 인원 · 사진) + 노드 연결."""

import json
import logging
import os
from pathlib import Path

import cv2
import numpy as np
import pytest

from psafe.common.clock import FakeClock
from psafe.common.packets import Detection, FrameDetections
from psafe.node.config import parse_config
from psafe.node.detectors.detector_api import Detector
from psafe.node.roi import Roi
from psafe_v2.analysis.analyze import Analyzer, decode
from psafe_v2.analysis.handler import AnalysisHandler, build_detector
from psafe_v2.config import AnalysisConfig, V2Config, parse_v2_config
from psafe_v2.recording.buffer import BufferedFrame
from psafe_v2.recording.encoder import encode_jpeg
from psafe_v2.recording.source import FreezeEvent
from psafe_v2.recording.trigger import FreezeKind

FULL = Roi([[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]])
LEFT_HALF = Roi([[0.0, 0.0], [0.5, 0.0], [0.5, 1.0], [0.0, 1.0]])


def jpeg_frame(seq, t, value=None, sharp=1.0):
    img = np.full((240, 320, 3), value if value is not None else (seq * 7) % 255, np.uint8)
    img[40:200, 20:80] = 250                                   # 사진 자르기 확인용 밝은 영역
    return BufferedFrame(seq, t, encode_jpeg(img, 80), 320, 240, 5.0, sharp)


def frames(n, fps=15.0):
    return [jpeg_frame(i, i / fps, sharp=1.0 + i % 5) for i in range(n)]


class ScriptedDetector(Detector):
    """seq -> 사람 박스 목록. 이미지 크기를 확인해 디코딩이 실제로 됐는지 본다."""
    name = "scripted"

    def __init__(self, people_by_seq, fail_seqs=()):
        self.people_by_seq = people_by_seq
        self.fail_seqs = set(fail_seqs)
        self.calls = []

    def predict(self, pkt):
        assert pkt.image.shape == (240, 320, 3)
        self.calls.append(pkt.seq)
        if pkt.seq in self.fail_seqs:
            raise RuntimeError("boom")
        objs = tuple(self.people_by_seq.get(pkt.seq, ()))
        return FrameDetections(pkt.seq, pkt.timestamp, objs, self.name, infer_ms=12.0)


def person(x1, conf=0.9, cls="person"):
    return Detection(cls, conf, (x1, 0.2, x1 + 0.15, 0.8))


def analyzer(det, roi=FULL, conf_low=0.3, **cfg):
    return Analyzer(det, roi, conf_low, AnalysisConfig(**cfg))


# ---- 분석 ---------------------------------------------------------------------

def test_min_count_is_max_people_seen_together_in_one_selected_frame():
    # 시차 하차: 한 장에 1명씩만 보이면 최소 인원은 1 (하한), 두 명이 같이 보인 장이 있으면 2
    fs = frames(60)
    det = ScriptedDetector({})
    sel_probe = analyzer(det).analyze(fs)
    seqs = [f.seq for f in sel_probe.frames]
    assert len(seqs) == 8                                       # 8장만 추론
    det2 = ScriptedDetector({seqs[1]: [person(0.1)], seqs[5]: [person(0.1), person(0.6, 0.8)]})
    r = analyzer(det2).analyze(fs)
    assert r.min_count == 2 and r.best_seq == seqs[5] and r.selected == 8 and r.frames_in == 60
    assert det2.calls == seqs                                   # 촬영 시각 순으로 추론


def test_uses_psafe_person_rule_conf_and_roi():
    fs = frames(8)
    det = ScriptedDetector({3: [person(0.1, 0.9), person(0.7, 0.9), person(0.2, 0.2), person(0.1, 0.9, cls="car")]})
    r = analyzer(det, roi=LEFT_HALF, conf_low=0.3).analyze(fs)
    # ROI 밖(0.7) · 신뢰도 미달(0.2) · 사람 아님(car)은 세지 않는다
    assert r.min_count == 1


def test_no_people_gives_zero_and_no_photos():
    r = analyzer(ScriptedDetector({})).analyze(frames(20))
    assert r.min_count == 0 and r.photos == () and r.errors == 0


def test_photos_from_best_frame_in_conf_order_and_limited():
    fs = frames(8)
    det = ScriptedDetector({4: [person(0.05, 0.5), person(0.3, 0.95), person(0.55, 0.7), person(0.8, 0.6)]})
    r = analyzer(det, max_photos=3).analyze(fs)
    assert [p.conf for p in r.photos] == [0.95, 0.7, 0.6]
    assert all(p.seq == 4 for p in r.photos)
    img = cv2.imdecode(np.frombuffer(r.photos[0].jpeg, np.uint8), cv2.IMREAD_COLOR)
    assert img is not None and max(img.shape[:2]) <= 320


def test_max_photos_zero_disables_photos():
    r = analyzer(ScriptedDetector({2: [person(0.1)]}), max_photos=0).analyze(frames(8))
    assert r.min_count == 1 and r.photos == ()


def test_detector_and_decode_failures_are_counted_not_fatal():
    fs = frames(8)
    fs[2] = BufferedFrame(2, fs[2].timestamp, b"not a jpeg", 320, 240, 5.0, 1.0)
    det = ScriptedDetector({5: [person(0.1)]}, fail_seqs={4})
    r = analyzer(det).analyze(fs)
    errs = {f.seq: f.error for f in r.frames if f.error}
    assert errs == {2: "decode_failed", 4: "detector_error:RuntimeError"}
    assert r.errors == 2 and r.min_count == 1


def test_all_failed_gives_none_not_zero():
    """분석을 하나도 못 했으면 0명이 아니라 '모름'(None): 0명으로 오인해 안심하지 않게."""
    det = ScriptedDetector({}, fail_seqs=set(range(8)))
    r = analyzer(det).analyze(frames(8))
    assert r.min_count is None and r.errors == 8


def test_zero_with_failures_is_unknown_not_zero():
    """리뷰 4-①: 7장 실패 + 1장 0명 -> 0명이 아니라 None (화면이 안전한 0명으로 오해하지 않게)."""
    det = ScriptedDetector({}, fail_seqs=set(range(7)))
    r = analyzer(det).analyze(frames(8))
    assert r.errors == 7 and r.min_count is None


def test_empty_freeze():
    r = analyzer(ScriptedDetector({})).analyze([])
    assert r.min_count is None and r.selected == 0


def test_summary_is_json_without_image_bytes():
    r = analyzer(ScriptedDetector({1: [person(0.1)]})).analyze(frames(8))
    doc = json.loads(json.dumps(r.summary()))
    assert doc["min_count"] == 1 and len(doc["per_frame"]) == 8
    assert "jpeg" not in json.dumps(doc)


def test_decode_roundtrip():
    assert decode(jpeg_frame(1, 0.0)).shape == (240, 320, 3)


# ---- 처리기 (동결 이벤트 -> 분석 -> 로그·파일) ---------------------------------------

def event(fs, kind=FreezeKind.FIRST, session=3):
    return FreezeEvent(session, kind, fs[-1].timestamp if fs else 0.0, fs, True, 0)


def test_handler_logs_keeps_latest_and_clears_on_standby(caplog):
    h = AnalysisHandler(analyzer(ScriptedDetector({2: [person(0.1)]})), "A")
    with caplog.at_level(logging.INFO, logger="psafe_v2.analysis"):
        h(event(frames(8)))
    assert "min_count=1" in caplog.text
    ev, r = h.latest
    assert ev.session == 3 and r.min_count == 1 and h.count == 1
    h.clear()
    assert h.latest is None


def test_handler_writes_json_and_photos_when_out_dir(tmp_path):
    h = AnalysisHandler(analyzer(ScriptedDetector({2: [person(0.1), person(0.5)]})), "B", tmp_path / "analysis")
    h(event(frames(8), FreezeKind.SECOND))
    [js] = list((tmp_path / "analysis").glob("*.json"))
    doc = json.loads(js.read_text(encoding="utf-8"))
    assert js.name.startswith("B_s0003_second_") and doc["min_count"] == 2
    assert len(doc["photo_files"]) == 2
    assert all((tmp_path / "analysis" / n).is_file() for n in doc["photo_files"])


# ---- 분석 검출기 만들기 (노드 모델 설정 복사) -----------------------------------------------

def node_components(model):
    from psafe.node.app import build
    from psafe.node.sources.scenario import parse_scenario
    cfg = parse_config({"source": {"name": "dummy", "options": {"scenario": "unused"}}, "model": model,
                        "outputs": [], "runner": {"mode": "sync"}})
    cfg.source.options["scenario"] = parse_scenario({"fps": 10, "timeline": [{"from": 0, "to": 1, "objects": []}]})
    return build(cfg, clock=FakeClock())


def test_build_detector_is_a_separate_instance():
    c = node_components({"name": "dummy"})
    det = build_detector(c, AnalysisConfig())
    assert det is not c.detector


def test_attach_builds_analysis_by_default_and_can_disable():
    from psafe_v2.node import attach_recording
    c = node_components({"name": "dummy"})
    src = attach_recording(c, V2Config())
    assert src.analysis is not None and src.analysis in src.handlers
    assert src.standby_hooks == [src.analysis.clear]
    c2 = node_components({"name": "dummy"})
    src2 = attach_recording(c2, parse_v2_config({"analysis": {"enabled": False}}))
    assert src2.analysis is None and src2.standby_hooks == []


def test_freeze_runs_analysis_and_standby_clears_it_through_recording_source():
    """터치 -> 동결 -> 분석 결과 보관, 대기 화면 복귀 -> 결과(사진 포함)를 메모리에서 지운다 (E14)."""
    from psafe.common.packets import FramePacket
    from psafe.node.sources.source_api import Source
    from psafe_v2.config import RecordingConfig
    from psafe_v2.recording.recorder import Recorder
    from psafe_v2.recording.source import RecordingSource

    class Link:
        alive, awake = True, False

        def hub_alive(self, now):
            return True

        def active(self, now):
            return self.awake

        def request(self, now):
            return None

    class Moving(Source):
        def __init__(self, clock, link):
            super().__init__(clock, "A")
            self.i, self.link = 0, link
            self.seen_latest = None

        def read(self):
            i, self.i = self.i, self.i + 1
            if i == 90:
                return None
            self.link.awake = 30 <= i < 60                     # 30에서 터치, 60에서 대기 복귀
            if i:
                self.clock.advance(1 / 30)
            img = np.full((240, 320, 3), 30, np.uint8)
            x = (i * 20) % 220
            img[50:200, x:x + 100] = 255
            return FramePacket(i, self.clock.now(), "A", img)

    clock, link = FakeClock(), Link()
    h = AnalysisHandler(analyzer(ScriptedDetector({}, fail_seqs=())), "A")
    h.analyzer.detector = type("AnyPerson", (Detector,), {
        "name": "any", "predict": lambda self, pkt: FrameDetections(pkt.seq, pkt.timestamp, (person(0.1),), "any", 1.0)})()
    src = RecordingSource(Moving(clock, link), Recorder.from_config(RecordingConfig(), threaded=False), link, clock,
                          on_freeze=[h], inline=True, on_standby=[h.clear])
    src.open()
    latest_during_session = None
    while (p := src.read()) is not None:
        if p.seq == 45:
            latest_during_session = h.latest
    src.close()
    assert latest_during_session is not None and latest_during_session[1].min_count == 1
    assert h.count == 1 and h.latest is None


@pytest.mark.parametrize("bad", [
    {"analysis": {"threads": 0}},
    {"analysis": {"max_photos": -1}},
    {"analysis": {"photo_quality": 0}},
    {"analysis": {"model_weights": "  "}},
    {"analysis": {"enabled": "yes"}},
])
def test_bad_analysis_model_config(bad):
    from psafe.common.config import ConfigError
    with pytest.raises(ConfigError):
        parse_v2_config(bad)


# ---- 실제 ONNX (COCO yolo11n) : 모델 파일과 onnxruntime이 있을 때만 ------------------------------

COCO_320 = Path(os.environ.get("PSAFE_V2_COCO_MODEL", "models/yolo11n_320.onnx"))


@pytest.mark.skipif(not COCO_320.is_file(), reason="COCO ONNX not present (set PSAFE_V2_COCO_MODEL)")
def test_real_onnx_analysis_detector_overrides_weights_and_threads():
    pytest.importorskip("onnxruntime")
    c = node_components({"name": "yolo_onnx", "options": {"weights": str(COCO_320), "threads": 3}})
    det = build_detector(c, AnalysisConfig(model_weights=str(COCO_320), threads=1))
    assert det is not c.detector and det.threads == 1
    r = Analyzer(det, FULL, 0.3, AnalysisConfig()).analyze(frames(20))
    assert r.errors == 0 and r.min_count == 0            # 단색 합성 프레임에는 사람이 없다


# ---- 4단위 리뷰 반영 ---------------------------------------------------------------

class GatedDetector(Detector):
    """predict()가 release될 때까지 멈춘다 (Pi에서 분석이 몇 초 걸리는 상황)."""
    name = "gated"

    def __init__(self):
        import threading
        self.entered, self.release = threading.Event(), threading.Event()
        self.closed = 0

    def predict(self, pkt):
        self.entered.set()
        assert self.release.wait(5)
        return FrameDetections(pkt.seq, pkt.timestamp, (person(0.1),), self.name, 1.0)

    def close(self):
        self.closed += 1


def test_standby_during_analysis_discards_the_late_result():
    """리뷰 4-#1: 분석 도중 대기 복귀(clear) -> 끝난 결과가 latest에 되살아나지 않는다 (E14)."""
    import threading
    det = GatedDetector()
    h = AnalysisHandler(analyzer(det), "A")
    th = threading.Thread(target=h, args=(event(frames(8)),))
    th.start()
    assert det.entered.wait(5)
    h.clear()                                  # capture 스레드의 대기 복귀
    det.release.set()
    th.join(5)
    assert h.latest is None and h.discarded == 1 and h.count == 0
    det.release.set()
    h(event(frames(8)))                        # 다음 세션은 정상 저장
    assert h.latest is not None and h.count == 1


def test_handler_close_closes_detector_once_and_clears():
    det = GatedDetector()
    det.release.set()
    h = AnalysisHandler(analyzer(det), "A")
    h(event(frames(8)))
    h.close()
    h.close()
    assert det.closed == 1 and h.latest is None


def test_recording_source_close_runs_standby_and_close_hooks():
    from psafe.node.sources.source_api import Source
    from psafe_v2.config import RecordingConfig
    from psafe_v2.recording.recorder import Recorder
    from psafe_v2.recording.source import RecordingSource

    class Nothing(Source):
        def read(self):
            return None

    calls = []
    src = RecordingSource(Nothing(FakeClock(), "A"), Recorder.from_config(RecordingConfig(), threaded=False), None,
                          FakeClock(), inline=True, on_standby=[lambda: calls.append("clear")],
                          on_close=[lambda: calls.append("close")])
    src.open()
    src.close()
    assert calls == ["clear", "close"]


def test_recording_source_open_failure_runs_close_hooks():
    from psafe.node.sources.source_api import Source
    from psafe_v2.config import RecordingConfig
    from psafe_v2.recording.recorder import Recorder
    from psafe_v2.recording.source import RecordingSource

    class Broken(Source):
        def open(self):
            raise RuntimeError("no camera")

        def read(self):
            return None

    calls = []
    src = RecordingSource(Broken(FakeClock(), "A"), Recorder.from_config(RecordingConfig(), threaded=False), None,
                          FakeClock(), inline=True, on_close=[lambda: calls.append("close")])
    with pytest.raises(RuntimeError):
        src.open()
    assert calls == ["close"]


def fake_components(name, options):
    from types import SimpleNamespace
    fsm = SimpleNamespace(roi=[[0, 0], [1, 0], [1, 1], [0, 1]], person_conf_low=0.3)
    return SimpleNamespace(clock=FakeClock(), cfg=SimpleNamespace(model=SimpleNamespace(name=name, options=options),
                                                                  fsm=fsm))


def capture_create(monkeypatch):
    from psafe_v2.analysis import handler as hmod
    made = {}

    def create(name, inject=None, **options):
        made.update(name=name, options=options)
        det = GatedDetector()
        det.warmup = det.load = lambda: None
        return det
    monkeypatch.setattr(hmod.DETECTORS, "create", create)
    return made


def test_coral_node_requires_onnx_analysis_model(monkeypatch):
    """리뷰 4-#3: Coral 장치는 하나 -> 노드 모델을 그대로 두 번 열지 않는다."""
    capture_create(monkeypatch)
    c = fake_components("yolo_tflite", {"weights": "m_edgetpu.tflite", "delegate": "edgetpu"})
    with pytest.raises(ValueError, match="Coral"):
        build_detector(c, AnalysisConfig())
    with pytest.raises(ValueError, match="tflite"):
        build_detector(c, AnalysisConfig(model_weights="other.tflite"))


def test_onnx_weights_on_tflite_node_switch_detector_and_drop_node_only_options(monkeypatch):
    made = capture_create(monkeypatch)
    c = fake_components("yolo_tflite", {"weights": "m.tflite", "delegate": "edgetpu", "manifest": "x.json",
                                        "class_map": {"minifig": "person"}, "classes": ["person"], "threads": 2})
    build_detector(c, AnalysisConfig(model_weights="models/yolo11n_320.onnx", threads=1))
    assert made["name"] == "yolo_onnx"
    assert made["options"] == {"weights": "models/yolo11n_320.onnx", "threads": 1}


def test_onnx_node_keeps_its_options_without_override(monkeypatch):
    made = capture_create(monkeypatch)
    c = fake_components("yolo_onnx", {"weights": "team.onnx", "input_size": [256, 640], "classes": ["person"],
                                      "threads": 3})
    build_detector(c, AnalysisConfig())
    assert made["name"] == "yolo_onnx"
    assert made["options"] == {"weights": "team.onnx", "input_size": [256, 640], "classes": ["person"], "threads": 1}


def test_analysis_threads_default_is_one():
    """리뷰 4-④: 현장 worker threads 3 + 분석 1 = Pi 4 코어 4개."""
    assert AnalysisConfig().threads == 1 and parse_v2_config({}).analysis.threads == 1
