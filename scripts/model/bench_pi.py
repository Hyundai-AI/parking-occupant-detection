"""Pi에서 모델별 추론 속도 비교 (FP32 / INT8 / 이전 모델).

Pi A에서 (psafe를 끈 상태에서 재야 정확함):
    cd ~/project_1/parking-occupant-detection
    ~/psafe-venv/bin/python scripts/model/bench_pi.py

Pi B는 파이썬 경로만 /home/linux/eg/bin/python 으로.
현장 설정과 같게 onnxruntime CPU, 스레드 3개(node 설정 model.options.threads: 3)로 잰다.
입력 내용은 속도에 영향이 없으므로 무작위 값으로 잰다 (전처리 시간은 빠짐).
"""

import os
import platform
import statistics
import sys
import time

import numpy as np
import onnxruntime as ort

MODELS = [
    "yoloModels/yolo26n_coco_192x640.onnx",
    "yoloModels/yolo26n_coco_192x640_int8.onnx",
    "yoloModels/finetune_1204.onnx",            # 12/5 현장 모델 (640x640), 있으면 참고로
]
THREADS = int(os.environ.get("THREADS", "3"))
RUNS = int(os.environ.get("RUNS", "100"))


def temp():
    try:
        return int(open("/sys/class/thermal/thermal_zone0/temp").read()) / 1000
    except OSError:
        return float("nan")


def bench(path):
    so = ort.SessionOptions()
    so.intra_op_num_threads = THREADS
    s = ort.InferenceSession(path, so, providers=["CPUExecutionProvider"])
    inp = s.get_inputs()[0]
    _, _, h, w = inp.shape
    x = np.random.rand(1, 3, h, w).astype(np.float32)
    for _ in range(10):                                  # 예열
        s.run(None, {inp.name: x})
    ts = []
    for _ in range(RUNS):
        t0 = time.perf_counter()
        s.run(None, {inp.name: x})
        ts.append((time.perf_counter() - t0) * 1000)
    ts.sort()
    return h, w, statistics.mean(ts), ts[len(ts) // 2], ts[int(len(ts) * 0.95) - 1]


def main():
    models = sys.argv[1:] or MODELS
    print(f"{platform.node()} | onnxruntime {ort.__version__} | 스레드 {THREADS} | {RUNS}회 | CPU 온도 {temp():.0f}°C")
    print(f"{'모델':45s} {'입력':>9s} {'평균':>8s} {'중앙값':>8s} {'p95':>8s} {'FPS':>6s} {'크기':>7s}")
    base = None
    for m in models:
        if not os.path.exists(m):
            print(f"{m:45s} (파일 없음, 건너뜀)")
            continue
        h, w, mean, p50, p95 = bench(m)
        base = base or mean
        print(f"{os.path.basename(m):45s} {w:>4d}x{h:<4d} {mean:7.1f}ms {p50:7.1f}ms {p95:7.1f}ms "
              f"{1000 / mean:6.1f} {os.path.getsize(m) / 1e6:5.1f}MB  (첫 모델 대비 x{base / mean:.2f})")
    print(f"측정 후 CPU 온도 {temp():.0f}°C (80°C 넘으면 속도가 떨어졌을 수 있음)")


if __name__ == "__main__":
    main()
