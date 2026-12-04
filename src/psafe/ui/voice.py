"""음성 재생기 (Pi D). 출력 프로그램의 음성 출력(VoiceSink)이 쓴다.

녹음 파일 이름(contract.Voice.name)만 받아 재생한다. 무엇을 언제 말할지는 C의 출력 FSM이 정한다.

    log       재생하지 않고 로그만 남긴다 (개발 PC · 테스트)
    command   외부 명령으로 재생한다. 기본: aplay -q <directory>/<name>.wav   (Pi D 실기)
              새 음성이 오면 재생 중인 이전 음성을 끊는다 (지금 상태가 더 중요하다)
    winsound  Windows 내장 재생 (개발 PC에서 소리로 확인할 때). 새 음성이 오면 이전 음성을 끊는다

음성 파일 만들기: python -m psafe.tools.make_voice  (assets/voice/<name>.wav)
"""

import logging
import subprocess
from abc import ABC, abstractmethod
from pathlib import Path

from psafe.common.registry import Registry

log = logging.getLogger("psafe.ui.voice")

STOP_WAIT_S = 0.3        # 이전 음성 프로세스가 끝나기를 기다리는 최대 시간 (하트비트 200 ms 루프를 오래 막지 않게)


class Player(ABC):
    @abstractmethod
    def play(self, name: str) -> None:
        """막히지 않아야 한다 (하트비트 루프에서 호출된다)."""

    def stop(self) -> None:
        """재생 중인 음성을 멈춘다 (없으면 아무것도 하지 않는다)."""

    def close(self) -> None: ...


PLAYERS: Registry[Player] = Registry("voice player")


@PLAYERS.register("log")
class LogPlayer(Player):
    def __init__(self):
        self.played: list[str | None] = []      # None = 멈춤

    def play(self, name: str) -> None:
        self.played.append(name)
        log.info("voice: %s", name)

    def stop(self) -> None:
        self.played.append(None)
        log.info("voice: (stop)")


@PLAYERS.register("command")
class CommandPlayer(Player):
    def __init__(self, directory: str = "assets/voice", command: list[str] | None = None, ext: str = ".wav"):
        self.directory = Path(directory)
        self.command = list(command or ["aplay", "-q"])
        self.ext = ext
        self._proc: subprocess.Popen | None = None

    def play(self, name: str) -> None:
        path = self.directory / f"{name}{self.ext}"
        if not path.is_file():
            log.warning("voice file missing: %s", path)
            return
        self._stop()
        try:
            self._proc = subprocess.Popen([*self.command, str(path)],
                                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            log.info("voice: %s", name)
        except OSError as e:
            log.warning("voice player failed (%s): %s", self.command[0], e)

    def _stop(self) -> None:
        p, self._proc = self._proc, None
        if p is None or p.poll() is not None:
            return
        p.terminate()
        # 이전 aplay가 사운드 장치를 놓을 때까지 잠깐 기다린다. 기다리지 않으면 장치를 혼자 쓰는 구성(dmix 없는
        # USB 스피커 등)에서 새 aplay가 "Device or resource busy"로 조용히 실패할 수 있다. aplay는 보통 수십 ms
        try:
            p.wait(timeout=STOP_WAIT_S)
        except subprocess.TimeoutExpired:
            p.kill()
            log.warning("voice player did not stop in %.1f s -> killed", STOP_WAIT_S)

    def stop(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            log.info("voice: (stop)")
        self._stop()

    def close(self) -> None:
        self._stop()


@PLAYERS.register("winsound")
class WinsoundPlayer(Player):
    """개발 PC(Windows)에서 소리로 확인하는 재생기. 비동기로 재생하므로 하트비트를 막지 않는다."""

    def __init__(self, directory: str = "assets/voice", ext: str = ".wav"):
        self.directory = Path(directory)
        self.ext = ext

    def play(self, name: str) -> None:
        path = self.directory / f"{name}{self.ext}"
        if not path.is_file():
            log.warning("voice file missing: %s", path)
            return
        try:
            import winsound
        except ImportError:
            log.warning("winsound player는 Windows에서만 됩니다 (Pi는 player: command)")
            return
        # SND_ASYNC: 새 소리가 이전 소리를 끊고 바로 시작한다
        winsound.PlaySound(str(path), winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
        log.info("voice: %s", name)

    def stop(self) -> None:
        self.close()

    def close(self) -> None:
        try:
            import winsound
            winsound.PlaySound(None, 0)          # 재생 중인 소리 멈춤
        except (ImportError, RuntimeError):
            pass
