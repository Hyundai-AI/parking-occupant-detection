"""실기 설정 (config/field/): C 192.168.20.42 허브 + 실제 UDP로 보고하는 노드."""

from pathlib import Path

from psafe.common.config import is_hub_config, parse_config, parse_hub_config, read_yaml
import yaml

FIELD = Path("config/field")
C_IP = "192.168.20.42"


PLAN = {"A": "192.168.20.22:5006", "B": "192.168.20.10:5007", "RGB": "192.168.20.30:5008"}


def test_field_hub_uses_ip_plan_and_listens_on_all_interfaces():
    data = read_yaml(str(FIELD / "hub_c.yaml"))
    assert is_hub_config(data)
    cfg = parse_hub_config(data)
    assert cfg.hub.bind == "0.0.0.0:5005"
    assert {n.name: n.address for n in cfg.hub.nodes} == PLAN
    assert cfg.hub.cycle is not None and cfg.hub.cycle.enabled
    server = next(o for o in cfg.outputs if o.name == "state_server")
    assert server.options["bind"] == "0.0.0.0:8080"


def test_field_hub_decision_values_match_cycle_config():
    """주소만 다르고 판정 값은 config/hub_c_cycle.yaml과 같아야 한다."""
    field = yaml.safe_load((FIELD / "hub_c.yaml").read_text(encoding="utf-8"))
    base = yaml.safe_load(Path("config/hub_c_cycle.yaml").read_text(encoding="utf-8"))
    for d in (field, base):
        d["hub"].pop("bind"); d["hub"].pop("nodes")
        next(o for o in d["outputs"] if o["name"] == "state_server")["options"].pop("bind")
    assert field == base


def test_dummy_nodes_report_to_pi_c():
    for name, port in (("a", 5006), ("b", 5007), ("rgb", 5008)):
        cfg = parse_config(read_yaml(str(FIELD / f"node_{name}_dummy.yaml")))
        assert cfg.link.hub == f"{C_IP}:5005"
        assert cfg.link.bind == f"0.0.0.0:{port}"
        assert cfg.link.node == name.upper()


def test_installer_override_pattern_matches_every_node_line():
    """install_autostart.sh hub B=<IP> 가 쓰는 sed 패턴이 각 노드 줄과 맞아야 한다."""
    import re
    text = (FIELD / "hub_c.yaml").read_text(encoding="utf-8")
    for name in PLAN:
        assert len(re.findall(rf'name: {name}, address: "[^"]*"', text)) == 1
