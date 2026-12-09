"""모델 없이 YOLO 전처리/후처리를 검사한다. 실제 모델 테스트는
models/yolo11n_320.onnx가 있을 때만 실행된다."""

from pathlib import Path

import numpy as np
import pytest

from psafe.common.packets import FramePacket
from psafe.node.detectors.yolo_onnx import (
    COCO80, decode, decode_end2end, input_hw, is_end2end, letterbox, names_from_metadata, nms, to_blob,
)

NAMES = ["person", "car"]


def raw(*boxes):
    """Build a (1, 4+2, N) output from (cx, cy, w, h, p_person, p_car) tuples."""
    return np.array(boxes, np.float32).T[None]


def test_letterbox_landscape():
    img = np.zeros((480, 640, 3), np.uint8)
    out, scale, px, py = letterbox(img, 320)
    assert out.shape == (320, 320, 3)
    assert scale == 0.5 and px == 0 and py == 40      # 640x480 -> 320x240, 위아래 여백


def test_to_blob_layout():
    img = np.zeros((4, 4, 3), np.uint8)
    img[..., 2] = 255                                  # BGR 기준 빨강
    b = to_blob(img)
    assert b.shape == (1, 3, 4, 4) and b.dtype == np.float32
    assert b[0, 0].max() == 1.0 and b[0, 2].max() == 0.0   # BGR->RGB 후 0번 채널은 R


def test_decode_undoes_letterbox_and_normalizes():
    # 640x480 이미지 -> 배율 0.5, pad_y 40. 원본 기준 사람 위치 (100..300, 100..400)
    # -> 모델 좌표 x 50..150, y 90..240 -> cx 100, cy 165, w 100, h 150
    out = raw((100, 165, 100, 150, 0.9, 0.05))
    (d,) = decode(out, NAMES, 0.25, 0.45, 0.5, 0, 40, 640, 480)
    assert d.cls == "person" and d.conf == pytest.approx(0.9)
    assert d.bbox == pytest.approx((100 / 640, 100 / 480, 300 / 640, 400 / 480), abs=1e-4)


def test_decode_filters_low_conf():
    assert decode(raw((50, 50, 10, 10, 0.1, 0.1)), NAMES, 0.25, 0.45, 1, 0, 0, 100, 100) == []


def test_nms_merges_overlaps_per_class_only():
    out = raw(
        (50, 50, 20, 20, 0.9, 0.0),    # 사람
        (51, 51, 20, 20, 0.8, 0.0),    # 같은 사람, 더 낮은 점수 -> 제거됨
        (50, 50, 20, 20, 0.0, 0.7),    # 같은 위치의 차 -> 유지 (다른 클래스)
        (10, 10, 5, 5, 0.6, 0.0),      # 멀리 있는 다른 사람 -> 유지
    )
    dets = decode(out, NAMES, 0.25, 0.45, 1, 0, 0, 100, 100)
    assert sorted((d.cls, round(d.conf, 1)) for d in dets) == [("car", 0.7), ("person", 0.6), ("person", 0.9)]


def test_nms_basic():
    boxes = np.array([[0, 0, 10, 10], [1, 1, 11, 11], [50, 50, 60, 60]], np.float32)
    assert nms(boxes, np.array([0.9, 0.8, 0.7]), 0.5) == [0, 2]


def test_boxes_clipped_to_image():
    (d,) = decode(raw((5, 5, 40, 40, 0.9, 0)), NAMES, 0.25, 0.45, 1, 0, 0, 100, 100)
    assert min(d.bbox) >= 0.0 and max(d.bbox) <= 1.0


def test_names_from_ultralytics_metadata():
    assert names_from_metadata({"names": "{0: 'person', 1: 'traffic light'}"}) == ["person", "traffic_light"]
    assert names_from_metadata({}) is None
    assert len(COCO80) == 80


WEIGHTS = Path("models/yolo11n_320.onnx")


@pytest.mark.skipif(not WEIGHTS.exists(), reason=f"{WEIGHTS} not downloaded")
def test_real_model_loads_and_runs():
    from psafe.node.detectors.yolo_onnx import YoloOnnxDetector
    det = YoloOnnxDetector(str(WEIGHTS))
    det.load()
    det.warmup()
    assert det.input_size == 320 and det.names[0] == "person"
    img = np.full((480, 640, 3), 114, np.uint8)
    d = det.predict(FramePacket(0, 0.0, "t", img))
    assert d.objects == () or all(0 <= v <= 1 for o in d.objects for v in o.bbox)
    assert d.infer_ms > 0


# ---- 직사각형 입력 (예: 팀 모델 yolo26n 256x640) ----------------------------

RECT_WEIGHTS = Path("yoloModels/yolo26n_640_v1_person_256x640.onnx")


def test_input_hw_accepts_int_and_height_width():
    assert input_hw(320) == (320, 320)
    assert input_hw([256, 640]) == (256, 640)       # [높이, 너비]: ultralytics imgsz·ONNX [1,3,H,W]와 같은 순서
    assert input_hw((256, 640)) == (256, 640)
    with pytest.raises(ValueError):
        input_hw([256, 640, 3])


def test_letterbox_rect_from_4_3_camera():
    # 카메라 1280x960 -> 256x640: 높이가 먼저 닿음, 배율 256/960, 좌우 여백
    img = np.zeros((960, 1280, 3), np.uint8)
    out, scale, px, py = letterbox(img, (256, 640))
    assert out.shape == (256, 640, 3)
    assert scale == pytest.approx(256 / 960) and py == 0
    assert px == (640 - round(1280 * 256 / 960)) // 2


def test_letterbox_rect_from_wide_crop():
    # 데이터셋과 같은 창문 크롭 1280x528 -> 256x640: 배율 256/528, 좌우 여백이 작다
    img = np.zeros((528, 1280, 3), np.uint8)
    out, scale, px, py = letterbox(img, (256, 640))
    assert out.shape == (256, 640, 3)
    assert scale == pytest.approx(256 / 528) and py == 0 and 0 < px < 20


def test_letterbox_square_unchanged_when_given_as_pair():
    img = np.zeros((480, 640, 3), np.uint8)
    a = letterbox(img, 320)
    b = letterbox(img, (320, 320))
    assert a[0].shape == b[0].shape and a[1:] == b[1:]


def test_decode_undoes_rect_letterbox():
    # 1280x960 이미지 -> (256, 640): 배율 s = 256/960, 좌우 여백 px. 원본 기준 사람 (400..800, 300..900)
    img = np.zeros((960, 1280, 3), np.uint8)
    _, s, px, py = letterbox(img, (256, 640))
    x1, y1, x2, y2 = 400 * s + px, 300 * s + py, 800 * s + px, 900 * s + py
    out = raw(((x1 + x2) / 2, (y1 + y2) / 2, x2 - x1, y2 - y1, 0.9, 0.05))
    (d,) = decode(out, NAMES, 0.25, 0.45, s, px, py, 1280, 960)
    assert d.bbox == pytest.approx((400 / 1280, 300 / 960, 800 / 1280, 900 / 960), abs=1e-3)


@pytest.mark.skipif(not RECT_WEIGHTS.exists(), reason=f"{RECT_WEIGHTS} not found (run from repo root)")
def test_real_rect_model_loads_and_runs():
    pytest.importorskip("onnxruntime")
    from psafe.node.detectors.yolo_onnx import YoloOnnxDetector
    det = YoloOnnxDetector(str(RECT_WEIGHTS))
    det.load()
    det.warmup()
    assert det.input_size == (256, 640) and det.names == ["person"]
    d = det.predict(FramePacket(0, 0.0, "t", np.full((960, 1280, 3), 114, np.uint8)))
    assert d.infer_ms > 0 and all(0 <= v <= 1 for o in d.objects for v in o.bbox)
    with pytest.raises(ValueError, match="height, width"):
        YoloOnnxDetector(str(RECT_WEIGHTS), input_size=320).load()   # 설정과 모델이 다르면 시작 전에 거부


# ---- end2end 출력 (1, K, 6): YOLO26 기본 export와 그것을 양자화한 INT8 (2026-12-09) ----

def e2e(*rows):
    """(x1, y1, x2, y2, score, class) 줄들 -> (1, K, 6). 남는 자리는 점수 0으로 채운다 (모델은 K=300)."""
    pad = [(0, 0, 0, 0, 0.0, 0)] * 3
    return np.array(list(rows) + pad, np.float32)[None]


def test_decode_end2end_undoes_rect_letterbox():
    img = np.zeros((384, 1280, 3), np.uint8)                       # 창문 띠 1280x384 -> 640x192, 여백 없음
    _, s, px, py = letterbox(img, (192, 640))
    out = e2e((400 * s + px, 100 * s + py, 800 * s + px, 300 * s + py, 0.9, 0))
    (d,) = decode_end2end(out, ["person"], 0.25, 0.45, s, px, py, 1280, 384)
    assert d.cls == "person" and d.conf == pytest.approx(0.9)
    assert d.bbox == pytest.approx((400 / 1280, 100 / 384, 800 / 1280, 300 / 384), abs=1e-3)


def test_decode_end2end_filters_low_conf_and_maps_class_index():
    out = e2e((10, 10, 50, 50, 0.1, 0), (100, 10, 150, 50, 0.8, 1))
    (d,) = decode_end2end(out, NAMES, 0.25, 0.45, 1.0, 0, 0, 640, 192)
    assert d.cls == "car"
    assert decode_end2end(e2e((10, 10, 50, 50, 0.1, 0)), NAMES, 0.25, 0.45, 1.0, 0, 0, 640, 192) == []


def test_decode_end2end_still_merges_duplicates():
    out = e2e((10, 10, 110, 110, 0.9, 0), (12, 12, 112, 112, 0.6, 0))
    assert len(decode_end2end(out, ["person"], 0.25, 0.45, 1.0, 0, 0, 640, 192)) == 1


def test_is_end2end_does_not_confuse_two_class_raw_output():
    assert is_end2end([1, 300, 6], {"end2end": "True"}, 1)
    assert is_end2end([1, 300, 6], {}, 1)                          # 메타데이터가 없어도 모양으로
    assert not is_end2end([1, 6, 2520], {}, 2)                     # 클래스 2개 원시 출력
    assert not is_end2end([1, 5, 2520], {"end2end": "False"}, 1)
    assert not is_end2end([1, 84, 2520], {}, 80)


TEAM_INT8 = Path("yoloModels/best_int8_percentile_192x640.onnx")


@pytest.mark.skipif(not TEAM_INT8.exists(), reason=f"{TEAM_INT8} not found (run from repo root)")
def test_team_int8_end2end_model_loads_and_runs():
    pytest.importorskip("onnxruntime")
    from psafe.node.detectors.yolo_onnx import YoloOnnxDetector
    det = YoloOnnxDetector(str(TEAM_INT8), classes=["person"])
    det.load()
    det.warmup()
    assert det._end2end and det.input_size == (192, 640) and det.names == ["person"]
    d = det.predict(FramePacket(0, 0.0, "t", np.full((384, 1280, 3), 114, np.uint8)))
    assert d.infer_ms > 0 and all(0 <= v <= 1 for o in d.objects for v in o.bbox)
