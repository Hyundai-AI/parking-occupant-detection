"""하차 장면 요약 보관함. 현재 (C boot, session)의 인원과 사진만 메모리에 둔다.
현장 미사용 (2026-12-07 RGB Pi 제외 이후): 보드 간 보고 형식과 묶여 있어 12/10 뒤에 정리한다 (docs/ARCHITECTURE.md §6.1).

HTTP 스레드의 읽기·쓰기와 heartbeat의 세션 전환·스냅샷을 같은 락으로 보호한다.
"""

import threading
from collections.abc import Iterable
from urllib.parse import quote

from psafe.hub.config import RecapConfig

SessionKey = tuple[str, int]
_JPEG_MAGIC = b"\xff\xd8\xff"             # 탐지 근거 사진과 같은 형식 검사


class RecapStore:
    def __init__(self, nodes: Iterable[str], cfg: RecapConfig):
        self.nodes = frozenset(nodes)
        self.max_photos_per_node = cfg.max_photos_per_node
        self.max_photo_bytes = cfg.max_photo_bytes
        self._lock = threading.Lock()
        self._active: SessionKey | None = None
        self._counts_by_node: dict[str, int] = {}
        self._photos: dict[tuple[str, int], bytes] = {}
        self.counts = dict.fromkeys(("ok", "unknown_node", "stale", "bad_index", "too_large", "not_jpeg", "bad_count"), 0)

    def set_active(self, key: SessionKey | None) -> None:
        with self._lock:
            if key != self._active:
                self._active = key
                self._counts_by_node.clear()
                self._photos.clear()

    def put_count(self, key: SessionKey, node: str, count: object) -> str:
        with self._lock:
            result = self._check_key(key, node)
            if result == "ok":
                if type(count) is int and 0 <= count <= 99:
                    # 한 세션에 동결이 두 번(FIRST 터치·SECOND 검사 요청) 올 수 있다. 늦은 결과가 적다고
                    # 앞서 본 인원을 지우지 않는다: 세션 안 최댓값 ("적어도 이만큼 봤다")
                    self._counts_by_node[node] = max(count, self._counts_by_node.get(node, 0))
                else:
                    result = "bad_count"
            self.counts[result] += 1
            return result

    def put_photo(self, key: SessionKey, node: str, index: int, data: bytes) -> str:
        with self._lock:
            result = self._check_photo(key, node, index, len(data))
            if result == "ok":
                if data.startswith(_JPEG_MAGIC):
                    self._photos[node, index] = data
                else:
                    result = "not_jpeg"
            self.counts[result] += 1
            return result

    def reject_large_photo(self, key: SessionKey, node: str, index: int, size: int) -> str:
        """HTTP에서 상한 초과를 헤더로 확인한 경우, 본문을 읽지 않고 거부 사유를 센다."""
        with self._lock:
            result = self._check_photo(key, node, index, size)
            self.counts[result] += 1
            return result

    def _check_key(self, key: SessionKey, node: str) -> str:
        if key != self._active:
            return "stale"
        return "ok" if node in self.nodes else "unknown_node"

    def _check_photo(self, key: SessionKey, node: str, index: int, size: int) -> str:
        result = self._check_key(key, node)
        if result != "ok":
            return result
        if type(index) is not int or not 0 <= index < self.max_photos_per_node:
            return "bad_index"
        return "too_large" if size > self.max_photo_bytes else "ok"

    def get(self, key: SessionKey, node: str, index: int) -> bytes | None:
        with self._lock:
            return self._photos.get((node, index)) if key == self._active else None

    def listing(self) -> tuple[int | None, tuple[str, ...]]:
        """측면 노드 인원의 합과 정렬된 사진 경로(공통 접두사 제외)를 돌려준다.

        합(최댓값 아님): A·B는 서로 다른 쪽 문을 본다. 양쪽으로 내리면 최댓값은 한쪽만 센다 (적게 셈 = 경고를 놓침).
        같은 사람이 양쪽에 찍히면 두 번 세지만, 그건 헛경고 쪽(안전)이다. 측면 인원은 넉넉하게 센다."""
        with self._lock:
            if self._active is None:
                return None, ()
            boot, session = self._active
            count = sum(self._counts_by_node.values()) if self._counts_by_node else None
            count = None if count is None else min(count, 99)                 # 계약 상한 (wizard.recap.count <= 99)
            photos = tuple(f"{quote(boot, safe='')}/{session}/{quote(node, safe='')}/{index}"
                           for node, index in sorted(self._photos))
            return count, photos
