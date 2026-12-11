"""탐지 근거 사진, C 쪽 (hub/evidence.py) + 상태 서버 경로 + 노드 업로드부터 화면 JSON까지 (SCENARIOS E12·E14)."""

import json
import socket
import urllib.error
import urllib.request

import numpy as np
import pytest

from psafe.common.clock import FakeClock
from psafe.common.messages import Report, decode, encode
from psafe.common.packets import Detection, FrameDetections, FramePacket, State
from psafe.common.transport import LoopbackNetwork
from psafe.common.verdict import WizardStep as S
from psafe.hub import Hub
from psafe.hub.config import WizardConfig, parse_hub_config
from psafe.hub.evidence import MAX_PHOTO_BYTES, EvidenceStore
from psafe.hub.wizard import WizardFSM
from psafe.node.confirm import ConfirmStatus
from psafe.node.evidence import EvidenceReporter
from psafe.node.roi import Roi
from psafe.ui.contract import from_json
from psafe.ui.state_server import StateServer

CID = 70
JPG = b"\xff\xd8\xff\xe0" + b"x" * 100


# ---- 보관함 ------------------------------------------------------------------------

def test_store_accepts_only_active_confirm():
    s = EvidenceStore(["A", "B"])
    assert s.put(CID, "A", 0, JPG) == "stale"                 # 검사 중이 아님
    s.set_active(CID)
    assert s.put(CID, "A", 0, JPG) == "ok"
    assert s.put(CID - 1, "A", 1, JPG) == "stale"             # 지난 검사의 늦은 사진
    assert s.put(CID, "Z", 0, JPG) == "unknown_node"
    assert s.put(CID, "A", 3, JPG) == "bad_index"
    assert s.put(CID, "A", 1, b"GIF89a") == "not_jpeg"
    assert s.put(CID, "A", 1, b"\xff\xd8\xff" + b"x" * MAX_PHOTO_BYTES) == "too_large"
    assert s.get(CID, "A", 0) == JPG and s.get(CID - 1, "A", 0) is None
    assert s.listing() == (CID, ("A/0",))


def test_store_clears_when_active_changes():
    s = EvidenceStore(["A"])
    s.set_active(CID)
    s.put(CID, "A", 0, JPG)
    s.set_active(CID)                                         # 같은 번호: 유지
    assert s.listing() == (CID, ("A/0",))
    s.set_active(None)                                        # 통과·대기: 지운다 (E14)
    assert s.listing() == (None, ())
    s.set_active(CID)
    assert s.get(CID, "A", 0) is None                         # 다시 같은 번호가 와도 이전 사진은 없다


# ---- 위저드가 정하는 '보여 줄 검사' -------------------------------------------------

def _started():
    """대기 화면(STANDBY)에서 터치 1로 인사 화면까지 온 위저드 (분석 0.4초: 단위 시험용)"""
    w = WizardFSM(("A",), WizardConfig(enabled=True, analysis_s=0.4, light_settle_s=0.0), 8.0, first_confirm_id=CID)
    assert w.evidence_id is None                              # STANDBY
    assert w.handle("start", w.token, 0.5)
    return w

def _rep(node, cid, answer):
    return Report(node, "b" + node, 1, State.CLEAR, False, 0, "r", 100, cid, answer)


def _live():
    from psafe.common.verdict import NodeView, Verdict, VerdictKind
    return Verdict(VerdictKind.CHECKING, "x", (NodeView("A", True, State.CLEAR, 0, "r", 100, None),), None, 0.0)


def _answer(w, answer, t):
    from psafe.common.peer import Received
    w.step(_live(), {"A": Received(_rep("A", w.confirm_id, answer), t, 0.0)}, t)


def test_evidence_id_follows_wizard_steps():
    w = _started()
    assert w.evidence_id is None                              # 인사 화면
    w.handle("analyze", w.token, 1.0)
    assert w.evidence_id == CID                               # ANALYZING: 진행 중 분석
    _answer(w, "occupied", 1.2)
    assert (w.current, w.evidence_id) == (S.ANALYZING, CID)   # 분석 시간(0.4초)을 채울 때까지 결과를 내지 않는다
    _answer(w, "occupied", 1.5)
    assert (w.current, w.evidence_id) == (S.WARNING, CID)     # 결과를 낸 분석 유지
    w.step(_live(), {}, 4.6)
    assert (w.current, w.evidence_id) == (S.WARNING, CID)     # 경고 화면은 버튼을 누를 때까지 같은 사진
    w.handle("sos", None, 4.65)
    assert (w.current, w.evidence_id) == (S.ALERT, CID)       # 감지 뒤 SOS: 관리자 호출 화면에도 같은 사진
    w.handle("admin_reset", None, 4.75)
    assert (w.current, w.evidence_id) == (S.STANDBY, None)    # 대기 화면 복귀: 지운다
    w.handle("start", w.token, 4.8)
    w.handle("analyze", w.token, 5.0)
    assert w.evidence_id == CID + 1                           # 새 분석 번호
    _answer(w, "empty", 5.2)
    _answer(w, "empty", 5.6)
    assert (w.current, w.evidence_id) == (S.SAFE, None)       # 통과: 사진 없음


def test_sos_after_pass_does_not_reopen_old_inspection():
    # Gemini R2-1 경로 A: 통과 -> SOS. 통과한 분석 번호가 사진 번호로 되살아나지 않는다
    w = _started()
    w.handle("analyze", w.token, 1.0)
    _answer(w, "empty", 1.2)
    _answer(w, "empty", 1.6)
    assert w.current == S.SAFE
    w.handle("sos", None, 1.8)
    assert (w.current, w.evidence_id) == (S.ALERT, None)


def test_unknown_outcome_keeps_no_evidence_even_after_sos():
    # Gemini R2-1 경로 B: 확인 불가(시간 초과)로 끝나면 사진을 두지 않는다 (사람을 본 것이 아니므로). SOS 뒤에도 마찬가지
    w = _started()
    w.handle("analyze", w.token, 1.0)
    assert w.evidence_id == CID
    w.step(_live(), {"A": None}, 9.5)
    assert (w.current, w.evidence_id) == (S.WARNING, None)        # 확인 불가 경고: 사진 없음
    w.handle("sos", None, 9.7)
    assert (w.current, w.evidence_id) == (S.ALERT, None)


def test_photo_stays_through_alert_not_manager():
    # 1차 감지 -> 경고 -> 하차했습니다 -> 2차 감지 -> ALERT(사진 유지) -> (5초) MANAGER(사진 없음)
    w = _started()
    w.handle("analyze", w.token, 1.0)
    _answer(w, "occupied", 1.5)                               # 분석 0.4초를 채운 뒤
    w.step(_live(), {}, 4.6)
    assert w.current == S.WARNING
    w.handle("exited", w.token, 4.7)
    assert w.evidence_id == CID + 1
    _answer(w, "occupied", 5.2)
    assert (w.current, w.evidence_id) == (S.ALERT, CID + 1)
    w.step(_live(), {}, 10.3)
    assert (w.current, w.evidence_id) == (S.MANAGER, None)
    w.step(_live(), {}, 15.4)
    assert (w.current, w.evidence_id) == (S.STANDBY, None)


def test_sos_during_analyzing_has_no_evidence():
    w = _started()
    w.handle("analyze", w.token, 1.0)
    w.handle("sos", None, 1.2)
    assert (w.current, w.evidence_id) == (S.ALERT, None)


# ---- Hub + 상태 서버 ----------------------------------------------------------------

def hub_cfg(outputs=()):
    return parse_hub_config({
        "hub": {"bind": "c:5005", "nodes": [{"name": "A", "address": "a:5006"}, {"name": "B", "address": "b:5007"}],
                "node_timeout_ms": 2500, "max_evidence_age_ms": 3000, "confirm_timeout_s": 8.0,
                "wizard": {"enabled": True, "light_settle_s": 0.0}},
        "outputs": list(outputs),
    })


class Bench:
    def __init__(self, outputs=()):
        self.clock = FakeClock()
        net = LoopbackNetwork(self.clock)
        self.ep = {"A": net.endpoint(("a", 5006)), "B": net.endpoint(("b", 5007))}
        for e in self.ep.values():
            e.open()
        self.hub = Hub(hub_cfg(outputs), self.clock, transport=net.endpoint(("c", 5005)), first_confirm_id=CID)
        self.hub.transport.open()
        self.ctl = {}
        self.seq = 0

    def tick(self, dt=0.2):
        self.clock.advance(dt)
        v = self.hub.tick()
        for n, e in self.ep.items():
            while (m := e.recv(0)) is not None:
                self.ctl[n] = decode(m[0])
        return v

    def report(self, answers):
        self.seq += 1
        for n, ans in answers.items():
            c = self.ctl.get(n)
            r = Report(n, "b" + n, self.seq, State.CLEAR, False, 0, "r", 100,
                       None if c is None else c.confirm_id, ans, None if c is None else c.seq, 0)
            self.ep[n].send(encode(r), ("c", 5005))
        while self.hub.poll(0):
            pass


    def until_result(self, answers):
        """분석 결과가 나올 때까지 (최대 4초) 매 틱 같은 답을 보고한다 (결과는 3초를 채운 뒤)."""
        for _ in range(20):
            self.report(answers)
            v = self.tick()
            if v.wizard.step != S.ANALYZING:
                return v
        raise AssertionError("no result")
    def detect_occupied(self):
        self.tick()
        self.hub.wizard.handle("start", None, self.clock.now())
        self.hub.wizard.handle("analyze", None, self.clock.now())
        self.tick()                                           # confirm_id 송신
        return self.ctl["A"].confirm_id


def test_hub_attaches_photos_and_clears_on_reset():
    b = Bench()
    cid = b.detect_occupied()
    assert b.hub.evidence.put(cid, "B", 0, JPG) == "ok"       # 사진이 Report보다 먼저 와도 받는다 (ANALYZING)
    v = b.until_result({"A": "empty", "B": "occupied"})
    assert (v.wizard.step, v.wizard.evidence_id, v.wizard.evidence) == (S.WARNING, cid, ("B/0",))
    assert b.hub.evidence.put(cid, "B", 1, JPG) == "ok"       # 결과 뒤 늦게 온 사진도 같은 검사면 받는다 (E12)
    assert b.tick().wizard.evidence == ("B/0", "B/1")
    for _ in range(16):
        v = b.tick()
    assert (v.wizard.step, v.wizard.evidence) == (S.WARNING, ("B/0", "B/1"))   # 경고 화면 동안 사진 유지
    b.hub.wizard.handle("admin_reset", None, b.clock.now())    # 대기로 (관리 도구. 무조작 시간 초과와 같다)
    v = b.tick()
    assert (v.wizard.step, v.wizard.evidence_id, v.wizard.evidence) == (S.STANDBY, None, ())
    assert b.hub.evidence.get(cid, "B", 0) is None            # 메모리에서 지워짐 (E14)


def test_hub_injects_evidence_into_state_server():
    b = Bench(outputs=[{"name": "state_server", "options": {"bind": "127.0.0.1:0"}}])
    (server,) = b.hub.outputs
    assert server.put_evidence == b.hub.evidence.put and server.get_evidence == b.hub.evidence.get


def _http(port, path, data=None, ctype="image/jpeg"):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, method="POST" if data is not None else "GET",
                                 headers={"Content-Type": ctype} if data is not None else {})
    try:
        with urllib.request.urlopen(req, timeout=3) as r:
            return r.status, r.read(), dict(r.headers)
    except urllib.error.HTTPError as e:
        return e.code, e.read(), dict(e.headers)


def _raw_post(port, path, declared_len, body=b""):
    """원시 소켓 POST: Content-Length를 declared_len으로 선언하고 body만 보낸 뒤 쓰기를 닫는다.
    서버가 본문을 다 읽지 않고 거절하는 경우를 시험할 때 쓴다. urllib는 본문을 끝까지 보내려 해서,
    서버가 먼저 연결을 닫으면 Windows에서 RST(WinError 10053)로 응답을 못 읽을 때가 있다."""
    s = socket.create_connection(("127.0.0.1", port), timeout=3)
    try:
        head = (f"POST {path} HTTP/1.1", "Host: x", "Content-Type: image/jpeg",
                f"Content-Length: {declared_len}", "", "")
        s.sendall("\r\n".join(head).encode() + body)
        s.shutdown(socket.SHUT_WR)
        resp = b""
        while chunk := s.recv(4096):
            resp += chunk
    finally:
        s.close()
    status_head, _, resp_body = resp.partition(b"\r\n\r\n")
    return status_head, resp_body


@pytest.fixture
def served():
    b = Bench()
    server = StateServer(b.clock, bind="127.0.0.1:0", submit_action=b.hub.submit_action,
                         put_evidence=b.hub.evidence.put, get_evidence=b.hub.evidence.get)
    b.hub.outputs.append(server)
    server.open()
    yield b, server
    server.close()


def test_http_post_and_get_photo(served):
    b, server = served
    cid = b.detect_occupied()
    p = f"/api/evidence/{cid}/A/0"
    assert _http(server.port, p, JPG)[:2] == (200, b'{"accepted": true}')
    status, body, headers = _http(server.port, p)
    assert (status, body, headers["Content-Type"], headers["Cache-Control"]) == (200, JPG, "image/jpeg", "no-store")
    assert _http(server.port, f"/api/evidence/{cid}/A/2")[0] == 404              # 없는 사진
    assert _http(server.port, f"/api/evidence/{cid - 1}/A/0")[0] == 404          # 다른 검사 번호


@pytest.mark.parametrize("path, data, status, reason", [
    ("/api/evidence/{cid_old}/A/0", JPG, 409, "stale"),
    ("/api/evidence/{cid}/A", JPG, 400, "bad_path"),
    ("/api/evidence/{cid}/A/x", JPG, 400, "bad_path"),
    ("/api/evidence/{cid}/../0", JPG, 400, "bad_path"),
    ("/api/evidence/{cid}/A/0", b"not a jpeg", 400, "not_jpeg"),
    ("/api/evidence/{cid}/Z/0", JPG, 400, "unknown_node"),
])
def test_http_post_rejections(served, path, data, status, reason):
    b, server = served
    cid = b.detect_occupied()
    got, body, _ = _http(server.port, path.format(cid=cid, cid_old=cid - 1), data)
    assert (got, json.loads(body)) == (status, {"accepted": False, "reason": reason})


def test_http_post_too_large_is_rejected_without_reading_body(served):
    # 선언한 길이가 상한(256 KB)을 넘으면 본문을 읽지 않고 413 + 연결 닫기. 본문은 보내지 않는다 (_raw_post 설명)
    b, server = served
    cid = b.detect_occupied()
    status_head, body = _raw_post(server.port, f"/api/evidence/{cid}/A/0", 256 * 1024 + 4)
    assert status_head.startswith(b"HTTP/1.1 413") and b"Connection: close" in status_head
    assert json.loads(body) == {"accepted": False, "reason": "bad_length"}
    assert _http(server.port, f"/api/evidence/{cid}/A/0")[0] == 404           # 저장되지 않음


def test_http_post_truncated_body_is_rejected(served):
    # 선언한 길이보다 적게 보내고 끊으면 잘린 JPEG를 받지 않는다 (Gemini R2 권고)
    b, server = served
    cid = b.detect_occupied()
    status_head, body = _raw_post(server.port, f"/api/evidence/{cid}/A/0", len(JPG) + 50, JPG)
    assert status_head.startswith(b"HTTP/1.1 400") and b"Connection: close" in status_head
    assert json.loads(body) == {"accepted": False, "reason": "bad_length"}
    assert _http(server.port, f"/api/evidence/{cid}/A/0")[0] == 404           # 저장되지 않음


def test_http_evidence_disabled_without_wizard():
    server = StateServer(FakeClock(), bind="127.0.0.1:0")
    server.open()
    try:
        assert _http(server.port, "/api/evidence/1/A/0", JPG)[0] == 404
        assert _http(server.port, "/api/evidence/1/A/0")[0] == 404
    finally:
        server.close()


def test_node_upload_reaches_screen_json(served):
    """노드 EvidenceReporter (실제 HTTP POST) -> C 보관함 -> 다음 tick의 화면 JSON에 사진 주소."""
    b, server = served
    cid = b.detect_occupied()
    rep = EvidenceReporter("A", f"http://127.0.0.1:{server.port}/api/evidence",
                           Roi([[0, 0], [1, 0], [1, 1], [0, 1]]), 0.3)
    img = np.full((240, 320, 3), 128, np.uint8)
    rep.open()
    try:
        n = rep.on_frame(FramePacket(1, 1.0, "cam", img),
                         FrameDetections(1, 1.0, (Detection("person", 0.9, (0.2, 0.2, 0.5, 0.8)),), "m", 1.0),
                         ConfirmStatus(cid, "occupied"))
        assert n == 1
    finally:
        rep.close()                                           # 남은 업로드를 끝낼 때까지 기다린다
    assert rep.counts["sent"] == 1
    b.until_result({"A": "occupied", "B": "empty"})
    m = from_json(server.latest())
    assert (m.wizard.step, m.wizard.evidence) == ("WARNING", (f"/api/evidence/{cid}/A/0",))
    status, body, _ = _http(server.port, m.wizard.evidence[0])
    assert status == 200 and body[:3] == b"\xff\xd8\xff"
