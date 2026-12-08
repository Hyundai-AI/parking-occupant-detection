"""안내 음성: 파일 이름·문구 표 (psafe.tools.make_voice)와 재생기 (psafe.ui.voice).

TTS 엔진 자체(Windows SAPI, edge-tts, espeak)는 CI에서 돌리지 않는다. 엔진 자리에 사인파를 쓰는 가짜
엔진을 넣어 저장·검사 흐름을 확인한다.
"""

import math
import shutil
import struct
import subprocess
import wave
from pathlib import Path

import pytest

from psafe.tools import make_voice
from psafe.ui.contract import FAILSAFE_VOICE
from psafe.ui.output_fsm import ANNOUNCE_VOICES, DEFAULT_LOOKS, GREETING_LOOK, INBOUND_GO_VOICE
from psafe.ui.voice import PLAYERS


def _sine(path: Path, secs=1.0, rate=22050, channels=1):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        frames = b"".join(struct.pack("<h", int(8000 * math.sin(i / 10))) * channels for i in range(int(rate * secs)))
        w.writeframes(frames)


def test_voice_texts_cover_every_name_the_system_plays():
    fsm_names = {look.voice for look in DEFAULT_LOOKS.values() if look.voice} | {INBOUND_GO_VOICE, GREETING_LOOK.voice}
    assert set(make_voice.ALL_TEXTS) == fsm_names | {FAILSAFE_VOICE} | set(ANNOUNCE_VOICES)
    assert not set(make_voice.VOICE_TEXTS) & set(make_voice.RECORDED_VOICES)


def test_every_voice_file_the_system_plays_is_in_the_repo():
    # D의 aplay가 재생할 단계 음성 파일이 저장소에 있고 재생 가능한 형식인지 (위저드 녹음 파일 포함).
    # 안내 음성(window_*)은 필요할 때 make_voice로 만든다
    root = Path(__file__).resolve().parents[2] / "assets" / "voice"
    names = {look.voice for look in DEFAULT_LOOKS.values() if look.voice} | {FAILSAFE_VOICE, INBOUND_GO_VOICE, GREETING_LOOK.voice}
    for name in names:
        ok, info = make_voice.check_wav(root / f"{name}.wav")
        assert ok, (name, info)


def test_default_run_does_not_overwrite_recorded_wizard_voices(tmp_path, monkeypatch):
    made = []
    monkeypatch.setitem(make_voice.ENGINES, "fake", lambda items, out, rate: (made.extend(items), [_sine(out / f"{n}.wav") for n in items], "fake")[2])
    monkeypatch.setattr("sys.argv", ["make_voice", "--engine", "fake", "--out", str(tmp_path)])
    assert make_voice.main() == 0
    assert set(made) == set(make_voice.VOICE_TEXTS)
    made.clear()
    monkeypatch.setattr("sys.argv", ["make_voice", "--engine", "fake", "--out", str(tmp_path), "--only", "warning"])
    assert make_voice.main() == 0 and made == ["warning"]


def test_make_voice_writes_playable_files(tmp_path, monkeypatch, capsys):
    def fake_engine(items, out, rate):
        for name in items:
            _sine(out / f"{name}.wav")
        return "fake"

    monkeypatch.setitem(make_voice.ENGINES, "fake", fake_engine)
    monkeypatch.setattr("sys.argv", ["make_voice", "--engine", "fake", "--out", str(tmp_path)])
    assert make_voice.main() == 0
    assert sorted(p.stem for p in tmp_path.glob("*.wav")) == sorted(make_voice.VOICE_TEXTS)
    assert "OK" in capsys.readouterr().out


def test_check_wav_rejects_broken_or_empty(tmp_path):
    (tmp_path / "x.wav").write_bytes(b"not a wav")
    assert not make_voice.check_wav(tmp_path / "x.wav")[0]
    _sine(tmp_path / "short.wav", secs=0.1)
    assert not make_voice.check_wav(tmp_path / "short.wav")[0]


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg 없음")
def test_to_pcm_converts_to_mono_22050(tmp_path):
    _sine(tmp_path / "in.wav", rate=44100, channels=2)
    make_voice._to_pcm(tmp_path / "in.wav", tmp_path / "out.wav")
    with wave.open(str(tmp_path / "out.wav")) as w:
        assert (w.getnchannels(), w.getframerate(), w.getsampwidth()) == (1, 22050, 2)


def test_winsound_player_is_registered_and_safe_without_file(tmp_path):
    p = PLAYERS.create("winsound", None, directory=str(tmp_path))
    p.play("idle")          # 파일 없음 -> 경고만, 예외 없음
    p.close()


def test_committed_voice_files_are_playable():
    """assets/voice/에 파일을 커밋했다면 Pi D의 aplay가 재생할 수 있는 형식이어야 한다."""
    voice_dir = Path(__file__).resolve().parents[2] / "assets" / "voice"
    files = list(voice_dir.glob("*.wav"))
    if not files:
        pytest.skip("assets/voice/*.wav 없음 (python -m psafe.tools.make_voice로 만든다)")
    for f in files:
        ok, info = make_voice.check_wav(f)
        assert ok, f"{f.name}: {info}"


def test_command_player_waits_for_previous_process_before_next(tmp_path):
    # 이전 aplay가 장치를 놓은 뒤 다음 aplay를 띄운다 (dmix 없는 장치에서 Device busy 방지)
    _sine(tmp_path / "a.wav"); _sine(tmp_path / "b.wav")
    p = PLAYERS.create("command", None, directory=str(tmp_path), command=["sh", "-c", "sleep 5", "player"])
    p.play("a")
    first = p._proc
    assert first.poll() is None
    p.play("b")
    assert first.poll() is not None                              # 새 음성 전에 이전 프로세스는 끝났다
    second = p._proc
    p.stop()
    assert second.poll() is not None and p._proc is None
    p.stop()                                                     # 두 번 멈춰도 문제 없음
    p.close()
