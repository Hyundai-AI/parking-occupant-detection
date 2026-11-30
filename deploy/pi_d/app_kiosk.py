"""출력 Pi(D) 터치스크린 실행기: 판정 Pi(C)의 이용자 안내 화면을 전체화면으로 띄운다.

    python3 deploy/pi_d/app_kiosk.py --server http://<C 주소>:8080      (실기)
    python3 deploy/pi_d/app_kiosk.py --demo --windowed                  (판정 Pi 없이 화면 시연)

이 프로그램은 판정하지 않고, 상태도 갖지 않는다 (docs/UI_SCREEN.md, docs/ARCHITECTURE.md §5).
화면(web/screen/)은 C의 상태 서버가 제공하고, 화면 JS가 C의 /api/events를 직접 받는다.
여기서 하는 일은 브라우저 창을 띄우고, 그 창이 "멈춘 화면"으로 남지 않게 하는 것뿐이다:

    * C에 아직 연결할 수 없거나 페이지를 못 불러오면 -> 내장 빨간 화면 + 2초마다 다시 시도
      (페이지를 못 불러오면 화면 JS의 1초 끊김 감시도 돌지 않으므로 여기서 막는다)
    * 화면 프로세스가 죽으면 -> 다시 불러옴
    * 화면 JS가 멈추거나 얼면 -> 빨간 화면 + 다시 불러옴 (워치독, ESP32 워치독과 같은 원리)
      1초마다 페이지에 마지막 갱신 시각(PSafeScreen.renderAgeMs)을 묻는다. 답이 3초 넘게 없거나
      (JS가 얼어 있음) 마지막 갱신이 2초 넘게 지났으면(갱신 루프가 예외로 멈춤) 멈춘 화면으로 본다.
    * Chromium --kiosk 대신 쓰는 실행기다. 둘 중 하나만 쓰면 된다.

Pi D 설치: sudo apt install -y python3-pyqt5 python3-pyqt5.qtwebengine fonts-noto-cjk
음성·신호등은 이 프로그램이 아니라 출력 프로그램이 맡는다: python -m psafe --config config/output_d.yaml
"""

import argparse
import functools
import html
import os
import sys
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

# 라즈베리파이 QtWebEngine 흰 화면 방지: GPU 끄기 + 샌드박스 해제. PyQt5 WebEngine import 전에 설정해야 한다.
_FLAGS = ["--disable-gpu", "--disable-gpu-compositing", "--no-sandbox"]
_existing = os.environ.get("QTWEBENGINE_CHROMIUM_FLAGS", "")
os.environ["QTWEBENGINE_CHROMIUM_FLAGS"] = " ".join([_existing] + [f for f in _FLAGS if f not in _existing]).strip()
os.environ["QTWEBENGINE_DISABLE_SANDBOX"] = "1"

try:
    from PyQt5 import sip
    from PyQt5.QtCore import Qt, QTimer, QUrl
    from PyQt5.QtGui import QKeySequence
    from PyQt5.QtWebEngineWidgets import QWebEnginePage, QWebEngineView
    from PyQt5.QtWidgets import QApplication, QShortcut
except ImportError:
    print("[오류] PyQt5 / QtWebEngine이 없습니다:")
    print("  sudo apt install -y python3-pyqt5 python3-pyqt5.qtwebengine fonts-noto-cjk")
    sys.exit(1)

REPO = Path(__file__).resolve().parents[2]
SCREEN_DIR = REPO / "web" / "screen"
RETRY_MS = 2000

# 화면 JS 워치독
WATCH_MS = 1000            # 이 간격으로 페이지에 묻는다
PROBE_TIMEOUT_S = 3.0      # 이보다 오래 답이 없으면 JS가 얼었다고 본다
RENDER_STALE_MS = 2000     # 마지막 갱신(render 완료)이 이보다 오래되면 갱신 루프가 멈췄다고 본다 (render는 100 ms마다)
STARTUP_GRACE_S = 3.0      # 페이지를 불러온 직후에는 PSafeScreen이 아직 없을 수 있다
PROBE_JS = ("(window.PSafeScreen && typeof window.PSafeScreen.renderAgeMs === 'function')"
            " ? window.PSafeScreen.renderAgeMs() : null")

# 페이지를 불러오지 못했을 때 보여 주는 화면. 초록이 남지 않게 항상 빨강 (UI_SCREEN §4 화면 규칙 2·3).
FALLBACK_HTML = """<!DOCTYPE html><html lang="ko"><head><meta charset="UTF-8"><style>
html,body{margin:0;height:100%;background:#160a0c;color:#fff;overflow:hidden;
font-family:"Noto Sans CJK KR","Noto Sans KR",sans-serif;display:flex;align-items:center;justify-content:center}
.b{text-align:center}.t{font-size:56px;font-weight:900;color:#ef4444}.m{font-size:24px;margin-top:16px;color:#e5e7eb}
.s{font-size:15px;margin-top:28px;color:#9ca3af;font-family:monospace}</style></head><body><div class="b">
<div class="t">확인할 수 없습니다</div><div class="m">판정 장치에 연결하는 중입니다. 잠시 기다려 주세요.</div>
<div class="s">{detail}</div></div></body></html>"""


def fallback_html(detail: str) -> str:
    # str.format / % 를 쓰지 않는다: CSS의 "100%;" · "{ }" 때문에 오류가 난다 (그러면 빨간 화면 대신 실행기가 죽는다).
    return FALLBACK_HTML.replace("{detail}", html.escape(detail))


def serve_demo(port: int) -> str:
    """--demo: 판정 Pi 없이 web/screen/을 이 Pi에서 제공한다 (samples/ JSON으로 시연)."""
    handler = functools.partial(SimpleHTTPRequestHandler, directory=str(SCREEN_DIR))
    handler.log_message = lambda *a, **k: None
    httpd = ThreadingHTTPServer(("127.0.0.1", port), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{port}/?demo=1"


class KioskView(QWebEngineView):
    def __init__(self, url: str, windowed: bool, hide_cursor: bool):
        super().__init__()
        self.url = QUrl(url)
        self.setContextMenuPolicy(Qt.NoContextMenu)
        if not windowed:
            self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        if hide_cursor:
            self.setCursor(Qt.BlankCursor)

        self._showing_fallback = False
        self._retry = QTimer(self, singleShot=True, interval=RETRY_MS, timeout=self.reload_screen)
        self.loadFinished.connect(self._on_loaded)
        self.page().renderProcessTerminated.connect(self._on_crash)

        # 워치독 상태: 화면이 정상으로 뜬 시각, 보낸 질문의 번호와 보낸 시각
        self._loaded_at = None
        self._probe_id = 0
        self._probe_sent_at = None
        self._watch = QTimer(self, interval=WATCH_MS, timeout=self._watchdog)
        self._watch.start()

        # 키는 페이지(웹 내용)로 가므로 keyPressEvent 대신 단축키로 등록한다.
        # 시연 모드의 숫자 키(1~6, 0)는 페이지 JS가 받는다.
        QShortcut(QKeySequence(Qt.Key_Escape), self, activated=self._quit, context=Qt.ApplicationShortcut)
        QShortcut(QKeySequence("Ctrl+R"), self, activated=self.reload_screen, context=Qt.ApplicationShortcut)

        self.reload_screen()

    def reload_screen(self) -> None:
        self._showing_fallback = False
        self._reset_watch()
        self.load(self.url)

    def _on_loaded(self, ok: bool) -> None:
        if self._showing_fallback:
            return
        if not ok:
            print(f"[kiosk] 화면을 불러오지 못함: {self.url.toString()} -> 빨간 화면, {RETRY_MS} ms 뒤 재시도")
            self._show_fallback(self.url.toString())
            return
        self._loaded_at = time.monotonic()

    def _on_crash(self, status, code) -> None:
        print(f"[kiosk] 화면 프로세스 종료 (status={status}, code={code}) -> 다시 불러옴")
        self._show_fallback("화면 다시 시작 중")

    def _show_fallback(self, detail: str) -> None:
        self._showing_fallback = True
        self._reset_watch()
        self.setHtml(fallback_html(detail))
        self._retry.start()

    # ---- 화면 JS 워치독 ------------------------------------------------------
    def _reset_watch(self) -> None:
        self._loaded_at = None
        self._probe_sent_at = None
        self._probe_id += 1                        # 이전에 보낸 질문의 답은 무시한다

    def _watchdog(self) -> None:
        if self._showing_fallback or self._loaded_at is None:
            return                                 # 대체 화면이거나 아직 불러오는 중
        now = time.monotonic()
        if self._probe_sent_at is not None:        # 앞 질문에 아직 답이 없음
            if now - self._probe_sent_at > PROBE_TIMEOUT_S:
                self._trip(f"화면 JS 응답 없음 ({now - self._probe_sent_at:.1f}초)")
            return
        self._probe_id += 1
        pid = self._probe_id
        self._probe_sent_at = now
        self.page().runJavaScript(PROBE_JS, lambda age, pid=pid: self._on_probe(pid, age))

    def _on_probe(self, pid: int, age) -> None:
        if pid != self._probe_id or self._showing_fallback:
            return                                 # 다시 불러온 뒤 도착한 옛 답
        self._probe_sent_at = None
        if not isinstance(age, (int, float)) or age < 0:
            # PSafeScreen이 없거나(app.js를 못 읽음 · 문법 오류) 한 번도 끝까지 그리지 못함
            if self._loaded_at is not None and time.monotonic() - self._loaded_at > STARTUP_GRACE_S:
                self._trip("화면 JS가 동작하지 않음")
        elif age > RENDER_STALE_MS:
            self._trip(f"화면 갱신 멈춤 ({age / 1000:.1f}초)")

    def _trip(self, why: str) -> None:
        print(f"[kiosk] {why} -> 빨간 화면, {RETRY_MS} ms 뒤 다시 불러옴")
        # 얼어 있는 렌더러에는 setHtml도 그려지지 않으므로 페이지를 새로 만들어 렌더러를 바꾼다.
        old = self.page()
        try:
            old.renderProcessTerminated.disconnect(self._on_crash)   # 옛 렌더러 종료로 _on_crash가 또 불리지 않게
        except TypeError:
            pass
        page = QWebEnginePage(self)
        page.renderProcessTerminated.connect(self._on_crash)
        self.setPage(page)                         # 뷰가 만든 첫 페이지는 Qt가 여기서 지운다
        if not sip.isdeleted(old):
            old.deleteLater()                      # 직접 만든 페이지는 여기서 지운다
        self._show_fallback(why)

    def _quit(self) -> None:
        print("[kiosk] 종료")
        QApplication.quit()


def main() -> int:
    p = argparse.ArgumentParser(description="출력 Pi(D) 이용자 안내 화면 실행기")
    p.add_argument("--server", default=os.environ.get("PSAFE_SCREEN_URL", "http://127.0.0.1:8080"),
                   help="판정 Pi(C) 상태 서버 주소 (기본: PSAFE_SCREEN_URL 또는 http://127.0.0.1:8080)")
    p.add_argument("--demo", action="store_true", help="판정 Pi 없이 samples/로 시연 (키 1~6, 0)")
    p.add_argument("--demo-port", type=int, default=8090)
    p.add_argument("--debug", action="store_true", help="카메라별 상태 줄 표시 (?debug=1)")
    p.add_argument("--windowed", action="store_true", help="전체화면 대신 일반 창 (테스트용)")
    p.add_argument("--hide-cursor", action="store_true", help="마우스 커서 숨기기 (터치 전용)")
    args, qt_args = p.parse_known_args()

    if args.demo:
        url = serve_demo(args.demo_port)
    else:
        url = args.server.rstrip("/") + "/"
    if args.debug:
        url += ("&" if "?" in url else "?") + "debug=1"

    print("=" * 60)
    print(" ExitGuard 이용자 안내 화면 (출력 Pi D)")
    print(f" - 화면 주소 : {url}")
    print(f" - 렌더링    : {os.environ['QTWEBENGINE_CHROMIUM_FLAGS']}")
    print(" - 종료      : ESC  /  새로고침 : Ctrl+R")
    print("=" * 60)

    app = QApplication([sys.argv[0], *qt_args, *_FLAGS])
    view = KioskView(url, args.windowed, args.hide_cursor)
    screen = app.primaryScreen().geometry()
    print(f" - 디스플레이: {screen.width()} x {screen.height()}")
    if args.windowed:
        view.resize(int(screen.width() * 0.8), int(screen.height() * 0.8))
        view.show()
    else:
        view.resize(screen.width(), screen.height())
        view.showFullScreen()
    return app.exec_()


if __name__ == "__main__":
    sys.exit(main())
