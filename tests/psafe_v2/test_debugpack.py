"""psafe_v2 디버그 팩: 선별 8장 격자·타임라인·프레임별 상세 (알고리즘 개선용, 판정에는 쓰지 않음)."""

import json

import cv2
import numpy as np
import pytest

from psafe.common.packets import Detection

from psafe.node.roi import Roi
from psafe_v2.analysis.debugpack import near_label, write_index, write_pack
from psafe_v2.analysis.handler import AnalysisHandler
from psafe_v2.config import ConfigError, parse_v2_config
from psafe_v2.recording.trigger import FreezeKind

from tests.psafe_v2.test_analysis import (LEFT_HALF, ScriptedDetector, analyzer, event, frames, jpeg_frame,
                                          person)


def test_frame_results_carry_bucket_score_counted_and_near_boxes():
    # seq 2: 센 사람 1 (왼쪽, 0.9) + 신뢰도 미달 후보 (0.2) + ROI 밖 후보 (오른쪽 끝, 0.9) + 0.05 는 후보도 아님
    det = ScriptedDetector({2: [person(0.1), person(0.2, conf=0.2), person(0.8), person(0.3, conf=0.05)]})
    r = analyzer(det, roi=LEFT_HALF).analyze(frames(16))
    f2 = next(f for f in r.frames if f.seq == 2)
    assert f2.persons == 1 and len(f2.boxes) == 1 and f2.boxes[0][4] == pytest.approx(0.9)
    assert sorted(round(b[4], 2) for b in f2.near) == [0.2, 0.9]
    assert all(0 <= f.bucket < 4 and 0.0 <= f.score <= 1.0 for f in r.frames)
    per = {p["seq"]: p for p in r.summary()["per_frame"]}
    assert len(per[2]["boxes"]) == 1 and len(per[2]["near"]) == 2 and "bucket" in per[2]


def test_numpy_detector_values_are_json_safe():
    # 실제 ONNX 검출기는 좌표·신뢰도를 numpy float32로 준다 (lab 실측에서 json 저장 실패로 발견)
    f32 = np.float32
    d = Detection("person", f32(0.8), (f32(0.1), f32(0.2), f32(0.3), f32(0.9)))
    low = Detection("person", f32(0.15), (f32(0.1), f32(0.2), f32(0.3), f32(0.9)))
    r = analyzer(ScriptedDetector({s: [d, low] for s in range(16)})).analyze(frames(16))
    json.dumps(r.summary())
    assert all(type(v) is float for f in r.frames for b in f.boxes + f.near for v in b)


def test_failed_frames_still_report_their_bucket():
    r = analyzer(ScriptedDetector({}, fail_seqs=range(16))).analyze(frames(16))
    assert r.frames and all(f.error and 0 <= f.bucket < 4 for f in r.frames)
    assert {f.bucket for f in r.frames} == {0, 1, 2, 3}


def test_write_pack_files_and_index(tmp_path):
    fs = frames(30)
    r = analyzer(ScriptedDetector({3: [person(0.1)], 20: [person(0.1), person(0.5)]})).analyze(fs)
    pack = write_pack(tmp_path / "packs" / "A_s0001_first", fs, r, LEFT_HALF.polygon, {"node": "A"}, 4, 3.0)
    assert len(list((pack / "frames").glob("*.jpg"))) == r.selected == 8
    sheet = cv2.imread(str(pack / "sheet.jpg"))
    assert sheet is not None and sheet.shape[1] == 4 * 480
    assert cv2.imread(str(pack / "timeline.png")) is not None
    doc = json.loads((pack / "result.json").read_text(encoding="utf-8"))
    assert doc["node"] == "A" and doc["min_count"] == r.min_count and len(doc["timeline"]) == 30
    index = (tmp_path / "packs" / "index.html").read_text(encoding="utf-8")
    assert "A_s0001_first/sheet.jpg" in index and "1 packs" in index


def test_write_pack_handles_empty_and_undecodable_frames(tmp_path):
    r = analyzer(ScriptedDetector({})).analyze([])
    pack = write_pack(tmp_path / "empty", [], r)
    assert (pack / "sheet.jpg").is_file() and (pack / "timeline.png").is_file()
    bad = jpeg_frame(0, 0.0)
    bad = type(bad)(0, 0.0, b"not a jpeg", 320, 240, 5.0, 1.0)
    r2 = analyzer(ScriptedDetector({})).analyze([bad])
    write_pack(tmp_path / "bad", [bad], r2)
    assert json.loads((tmp_path / "bad" / "result.json").read_text(encoding="utf-8"))["errors"] == 1


def test_index_skips_broken_folders(tmp_path):
    (tmp_path / "x").mkdir()
    (tmp_path / "x" / "result.json").write_text("{broken", encoding="utf-8")
    assert "0 packs" in write_index(tmp_path).read_text(encoding="utf-8")


def test_handler_writes_pack_only_with_flag_and_out_dir(tmp_path):
    det = ScriptedDetector({2: [person(0.1)]})
    AnalysisHandler(analyzer(det), "A", tmp_path / "off")(event(frames(8)))
    assert not (tmp_path / "off" / "packs").exists()
    AnalysisHandler(analyzer(det), "A", None, debug_pack=True)(event(frames(8)))          # out_dir 없음 -> 무시
    h = AnalysisHandler(analyzer(det), "B", tmp_path / "on", debug_pack=True, motion_threshold=3.0)
    h(event(frames(8), FreezeKind.SECOND))
    [pack] = [p for p in (tmp_path / "on" / "packs").iterdir() if p.is_dir()]
    assert pack.name.startswith("B_s0003_second_")
    doc = json.loads((pack / "result.json").read_text(encoding="utf-8"))
    assert doc["kind"] == "second" and doc["min_count"] == 1


def test_handler_pack_failure_does_not_break_analysis(tmp_path, monkeypatch):
    import psafe_v2.analysis.handler as H

    def boom(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(H, "write_pack", boom)
    h = AnalysisHandler(analyzer(ScriptedDetector({2: [person(0.1)]})), "A", tmp_path, debug_pack=True)
    h(event(frames(8)))
    assert h.latest[1].min_count == 1 and list(tmp_path.glob("*.json"))


def test_config_debug_pack_default_off_and_bool_only():
    assert parse_v2_config({}).analysis.debug_pack is False
    assert parse_v2_config({"analysis": {"debug_pack": True}}).analysis.debug_pack is True
    with pytest.raises(ConfigError):
        parse_v2_config({"analysis": {"debug_pack": "yes"}})


def test_near_label_marks_outside_roi_with_R():
    roi = Roi([[0.0, 0.0], [0.5, 0.0], [0.5, 1.0], [0.0, 1.0]])
    assert near_label((0.1, 0.2, 0.3, 0.8, 0.25), roi) == "0.25"          # 안이지만 신뢰도 미달
    assert near_label((0.7, 0.2, 0.9, 0.8, 0.85), roi) == "0.85R"         # ROI 밖이라 안 셈
    assert near_label((0.7, 0.2, 0.9, 0.8, 0.85), None) == "0.85"


def test_warns_when_debug_pack_without_dump_dir(caplog):
    import logging

    from psafe_v2.node import attach_recording
    from tests.psafe_v2.test_analysis import node_components
    c = node_components({"name": "dummy"})
    cfg = parse_v2_config({"analysis": {"debug_pack": True, "enabled": False}})
    with caplog.at_level(logging.WARNING, logger="psafe_v2"):
        attach_recording(c, cfg, sync=True).close()
    assert "debug_pack is true but dump_dir is null" in caplog.text


def test_lab_roi_from_rect():
    from psafe_v2.lab import roi_from_rect
    assert roi_from_rect("0.1,0.2,0.5,0.3") == [[0.1, 0.2], [0.6, 0.2], [0.6, 0.5], [0.1, 0.5]]
    for bad in ("0.1,0.2,0.5", "a,b,c,d", "0.8,0,0.5,0.5", "0,0,0,1"):
        with pytest.raises(ValueError):
            roi_from_rect(bad)
