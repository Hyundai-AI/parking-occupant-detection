"""RGB 하차 계수 현장 도구 (psafe.tools.exitcheck): 좌표 격자 그림 + 녹화 재생 계수."""

import json

import cv2
import numpy as np
import pytest

from psafe.common.packets import Detection, FrameDetections
from psafe.node.config import parse_config
from psafe.tools.exitcheck import draw_geometry, main, replay

CFG = {
    "source": {"name": "dummy"}, "model": {"name": "dummy"},
    "exit_tracker": {"exit_origin_roi": [[0.1, 0.2], [0.4, 0.2], [0.4, 0.9], [0.1, 0.9]],
                     "exit_axis": "x", "exit_line": 0.6, "exit_direction": 1, "exit_hysteresis": 0.05,
                     "person_conf_low": 0.25, "max_match_dist": 0.3},
}


class WalkingPerson:
    """한 사람이 차 문(x 0.2)에서 출입문 쪽(x 0.9)으로 걸어 나가는 가짜 검출기."""

    def __init__(self, frames):
        self.frames, self.k = frames, 0

    def predict(self, pkt):
        x = 0.2 + 0.7 * min(1.0, self.k / max(1, self.frames - 1))
        self.k += 1
        return FrameDetections(pkt.seq, pkt.timestamp, (Detection("person", 0.8, (x - 0.05, 0.3, x + 0.05, 0.8)),),
                               "walk", 1.0)


def _video(path, n=40, fps=20):
    w = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), fps, (160, 120))
    for i in range(n):
        w.write(np.full((120, 160, 3), i * 5 % 255, np.uint8))
    w.release()


def test_replay_counts_one_exit_and_writes_outputs(tmp_path):
    vid = tmp_path / "clip.mp4"
    _video(vid)
    cfg = parse_config(CFG)
    s = replay(cfg, str(vid), tmp_path / "out", fps=5, weights=None, detector=WalkingPerson(10))
    assert (s["exit_total"], s["enter_total"], s["net_exits"]) == (1, 0, 1)
    assert s["frames_analyzed"] == 10 and s["analysis_fps"] == 5.0          # 20 fps 영상을 4장마다 1장
    assert (tmp_path / "out" / "annotated.mp4").stat().st_size > 0
    rows = (tmp_path / "out" / "events.csv").read_text(encoding="utf-8").splitlines()
    assert rows[0] == "t,exit_total,enter_total" and rows[-1].endswith(",1,0")
    assert json.loads((tmp_path / "out" / "summary.json").read_text(encoding="utf-8"))["net_exits"] == 1


@pytest.mark.parametrize("axis", ["x", "y"])
def test_draw_geometry_keeps_size_and_marks_the_line(axis):
    cfg = parse_config({**CFG, "exit_tracker": {**CFG["exit_tracker"], "exit_axis": axis}})
    img = np.zeros((240, 320, 3), np.uint8)
    out = draw_geometry(img, cfg.exit_tracker, cfg.fsm.roi)
    assert out.shape == img.shape and out.any() and not img.any()          # 원본은 그대로
    if axis == "x":
        assert out[:, int(0.6 * 320), 2].max() == 255                      # 빨간 출구선
    else:
        assert out[int(0.6 * 240), :, 2].max() == 255


def test_cli_snapshot_from_image(tmp_path):
    import yaml
    (tmp_path / "node.yaml").write_text(yaml.safe_dump(CFG), encoding="utf-8")
    cv2.imwrite(str(tmp_path / "f.jpg"), np.zeros((120, 160, 3), np.uint8))
    assert main(["--config", str(tmp_path / "node.yaml"), "--snapshot", str(tmp_path / "g.jpg"),
                 "--image", str(tmp_path / "f.jpg")]) == 0
    assert cv2.imread(str(tmp_path / "g.jpg")).shape == (120, 160, 3)


def test_cli_requires_exit_tracker_section(tmp_path):
    import yaml
    (tmp_path / "node.yaml").write_text(yaml.safe_dump({"source": {"name": "dummy"}, "model": {"name": "dummy"}}),
                                        encoding="utf-8")
    with pytest.raises(SystemExit):
        main(["--config", str(tmp_path / "node.yaml"), "--snapshot", str(tmp_path / "g.jpg"),
              "--image", str(tmp_path / "x.jpg")])
