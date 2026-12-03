"""RGB 하차 계수 현장 맞추기 도구 (node/exit_tracker.py 설정용). 노드 설정 파일의 exit_tracker를 그대로 쓴다.

1) 좌표 잡기 — 화면 1장에 0.1 격자·차 문 영역(exit_origin_roi)·출구선·흔들림 띠·하차 방향을 그린다:
     python -m psafe.tools.exitcheck --config config/field/node_rgb.yaml --snapshot grid.jpg
         (Pi에서: 설정의 카메라로 1장 찍는다. 노드 서비스가 카메라를 쓰고 있으면 먼저 멈춘다)
     python -m psafe.tools.exitcheck --config config/field/node_rgb.yaml --snapshot grid.jpg --image frame.jpg
         (PC에서: 이미 찍은 사진 위에 그린다)
   격자를 보고 node_rgb.yaml 의 exit_origin_roi·exit_line·exit_axis·exit_direction 을 고친 뒤 다시 그려 확인한다.

2) 녹화로 확인 — 영상에 설정의 검출기 + 하차 계수를 노드와 같은 속도(--fps)로 돌린다:
     python -m psafe.tools.exitcheck --config config/field/node_rgb.yaml --video clip.mp4 --out runs/exitcheck
   결과: annotated.mp4 (발 위치 궤적·선·누적값), events.csv (값이 바뀐 시각), summary.json
   실제로 내린 인원과 summary 의 exit_total - enter_total 을 비교한다.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
import time
from pathlib import Path

import cv2
import numpy as np

from psafe.common.packets import FramePacket
from psafe.node.config import AppConfig, ExitTrackerConfig, load_config
from psafe.node.exit_tracker import ExitTracker

GRID, ORIGIN, LINE, BAND, ROI, PERSON, TEXT = ((90, 90, 90), (0, 200, 255), (0, 0, 255), (0, 0, 120),
                                              (255, 160, 0), (0, 220, 0), (255, 255, 255))


def _pt(img, x, y):
    h, w = img.shape[:2]
    return int(x * w), int(y * h)


def draw_geometry(img: np.ndarray, et: ExitTrackerConfig, fsm_roi=None, grid: bool = True) -> np.ndarray:
    """격자(0.1)·fsm ROI·차 문 영역·출구선·흔들림 띠·하차 방향 화살표."""
    out = img.copy()
    h, w = out.shape[:2]
    if grid:
        for i in range(1, 10):
            x, y = int(w * i / 10), int(h * i / 10)
            cv2.line(out, (x, 0), (x, h), GRID, 1)
            cv2.line(out, (0, y), (w, y), GRID, 1)
            cv2.putText(out, f"{i / 10:.1f}", (x + 2, 14), cv2.FONT_HERSHEY_SIMPLEX, 0.45, TEXT, 1, cv2.LINE_AA)
            cv2.putText(out, f"{i / 10:.1f}", (2, y - 3), cv2.FONT_HERSHEY_SIMPLEX, 0.45, TEXT, 1, cv2.LINE_AA)
    if fsm_roi:
        cv2.polylines(out, [np.array([_pt(out, x, y) for x, y in fsm_roi], np.int32)], True, ROI, 1, cv2.LINE_AA)
    origin = et.exit_origin_roi or et.car_roi
    cv2.polylines(out, [np.array([_pt(out, x, y) for x, y in origin], np.int32)], True, ORIGIN, 2, cv2.LINE_AA)
    ox, oy = _pt(out, *origin[0])
    cv2.putText(out, "door (exit_origin_roi)", (ox + 4, oy + 18), cv2.FONT_HERSHEY_SIMPLEX, 0.55, ORIGIN, 2)
    L, hb = et.exit_line, et.exit_hysteresis
    if et.exit_axis == "x":
        for v, col, th in ((L - hb, BAND, 1), (L + hb, BAND, 1), (L, LINE, 2)):
            cv2.line(out, (int(v * w), 0), (int(v * w), h), col, th)
        y = h // 2
        a, b = int((L - 0.08 * et.exit_direction) * w), int((L + 0.08 * et.exit_direction) * w)
        cv2.arrowedLine(out, (a, y), (b, y), LINE, 3, tipLength=0.3)
        cv2.putText(out, "EXIT", (min(a, b), y - 10), cv2.FONT_HERSHEY_SIMPLEX, 0.8, LINE, 2)
    else:
        for v, col, th in ((L - hb, BAND, 1), (L + hb, BAND, 1), (L, LINE, 2)):
            cv2.line(out, (0, int(v * h)), (w, int(v * h)), col, th)
        x = w // 2
        a, b = int((L - 0.08 * et.exit_direction) * h), int((L + 0.08 * et.exit_direction) * h)
        cv2.arrowedLine(out, (x, a), (x, b), LINE, 3, tipLength=0.3)
        cv2.putText(out, "EXIT", (x + 10, min(a, b) + 20), cv2.FONT_HERSHEY_SIMPLEX, 0.8, LINE, 2)
    return out


def _exit_cfg(cfg: AppConfig) -> ExitTrackerConfig:
    if cfg.exit_tracker is None:
        raise SystemExit("config has no exit_tracker section (config/field/node_rgb.yaml 참고)")
    return cfg.exit_tracker


def capture_one(cfg: AppConfig) -> np.ndarray:
    """설정의 카메라에서 1장 (Pi). 안정화 대기 후 첫 프레임."""
    from psafe.common.clock import RealClock
    from psafe.node.sources import SOURCES
    inject = {"clock": RealClock(), "roi": cfg.fsm.roi, "person_conf_low": cfg.fsm.person_conf_low}
    src = SOURCES.create(cfg.source.name, inject, **cfg.source.options)
    src.open()
    try:
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            pkt = src.read()
            if pkt is not None:
                return pkt.image
            time.sleep(0.05)
        raise SystemExit("camera gave no frame in 10 s")
    finally:
        src.close()


def build_detector(cfg: AppConfig, weights: str | None):
    from psafe.common.clock import RealClock
    from psafe.node.detectors import DETECTORS
    options = dict(cfg.model.options)
    if weights:
        options["weights"] = weights
    inject = {"clock": RealClock(), "roi": cfg.fsm.roi, "person_conf_low": cfg.fsm.person_conf_low}
    det = DETECTORS.create(cfg.model.name, inject, **options)
    det.load()
    det.warmup()
    return det


def replay(cfg: AppConfig, video: str, out: Path, fps: float, weights: str | None,
           detector=None, max_side: int = 960) -> dict:
    """영상 -> (노드와 같은 추론 속도로 샘플) -> 검출 -> ExitTracker. annotated.mp4·events.csv·summary.json."""
    et = _exit_cfg(cfg)
    det = detector or build_detector(cfg, weights)
    tracker = ExitTracker(et)
    cap = cv2.VideoCapture(video)
    if not cap.isOpened():
        raise SystemExit(f"cannot open video: {video}")
    vfps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    step = max(1, int(round(vfps / fps)))
    out.mkdir(parents=True, exist_ok=True)
    writer = None
    events, trails = [], []
    last = (0, 0)
    i = n = 0
    try:
        while True:
            ok, img = cap.read()
            if not ok:
                break
            if i % step:
                i += 1
                continue
            t = i / vfps
            i += 1
            n += 1
            dets = det.predict(FramePacket(i, t, "exitcheck", img))
            st = tracker.step(dets)
            feet = [((o.bbox[0] + o.bbox[2]) / 2, o.bbox[3]) for o in dets.objects
                    if o.cls == "person" and o.conf >= et.person_conf_low]
            trails = [(x, y, t0) for x, y, t0 in trails if t - t0 < 3.0] + [(x, y, t) for x, y in feet]   # 최근 3초 발 위치
            if (st.exit_total, st.enter_total) != last:
                events.append({"t": round(t, 2), "exit_total": st.exit_total, "enter_total": st.enter_total})
                last = (st.exit_total, st.enter_total)
            frame = draw_geometry(img, et, cfg.fsm.roi, grid=False)
            for o in dets.objects:
                if o.cls == "person" and o.conf >= et.person_conf_low:
                    cv2.rectangle(frame, _pt(frame, o.bbox[0], o.bbox[1]), _pt(frame, o.bbox[2], o.bbox[3]), PERSON, 2)
            for x, y, _ in trails:
                cv2.circle(frame, _pt(frame, x, y), 4, PERSON, -1)
            cv2.rectangle(frame, (0, 0), (frame.shape[1], 30), (0, 0, 0), -1)
            cv2.putText(frame, f"t={t:6.1f}s  exit={st.exit_total}  enter={st.enter_total}  net={st.exit_total - st.enter_total}",
                        (6, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.7, TEXT, 2)
            s = min(1.0, max_side / max(frame.shape[:2]))
            if s < 1.0:
                frame = cv2.resize(frame, (int(frame.shape[1] * s), int(frame.shape[0] * s)))
            if writer is None:
                writer = cv2.VideoWriter(str(out / "annotated.mp4"), cv2.VideoWriter_fourcc(*"mp4v"), vfps / step,
                                         (frame.shape[1], frame.shape[0]))
            writer.write(frame)
    finally:
        cap.release()
        if writer is not None:
            writer.release()
        if detector is None:
            det.close()
    with open(out / "events.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["t", "exit_total", "enter_total"])
        w.writeheader()
        w.writerows(events)
    summary = {"video": video, "frames_analyzed": n, "analysis_fps": round(vfps / step, 2),
               "exit_total": last[0], "enter_total": last[1], "net_exits": max(0, last[0] - last[1]),
               "exit_tracker": vars(et)}
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    return summary


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", required=True, help="노드 설정 (exit_tracker 포함), 예: config/field/node_rgb.yaml")
    ap.add_argument("--snapshot", help="좌표 격자 그림 저장 경로 (.jpg)")
    ap.add_argument("--image", help="--snapshot 배경으로 쓸 사진 (없으면 설정의 카메라로 1장)")
    ap.add_argument("--video", help="녹화 영상으로 하차 계수 확인")
    ap.add_argument("--out", default="runs/exitcheck", help="--video 결과 폴더")
    ap.add_argument("--fps", type=float, default=4.0, help="추론 속도 (노드 실측과 맞춘다, 기본 4)")
    ap.add_argument("--weights", help="모델 파일만 바꿔 볼 때 (설정의 model.options.weights 대신)")
    args = ap.parse_args(argv)
    if not args.snapshot and not args.video:
        ap.error("--snapshot 또는 --video 중 하나는 필요하다")
    cfg = load_config(args.config)
    et = _exit_cfg(cfg)
    if cfg.source.options.get("crop") and (args.image or args.video):
        print("warning: source.options.crop 이 켜져 있다. --image/--video 는 노드와 같은 crop 된 화면이어야 좌표가 맞는다",
              file=sys.stderr)
    if args.snapshot:
        img = cv2.imread(args.image) if args.image else capture_one(cfg)
        if img is None:
            raise SystemExit(f"cannot read image: {args.image}")
        Path(args.snapshot).parent.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(args.snapshot, draw_geometry(img, et, cfg.fsm.roi))
        print(f"snapshot: {args.snapshot}")
    if args.video:
        s = replay(cfg, args.video, Path(args.out), args.fps, args.weights)
        print(json.dumps({k: s[k] for k in ("frames_analyzed", "analysis_fps", "exit_total", "enter_total",
                                             "net_exits")}, ensure_ascii=False))
        print(f"result: {Path(args.out).resolve()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
