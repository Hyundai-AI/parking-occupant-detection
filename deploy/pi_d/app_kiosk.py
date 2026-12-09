"""출력 Pi(D) 실행기: 판정 Pi(C)의 판정에 맞춰 화면(터치스크린)·음성(USB 스피커)·신호등 LED(GPIO)를 함께 출력한다.

    python3 deploy/pi_d/app_kiosk.py --server http://<C 주소>:8080      (실기: 화면 + 음성 + LED)
    python3 deploy/pi_d/app_kiosk.py --server ... --no-output           (화면만. 음성은 따로 띄울 때)
    python3 deploy/pi_d/app_kiosk.py --demo --windowed                  (판정 Pi 없이 화면 시연)

화면과 음성은 같은 /api/events를 받아 같은 판정을 동시에 출력한다 (output_runner.py 설명 참고).
    화면          이 프로세스 (PyQt5 브라우저 창 -> C의 web/screen)
    음성·신호등   자식 프로세스 python -m psafe --config (config/output_d.yaml + 아래 옵션)

이 프로그램은 판정하지 않고, 상태도 갖지 않는다 (docs/UI_SCREEN.md, docs/ARCHITECTURE.md §5).
화면(web/screen/)은 C의 상태 서버가 제공하고, 화면 JS가 C의 /api/events를 직접 받는다.
여기서 하는 일은 브라우저 창을 띄우고, 그 창이 "멈춘 화면"으로 남지 않게 하는 것뿐이다:

    * C에 아직 연결할 수 없거나 페이지를 못 불러오면 -> 내장 빨간 화면 + 2초마다 다시 시도
      (페이지를 못 불러오면 화면 JS의 1초 끊김 감시도 돌지 않으므로 여기서 막는다)
    * 화면 프로세스가 죽으면 -> 다시 불러옴
    * 화면 JS가 멈추거나 얼면 -> 빨간 화면 + 다시 불러옴 (워치독)
      1초마다 페이지에 마지막 갱신 시각(PSafeScreen.renderAgeMs)을 묻는다. 답이 3초 넘게 없거나
      (JS가 얼어 있음) 마지막 갱신이 2초 넘게 지났으면(갱신 루프가 예외로 멈춤) 멈춘 화면으로 본다.
    * Chromium --kiosk 대신 쓰는 실행기다. 둘 중 하나만 쓰면 된다.

Pi D 설치: sudo apt install -y python3-pyqt5 python3-pyqt5.qtwebengine fonts-noto-cjk
음성·신호등 출력에 필요한 것: sudo apt install -y python3-numpy python3-yaml python3-gpiozero python3-lgpio alsa-utils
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

sys.path.insert(0, str(Path(__file__).resolve().parent))
from output_runner import (OutputProcess, RedHold, build_output_config, default_light,  # noqa: E402
                           default_voice_player, load_yaml, parse_pins)
from screens import ScreenInfo, pick_screen  # noqa: E402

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


def _stamp() -> str:
    from datetime import datetime
    return datetime.now().strftime("%H:%M:%S.%f")[:-3]


class _ScreenPage(QWebEnginePage):
    """화면 JS의 console 출력 중 [screen] 줄(화면이 바뀐 순간)과 오류를 시각과 함께 터미널에 남긴다."""

    def __init__(self, parent, timing: bool):
        super().__init__(parent)
        self.timing = timing

    def javaScriptConsoleMessage(self, level, message, line, source):
        if (self.timing and message.startswith("[screen]")) or level == QWebEnginePage.ErrorMessageLevel:
            print(f"{_stamp()} {message}", flush=True)


class KioskView(QWebEngineView):
    def __init__(self, url: str, windowed: bool, hide_cursor: bool, timing: bool = False):
        super().__init__()
        self.timing = timing
        self.setPage(_ScreenPage(self, timing))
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
        # 시연 모드의 숫자 키(1~7, 0)는 페이지 JS가 받는다.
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
        page = _ScreenPage(self, self.timing)       # --timing 기록을 유지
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
    p.add_argument("--demo", action="store_true", help="판정 Pi 없이 samples/로 시연 (키 1~7, 0)")
    p.add_argument("--demo-port", type=int, default=8090)
    p.add_argument("--debug", action="store_true", help="카메라별 상태 줄 표시 (?debug=1)")
    p.add_argument("--windowed", action="store_true", help="전체화면 대신 일반 창 (테스트용)")
    p.add_argument("--hide-cursor", action="store_true", help="마우스 커서 숨기기 (터치 전용)")
    p.add_argument("--screen", default=os.environ.get("PSAFE_KIOSK_SCREEN", ""),
                   help="띄울 화면: 비우면 기본 화면, touch=가장 작은 화면(7인치 터치스크린), 또는 출력 이름(예: DSI-1). "
                        "HDMI 복제(mirror.sh)를 켜면 run.sh가 터치스크린 이름을 넣는다")
    p.add_argument("--timing", action="store_true",
                   help="화면·음성·LED가 바뀐 시각을 출력 (python3 -m psafe.tools.sync_report 로그파일 로 시차 표)")
    p.add_argument("--no-output", action="store_true", help="음성·신호등 출력 프로그램을 띄우지 않음 (화면만)")
    p.add_argument("--output-config", default="config/output_d.yaml", help="출력 프로그램 기본 설정")
    p.add_argument("--voice", choices=["command", "winsound", "log"], default=default_voice_player(),
                   help="음성 재생기: command=aplay(Pi), winsound(Windows PC), log=소리 없이 로그만")
    p.add_argument("--voice-dir", default=None, help="음성 파일 폴더 (기본 assets/voice)")
    p.add_argument("--light", choices=["led", "mock"], default=default_light(),
                   help="신호등: led=Pi D GPIO LED(기본, Pi), mock=로그만(PC)")
    p.add_argument("--led-pins", default="17,27,22", help="LED BCM 핀 번호 빨강,노랑,초록 (기본 17,27,22)")
    p.add_argument("--permit-pin", type=int, default=None, help="모의 운행 허가 출력 핀 (릴레이 등, 선택)")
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

    output = None
    if args.demo or args.no_output:
        print(" - 음성·신호등: 끔" + (" (시연 모드는 판정 Pi가 없어 화면만)" if args.demo else ""))
    else:
        try:
            pins = parse_pins(args.led_pins)
            cfg = build_output_config(load_yaml(args.output_config), args.server, args.voice, args.voice_dir,
                                      args.light, pins, args.permit_pin)
            output = OutputProcess(cfg, red_hold=RedHold(pins) if args.light == "led" else None)
            light = {"led": f"GPIO LED 빨강{pins['red']} 노랑{pins['yellow']} 초록{pins['green']}",
                     "mock": "LED 로그만"}[args.light]
            print(f" - 음성: {args.voice}  /  신호등: {light}")
        except (ImportError, OSError, KeyError, ValueError) as e:
            print(f"[kiosk] 음성·신호등 출력을 시작할 수 없음 ({e}). 화면만 띄웁니다.")
            print("        Pi: sudo apt install -y python3-numpy python3-yaml python3-gpiozero python3-lgpio")

    # PyQt5는 Qt 이벤트 처리 중 잡히지 않은 예외가 나면 프로그램을 통째로 끝낸다(Aborted).
    # 키오스크는 화면이 꺼지는 것보다 로그를 남기고 계속 도는 편이 낫다 (빨간 화면·재시도 경로 유지).
    def _log_exception(kind, value, tb):
        import traceback
        print("[kiosk] 처리되지 않은 예외 (계속 실행):", "".join(traceback.format_exception(kind, value, tb)))
    sys.excepthook = _log_exception

    app = QApplication([sys.argv[0], *qt_args, *_FLAGS])
    # pkill 등 SIGTERM에도 정상 종료 경로(aboutToQuit -> 출력 프로그램 정리)를 타게 한다.
    # 파이썬 신호 처리가 돌 수 있게 Qt 이벤트 루프를 주기적으로 깨운다.
    import signal as _signal
    _signal.signal(_signal.SIGTERM, lambda *_: app.quit())
    _wake = QTimer(interval=300, timeout=lambda: None)
    _wake.start()
    if output is not None:
        output.poll()                                           # 바로 시작
        watchdog = QTimer(interval=500, timeout=output.poll)    # 죽으면 3초 뒤 다시 띄움
        watchdog.start()
        app.aboutToQuit.connect(output.stop)
    view = KioskView(url, args.windowed, args.hide_cursor, args.timing)
    qscreens = app.screens()
    idx = pick_screen([ScreenInfo(s.name(), s.geometry().width(), s.geometry().height()) for s in qscreens], args.screen)
    target = qscreens[idx] if idx is not None else app.primaryScreen()
    screen = target.geometry()
    if idx is not None:
        # 터치스크린(기본 화면이 아닐 수 있음)에 띄운다: 위치를 그 화면으로 옮기고, 전체화면 요청도 그 화면에 하게 한다
        view.setGeometry(screen)
        view.winId()                                    # 창 핸들을 만들어야 windowHandle()이 생긴다
        if view.windowHandle() is not None:
            view.windowHandle().setScreen(target)
    names = ", ".join(f"{s.name()} {s.geometry().width()}x{s.geometry().height()}" for s in qscreens)
    print(f" - 디스플레이: {target.name()} {screen.width()} x {screen.height()}  (전체: {names}, Qt {app.platformName()})")
    if args.windowed:
        view.resize(int(screen.width() * 0.8), int(screen.height() * 0.8))
        view.show()
    else:
        view.resize(screen.width(), screen.height())
        view.showFullScreen()
    return app.exec_()


if __name__ == "__main__":
    sys.exit(main())
