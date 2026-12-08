"""출력 상태 서버 (Pi C). 판정 -> 출력 FSM -> 상태 메시지 -> HTTP/SSE (docs/UI_SCREEN.md §1~2).

    GET  /             web/screen/ 파일 (화면 HTML·JS·CSS. 화면 담당이 작성)
    GET  /api/state    현재 상태 JSON 한 번
    GET  /api/events   상태 스트림 (SSE, event: state). 하트비트마다(200 ms) 보낸다. 바뀌지 않아도 보낸다
    POST /api/wizard/<action>   터치 위저드 버튼 (docs/SCENARIOS.md). 본문 {"token": <화면에 있던 wizard.token>}
                       -> 200 {"accepted": true|false}. false = 단계나 token이 안 맞아 무시함 (연타·늦은 입력)
                       -> 404 위저드 꺼짐, 400 본문 오류·token 없음, 503 C가 처리하지 못함 (다시 누르게 안내)
                       token은 sos·admin_reset 말고는 반드시 있어야 한다 (없으면 연타 방어 I9가 꺼지므로 400)
    POST /api/sos      관리자 호출 (DEC-008). 위저드가 켜져 있으면 wizard/sos와 같다 (token 확인 없음). 아니면 501
    POST /api/evidence/<confirm_id>/<node>/<i>   카메라 Pi의 탐지 근거 사진 (JPEG 본문, hub/evidence.py)
                       -> 200 받음, 409 지금 보여 줄 검사가 아님(늦은 사진), 400 형식 오류, 413 너무 큼, 404 위저드 꺼짐
    GET  /api/evidence/<confirm_id>/<node>/<i>   그 사진 (image/jpeg, 저장 금지). 지금 검사의 사진이 아니면 404
                       화면은 wizard.evidence의 주소만 불러온다. 사진은 C 메모리에만 있다 (docs/COMM_PROTOCOL.md §9.3)

D의 화면(Chromium)과 D의 출력 프로그램(psafe.ui.client)이 같은 /api/events를 받는다.
Python 표준 라이브러리만 쓴다 (Pi C에 추가 설치 없음).

    outputs:
      - name: state_server
        options:
          bind: 0.0.0.0:8080          # PC 시험은 127.0.0.1:8080
          exterior: [RGB]             # 외부 인원 카메라 이름 (나머지는 내부)
          occupied_block_s: null      # 출력 FSM 설정 (output_fsm.OutputFsmConfig)
"""

from __future__ import annotations

import json
import logging
import mimetypes
import queue
import threading
from collections.abc import Callable
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import unquote

from psafe.common.clock import Clock
from psafe.common.config import parse_address
from psafe.common.messages import MAX_SEQ, MAX_TEXT
from psafe.common.output_api import VERDICT_OUTPUTS, VerdictOutput
from psafe.common.packets import State
from psafe.common.verdict import Verdict
from psafe.ui.contract import (
    EVIDENCE_PREFIX, RECAP_PREFIX, Estimate, NodeInfo, RecapMsg, Signal, StateMessage, Voice, WizardMsg, to_json,
)
from psafe.ui.output_fsm import Frame, OutputFsm, OutputFsmConfig

if TYPE_CHECKING:
    from psafe.hub.recap import RecapStore, SessionKey

log = logging.getLogger("psafe.ui.state_server")

MAX_BODY_BYTES = 4096
# token 없이 받는 동작: 어느 화면에서 눌러도 결과가 같고 허가를 내지 않는다 (I8)
TOKEN_OPTIONAL = frozenset({"sos", "admin_reset"})
# Hub.submit_action(action, token[, plate=...]) -> True(받음) / False(무시) / None(처리 못함).
# hub를 import하지 않게 함수로 받는다. plate는 inbound(차량 번호 입력)일 때만 넘긴다 (기록하지 않는다)
SubmitAction = Callable[..., bool | None]
# EvidenceStore.put(confirm_id, node, index, jpeg) -> "ok" | 거부 사유, .get(confirm_id, node, index) -> jpeg | None
PutEvidence = Callable[[int, str, int, bytes], str]
GetEvidence = Callable[[int, str, int], bytes | None]
MAX_EVIDENCE_BYTES = 256 * 1024      # hub/evidence.py MAX_PHOTO_BYTES와 같다 (넘으면 본문을 읽지 않고 413)

# 근거가 있는 상태. 이 상태의 노드만 인원 추정에 쓴다 (FAULT·INIT의 count는 의미 없음)
_COUNTED = (State.OCCUPIED, State.VERIFYING, State.CLEAR)
_CLOSE = object()          # 구독자 큐에 넣는 종료 신호


def wall_time() -> str:
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


def compose(frame: Frame, verdict: Verdict | None, seq: int, sent_at: str,
            exterior: frozenset[str] = frozenset()) -> StateMessage:
    """FSM 결과 + 판정 -> 상태 메시지. verdict가 None이면 첫 판정 전 (STARTING)."""
    if verdict is None:
        kind, reason, nodes = "UNKNOWN", "starting", ()
    else:
        kind, reason = verdict.kind.value, verdict.reason
        nodes = tuple(
            NodeInfo(n.node, "exterior" if n.node in exterior else "interior", n.alive,
                     None if n.state is None else n.state.value, n.count, n.reason, n.evidence_age_ms)
            for n in verdict.nodes
        )
    return StateMessage(
        seq=seq, sent_at=sent_at, state=frame.state.value, display=frame.display,
        voice=Voice(frame.voice_name, frame.voice_seq),
        signal=Signal(frame.display.color, frame.permit),
        verdict_kind=kind, verdict_reason=reason, nodes=nodes,
        estimate=_estimate(verdict, exterior),
        wizard=_wizard(verdict),
    )


def _wizard(v: Verdict | None) -> WizardMsg | None:
    w = None if v is None else v.wizard
    if w is None:
        return None
    photos = () if w.evidence_id is None else tuple(f"{EVIDENCE_PREFIX}{w.evidence_id}/{e}" for e in w.evidence)
    summary = w.recap
    recap = None if summary is None else RecapMsg(summary[0], tuple(f"{RECAP_PREFIX}{p}" for p in summary[1]))
    return WizardMsg(w.step.value, w.token, w.failures, w.max_retries, w.reason,
                     w.actions, w.occupied_nodes, w.unknown_nodes, photos, w.exit_count, recap, w.exit_gap,
                     w.occupant_count, w.entry, w.plate)


def _evidence_key(path: str) -> tuple[int, str, int] | None:
    """'/api/evidence/<confirm_id>/<node>/<i>' -> (confirm_id, node, i). 형식이 틀리면 None."""
    parts = path[len(EVIDENCE_PREFIX):].split("/")
    if len(parts) != 3:
        return None
    cid, node, idx = parts
    if not (cid.isascii() and cid.isdigit() and len(cid) <= 16 and idx.isascii() and idx.isdigit() and len(idx) <= 2):
        return None
    if not (node.isascii() and 1 <= len(node) <= 64 and node.replace("_", "").replace("-", "").isalnum()):
        return None
    return int(cid), node, int(idx)


def _recap_key(path: str) -> tuple[SessionKey, str, int | None] | None:
    """하차 장면 요약 경로를 회차·노드·사진 번호로 나눈다. 인원 경로에는 사진 번호가 없다."""
    parts = path[len(RECAP_PREFIX):].split("/")
    if len(parts) not in (3, 4):
        return None
    boot, session, node = parts[:3]
    boot, node = unquote(boot), unquote(node)
    if any(not 1 <= len(s) <= MAX_TEXT or not s.isascii() or not s.isprintable() for s in (boot, node)):
        return None
    if any(not s.isascii() or not s.isdigit() or len(s) > 16 for s in [session, *parts[3:]]):
        return None
    sid = int(session)
    if sid > MAX_SEQ:
        return None
    return (boot, sid), node, int(parts[3]) if len(parts) == 4 else None


def _estimate(v: Verdict | None, exterior: frozenset[str]) -> Estimate:
    """역할별 인원 추정 = 근거가 있는 카메라 count의 최댓값 (더하지 않음: 같은 사람을 두 번 셀 수 있다).
    그런 카메라가 없으면 None ("모름"은 0이 아니다)."""
    if v is None:
        return Estimate(None, None)
    def best(ext: bool) -> int | None:
        counts = [n.count for n in v.nodes if (n.node in exterior) == ext and n.alive and n.state in _COUNTED]
        return max(counts) if counts else None
    return Estimate(best(False), best(True))


@VERDICT_OUTPUTS.register("state_server")
class StateServer(VerdictOutput):
    def __init__(self, clock: Clock, bind: str = "127.0.0.1:8080", static_dir: str = "web/screen",
                 exterior: list[str] | None = None, occupied_block_s: float | None = None,
                 voice_repeat_s: dict[str, float] | None = None, voice_gap_s: float = 3.0,
                 confirmed_hold_s: float | None = None,
                 max_clients: int = 8, submit_action: SubmitAction | None = None,
                 put_evidence: PutEvidence | None = None, get_evidence: GetEvidence | None = None,
                 recap_store: RecapStore | None = None):
        self.clock = clock
        self.submit_action = submit_action
        self.put_evidence = put_evidence
        self.get_evidence = get_evidence
        self.recap_store = recap_store
        self.address = parse_address(bind)
        self.static_dir = Path(static_dir).resolve()
        self.exterior = frozenset(["RGB"] if exterior is None else exterior)
        self.fsm = OutputFsm(
            OutputFsmConfig(occupied_block_s, dict(voice_repeat_s or {}), voice_gap_s, confirmed_hold_s),
            exterior=self.exterior,
        )
        self.max_clients = max_clients
        self._lock = threading.Lock()
        self._seq = 0
        self._latest = to_json(compose(self.fsm.frame(), None, 0, wall_time(), self.exterior))
        self._clients: set[queue.Queue] = set()
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.shown = 0

    @property
    def port(self) -> int:
        """실제로 연 포트 (bind 포트가 0이면 OS가 고른 값)."""
        return self._httpd.server_address[1] if self._httpd else self.address[1]

    # ---- VerdictOutput -----------------------------------------------------

    def open(self) -> None:
        self._httpd = ThreadingHTTPServer(self.address, _handler(self))
        self._httpd.daemon_threads = True
        self._thread = threading.Thread(target=self._httpd.serve_forever, kwargs={"poll_interval": 0.2},
                                        name="state-http", daemon=True)
        self._thread.start()
        log.info("state server on http://%s:%d (static %s)", self.address[0], self.port, self.static_dir)

    def show(self, verdict: Verdict) -> None:
        frame = self.fsm.step(verdict, self.clock.now())
        with self._lock:
            self._seq += 1
            text = to_json(compose(frame, verdict, self._seq, wall_time(), self.exterior))
            self._latest = text
            clients = list(self._clients)
        for q in clients:
            _offer(q, text)
        self.shown += 1

    def close(self) -> None:
        with self._lock:
            clients = list(self._clients)
        for q in clients:
            _offer(q, _CLOSE)                 # 마지막(SHUTDOWN) 메시지를 보낸 뒤 연결을 닫게 한다
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
        log.info("state server closed (%d messages)", self.shown)

    # ---- 구독자 -------------------------------------------------------------

    def latest(self) -> str:
        with self._lock:
            return self._latest

    def subscribe(self) -> queue.Queue | None:
        with self._lock:
            if len(self._clients) >= self.max_clients:
                return None
            q: queue.Queue = queue.Queue(maxsize=16)
            q.put_nowait(self._latest)        # 연결하자마자 현재 상태부터
            self._clients.add(q)
            return q

    def unsubscribe(self, q: queue.Queue) -> None:
        with self._lock:
            self._clients.discard(q)


def _offer(q: queue.Queue, item) -> None:
    """느린 구독자 때문에 막히지 않게, 가득 차면 가장 오래된 것을 버린다 (옛 상태보다 지금 상태가 중요)."""
    while True:
        try:
            q.put_nowait(item)
            return
        except queue.Full:
            try:
                q.get_nowait()
            except queue.Empty:
                pass


def _handler(server: StateServer) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):     # 요청마다 로그를 남기지 않는다 (200 ms마다 들어옴)
            log.debug("%s - " + fmt, self.address_string(), *args)

        def do_GET(self):
            path = self.path.split("?", 1)[0]
            if path == "/api/state":
                self._send(HTTPStatus.OK, server.latest().encode(), "application/json; charset=utf-8")
            elif path == "/api/events":
                self._events()
            elif path.startswith(EVIDENCE_PREFIX):
                self._evidence_get(path)
            elif path.startswith(RECAP_PREFIX):
                self._recap_get(path)
            else:
                self._static(path)

        def _drain_body(self) -> None:
            """요청 본문을 비운다. 읽지 않고 소켓을 닫으면 Windows에서 TCP RST(ConnectionAbortedError)가 날 수 있다."""
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                n = 0
            if n > 0:
                self.rfile.read(min(n, 4096))

        def do_POST(self):
            path = self.path.split("?", 1)[0]
            if path.startswith("/api/wizard/"):
                self._wizard(path[len("/api/wizard/"):])
                return
            if path.startswith(EVIDENCE_PREFIX):
                self._evidence_post(path)
                return
            if path.startswith(RECAP_PREFIX):
                self._recap_post(path)
                return
            self._drain_body()
            if path == "/api/sos" and server.submit_action is not None:
                self._submit("sos", None)
            elif path == "/api/sos":
                self._json(HTTPStatus.NOT_IMPLEMENTED, {"accepted": False, "reason": "not_implemented"})
            else:
                self._send(HTTPStatus.NOT_FOUND, b"not found", "text/plain")

        def _wizard(self, action: str):
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                n = -1
            if n < 0 or n > MAX_BODY_BYTES:
                self.close_connection = True          # 본문을 읽지 않으므로 연결을 재사용하지 않는다
                self._json(HTTPStatus.BAD_REQUEST, {"accepted": False, "reason": "bad_length"})
                return
            try:
                body = json.loads(self.rfile.read(n) or b"{}")
            except (json.JSONDecodeError, UnicodeDecodeError):
                body = None
            if not isinstance(body, dict):
                self._json(HTTPStatus.BAD_REQUEST, {"accepted": False, "reason": "bad_json"})
                return
            if server.submit_action is None:
                self._json(HTTPStatus.NOT_FOUND, {"accepted": False, "reason": "wizard_disabled"})
                return
            token = body.get("token")
            if token is None and action not in TOKEN_OPTIONAL:
                # WizardFSM은 token=None을 '확인 생략'(관리 도구용)으로 받는다. 화면 버튼 경로로는 들어가지 않게 막는다
                self._json(HTTPStatus.BAD_REQUEST, {"accepted": False, "reason": "missing_token"})
                return
            if action == "inbound":
                plate = body.get("plate")
                if not isinstance(plate, str):
                    self._json(HTTPStatus.BAD_REQUEST, {"accepted": False, "reason": "missing_plate"})
                    return
                self._submit(action, token, plate)            # 형식 검사는 WizardFSM이 한다 (틀리면 accepted false)
                return
            self._submit(action, token)

        def _evidence_post(self, path: str):
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                n = -1
            if n <= 0 or n > MAX_EVIDENCE_BYTES:
                self.close_connection = True          # 본문을 읽지 않으므로 연결을 재사용하지 않는다
                status = HTTPStatus.REQUEST_ENTITY_TOO_LARGE if n > MAX_EVIDENCE_BYTES else HTTPStatus.BAD_REQUEST
                self._json(status, {"accepted": False, "reason": "bad_length"})
                return
            data = self.rfile.read(n)
            if len(data) != n:                        # 전송 중 끊김: 잘린 JPEG는 받지 않는다
                self.close_connection = True
                self._json(HTTPStatus.BAD_REQUEST, {"accepted": False, "reason": "bad_length"})
                return
            key = _evidence_key(path)
            if server.put_evidence is None:
                self._json(HTTPStatus.NOT_FOUND, {"accepted": False, "reason": "evidence_disabled"})
            elif key is None:
                self._json(HTTPStatus.BAD_REQUEST, {"accepted": False, "reason": "bad_path"})
            else:
                self._upload_reply(server.put_evidence(*key, data))

        def _evidence_get(self, path: str):
            key = _evidence_key(path)
            data = None if key is None or server.get_evidence is None else server.get_evidence(*key)
            self._photo_reply(data)

        def _recap_post(self, path: str):
            store = server.recap_store
            key = _recap_key(path)
            if store is None or key is None:
                self._drain_body()
                self.close_connection = True
                if store is None:
                    self._json(HTTPStatus.NOT_FOUND, {"accepted": False, "reason": "recap_disabled"})
                else:
                    self._upload_reply("bad_path")
                return
            session, node, index = key
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                n = -1
            limit = MAX_BODY_BYTES if index is None else store.max_photo_bytes
            if n <= 0 or n > limit:
                self.close_connection = True
                if index is not None and n > limit:
                    self._upload_reply(store.reject_large_photo(session, node, index, n))
                else:
                    self._upload_reply("bad_length")
                return
            data = self.rfile.read(n)
            if len(data) != n:
                self.close_connection = True
                self._upload_reply("bad_length")
                return
            if index is None:
                try:
                    body = json.loads(data)
                except (ValueError, RecursionError):
                    body = None
                count = body["count"] if isinstance(body, dict) and body.keys() == {"count"} else None
                result = store.put_count(session, node, count)
            else:
                result = store.put_photo(session, node, index, data)
            self._upload_reply(result)

        def _recap_get(self, path: str):
            store = server.recap_store
            key = _recap_key(path)
            data = None
            if store is not None and key is not None:
                session, node, index = key
                if index is not None:
                    data = store.get(session, node, index)
            self._photo_reply(data)

        def _upload_reply(self, result: str):
            status = {"ok": HTTPStatus.OK, "stale": HTTPStatus.CONFLICT,
                      "too_large": HTTPStatus.REQUEST_ENTITY_TOO_LARGE}.get(result, HTTPStatus.BAD_REQUEST)
            body = {"accepted": True} if result == "ok" else {"accepted": False, "reason": result}
            self._json(status, body)

        def _photo_reply(self, data: bytes | None):
            if data is None:
                self._send(HTTPStatus.NOT_FOUND, b"not found", "text/plain")
            else:
                self._send(HTTPStatus.OK, data, "image/jpeg", cache="no-store")   # 개인정보: 브라우저에 남기지 않는다

        def _submit(self, action: str, token, plate: str | None = None):
            # 정수가 아닌 token은 그대로 넘긴다: WizardFSM이 무시한다 (JSON false == 0 방지)
            result = (server.submit_action(action, token) if plate is None
                      else server.submit_action(action, token, plate=plate))
            if result is None:
                self._json(HTTPStatus.SERVICE_UNAVAILABLE, {"accepted": False, "reason": "busy"})
            else:
                self._json(HTTPStatus.OK, {"accepted": bool(result)})

        def _json(self, status: HTTPStatus, obj: dict):
            self._send(status, json.dumps(obj).encode(), "application/json; charset=utf-8")

        def _events(self):
            q = server.subscribe()
            if q is None:
                self._send(HTTPStatus.SERVICE_UNAVAILABLE, b"too many clients", "text/plain")
                return
            try:
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.end_headers()
                self.close_connection = True
                while True:
                    try:
                        item = q.get(timeout=1.0)
                    except queue.Empty:
                        continue                  # 판정이 멈추면 아무것도 보내지 않는다 -> D가 1초 뒤 빨간 표시
                    if item is _CLOSE:
                        return
                    self.wfile.write(f"event: state\ndata: {item}\n\n".encode())
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                pass                              # 구독자가 떠남
            finally:
                server.unsubscribe(q)

        def _static(self, path: str):
            rel = "index.html" if path in ("", "/") else path.lstrip("/")
            target = (server.static_dir / rel).resolve()
            if server.static_dir not in target.parents or not target.is_file():
                self._send(HTTPStatus.NOT_FOUND, b"not found", "text/plain")
                return
            ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
            if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
                ctype += "; charset=utf-8"
            self._send(HTTPStatus.OK, target.read_bytes(), ctype)

        def _send(self, status: HTTPStatus, body: bytes, ctype: str, cache: str = "no-cache"):
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", cache)
            if self.close_connection:
                self.send_header("Connection", "close")   # 본문을 다 읽지 않은 요청: 연결을 닫는다고 알린다
            self.end_headers()
            self.wfile.write(body)

    return Handler

