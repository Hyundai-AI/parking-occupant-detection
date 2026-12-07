"""python -m psafe_v2: 녹화 없이 psafe 카메라 노드를 그대로 실행한다 (2026-12-07 팀 결정: 실시간 YOLO만)."""

from pathlib import Path

import psafe_v2
from psafe_v2.__main__ import main

ROOT = Path(__file__).resolve().parents[2]


def test_runs_camera_node_without_recording():
    assert main(["--config", str(ROOT / "config" / "default.yaml"), "--mode", "sync", "--max-frames", "5", "-q"]) == 0


def test_refuses_hub_config():
    assert main(["--config", str(ROOT / "config" / "field" / "hub_c.yaml"), "-q"]) == 2


def test_recording_code_is_gone():
    pkg = Path(psafe_v2.__file__).parent
    assert sorted(p.relative_to(pkg).as_posix() for p in pkg.rglob("*.py")) == ["__init__.py", "__main__.py"]


def test_field_config_turns_side_recap_off():
    from psafe.common.config import read_yaml
    from psafe.hub.config import parse_hub_config
    hub = parse_hub_config(read_yaml(ROOT / "config" / "field" / "hub_c.yaml")).hub
    assert not hub.recap.enabled and hub.wizard.exit_nodes == ["RGB"]      # RGB 하차 인원 표시는 유지
    assert not (ROOT / "config" / "v2").exists()
