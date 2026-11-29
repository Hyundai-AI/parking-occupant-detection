"""출력 Pi(D) 터치스크린 실행기: 판정 Pi(C)의 이용자 안내 화면을 전체화면으로 띄운다.

    python3 deploy/pi_d/app_kiosk.py --server http://<C 주소>:8080      (실기)
    python3 deploy/pi_d/app_kiosk.py --demo --windowed                  (판정 Pi 없이 화면 시연)

이 프로그램은 판정하지 않고, 상태도 갖지 않는다 (docs/UI_SCREEN.md, docs/ARCHITECTURE.md §5).
화면(web/screen/)은 C의 상태 서버가 제공하고, 화면 JS가 C의 /api/events를 직접 받는다.
여기서 하는 일은 브라우저 창을 띄우고, 그 창이 "멈춘 화면"으로 남지 않게 하는 것뿐이다:

    * C에 아직 연결할 수 없거나 페이지를 못 불러오면 -> 내장 빨간 화면 + 2초마다 다시 시도
      (페이지를 못 불러오면 화면 JS의 1초 끊김 감시도 돌지 않으므로 여기서 막는다)
    * 화면 프로세스가 죽으면 -> 다시 불러옴
    * Chromium --kiosk 대신 쓰는 실행기다. 둘 중 하나만 쓰면 된다.

Pi D 설치: sudo apt install -y python3-pyqt5 python3-pyqt5.qtwebengine fonts-noto-cjk
음성·신호등은 이 프로그램이 아니라 출력 프로그램이 맡는다: python -m psafe --config config/output_d.yaml
"""

import argparse
import functools
import os
import sys
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

# 라즈베리파이 QtWebEngine 흰 화면 방지: GPU 끄기 + 샌드박스 해제. PyQt5 WebEngine import 전에 설정해야 한다.
_FLAGS = ["--disable-gpu", "--disable-gpu-compositing", "--no-sandbox"]
_existing = os.environ.get("QTWEBENGINE_CHROMIUM_FLAGS", "")
os.environ["QTWEBENGINE_CHROMIUM_FLAGS"] = " ".join([_existing] + [f for f in _FLAGS if f not in _existing]).strip()
os.environ["QTWEBENGINE_DISABLE_SANDBOX"] = "1"

try:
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

# 페이지를 불러오지 못했을 때 보여 주는 화면. 초록이 남지 않게 항상 빨강 (UI_SCREEN §4 화면 규칙 2·3).
FALLBACK_HTML = """<!DOCTYPE html><html lang="ko"><head><meta charset="UTF-8"><style>
html,body{margin:0;height:100%;background:#160a0c;color:#fff;overflow:hidden;
font-family:"Noto Sans CJK KR","Noto Sans KR",sans-serif;display:flex;align-items:center;justify-content:center}
.b{text-align:center}.t{font-size:56px;font-weight:900;color:#ef4444}.m{font-size:24px;margin-top:16px;color:#e5e7eb}
.s{font-size:15px;margin-top:28px;color:#9ca3af;font-family:monospace}</style></head><body><div class="b">
<div class="t">확인할 수 없습니다</div><div class="m">판정 장치에 연결하는 중입니다. 잠시 기다려 주세요.</div>
<div class="s">%s</div></div></body></html>"""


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

        # 키는 페이지(웹 내용)로 가므로 keyPressEvent 대신 단축키로 등록한다.
        # 시연 모드의 숫자 키(1~6, 0)는 페이지 JS가 받는다.
        QShortcut(QKeySequence(Qt.Key_Escape), self, activated=self._quit, context=Qt.ApplicationShortcut)
        QShortcut(QKeySequence("Ctrl+R"), self, activated=self.reload_screen, context=Qt.ApplicationShortcut)

        self.reload_screen()

    def reload_screen(self) -> None:
        self._showing_fallback = False
        self.load(self.url)

    def _on_loaded(self, ok: bool) -> None:
        if self._showing_fallback:
            return
        if not ok:
            print(f"[kiosk] 화면을 불러오지 못함: {self.url.toString()} -> 빨간 화면, {RETRY_MS} ms 뒤 재시도")
            self._showing_fallback = True
            self.setHtml(FALLBACK_HTML % self.url.toString())
            self._retry.start()

    def _on_crash(self, status, code) -> None:
        print(f"[kiosk] 화면 프로세스 종료 (status={status}, code={code}) -> 다시 불러옴")
        self._showing_fallback = True
        self.setHtml(FALLBACK_HTML % "화면 다시 시작 중")
        self._retry.start()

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
