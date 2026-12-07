"""RGB 하차 인원 (hub/exit_count.py): 노드 누적값 -> 세션별 순 하차 인원 (표시 전용)."""

import pytest

from psafe.common.messages import Report
from psafe.common.packets import State
from psafe.common.peer import Received
from psafe.hub.exit_count import ExitCounter


# 세션 여부 (위저드 nodes_active): IDLE = 대기 로고 화면, ON = 터치 1 뒤 (인사 화면부터)
IDLE, ON = False, True


def rec(exit_total, enter_total=0, boot="b1", seq=1):
    return Received(Report("RGB", boot, seq, State.CLEAR, True, 0, "clear", 100, None, None,
                           exit_total=exit_total, enter_total=enter_total), 0.0)


def run(counter, steps):
    """steps: [(t, 세션 중인가, exit_total | None, enter_total)] -> 시각별 결과."""
    out = []
    for t, step, ex, en in steps:
        latest = {"RGB": None if ex is None else rec(ex, en)}
        out.append(counter.step(step, latest, t))
    return out


def test_counts_exits_before_touch_and_during_session():
    c = ExitCounter(["RGB"], window_s=60)
    got = run(c, [
        (0, IDLE, 5, 0),          # 처음 봄 (그 전은 모름)
        (100, IDLE, 5, 0),
        (110, IDLE, 7, 0),        # 차에서 2명 내림 (터치 전)
        (120, ON, 7, 0),             # 터치 -> 인사 화면 (세션 시작)
        (125, ON, 8, 0),             # 세션 중 1명 더
        (130, ON, 8, 0),
    ])
    assert got == [None, None, None, 2, 3, 3]          # 대기 화면에서는 표시 안 함


def test_reentry_cancels_and_never_negative():
    c = ExitCounter(["RGB"], window_s=60)
    got = run(c, [(0, IDLE, 0, 0), (100, IDLE, 2, 0), (101, IDLE, 2, 1),
                  (102, ON, 2, 1), (103, ON, 2, 4)])
    assert got[-2] == 1                                  # 2명 내리고 1명 다시 탐
    assert got[-1] == 0                                  # 순 인원은 음수로 내려가지 않는다


def test_old_exits_outside_window_are_dropped():
    # 대기 화면이 오래 켜져 있던 동안 지나간 사람은 이번 세션에 넣지 않는다
    c = ExitCounter(["RGB"], window_s=60)
    got = run(c, [(0, IDLE, 0, 0), (10, IDLE, 1, 0),      # 오래전 행인
                  (500, IDLE, 3, 0), (520, ON, 3, 0)])        # 진짜 하차 2명
    assert got[-1] == 2


def test_new_session_starts_from_zero():
    c = ExitCounter(["RGB"], window_s=60)
    got = run(c, [(0, IDLE, 0, 0), (100, IDLE, 2, 0), (105, ON, 2, 0),
                  (110, ON, 2, 0), (300, IDLE, 2, 0),           # 세션 끝
                  (500, IDLE, 3, 0), (510, ON, 3, 0)])              # 다음 차: 1명
    assert got[2] == 2 and got[-1] == 1


def test_unknown_when_node_silent_or_tracker_off():
    c = ExitCounter(["RGB"], window_s=60)
    assert run(c, [(0, IDLE, 0, 0), (100, ON, None, 0)]) == [None, None]   # 무응답
    c2 = ExitCounter(["RGB"], window_s=60)
    latest = {"RGB": Received(Report("RGB", "b", 1, State.CLEAR, True, 0, "clear", 100, None, None), 0.0)}
    assert c2.step(ON, latest, 100) is None                                     # exit_tracker 꺼짐


def test_previous_car_exits_are_not_added_to_the_next_car():
    # 회귀 (Gemini 리뷰): 앞 차량 2명이 window 안이라도 다음 차량(1명)에 더해지면 안 된다 (과다 = 위험 방향)
    c = ExitCounter(["RGB"], window_s=120)
    got = run(c, [(0, IDLE, 0, 0), (200, IDLE, 0, 0),
                  (300, IDLE, 2, 0), (310, ON, 2, 0), (325, ON, 2, 0),     # 차량 1: 2명
                  (326, IDLE, 2, 0), (370, IDLE, 3, 0), (380, ON, 3, 0)])   # 차량 2: 1명
    assert got[3] == 2 and got[-1] == 1


def test_counts_right_after_c_starts_without_waiting_a_window():
    # C를 켜자마자 시험해도 숫자가 뜬다 (처음 본 시각은 끊김이 아니다: 그 전 하차는 셀 수 없을 뿐)
    c = ExitCounter(["RGB"], window_s=120)
    assert run(c, [(0, IDLE, 4, 0), (10, IDLE, 6, 0), (15, ON, 6, 0)]) == [None, None, 2]


def test_unknown_until_history_covers_the_window():
    # 노드 재부팅(누적값 초기화)이 센 구간 안이면 '모름'
    c2 = ExitCounter(["RGB"], window_s=60)
    run(c2, [(0, IDLE, 9, 0), (100, IDLE, 9, 0)])
    latest = {"RGB": rec(1, 0, boot="b2")}                                        # 재부팅: 9 -> 1
    assert c2.step(IDLE, latest, 110) is None
    assert c2.step(ON, latest, 120) is None                                     # 재부팅이 센 구간 안
    c3 = ExitCounter(["RGB"], window_s=60)
    run(c3, [(0, IDLE, 9, 0), (100, IDLE, 9, 0)])
    c3.step(IDLE, {"RGB": rec(1, 0, boot="b2")}, 110)
    c3.step(IDLE, {"RGB": rec(2, 0, boot="b2")}, 300)                        # 재부팅 뒤 1명
    assert c3.step(ON, {"RGB": rec(2, 0, boot="b2")}, 310) == 1


def test_no_nodes_or_bad_window():
    assert ExitCounter([], 60).step(ON, {}, 0) is None
    with pytest.raises(ValueError):
        ExitCounter(["RGB"], 0)
