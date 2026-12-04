"""조명 제어 (ESP32). C가 위저드 단계에 맞춰 조명을 켜고 끈다 (hub/wizard.py LIGHT_ON).

    ANALYZING · WARNING · Q1 · WARN_UNKNOWN · ALERT  -> 켬 (분석과 곧 이어질 재분석)
    STANDBY · WELCOME · SAFE · INBOUND · MANAGER      -> 끔

Hub는 값이 바뀔 때만 set()을 부른다 (C가 시작할 때 한 번 끔). 같은 값을 여러 번 보내도 괜찮게 구현할 것.

TODO(ESP32 HTTP, 구현 예정): 주소·경로·본문·응답 규격이 정해지면 HttpLight를 만든다.
  - Hub의 하트비트(200 ms)를 막지 않도록 별도 스레드로 보내고, 응답 대기는 짧게 둔다.
  - 실패해도 위저드 흐름은 그대로 간다 (지금은 조명 실패를 판정에 쓰지 않는다).
"""

from typing import Protocol


class LightControl(Protocol):
    def set(self, on: bool) -> None: ...


class NoLight:
    """조명 장치 없음 (기본). ESP32 HTTP가 구현되기 전까지 아무것도 하지 않는다."""

    def set(self, on: bool) -> None:
        pass
