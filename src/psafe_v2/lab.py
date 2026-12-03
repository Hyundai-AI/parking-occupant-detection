"""관문 1 오프라인 검증 (V2_FINAL_DESIGN §5.4): 녹화 영상 1개로 "선별 8장" vs "실시간 추론"을 비교한다.

    python -m psafe_v2.lab --video clip.mp4 --model models/yolo11n_320.onnx [--model640 models/yolo11n_640.onnx]
                           [--start 0 --end 60] [--out runs/v2_lab] [--save-frames]

영상을 한 번 읽으며 프레임마다 두 가지를 한다.
    1. 녹화: 실제 Recorder(움직임 판정 -> JPEG 640 -> RAM 버퍼)에 넣는다.
       저장이 event_gap_s 동안 끊기면 "이벤트"(하차 장면 후보) 하나가 끝난 것으로 보고 동결한다.
       동결 구간 -> Analyzer(선별 8장 -> YOLO) = 녹화 분석이 본 것.  320과 640 두 모델로 각각.
    2. 실시간 흉내: 영상 시각 기준 1/realtime_fps마다 원본 프레임 1장을 320 모델로 추론한다
       (지금 노드 worker가 약 4 fps로 하는 일). 이벤트 구간 안의 결과 = 실시간이 본 것.

정답 라벨은 없다. 이벤트마다 "사람을 봤나 / 최대 몇 명"을 나란히 놓고, 서로 다른 이벤트는
--save-frames로 저장한 사진을 사람이 눈으로 확인한다 (관문 1 ③ "의미 있는 차이"는 사람이 판단).
보고서에는 ① 움직임 차분 분포 ② 이벤트당 저장 장수·메모리 ③ 비교표를 담는다. ④(ExitTracker 발 위치)는 범위 밖.

YOLO를 실제로 돌리므로 긴 영상은 --start/--end로 잘라 먼저 시간을 잰다 (노트북 과부하 주의).
"""

import argparse
import json
import logging
import math
import sys
import time
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from psafe.common.packets import FramePacket
from psafe.node.detectors.detector_api import Detector
from psafe.node.evidence import pick_persons
from psafe.node.roi import Roi
from psafe_v2.analysis.analyze import MAX_PERSONS_PER_FRAME, NEAR_CONF, Analyzer
from psafe_v2.analysis.debugpack import write_pack
from psafe_v2.config import AnalysisConfig, RecordingConfig, load_v2_config
from psafe_v2.recording.buffer import BufferedFrame
from psafe_v2.recording.encoder import encode_jpeg, resize_max_side
from psafe_v2.recording.motion import TIME_EPS
from psafe_v2.recording.recorder import Recorder

log = logging.getLogger("psafe_v2.lab")

FULL_ROI = [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]]


@dataclass
class RealtimeHit:
    t: float
    seq: int
    persons: int
    infer_ms: float
    jpeg: bytes | None = None          # --save-frames일 때만


@dataclass
class Event:
    index: int
    start: float
    end: float
    frames: list[BufferedFrame] = field(default_factory=list)


def _percentiles(xs: list[float]) -> dict:
    if not xs:
        return {}
    a = np.asarray(xs, np.float64)
    return {f"p{p}": round(float(np.percentile(a, p)), 2) for p in (50, 75, 90, 95, 99)} | {
        "max": round(float(a.max()), 2), "n": len(xs)}


def run_lab(
    frames: Iterable[FramePacket],
    detectors: dict[str, Detector],            # 선별 분석용 (예: {"sel320": ..., "sel640": ...})
    realtime: Detector | None,                 # 실시간 흉내용 (None이면 생략)
    rec_cfg: RecordingConfig,
    an_cfg: AnalysisConfig,
    roi: list[list[float]] = FULL_ROI,
    person_conf_low: float = 0.30,
    realtime_fps: float = 4.0,
    event_gap_s: float = 2.0,
    save_frames: bool = False,
    window_s: float | None = None,
    realtime_phase_s: float = 0.0,
    pack_dir: str | Path | None = None,
) -> tuple[dict, list[dict]]:
    """(보고서, 이벤트별 사진 목록) 을 돌려준다. 사진 목록은 save_frames일 때만 채운다.

    window_s가 있으면 움직임으로 이벤트를 나누지 않고 영상을 window_s초 고정 창으로 자른다
    (예: 3초 = 평균 문 여는 시간). 창마다 그 창에 저장된 프레임에서 선별 vs 같은 창의 실시간 추론.
    카메라가 계속 움직이는 영상(손에 든 촬영)에서도 "같은 구간에서 몇 장으로 무엇을 보나"를 비교할 수 있다.

    pack_dir가 있으면 이벤트 x 분석기마다 디버그 팩(debugpack.py)을 <pack_dir>/<분석기>/event###_<시작초>s/ 에 쓴다."""
    if window_s is not None and window_s <= 0:
        raise ValueError("window_s must be > 0")
    if realtime_fps <= 0 or event_gap_s < 0 or realtime_phase_s < 0:
        raise ValueError("realtime_fps > 0, event_gap_s >= 0, realtime_phase_s >= 0")
    roi_obj = Roi(roi)
    rec = Recorder.from_config(rec_cfg, threaded=False)
    analyzers = {k: Analyzer(d, roi_obj, person_conf_low, an_cfg, source_id="lab") for k, d in detectors.items()}
    motion_all: list[float] = []
    rt_hits: list[RealtimeHit] = []
    events: list[Event] = []
    open_ev: Event | None = None
    last_keep = -math.inf
    t_first: float | None = None
    last_slot: int | None = None
    n_frames = 0
    t_last = 0.0
    wall0 = time.perf_counter()

    def close(ev: Event) -> None:
        # 고정 창은 끝 시각 직전까지 [start, end), 움직임 이벤트는 마지막 저장 프레임까지 [start, end]
        ev.frames = rec.freeze(until=ev.end - TIME_EPS if window_s else ev.end + TIME_EPS).frames
        events.append(ev)

    for pkt in frames:
        n_frames += 1
        t = pkt.timestamp
        t_last = t
        if t_first is None:
            t_first = t
        if window_s is not None:
            w0 = t_first + math.floor((t - t_first) / window_s + TIME_EPS) * window_s
            if open_ev is not None and t >= open_ev.end - TIME_EPS:
                close(open_ev)
                open_ev = None
            if open_ev is None:
                open_ev = Event(len(events), w0, w0 + window_s)
        elif open_ev is not None and t - last_keep > event_gap_s:
            # 움직임 이벤트: 공백이 event_gap_s를 넘으면 닫는다. 이 프레임을 녹화에 넣기 전에 닫아야
            # 공백 직후 바로 저장되는 새 움직임 프레임이 이전 이벤트에 섞이지 않는다
            close(open_ev)
            open_ev = None
        r = rec.offer(pkt)
        motion_all.append(r.motion)
        if window_s is None and r.keep:
            if open_ev is None:
                open_ev = Event(len(events), t, t)
            open_ev.end = last_keep = t

        if realtime is not None:
            # 실시간 추론 시각 = t_first + phase + n/fps. phase를 바꿔 운(어느 프레임에 걸리나)에 따른 차이를 본다
            slot = math.floor((t - t_first - realtime_phase_s) * realtime_fps + TIME_EPS)
            if slot != last_slot:
                last_slot = slot
                dets = realtime.predict(pkt)
                n = len(pick_persons(dets, roi_obj, person_conf_low, MAX_PERSONS_PER_FRAME))
                jpg = encode_jpeg(resize_max_side(pkt.image, 640), 70) if save_frames else None
                rt_hits.append(RealtimeHit(t, pkt.seq, n, dets.infer_ms, jpg))
    if open_ev is not None:
        if window_s is not None:
            open_ev.end = min(open_ev.end, t_last + TIME_EPS * 2)   # 영상 끝에서 잘린 마지막 창
        close(open_ev)
    rec.stop()

    rows, pictures = [], []
    for ev in events:
        if window_s is not None:
            rt = [h for h in rt_hits if ev.start - TIME_EPS <= h.t < ev.end - TIME_EPS]
        else:
            rt = [h for h in rt_hits if ev.start - TIME_EPS <= h.t <= ev.end + TIME_EPS]
        row = {
            "event": ev.index, "start_s": round(ev.start, 2), "end_s": round(ev.end, 2),
            "duration_s": round(ev.end - ev.start, 2),
            "stored_frames": len(ev.frames), "stored_kb": round(sum(len(f.jpeg) for f in ev.frames) / 1024, 1),
        }
        if realtime is not None:
            row["realtime"] = {"frames": len(rt), "max_persons": max((h.persons for h in rt), default=0),
                               "frames_with_person": sum(h.persons > 0 for h in rt),
                               "infer_ms": round(sum(h.infer_ms for h in rt), 1)}
        pics: dict = {"event": ev.index, "selected": {}, "realtime": []}
        for name, an in analyzers.items():
            res = an.analyze(ev.frames)
            if pack_dir is not None:
                write_pack(Path(pack_dir) / name / f"event{ev.index:03d}_{ev.start:07.1f}s", ev.frames, res, roi,
                           {"event": ev.index, "start_s": round(ev.start, 2), "end_s": round(ev.end, 2),
                            "analyzer": name}, min(an_cfg.select_buckets, an_cfg.select_k), rec_cfg.motion_threshold)
            row[name] = {"frames": res.selected, "min_count": res.min_count, "errors": res.errors,
                         "frames_with_person": sum(f.persons > 0 for f in res.frames),
                         "infer_ms": round(sum(f.infer_ms for f in res.frames), 1)}
            if save_frames:
                by_seq = {f.seq: f for f in ev.frames}
                pics["selected"][name] = [(fr.seq, fr.persons, by_seq[fr.seq].jpeg) for fr in res.frames]
        if save_frames:
            pics["realtime"] = [(h.seq, h.persons, h.jpeg) for h in rt if h.jpeg]
            pictures.append(pics)
        rows.append(row)

    report = {
        "frames": n_frames,
        "video_s": round(t_last - (t_first or 0.0), 2),
        "wall_s": round(time.perf_counter() - wall0, 1),
        "settings": {"recording": vars(rec_cfg), "analysis": vars(an_cfg), "roi": roi,
                     "person_conf_low": person_conf_low, "realtime_fps": realtime_fps,
                     "realtime_phase_s": realtime_phase_s,
                     "segmentation": f"window {window_s} s" if window_s else f"motion, gap {event_gap_s} s"},
        "motion": {"threshold": rec_cfg.motion_threshold, "all_frames": _percentiles(motion_all),
                   "share_moving": round(sum(m >= rec_cfg.motion_threshold for m in motion_all)
                                         / max(1, len(motion_all)), 3)},
        "recording": {"events": len(events),
                      "stored_frames": _percentiles([len(e.frames) for e in events]),
                      "stored_kb": _percentiles([sum(len(f.jpeg) for f in e.frames) / 1024 for e in events]),
                      "event_duration_s": _percentiles([e.end - e.start for e in events])},
        "compare": compare(rows, list(analyzers), realtime is not None),
        "realtime_total": ({"frames": len(rt_hits), "infer_ms": round(sum(h.infer_ms for h in rt_hits), 1)}
                           if realtime is not None else None),
        "events": rows,
    }
    return report, pictures


def compare(all_rows: list[dict], names: list[str], has_rt: bool) -> dict:
    """이벤트 단위: 사람을 봤나(>=1명) 일치표 + 최대 인원 비교.

    녹화된 프레임이 없는 창(고정 창 모드의 정지 장면)은 따로 센다: "선별이 놓침"과 "움직임이 없어 녹화 자체를
    안 함"은 다른 문제다 (뒤쪽은 움직임 판정 임계값의 문제)."""
    rows = [r for r in all_rows if r["stored_frames"] > 0]
    unrec = [r for r in all_rows if r["stored_frames"] == 0]
    out: dict = {"unrecorded": {"windows": len(unrec),
                                "realtime_saw_person": [r["event"] for r in unrec
                                                        if has_rt and r["realtime"]["max_persons"] > 0]}}
    for name in names:
        seen = [(r[name]["min_count"] or 0) > 0 for r in rows]
        d: dict = {"events_with_person": sum(seen), "inferences": sum(r[name]["frames"] for r in rows),
                   "unknown": [r["event"] for r in rows if r[name]["min_count"] is None]}
        if has_rt:
            rt = [r["realtime"]["max_persons"] > 0 for r in rows]
            d["vs_realtime"] = {
                "both": sum(a and b for a, b in zip(seen, rt)),
                "only_selected": [r["event"] for r, a, b in zip(rows, seen, rt) if a and not b],
                "only_realtime": [r["event"] for r, a, b in zip(rows, seen, rt) if b and not a],
                "neither": sum(not a and not b for a, b in zip(seen, rt)),
                "count_higher": sum((r[name]["min_count"] or 0) > r["realtime"]["max_persons"] for r in rows),
                "count_lower": sum((r[name]["min_count"] or 0) < r["realtime"]["max_persons"] for r in rows),
                "realtime_inferences": sum(r["realtime"]["frames"] for r in rows),
            }
        out[name] = d
    return out


def video_frames(path: str, start_s: float = 0.0, end_s: float | None = None,
                 fps: float | None = None) -> Iterator[FramePacket]:
    """영상 파일 -> FramePacket. 시각은 영상 시각 (프레임 번호 / fps).
    start_s > 0이면 프레임 번호로 건너뛴다. MP4(H.264)는 키프레임 단위라 몇 프레임 어긋날 수 있다
    (시각은 요청한 프레임 번호 기준으로 매긴다)."""
    import cv2
    cap = cv2.VideoCapture(path)
    if not cap.isOpened():
        raise FileNotFoundError(f"cannot open video: {path}")
    try:
        fps = fps or cap.get(cv2.CAP_PROP_FPS) or 30.0
        first = int(round(start_s * fps))
        if first:
            cap.set(cv2.CAP_PROP_POS_FRAMES, first)
        i = first
        while True:
            ok, img = cap.read()
            if not ok:
                return
            t = i / fps
            if end_s is not None and t > end_s:
                return
            yield FramePacket(i, t, "lab", img)
            i += 1
    finally:
        cap.release()


def write_pictures(out: Path, pictures: list[dict]) -> None:
    for p in pictures:
        d = out / f"event{p['event']:03d}"
        for name, items in p["selected"].items():
            (d / name).mkdir(parents=True, exist_ok=True)
            for seq, persons, data in items:
                (d / name / f"{seq:06d}_p{persons}.jpg").write_bytes(data)
        if p["realtime"]:
            (d / "realtime").mkdir(parents=True, exist_ok=True)
            for seq, persons, data in p["realtime"]:
                (d / "realtime" / f"{seq:06d}_p{persons}.jpg").write_bytes(data)


def roi_from_rect(text: str) -> list[list[float]]:
    """'x,y,w,h' (0~1 비율) -> ROI 다각형. 예: 0.15,0.20,0.70,0.35 = 창문 영역."""
    try:
        x, y, w, h = (float(v) for v in text.split(","))
    except ValueError:
        raise ValueError(f"--roi must be 'x,y,w,h' in 0..1, got {text!r}") from None
    if not (0 <= x < 1 and 0 <= y < 1 and 0 < w <= 1 - x + 1e-9 and 0 < h <= 1 - y + 1e-9):
        raise ValueError(f"--roi out of range: {text!r}")
    return [[x, y], [x + w, y], [x + w, y + h], [x, y + h]]


def _onnx(weights: str, threads: int, conf_threshold: float = 0.20) -> Detector:
    from psafe.node.detectors.yolo_onnx import YoloOnnxDetector
    d = YoloOnnxDetector(weights, threads=threads, conf_threshold=conf_threshold)
    d.load()
    d.warmup()
    return d


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m psafe_v2.lab", description=__doc__.split("\n")[0])
    ap.add_argument("--video", required=True)
    ap.add_argument("--model", required=True, help="320 모델 (선별 분석 + 실시간 흉내)")
    ap.add_argument("--model640", help="선별 분석 640 모델 (선택)")
    ap.add_argument("--recording", default="config/v2/recording.yaml")
    ap.add_argument("--start", type=float, default=0.0)
    ap.add_argument("--end", type=float)
    ap.add_argument("--realtime-fps", type=float, default=4.0)
    ap.add_argument("--no-realtime", action="store_true")
    ap.add_argument("--event-gap", type=float, default=2.0)
    ap.add_argument("--window", type=float, help="움직임 대신 N초 고정 창으로 자른다 (예: 3 = 평균 문 여는 시간)")
    ap.add_argument("--phase", type=float, default=0.0, help="실시간 추론 시작 위상 (초, 예: 0.06)")
    ap.add_argument("--conf-low", type=float, default=0.30)
    ap.add_argument("--threads", type=int, default=2, help="ONNX 스레드 (노트북 부하 제한)")
    ap.add_argument("--out", default="runs/v2_lab")
    ap.add_argument("--save-frames", action="store_true", help="이벤트별 선별·실시간 사진 저장 (눈으로 확인)")
    ap.add_argument("--roi", help="창문 영역 'x,y,w,h' (0~1). 없으면 전체 화면 (차 밖 사람도 센다)")
    ap.add_argument("--det-conf", type=float,
                    help="검출기 conf_threshold (기본 0.20 = 현장, --pack 이면 0.10: 못 센 후보까지 보이게)")
    ap.add_argument("--pack", action="store_true",
                    help="이벤트마다 선별 8장 디버그 팩 (<out>/packs/<분석기>/, 각 폴더 index.html)")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    import cv2
    cv2.setNumThreads(args.threads)
    v2 = load_v2_config(args.recording)
    dets: dict[str, Detector] = {}
    try:
        det_conf = args.det_conf if args.det_conf is not None else (NEAR_CONF if args.pack else 0.20)
        dets["sel320"] = _onnx(args.model, args.threads, det_conf)
        if args.model640:
            dets["sel640"] = _onnx(args.model640, args.threads, det_conf)
        report, pics = run_lab(
            video_frames(args.video, args.start, args.end), dets, None if args.no_realtime else dets["sel320"],
            v2.recording, v2.analysis, roi=roi_from_rect(args.roi) if args.roi else FULL_ROI,
            person_conf_low=args.conf_low, realtime_fps=args.realtime_fps,
            event_gap_s=args.event_gap, save_frames=args.save_frames, window_s=args.window,
            realtime_phase_s=args.phase, pack_dir=Path(args.out) / "packs" if args.pack else None)
    finally:
        for d in dets.values():
            d.close()
    report["video"] = {"path": args.video, "start_s": args.start, "end_s": args.end}
    report["models"] = {k: getattr(d, "name", k) for k, d in dets.items()}
    report["detector_conf_threshold"] = det_conf
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    if args.save_frames:
        write_pictures(out, pics)
    print(json.dumps({k: report[k] for k in ("frames", "video_s", "wall_s", "motion", "recording", "compare")},
                     ensure_ascii=False, indent=1))
    print(f"report: {out / 'report.json'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
