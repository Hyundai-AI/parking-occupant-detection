"""yolo26n(COCO, 파인튜닝 안 함) -> ONNX 입력 640x192(가로x세로) -> INT8 정적 양자화 (Pi A·B용).

PowerShell에서 (가상환경 켠 뒤, 이 파일이 있는 폴더에서):
    python scripts/model/export_yolo26n_192x640.py --images "C:\\Users\\user\\Downloads\\1204_bbox_최종\\Outdoor_Person_Side_Reviewed_1204\\side\\images"

--images 옆에 labels 폴더(YOLO 형식 .txt)가 있으면 자동으로 찾아서
  (1) 창문 띠를 자를 세로 위치(crop y)를 사람 박스 위치로 정하고
  (2) FP32와 INT8의 사람 검출 성능(재현율·정밀도, 사진 단위 '사람 있음' 판정)을 비교한다.

만드는 파일 (실행한 폴더):
    yolo26n_coco_192x640.onnx        FP32 (비교·예비용)
    yolo26n_coco_192x640_int8.onnx   INT8 (Pi A·B에 올릴 파일)
    crop_for_pi.txt                  Pi 설정에 넣을 crop 값

처리 순서
  1. ultralytics로 yolo26n.pt를 ONNX로 내보냄: imgsz=(192, 640), 출력 [1, 84, 2520]
     (프로젝트 검출기 psafe yolo_onnx는 [1, 4+클래스, N] 형태만 읽는다)
  2. 창문 띠 위치 결정: 카메라 프레임(1280x960)에서 10:3 띠(1280x384)를 자를 세로 위치
  3. 정적 INT8 양자화 (QDQ, 가중치 채널별 int8, 활성값 uint8). 보정 사진은 현장(Pi)과 같은 전처리:
     띠 자르기 -> 640x192 letterbox -> RGB 0~1 (psafe yolo_common과 동일)
     기본으로 마지막 검출 헤드(Detect)는 FP32로 남긴다 (점수·박스 정확도 보호). --quant-head면 헤드도 양자화
  4. 보정에 안 쓴 사진으로 FP32와 INT8을 비교하고, 이 PC에서의 추론 시간을 보여 준다
"""

import argparse
import glob
import os
import random
import re
import shutil
import sys
import time

import cv2
import numpy as np

H, W = 192, 640                          # 모델 입력 (세로, 가로)
FP32 = "yolo26n_coco_192x640.onnx"
INT8 = "yolo26n_coco_192x640_int8.onnx"
PRE = "yolo26n_coco_192x640_pre.onnx"    # 양자화 전처리 중간 파일 (끝나면 지움)
CONF = 0.30                              # psafe fsm.person_conf_low (현장 판정 기준)
IOU_NMS = 0.45                           # psafe yolo_onnx iou_threshold
IOU_MATCH = 0.5                          # 정답 박스와 맞았다고 보는 IoU


# ---- 전처리: psafe/node/detectors/yolo_common.py 의 letterbox / to_blob 과 같게 ----

def letterbox(img, th=H, tw=W, pad_value=114):
    h, w = img.shape[:2]
    scale = min(tw / w, th / h)
    nw, nh = round(w * scale), round(h * scale)
    resized = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_LINEAR) if (nw, nh) != (w, h) else img
    px, py = (tw - nw) // 2, (th - nh) // 2
    out = np.full((th, tw, 3), pad_value, np.uint8)
    out[py:py + nh, px:px + nw] = resized
    return out, scale, px, py


def to_blob(img_bgr):
    return np.ascontiguousarray(img_bgr[:, :, ::-1].transpose(2, 0, 1)[None], dtype=np.float32) / 255.0


def imread(path):
    data = np.fromfile(path, np.uint8)                 # 한글 경로도 읽히게 (cv2.imread는 Windows 한글 경로 실패)
    img = cv2.imdecode(data, cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError(f"cannot read image: {path}")
    return img


def band_height(w):
    return round(w * H / W)                             # 1280 폭이면 384


def prep(path, crop_y):
    """Pi와 같게: 프레임에서 [0, crop_y, 폭, 띠 높이]를 자르고 640x192로."""
    img = imread(path)
    h, w = img.shape[:2]
    bh = min(h, band_height(w))
    y0 = max(0, min(crop_y, h - bh))
    boxed, scale, px, py = letterbox(img[y0:y0 + bh])
    return to_blob(boxed), (y0, bh, w, h, scale, px, py)


def list_images(folder):
    files = []
    for ext in ("*.png", "*.jpg", "*.jpeg", "*.bmp"):
        files += glob.glob(os.path.join(folder, ext))
    return sorted(set(files))


def read_labels(label_dir, img_path, w, h):
    """YOLO .txt -> 원본 프레임 픽셀 xyxy (class 0 = person만)."""
    if not label_dir:
        return None
    p = os.path.join(label_dir, os.path.splitext(os.path.basename(img_path))[0] + ".txt")
    if not os.path.exists(p):
        return None
    boxes = []
    for line in open(p, encoding="utf-8").read().splitlines():
        v = line.split()
        if len(v) >= 5 and v[0] == "0":
            cx, cy, bw, bh = map(float, v[1:5])
            boxes.append([(cx - bw / 2) * w, (cy - bh / 2) * h, (cx + bw / 2) * w, (cy + bh / 2) * h])
    return np.array(boxes, np.float32).reshape(-1, 4)


# ---- 1. 내보내기 ----

def export_fp32():
    from ultralytics import YOLO
    print("[1/4] yolo26n.pt -> ONNX 640x192")
    kw = dict(format="onnx", imgsz=(H, W), opset=13, simplify=True, dynamic=False, batch=1)
    try:
        path = YOLO("yolo26n.pt").export(**kw, end2end=False)     # 예전 버전: 이 옵션이 있어야 [1, 84, N]
    except (SyntaxError, KeyError, TypeError, ValueError) as e:
        # 최신 버전은 기본 출력이 이미 [1, 84, N]이고 end2end 옵션이 없을 수 있다
        print(f"      end2end 옵션 없이 다시 내보냄 ({type(e).__name__})")
        path = YOLO("yolo26n.pt").export(**kw)
    shutil.move(str(path), FP32)
    check_shapes(FP32)


def check_shapes(model):
    import onnxruntime as ort
    s = ort.InferenceSession(model, providers=["CPUExecutionProvider"])
    ishape, oshape = s.get_inputs()[0].shape, s.get_outputs()[0].shape
    print(f"      {model}: input {ishape}, output {oshape}")
    if list(ishape) != [1, 3, H, W]:
        sys.exit(f"input must be [1, 3, {H}, {W}], got {ishape}")
    if oshape[1] != 84:
        sys.exit(f"output must be [1, 84, N] (COCO 80 classes). Got {oshape}: "
                 "export again with end2end=False (update ultralytics if the option is ignored)")


# ---- 2. 창문 띠 위치 ----

def choose_crop_y(files, label_dir, manual):
    w, h = imread(files[0]).shape[1::-1]
    bh = band_height(w)
    if manual is not None:
        print(f"[2/4] 창문 띠: 직접 지정 crop y = {manual}")
        return manual, w, h, bh
    boxes = []
    for f in files:
        b = read_labels(label_dir, f, w, h)
        if b is not None and len(b):
            boxes.append(b[(b[:, 3] - b[:, 1]) < 0.5 * h])   # 프레임 절반보다 큰 박스(카메라 앞 사람)는 제외
    if not boxes or not sum(len(b) for b in boxes):
        y = (h - bh) // 2
        print(f"[2/4] 창문 띠: 라벨이 없어 가운데로 crop y = {y}")
        return y, w, h, bh
    b = np.concatenate(boxes)
    best = None
    for y in range(0, h - bh + 1, 8):
        vis = (np.minimum(b[:, 3], y + bh) - np.maximum(b[:, 1], y)).clip(0) / (b[:, 3] - b[:, 1])
        score = ((vis >= 0.99).mean(), (vis >= 0.5).mean(), -abs(y - (h - bh) / 2))
        if best is None or score > best[0]:
            best = (score, y)
    (full, half, _), y = best
    print(f"[2/4] 창문 띠: 사람 박스 {len(b)}개 기준 crop y = {y} "
          f"(박스 전체가 띠 안 {full * 100:.0f}%, 절반 이상 {half * 100:.0f}%)")
    return y, w, h, bh


# ---- 3. 양자화 ----

def quantize(calib_files, crop_y, quant_head):
    import onnx
    import onnxruntime as ort
    from onnxruntime.quantization import (CalibrationDataReader, CalibrationMethod, QuantFormat,
                                          QuantType, quantize_static)
    from onnxruntime.quantization.shape_inference import quant_pre_process

    quant_pre_process(FP32, PRE)
    model = onnx.load(PRE)
    exclude = []
    if not quant_head:
        idx = [int(m.group(1)) for n in model.graph.node if (m := re.search(r"/model\.(\d+)/", n.name))]
        if idx:
            head = max(idx)                               # 마지막 모듈 = Detect 헤드
            exclude = [n.name for n in model.graph.node if f"/model.{head}/" in n.name]
            print(f"      Detect 헤드(model.{head}) 노드 {len(exclude)}개는 FP32로 남김")

    class CalibReader(CalibrationDataReader):
        def __init__(self, files, input_name):
            self.files, self.name = iter(files), input_name

        def get_next(self):
            f = next(self.files, None)
            return None if f is None else {self.name: prep(f, crop_y)[0]}

    input_name = ort.InferenceSession(PRE, providers=["CPUExecutionProvider"]).get_inputs()[0].name
    print(f"[3/4] INT8 정적 양자화 (보정 사진 {len(calib_files)}장)")
    quantize_static(
        PRE, INT8, CalibReader(calib_files, input_name),
        quant_format=QuantFormat.QDQ,
        op_types_to_quantize=["Conv"],
        per_channel=True,
        weight_type=QuantType.QInt8,
        activation_type=QuantType.QUInt8,
        calibrate_method=CalibrationMethod.MinMax,
        nodes_to_exclude=exclude,
    )
    src, dst = onnx.load(FP32), onnx.load(INT8)          # 클래스 이름 등 메타데이터 옮기기 (psafe가 names를 읽음)
    have = {p.key for p in dst.metadata_props}
    for p in src.metadata_props:
        if p.key not in have:
            dst.metadata_props.add(key=p.key, value=p.value)
    onnx.save(dst, INT8)
    os.remove(PRE)
    check_shapes(INT8)


# ---- 4. 비교 ----

def nms(boxes, scores, thr):
    order, keep = scores.argsort()[::-1], []
    while order.size:
        i = order[0]
        keep.append(i)
        rest = order[1:]
        iw = (np.minimum(boxes[i, 2], boxes[rest, 2]) - np.maximum(boxes[i, 0], boxes[rest, 0])).clip(0)
        ih = (np.minimum(boxes[i, 3], boxes[rest, 3]) - np.maximum(boxes[i, 1], boxes[rest, 1])).clip(0)
        inter = iw * ih
        a = (boxes[:, 2] - boxes[:, 0]) * (boxes[:, 3] - boxes[:, 1])
        order = rest[inter / (a[i] + a[rest] - inter + 1e-9) <= thr]
    return keep


def persons(out, meta, conf=CONF):
    """[1, 84, N] -> 원본 프레임 픽셀 xyxy (person, 점수 >= conf)."""
    y0, bh, w, h, scale, px, py = meta
    p = out[0]
    s = p[4]                                              # 행 4 = COCO person
    m = s >= conf
    if not m.any():
        return np.zeros((0, 4), np.float32), np.zeros(0)
    cx, cy, bw, bhh = p[0, m], p[1, m], p[2, m], p[3, m]
    b = np.stack([cx - bw / 2, cy - bhh / 2, cx + bw / 2, cy + bhh / 2], 1)
    b[:, [0, 2]] = (b[:, [0, 2]] - px) / scale
    b[:, [1, 3]] = (b[:, [1, 3]] - py) / scale + y0
    k = nms(b, s[m], IOU_NMS)
    return b[k], s[m][k]


def iou(a, b):
    iw = (np.minimum(a[:, None, 2], b[None, :, 2]) - np.maximum(a[:, None, 0], b[None, :, 0])).clip(0)
    ih = (np.minimum(a[:, None, 3], b[None, :, 3]) - np.maximum(a[:, None, 1], b[None, :, 1])).clip(0)
    inter = iw * ih
    aa = (a[:, 2] - a[:, 0]) * (a[:, 3] - a[:, 1])
    bb = (b[:, 2] - b[:, 0]) * (b[:, 3] - b[:, 1])
    return inter / (aa[:, None] + bb[None] - inter + 1e-9)


def compare(test_files, crop_y, label_dir, runs=20):
    import onnxruntime as ort
    print(f"[4/4] FP32 vs INT8 비교 (보정에 안 쓴 사진 {len(test_files)}장, person 점수 {CONF} 이상)")
    sess = {k: ort.InferenceSession(m, providers=["CPUExecutionProvider"]) for k, m in (("FP32", FP32), ("INT8", INT8))}
    name = sess["FP32"].get_inputs()[0].name
    st = {k: dict(tp=0, fp=0, fn=0, img_ok=0, img_pos=0, img_pos_hit=0, img_neg=0, img_neg_clean=0) for k in sess}
    labeled, agree, diffs = 0, 0, []
    for f in test_files:
        x, meta = prep(f, crop_y)
        y0, bh, w, h = meta[:4]
        gt = read_labels(label_dir, f, w, h)
        if gt is not None:
            vis = (np.minimum(gt[:, 3], y0 + bh) - np.maximum(gt[:, 1], y0)).clip(0) / (gt[:, 3] - gt[:, 1] + 1e-9)
            gt = gt[vis >= 0.5]                           # 띠 안에 절반 이상 보이는 사람만 정답으로
            gt[:, 1] = gt[:, 1].clip(y0, y0 + bh)
            gt[:, 3] = gt[:, 3].clip(y0, y0 + bh)
            labeled += 1
        res = {}
        for k, s in sess.items():
            out = s.run(None, {name: x})[0]
            res[k] = (persons(out, meta), float(out[0, 4].max()))
            if gt is None:
                continue
            det = res[k][0][0]
            matched = set()
            if len(det) and len(gt):
                M = iou(det, gt)
                for i in np.argsort(-M.max(1)):
                    j = int(M[i].argmax())
                    if M[i, j] >= IOU_MATCH and j not in matched:
                        matched.add(j)
            t = st[k]
            t["tp"] += len(matched)
            t["fp"] += len(det) - len(matched)
            t["fn"] += len(gt) - len(matched)
            if len(gt):
                t["img_pos"] += 1
                t["img_pos_hit"] += len(det) > 0
            else:
                t["img_neg"] += 1
                t["img_neg_clean"] += len(det) == 0
        diffs.append(abs(res["FP32"][1] - res["INT8"][1]))
        agree += (len(res["FP32"][0][0]) > 0) == (len(res["INT8"][0][0]) > 0)

    print(f"      FP32/INT8 '사람 있음' 판정 일치: {agree}/{len(test_files)}, "
          f"사진별 최고 person 점수 차이 평균 {np.mean(diffs):.3f} (최대 {np.max(diffs):.3f})")
    if labeled:
        print(f"      라벨 기준 ({labeled}장, 박스 IoU {IOU_MATCH}):")
        for k, t in st.items():
            rec = t["tp"] / max(1, t["tp"] + t["fn"])
            pre = t["tp"] / max(1, t["tp"] + t["fp"])
            print(f"        {k}: 박스 재현율 {rec * 100:.1f}%  정밀도 {pre * 100:.1f}%  |  "
                  f"사람 있는 사진에서 검출 {t['img_pos_hit']}/{t['img_pos']}  "
                  f"빈 사진에서 오검출 없음 {t['img_neg_clean']}/{t['img_neg']}")

    x, _ = prep(test_files[0], crop_y)
    for k, s in sess.items():
        s.run(None, {name: x})
        t0 = time.perf_counter()
        for _ in range(runs):
            s.run(None, {name: x})
        print(f"      이 PC 추론 시간 {k}: {(time.perf_counter() - t0) / runs * 1000:.1f} ms (Pi와는 다름)")
    for m in (FP32, INT8):
        print(f"      {m}: {os.path.getsize(m) / 1e6:.1f} MB")


def sweep(test_files, crop_y, label_dir, confs):
    """person 점수 기준(fsm.person_conf_low)별로 사진 단위 판정을 비교한다. 라벨이 있어야 한다."""
    import onnxruntime as ort
    sess = {k: ort.InferenceSession(m, providers=["CPUExecutionProvider"]) for k, m in (("FP32", FP32), ("INT8", INT8))}
    name = sess["FP32"].get_inputs()[0].name
    outs = []
    for f in test_files:
        x, meta = prep(f, crop_y)
        y0, bh, w, h = meta[:4]
        gt = read_labels(label_dir, f, w, h)
        if gt is None:
            continue
        vis = (np.minimum(gt[:, 3], y0 + bh) - np.maximum(gt[:, 1], y0)).clip(0) / (gt[:, 3] - gt[:, 1] + 1e-9)
        outs.append((int((vis >= 0.5).sum()), meta, {k: s.run(None, {name: x})[0] for k, s in sess.items()}))
    pos = sum(1 for n, _, _ in outs if n)
    neg = len(outs) - pos
    print(f"\nperson 점수 기준별 사진 단위 판정 (사람 있는 사진 {pos}장, 빈 사진 {neg}장)")
    print("  기준   | FP32 사람 검출 | FP32 빈 사진 오검출 | INT8 사람 검출 | INT8 빈 사진 오검출")
    for c in confs:
        row = []
        for k in ("FP32", "INT8"):
            hit = sum(1 for n, meta, o in outs if n and len(persons(o[k], meta, c)[0]))
            fp = sum(1 for n, meta, o in outs if not n and len(persons(o[k], meta, c)[0]))
            row += [f"{hit}/{pos} ({hit / max(1, pos) * 100:.0f}%)", f"{fp}/{neg}"]
        print(f"  {c:.2f}   | {row[0]:>14} | {row[1]:>18} | {row[2]:>14} | {row[3]:>18}")


# ---- 상세 분석 (--analyze) ----

def ap50(dets, n_gt):
    """dets: [(점수, 맞음 여부)] 전체 사진 모음 -> VOC 방식(모든 점 보간) AP@0.5."""
    if not n_gt or not dets:
        return 0.0
    d = sorted(dets, key=lambda t: -t[0])
    tp = np.cumsum([t[1] for t in d])
    fp = np.cumsum([1 - t[1] for t in d])
    rec, prec = tp / n_gt, tp / np.maximum(tp + fp, 1e-9)
    mrec = np.concatenate([[0], rec, [1]])
    mpre = np.concatenate([[1], prec, [0]])
    for i in range(len(mpre) - 2, -1, -1):
        mpre[i] = max(mpre[i], mpre[i + 1])
    idx = np.where(mrec[1:] != mrec[:-1])[0]
    return float(np.sum((mrec[idx + 1] - mrec[idx]) * mpre[idx + 1]))


def match(det, gt):
    """점수 높은 순으로 정답과 1:1 매칭 -> 각 검출이 맞았는지 (True/False) 리스트."""
    ok, used = [], set()
    M = iou(det, gt) if len(det) and len(gt) else None
    for i in range(len(det)):
        j = int(M[i].argmax()) if M is not None else -1
        hit = M is not None and M[i, j] >= IOU_MATCH and j not in used
        if hit:
            used.add(j)
        ok.append(bool(hit))
    return ok


def visible_gt(gt, y0, bh):
    vis = (np.minimum(gt[:, 3], y0 + bh) - np.maximum(gt[:, 1], y0)).clip(0) / (gt[:, 3] - gt[:, 1] + 1e-9)
    g = gt[vis >= 0.5].copy()
    g[:, 1] = g[:, 1].clip(y0, y0 + bh)
    g[:, 3] = g[:, 3].clip(y0, y0 + bh)
    return g


def analyze_results(rows, outdir):
    """rows: [(파일, gt, meta, {FP32: out, INT8: out})] -> 보고서 문자열 (파일로도 저장)."""
    lines = []
    say = lines.append
    pos = [r for r in rows if len(r[1])]
    neg = [r for r in rows if not len(r[1])]
    n_gt = sum(len(r[1]) for r in rows)
    say(f"평가 사진 {len(rows)}장 (사람 있음 {len(pos)}장, 빈 사진 {len(neg)}장), 정답 사람 박스 {n_gt}개")
    say("")
    say("1) 박스 단위 (IoU 0.5)")
    say("   모델 | AP50  | 기준 0.30에서 재현율 / 정밀도 / 검출 수")
    for k in ("FP32", "INT8"):
        allv, tp30, nd30 = [], 0, 0
        for f, gt, meta, o in rows:
            det, sc = persons(o[k], meta, 0.01)
            ok = match(det, gt)
            allv += list(zip(sc.tolist(), ok))
            m30 = sc >= CONF
            ok30 = match(det[m30], gt)
            tp30 += sum(ok30)
            nd30 += int(m30.sum())
        say(f"   {k} | {ap50(allv, n_gt) * 100:5.1f} | {tp30 / max(1, n_gt) * 100:5.1f}% / "
            f"{tp30 / max(1, nd30) * 100:5.1f}% / {nd30}")
    say("")
    say("2) 사진 단위 '사람 있음' 판정 (현장 판정과 같은 방식: 사람 박스가 하나라도 있으면 있음)")
    say("   기준 | FP32 사람 사진 검출 | FP32 빈 사진 오검출 | INT8 사람 사진 검출 | INT8 빈 사진 오검출")
    mx = {k: [float(r[3][k][0, 4].max()) for r in rows] for k in ("FP32", "INT8")}
    for c in (0.10, 0.15, 0.20, 0.25, 0.30, 0.35, 0.40, 0.50):
        cells = []
        for k in ("FP32", "INT8"):
            hit = sum(1 for r in pos if len(persons(r[3][k], r[2], c)[0]))
            fa = sum(1 for r in neg if len(persons(r[3][k], r[2], c)[0]))
            cells += [f"{hit}/{len(pos)} ({hit / max(1, len(pos)) * 100:.0f}%)", f"{fa}/{len(neg)}"]
        say(f"   {c:.2f} | {cells[0]:>19} | {cells[1]:>18} | {cells[2]:>19} | {cells[3]:>18}")
    say("")
    a, b = np.array(mx["FP32"]), np.array(mx["INT8"])
    d = b - a
    say("3) 점수 변화 (사진별 최고 person 점수, INT8 - FP32)")
    say(f"   평균 {d.mean():+.3f}, 절댓값 평균 {np.abs(d).mean():.3f}, 최대 감소 {d.min():+.3f}, 최대 증가 {d.max():+.3f}, "
        f"상관계수 {np.corrcoef(a, b)[0, 1]:.3f}")
    say(f"   점수가 0.05 넘게 떨어진 사진 {(d < -0.05).sum()}장, 0.05 넘게 오른 사진 {(d > 0.05).sum()}장")
    flips = [(os.path.basename(r[0]), len(r[1]), a[i], b[i]) for i, r in enumerate(rows)
             if (a[i] >= CONF) != (b[i] >= CONF)]
    say("")
    say(f"4) 기준 {CONF}에서 FP32와 INT8 판정이 갈린 사진 {len(flips)}장 (사진은 {outdir}\\diff_*.jpg)")
    for name, ng, fa, fb in flips:
        say(f"   {name}: 정답 {ng}명, FP32 {fa:.2f} -> INT8 {fb:.2f}")
    return "\n".join(lines), flips


def draw_diff(rows, flips, outdir):
    names = {f[0] for f in flips}
    for f, gt, meta, o in rows:
        if os.path.basename(f) not in names:
            continue
        y0, bh = meta[0], meta[1]
        img = imread(f)
        panels = []
        for k, color in (("FP32", (255, 128, 0)), ("INT8", (0, 0, 255))):
            im = img.copy()
            cv2.rectangle(im, (0, y0), (im.shape[1] - 1, y0 + bh), (0, 255, 255), 2)
            for g in gt:
                cv2.rectangle(im, (int(g[0]), int(g[1])), (int(g[2]), int(g[3])), (0, 200, 0), 2)
            det, sc = persons(o[k], meta, 0.10)
            for bb, s_ in zip(det, sc):
                cv2.rectangle(im, (int(bb[0]), int(bb[1])), (int(bb[2]), int(bb[3])), color, 3 if s_ >= CONF else 1)
                cv2.putText(im, f"{s_:.2f}", (int(bb[0]), int(bb[1]) - 6), cv2.FONT_HERSHEY_SIMPLEX, 0.8, color, 2)
            cv2.putText(im, k, (20, 50), cv2.FONT_HERSHEY_SIMPLEX, 1.6, color, 3)
            panels.append(im[max(0, y0 - 40):y0 + bh + 40])
        out = np.concatenate(panels, 0)
        ok, buf = cv2.imencode(".jpg", out)
        buf.tofile(os.path.join(outdir, "diff_" + os.path.basename(f)))


def analyze(files, crop_y, label_dir, outdir="analysis"):
    import onnxruntime as ort
    if not label_dir:
        sys.exit("--analyze needs a labels folder")
    os.makedirs(outdir, exist_ok=True)
    sess = {k: ort.InferenceSession(m, providers=["CPUExecutionProvider"]) for k, m in (("FP32", FP32), ("INT8", INT8))}
    name = sess["FP32"].get_inputs()[0].name
    rows = []
    for f in files:
        x, meta = prep(f, crop_y)
        gt = read_labels(label_dir, f, meta[2], meta[3])
        if gt is None:
            continue
        rows.append((f, visible_gt(gt, meta[0], meta[1]), meta, {k: s.run(None, {name: x})[0] for k, s in sess.items()}))
    report, flips = analyze_results(rows, outdir)
    draw_diff(rows, flips, outdir)
    with open(os.path.join(outdir, "per_image.csv"), "w", encoding="utf-8-sig") as fp:
        fp.write("file,gt_persons,fp32_max_score,int8_max_score\n")
        for f, gt, meta, o in rows:
            fp.write(f"{os.path.basename(f)},{len(gt)},{o['FP32'][0, 4].max():.4f},{o['INT8'][0, 4].max():.4f}\n")
    open(os.path.join(outdir, "report.txt"), "w", encoding="utf-8").write(report + "\n")
    print(report)
    print(f"\n저장: {outdir}\\report.txt, per_image.csv, diff_*.jpg")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--images", "--calib", dest="images", required=True, help="현장 카메라 사진 폴더")
    ap.add_argument("--labels", help="YOLO 라벨 폴더 (기본: --images 옆의 labels 폴더가 있으면 사용)")
    ap.add_argument("--crop-y", type=int, help="창문 띠 세로 시작 위치를 직접 지정 (기본: 라벨로 자동)")
    ap.add_argument("--test-ratio", type=float, default=0.3, help="비교용으로 떼어 둘 비율 (기본 0.3)")
    ap.add_argument("--quant-head", action="store_true", help="Detect 헤드까지 양자화 (더 빠르지만 정확도 손실 큼)")
    ap.add_argument("--skip-export", action="store_true", help=f"이미 있는 {FP32}로 양자화만")
    ap.add_argument("--analyze", action="store_true", help="이미 만든 두 모델의 상세 비교 (AP50, 기준별 판정, 점수 변화, 갈린 사진)")
    ap.add_argument("--all", action="store_true", help="--analyze에서 비교용 사진만이 아니라 전체 사진으로 평가")
    ap.add_argument("--eval-only", action="store_true", help="내보내기·양자화 없이 이미 만든 두 모델을 기준별로 비교만")
    ap.add_argument("--conf-sweep", default="0.10,0.15,0.20,0.25,0.30", help="--eval-only에서 비교할 person 점수 기준들")
    args = ap.parse_args()

    files = list_images(args.images)
    if len(files) < 20:
        sys.exit(f"not enough images in {args.images} ({len(files)})")
    label_dir = args.labels or os.path.join(os.path.dirname(os.path.normpath(args.images)), "labels")
    label_dir = label_dir if os.path.isdir(label_dir) else None
    print(f"사진 {len(files)}장, 라벨 폴더: {label_dir or '없음'}")

    random.Random(0).shuffle(files)
    n_test = max(10, int(len(files) * args.test_ratio))
    test, calib = files[:n_test], files[n_test:]

    if args.analyze:
        crop_y = choose_crop_y(files, label_dir, args.crop_y)[0]
        target = files if args.all else test
        print(f"상세 분석: {'전체' if args.all else '비교용'} 사진 {len(target)}장"
              + (" (보정에 쓴 사진 포함)" if args.all else ""))
        analyze(target, crop_y, label_dir)
        return
    if args.eval_only:
        crop_y = choose_crop_y(files, label_dir, args.crop_y)[0]
        sweep(test, crop_y, label_dir, [float(c) for c in args.conf_sweep.split(",")])
        return
    if not args.skip_export:
        export_fp32()
    crop_y, w, h, bh = choose_crop_y(files, label_dir, args.crop_y)
    quantize(calib, crop_y, args.quant_head)
    compare(test, crop_y, label_dir)

    crop = f"crop: [0, {crop_y}, {w}, {bh}]"
    open("crop_for_pi.txt", "w", encoding="utf-8").write(crop + "\n")
    print(f"\n완료: Pi A·B에는 {INT8} 를 올리고, 설정의 source.options에 '{crop}' 를 넣으세요. (crop_for_pi.txt)")


if __name__ == "__main__":
    main()
