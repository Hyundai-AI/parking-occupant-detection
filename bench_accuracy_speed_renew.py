import argparse
import csv
import gc
import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import cv2
from ultralytics import YOLO

# Edit this path. Required layout: images/test and labels/test.
# Every image needs a matching YOLO label .txt; empty files mean no people.
DATASET_PATH = Path("yolo_v2")
DATASET_SPLIT = "test"
PERSON_CLASS_ID = 0
CONFIDENCE = 0.1
MATCH_IOU = 0.5
NMS_IOU = 0.7
MODEL_DIR = Path("onnx_models")

PARAMETER_COUNTS = {"yolov8n": 3151904, "yolo26n": 2408932}
DURATION, WARM = 60, 10



def input_size_from_name(path):
    # Filenames: model_640.onnx or model_(160, 512).onnx.
    # A pair is always (height, width), matching Ultralytics imgsz.
    match = re.fullmatch(
        r".+_(?:(?P<square>[0-9]+)|\(\s*(?P<height>[0-9]+)\s*,\s*(?P<width>[0-9]+)\s*\))",
        path.stem,
    )
    if match is None:
        raise ValueError(
            f"Cannot read input shape from {path.name}; "
            "expected model_640.onnx or model_(160, 512).onnx (height, width)"
        )
    if match["square"] is not None:
        height = width = int(match["square"])
    else:
        height, width = int(match["height"]), int(match["width"])
    if height <= 0 or width <= 0:
        raise ValueError(f"Input dimensions must be positive: {path.name}")
    return height, width


def discover_models(model_dir):
    paths = sorted(p for p in model_dir.iterdir()
                   if p.is_file() and p.suffix.lower() == ".onnx")
    if not paths:
        raise FileNotFoundError(f"No ONNX models in {model_dir}")
    return [(path.stem, input_size_from_name(path), path) for path in paths]


def resolution_label(size):
    height, width = size
    return f"{width}x{height}"  # CSV/display order: width x height


def parameter_count(stem):
    # Optional metadata only; never use this table to select evaluation targets.
    return next((count for name, count in PARAMETER_COUNTS.items()
                 if stem == name or stem.startswith(name + "_")), "")


def get_temp():
    return int(Path("/sys/class/thermal/thermal_zone0/temp").read_text()) / 1000


def sample_temps(start):
    temps = []
    for sec in range(1, DURATION + 1):
        time.sleep(max(0, start + sec - time.perf_counter()))
        temps.append(get_temp())
    return temps


def make_row(second, samples, temp, duration=1):
    infer, process, people = zip(*samples) if samples else ([], [], [])
    mean = np.mean(infer) if infer else None
    proc = np.mean(process) if process else None
    return {
        "second": second,
        "frames": len(samples),
        "inference_mean_ms": round(mean, 3) if infer else "",
        "inference_p50_ms": round(np.percentile(infer, 50), 3) if infer else "",
        "inference_p95_ms": round(np.percentile(infer, 95), 3) if infer else "",
        "inference_fps": round(1000 / mean, 3) if mean else "",
        "processing_mean_ms": round(proc, 3) if process else "",
        "processing_fps": round(1000 / proc, 3) if proc else "",
        "actual_fps": round(len(samples) / duration, 3),
        "temperature_C": round(temp, 2),
        "person_counts": ";".join(map(str, people)),
        "person_mean": round(float(np.mean(people)), 3) if people else "",
        "person_min": min(people) if people else "",
        "person_max": max(people) if people else "",
    }


def bench(model, camera, res, tracking):
    predict = model.track if tracking else model.predict
    kwargs = dict(imgsz=res, rect=False, device="cpu", classes=[0],
                  conf=CONFIDENCE, iou=NMS_IOU, verbose=False)
    if tracking:
        kwargs.update(tracker="bytetrack.yaml", persist=True)

    temp_start = get_temp()
    for _ in range(WARM):
        predict(camera.capture_array(), **kwargs)
    temp_warm = get_temp()

    bins = [[] for _ in range(DURATION)]
    with ThreadPoolExecutor(max_workers=1) as pool:
        start = time.perf_counter()
        future = pool.submit(sample_temps, start)
        while time.perf_counter() < start + DURATION:
            frame = camera.capture_array()
            t0 = time.perf_counter()
            result = predict(frame, **kwargs)[0]
            end = time.perf_counter()
            sec = int(end - start)
            if sec < DURATION:
                bins[sec].append((result.speed["inference"], (end - t0) * 1000,
                                  len(result.boxes)))
        temps = future.result()

    samples = [sample for bucket in bins for sample in bucket]
    rows = [make_row(i + 1, bucket, temps[i]) for i, bucket in enumerate(bins)]
    total = make_row("TOTAL", samples, np.mean(temps), DURATION)
    assert len(rows) == DURATION and sum(r["frames"] for r in rows) == total["frames"]
    rows.append(total)
    summary = {k: v for k, v in total.items() if k not in ("second", "person_counts")}
    summary.update(temp_start_C=round(temp_start, 2), temp_after_warmup_C=round(temp_warm, 2),
                   temp_mean_C=total["temperature_C"], temp_min_C=round(min(temps), 2),
                   temp_max_C=round(max(temps), 2), temp_end_C=round(temps[-1], 2),
                   temp_delta_C=round(temps[-1] - temp_start, 2))
    return rows, summary


def save_csv(path, rows):
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)



def load_dataset():
    image_root = DATASET_PATH / "images" / DATASET_SPLIT
    label_root = DATASET_PATH / "labels" / DATASET_SPLIT
    paths = sorted(p for p in image_root.rglob("*")
                   if p.suffix.lower() in {".jpg", ".jpeg", ".png", ".bmp"})
    if not paths:
        raise ValueError(f"No images under {image_root}")
    dataset = []
    for image_path in paths:
        label_path = label_root / image_path.relative_to(image_root).with_suffix(".txt")
        if not label_path.is_file():
            raise FileNotFoundError(f"Missing label: {label_path}; use empty files for negatives")
        labels = []
        for line_number, line in enumerate(label_path.read_text().splitlines(), 1):
            if not line.strip():
                continue
            values = np.asarray([float(v) for v in line.split()])
            if (len(values) != 5 or not np.isfinite(values).all()
                    or values[0] < 0 or values[0] != int(values[0])
                    or np.any(values[1:] < 0) or np.any(values[1:] > 1)
                    or np.any(values[3:] <= 0)):
                raise ValueError(f"Invalid YOLO detection label: {label_path}:{line_number}")
            if int(values[0]) == PERSON_CLASS_ID:
                labels.append(values[1:])
        dataset.append((image_path, np.asarray(labels).reshape(-1, 4)))
    return dataset


def match_boxes(predictions, targets):
    # Confidence-ordered, one-to-one matching, IoU >= MATCH_IOU.
    matched = np.zeros(len(targets), dtype=bool)
    true_positives = 0
    for box in predictions:
        left_top = np.maximum(box[:2], targets[:, :2])
        right_bottom = np.minimum(box[2:], targets[:, 2:])
        intersection = np.prod(np.maximum(right_bottom - left_top, 0), axis=1)
        area_pred = np.prod(np.maximum(box[2:] - box[:2], 0))
        area_target = np.prod(targets[:, 2:] - targets[:, :2], axis=1)
        overlaps = intersection / np.maximum(area_pred + area_target - intersection, 1e-9)
        overlaps[matched] = -1
        if len(overlaps) and overlaps.max() >= MATCH_IOU:
            matched[overlaps.argmax()] = True
            true_positives += 1
    return true_positives, len(predictions) - true_positives, len(targets) - true_positives


def ratio(numerator, denominator):
    # Undefined values are blank in CSV.
    return numerator / denominator if denominator else ""


def evaluate_dataset(model, dataset, res, output_path):
    kwargs = dict(imgsz=res, rect=False, device="cpu", classes=[0],
                  conf=CONFIDENCE, iou=NMS_IOU, verbose=False)
    first = cv2.imread(str(dataset[0][0]))
    if first is None:
        raise ValueError(f"Cannot decode {dataset[0][0]}")
    for _ in range(WARM):
        model.predict(first, **kwargs)
    rows = []
    tp = fp = fn = 0
    occupied_tp = occupied_fp = occupied_fn = empty_correct = 0
    for image_path, normalized in dataset:
        start = time.perf_counter()
        frame = cv2.imread(str(image_path))
        if frame is None:
            raise ValueError(f"Cannot decode {image_path}")
        height, width = frame.shape[:2]
        predict_start = time.perf_counter()
        result = model.predict(frame, **kwargs)[0]
        end = time.perf_counter()
        centers = normalized[:, :2] * [width, height]
        half_sizes = normalized[:, 2:] * [width, height] / 2
        targets = np.concatenate([centers - half_sizes, centers + half_sizes], axis=1)
        boxes = result.boxes.xyxy.cpu().numpy()
        confidence = result.boxes.conf.cpu().numpy()
        boxes = boxes[np.argsort(-confidence, kind="stable")]
        image_tp, image_fp, image_fn = match_boxes(boxes, targets)
        tp += image_tp
        fp += image_fp
        fn += image_fn
        actual, predicted = len(targets) > 0, len(boxes) > 0
        occupied_tp += int(actual and predicted)
        occupied_fp += int(not actual and predicted)
        occupied_fn += int(actual and not predicted)
        empty_correct += int(not actual and not predicted)
        rows.append(dict(image=str(image_path), gt_people=len(targets),
                         predicted_people=len(boxes), tp=image_tp, fp=image_fp, fn=image_fn,
                         inference_ms=result.speed["inference"],
                         processing_ms=(end - predict_start) * 1000,
                         image_read_and_predict_ms=(end - start) * 1000))
    save_csv(output_path, rows)
    inference = np.asarray([r["inference_ms"] for r in rows])
    process = np.asarray([r["processing_ms"] for r in rows])
    elapsed = sum(r["image_read_and_predict_ms"] for r in rows) / 1000
    return dict(
        test_images=len(rows), confidence=CONFIDENCE, match_iou=MATCH_IOU,
        tp=tp, fp=fp, fn=fn, precision=ratio(tp, tp+fp), recall=ratio(tp, tp+fn),
        f1=ratio(2*tp, 2*tp+fp+fn),
        occupancy_precision=ratio(occupied_tp, occupied_tp+occupied_fp),
        occupancy_recall=ratio(occupied_tp, occupied_tp+occupied_fn),
        empty_false_alarm_rate=ratio(occupied_fp, occupied_fp+empty_correct),
        dataset_inference_mean_ms=float(inference.mean()),
        dataset_inference_p50_ms=float(np.percentile(inference, 50)),
        dataset_inference_p95_ms=float(np.percentile(inference, 95)),
        dataset_inference_fps=1000/float(inference.mean()),
        dataset_processing_mean_ms=float(process.mean()),
        dataset_processing_fps=1000/float(process.mean()),
        dataset_read_predict_fps=len(rows)/elapsed,
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--model-dir", type=Path, default=MODEL_DIR,
                        help="Evaluate every .onnx file directly inside this folder.")
    parser.add_argument("--list-models", action="store_true",
                        help="Print all discovered models and input shapes, then exit.")
    parser.add_argument("--dataset-only", action="store_true",
                        help="Evaluate images and image-loop speed without a camera.")
    for flag in ("tracking", "hflip", "vflip"):
        parser.add_argument(f"--{flag}", action="store_true")
    parser.add_argument("--cooldown", type=int, default=0)
    args = parser.parse_args()
    if args.cooldown < 0:
        parser.error("--cooldown must be non-negative")

    paths = discover_models(args.model_dir)
    print(f"Found {len(paths)} ONNX models in {args.model_dir}", flush=True)
    for _, res, path in paths:
        print(f"  {path.name}: input (H,W)={res}, W x H={resolution_label(res)}", flush=True)
    if args.list_models:
        return

    out = Path("results") / time.strftime("%Y%m%d_%H%M%S")
    out.mkdir(parents=True)
    dataset = load_dataset()
    if args.dataset_only:
        summaries = []
        for name, res, path in paths:
            model = YOLO(str(path), task="detect")
            accuracy = evaluate_dataset(
                model, dataset, res, out / f"{name}_images.csv"
            )
            summaries.append(dict(model=name, resolution=resolution_label(res), model_file=path.name, **accuracy))
            save_csv(out / "summary.csv", summaries)
            print(summaries[-1], flush=True)
            del model
            gc.collect()
        print(f"Saved: {out}")
        return
    from libcamera import Transform
    from picamera2 import Picamera2
    camera = Picamera2()
    summaries = []
    try:
        camera.configure(camera.create_video_configuration(
            sensor={"output_size": (1296, 972), "bit_depth": 10},
            main={"size": (1280, 960), "format": "RGB888"},
            transform=Transform(hflip=args.hflip, vflip=args.vflip),
            controls={"FrameDurationLimits": (33333, 33333)},
            queue=False,
        ))
        camera.start()
        time.sleep(2)
        print(camera.camera_configuration())
        for name, res, path in paths:
            print(f"\nTesting {path.name} {resolution_label(res)}, tracking={args.tracking}", flush=True)
            model = YOLO(str(path), task="detect")
            rows, summary = bench(model, camera, res, args.tracking)
            suffix = "track" if args.tracking else "detect"
            save_csv(out / f"{name}_{suffix}.csv", rows)
            accuracy = evaluate_dataset(
                model, dataset, res, out / f"{name}_images.csv"
            )
            summaries.append(dict(model=name, resolution=resolution_label(res), model_file=path.name, device="Pi 4 CPU",
                                  tracking=args.tracking, parameters=parameter_count(name),
                                  size_MB=round(path.stat().st_size / 1e6, 4),
                                  duration_s=DURATION, **summary, **accuracy))
            save_csv(out / "summary.csv", summaries)
            print(rows[-1], flush=True)
            del model
            gc.collect()
            if len(summaries) < len(paths):
                time.sleep(args.cooldown)
    finally:
        camera.close()
    print(f"Saved: {out}")


if __name__ == "__main__":
    main()