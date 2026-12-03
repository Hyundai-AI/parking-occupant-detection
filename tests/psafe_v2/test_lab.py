"""psafe_v2 5단위: 관문 1 오프라인 검증 도구 (합성 프레임 + 가짜 검출기, YOLO 없음)."""

import json

import cv2
import numpy as np
import pytest

from psafe.common.packets import Detection, FramePacket, FrameDetections
from psafe.node.detectors.detector_api import Detector
from psafe_v2.config import AnalysisConfig, RecordingConfig
from psafe_v2.lab import main, run_lab, video_frames, write_pictures

FPS = 15.0


def clip(bursts, seconds, fps=FPS):
    """bursts: [(시작 s, 끝 s)] 동안 밝은 사각형이 움직인다. 그 밖은 정지 화면."""
    for i in range(int(seconds * fps)):
        t = i / fps
        img = np.full((240, 320, 3), 40, np.uint8)
        if any(a <= t < b for a, b in bursts):
            x = int(t * 120) % 200
            img[60:200, x:x + 80] = 230
        else:
            img[60:200, 0:80] = 230
        yield FramePacket(i, t, "lab", img)


class BrightIsPerson(Detector):
    """밝은 사각형이 있으면(=움직이는 구간이든 아니든) 사람 1명. only_moving이면 x>0일 때만."""
    name = "bright"

    def __init__(self, only_moving=False):
        self.only_moving, self.calls = only_moving, 0

    def predict(self, pkt):
        self.calls += 1
        col = pkt.image[100].mean(axis=1) > 150
        xs = np.flatnonzero(col)
        objs = ()
        if xs.size and (not self.only_moving or xs[0] > 0):
            w = pkt.image.shape[1]
            objs = (Detection("person", 0.9, (xs[0] / w, 0.25, (xs[-1] + 1) / w, 0.85)),)
        return FrameDetections(pkt.seq, pkt.timestamp, objs, self.name, infer_ms=5.0)


def run(bursts=((1.0, 4.0), (10.0, 12.0)), seconds=16.0, **kw):
    det = BrightIsPerson(only_moving=True)
    rt = BrightIsPerson(only_moving=True)
    report, pics = run_lab(clip(bursts, seconds), {"sel320": det}, rt, RecordingConfig(), AnalysisConfig(), **kw)
    return report, pics, det, rt


def test_two_bursts_give_two_events_and_both_methods_see_the_person():
    report, _, det, rt = run()
    assert report["recording"]["events"] == 2
    e0, e1 = report["events"]
    assert 0.9 <= e0["start_s"] <= 1.2 and e0["end_s"] >= 4.0          # 꼬리(tail) 포함
    assert e1["start_s"] >= 9.9
    c = report["compare"]["sel320"]
    assert c["events_with_person"] == 2 and c["vs_realtime"]["both"] == 2
    assert c["vs_realtime"]["only_selected"] == [] and c["vs_realtime"]["only_realtime"] == []
    assert det.calls == sum(e["sel320"]["frames"] for e in report["events"]) <= 16   # 이벤트당 최대 8장
    assert rt.calls == report["realtime_total"]["frames"] == pytest.approx(16 * 4, abs=1)


def test_motion_stats_and_memory_reported():
    report, *_ = run()
    m = report["motion"]
    assert m["all_frames"]["n"] == 240 and 0 < m["share_moving"] < 1
    assert report["recording"]["stored_frames"]["max"] > 8
    assert all(e["stored_kb"] > 0 for e in report["events"])
    json.dumps(report)                                                  # JSON 직렬화 가능


def test_disagreement_is_listed_by_event():
    # 선별 분석 검출기는 아무도 못 보고, 실시간은 본다 -> only_realtime에 두 이벤트
    blind = type("Blind", (Detector,), {"name": "blind", "predict":
                 lambda self, p: FrameDetections(p.seq, p.timestamp, (), "blind", 1.0)})()
    report, _ = run_lab(clip([(1.0, 4.0), (10.0, 12.0)], 16.0), {"sel320": blind}, BrightIsPerson(True),
                        RecordingConfig(), AnalysisConfig())
    assert report["compare"]["sel320"]["vs_realtime"]["only_realtime"] == [0, 1]


def test_no_realtime_and_static_video():
    report, pics = run_lab(clip([], 5.0), {"sel320": BrightIsPerson()}, None, RecordingConfig(), AnalysisConfig())
    assert report["recording"]["events"] == 0 and report["realtime_total"] is None and pics == []


def test_save_frames_writes_selected_and_realtime_pictures(tmp_path):
    report, pics, *_ = run(save_frames=True)
    write_pictures(tmp_path, pics)
    sel = list((tmp_path / "event000" / "sel320").glob("*.jpg"))
    rt = list((tmp_path / "event000" / "realtime").glob("*.jpg"))
    assert len(sel) == report["events"][0]["sel320"]["frames"] and len(rt) == report["events"][0]["realtime"]["frames"]
    # 파일 이름의 _p<N>은 그 장의 사람 수 (꼬리 구간의 정지 화면은 0명)
    assert {p.name.rsplit("_p", 1)[1] for p in sel} <= {"0.jpg", "1.jpg"} and any(p.name.endswith("_p1.jpg") for p in sel)


def test_video_frames_reads_file_with_video_time(tmp_path):
    path = str(tmp_path / "c.avi")
    w = cv2.VideoWriter(path, cv2.VideoWriter_fourcc(*"MJPG"), 10.0, (64, 48))
    for i in range(30):
        w.write(np.full((48, 64, 3), i * 8, np.uint8))
    w.release()
    pk = list(video_frames(path, start_s=1.0, end_s=2.0))
    assert pk[0].seq == 10 and pk[0].timestamp == pytest.approx(1.0) and pk[-1].timestamp <= 2.0
    with pytest.raises(FileNotFoundError):
        list(video_frames(str(tmp_path / "missing.mp4")))


def test_main_requires_video_and_model():
    with pytest.raises(SystemExit):
        main([])


def test_fixed_window_mode_compares_same_3s_slots():
    """3초 고정 창: 창마다 실시간은 약 12장(4 fps), 선별은 그 창에 저장된 프레임 중 최대 8장."""
    det, rt = BrightIsPerson(only_moving=True), BrightIsPerson(only_moving=True)
    report, _ = run_lab(clip([(0.0, 12.0)], 12.0), {"sel320": det}, rt, RecordingConfig(), AnalysisConfig(),
                        window_s=3.0)
    ev = report["events"]
    assert [(e["start_s"], e["end_s"]) for e in ev] == [(0.0, 3.0), (3.0, 6.0), (6.0, 9.0), (9.0, 11.93)]   # 마지막 창은 영상 끝에서 잘림
    assert all(e["realtime"]["frames"] == 12 for e in ev)
    assert all(0 < e["sel320"]["frames"] <= 8 for e in ev)
    assert report["compare"]["sel320"]["vs_realtime"]["both"] == 4
    assert report["settings"]["segmentation"] == "window 3.0 s"


def test_fixed_window_static_slot_has_no_stored_frames():
    # 움직임 없는 창: 녹화는 저장하지 않으므로 선별 분석은 볼 것이 없다 (실시간과의 차이로 드러남)
    report, _ = run_lab(clip([(0.0, 3.0)], 9.0), {"sel320": BrightIsPerson()}, BrightIsPerson(),
                        RecordingConfig(), AnalysisConfig(), window_s=3.0)
    last = report["events"][-1]
    assert last["stored_frames"] == 0 and last["sel320"]["min_count"] is None
    assert last["realtime"]["max_persons"] == 1
    # 리뷰 5-#2: 녹화 안 된 창은 "선별이 놓침"에 섞지 않고 따로 센다
    assert report["compare"]["unrecorded"] == {"windows": 1, "realtime_saw_person": [2]}
    assert report["compare"]["sel320"]["vs_realtime"]["only_realtime"] == []


def test_bad_window():
    with pytest.raises(ValueError):
        run_lab([], {}, None, RecordingConfig(), AnalysisConfig(), window_s=0)



def test_new_motion_right_after_a_gap_starts_a_new_event():
    """리뷰 5-#1: 공백(프레임이 안 온 구간) 직후 바로 저장되는 움직임 프레임은 새 이벤트다."""
    def gappy():
        for p in clip([(0.0, 3.0)], 3.0):
            yield p
        for p in clip([(0.0, 3.0)], 3.0):          # 4초 공백 뒤 바로 움직임
            yield FramePacket(p.seq + 1000, p.timestamp + 7.0, "lab", p.image)
    report, _ = run_lab(gappy(), {"sel320": BrightIsPerson()}, None, RecordingConfig(), AnalysisConfig())
    assert [(e["start_s"] < 3.5, e["start_s"] >= 7.0) for e in report["events"]] == [(True, False), (False, True)]
    assert report["events"][0]["end_s"] < 3.5


def test_realtime_phase_shifts_inference_times():
    rt0, rt1 = BrightIsPerson(), BrightIsPerson()
    seen = {}
    for name, rt, ph in (("p0", rt0, 0.0), ("p1", rt1, 0.13)):
        times = []
        orig = rt.predict
        rt.predict = lambda pkt, o=orig, ts=times: (ts.append(pkt.timestamp), o(pkt))[1]
        run_lab(clip([(0.0, 3.0)], 3.0), {}, rt, RecordingConfig(), AnalysisConfig(), realtime_phase_s=ph)
        seen[name] = times
    assert seen["p0"][1] == pytest.approx(4 / 15) and seen["p1"][1] == pytest.approx(2 / 15)


@pytest.mark.parametrize("kw", [dict(realtime_fps=0), dict(event_gap_s=-1), dict(realtime_phase_s=-0.1)])
def test_bad_lab_params(kw):
    with pytest.raises(ValueError):
        run_lab([], {}, None, RecordingConfig(), AnalysisConfig(), **kw)
