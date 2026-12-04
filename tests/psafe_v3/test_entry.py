"""진입 확인 FSM (psafe_v3/entry.py): 순수 로직."""

import pytest

from psafe_v3.entry import EntryConfig, EntryFSM, EntryStep

CFG = dict(arrive_delay_s=5, reprompt_s=10, giveup_s=20, settle_s=1, count_s=3, count_nodes=["A", "B"])


def drive(fsm, t0, t1, door=True, window=False, counts=None, dt=0.2):
    t = t0
    while t < t1 - 1e-9:
        fsm.update(door, window, counts or {}, t)
        t = round(t + dt, 6)
    return t


def test_happy_path_counts_max_and_announces():
    f = EntryFSM(EntryConfig(**CFG))
    drive(f, 0, 4.9)
    assert f.step == EntryStep.ARRIVED and f.announce is None and f.door_opened_at == 0
    drive(f, 5, 5.1)
    assert f.step == EntryStep.PROMPT and f.announce == ("window_down", 1)
    drive(f, 6, 6.1, window=True)
    assert f.step == EntryStep.COUNTING and f.wake
    drive(f, 6.2, 7.0, window=True, counts={"A": 9, "B": 9})           # settle 1 s 안: 무시
    drive(f, 7.2, 10.4, window=True, counts={"A": 2, "B": 3})
    assert f.step == EntryStep.COUNTED and f.occupants == 5 and not f.wake      # 기본 sum: 2 + 3
    assert f.announce == ("window_up_exit", 2)


def test_max_fusion_when_configured():
    f = EntryFSM(EntryConfig(**{**CFG, "fusion": "max"}))
    drive(f, 0, 5.1)
    drive(f, 5.2, 10.5, window=True, counts={"A": 1, "B": 2})
    assert f.occupants == 2


def test_zero_occupants_is_unverified():
    f = EntryFSM(EntryConfig(**CFG))
    drive(f, 0, 5.1)
    drive(f, 5.2, 10.5, window=True, counts={"A": 0, "B": 0})
    assert f.step == EntryStep.UNVERIFIED and f.unverified_reason == "zero_occupants" and f.occupants is None
    assert f.announce == ("window_down", 1)


def test_two_prompts_then_unverified_when_ignored():
    f = EntryFSM(EntryConfig(**CFG))
    drive(f, 0, 14.9)
    assert f.announce == ("window_down", 1)
    drive(f, 15, 15.1)
    assert f.announce == ("window_down", 2)                            # 마지막 안내
    drive(f, 15.2, 34.9)
    assert f.step == EntryStep.PROMPT
    drive(f, 35, 35.1)
    assert f.step == EntryStep.UNVERIFIED and f.unverified_reason == "ignored" and f.occupants is None


def test_silent_camera_while_counting_is_unverified():
    f = EntryFSM(EntryConfig(**CFG))
    drive(f, 0, 5.1)
    drive(f, 5.2, 10, window=True, counts={"A": 2, "B": None})
    assert f.step == EntryStep.UNVERIFIED and f.unverified_reason == "no_report"


def test_touch_before_counting_freezes_unverified_and_counted_stays():
    f = EntryFSM(EntryConfig(**CFG))
    drive(f, 0, 6)
    f.session_started(6)
    assert f.step == EntryStep.UNVERIFIED and f.unverified_reason == "touched_early"
    g = EntryFSM(EntryConfig(**CFG))
    drive(g, 0, 5.1)
    drive(g, 5.2, 10.5, window=True, counts={"A": 1, "B": 1})
    g.session_started(11)
    assert g.step == EntryStep.COUNTED and g.occupants == 2


def test_door_close_resets_but_announce_seq_keeps_rising():
    f = EntryFSM(EntryConfig(**CFG))
    drive(f, 0, 5.1)
    f.update(False, False, {}, 6)
    assert f.step == EntryStep.IDLE and f.door_opened_at is None and f.occupants is None
    drive(f, 7, 12.1)
    assert f.door_opened_at == 7 and f.announce == ("window_down", 2)    # 새 차: 같은 회차를 다시 쓰지 않음


def test_timer_mode_counts_without_window_signal():
    f = EntryFSM(EntryConfig(**{**CFG, "window_mode": "timer", "window_timer_s": 8}))
    drive(f, 0, 12.9)
    assert f.step == EntryStep.PROMPT
    drive(f, 13, 17.5, counts={"A": 1, "B": 0})
    assert f.step == EntryStep.COUNTED and f.occupants == 1


@pytest.mark.parametrize("bad", [
    {"arrive_delay_s": 0}, {"count_s": -1}, {"settle_s": -0.1}, {"window_mode": "camera"},
    {"fusion": "avg"}, {"count_nodes": []}, {"count_nodes": ["A", "A"]}, {"reprompt_s": True},
])
def test_config_rejects_bad_values(bad):
    with pytest.raises(ValueError):
        EntryConfig(**{**CFG, **bad})
