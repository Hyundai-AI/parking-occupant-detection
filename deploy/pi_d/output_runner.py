"""출력 Pi(D): 화면 실행기(app_kiosk.py)가 음성·신호등(LED) 출력 프로그램을 함께 띄우고 지키는 부분.

    python -m psafe --config <설정>     <- 이것을 자식 프로세스로 실행한다 (판정하지 않음)

화면과 음성이 "같은 판정"을 "같은 때" 내보내는 이유:
    * 둘 다 판정 Pi(C)의 같은 /api/events(상태 JSON v1)를 받는다. 무엇을 보여 주고 말할지는 C가 정한다.
      화면은 display 블록을, 음성은 voice 블록(voice.seq가 바뀔 때 1번)을 그대로 출력한다.
    * 받는 즉시 출력한다: 화면은 메시지를 받자마자 다시 그리고, 출력 프로그램은 하트비트(heartbeat_ms)마다
      최신 메시지를 출력한다. 그래서 둘의 차이는 하트비트 한 번(기본 200 ms) 이내다.
    * 연결이 끊기면 둘 다 1초 뒤 스스로 빨강 + "연결이 끊겼습니다"로 바뀐다 (각자 1초 끊김 감시).

이 모듈은 PyQt5 없이 import된다 (테스트·PC에서 따로 쓸 수 있게).
"""

import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
RESTART_DELAY_S = 3.0


def default_voice_player() -> str:
    return "winsound" if os.name == "nt" else "command"


def default_light() -> str:
    return "led" if sys.platform.startswith("linux") else "mock"


def build_output_config(base: dict, server: str, voice_player: str | None = None,
                        voice_dir: str | None = None, light: str | None = None,
                        led_pins: dict[str, int] | None = None, permit_pin: int | None = None,
                        light_port: str | None = None) -> dict:
    """config/output_d.yaml 내용 + 실행 옵션 -> 출력 프로그램 설정.

    server는 화면 실행기의 --server와 같은 값을 쓴다 (화면과 음성이 서로 다른 C를 보는 일이 없게).
    light: led(Pi D GPIO, gpiozero) | mock(LED를 로그로) | esp32(시리얼, light_port 필요) | None(설정 그대로)
    """
    cfg = {k: (dict(v) if isinstance(v, dict) else v) for k, v in base.items()}
    client = dict(cfg.get("output_client") or {})
    client["server"] = server.rstrip("/")
    cfg["output_client"] = client

    sinks = []
    for s in cfg.get("sinks") or []:
        s = {"name": s["name"], "options": dict(s.get("options") or {})}
        if s["name"] == "voice" and (voice_player or voice_dir):
            inner = dict(s["options"].get("options") or {})
            player = voice_player or s["options"].get("player", "log")
            if voice_dir:
                inner["directory"] = voice_dir
            if player != "log":
                inner.setdefault("directory", str(REPO / "assets" / "voice"))
            s["options"] = {"player": player, "options": inner if player != "log" else {}}
        if light is not None and s["name"] in ("led", "light"):
            continue                           # 아래에서 신호등을 새로 넣는다 (LED·ESP32 중 하나만)
        sinks.append(s)
    if light is not None:
        sinks.insert(0, _light_sink(light, base, led_pins, permit_pin, light_port))
    cfg["sinks"] = sinks
    return cfg


def _light_sink(light: str, base: dict, led_pins, permit_pin, light_port) -> dict:
    if light == "esp32":
        if not light_port:
            raise ValueError("--light esp32에는 --light-port가 필요합니다 (예: /dev/ttyUSB0)")
        return {"name": "light", "options": {"output": "serial", "options": {"port": light_port}}}
    if light not in ("led", "mock"):
        raise ValueError(f"light는 led · mock · esp32 중 하나: {light!r}")
    old = next((dict(x.get("options") or {}) for x in base.get("sinks") or [] if x.get("name") == "led"), {})
    old["backend"] = "gpiozero" if light == "led" else "mock"
    if led_pins:
        old["pins"] = dict(led_pins)
    if permit_pin is not None:
        old["permit_pin"] = permit_pin
    return {"name": "led", "options": old}


def parse_pins(text: str) -> dict[str, int]:
    """'17,27,22' -> {red: 17, yellow: 27, green: 22} (빨강, 노랑, 초록 순서, BCM 번호)."""
    parts = [int(x) for x in text.replace(" ", "").split(",")]
    if len(parts) != 3:
        raise ValueError(f"LED 핀은 빨강,노랑,초록 3개: {text!r}")
    return dict(zip(("red", "yellow", "green"), parts))


class RedHold:
    """출력 프로그램이 죽어 있는 동안 실행기가 LED 핀을 잡고 빨강을 켜 둔다 (ESP32 워치독 대신).

    출력 프로그램을 다시 띄우기 직전에 놓는다 (같은 핀을 두 프로세스가 잡을 수 없으므로).
    gpiozero가 없거나(PC) 핀을 잡지 못하면 아무것도 하지 않는다.
    """

    def __init__(self, pins: dict[str, int], active_high: bool = True, log=print):
        self.pins, self.active_high, self.log = pins, active_high, log
        self._leds = None

    def hold(self) -> None:
        if self._leds is not None:
            return
        try:
            from gpiozero import LED
            self._leds = {c: LED(p, active_high=self.active_high, initial_value=False) for c, p in self.pins.items()}
            self._leds["red"].on()
            self.log("[output] 출력 프로그램이 멈춘 동안 신호등 빨강 유지")
        except Exception as e:                  # noqa: BLE001  gpiozero 없음, 핀 사용 중 등
            self.log(f"[output] 빨강 유지 실패 ({e})")
            self._leds = None

    def release(self) -> None:
        if self._leds is not None:
            for led in self._leds.values():
                try:
                    led.close()
                except Exception:               # noqa: BLE001
                    pass
            self._leds = None


def _die_with_parent() -> None:
    """Linux: 화면 실행기가 어떻게 죽든(kill 포함) 자식도 같이 끝나게 한다. 음성이 둘이 되는 일을 막는다."""
    # 셸에서 &로 띄우면 SIGINT가 '무시'로 물려받아진다. 그러면 Ctrl+C·정상 종료 신호가 안 먹으므로 기본값으로 되돌린다.
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    try:
        import ctypes
        libc = ctypes.CDLL("libc.so.6", use_errno=True)
        libc.prctl(1, signal.SIGINT)           # PR_SET_PDEATHSIG: Ctrl+C처럼 끝나 LED를 빨강으로 정리한다
    except OSError:
        pass


class OutputProcess:
    """출력 프로그램 자식 프로세스. 죽으면 RESTART_DELAY_S 뒤 다시 띄운다. poll()을 주기적으로 부른다."""

    def __init__(self, config: dict, python: str = sys.executable, log=print, stdout=None,
                 red_hold: "RedHold | None" = None):
        import yaml                            # Pi: sudo apt install python3-yaml (psafe 기본 의존성)
        fd, self.config_path = tempfile.mkstemp(prefix="psafe_output_d_", suffix=".yaml")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            yaml.safe_dump(config, f, allow_unicode=True, sort_keys=False)
        self.cmd = [python, "-m", "psafe", "--config", self.config_path]
        self.log = log
        self.stdout = stdout                   # None = 화면 실행기와 같은 출력(로그 파일)
        self.red_hold = red_hold
        self.proc: subprocess.Popen | None = None
        self.restarts = 0
        self._next_start = 0.0
        self._stopped = False

    def start(self) -> None:
        if self.red_hold is not None:
            self.red_hold.release()            # 핀을 출력 프로그램에 넘긴다 (출력 프로그램은 빨강부터 켠다)
        env = dict(os.environ)
        src = str(REPO / "src")                 # pip install -e . 없이도 psafe를 찾게
        env["PYTHONPATH"] = src + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        kw = {"preexec_fn": _die_with_parent} if sys.platform.startswith("linux") else {}
        self.proc = subprocess.Popen(self.cmd, cwd=str(REPO), env=env, stdout=self.stdout,
                                     stderr=subprocess.STDOUT if self.stdout else None, **kw)
        self.log(f"[output] 음성·신호등 출력 프로그램 시작 (pid {self.proc.pid})")

    def poll(self) -> None:
        if self._stopped:
            return
        if self.proc is None:
            if time.monotonic() >= self._next_start:
                self.start()
            return
        code = self.proc.poll()
        if code is not None:
            self.log(f"[output] 출력 프로그램 종료 (code {code}) -> {RESTART_DELAY_S:.0f}초 뒤 다시 시작")
            self.proc = None
            self.restarts += 1
            if self.red_hold is not None:
                self.red_hold.hold()
            self._next_start = time.monotonic() + RESTART_DELAY_S

    def stop(self, timeout: float = 3.0) -> None:
        self._stopped = True
        p, self.proc = self.proc, None
        if p is not None and p.poll() is None:
            # Ctrl+C와 같은 신호: 출력 프로그램이 신호등에 빨강을 보내고 정리한 뒤 끝난다
            if os.name == "nt":
                p.terminate()
            else:
                p.send_signal(signal.SIGINT)
            try:
                p.wait(timeout)
            except subprocess.TimeoutExpired:
                p.kill()
        if self.red_hold is not None:
            self.red_hold.release()
        try:
            os.unlink(self.config_path)
        except OSError:
            pass
        self.log("[output] 출력 프로그램 정지")


def load_yaml(path: str) -> dict:
    import yaml
    p = Path(path)
    if not p.is_absolute():
        p = REPO / p
    with open(p, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}
