"""실기 설정(config/field/*.yaml): 스키마가 맞고, IP 자리표시자를 안 채우면 시작 전에 멈추고,
채우면 부품이 만들어지는지 (카메라·모델 파일은 열지 않는다 = load/open 전 단계)."""

from pathlib import Path

import pytest
import yaml

from psafe.common.config import ConfigError, read_yaml
from psafe.node.app import build
from psafe.node.config import parse_config

NODES = ["config/field/node_a.yaml", "config/field/node_b.yaml"]          # Pi 4대: RGB는 2026-12-07 제외


def fill_ips(data: dict) -> dict:
    text = yaml.safe_dump(data)
    for ph, ip in [("C_IP", "127.0.0.1"), ("A_IP", "127.0.0.2"), ("B_IP", "127.0.0.3")]:
        text = text.replace(ph, ip)
    return yaml.safe_load(text)


@pytest.mark.parametrize("path", NODES)
def test_field_node_config_needs_real_hub_ip(path):
    cfg = parse_config(read_yaml(path))
    assert cfg.source.name == "picamera2" and cfg.model.name == "window_band"
    assert cfg.source.options["crop"] == [0, 216, 1280, 640]          # 기본 영역 2:1 = 640x320 입력
    assert cfg.link.bind.startswith("0.0.0.0:")
    with pytest.raises(ConfigError, match="link.hub: must be an IP"):
        build(cfg)


@pytest.mark.parametrize("path", NODES)
def test_field_node_config_builds_once_ips_are_filled(path):
    c = build(parse_config(fill_ips(read_yaml(path))))
    assert c.link is not None and c.link.hub == ("127.0.0.1", 5005)
    # A·B는 하차 계수 없이 대기 중 쉰다 (프로토콜 v4)
    assert c.exit_tracker is None
    assert c.cfg.link.rest_on_standby is True


@pytest.mark.parametrize("path", NODES)
def test_field_nodes_send_evidence_to_hub_state_server(path):
    # 사진은 C의 상태 서버(hub_c.yaml state_server bind 포트)로 간다. 노드 이름이 C의 노드 목록과 같아야 받아 준다
    hub = read_yaml("config/field/hub_c.yaml")
    port = next(o["options"]["bind"] for o in hub["outputs"] if o["name"] == "state_server").rsplit(":", 1)[1]
    c = build(parse_config(fill_ips(read_yaml(path))))
    assert c.evidence is not None and c.evidence.url == f"http://127.0.0.1:{port}/api/evidence"
    assert c.evidence.node in {n["name"] for n in hub["hub"]["nodes"]}


@pytest.mark.parametrize("path", NODES)
def test_field_node_stops_when_only_evidence_url_is_left_unfilled(path):
    # link.hub만 채우고 evidence.url의 C_IP를 깜빡하면 사진만 조용히 실패한다 -> 시작 전에 멈춘다
    data = read_yaml(path)
    data["link"]["hub"] = data["link"]["hub"].replace("C_IP", "127.0.0.1")
    data = fill_ips({k: v for k, v in data.items() if k != "evidence"}) | {"evidence": data["evidence"]}
    with pytest.raises(ConfigError, match="evidence.url: must be an IP"):
        build(parse_config(data))


@pytest.mark.parametrize("path", NODES)
def test_nodes_use_team_model_in_repo(path):
    opts = read_yaml(path)["model"]["options"]
    for key in ("window_weights", "band_weights", "full_weights"):
        if key not in opts:                                           # full_weights는 fallback_y를 쓰면 없음
            continue
        assert Path(opts[key]).is_file(), (f"{opts[key]} not in repo (run tests from repo root; "
                                           "make it with scripts/model/export_window_band.py)")


@pytest.mark.parametrize("path", NODES)
def test_nodes_fall_back_to_old_fixed_band_when_no_window(path):
    # 창문을 못 찾으면 12/07 고정 띠 (원본 1280x960의 y 344~728)를 640x192 사람 모델로 본다 (2026-12-09)
    data = read_yaml(path)
    opts = data["model"]["options"]
    crop_y = data["source"]["options"]["crop"][1]
    assert "full_weights" not in opts and crop_y + opts["fallback_y"] == 344


def test_field_hub_config_needs_real_node_ips():
    from psafe.hub import build_hub
    from psafe.hub.config import parse_hub_config
    from psafe.ui import register_server_outputs
    register_server_outputs()
    data = read_yaml("config/field/hub_c.yaml")
    with pytest.raises(ConfigError, match=r"hub.nodes\[A\].address: must be an IP"):
        build_hub(parse_hub_config(data))
    hub = build_hub(parse_hub_config(fill_ips(data)))
    assert hub.peers == {"A": ("127.0.0.2", 5006), "B": ("127.0.0.3", 5007)}        # RGB 없음: 검사는 A·B만 기다린다


def test_field_hub_has_no_rgb():
    # RGB가 남아 있으면 RGB Pi가 없을 때 매 검사가 confirm_timeout_s(8초)까지 기다리고 "확인 불가: 외부 카메라"가 붙는다
    from psafe.hub.config import parse_hub_config
    data = read_yaml("config/field/hub_c.yaml")
    h = parse_hub_config(fill_ips(data)).hub
    assert [n.name for n in h.nodes] == ["A", "B"]
    assert h.wizard.exit_nodes == []
    assert not Path("config/field/node_rgb.yaml").exists()
    server = next(o for o in data["outputs"] if o["name"] == "state_server")
    assert server["options"]["exterior"] == []


@pytest.mark.parametrize("path", NODES)
def test_field_nodes_use_wizard_timing(path):
    # 현장 RTT 약 800 ms에 맞춘 잠정값. 정적 장면 FAULT 빈발 대응
    cfg = parse_config(read_yaml(path))
    assert cfg.link.node_timeout_ms == 2500 and cfg.link.confirm_frames == 10
    assert cfg.health.freeze_frames == 15
