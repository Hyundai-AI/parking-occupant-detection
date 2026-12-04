"""C 확장 지점 (기본 없음). 핵심 판정 흐름을 바꾸지 않고 기능 모듈(예: psafe_v3 진입 확인)을 꽂는다.

Hub.extension이 None이면(기본) Hub.tick은 예전과 같다. 확장은 attach()에서 필요한 훅을 직접 건다:
    hub.wizard.pass_gate             통과 전 확인 (hub/wizard.py)
    hub.exit_counter.since_override  하차 센 구간 시작 시각 (hub/exit_count.py)

Hub.tick 안에서의 호출 순서 (매 하트비트):
    latest 수집 -> aggregator -> on_tick(hub, latest, now) -> 버튼 처리·위저드 -> 사진·하차 인원
    -> wake(now)이면 노드를 깨움 -> decorate(verdict, now) -> 출력·Control
"""

from collections.abc import Mapping
from typing import Protocol

from psafe.common.messages import Report
from psafe.common.peer import Received
from psafe.common.verdict import Verdict


class HubExtension(Protocol):
    def on_tick(self, hub, latest: Mapping[str, Received[Report] | None], now: float) -> None:
        """위저드보다 먼저: 입력(문·창문 등)을 읽고 자기 상태를 진행한다."""

    def wake(self, now: float) -> bool:
        """위저드가 대기(노드 휴면)여도 노드를 깨워야 하면 True."""

    def decorate(self, verdict: Verdict, now: float) -> Verdict:
        """출력 직전: 표시용 정보(위저드 정보의 선택 필드)를 붙인다. 판정 종류(kind)는 바꾸지 않는다."""
