"""안내 음성 파일 만들기 (TTS). 출력 Pi(D)가 재생할 assets/voice/<이름>.wav를 만든다.

    python -m psafe.tools.make_voice                    Windows: 내장 한국어 음성(SAPI, 오프라인)
    python -m psafe.tools.make_voice --engine edge      Microsoft 신경망 음성 (인터넷 + pip install edge-tts + ffmpeg)
    python -m psafe.tools.make_voice --engine espeak    Linux·Pi: espeak-ng (오프라인, 기계음)
    python -m psafe.tools.make_voice --list             문구만 보기

무엇을 "언제" 말할지는 판정 Pi(C)의 출력 FSM이 정한다 (voice.name, voice.seq). 이 도구는 그 이름에
해당하는 녹음 파일만 만든다. 이름은 코드에 고정되어 있으므로 바꾸지 않는다:
    confirmed · checking · occupied · blocked · unknown   <- ui/output_fsm.py DEFAULT_LOOKS의 voice
    link_lost                                        <- ui/contract.py FAILSAFE_VOICE (D가 C와 끊겼을 때)

출력 형식: WAV, PCM 16-bit, mono, 22050 Hz (Pi D의 aplay가 그대로 재생). 문구는 DEC-006 확정 전 초안이다.
문구를 바꾸면 이 파일의 VOICE_TEXTS만 고치고 다시 만든다. 화면 문구와 맞출 것 (docs/UI_SCREEN.md §3.2).
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

# 이름 -> 문구. tests/ui/test_voice.py가 출력 FSM·D가 쓰는 이름과 빠짐없이 맞는지 검사한다.
VOICE_TEXTS: dict[str, str] = {
    "confirmed": "차량 내부 확인이 끝났습니다.",
    "checking": "확인 중입니다. 잠시만 기다려 주세요.",
    "occupied": "차량 안에 사람이 있습니다. 차량 내부를 확인해 주세요.",
    "blocked": "운행할 수 없습니다. 차량 안에 사람이 있습니다. 관리자를 기다려 주세요.",
    "unknown": "차량 내부를 확인할 수 없습니다. 잠시 기다려 주세요.",   # 자동 모드 UNKNOWN
    "link_lost": "시스템 연결이 끊겼습니다. 확인할 수 없습니다. 관리자에게 문의해 주세요.",
    # 진입 확인 안내 (output_fsm.ANNOUNCE_VOICES, 확장 전용)
    "window_down": "차 안을 확인합니다. 창문을 모두 내려 주세요.",
    "window_up_exit": "확인되었습니다. 창문을 올리고 시동을 끈 뒤 내려 주세요.",
}

# 위저드 단계 음성 (2026-12-04 흐름, ui/output_fsm.py DEFAULT_LOOKS). 팀이 만든 녹음 파일을 그대로 쓴다.
# 기본 실행에서는 다시 만들지 않는다 (녹음을 덮어쓰지 않게). 문구는 참고용 (파일과 다르면 파일이 기준):
# 고쳐서 다시 만들 때만  python -m psafe.tools.make_voice --only welcome analysis ...
RECORDED_VOICES: dict[str, str] = {
    "welcome": "안녕하세요. 기계식 주차 시스템 내 잔류 인원을 감지하는 멈춰 솔루션입니다.",
    "analysis": "잔류인원 감지 AI 분석중입니다. 잠시만 기다려주십시오.",
    "safe": "사람이 감지되지 않았습니다! 승강기 이용이 가능합니다!",
    "inbound_car_num": "차량 번호를 입력해주십시오.",
    "inbound": "입고를 진행합니다.",
    # 사람 감지 경고 화면(WARNING, [하차했습니다] 버튼이 함께 있음)에서 재생한다
    "warning": "입고 전 모든 사람의 하차를 확인해주십시오. 확인 후 단말기에 버튼을 눌러주세요.",
    # q1(하차 확인 질문)은 2026-12-08에 화면을 WARNING으로 합치면서 더 이상 재생하지 않는다 (assets/voice/q1.wav는 남겨 둠)
    "manager": "관리자 호출 안내 (호출중 화면에서 재생)",
}
ALL_TEXTS: dict[str, str] = {**VOICE_TEXTS, **RECORDED_VOICES}

SAMPLE_RATE = 22050
EDGE_VOICE = "ko-KR-SunHiNeural"

# Windows PowerShell 5.1 + System.Speech. 문구는 UTF-8 JSON으로 넘긴다 (명령줄 한글 인코딩 문제를 피함).
# 스크립트는 ASCII만 쓴다 (PowerShell 5.1은 BOM 없는 UTF-8 스크립트를 잘못 읽는다).
_SAPI_PS1 = r"""
param([string]$Json, [string]$OutDir, [int]$Rate)
Add-Type -AssemblyName System.Speech
$items = Get-Content -Raw -Encoding UTF8 $Json | ConvertFrom-Json
$s = New-Object System.Speech.Synthesis.SpeechSynthesizer
$v = $s.GetInstalledVoices() | Where-Object { $_.Enabled -and $_.VoiceInfo.Culture.Name -eq 'ko-KR' } | Select-Object -First 1
if (-not $v) { [Console]::Error.WriteLine('NO_KOREAN_VOICE'); exit 3 }
$s.SelectVoice($v.VoiceInfo.Name)
$s.Rate = $Rate
$fmt = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(22050,
    [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, [System.Speech.AudioFormat.AudioChannel]::Mono)
foreach ($it in $items) {
    $s.SetOutputToWaveFile((Join-Path $OutDir ($it.name + '.wav')), $fmt)
    $s.Speak($it.text)
    $s.SetOutputToNull()
}
Write-Output ('VOICE=' + $v.VoiceInfo.Name)
$s.Dispose()
"""


class VoiceError(RuntimeError):
    pass


def make_sapi(items: dict[str, str], out: Path, rate: int) -> str:
    if os.name != "nt":
        raise VoiceError("sapi 엔진은 Windows에서만 됩니다. Pi·Linux는 --engine espeak, 또는 Windows PC에서 만든 파일을 복사하세요.")
    with tempfile.TemporaryDirectory() as tmp:
        ps1, js = Path(tmp) / "tts.ps1", Path(tmp) / "items.json"
        ps1.write_text(_SAPI_PS1, encoding="ascii")
        js.write_text(json.dumps([{"name": k, "text": v} for k, v in items.items()], ensure_ascii=False),
                      encoding="utf-8")
        r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps1),
                            "-Json", str(js), "-OutDir", str(out.resolve()), "-Rate", str(rate)],
                           capture_output=True, text=True)
    if r.returncode == 3 or "NO_KOREAN_VOICE" in r.stderr:
        raise VoiceError("한국어 음성이 설치되어 있지 않습니다. Windows 설정 > 시간 및 언어 > 언어 > 한국어 > "
                         "'음성' 기능을 설치하거나, --engine edge를 쓰세요.")
    if r.returncode != 0:
        raise VoiceError(f"PowerShell 실패 ({r.returncode}): {r.stderr.strip()[:500]}")
    return next((line[6:] for line in r.stdout.splitlines() if line.startswith("VOICE=")), "Windows 한국어 음성")


def make_espeak(items: dict[str, str], out: Path, rate: int) -> str:
    exe = shutil.which("espeak-ng") or shutil.which("espeak")
    if not exe:
        raise VoiceError("espeak-ng가 없습니다: sudo apt install -y espeak-ng")
    for name, text in items.items():
        raw = out / f"{name}.raw.wav"
        subprocess.run([exe, "-v", "ko", "-s", str(160 + rate * 10), "-w", str(raw), text], check=True)
        _to_pcm(raw, out / f"{name}.wav")
        raw.unlink(missing_ok=True)
    return f"espeak-ng ({Path(exe).name}, ko)"


def make_edge(items: dict[str, str], out: Path, rate: int) -> str:
    try:
        import edge_tts  # noqa: F401
    except ImportError:
        raise VoiceError("edge-tts가 없습니다: pip install edge-tts") from None
    if not shutil.which("ffmpeg"):
        raise VoiceError("mp3 -> wav 변환에 ffmpeg가 필요합니다 (Windows: winget install Gyan.FFmpeg)")
    for name, text in items.items():
        mp3 = out / f"{name}.mp3"
        r = subprocess.run([sys.executable, "-m", "edge_tts", "--voice", EDGE_VOICE, f"--rate={rate * 10:+d}%",
                            "--text", text, "--write-media", str(mp3)], capture_output=True, text=True)
        if r.returncode != 0:
            raise VoiceError(f"edge-tts 실패 (인터넷 연결 확인): {r.stderr.strip()[:300]}")
        _to_pcm(mp3, out / f"{name}.wav")
        mp3.unlink(missing_ok=True)
    return f"edge-tts {EDGE_VOICE}"


def _to_pcm(src: Path, dst: Path) -> None:
    """아무 오디오 -> WAV PCM 16-bit mono 22050 Hz. ffmpeg가 없으면 이미 그 형식이라고 보고 이름만 바꾼다."""
    if shutil.which("ffmpeg"):
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), "-ac", "1", "-ar", str(SAMPLE_RATE),
                        "-sample_fmt", "s16", str(dst)], check=True)
    else:
        src.replace(dst)


ENGINES = {"sapi": make_sapi, "espeak": make_espeak, "edge": make_edge}


def check_wav(path: Path) -> tuple[bool, str]:
    """Pi D의 aplay로 재생할 수 있는 형식인지. (통과 여부, 설명)"""
    try:
        with wave.open(str(path), "rb") as w:
            ch, width, rate, frames = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()
    except (wave.Error, EOFError, OSError) as e:
        return False, f"WAV가 아님 ({e})"
    secs = frames / rate if rate else 0
    ok = width == 2 and ch in (1, 2) and secs > 0.3
    return ok, f"{rate} Hz, {ch} ch, {width * 8} bit, {secs:.1f} s"


def main() -> int:
    p = argparse.ArgumentParser(description="안내 음성 wav 만들기")
    p.add_argument("--engine", choices=sorted(ENGINES), default="sapi" if os.name == "nt" else "espeak")
    p.add_argument("--out", default="assets/voice", help="저장 폴더 (기본 assets/voice, 저장소 폴더 기준)")
    p.add_argument("--rate", type=int, default=0, help="말 빠르기 -5(느림) ~ 5(빠름). 고령자 안내는 0 또는 -1 권장")
    p.add_argument("--only", nargs="*", choices=sorted(ALL_TEXTS),
                   help="일부만 다시 만들기 (위저드 녹음 파일 welcome·analysis·…는 이 옵션으로만)")
    p.add_argument("--list", action="store_true", help="문구만 출력")
    args = p.parse_args()

    if args.only:
        items = {k: v for k, v in ALL_TEXTS.items() if k in args.only}
    else:
        items = dict(VOICE_TEXTS) if not args.list else dict(ALL_TEXTS)
    if args.list:
        for k, v in items.items():
            print(f"{k + '.wav':14s} {v}")
        return 0

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    try:
        voice = ENGINES[args.engine](items, out, max(-5, min(5, args.rate)))
    except (VoiceError, subprocess.CalledProcessError) as e:
        print(f"[오류] {e}")
        return 1

    print(f"음성: {voice}  ->  {out}/")
    bad = 0
    for name, text in items.items():
        ok, info = check_wav(out / f"{name}.wav")
        bad += not ok
        print(f"  {'OK ' if ok else '!! '} {name + '.wav':14s} {info:32s} {text}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
