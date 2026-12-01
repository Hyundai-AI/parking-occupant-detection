"""공용 설정 엔진 (5대 Pi 공통, docs/ARCHITECTURE.md §7.2).

역할별 설정 스키마는 각 계층에 둔다:
    * 카메라 Pi (A·B·RGB): psafe.node.config
    * 판정 Pi (C):         psafe.hub.config
    * 출력 Pi (D):         psafe.ui.config

이 파일은 모든 역할이 공유하는 최소 도구만 둔다:
    * ComponentConfig     교체 가능한 부품(source / model / outputs / sinks)의 name + options
    * build_dataclass()   YAML dict -> dataclass 변환 (알 수 없는 키는 즉시 ConfigError)
    * parse_address()     "host:port" 검증
    * validate_node_name() 노드 이름 형식 검증
    * read_yaml() / is_hub_config() / is_output_config()
"""

import ipaddress
from dataclasses import dataclass, field, fields, is_dataclass
from pathlib import Path
from types import UnionType
from typing import Any, get_args, get_type_hints

import yaml


@dataclass
class ComponentConfig:
    name: str
    options: dict[str, Any] = field(default_factory=dict)


class ConfigError(ValueError):
    pass


def build_dataclass(cls: type, data: Any, path: str) -> Any:
    """YAML 매핑을 dataclass로 변환한다. 오타·알 수 없는 키는 조용히 무시하지 않고 ConfigError를 낸다."""
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: expected a mapping, got {type(data).__name__}")
    hints = get_type_hints(cls)
    known = {f.name for f in fields(cls)}
    unknown = set(data) - known
    if unknown:
        raise ConfigError(f"{path}: unknown keys {sorted(unknown)} (allowed: {sorted(known)})")
    kwargs = {}
    for name, value in data.items():
        hint = hints[name]
        if isinstance(hint, UnionType):           # 예: LinkConfig | None
            if value is None:
                kwargs[name] = None
                continue
            hint = next((a for a in get_args(hint) if is_dataclass(a)), hint)
        if is_dataclass(hint):
            kwargs[name] = build_dataclass(hint, value, f"{path}.{name}")
        elif getattr(hint, "__origin__", None) is list and is_dataclass(hint.__args__[0]):
            if not isinstance(value, list):
                raise ConfigError(f"{path}.{name}: expected a list")
            kwargs[name] = [build_dataclass(hint.__args__[0], v, f"{path}.{name}[{i}]") for i, v in enumerate(value)]
        else:
            kwargs[name] = value
    try:
        return cls(**kwargs)
    except TypeError as e:  # 필수 필드 누락
        raise ConfigError(f"{path}: {e}") from None


def parse_address(text: str) -> tuple[str, int]:
    """"호스트:포트" -> (호스트, 포트). 실제 UDP에 쓸 주소는 require_ip()로 한 번 더 검사한다
    (테스트의 가짜 네트워크는 "c:5005" 같은 이름 주소를 쓴다)."""
    host, sep, port = str(text).rpartition(":")
    if not sep or not host or not port.isdigit() or not 0 <= int(port) <= 65535:
        raise ConfigError(f"address must be 'host:port', got {text!r}")
    return host, int(port)


def require_ip(addr: tuple[str, int], what: str) -> tuple[str, int]:
    """실제 UDP 주소는 IP(또는 localhost)만 받는다.

    UDP sendto()는 호스트 이름을 보낼 때마다 다시 조회한다 (200 ms 하트비트마다 DNS·mDNS).
    조회가 늦거나 실패하면 보고가 밀려 timeout처럼 보이므로, 이름은 시작할 때 거부한다."""
    host, port = addr
    if host != "localhost":
        try:
            ipaddress.ip_address(host)
        except ValueError:
            raise ConfigError(f"{what}: must be an IP address (e.g. 192.168.0.10:{port}), got {host!r}; "
                              "fill in the real IP from docs/HW_BRINGUP.md §1-5") from None
    return addr


def validate_node_name(value: Any, path: str) -> None:
    if not isinstance(value, str) or not 1 <= len(value) <= 64 or not value.isascii() or not value.isprintable():
        raise ConfigError(f"{path}: must be 1..64 printable ASCII chars, got {value!r}")


def read_yaml(path: str | Path) -> dict[str, Any]:
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def is_hub_config(data: dict[str, Any]) -> bool:
    """설정 파일에 `hub:` 절이 있으면 C(허브)로 실행한다."""
    return isinstance(data, dict) and "hub" in data


def is_output_config(data: dict[str, Any]) -> bool:
    """설정 파일에 `output_client:` 절이 있으면 출력 Pi(D)로 실행한다."""
    return isinstance(data, dict) and "output_client" in data
