"""상위 차량 검사 사이클 FSM (psafe.hub.cycle) 단위·연동 테스트 (DEC-012)."""

import pytest

from psafe.common.clock import FakeClock
from psafe.common.config import ConfigError
from psafe.hub.config import CycleConfig, load_hub_config, parse_hub_config
from psafe.common.messages import Report, decode, encode
from psafe.common.packets import State
from psafe.common.peer import Received
from psafe.common.transport import LoopbackNetwork
from psafe.common.verdict import CycleState, NodeView, Verdict, VerdictKind as K
from psafe.hub import CycleFSM, Hub
from psafe.ui.contract import from_json, to_json
from psafe.ui.output_fsm import OutputFsm, OutState
from psafe.ui.state_server import compose


def rec(
    node: str,
    state: State = State.CLEAR,
    count: int = 0,
    *,
    boot: str = "b1",
    seq: int = 1,
    car_present: bool | None = None,
    exit_total: int | None = None,
    enter_total: int | None = None,
    confirm_id: int | None = 1,
    now: float = 0.0,
) -> Received[Report]:
    safe = state == State.CLEAR and count == 0
    r = Report(
        node=node, boot=boot, seq=seq, state=state, safe=safe, count=count,
        reason="clear" if safe else "active",
        evidence_age_ms=100 if state != State.FAULT else None,
        confirm_id=confirm_id if safe else None, confirm="empty" if safe else None,
        car_present=car_present, exit_total=exit_total, enter_total=enter_total,
    )
    return Received(r, now, 0.02)


def make_verdict(
    kind: K,
    reason: str = "confirmed",
    now: float = 0.0,
    *,
    confirm_id: int | None = 1,
    occupied_nodes: tuple[str, ...] = (),
) -> Verdict:
    occ = set(occupied_nodes)
    # reason이 "person_<NODE>"이고 occupied_nodes가 비어 있으면 해당 노드를 OCCUPIED로 구성
    if not occ and kind == K.OCCUPIED and reason.startswith("person_"):
        occ.add(reason[7:])
    views = []
    for n in ("A", "B", "RGB"):
        if n in occ:
            views.append(NodeView(n, True, State.OCCUPIED, 1, "person", 100.0, None, 20.0))
        else:
            views.append(NodeView(n, True, State.CLEAR, 0, "clear", 100.0, "empty" if kind == K.EMPTY else None, 20.0))
    cid = confirm_id if kind == K.EMPTY else None
    return Verdict(kind, reason, tuple(views), cid, now)


def make_cycle(**kw) -> CycleFSM:
    opts = dict(
        enabled=True,
        car_nodes=["RGB"],
        exit_nodes=["RGB"],
        interior_nodes=["A", "B"],
        car_enter_ticks=2,
        car_leave_s=3.0,
        require_exit_match=True,
        min_exits=1,
        stuck_timeout_s=15.0,
    )
    opts.update(kw)
    return CycleFSM(["A", "B", "RGB"], CycleConfig(**opts))


def test_standby_permit_defaults_to_false():
    """🟡 정책: 안정 최우선 기본값으로 대기 중(STANDBY)에는 허가하지 않는다."""
    cy = make_cycle()
    latest = {"A": rec("A"), "B": rec("B"), "RGB": rec("RGB", car_present=False, exit_total=0)}
    v = cy.step(make_verdict(K.EMPTY, now=0.0, confirm_id=1), latest, 0.0)
    assert v.kind == K.EMPTY and v.cycle.state == CycleState.STANDBY
    assert v.cycle.permit_allowed is False and v.safe is False


def test_normal_full_cycle_standby_inspecting_confirmed_standby():
    cy = make_cycle(standby_permit=True)
    # 0. 차 없음: STANDBY (standby_permit=True 명시 시에만 대기 허가)
    latest = {"A": rec("A"), "B": rec("B"), "RGB": rec("RGB", car_present=False, exit_total=10)}
    v = cy.step(make_verdict(K.EMPTY, now=0.0, confirm_id=1), latest, 0.0)
    assert v.kind == K.EMPTY and v.cycle.state == CycleState.STANDBY and v.safe is True

    # 1. 차 진입 1틱 (car_enter_ticks=2 아직 미만 -> STANDBY)
    latest["RGB"] = rec("RGB", car_present=True, exit_total=10)
    v = cy.step(make_verdict(K.EMPTY, now=0.2, confirm_id=1), latest, 0.2)
    assert v.cycle.state == CycleState.STANDBY

    # 2. 차 진입 2틱 -> INSPECTING (이전 confirm_id=1 거부 + 재확인 요청 + 허가 잠금)
    v = cy.step(make_verdict(K.EMPTY, now=0.4, confirm_id=1), latest, 0.4)
    assert v.cycle.state == CycleState.INSPECTING and v.kind == K.CHECKING and v.reason == "reconfirm_required"
    assert cy.take_confirm_reset() is True
    assert v.safe is False

    # 3. 운전자 1명이 A·B 양쪽에 다 보임 -> peak_inside는 합산(2)이 아니라 max(1)
    latest["A"] = rec("A", State.OCCUPIED, count=1)
    latest["B"] = rec("B", State.OCCUPIED, count=1)
    v = cy.step(make_verdict(K.OCCUPIED, "person_A", now=1.0, occupied_nodes=("A", "B")), latest, 1.0)
    assert v.kind == K.OCCUPIED and v.cycle.state == CycleState.INSPECTING and v.cycle.peak_inside == 1

    # 4. 새 confirm_id=2로 EMPTY지만 아직 RGB 출구 퇴장이 0 -> EMPTY 강등(CHECKING)
    latest["A"] = rec("A", State.CLEAR, count=0, confirm_id=2)
    latest["B"] = rec("B", State.CLEAR, count=0, confirm_id=2)
    v = cy.step(make_verdict(K.EMPTY, now=5.0, confirm_id=2), latest, 5.0)
    assert v.kind == K.CHECKING and v.reason == "exit_count_wait" and v.cycle.exited == 0 and v.safe is False

    # 5. 운전자 1명 퇴장 (exit_total 10 -> 11, exited=1 >= max(1, 1)) -> CONFIRMED!
    latest["RGB"] = rec("RGB", car_present=True, exit_total=11, confirm_id=2)
    v = cy.step(make_verdict(K.EMPTY, now=6.0, confirm_id=2), latest, 6.0)
    assert v.kind == K.EMPTY and v.cycle.state == CycleState.CONFIRMED and v.cycle.exited == 1 and v.safe is True

    # 6. 차 퇴장 3초 미만 -> CONFIRMED 유지, 3초 경과 -> STANDBY 복귀
    latest["RGB"] = rec("RGB", car_present=False, exit_total=11, confirm_id=2)
    assert cy.step(make_verdict(K.EMPTY, now=10.0, confirm_id=2), latest, 10.0).cycle.state == CycleState.CONFIRMED
    assert cy.step(make_verdict(K.EMPTY, now=12.9, confirm_id=2), latest, 12.9).cycle.state == CycleState.CONFIRMED
    v = cy.step(make_verdict(K.EMPTY, now=13.0, confirm_id=2), latest, 13.0)
    assert v.cycle.state == CycleState.STANDBY and v.cycle.peak_inside == 0


def test_tinted_car_silent_bypass_blocked_and_marks_stuck():
    """선팅 때문에 사람이 1프레임도 안 보여도, 차가 들어오고 퇴장이 0이면 절대 CONFIRMED가 되지 않는다."""
    cy = make_cycle(car_enter_ticks=1, stuck_timeout_s=10.0)
    latest = {"A": rec("A"), "B": rec("B"), "RGB": rec("RGB", car_present=False, exit_total=0)}
    cy.step(make_verdict(K.EMPTY, now=0.0, confirm_id=1), latest, 0.0)

    latest["RGB"] = rec("RGB", car_present=True, exit_total=0)
    v0 = cy.step(make_verdict(K.EMPTY, now=0.5, confirm_id=1), latest, 0.5)
    assert v0.kind == K.CHECKING and v0.reason == "reconfirm_required" and not v0.safe

    # 새 confirm_id=2로 재확인 통과해도 퇴장이 0이므로 exit_count_wait -> stuck_timeout 후 UNKNOWN
    v1 = cy.step(make_verdict(K.EMPTY, now=1.0, confirm_id=2), latest, 1.0)
    assert v1.kind == K.CHECKING and v1.reason == "exit_count_wait" and not v1.cycle.stuck and not v1.safe

    v2 = cy.step(make_verdict(K.EMPTY, now=10.9, confirm_id=2), latest, 10.9)
    assert v2.kind == K.CHECKING and not v2.cycle.stuck

    v3 = cy.step(make_verdict(K.EMPTY, now=11.0, confirm_id=2), latest, 11.0)
    assert v3.kind == K.UNKNOWN and v3.reason == "exit_count_mismatch" and v3.cycle.stuck is True and not v3.safe


def test_pre_entry_empty_confirm_id_rejected_even_when_min_exits_zero():
    """🟠3 재현: min_exits=0이어도 진입 전 confirm_id의 EMPTY는 절대 승계하지 않는다."""
    cy = make_cycle(car_enter_ticks=1, min_exits=0, require_exit_match=True)
    latest = {"A": rec("A"), "B": rec("B"), "RGB": rec("RGB", car_present=False, exit_total=0)}
    cy.step(make_verdict(K.EMPTY, now=0.0, confirm_id=7), latest, 0.0)

    # 차 진입 시 기존 confirm_id=7은 거부되고 재확인 초기화 요청이 올라간다
    latest["RGB"] = rec("RGB", car_present=True, exit_total=0)
    v1 = cy.step(make_verdict(K.EMPTY, now=0.2, confirm_id=7), latest, 0.2)
    assert v1.cycle.state == CycleState.INSPECTING and v1.kind == K.CHECKING and v1.reason == "reconfirm_required"
    assert not v1.safe and cy.take_confirm_reset() is True

    # 같은 confirm_id=7이 다시 들어와도 계속 거부
    v2 = cy.step(make_verdict(K.EMPTY, now=0.4, confirm_id=7), latest, 0.4)
    assert v2.cycle.state == CycleState.INSPECTING and v2.kind == K.CHECKING and v2.reason == "reconfirm_required"

    # 진입 후 새로 발급된 confirm_id=8로 EMPTY가 나오면 그때 CONFIRMED
    v3 = cy.step(make_verdict(K.EMPTY, now=1.0, confirm_id=8), latest, 1.0)
    assert v3.cycle.state == CycleState.CONFIRMED and v3.kind == K.EMPTY and v3.safe is True


def test_rgb_only_passerby_in_standby_does_not_lock_into_inspecting():
    """🟠1 재현: 빈 승하차장(STANDBY)에 RGB 행인만 지나가도 INSPECTING에 갇히지 않는다."""
    cy = make_cycle(car_enter_ticks=2, stuck_timeout_s=15.0)
    latest = {"A": rec("A"), "B": rec("B"), "RGB": rec("RGB", car_present=False, exit_total=0)}
    assert cy.step(make_verdict(K.EMPTY, now=0.0, confirm_id=1), latest, 0.0).cycle.state == CycleState.STANDBY

    # 외부 RGB에만 행인이 보임 (내부 A·B는 비어 있고 차도 없음)
    latest["RGB"] = rec("RGB", State.OCCUPIED, count=1, car_present=False, exit_total=0)
    v_occ = cy.step(make_verdict(K.OCCUPIED, "person_RGB", now=1.0), latest, 1.0)
    assert v_occ.kind == K.OCCUPIED and v_occ.safe is False           # 행인이 보이는 동안은 안전 차단
    assert v_occ.cycle.state == CycleState.STANDBY                    # 사이클은 STANDBY 유지!

    # 행인이 출구선을 넘지 않고 그냥 떠남 -> 20초가 지나도 UNKNOWN/관리자 호출에 갇히지 않음
    latest["RGB"] = rec("RGB", State.CLEAR, count=0, car_present=False, exit_total=0)
    v_after = cy.step(make_verdict(K.EMPTY, now=25.0, confirm_id=2), latest, 25.0)
    assert v_after.kind == K.EMPTY and v_after.cycle.state == CycleState.STANDBY and not v_after.cycle.stuck


def test_rgb_only_passerby_after_confirmed_does_not_force_recheck():
    """🟠2 재현: CONFIRMED 뒤 RGB 앞을 행인이 지나가도 추가 퇴장을 요구하며 영구 차단되지 않는다."""
    cy = make_cycle(car_enter_ticks=1, stuck_timeout_s=15.0)
    latest = {"A": rec("A"), "B": rec("B"), "RGB": rec("RGB", car_present=False, exit_total=0)}
    cy.step(make_verdict(K.EMPTY, now=0.0, confirm_id=1), latest, 0.0)

    # 정상 입차 + 운전자 1명 하차 -> CONFIRMED
    latest["RGB"] = rec("RGB", car_present=True, exit_total=0)
    cy.step(make_verdict(K.EMPTY, now=0.2, confirm_id=1), latest, 0.2)
    latest["RGB"] = rec("RGB", car_present=True, exit_total=1)
    assert cy.step(make_verdict(K.EMPTY, now=1.0, confirm_id=2), latest, 1.0).cycle.state == CycleState.CONFIRMED

    # 문 앞을 행인이 지나감 (RGB만 OCCUPIED, 내부 A·B는 CLEAR) -> 보이는 동안만 차단, 상태는 CONFIRMED 유지
    latest["RGB"] = rec("RGB", State.OCCUPIED, count=1, car_present=True, exit_total=1)
    v_pass = cy.step(make_verdict(K.OCCUPIED, "person_RGB", now=2.0), latest, 2.0)
    assert v_pass.kind == K.OCCUPIED and v_pass.safe is False
    assert v_pass.cycle.state == CycleState.CONFIRMED

    # 행인이 선을 넘지 않고 지나간 뒤 다시 EMPTY -> 추가 퇴장 없이 CONFIRMED + permit=True 복귀
    latest["RGB"] = rec("RGB", State.CLEAR, count=0, car_present=True, exit_total=1, enter_total=0)
    v_ok = cy.step(make_verdict(K.EMPTY, now=20.0, confirm_id=3), latest, 20.0)
    assert v_ok.kind == K.EMPTY and v_ok.cycle.state == CycleState.CONFIRMED and v_ok.safe is True


def test_repro_ra_child_reenters_tinted_car_after_confirmed_blocks_permit():
    """🔴 [라] 재현: 2명 하차 후 CONFIRMED 상태에서 아이가 선팅 차로 재탑승(enter_total 증가)하면
    내부 카메라가 아이를 못 봐도 즉시 INSPECTING으로 돌아가고, 아이가 다시 나가기 전에는 허가가 나지 않는다."""
    cy = make_cycle(car_enter_ticks=1, stuck_timeout_s=10.0)
    latest = {"A": rec("A"), "B": rec("B"), "RGB": rec("RGB", car_present=False, exit_total=0, enter_total=0)}
    cy.step(make_verdict(K.EMPTY, now=0.0, confirm_id=1), latest, 0.0)

    # 1. 차 진입 -> 2명 하차 -> CONFIRMED
    latest["RGB"] = rec("RGB", car_present=True, exit_total=0, enter_total=0)
    cy.step(make_verdict(K.EMPTY, now=0.2, confirm_id=1), latest, 0.2)
    latest["RGB"] = rec("RGB", car_present=True, exit_total=2, enter_total=0)
    v_conf = cy.step(make_verdict(K.EMPTY, now=1.0, confirm_id=2), latest, 1.0)
    assert v_conf.cycle.state == CycleState.CONFIRMED and v_conf.safe is True

    # 2. 아이가 RGB 앞을 지나 선팅 차 안으로 재탑승 (enter_total: 0 -> 1, 내부 A·B는 전혀 못 봄)
    latest["RGB"] = rec("RGB", State.OCCUPIED, count=1, car_present=True, exit_total=2, enter_total=1)
    v_re = cy.step(make_verdict(K.OCCUPIED, "person_RGB", now=2.0), latest, 2.0)
    assert v_re.cycle.state == CycleState.INSPECTING and v_re.cycle.reason == "reentered" and not v_re.safe
    assert cy.take_confirm_reset() is True

    # 3. 아이가 선팅 차 안에 숨어 RGB·A·B 모두 CLEAR + 새 confirm_id=3으로 EMPTY가 돼도 절대 허가 불가!
    latest["RGB"] = rec("RGB", State.CLEAR, count=0, car_present=True, exit_total=2, enter_total=1)
    v_wait = cy.step(make_verdict(K.EMPTY, now=5.0, confirm_id=3), latest, 5.0)
    assert v_wait.cycle.state == CycleState.INSPECTING and v_wait.kind == K.CHECKING
    assert v_wait.reason == "exit_count_wait" and v_wait.cycle.exited == -1 and not v_wait.safe

    # 4. 계속 안 나오면 stuck_timeout_s 후 UNKNOWN(exit_count_mismatch) + stuck=True
    v_stuck = cy.step(make_verdict(K.EMPTY, now=15.0, confirm_id=3), latest, 15.0)
    assert v_stuck.kind == K.UNKNOWN and v_stuck.reason == "exit_count_mismatch" and v_stuck.cycle.stuck is True
    assert not v_stuck.safe

    # 5. 아이가 차에서 다시 나감 (exit_total: 2 -> 3) -> 그때야 CONFIRMED 복귀
    latest["RGB"] = rec("RGB", State.CLEAR, count=0, car_present=True, exit_total=3, enter_total=1)
    v_ok = cy.step(make_verdict(K.EMPTY, now=16.0, confirm_id=3), latest, 16.0)
    assert v_ok.kind == K.EMPTY and v_ok.cycle.state == CycleState.CONFIRMED and v_ok.safe is True


def test_repro_ma_driver_round_trip_net_count_prevents_early_confirm():
    """🟠 [마] 재현: 2명 탄 차에서 운전자가 나갔다 짐 가지러 돌아온 뒤 다시 나가도 순 인원은 1명이므로
    동승자가 남은 상태에서 CONFIRMED가 되지 않는다."""
    cy = make_cycle(car_enter_ticks=1)
    latest = {"A": rec("A"), "B": rec("B"), "RGB": rec("RGB", car_present=False, exit_total=0, enter_total=0)}
    cy.step(make_verdict(K.EMPTY, now=0.0, confirm_id=1), latest, 0.0)

    # 차 진입 + 내부 카메라가 2명 관측 (peak_inside=2)
    latest["RGB"] = rec("RGB", car_present=True, exit_total=0, enter_total=0)
    latest["A"] = rec("A", State.OCCUPIED, count=2)
    cy.step(make_verdict(K.OCCUPIED, "person_A", now=0.5), latest, 0.5)

    # 운전자 왕복(exit=2, enter=1 -> net=1), 동승자는 가려져 내부가 잠깐 EMPTY로 보여도 차단
    latest["A"] = rec("A", State.CLEAR, count=0, confirm_id=2)
    latest["RGB"] = rec("RGB", car_present=True, exit_total=2, enter_total=1, confirm_id=2)
    v_block = cy.step(make_verdict(K.EMPTY, now=5.0, confirm_id=2), latest, 5.0)
    assert v_block.kind == K.CHECKING and v_block.reason == "exit_count_wait"
    assert v_block.cycle.exited == 1 and v_block.cycle.peak_inside == 2 and not v_block.safe

    # 동승자까지 나감(exit=3, enter=1 -> net=2 >= 2) -> CONFIRMED
    latest["RGB"] = rec("RGB", car_present=True, exit_total=3, enter_total=1, confirm_id=2)
    v_ok = cy.step(make_verdict(K.EMPTY, now=6.0, confirm_id=2), latest, 6.0)
    assert v_ok.kind == K.EMPTY and v_ok.cycle.state == CycleState.CONFIRMED and v_ok.safe is True


def test_reentry_by_enter_with_interior_also_seeing_person_does_not_deadlock():
    """CONFIRMED 뒤 재탑승한 1명을 RGB(enter+1)와 내부 카메라(peak=1)가 둘 다 봤을 때, 1명이 나가면 정상 복귀한다."""
    cy = make_cycle(car_enter_ticks=1)
    latest = {"A": rec("A"), "B": rec("B"), "RGB": rec("RGB", car_present=False, exit_total=0, enter_total=0)}
    cy.step(make_verdict(K.EMPTY, now=0.0, confirm_id=1), latest, 0.0)
    latest["RGB"] = rec("RGB", car_present=True, exit_total=0, enter_total=0)
    cy.step(make_verdict(K.EMPTY, now=0.2, confirm_id=1), latest, 0.2)
    latest["RGB"] = rec("RGB", car_present=True, exit_total=1, enter_total=0)
    assert cy.step(make_verdict(K.EMPTY, now=1.0, confirm_id=2), latest, 1.0).cycle.state == CycleState.CONFIRMED

    # 재탑승: RGB enter=1 + 내부 A도 1명 관측
    latest["RGB"] = rec("RGB", car_present=True, exit_total=1, enter_total=1)
    latest["A"] = rec("A", State.OCCUPIED, count=1)
    v_re = cy.step(make_verdict(K.OCCUPIED, "person_A", now=2.0), latest, 2.0)
    assert v_re.cycle.state == CycleState.INSPECTING and v_re.cycle.peak_inside == 1

    # 그 1명이 나감(exit=2, enter=1) -> exited_delta=1 >= max(entered_delta=1, peak_inside=1) -> CONFIRMED
    latest["A"] = rec("A", State.CLEAR, count=0, confirm_id=3)
    latest["RGB"] = rec("RGB", car_present=True, exit_total=2, enter_total=1, confirm_id=3)
    v_ok = cy.step(make_verdict(K.EMPTY, now=4.0, confirm_id=3), latest, 4.0)
    assert v_ok.kind == K.EMPTY and v_ok.cycle.state == CycleState.CONFIRMED and v_ok.safe is True


def test_interior_person_without_car_detection_still_enters_inspecting_failsafe():
    """차량 감지가 실패(False)해도 내부 카메라(A·B)가 사람을 보면 즉시 INSPECTING으로 진입한다."""
    cy = make_cycle()
    latest = {"A": rec("A", State.OCCUPIED, count=1), "B": rec("B"), "RGB": rec("RGB", car_present=False, exit_total=5)}
    v = cy.step(make_verdict(K.OCCUPIED, "person_A", now=0.0), latest, 0.0)
    assert v.cycle.state == CycleState.INSPECTING and v.cycle.reason == "person_detected" and not v.safe


def test_cycle_never_upgrades_unsafe_verdict_even_when_exit_count_is_high():
    """RGB 퇴장 인원이 충분해도 Aggregator가 OCCUPIED/UNKNOWN/CHECKING이면 절대 EMPTY가 되지 않는다."""
    cy = make_cycle(car_enter_ticks=1)
    latest = {"A": rec("A"), "B": rec("B"), "RGB": rec("RGB", car_present=True, exit_total=0)}
    cy.step(make_verdict(K.EMPTY, now=0.0, confirm_id=1), latest, 0.0)
    latest["RGB"] = rec("RGB", car_present=True, exit_total=5)
    for kind in (K.OCCUPIED, K.UNKNOWN, K.CHECKING):
        v = cy.step(make_verdict(kind, "unsafe_reason", now=1.0), latest, 1.0)
        assert v.kind == kind and not v.safe and v.cycle.state == CycleState.INSPECTING


def test_peak_inside_uses_max_not_sum():
    cy = make_cycle(car_enter_ticks=1)
    latest = {"A": rec("A"), "B": rec("B"), "RGB": rec("RGB", car_present=False, exit_total=0)}
    cy.step(make_verdict(K.EMPTY, now=0.0, confirm_id=1), latest, 0.0)

    latest["RGB"] = rec("RGB", car_present=True, exit_total=0)
    latest["A"] = rec("A", State.OCCUPIED, count=2)
    latest["B"] = rec("B", State.OCCUPIED, count=2)
    v = cy.step(make_verdict(K.OCCUPIED, "person_A", now=1.0, occupied_nodes=("A", "B")), latest, 1.0)
    assert v.cycle.peak_inside == 2

    latest["A"] = rec("A", State.CLEAR, count=0, confirm_id=2)
    latest["B"] = rec("B", State.CLEAR, count=0, confirm_id=2)
    latest["RGB"] = rec("RGB", car_present=True, exit_total=1, confirm_id=2)
    assert cy.step(make_verdict(K.EMPTY, now=2.0, confirm_id=2), latest, 2.0).kind == K.CHECKING   # 1 < 2
    latest["RGB"] = rec("RGB", car_present=True, exit_total=2, confirm_id=2)
    v = cy.step(make_verdict(K.EMPTY, now=3.0, confirm_id=2), latest, 3.0)
    assert v.kind == K.EMPTY and v.cycle.state == CycleState.CONFIRMED


def test_rgb_reboot_invalidates_exit_baseline_failsafe():
    cy = make_cycle(car_enter_ticks=1, stuck_timeout_s=5.0)
    latest = {"A": rec("A"), "B": rec("B"), "RGB": rec("RGB", boot="old", car_present=True, exit_total=3)}
    cy.step(make_verdict(K.EMPTY, now=0.0, confirm_id=1), latest, 0.0)

    # RGB 재시작 -> boot 변경, exit_total 0부터 다시 시작 -> 기준선 깨짐 -> exited=None -> 차단
    latest["RGB"] = rec("RGB", boot="new", car_present=True, exit_total=10, confirm_id=2)
    v = cy.step(make_verdict(K.EMPTY, now=1.0, confirm_id=2), latest, 1.0)
    assert v.kind == K.CHECKING and v.cycle.exited is None and not v.safe


def test_reentry_after_confirmed_resets_exit_baseline():
    """검사 완료 뒤 내부 카메라에 사람이 다시 보이면 퇴장 기준선을 새로 잡아 다시 퇴장해야 CONFIRMED가 된다."""
    cy = make_cycle(car_enter_ticks=1)
    latest = {"A": rec("A"), "B": rec("B"), "RGB": rec("RGB", car_present=False, exit_total=0)}
    cy.step(make_verdict(K.EMPTY, now=0.0, confirm_id=1), latest, 0.0)

    latest["RGB"] = rec("RGB", car_present=True, exit_total=0)
    cy.step(make_verdict(K.OCCUPIED, "person_A", now=1.0), latest, 1.0)
    latest["RGB"] = rec("RGB", car_present=True, exit_total=1, confirm_id=2)
    assert cy.step(make_verdict(K.EMPTY, now=2.0, confirm_id=2), latest, 2.0).cycle.state == CycleState.CONFIRMED

    # 다시 탑승 (내부 A가 감지) -> exit_base가 1로 재스냅샷됨
    latest["A"] = rec("A", State.OCCUPIED, count=1)
    v = cy.step(make_verdict(K.OCCUPIED, "person_A", now=3.0), latest, 3.0)
    assert v.cycle.state == CycleState.INSPECTING and v.cycle.reason == "reentered"

    # exit_total이 여전히 1이면 exited == 0 -> 다시 나가기 전에는 CONFIRMED 불가!
    latest["A"] = rec("A", State.CLEAR, count=0, confirm_id=3)
    v = cy.step(make_verdict(K.EMPTY, now=4.0, confirm_id=3), latest, 4.0)
    assert v.kind == K.CHECKING and v.cycle.exited == 0 and not v.safe

    # 두 번째 퇴장 (exit_total == 2) -> 다시 CONFIRMED
    latest["RGB"] = rec("RGB", car_present=True, exit_total=2, confirm_id=3)
    v = cy.step(make_verdict(K.EMPTY, now=5.0, confirm_id=3), latest, 5.0)
    assert v.kind == K.EMPTY and v.cycle.state == CycleState.CONFIRMED


def test_standby_permit_false_and_output_fsm_contract():
    cy = make_cycle(car_enter_ticks=1, standby_permit=False)
    out = OutputFsm(exterior={"RGB"})

    latest = {"A": rec("A"), "B": rec("B"), "RGB": rec("RGB", car_present=False, exit_total=0)}
    v = cy.step(make_verdict(K.EMPTY, now=0.0, confirm_id=1), latest, 0.0)
    f = out.step(v, 0.0)
    assert (f.state, f.display.color, f.permit) == (OutState.IDLE, "green", False)
    from_json(to_json(compose(f, v, 1, "t", frozenset({"RGB"}))))        # 규격 v1 통과

    # RGB(외부)가 사람을 보면 "차량 주변에 사람이 있습니다" (STANDBY 유지 + 허가 차단)
    v_ext = cy.step(make_verdict(K.OCCUPIED, "person_RGB", now=1.0), latest, 1.0)
    f_ext = out.step(v_ext, 1.0)
    assert f_ext.display.title == "차량 주변에 사람이 있습니다" and not f_ext.permit
    assert v_ext.cycle.state == CycleState.STANDBY

    # 차 진입 -> 먼저 재확인 요구("확인 중입니다"), 새 confirm_id=2 후 카운트 대기 -> "하차 인원 확인 중입니다"
    latest["RGB"] = rec("RGB", car_present=True, exit_total=0)
    v_re = cy.step(make_verdict(K.EMPTY, now=1.5, confirm_id=1), latest, 1.5)
    f_re = out.step(v_re, 1.5)
    assert (f_re.state, f_re.display.title, f_re.permit) == (OutState.CHECKING, "확인 중입니다", False)

    v_wait = cy.step(make_verdict(K.EMPTY, now=2.0, confirm_id=2), latest, 2.0)
    f_wait = out.step(v_wait, 2.0)
    assert (f_wait.state, f_wait.display.title, f_wait.permit) == (OutState.CHECKING, "하차 인원 확인 중입니다", False)

    v_stuck = cy.step(make_verdict(K.EMPTY, now=20.0, confirm_id=2), latest, 20.0)
    f_stuck = out.step(v_stuck, 20.0)
    assert (f_stuck.state, f_stuck.display.action, f_stuck.permit) == (OutState.UNKNOWN, "call_admin", False)
    from_json(to_json(compose(f_stuck, v_stuck, 2, "t", frozenset({"RGB"}))))

    # 퇴장 일치 -> CONFIRMED + permit=True
    latest["RGB"] = rec("RGB", car_present=True, exit_total=1, confirm_id=2)
    v_ok = cy.step(make_verdict(K.EMPTY, now=25.0, confirm_id=2), latest, 25.0)
    f_ok = out.step(v_ok, 25.0)
    assert (f_ok.state, f_ok.display.title, f_ok.permit, f_ok.voice_name) == (
        OutState.CONFIRMED, "확인이 끝났습니다", True, "confirmed",
    )


def test_require_exit_match_false_confirms_after_fresh_confirm():
    cy = make_cycle(car_enter_ticks=1, require_exit_match=False)
    latest = {"A": rec("A"), "B": rec("B"), "RGB": rec("RGB", car_present=True, exit_total=None)}
    # 진입 직후 기존 confirm_id=1은 거부
    v0 = cy.step(make_verdict(K.EMPTY, now=0.0, confirm_id=1), latest, 0.0)
    assert v0.kind == K.CHECKING and v0.reason == "reconfirm_required" and v0.safe is False
    # 새 confirm_id=2 통과 시 CONFIRMED
    v1 = cy.step(make_verdict(K.EMPTY, now=0.5, confirm_id=2), latest, 0.5)
    assert v1.kind == K.EMPTY and v1.cycle.state == CycleState.CONFIRMED and v1.safe is True


def test_hub_cycle_config_loads_and_validates():
    cfg = load_hub_config("config/hub_c_cycle.yaml")
    assert cfg.hub.cycle is not None and cfg.hub.cycle.enabled is True
    assert cfg.hub.cycle.standby_permit is False and cfg.hub.cycle.car_enter_ticks == 2
    assert cfg.hub.cycle.exit_nodes == ["RGB"] and cfg.hub.cycle.interior_nodes == ["A", "B"]

    base = {"bind": "c:5005", "nodes": [{"name": "A", "address": "a:5006"}]}
    for bad_cycle in (
        {"enabled": True, "car_nodes": ["NOPE"]},
        {"enabled": True, "car_enter_ticks": 0},
        {"enabled": True, "car_leave_s": 0},
        {"enabled": True, "min_exits": -1},
        {"enabled": True, "stuck_timeout_s": 0},
    ):
        with pytest.raises(ConfigError):
            parse_hub_config({"hub": {**base, "cycle": bad_cycle}})


def _make_loopback_hub(clock: FakeClock, net: LoopbackNetwork, **cycle_opts):
    a, b, rgb = net.endpoint(("a", 5006)), net.endpoint(("b", 5007)), net.endpoint(("r", 5008))
    a.open(), b.open(), rgb.open()
    cycle_cfg = {
        "enabled": True, "car_nodes": ["RGB"], "exit_nodes": ["RGB"], "interior_nodes": ["A", "B"],
        "car_enter_ticks": 1, "require_exit_match": True, "min_exits": 1,
        **cycle_opts,
    }
    cfg = parse_hub_config({
        "hub": {
            "bind": "c:5005",
            "nodes": [
                {"name": "A", "address": "a:5006"},
                {"name": "B", "address": "b:5007"},
                {"name": "RGB", "address": "r:5008"},
            ],
            "cycle": cycle_cfg,
        },
        "outputs": [],
    })
    hub = Hub(cfg, clock, transport=net.endpoint(("c", 5005)), outputs=[], first_confirm_id=10)
    hub.transport.open()
    return hub, a, b, rgb


def _send_clear(ep, node, seq, cid=None, confirm=None, echo=None, hold=0, car=None, ex=None):
    ep.send(encode(Report(node, "b" + node, seq, State.CLEAR, True, 0, "clear", 100,
                          cid, confirm, echo, hold, car_present=car, exit_total=ex)), ("c", 5005))


def test_hub_integrates_cycle_over_loopback():
    clock = FakeClock()
    net = LoopbackNetwork(clock)
    hub, a, b, rgb = _make_loopback_hub(clock, net, min_exits=1)

    hub.tick()
    c_seq = decode(a.recv(0)[0]).seq
    decode(b.recv(0)[0]), decode(rgb.recv(0)[0])
    clock.advance(0.05)
    _send_clear(a, "A", 1, echo=c_seq, hold=10)
    _send_clear(b, "B", 1, echo=c_seq, hold=10)
    _send_clear(rgb, "RGB", 1, echo=c_seq, hold=10, car=False, ex=0)
    while hub.poll(0):
        pass
    v = hub.tick()
    assert v.kind == K.CHECKING and v.confirm_id == 10

    # 첫 재확인(10) 통과 -> STANDBY (standby_permit=False 기본 -> safe=False)
    c_seq2 = decode(a.recv(0)[0]).seq
    decode(b.recv(0)[0]), decode(rgb.recv(0)[0])
    clock.advance(0.2)
    _send_clear(a, "A", 2, 10, "empty", c_seq2, 0)
    _send_clear(b, "B", 2, 10, "empty", c_seq2, 0)
    _send_clear(rgb, "RGB", 2, 10, "empty", c_seq2, 0, car=False, ex=0)
    while hub.poll(0):
        pass
    v = hub.tick()
    assert v.kind == K.EMPTY and v.cycle.state == CycleState.STANDBY and v.safe is False
    c_seq3 = decode(a.recv(0)[0]).seq
    decode(b.recv(0)[0]), decode(rgb.recv(0)[0])

    # 차 진입 (여전히 옛 confirm_id=10 응답) -> reconfirm_required + Aggregator confirm_id 폐기
    clock.advance(0.2)
    _send_clear(a, "A", 3, 10, "empty", c_seq3, 0)
    _send_clear(b, "B", 3, 10, "empty", c_seq3, 0)
    _send_clear(rgb, "RGB", 3, 10, "empty", c_seq3, 0, car=True, ex=0)
    while hub.poll(0):
        pass
    v = hub.tick()
    assert v.kind == K.CHECKING and v.reason == "reconfirm_required" and v.cycle.state == CycleState.INSPECTING
    ctrl_reset = decode(a.recv(0)[0])
    decode(b.recv(0)[0]), decode(rgb.recv(0)[0])
    assert ctrl_reset.confirm_id is None

    # 다음 틱 -> Aggregator가 새 confirm_id=11 자동 발급 (데드락 없음)
    clock.advance(0.2)
    _send_clear(a, "A", 4, None, None, ctrl_reset.seq, 0)
    _send_clear(b, "B", 4, None, None, ctrl_reset.seq, 0)
    _send_clear(rgb, "RGB", 4, None, None, ctrl_reset.seq, 0, car=True, ex=0)
    while hub.poll(0):
        pass
    v = hub.tick()
    assert v.kind == K.CHECKING and v.reason == "confirming"
    ctrl_new = decode(a.recv(0)[0])
    decode(b.recv(0)[0]), decode(rgb.recv(0)[0])
    assert ctrl_new.confirm_id == 11

    # 새 confirm_id=11 통과했지만 퇴장 0 -> exit_count_wait
    clock.advance(0.2)
    _send_clear(a, "A", 5, 11, "empty", ctrl_new.seq, 0)
    _send_clear(b, "B", 5, 11, "empty", ctrl_new.seq, 0)
    _send_clear(rgb, "RGB", 5, 11, "empty", ctrl_new.seq, 0, car=True, ex=0)
    while hub.poll(0):
        pass
    v = hub.tick()
    assert v.kind == K.CHECKING and v.reason == "exit_count_wait" and v.cycle.state == CycleState.INSPECTING
    c_seq5 = decode(a.recv(0)[0]).seq
    decode(b.recv(0)[0]), decode(rgb.recv(0)[0])

    # 1명 퇴장 -> CONFIRMED + safe=True
    clock.advance(0.2)
    _send_clear(a, "A", 6, 11, "empty", c_seq5, 0)
    _send_clear(b, "B", 6, 11, "empty", c_seq5, 0)
    _send_clear(rgb, "RGB", 6, 11, "empty", c_seq5, 0, car=True, ex=1)
    while hub.poll(0):
        pass
    v = hub.tick()
    assert v.kind == K.EMPTY and v.cycle.state == CycleState.CONFIRMED and v.safe is True


def test_hub_cycle_invalidates_stale_confirm_id_without_deadlock():
    """🟠3 통합 재현: min_exits=0이어도 Hub가 기존 confirm_id를 폐기하고 새 재확인 완료 후에만 CONFIRMED."""
    clock = FakeClock()
    net = LoopbackNetwork(clock)
    hub, a, b, rgb = _make_loopback_hub(clock, net, min_exits=0)

    # 1. STANDBY에서 confirm_id=10 완료
    hub.tick()
    s1 = decode(a.recv(0)[0]).seq
    decode(b.recv(0)[0]), decode(rgb.recv(0)[0])
    clock.advance(0.05)
    for seq_n, ep, nm, ex in ((1, a, "A", None), (1, b, "B", None), (1, rgb, "RGB", 0)):
        _send_clear(ep, nm, seq_n, echo=s1, car=False if nm == "RGB" else None, ex=ex)
    while hub.poll(0):
        pass
    hub.tick()
    s2 = decode(a.recv(0)[0]).seq
    decode(b.recv(0)[0]), decode(rgb.recv(0)[0])

    clock.advance(0.2)
    for ep, nm in ((a, "A"), (b, "B"), (rgb, "RGB")):
        _send_clear(ep, nm, 2, 10, "empty", s2, 0, car=False if nm == "RGB" else None, ex=0 if nm == "RGB" else None)
    while hub.poll(0):
        pass
    v = hub.tick()
    assert v.kind == K.EMPTY and v.cycle.state == CycleState.STANDBY
    s3 = decode(a.recv(0)[0]).seq
    decode(b.recv(0)[0]), decode(rgb.recv(0)[0])

    # 2. 차 진입 직후(0.2초 뒤) 아직 confirm_id=10 -> min_exits=0이어도 절대 CONFIRMED 불가!
    clock.advance(0.2)
    for ep, nm in ((a, "A"), (b, "B"), (rgb, "RGB")):
        _send_clear(ep, nm, 3, 10, "empty", s3, 0, car=True if nm == "RGB" else None, ex=0 if nm == "RGB" else None)
    while hub.poll(0):
        pass
    v = hub.tick()
    assert v.cycle.state == CycleState.INSPECTING and v.kind == K.CHECKING and v.reason == "reconfirm_required"
    assert v.safe is False
    c_reset = decode(a.recv(0)[0])
    decode(b.recv(0)[0]), decode(rgb.recv(0)[0])
    assert c_reset.confirm_id is None

    # 3. 다음 틱에서 새 confirm_id=11 발급 -> 노드들이 11에 empty로 답한 뒤에야 CONFIRMED
    clock.advance(0.2)
    for ep, nm in ((a, "A"), (b, "B"), (rgb, "RGB")):
        _send_clear(ep, nm, 4, None, None, c_reset.seq, 0, car=True if nm == "RGB" else None, ex=0 if nm == "RGB" else None)
    while hub.poll(0):
        pass
    hub.tick()
    c_new = decode(a.recv(0)[0])
    decode(b.recv(0)[0]), decode(rgb.recv(0)[0])
    assert c_new.confirm_id == 11

    clock.advance(0.2)
    for ep, nm in ((a, "A"), (b, "B"), (rgb, "RGB")):
        _send_clear(ep, nm, 5, 11, "empty", c_new.seq, 0, car=True if nm == "RGB" else None, ex=0 if nm == "RGB" else None)
    while hub.poll(0):
        pass
    v = hub.tick()
    assert v.kind == K.EMPTY and v.cycle.state == CycleState.CONFIRMED and v.safe is True
