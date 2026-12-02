"""탐지 근거 사진, C 쪽 (DEC-013, SCENARIOS E12·E14). 메모리 전용 보관함.

    노드 ──POST /api/evidence/<confirm_id>/<node>/<i>──► EvidenceStore.put ──► (화면) GET 같은 주소

* 지금 화면에 보여 줄 검사 번호(active) 하나의 사진만 받는다. WizardFSM.evidence_id가 정한다:
  DETECTING 동안은 진행 중인 검사, WARN_OCCUPIED·CALL_ADMIN·ADMIN_WAIT에서는 그 결과를 낸 검사(사람 감지일 때만), 그 밖은 None.
* active가 바뀌면 (새 검사 시작, Q1 복귀, 통과) 이전 사진을 모두 지운다 (E14). 파일로 저장하지 않는다.
* 판정에는 쓰지 않는다. 사진이 없어도 화면은 카메라 이름만으로 빨강을 보여 준다 (E12).
스레드: put·get은 HTTP 스레드, set_active·listing은 heartbeat 스레드. 락 하나로 보호한다.
"""

import threading
from collections.abc import Iterable

MAX_PER_NODE = 3                     # node/config.py EvidenceConfig.max_crops 상한과 같다
MAX_PHOTO_BYTES = 256 * 1024         # 320 px JPEG는 보통 10~30 KB
_JPEG_MAGIC = b"\xff\xd8\xff"


class EvidenceStore:
    def __init__(self, nodes: Iterable[str]):
        self.nodes = frozenset(nodes)
        self._lock = threading.Lock()
        self._active: int | None = None
        self._photos: dict[tuple[str, int], bytes] = {}      # (node, index) -> JPEG
        self.counts = {"ok": 0, "unknown_node": 0, "stale": 0, "bad_index": 0, "too_large": 0, "not_jpeg": 0}

    def set_active(self, confirm_id: int | None) -> None:
        with self._lock:
            if confirm_id != self._active:
                self._active = confirm_id
                self._photos.clear()

    def put(self, confirm_id: int, node: str, index: int, data: bytes) -> str:
        """사진 1장. 결과: ok | unknown_node | stale | bad_index | too_large | not_jpeg."""
        if node not in self.nodes:
            r = "unknown_node"
        elif not 0 <= index < MAX_PER_NODE:
            r = "bad_index"
        elif len(data) > MAX_PHOTO_BYTES:
            r = "too_large"
        elif not data.startswith(_JPEG_MAGIC):
            r = "not_jpeg"
        else:
            r = "ok"
        with self._lock:
            if r == "ok" and (self._active is None or confirm_id != self._active):
                r = "stale"                                 # 이미 다음 검사로 넘어갔거나 검사 중이 아님
            if r == "ok":
                self._photos[(node, index)] = data
            self.counts[r] += 1
        return r

    def get(self, confirm_id: int, node: str, index: int) -> bytes | None:
        with self._lock:
            if self._active is None or confirm_id != self._active:
                return None
            return self._photos.get((node, index))

    def listing(self) -> tuple[int | None, tuple[str, ...]]:
        """(active, ("A/0", "A/1", ...)) 노드·번호 순."""
        with self._lock:
            return self._active, tuple(f"{n}/{i}" for n, i in sorted(self._photos))
