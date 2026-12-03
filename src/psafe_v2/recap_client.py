"""카메라 노드에서 현재 하차 장면 요약 회차를 읽고 인원과 사진을 올린다."""

import json
import logging
import queue
import threading
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable
from itertools import islice
from urllib.parse import quote

from psafe.node.link import NodeLink

log = logging.getLogger("psafe_v2.recap")
QUEUE_SIZE = 8                     # 대기할 수 있는 분석 결과 수
SessionKey = tuple[str, int]
Post = Callable[[str, bytes, str, float], int]


def hub_session(link: NodeLink, now: float) -> SessionKey | None:
    """C의 최신 Control에서 세션 키를 읽는다. 무응답이거나 휴면이면 None이다.
    핵심 코드에 Control.session이 아직 없으면(README의 핵심 수정 전) 늘 None이다."""
    # NodeLink의 수신 락 아래에서 세션에 필요한 메시지만 읽는다.
    with link._lock:
        latest = link._tracker.latest(link.hub_node, now)
        session = None if latest is None else getattr(latest.msg, "session", None)
        if session is None:
            return None
        return latest.msg.boot, session


def _http_post(url: str, body: bytes, content_type: str, timeout_s: float) -> int:
    req = urllib.request.Request(url, data=body, method="POST", headers={"Content-Type": content_type})
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:    # noqa: S310 (설정의 HTTP 주소)
            return resp.status
    except urllib.error.HTTPError as e:
        e.close()
        return e.code


class RecapUploader:
    """사진으로 인코딩된 분석 결과를 큐에 넣는다. HTTP는 별도 스레드에서만 실행한다."""

    def __init__(self, link: NodeLink, url: str, *, max_photos_per_node: int = 4,
                 max_photo_bytes: int = 256 * 1024, timeout_s: float = 2.0, post: Post = _http_post):
        self.link = link
        self.url = url.rstrip("/")
        self.max_photos_per_node = max_photos_per_node
        self.max_photo_bytes = max_photo_bytes
        self.timeout_s = timeout_s
        self._post = post
        self._q: queue.Queue[tuple[SessionKey, int, tuple[bytes, ...]] | None] = queue.Queue(maxsize=QUEUE_SIZE)
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self.counts = {"queued": 0, "dropped": 0, "stale": 0, "sent": 0, "rejected": 0, "failed": 0}

    def submit(self, session_key: SessionKey, count: int, jpegs: Iterable[bytes]) -> bool:
        """결과를 대기열에 넣는다. 큐가 가득 차면 새 결과를 버린다."""
        if type(count) is not int or not 0 <= count <= 99:
            raise ValueError("count must be an int in [0, 99]")
        photos = tuple(jpeg for jpeg in islice(jpegs, self.max_photos_per_node)
                       if isinstance(jpeg, bytes) and 0 < len(jpeg) <= self.max_photo_bytes)
        with self._lock:
            if self._stop.is_set():
                return False
            try:
                self._q.put_nowait((session_key, count, photos))
            except queue.Full:
                self.counts["dropped"] += 1
                return False
            self.counts["queued"] += 1
            return True

    def open(self) -> None:
        with self._lock:
            if self._thread is None and not self._stop.is_set():
                self._thread = threading.Thread(target=self._loop, name="recap-upload", daemon=True)
                self._thread.start()

    def close(self) -> None:
        """아직 시작하지 않은 업로드는 버리고 종료한다."""
        with self._lock:
            if self._stop.is_set():
                return
            self._stop.set()
            while True:
                try:
                    self._q.get_nowait()
                    self.counts["dropped"] += 1
                except queue.Empty:
                    break
            self._q.put_nowait(None)
        if self._thread is not None:
            self._thread.join(self.timeout_s + 1.0)

    def _loop(self) -> None:
        while (item := self._q.get()) is not None:
            self._upload(*item)

    def _upload(self, session_key: SessionKey, count: int, photos: tuple[bytes, ...]) -> None:
        boot, session = session_key
        path = f"{self.url}/{quote(boot, safe='')}/{session}/{quote(self.link.node, safe='')}"
        requests = [(path, json.dumps({"count": count}).encode(), "application/json")]
        requests.extend((f"{path}/{i}", jpeg, "image/jpeg") for i, jpeg in enumerate(photos))
        for url, data, content_type in requests:
            if self._stop.is_set():
                return
            if hub_session(self.link, self.link.clock.now()) != session_key:
                self.counts["stale"] += 1
                return
            try:
                status = self._post(url, data, content_type, self.timeout_s)
            except (OSError, ValueError) as e:
                self.counts["failed"] += 1
                log.warning("recap upload failed: %s", e)
                continue
            if status == 200:
                self.counts["sent"] += 1
            else:
                self.counts["rejected"] += 1
                if status == 409:
                    return                       # 허브의 세션이 먼저 바뀌었다
