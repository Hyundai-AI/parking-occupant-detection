"""bench_yolo 순수 함수 검증: 파일명 파싱(정사각·직사각·튜플), 박스 매칭, 집계, 데이터셋 로드."""

from pathlib import Path

import numpy as np
import pytest

from psafe.tools.bench_yolo import (
    discover_models,
    input_size_from_name,
    load_dataset,
    make_row,
    match_boxes,
    parameter_count,
    ratio,
    resolution_label,
)


@pytest.mark.parametrize("name, expected", [
    ("yolo26n_640_v1_person_320.onnx", (320, 320)),
    ("yolo26n_640_v1_person_256x640.onnx", (256, 640)),
    ("yolov8n_(160, 512).onnx", (160, 512)),
])
def test_input_size_from_name_supports_square_hxw_and_tuple(name, expected):
    assert input_size_from_name(Path(name)) == expected


@pytest.mark.parametrize("bad", ["model.onnx", "model_0.onnx", "model_0x640.onnx", "model_abc.onnx"])
def test_input_size_from_name_rejects_invalid(bad):
    with pytest.raises(ValueError):
        input_size_from_name(Path(bad))


def test_discover_models_handles_committed_yolo_models():
    model_dir = Path("yoloModels")
    if not model_dir.is_dir():
        pytest.skip("yoloModels not present")
    found = discover_models(model_dir)
    sizes = {p.name: hw for _, hw, p in found}
    assert sizes.get("yolo26n_640_v1_person_256x640.onnx") == (256, 640)
    assert sizes.get("yolo26n_640_v1_person_320.onnx") == (320, 320)


def test_resolution_label_and_parameter_count():
    assert resolution_label((256, 640)) == "640x256"
    assert parameter_count("yolo26n_640_v1_person_320") == 2408932
    assert parameter_count("unknown_320") == ""


def test_match_boxes_one_to_one_and_empty():
    preds = np.array([[0, 0, 10, 10], [1, 1, 10, 10], [50, 50, 60, 60]], dtype=np.float32)
    targets = np.array([[0, 0, 10, 10], [80, 80, 90, 90]], dtype=np.float32)
    assert match_boxes(preds, targets, match_iou=0.5) == (1, 2, 1)
    assert match_boxes(preds, np.empty((0, 4), dtype=np.float32)) == (0, 3, 0)
    assert match_boxes(np.empty((0, 4), dtype=np.float32), targets) == (0, 0, 2)


def test_make_row_and_ratio_handle_empty_and_missing_temp():
    assert ratio(1, 0) == ""
    assert ratio(1, 4) == 0.25
    row = make_row(1, [], None)
    assert row["frames"] == 0 and row["inference_fps"] == "" and row["temperature_C"] == ""
    row2 = make_row(2, [(10.0, 20.0, 1), (30.0, 40.0, 2)], 55.25)
    assert row2["frames"] == 2 and row2["inference_fps"] == 50.0 and row2["temperature_C"] == 55.25


def test_load_dataset_reads_positive_and_empty_negative(tmp_path):
    img_dir = tmp_path / "images" / "test"
    lbl_dir = tmp_path / "labels" / "test"
    img_dir.mkdir(parents=True)
    lbl_dir.mkdir(parents=True)
    (img_dir / "a.jpg").write_bytes(b"")
    (img_dir / "b.jpg").write_bytes(b"")
    (lbl_dir / "a.txt").write_text("0 0.5 0.5 0.2 0.4\n1 0.1 0.1 0.1 0.1\n", encoding="utf-8")
    (lbl_dir / "b.txt").write_text("", encoding="utf-8")

    ds = load_dataset(tmp_path, split="test", person_class_id=0)
    assert len(ds) == 2
    assert ds[0][1].shape == (1, 4)
    assert ds[1][1].shape == (0, 4)
