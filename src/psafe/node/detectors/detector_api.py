from abc import ABC, abstractmethod

from psafe.common.packets import FrameDetections, FramePacket
from psafe.common.registry import Registry


class Detector(ABC):
    """모델 추상화 (DESIGN.md §5.2).

    predict()는 모델별 처리 전체를 맡는다: 전처리 -> 추론 -> 후처리
    (NMS, bbox 정규화, 클래스 이름을 "person" 같은 내부 표준으로 변환).
    FSM은 어떤 모델이 돌았는지 알지 못한다.
    """

    name: str = "base"

    def load(self) -> None: ...

    def warmup(self) -> None: ...

    def reset(self) -> None:
        """새 회차가 시작될 때 (노드가 깨어날 때) 부른다. 회차마다 상태를 갖는 검출기만 쓴다 (window_band)."""

    @abstractmethod
    def predict(self, pkt: FramePacket) -> FrameDetections: ...

    def close(self) -> None: ...


DETECTORS: Registry[Detector] = Registry("model")
