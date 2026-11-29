"""출력 Pi(D): 화면 실행기(app_kiosk.py)가 음성·신호등 출력 프로그램을 함께 띄우고 지키는 부분.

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


def build_output_config(base: dict, server: str, voice_player: str | None = None,
                        voice_dir: str | None = None, light_port: str | None = None) -> dict:
    """config/output_d.yaml 내용 + 실행 옵션 -> 출력 프로그램 설정.

    server는 화면 실행기의 --server와 같은 값을 쓴다 (화면과 음성이 서로 다른 C를 보는 일이 없게).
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
        if s["name"] == "light" and light_port:
            s["options"] = {"output": "serial", "options": {"port": light_port}}
        sinks.append(s)
    cfg["sinks"] = sinks
    return cfg


def _die_with_parent() -> None:
    """Linux: 화면 실행기가 어떻게 죽든(kill 포함) 자식도 같이 끝나게 한다. 음성이 둘이 되는 일을 막는다."""
    try:
        import ctypes
        libc = ctypes.CDLL("libc.so.6", use_errno=True)
        libc.prctl(1, signal.SIGTERM)          # PR_SET_PDEATHSIG
    except OSError:
        pass


class OutputProcess:
    """출력 프로그램 자식 프로세스. 죽으면 RESTART_DELAY_S 뒤 다시 띄운다. poll()을 주기적으로 부른다."""

    def __init__(self, config: dict, python: str = sys.executable, log=print, stdout=None):
        import yaml                            # Pi: sudo apt install python3-yaml (psafe 기본 의존성)
        fd, self.config_path = tempfile.mkstemp(prefix="psafe_output_d_", suffix=".yaml")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            yaml.safe_dump(config, f, allow_unicode=True, sort_keys=False)
        self.cmd = [python, "-m", "psafe", "--config", self.config_path]
        self.log = log
        self.stdout = stdout                   # None = 화면 실행기와 같은 출력(로그 파일)
        self.proc: subprocess.Popen | None = None
        self.restarts = 0
        self._next_start = 0.0
        self._stopped = False

    def start(self) -> None:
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
