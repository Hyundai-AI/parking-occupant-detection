"""탐지 근거 사진, 카메라 Pi 쪽 (node/evidence.py, SCENARIOS E12·E14)."""

import threading

import cv2
import numpy as np
import pytest

from psafe.common.config import ConfigError
from psafe.common.packets import Detection, FrameDetections, FramePacket
from psafe.node.confirm import ConfirmStatus
from psafe.node.config import parse_config
from psafe.node.evidence import EvidenceReporter, crop, pick_persons
from psafe.node.roi import Roi

FULL = Roi([[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]])
LEFT = Roi([[0.0, 0.0], [0.4, 0.0], [0.4, 1.0], [0.0, 1.0]])


def frame(seq=1, w=640, h=480):
    img = np.zeros((h, w, 3), np.uint8)
    img[:, :, 2] = 200                                       # 빨간 화면 (자른 결과 확인용)
    return FramePacket(seq, float(seq), "cam", img)


def dets(seq, *objs):
    return FrameDetections(seq, float(seq), tuple(objs), "m", 1.0)


PERSON = Detection("person", 0.9, (0.1, 0.2, 0.3, 0.6))


class FakePost:
    def __init__(self, status=200, fail=False):
        self.status, self.fail = status, fail
        self.calls: list[tuple[str, bytes]] = []
        self.done = threading.Event()

    def __call__(self, url, data, timeout):
        self.calls.append((url, data))
        self.done.set()
        if self.fail:
            raise OSError("connection refused")
        return self.status


def reporter(post=None, **kw):
    return EvidenceReporter("A", "http://c:8080/api/evidence/", FULL, 0.3, post=post or FakePost(), **kw)


# ---- 고르기·자르기 --------------------------------------------------------------

def test_pick_uses_same_rule_as_fsm():
    # 사람만, 신뢰도 기준 이상, ROI에 닿는 것만. 신뢰도 높은 순으로 limit개
    d = dets(1,
             Detection("car", 0.99, (0.1, 0.1, 0.2, 0.2)),
             Detection("person", 0.2, (0.1, 0.1, 0.2, 0.2)),       # 기준 미만
             Detection("person", 0.5, (0.7, 0.1, 0.9, 0.5)),       # LEFT 밖
             Detection("person", 0.6, (0.1, 0.1, 0.2, 0.2)),
             Detection("person", 0.8, (0.2, 0.1, 0.3, 0.2)))
    assert [o.conf for o in pick_persons(d, LEFT, 0.3, 3)] == [0.8, 0.6]
    assert [o.conf for o in pick_persons(d, LEFT, 0.3, 1)] == [0.8]


def test_crop_is_box_only_and_bounded():
    img = frame().image
    out = crop(img, PERSON, pad=0.0, max_side=320)
    assert out.shape[:2] == (192, 128)                        # 박스 영역만 (화면 전체 640x480이 아님)
    big = crop(img, Detection("person", 0.9, (0.0, 0.0, 1.0, 1.0)), pad=0.1, max_side=100)
    assert max(big.shape[:2]) <= 100                          # 긴 변 상한, 여백은 화면 밖으로 나가지 않음
    assert crop(img, Detection("person", 0.9, (0.5, 0.5, 0.5, 0.5)), 0.0, 320) is None   # 크기 0


# ---- 언제 보내는가 --------------------------------------------------------------

def test_sends_only_when_occupied_and_once_per_confirm():
    r = reporter()
    pkt = frame(1)
    assert r.on_frame(pkt, dets(1, PERSON), ConfirmStatus(7, "pending")) == 0
    assert r.on_frame(pkt, dets(1, PERSON), ConfirmStatus(None, None)) == 0
    assert r.on_frame(pkt, dets(1, PERSON), ConfirmStatus(7, "empty")) == 0
    assert r.on_frame(pkt, dets(1, PERSON), ConfirmStatus(7, "fault")) == 0   # fault는 보내지 않음 (개인정보)
    assert r.on_frame(pkt, dets(1, PERSON), ConfirmStatus(7, "occupied")) == 1
    assert r.on_frame(frame(2), dets(2, PERSON), ConfirmStatus(7, "occupied")) == 0   # 같은 검사: 한 번만
    assert r.on_frame(frame(3), dets(3, PERSON), ConfirmStatus(8, "occupied")) == 1   # 새 검사


def test_retries_next_frame_when_no_box_picked():
    r = reporter()
    assert r.on_frame(frame(1), None, ConfirmStatus(7, "occupied")) == 0           # 카메라 이상 프레임
    assert r.on_frame(frame(2), dets(2), ConfirmStatus(7, "occupied")) == 0        # 박스 없음
    assert r.on_frame(frame(3), dets(4, PERSON), ConfirmStatus(7, "occupied")) == 0  # 다른 프레임의 검출
    assert r.on_frame(frame(5), dets(5, PERSON, PERSON), ConfirmStatus(7, "occupied")) == 2


def test_upload_thread_posts_jpeg_to_confirm_path():
    post = FakePost()
    r = reporter(post)
    r.open()
    try:
        r.on_frame(frame(1), dets(1, PERSON), ConfirmStatus(7, "occupied"))
        assert post.done.wait(2.0)
    finally:
        r.close()
    url, data = post.calls[0]
    assert url == "http://c:8080/api/evidence/7/A/0"
    img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    assert img is not None and img.shape[:2] == (232, 154)    # 박스 192x128 + 여백 10% (올림)
    assert r.counts["sent"] == 1


@pytest.mark.parametrize("post, key", [(FakePost(fail=True), "failed"), (FakePost(status=409), "rejected")])
def test_upload_failure_is_counted_not_raised(post, key):
    r = reporter(post)
    r.open()
    try:
        r.on_frame(frame(1), dets(1, PERSON), ConfirmStatus(7, "occupied"))
        assert post.done.wait(2.0)
    finally:
        r.close()
    assert r.counts[key] == 1 and len(post.calls) == 1        # 다시 보내지 않는다 (E12)


def test_full_queue_drops_instead_of_blocking():
    r = reporter()                                            # 업로드 스레드를 열지 않음 -> 큐가 찬다
    for cid in range(20):
        r.on_frame(frame(cid + 1), dets(cid + 1, PERSON), ConfirmStatus(cid, "occupied"))
    assert r.counts["dropped"] > 0


# ---- 설정 ------------------------------------------------------------------------

def _cfg(**extra):
    return {"source": {"name": "dummy", "options": {"scenario": "scenarios/entry_normal.yaml"}},
            "model": {"name": "dummy"}, **extra}


LINK = {"node": "A", "hub": "127.0.0.1:5005"}


def test_config_evidence_needs_link_and_http_url():
    cfg = parse_config(_cfg(link=LINK, evidence={"url": "http://127.0.0.1:8080/api/evidence"}))
    assert cfg.evidence.max_crops == 3
    with pytest.raises(ConfigError, match="needs config.link"):
        parse_config(_cfg(evidence={"url": "http://127.0.0.1:8080/api/evidence"}))
    with pytest.raises(ConfigError, match="url"):
        parse_config(_cfg(link=LINK, evidence={"url": "file:///etc/passwd"}))
    with pytest.raises(ConfigError, match="max_crops"):
        parse_config(_cfg(link=LINK, evidence={"url": "http://x/api/evidence", "max_crops": 4}))


def test_build_wires_reporter_only_with_evidence_config():
    from psafe.node.app import build
    assert build(parse_config(_cfg(link=LINK)), transport=object()).evidence is None
    c = build(parse_config(_cfg(link=LINK, evidence={"url": "http://127.0.0.1:1/api/evidence"})), transport=object())
    assert c.evidence is not None and c.evidence.node == "A"
