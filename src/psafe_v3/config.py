"""psafe_v3 설정 (config/v3/entry.yaml). C의 hub 설정(config/field/hub_c.yaml)과 함께 쓴다."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from psafe_v3.entry import EntryConfig


@dataclass
class V3Config:
    entry: EntryConfig = field(default_factory=EntryConfig)
    input_bind: tuple[str, int] = ("0.0.0.0", 8090)     # 문·창문 주입 HTTP (상태 서버 8080과 다른 포트)


def parse_v3_config(data: dict[str, Any] | None) -> V3Config:
    data = data or {}
    unknown = set(data) - {"entry", "inputs"}
    if unknown:
        raise ValueError(f"v3 config: unknown section(s) {sorted(unknown)}")
    e = data.get("entry") or {}
    known = set(EntryConfig.__dataclass_fields__)
    bad = set(e) - known
    if bad:
        raise ValueError(f"entry: unknown key(s) {sorted(bad)}")
    bind = (data.get("inputs") or {}).get("bind", "0.0.0.0:8090")
    host, _, port = str(bind).rpartition(":")
    if not host or not port.isdigit() or not 0 <= int(port) <= 65535:
        raise ValueError(f"inputs.bind: must be host:port, got {bind!r}")
    return V3Config(EntryConfig(**e), (host, int(port)))


def load_v3_config(path: str | Path) -> V3Config:
    return parse_v3_config(yaml.safe_load(Path(path).read_text(encoding="utf-8")))
