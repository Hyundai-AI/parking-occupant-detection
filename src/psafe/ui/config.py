"""출력 Pi(D) 설정 스키마 (psafe.ui.config).

공용 빌더(build_dataclass)를 사용해 node·hub 설정과 동일한 검증 규칙을 적용한다.
"""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from psafe.common.config import ComponentConfig, ConfigError, build_dataclass, read_yaml


@dataclass
class OutputClientConfig:
    server: str                       # C 상태 서버 주소 http://<C>:8080
    stale_ms: float = 1000.0          # 이보다 오래 메시지가 없으면 빨간 표시
    heartbeat_ms: float = 200.0       # sink에 넘기는 주기 (ESP32 워치독 500 ms보다 짧게)
    reconnect_s: float = 1.0
    metrics_interval_s: float = 5.0


@dataclass
class OutputAppConfig:
    output_client: OutputClientConfig
    sinks: list[ComponentConfig] = field(default_factory=list)

    @property
    def client(self) -> OutputClientConfig:
        """기존 코드·테스트 호환 별칭 (cfg.client == cfg.output_client)."""
        return self.output_client


def parse_output_config(data: dict[str, Any]) -> OutputAppConfig:
    cfg = build_dataclass(OutputAppConfig, data, "config")
    client = cfg.output_client
    u = urlsplit(client.server)
    if u.scheme not in ("http", "https") or not u.hostname:
        raise ConfigError(f"config.output_client.server: expected http://host:port, got {client.server!r}")
    for k in ("stale_ms", "heartbeat_ms", "reconnect_s", "metrics_interval_s"):
        if getattr(client, k) <= 0:
            raise ConfigError(f"config.output_client.{k}: must be > 0")
    if client.heartbeat_ms >= 500:
        raise ConfigError("config.output_client.heartbeat_ms: must be < 500 (ESP32 watchdog)")
    return cfg


def load_output_config(path: str | Path) -> OutputAppConfig:
    return parse_output_config(read_yaml(path))
