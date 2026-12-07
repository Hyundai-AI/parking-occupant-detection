"""Pi 위에서 음성 출력을 미리 점검한다 (실제 스피커로 소리가 난다).

    D (스피커가 달린 Pi):  python -m psafe.tools.voice_check            파일 검사 + 하나씩 재생 + 끊고 바로 다음 재생
    C (판정 Pi):           python -m psafe.tools.voice_check --hold     위저드가 기다릴 음성 길이만 출력 (소리 없음)
    소리 없이 파일만:       python -m psafe.tools.voice_check --dry

D의 출력 프로그램과 같은 재생기(ui/voice.py CommandPlayer, 기본 aplay -q)를 쓴다. 마지막 줄이 "OK"면
현장 흐름에서 쓰는 음성을 모두 재생할 수 있고, 재생 중인 음성을 끊고 바로 다음 음성을 낼 수 있다.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import time
import wave
from pathlib import Path

from psafe.tools.make_voice import check_wav
from psafe.ui.contract import FAILSAFE_VOICE
from psafe.ui.output_fsm import DEFAULT_LOOKS, GREETING_LOOK, INBOUND_GO_VOICE, WIZARD_OUT_STATES, OutState
from psafe.ui.voice import CommandPlayer

REPO = Path(__file__).resolve().parents[3]


def wizard_voices() -> list[tuple[str, str]]:
    """(위저드 단계, 음성 이름) 흐름 순서. 음성 없는 단계는 빠진다."""
    order = ["ANALYZING", "SAFE", "INBOUND", "WARNING", "Q1", "ALERT", "MANAGER", "STANDBY"]
    assert set(order) == WIZARD_OUT_STATES
    out = [(s, DEFAULT_LOOKS[OutState(s)].voice) for s in order if DEFAULT_LOOKS[OutState(s)].voice]
    i = next(k for k, (s, _) in enumerate(out) if s == "INBOUND") + 1
    out.insert(i, ("INBOUND(입고)", INBOUND_GO_VOICE))          # 번호 입력 뒤 입고 진행
    out.insert(0, ("STANDBY(인사)", GREETING_LOOK.voice))       # 터치 1 뒤 인사 화면 (같은 STANDBY 단계)
    return out


def duration(path: Path) -> float:
    with wave.open(str(path), "rb") as w:
        return w.getnframes() / float(w.getframerate())


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="음성 출력 점검")
    p.add_argument("--dir", default=str(REPO / "assets" / "voice"), help="음성 폴더 (기본 저장소의 assets/voice)")
    p.add_argument("--command", nargs="+", default=["aplay", "-q"], help="재생 명령 (기본 aplay -q)")
    p.add_argument("--dry", action="store_true", help="소리 없이 파일만 검사")
    p.add_argument("--hold", action="store_true", help="C: 위저드 자동 전환이 기다릴 음성 길이만 출력")
    args = p.parse_args(argv)
    root = Path(args.dir)
    bad = 0

    print(f"음성 폴더: {root}")
    names = wizard_voices() + [("(연결 끊김)", FAILSAFE_VOICE)]
    for step, name in names:
        f = root / f"{name}.wav"
        ok, info = check_wav(f)
        bad += not ok
        print(f"  {'OK ' if ok else '!! '} {step:13s} {name + '.wav':15s} {info}")
    if bad:
        print(f"!! 재생할 수 없는 파일 {bad}개 (assets/voice를 확인)")
        return 1

    if args.hold:
        from psafe.hub.runner import wizard_voice_hold
        hold = wizard_voice_hold(str(root))
        print("위저드 자동 전환 대기 (시간 설정과 이 값 중 긴 쪽):")
        for s, t in hold.items():
            print(f"  {getattr(s, 'value', s):13s} {t:.2f} s")
        print("OK")
        return 0
    if args.dry:
        print("OK (파일만 검사)")
        return 0

    exe = shutil.which(args.command[0])
    if exe is None:
        print(f"!! 재생 명령 '{args.command[0]}'이 없습니다. Pi OS: sudo apt install alsa-utils")
        return 1

    print("\n1) 하나씩 끝까지 재생 (스피커로 들립니다)")
    for step, name in names:
        f = root / f"{name}.wav"
        t0 = time.monotonic()
        r = subprocess.run([*args.command, str(f)], capture_output=True, text=True)
        took = time.monotonic() - t0
        ok = r.returncode == 0 and took >= duration(f) * 0.8
        bad += not ok
        err = (r.stderr or "").strip().splitlines()[-1:] or [""]
        print(f"  {'OK ' if ok else '!! '} {name + '.wav':15s} 파일 {duration(f):.2f} s, 재생 {took:.2f} s, 종료 코드 {r.returncode} {err[0]}")

    print("\n2) 재생 중에 끊고 바로 다음 음성 (화면이 바뀔 때와 같다: welcome -> analysis -> safe)")
    player = CommandPlayer(directory=str(root), command=list(args.command))
    procs = []
    for name in ("welcome", "analysis", "safe"):
        player.play(name)
        if player._proc is not None:
            procs.append((name, player._proc))
        time.sleep(1.0)
    last = procs[-1][1] if procs else None
    if last is not None:
        try:
            last.wait(timeout=duration(root / "safe.wav") + 2)
        except subprocess.TimeoutExpired:
            pass
    player.close()
    # 끊긴 앞의 두 개는 종료 신호로 끝나야 하고, 마지막은 정상 종료(0)여야 한다
    ok = len(procs) == 3 and all(pr.poll() is not None for _, pr in procs) and procs[-1][1].returncode == 0
    bad += not ok
    print(f"  {'OK ' if ok else '!! '} 끊고 다음 재생: " +
          ", ".join(f"{n} 종료 코드 {pr.returncode}" for n, pr in procs) +
          ("" if ok else "  (마지막이 0이 아니면 장치가 바빠 재생하지 못했을 수 있음: 스피커·ALSA 설정 확인)"))

    print("\nOK" if not bad else f"\n!! 문제 {bad}건")
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
