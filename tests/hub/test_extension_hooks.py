"""확장 훅 (기본 없음): exit_counter.since_override, Hub.extension, WizardInfo.announce.
기본값에서 예전과 같은지는 기존 테스트 전체가 지킨다. 여기서는 훅을 걸었을 때의 동작만 본다."""

from dataclasses import replace

from psafe.common.verdict import VerdictKind as K
from psafe.common.verdict import WizardStep as S
from psafe.hub.exit_count import ExitCounter
from psafe.ui.output_fsm import OutputFsm
from tests.hub.test_exit_count import run
from tests.hub.test_wizard import ALL_EMPTY, CID, W


def test_since_override_counts_from_given_time():
    c = ExitCounter(["RGB"], window_s=60)
    c.since_override = lambda: 50.0
    got = run(c, [
        (0, S.STANDBY, 5, 0),
        (40, S.STANDBY, 6, 0),         # 문 열림(50) 전: 앞 차
        (55, S.STANDBY, 8, 0),         # 문 열림 뒤 2명
        (200, S.WELCOME, 8, 0),        # window_s(60)보다 오래 지났지만 그 시각부터 센다
    ])
    assert got[-1] == 2


def _v(announce):
    v = W().v                                                          # 인사 화면
    return replace(v, wizard=replace(v.wizard, announce=announce))


def test_output_fsm_announce_bumps_voice_once():
    out = OutputFsm()
    f0 = out.step(_v(None), 0.0)
    f1 = out.step(_v(("window_down", 1)), 0.2)
    assert f1.voice_seq == f0.voice_seq + 1 and f1.voice_name == "window_down"
    f2 = out.step(_v(("window_down", 1)), 0.4)
    assert f2.voice_seq == f1.voice_seq
    f3 = out.step(_v(("window_down", 2)), 0.6)
    assert f3.voice_seq == f2.voice_seq + 1
