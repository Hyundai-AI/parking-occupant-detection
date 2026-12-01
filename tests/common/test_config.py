import pytest

from psafe.common.config import ConfigError
from psafe.node.config import parse_config

# 설정 파일(config/*.yaml)을 읽는 검사는 설정 파일과 함께 node 단계에서 추가한다.
MIN = {"source": {"name": "dummy"}, "model": {"name": "dummy"}}


def test_defaults_fill_missing_sections():
    cfg = parse_config(MIN)
    assert cfg.runner.mode == "sync"
    assert cfg.fsm.clear_min_frames == 10


def test_typo_is_an_error():
    with pytest.raises(ConfigError, match="clear_tme_s"):
        parse_config({**MIN, "fsm": {"clear_tme_s": 1.0}})


def test_missing_required_section():
    with pytest.raises(ConfigError):
        parse_config({"source": {"name": "dummy"}})


def test_bad_runner_mode():
    with pytest.raises(ConfigError, match="mode"):
        parse_config({**MIN, "runner": {"mode": "async"}})


def test_require_ip_accepts_ip_and_localhost_rejects_names():
    from psafe.common.config import require_ip
    assert require_ip(("192.168.0.10", 5005), "x") == ("192.168.0.10", 5005)
    assert require_ip(("0.0.0.0", 5006), "x") == ("0.0.0.0", 5006)
    assert require_ip(("localhost", 5005), "x") == ("localhost", 5005)
    for host in ("pi-c.local", "C_IP", "c"):
        with pytest.raises(ConfigError, match="link.hub: must be an IP"):
            require_ip((host, 5005), "link.hub")


def test_node_with_real_udp_rejects_hostname_hub():
    # sendto()가 하트비트마다 이름을 다시 조회하지 않도록 시작할 때 거부한다 (가짜 네트워크는 이름 주소 허용)
    from psafe.node.app import build
    cfg = parse_config({**MIN, "link": {"node": "A", "hub": "pi-c.local:5005", "bind": "127.0.0.1:0"}})
    with pytest.raises(ConfigError, match="link.hub"):
        build(cfg)
