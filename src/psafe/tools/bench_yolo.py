"""카메라·데이터셋 YOLO ONNX 속도·정확도 벤치마크 도구 (docs/DECISIONS.md DEC-003).

    python -m psafe.tools.bench_yolo --model-dir yoloModels --list-models
    python -m psafe.tools.bench_yolo --model-dir yoloModels --dataset yolo_v2 --dataset-only
    python -m psafe.tools.bench_yolo --model-dir yoloModels --dataset yolo_v2 --backend onnx

기존 루트 스크립트(bench_accuracy_speed_renew.py)를 psafe.tools 계층으로 옮기고
실기 추론 경로(YoloOnnxDetector · Picamera2Source)와 맞췄다.
--backend ultralytics 를 주면 기존 Ultralytics 래퍼와 동일 조건 비교도 가능하다.
"""

from __future__ import annotations

import argparse
import csv
import gc
import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import cv2
import numpy as np

from psafe.common.clock import RealClock
from psafe.common.packets import FramePacket

DEFAULT_MODEL_DIR = Path("yoloModels")
DEFAULT_DATASET_PATH = Path("yolo_v2")
DEFAULT_DATASET_SPLIT = "test"
DEFAULT_OUT_DIR = Path("results")

PERSON_CLASS_ID = 0
DEFAULT_CONF = 0.1
DEFAULT_MATCH_IOU = 0.5
DEFAULT_NMS_IOU = 0.7
DEFAULT_DURATION = 60
DEFAULT_WARMUP = 10

PARAMETER_COUNTS = {"yolov8n": 3151904, "yolo26n": 2408932}

_NAME_SIZE_RE = re.compile(
    r".+_(?:(?P<square>[0-9]+)"
    r"|(?P<hxw_h>[0-9]+)x(?P<hxw_w>[0-9]+)"
    r"|\(\s*(?P<tuple_h>[0-9]+)\s*,\s*(?P<tuple_w>[0-9]+)\s*\))"
)


@dataclass(frozen=True, slots=True)
class PredictResult:
    """백엔드 공통 추론 출력 (원본 픽셀 좌표 xyxy, 신뢰도 내림차순)."""
    boxes_xyxy: np.ndarray   # (M, 4) float32
    inference_ms: float      # 추론 구간 시간 (ms)


class BenchBackend(Protocol):
    def predict(self, frame_bgr: np.ndarray) -> PredictResult: ...
    def close(self) -> None: ...


# ---- 백엔드 구현 -----------------------------------------------------------

class OnnxBenchBackend:
    """실기 Pi 카메라 노드와 동일한 YoloOnnxDetector(ONNX Runtime) 경로."""

    def __init__(
        self,
        model_path: Path,
        input_size: tuple[int, int] | None,
        conf: float,
        nms_iou: float,
        threads: int = 4,
    ):
        from psafe.node.detectors.yolo_onnx import YoloOnnxDetector

        self.detector = YoloOnnxDetector(
            weights=str(model_path),
            input_size=list(input_size) if input_size is not None else None,
            conf_threshold=conf,
            iou_threshold=nms_iou,
            classes=["person"],
            threads=threads,
        )
        self.detector.load()
        self._seq = 0

    @property
    def input_hw(self) -> tuple[int, int]:
        assert self.detector._hw is not None
        return self.detector._hw

    def predict(self, frame_bgr: np.ndarray) -> PredictResult:
        h, w = frame_bgr.shape[:2]
        pkt = FramePacket(self._seq, 0.0, "bench", frame_bgr)
        self._seq += 1
        dets = self.detector.predict(pkt)
        objs = sorted(dets.objects, key=lambda o: -o.conf)
        if not objs:
            boxes = np.empty((0, 4), dtype=np.float32)
        else:
            boxes = np.asarray(
                [[o.bbox[0] * w, o.bbox[1] * h, o.bbox[2] * w, o.bbox[3] * h] for o in objs],
                dtype=np.float32,
            )
        return PredictResult(boxes, dets.infer_ms)

    def close(self) -> None:
        self.detector.close()


class UltralyticsBenchBackend:
    """Ultralytics 래퍼 비교용 백엔드 (별도 설치 필요, 실기 배포 의존성 아님)."""

    def __init__(
        self,
        model_path: Path,
        input_size: tuple[int, int],
        conf: float,
        nms_iou: float,
        person_class_id: int = PERSON_CLASS_ID,
        tracking: bool = False,
    ):
        from ultralytics import YOLO

        self.model = YOLO(str(model_path), task="detect")
        self.tracking = tracking
        self.kwargs: dict[str, Any] = dict(
            imgsz=input_size,
            rect=False,
            device="cpu",
            classes=[person_class_id],
            conf=conf,
            iou=nms_iou,
            verbose=False,
        )
        if tracking:
            self.kwargs.update(tracker="bytetrack.yaml", persist=True)

    def predict(self, frame_bgr: np.ndarray) -> PredictResult:
        fn = self.model.track if self.tracking else self.model.predict
        result = fn(frame_bgr, **self.kwargs)[0]
        boxes = result.boxes.xyxy.cpu().numpy()
        conf = result.boxes.conf.cpu().numpy()
        boxes = boxes[np.argsort(-conf, kind="stable")]
        return PredictResult(boxes, float(result.speed["inference"]))

    def close(self) -> None:
        self.model = None


# ---- 순수 함수 (단위 테스트 대상) ------------------------------------------

def input_size_from_name(path: Path | str) -> tuple[int, int]:
    """파일명에서 입력 크기 (height, width)를 추출한다.
    지원 형식: model_320.onnx · model_256x640.onnx · model_(160, 512).onnx."""
    p = Path(path)
    match = _NAME_SIZE_RE.fullmatch(p.stem)
    if match is None:
        raise ValueError(
            f"Cannot read input shape from {p.name}; "
            "expected model_320.onnx, model_256x640.onnx, or model_(160, 512).onnx (height, width)"
        )
    if match["square"] is not None:
        height = width = int(match["square"])
    elif match["hxw_h"] is not None:
        height, width = int(match["hxw_h"]), int(match["hxw_w"])
    else:
        height, width = int(match["tuple_h"]), int(match["tuple_w"])
    if height <= 0 or width <= 0:
        raise ValueError(f"Input dimensions must be positive: {p.name}")
    return height, width


def discover_models(model_dir: Path) -> list[tuple[str, tuple[int, int], Path]]:
    paths = sorted(p for p in model_dir.iterdir() if p.is_file() and p.suffix.lower() == ".onnx")
    if not paths:
        raise FileNotFoundError(f"No ONNX models in {model_dir}")
    return [(path.stem, input_size_from_name(path), path) for path in paths]


def resolution_label(size: tuple[int, int]) -> str:
    height, width = size
    return f"{width}x{height}"  # CSV/표시 순서: width x height


def parameter_count(stem: str) -> int | str:
    return next(
        (count for name, count in PARAMETER_COUNTS.items() if stem == name or stem.startswith(name + "_")),
        "",
    )


def get_temp() -> float | None:
    """라즈베리파이 CPU 온도(°C). thermal 파일이 없는 환경(PC/Windows)에서는 None."""
    thermal = Path("/sys/class/thermal/thermal_zone0/temp")
    try:
        return int(thermal.read_text(encoding="ascii").strip()) / 1000.0
    except (OSError, ValueError):
        return None


def sample_temps(start: float, duration: int) -> list[float | None]:
    temps: list[float | None] = []
    for sec in range(1, duration + 1):
        time.sleep(max(0.0, start + sec - time.perf_counter()))
        temps.append(get_temp())
    return temps


def make_row(
    second: int | str,
    samples: list[tuple[float, float, int]],
    temp: float | None,
    duration: int = 1,
) -> dict[str, Any]:
    infer, process, people = zip(*samples) if samples else ([], [], [])
    mean = float(np.mean(infer)) if infer else None
    proc = float(np.mean(process)) if process else None
    return {
        "second": second,
        "frames": len(samples),
        "inference_mean_ms": round(mean, 3) if mean is not None else "",
        "inference_p50_ms": round(float(np.percentile(infer, 50)), 3) if infer else "",
        "inference_p95_ms": round(float(np.percentile(infer, 95)), 3) if infer else "",
        "inference_fps": round(1000.0 / mean, 3) if mean and mean > 0 else "",
        "processing_mean_ms": round(proc, 3) if proc is not None else "",
        "processing_fps": round(1000.0 / proc, 3) if proc and proc > 0 else "",
        "actual_fps": round(len(samples) / duration, 3) if duration > 0 else "",
        "temperature_C": round(temp, 2) if temp is not None else "",
        "person_counts": ";".join(map(str, people)),
        "person_mean": round(float(np.mean(people)), 3) if people else "",
        "person_min": min(people) if people else "",
        "person_max": max(people) if people else "",
    }


def match_boxes(predictions: np.ndarray, targets: np.ndarray, match_iou: float = DEFAULT_MATCH_IOU) -> tuple[int, int, int]:
    """신뢰도 순 1:1 매칭 (IoU >= match_iou). (tp, fp, fn) 반환."""
    matched = np.zeros(len(targets), dtype=bool)
    true_positives = 0
    for box in predictions:
        if len(targets) == 0:
            break
        left_top = np.maximum(box[:2], targets[:, :2])
        right_bottom = np.minimum(box[2:], targets[:, 2:])
        intersection = np.prod(np.maximum(right_bottom - left_top, 0), axis=1)
        area_pred = np.prod(np.maximum(box[2:] - box[:2], 0))
        area_target = np.prod(targets[:, 2:] - targets[:, :2], axis=1)
        overlaps = intersection / np.maximum(area_pred + area_target - intersection, 1e-9)
        overlaps[matched] = -1
        if len(overlaps) and overlaps.max() >= match_iou:
            matched[int(overlaps.argmax())] = True
            true_positives += 1
    return true_positives, len(predictions) - true_positives, len(targets) - true_positives


def ratio(numerator: float, denominator: float) -> float | str:
    return numerator / denominator if denominator else ""


def load_dataset(
    dataset_path: Path,
    split: str = DEFAULT_DATASET_SPLIT,
    person_class_id: int = PERSON_CLASS_ID,
) -> list[tuple[Path, np.ndarray]]:
    image_root = dataset_path / "images" / split
    label_root = dataset_path / "labels" / split
    paths = sorted(p for p in image_root.rglob("*") if p.suffix.lower() in {".jpg", ".jpeg", ".png", ".bmp"})
    if not paths:
        raise ValueError(f"No images under {image_root}")
    dataset: list[tuple[Path, np.ndarray]] = []
    for image_path in paths:
        label_path = label_root / image_path.relative_to(image_root).with_suffix(".txt")
        if not label_path.is_file():
            raise FileNotFoundError(f"Missing label: {label_path}; use empty files for negatives")
        labels = []
        for line_number, line in enumerate(label_path.read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                continue
            values = np.asarray([float(v) for v in line.split()])
            if (
                len(values) != 5
                or not np.isfinite(values).all()
                or values[0] < 0
                or values[0] != int(values[0])
                or np.any(values[1:] < 0)
                or np.any(values[1:] > 1)
                or np.any(values[3:] <= 0)
            ):
                raise ValueError(f"Invalid YOLO detection label: {label_path}:{line_number}")
            if int(values[0]) == person_class_id:
                labels.append(values[1:])
        dataset.append((image_path, np.asarray(labels, dtype=np.float64).reshape(-1, 4)))
    return dataset


def save_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


# ---- 실행 루프 -------------------------------------------------------------

def bench_camera(
    backend: BenchBackend,
    camera,
    duration: int = DEFAULT_DURATION,
    warmup: int = DEFAULT_WARMUP,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    temp_start = get_temp()
    for _ in range(warmup):
        pkt = camera.read()
        if pkt is None:
            raise RuntimeError("camera stream ended during warmup")
        backend.predict(pkt.image)
    temp_warm = get_temp()

    bins: list[list[tuple[float, float, int]]] = [[] for _ in range(duration)]
    with ThreadPoolExecutor(max_workers=1) as pool:
        start = time.perf_counter()
        future = pool.submit(sample_temps, start, duration)
        while time.perf_counter() < start + duration:
            pkt = camera.read()
            if pkt is None:
                raise RuntimeError("camera stream ended during benchmark")
            t0 = time.perf_counter()
            res = backend.predict(pkt.image)
            end = time.perf_counter()
            sec = int(end - start)
            if 0 <= sec < duration:
                bins[sec].append((res.inference_ms, (end - t0) * 1000.0, len(res.boxes_xyxy)))
        temps = future.result()

    valid_temps = [t for t in temps if t is not None]
    mean_temp = float(np.mean(valid_temps)) if valid_temps else None
    samples = [sample for bucket in bins for sample in bucket]
    rows = [make_row(i + 1, bucket, temps[i]) for i, bucket in enumerate(bins)]
    total = make_row("TOTAL", samples, mean_temp, duration)
    rows.append(total)

    summary = {k: v for k, v in total.items() if k not in ("second", "person_counts")}
    summary.update(
        temp_start_C=round(temp_start, 2) if temp_start is not None else "",
        temp_after_warmup_C=round(temp_warm, 2) if temp_warm is not None else "",
        temp_mean_C=total["temperature_C"],
        temp_min_C=round(min(valid_temps), 2) if valid_temps else "",
        temp_max_C=round(max(valid_temps), 2) if valid_temps else "",
        temp_end_C=round(valid_temps[-1], 2) if valid_temps else "",
        temp_delta_C=(
            round(valid_temps[-1] - temp_start, 2)
            if valid_temps and temp_start is not None
            else ""
        ),
    )
    return rows, summary


def evaluate_dataset(
    backend: BenchBackend,
    dataset: list[tuple[Path, np.ndarray]],
    output_path: Path,
    *,
    conf: float = DEFAULT_CONF,
    match_iou: float = DEFAULT_MATCH_IOU,
    warmup: int = DEFAULT_WARMUP,
) -> dict[str, Any]:
    first = cv2.imread(str(dataset[0][0]))
    if first is None:
        raise ValueError(f"Cannot decode {dataset[0][0]}")
    for _ in range(warmup):
        backend.predict(first)

    rows: list[dict[str, Any]] = []
    tp = fp = fn = 0
    occupied_tp = occupied_fp = occupied_fn = empty_correct = 0
    for image_path, normalized in dataset:
        start = time.perf_counter()
        frame = cv2.imread(str(image_path))
        if frame is None:
            raise ValueError(f"Cannot decode {image_path}")
        height, width = frame.shape[:2]
        predict_start = time.perf_counter()
        res = backend.predict(frame)
        end = time.perf_counter()

        centers = normalized[:, :2] * [width, height]
        half_sizes = normalized[:, 2:] * [width, height] / 2.0
        targets = np.concatenate([centers - half_sizes, centers + half_sizes], axis=1)
        image_tp, image_fp, image_fn = match_boxes(res.boxes_xyxy, targets, match_iou=match_iou)
        tp += image_tp
        fp += image_fp
        fn += image_fn
        actual, predicted = len(targets) > 0, len(res.boxes_xyxy) > 0
        occupied_tp += int(actual and predicted)
        occupied_fp += int(not actual and predicted)
        occupied_fn += int(actual and not predicted)
        empty_correct += int(not actual and not predicted)
        rows.append(
            dict(
                image=str(image_path),
                gt_people=len(targets),
                predicted_people=len(res.boxes_xyxy),
                tp=image_tp,
                fp=image_fp,
                fn=image_fn,
                inference_ms=res.inference_ms,
                processing_ms=(end - predict_start) * 1000.0,
                image_read_and_predict_ms=(end - start) * 1000.0,
            )
        )
    save_csv(output_path, rows)
    inference = np.asarray([r["inference_ms"] for r in rows], dtype=np.float64)
    process = np.asarray([r["processing_ms"] for r in rows], dtype=np.float64)
    elapsed = sum(r["image_read_and_predict_ms"] for r in rows) / 1000.0
    inf_mean = float(inference.mean())
    proc_mean = float(process.mean())
    return dict(
        test_images=len(rows),
        confidence=conf,
        match_iou=match_iou,
        tp=tp,
        fp=fp,
        fn=fn,
        precision=ratio(tp, tp + fp),
        recall=ratio(tp, tp + fn),
        f1=ratio(2 * tp, 2 * tp + fp + fn),
        occupancy_precision=ratio(occupied_tp, occupied_tp + occupied_fp),
        occupancy_recall=ratio(occupied_tp, occupied_tp + occupied_fn),
        empty_false_alarm_rate=ratio(occupied_fp, occupied_fp + empty_correct),
        dataset_inference_mean_ms=inf_mean,
        dataset_inference_p50_ms=float(np.percentile(inference, 50)),
        dataset_inference_p95_ms=float(np.percentile(inference, 95)),
        dataset_inference_fps=ratio(1000.0, inf_mean),
        dataset_processing_mean_ms=proc_mean,
        dataset_processing_fps=ratio(1000.0, proc_mean),
        dataset_read_predict_fps=ratio(len(rows), elapsed),
    )


def _make_backend(args: argparse.Namespace, path: Path, res: tuple[int, int]) -> BenchBackend:
    if args.backend == "onnx":
        return OnnxBenchBackend(path, res, args.conf, args.nms_iou, threads=args.threads)
    return UltralyticsBenchBackend(
        path, res, args.conf, args.nms_iou, person_class_id=args.person_class_id, tracking=args.tracking
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="YOLO ONNX 카메라·데이터셋 벤치마크 (psafe.tools)")
    parser.add_argument("--model-dir", type=Path, default=DEFAULT_MODEL_DIR,
                        help="평가할 .onnx 파일 폴더 (기본: yoloModels)")
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET_PATH,
                        help="데이터셋 루트 (images/<split>, labels/<split>)")
    parser.add_argument("--split", default=DEFAULT_DATASET_SPLIT)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT_DIR)
    parser.add_argument("--backend", choices=["onnx", "ultralytics"], default="onnx",
                        help="추론 백엔드: onnx(실기 YoloOnnxDetector, 기본) | ultralytics(비교용)")
    parser.add_argument("--threads", type=int, default=4, help="ONNX intra-op 스레드 수")
    parser.add_argument("--conf", type=float, default=DEFAULT_CONF)
    parser.add_argument("--nms-iou", type=float, default=DEFAULT_NMS_IOU)
    parser.add_argument("--match-iou", type=float, default=DEFAULT_MATCH_IOU)
    parser.add_argument("--person-class-id", type=int, default=PERSON_CLASS_ID)
    parser.add_argument("--duration", type=int, default=DEFAULT_DURATION)
    parser.add_argument("--warmup", type=int, default=DEFAULT_WARMUP)
    parser.add_argument("--list-models", action="store_true",
                        help="발견된 모델과 입력 크기를 출력하고 종료")
    parser.add_argument("--dataset-only", action="store_true",
                        help="카메라 없이 데이터셋 정확도·속도만 측정")
    parser.add_argument("--tracking", action="store_true",
                        help="ultralytics 백엔드 전용: ByteTrack 추적 모드")
    parser.add_argument("--hflip", action="store_true")
    parser.add_argument("--vflip", action="store_true")
    parser.add_argument("--cooldown", type=int, default=0)
    args = parser.parse_args(argv)

    if args.cooldown < 0:
        parser.error("--cooldown must be non-negative")
    if args.tracking and args.backend != "ultralytics":
        parser.error("--tracking is only supported with --backend ultralytics")

    paths = discover_models(args.model_dir)
    print(f"Found {len(paths)} ONNX models in {args.model_dir}", flush=True)
    for _, res, path in paths:
        print(f"  {path.name}: input (H,W)={res}, W x H={resolution_label(res)}", flush=True)
    if args.list_models:
        return 0

    out = args.out / time.strftime("%Y%m%d_%H%M%S")
    out.mkdir(parents=True, exist_ok=True)
    dataset = load_dataset(args.dataset, split=args.split, person_class_id=args.person_class_id)

    if args.dataset_only:
        summaries: list[dict[str, Any]] = []
        for name, res, path in paths:
            backend = _make_backend(args, path, res)
            try:
                accuracy = evaluate_dataset(
                    backend, dataset, out / f"{name}_images.csv",
                    conf=args.conf, match_iou=args.match_iou, warmup=args.warmup,
                )
            finally:
                backend.close()
            summaries.append(dict(
                model=name, resolution=resolution_label(res), model_file=path.name,
                backend=args.backend, **accuracy,
            ))
            save_csv(out / "summary.csv", summaries)
            print(summaries[-1], flush=True)
            gc.collect()
        print(f"Saved: {out}")
        return 0

    from psafe.node.sources.picamera import Picamera2Source

    camera = Picamera2Source(RealClock(), hflip=args.hflip, vflip=args.vflip)
    summaries = []
    camera.open()
    try:
        for name, res, path in paths:
            print(f"\nTesting {path.name} {resolution_label(res)} (backend={args.backend})", flush=True)
            backend = _make_backend(args, path, res)
            try:
                rows, summary = bench_camera(backend, camera, duration=args.duration, warmup=args.warmup)
                suffix = "track" if args.tracking else "detect"
                save_csv(out / f"{name}_{suffix}.csv", rows)
                accuracy = evaluate_dataset(
                    backend, dataset, out / f"{name}_images.csv",
                    conf=args.conf, match_iou=args.match_iou, warmup=args.warmup,
                )
            finally:
                backend.close()
            summaries.append(dict(
                model=name, resolution=resolution_label(res), model_file=path.name,
                backend=args.backend, device="Pi 4 CPU", tracking=args.tracking,
                parameters=parameter_count(name), size_MB=round(path.stat().st_size / 1e6, 4),
                duration_s=args.duration, **summary, **accuracy,
            ))
            save_csv(out / "summary.csv", summaries)
            print(rows[-1], flush=True)
            gc.collect()
            if len(summaries) < len(paths) and args.cooldown > 0:
                time.sleep(args.cooldown)
    finally:
        camera.close()
    print(f"Saved: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
