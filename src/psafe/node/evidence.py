"""탐지 근거 사진, 카메라 Pi 쪽 (DEC-013 '탐지 근거 보고', docs/COMM_PROTOCOL.md §9.3).

검사(confirm) 답이 이 프레임에서 'occupied'가 되면, 그 프레임에서 사람으로 본 박스만 잘라 C로 보낸다.

    worker ──on_frame()──► 자르기·JPEG (몇 ms) ──큐──► 업로드 스레드 ──HTTP POST──► C /api/evidence/<id>/<node>/<i>

* 판정 경로(UDP Report)와 분리한다. 업로드가 늦거나 실패해도 판정은 바뀌지 않는다 (E12).
  큐가 차면 새 사진을 버린다: worker는 네트워크를 절대 기다리지 않는다.
* 개인정보 (E14): 화면 전체가 아니라 감지 박스 영역만 보낸다. 파일로 저장하지 않는다.
* 고르는 기준은 FSM의 사람 판단과 같다 (person, person_conf_low 이상, ROI에 닿음):
  '무엇을 보고 사람이라고 했는지'를 보여 주는 사진이어야 하기 때문이다.
* confirm_id 하나에 한 번만 보낸다. 'occupied'가 된 프레임에 고른 박스가 없으면
  (예: 이미 OCCUPIED였던 FSM 상태로 판단) 같은 confirm_id 동안 다음 프레임에서 다시 시도한다.
"""

from __future__ import annotations

import logging
import queue
import threading
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence

import cv2
import numpy as np

from psafe.common.packets import Detection, FrameDetections, FramePacket
from psafe.node.confirm import ConfirmStatus
from psafe.node.roi import Roi

log = logging.getLogger("psafe.evidence")

QUEUE_SIZE = 8                 # 업로드 대기 사진 수 (confirm_id 하나 = 최대 max_crops장)


def pick_persons(dets: FrameDetections, roi: Roi, conf_low: float, limit: int) -> list[Detection]:
    """FSM과 같은 기준으로 고른 사람 박스, 신뢰도 높은 순으로 limit개."""
    hits = [o for o in dets.objects if o.cls == "person" and o.conf >= conf_low and roi.touches(o.bbox)]
    hits.sort(key=lambda o: o.conf, reverse=True)
    return hits[:limit]


def crop(image: np.ndarray, det: Detection, pad: float, max_side: int) -> np.ndarray | None:
    """정규화 박스를 pad(박스 크기 대비 비율)만큼 넓혀 자르고, 긴 변을 max_side 이하로 줄인다."""
    h, w = image.shape[:2]
    x1, y1, x2, y2 = det.bbox
    px, py = (x2 - x1) * pad, (y2 - y1) * pad
    l, t = max(0, int((x1 - px) * w)), max(0, int((y1 - py) * h))
    r, b = min(w, int(np.ceil((x2 + px) * w))), min(h, int(np.ceil((y2 + py) * h)))
    if r - l < 2 or b - t < 2:
        return None
    out = image[t:b, l:r]
    scale = max_side / max(out.shape[:2])
    if scale < 1.0:
        out = cv2.resize(out, (max(1, int(out.shape[1] * scale)), max(1, int(out.shape[0] * scale))),
                         interpolation=cv2.INTER_AREA)
    return out


def encode_jpeg(image: np.ndarray, quality: int) -> bytes | None:
    ok, buf = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, quality])
    return buf.tobytes() if ok else None


def http_post(url: str, data: bytes, timeout_s: float) -> int:
    """JPEG 1장 POST. HTTP 상태 코드를 돌려준다 (연결 실패는 예외)."""
    req = urllib.request.Request(url, data=data, method="POST", headers={"Content-Type": "image/jpeg"})
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:   # noqa: S310 (설정의 http:// 주소만)
            resp.read()
            return resp.status
    except urllib.error.HTTPError as e:
        return e.code


class EvidenceReporter:
    """confirm 결과를 보고 사진을 만들어 업로드 큐에 넣는다. on_frame()은 worker 스레드에서만 부른다."""

    def __init__(
        self,
        node: str,
        url: str,
        roi: Roi,
        person_conf_low: float,
        max_crops: int = 3,
        max_side: int = 320,
        jpeg_quality: int = 70,
        pad: float = 0.1,
        timeout_s: float = 2.0,
        post: Callable[[str, bytes, float], int] = http_post,
    ):
        self.node = node
        self.url = url.rstrip("/")
        self.roi = roi
        self.person_conf_low = person_conf_low
        self.max_crops = max_crops
        self.max_side = max_side
        self.jpeg_quality = jpeg_quality
        self.pad = pad
        self.timeout_s = timeout_s
        self._post = post
        self._sent_for: int | None = None          # 사진을 이미 보낸 confirm_id
        self._q: queue.Queue[tuple[str, bytes] | None] = queue.Queue(maxsize=QUEUE_SIZE)
        self._thread: threading.Thread | None = None
        self.counts = {"queued": 0, "sent": 0, "rejected": 0, "failed": 0, "dropped": 0}

    # ---- worker 쪽 ---------------------------------------------------------

    def on_frame(self, pkt: FramePacket, dets: FrameDetections | None, confirm: ConfirmStatus) -> int:
        """이 프레임에서 보낼 사진을 큐에 넣는다. 넣은 장수를 돌려준다."""
        cid = confirm.confirm_id
        if cid is None or confirm.result != "occupied" or cid == self._sent_for or dets is None:
            return 0
        if dets.seq != pkt.seq:
            return 0                                # 다른 프레임의 검출 (방어)
        picked = pick_persons(dets, self.roi, self.person_conf_low, self.max_crops)
        jpgs = [j for d in picked
                if (c := crop(pkt.image, d, self.pad, self.max_side)) is not None
                and (j := encode_jpeg(c, self.jpeg_quality)) is not None]
        if not jpgs:
            return 0                                # 다음 프레임에서 다시 시도
        self._sent_for = cid
        n = 0
        for i, jpg in enumerate(jpgs):
            try:
                self._q.put_nowait((f"{self.url}/{cid}/{self.node}/{i}", jpg))
                n += 1
            except queue.Full:
                self.counts["dropped"] += 1
        self.counts["queued"] += n
        log.info("evidence: %d photo(s) for confirm %d", n, cid)
        return n

    # ---- 업로드 스레드 -----------------------------------------------------

    def open(self) -> None:
        self._thread = threading.Thread(target=self._loop, name="evidence-upload", daemon=True)
        self._thread.start()

    def close(self) -> None:
        if self._thread is None:
            return
        while True:                                 # 남은 사진은 버리고 종료 신호만 넣는다
            try:
                self._q.put_nowait(None)
                break
            except queue.Full:
                try:
                    self._q.get_nowait()
                except queue.Empty:
                    pass
        self._thread.join(self.timeout_s + 1.0)
        log.info("evidence uploader closed: %s", self.counts)

    def _loop(self) -> None:
        while (item := self._q.get()) is not None:
            url, jpg = item
            try:
                status = self._post(url, jpg, self.timeout_s)
            except Exception as e:                  # 연결 실패·시간 초과: 다시 보내지 않는다 (E12)
                self.counts["failed"] += 1
                log.warning("evidence upload failed: %s", e)
                continue
            if status == 200:
                self.counts["sent"] += 1
            else:
                self.counts["rejected"] += 1        # 409 = 이미 다음 검사로 넘어감 (정상)
                log.info("evidence upload %s -> HTTP %d", url, status)


def build_reporter(node: str, cfg, roi_polygon: Sequence[Sequence[float]], person_conf_low: float) -> EvidenceReporter:
    return EvidenceReporter(
        node, cfg.url, Roi([list(p) for p in roi_polygon]), person_conf_low,
        max_crops=cfg.max_crops, max_side=cfg.max_side, jpeg_quality=cfg.jpeg_quality,
        pad=cfg.pad, timeout_s=cfg.timeout_s,
    )
