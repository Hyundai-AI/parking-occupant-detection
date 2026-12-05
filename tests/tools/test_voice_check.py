"""voice_check: Pi에서 음성 출력을 미리 점검하는 도구. aplay 대신 wav 길이만큼 자는 가짜 재생기로 돌린다."""

import sys
import textwrap

from psafe.tools import voice_check

FAKE_APLAY = textwrap.dedent("""
    import sys, time, wave
    p = sys.argv[-1]
    with wave.open(p) as w:
        time.sleep(w.getnframes() / w.getframerate() * 0.25)   # 시험이 오래 걸리지 않게 1/4 속도
""")


def test_dry_and_hold_pass_on_repo_voices(capsys):
    assert voice_check.main(["--dry"]) == 0
    assert voice_check.main(["--hold"]) == 0
    out = capsys.readouterr().out
    assert "WARNING" in out and "OK" in out.splitlines()[-1]


def test_full_check_with_fake_player(tmp_path, capsys, monkeypatch):
    fake = tmp_path / "fake_aplay.py"
    fake.write_text(FAKE_APLAY)
    monkeypatch.setattr(voice_check, "duration", lambda f: 0.0)     # 가짜 재생기는 1/4 속도
    assert voice_check.main(["--command", sys.executable, str(fake)]) == 0
    out = capsys.readouterr().out
    assert "끊고 다음 재생" in out and out.strip().endswith("OK")


def test_missing_player_is_reported(capsys):
    assert voice_check.main(["--command", "no-such-aplay-xyz"]) == 1
    assert "alsa-utils" in capsys.readouterr().out


def test_wizard_voice_order_covers_all_wizard_voices():
    names = [n for _, n in voice_check.wizard_voices()]
    assert names == ["welcome", "analysis", "safe", "inbound_car_num", "inbound", "warning", "q1", "warn_unknown",
                     "manager"]   # manager = ALERT
