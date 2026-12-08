"""window_band(창문 기준 띠)에 필요한 ONNX 2개를 만든다 (PC, ultralytics 필요).

    yoloModels/yolo26n_coco_320x640.onnx       사람 모델, 창문을 못 찾았을 때 (COCO yolo26n, 입력 640x320)
    yoloModels/side_v2_yolo26n_320x640.onnx    창문 모델 side_v2 (입력 640x320)
    (yoloModels/yolo26n_coco_192x640.onnx      창문을 찾았을 때 사람 모델: 이미 저장소에 있음)

PowerShell에서 (export_yolo26n_192x640.py를 돌렸던 가상환경을 켜고, 이 파일이 있는 폴더에서. 결과는 그 아래 yoloModels 폴더):
    python export_window_band.py --side-pt "C:\\Users\\user\\Downloads\\전달_side_v2\\1_모델\\side_v2_yolo26n_best.pt"

두 모델 모두 출력이 [1, 4+클래스, N] 형태여야 프로젝트 검출기(psafe yolo_onnx)가 읽는다.
  COCO: [1, 84, 4200], side_v2: [1, 5, 4200]  (640x320 입력, stride 8·16·32 격자 합 4200)
"""

import argparse
import os
import shutil
import sys

H, W = 320, 640
OUT_DIR = "yoloModels"
TARGETS = {
    "coco": ("yolo26n.pt", "yolo26n_coco_320x640.onnx", 84),
    "side": (None, "side_v2_yolo26n_320x640.onnx", 5),
}


def export(pt, out_name, n_out):
    from ultralytics import YOLO
    kw = dict(format="onnx", imgsz=(H, W), opset=13, simplify=True, dynamic=False, batch=1)
    print(f"[export] {pt} -> {out_name} (input {W}x{H})")
    try:
        path = YOLO(pt).export(**kw, end2end=False)       # 예전 버전: 이 옵션이 있어야 [1, 4+nc, N]
    except (SyntaxError, KeyError, TypeError, ValueError) as e:
        print(f"         end2end 옵션 없이 다시 내보냄 ({type(e).__name__})")
        path = YOLO(pt).export(**kw)
    os.makedirs(OUT_DIR, exist_ok=True)
    dst = os.path.join(OUT_DIR, out_name)
    shutil.move(str(path), dst)
    check(dst, n_out)
    return dst


def check(model, n_out):
    import numpy as np
    import onnxruntime as ort
    s = ort.InferenceSession(model, providers=["CPUExecutionProvider"])
    ishape, oshape = s.get_inputs()[0].shape, s.get_outputs()[0].shape
    print(f"         {model}: input {ishape}, output {oshape}")
    if list(ishape) != [1, 3, H, W]:
        sys.exit(f"input must be [1, 3, {H}, {W}], got {ishape}")
    if oshape[1] != n_out:
        sys.exit(f"output must be [1, {n_out}, N], got {oshape}: export again with end2end=False "
                 "(update ultralytics if the option is ignored)")
    s.run(None, {s.get_inputs()[0].name: np.zeros((1, 3, H, W), np.float32)})


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--side-pt", required=True, help="side_v2_yolo26n_best.pt 경로 (전달_side_v2/1_모델)")
    ap.add_argument("--coco-pt", default="yolo26n.pt", help="COCO yolo26n 가중치 (없으면 ultralytics가 받음)")
    a = ap.parse_args()
    if not os.path.isfile(a.side_pt):
        sys.exit(f"--side-pt not found: {a.side_pt}")
    made = [export(a.coco_pt, TARGETS["coco"][1], TARGETS["coco"][2]),
            export(a.side_pt, TARGETS["side"][1], TARGETS["side"][2])]
    print("\n[done]")
    for m in made:
        print(f"  {m}  ({os.path.getsize(m) / 1e6:.1f} MB)")
    print("Pi A·B의 저장소 yoloModels/ 폴더에 두 파일을 넣으세요 (git으로 올리거나 scp).")


if __name__ == "__main__":
    main()
