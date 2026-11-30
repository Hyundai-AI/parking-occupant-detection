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
from psafe.ui.output_fsm import DEFAULT_LOOKS
from psafe.ui.voice import PLAYERS


def _sine(path: Path, secs=1.0, rate=22050, channels=1):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        frames = b"".join(struct.pack("<h", int(8000 * math.sin(i / 10))) * channels for i in range(int(rate * secs)))
        w.writeframes(frames)


def test_voice_texts_cover_every_name_the_system_plays():
    fsm_names = {look.voice for look in DEFAULT_LOOKS.values() if look.voice}
    assert set(make_voice.VOICE_TEXTS) == fsm_names | {FAILSAFE_VOICE}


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


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg 없음")
def test_make_loud_raises_level_and_keeps_headroom(tmp_path):
    f = tmp_path / "quiet.wav"
    with wave.open(str(f), "wb") as w:                    # 조용한 말소리 흉내: 300 Hz + 1 kHz, 작은 진폭
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(22050)
        w.writeframes(b"".join(struct.pack("<h", int(1500 * (math.sin(i * 0.0855) + math.sin(i * 0.285))))
                               for i in range(22050 * 2)))
    before, after = make_voice.make_loud(f, -11.0)
    assert after - before > 6                              # 확실히 커짐
    import array
    with wave.open(str(f)) as w:
        peak = max(abs(x) for x in array.array("h", w.readframes(w.getnframes())))
    assert peak <= 32767 * 0.85                            # 피크 제한 (찢어지지 않게)
    assert make_voice.make_loud(f, -11.0)[0] == make_voice.make_loud(f, -11.0)[1]   # 두 번 다듬지 않음
