"""상위 차량 검사 사이클 FSM (Pi C, DEC-012). 순수 로직: 입출력 없음, 시각은 인자로 받는다.
현장 미사용 (2026-12-07 RGB Pi 제외 이후): 보드 간 보고 형식과 묶여 있어 12/10 뒤에 정리한다 (docs/ARCHITECTURE.md §6.1).

기존 Aggregator(안전 코어)는 "지금 이 순간 구역에 사람이 없는가?"만 판정한다.
CycleFSM은 그 바깥에서 **검사 전(STANDBY) / 검사 중(INSPECTING) / 검사 후(CONFIRMED)**의
선을 그어, 차가 들어왔는데 검사를 거치지 않고 기존 EMPTY를 그대로 물려받는 문제를 막는다.

    STANDBY (차 없음, 대기)
        │  car_present 연속 N틱  또는  내부 카메라(A·B) 사람 감지 (Fail-Safe)
        ▼
    INSPECTING (차 있음, 검사 중 · 허가 잠금)
        │  ① 진입 시점 이후 새로 발급된 confirm_id로 Aggregator == EMPTY
        │  ② (옵션) RGB 순(net) 퇴장 인원 충족
        │      - 최초 입차: (exited - entered) >= max(min_exits, peak_inside)
        │      - 재탑승(enter_total 증가): (exited - entered) >= 0 and exited >= peak_inside
        ▼
    CONFIRMED (이번 차 검사 완료 · 입고 허가)
        │  car_present=False가 car_leave_s 연속 -> STANDBY
        │  RGB 차 문 재진입(enter_total 증가)   -> INSPECTING (재탑승 인원이 다시 나가야 복귀)
        │  내부 카메라(A·B) 사람 재감지         -> INSPECTING (퇴장 기준선·confirm_id 재설정)

안전 불변식:
    1. CycleFSM은 Aggregator의 OCCUPIED·UNKNOWN·CHECKING을 절대 EMPTY로 끌어올리지 않는다.
       오직 EMPTY를 유지하거나 CHECKING·UNKNOWN으로 강등(차단)할 수만 있다.
    2. 내부 최대 인원(peak_inside)은 내부 카메라 count의 max만 쓴다 (A+B 합산 금지).
    3. 검사 진입·재진입 트리거는 차량 존재(car_present), 내부 카메라(interior_nodes)의 사람 감지,
       또는 CONFIRMED 중 RGB의 차 문 방향 재진입(enter_total 증가)으로 제한한다.
       외부 RGB에만 행인이 지나갈 때는 Aggregator가 이미 OCCUPIED로 허가를 막으므로 안전성은
       유지하면서 영구 차단을 방지한다.
    4. 검사 진입 시 기존 confirm_id를 기록하고 무효화 요청(take_confirm_reset)을 올린다.
       min_exits=0 등 설정과 무관하게, 진입 후 새로 완료된 CONFIRM(새 confirm_id)만 인정한다.
    5. RGB 퇴장·진입 인원은 UDP 리셋 명령을 쓰지 않는다. RGB가 부팅 이후 단조 증가하는
       exit_total·enter_total을 보내고, C가 시점별 기준값을 스냅샷해 차이로 순(net) 인원을
       계산한다. RGB가 재시작해 boot가 바뀌면 기준이 깨진 것이므로 보수적으로 불일치(None) 처리한다.
    6. 무한 미닫힘(카운트 불일치 지속): stuck_timeout_s 초과 시 UNKNOWN(exit_count_mismatch)과
       CycleInfo.stuck=True를 낸다. 휴리스틱 복구 정책(관리자 호출·시간 연장·알람 등)은
       TODO 슬롯으로 남겨 두고, 자동 해제는 하지 않는다.
"""

from collections.abc import Mapping, Sequence
from dataclasses import replace

from psafe.hub.config import CycleConfig
from psafe.common.messages import Report
from psafe.common.packets import State
from psafe.common.peer import Received
from psafe.common.verdict import CycleInfo, CycleState, Verdict, VerdictKind

# 근거가 있는 상태의 count만 peak_inside에 반영 (FAULT·INIT의 count는 무시)
_COUNTED = (State.OCCUPIED, State.VERIFYING, State.CLEAR)


class CycleFSM:
    def __init__(self, nodes: Sequence[str], cfg: CycleConfig | None = None):
        if not nodes or len(set(nodes)) != len(nodes):
            raise ValueError(f"nodes must be non-empty and unique, got {nodes!r}")
        self.nodes = tuple(nodes)
        self.cfg = cfg or CycleConfig(enabled=True)
        self.car_nodes = tuple(self.cfg.car_nodes) if self.cfg.car_nodes else self.nodes
        self.exit_nodes = tuple(self.cfg.exit_nodes)
        if self.cfg.interior_nodes:
            self.interior_nodes = tuple(self.cfg.interior_nodes)
        else:
            ex = set(self.exit_nodes)
            self.interior_nodes = tuple(n for n in self.nodes if n not in ex)

        self.state = CycleState.STANDBY
        self._enter_streak = 0
        self._leave_since: float | None = None
        self._mismatch_since: float | None = None
        self._peak_inside = 0
        # 검사 진입 시점의 confirm_id. 이 번호(또는 None)의 EMPTY는 진입 전 잔여 결과이므로 거부한다.
        self._stale_confirm_id: int | None = None
        self._need_confirm_reset = False
        # True면 CONFIRMED 뒤 RGB enter_total 증가로 재진입한 사이클 (초기 차 안 인원 = 0, 재진입 인원 전원 퇴장 요구)
        self._reentry_mode = False
        # 최근 관측한 노드별 (boot, exit_total, enter_total).
        self._last_counters: dict[str, tuple[str, int, int]] = {}
        # 현재 INSPECTING 사이클의 기준 스냅샷: 노드별 (boot, base_exit, base_enter).
        self._exit_base: dict[str, tuple[str, int, int]] = {}
        # CONFIRMED 진입 시점의 노드별 (boot, enter_total). 이보다 증가하면 재탑승으로 보고 재검사한다.
        self._confirmed_enter: dict[str, tuple[str, int]] = {}

    def take_confirm_reset(self) -> bool:
        """Aggregator의 confirm_id 폐기가 필요하면 True를 한 번 반환하고 플래그를 내린다."""
        need = self._need_confirm_reset
        self._need_confirm_reset = False
        return need

    def step(
        self,
        verdict: Verdict,
        latest: Mapping[str, Received[Report] | None],
        now: float,
    ) -> Verdict:
        """Aggregator의 판정(verdict)에 상위 사이클 규칙을 얹어 최종 Verdict를 돌려준다."""
        self._update_last_counters(latest)
        car_obs = self._observe_car(latest)

        if self.state == CycleState.STANDBY:
            return self._step_standby(verdict, latest, car_obs, now)
        if self.state == CycleState.INSPECTING:
            return self._step_inspecting(verdict, latest, car_obs, now)
        return self._step_confirmed(verdict, latest, car_obs, now)

    # ---- 상태별 처리 --------------------------------------------------------

    def _step_standby(
        self,
        verdict: Verdict,
        latest: Mapping[str, Received[Report] | None],
        car_obs: bool | None,
        now: float,
    ) -> Verdict:
        # Fail-Safe: 차량 감지가 실패(False/None)해도 내부 카메라(A·B)가 사람을 보면 즉시 검사 진입.
        # 외부 RGB에만 행인이 보일 때는 Aggregator가 이미 OCCUPIED로 막으므로 STANDBY를 유지한다.
        if self._interior_occupied(verdict):
            self._enter_inspecting(verdict, latest, reentry_by_enter=False)
            return self._attach(verdict, car_obs, self._compute_net_exited(latest), "person_detected", permit_allowed=False)

        if car_obs is True:
            self._enter_streak += 1
            if self._enter_streak >= self.cfg.car_enter_ticks:
                self._enter_inspecting(verdict, latest, reentry_by_enter=False)
                return self._step_inspecting(verdict, latest, car_obs, now, entered_reason="car_entered")
        else:
            self._enter_streak = 0

        if verdict.kind != VerdictKind.EMPTY:
            return self._attach(verdict, car_obs, None, verdict.reason, permit_allowed=False)

        permit_allowed = self.cfg.standby_permit
        return self._attach(verdict, car_obs, None, "standby", permit_allowed=permit_allowed)

    def _step_inspecting(
        self,
        verdict: Verdict,
        latest: Mapping[str, Received[Report] | None],
        car_obs: bool | None,
        now: float,
        entered_reason: str | None = None,
    ) -> Verdict:
        self._update_peak_inside(latest)
        deltas = self._compute_deltas(latest)
        net_exited = None if deltas is None else deltas[0] - deltas[1]

        # 안전 코어가 EMPTY가 아니면 절대 풀지 않는다 (불변식 1)
        if verdict.kind != VerdictKind.EMPTY:
            self._mismatch_since = None
            reason = entered_reason or verdict.reason
            return self._attach(verdict, car_obs, net_exited, reason, permit_allowed=False)

        # 불변식 4: 검사 진입 전 발급된 confirm_id의 EMPTY는 이어받지 않는다 (min_exits 설정과 무관).
        if verdict.confirm_id is None or verdict.confirm_id == self._stale_confirm_id:
            self._mismatch_since = None
            downgraded = replace(verdict, kind=VerdictKind.CHECKING, reason="reconfirm_required", confirm_id=None)
            return self._attach(downgraded, car_obs, net_exited, "reconfirm_required", permit_allowed=False)

        # 새 confirm_id로 EMPTY(사람 0명 + CONFIRM 통과) -> 퇴장 교차검증 확인
        if not self.cfg.require_exit_match:
            return self._enter_confirmed(verdict, latest, car_obs, net_exited)

        if deltas is not None:
            exited_delta, entered_delta = deltas
            if self._reentry_mode:
                # 재탑승 사이클: 밖에서 다시 들어간 인원(entered_delta)과 내부 관측 최대(peak_inside) 이상 퇴장 필요
                passed = exited_delta >= max(entered_delta, self._peak_inside)
            else:
                # 최초 입차 사이클: 차를 타고 들어온 초기 인원 + 이후 재진입 인원 모두 퇴장 필요
                required = max(self.cfg.min_exits, self._peak_inside)
                passed = (exited_delta - entered_delta) >= required
            if passed:
                return self._enter_confirmed(verdict, latest, car_obs, net_exited)

        # 현재 카메라는 EMPTY지만 퇴장 인원이 아직 부족하거나 알 수 없음 -> 강등(차단)
        if self._mismatch_since is None:
            self._mismatch_since = now

        if now - self._mismatch_since >= self.cfg.stuck_timeout_s:
            # TODO(stuck-policy): 무한 미닫힘 휴리스틱 복구 정책 슬롯 (DEC-012).
            # 후보: 관리자 호출·시간 연장 버튼·경고 알람 등. 현재는 안전 우선으로 UNKNOWN 유지.
            downgraded = replace(verdict, kind=VerdictKind.UNKNOWN, reason="exit_count_mismatch")
            return self._attach(downgraded, car_obs, net_exited, "exit_count_mismatch", stuck=True, permit_allowed=False)

        downgraded = replace(verdict, kind=VerdictKind.CHECKING, reason="exit_count_wait")
        return self._attach(downgraded, car_obs, net_exited, "exit_count_wait", permit_allowed=False)

    def _step_confirmed(
        self,
        verdict: Verdict,
        latest: Mapping[str, Received[Report] | None],
        car_obs: bool | None,
        now: float,
    ) -> Verdict:
        # 1. 검사 완료 뒤 차 문 쪽으로 재진입(enter_total 증가) -> 즉시 INSPECTING으로 재검사 (선팅 차 재탑승 방어)
        if self._enter_increased(latest):
            self._enter_inspecting(verdict, latest, reentry_by_enter=True)
            return self._step_inspecting(verdict, latest, car_obs, now, entered_reason="reentered")

        # 2. 검사 완료 뒤 내부 카메라(A·B)가 사람을 다시 보면 즉시 INSPECTING으로 재진입.
        # 외부 RGB에만 행인이 지나갈 때는 아래 분기에서 permit_allowed=False로 막되 CONFIRMED를 유지한다.
        if self._interior_occupied(verdict):
            self._enter_inspecting(verdict, latest, reentry_by_enter=False)
            return self._attach(verdict, car_obs, 0 if self._exit_base else None, "reentered", permit_allowed=False)

        if verdict.kind != VerdictKind.EMPTY:
            self._leave_since = None
            net_exited = self._compute_net_exited(latest)
            return self._attach(verdict, car_obs, net_exited, verdict.reason, permit_allowed=False)

        # 3. 차가 떠남(car_present=False 지속) -> STANDBY로 초기화
        if car_obs is False:
            if self._leave_since is None:
                self._leave_since = now
            elif now - self._leave_since >= self.cfg.car_leave_s:
                self._reset_to_standby()
                return self._attach(verdict, car_obs, None, "standby", permit_allowed=self.cfg.standby_permit)
        else:
            self._leave_since = None

        net_exited = self._compute_net_exited(latest)
        return self._attach(verdict, car_obs, net_exited, "confirmed", permit_allowed=True)

    # ---- 내부 도우미 --------------------------------------------------------

    def _enter_inspecting(
        self,
        verdict: Verdict,
        latest: Mapping[str, Received[Report] | None],
        *,
        reentry_by_enter: bool,
    ) -> None:
        self.state = CycleState.INSPECTING
        self._enter_streak = 0
        self._leave_since = None
        self._mismatch_since = None
        self._peak_inside = 0
        self._stale_confirm_id = verdict.confirm_id
        self._need_confirm_reset = True
        self._reentry_mode = reentry_by_enter

        if reentry_by_enter:
            # 재탑승 직전(CONFIRMED 시점)의 enter_total을 기준선으로 유지해, 방금 들어간 인원까지 모두 퇴장 요구
            base: dict[str, tuple[str, int, int]] = {}
            for n, (boot, curr_exit, curr_enter) in self._last_counters.items():
                conf = self._confirmed_enter.get(n)
                base_enter = conf[1] if conf is not None and conf[0] == boot else curr_enter
                base[n] = (boot, curr_exit, base_enter)
            self._exit_base = base
        else:
            self._exit_base = dict(self._last_counters)

        self._confirmed_enter = {}
        self._update_peak_inside(latest)

    def _enter_confirmed(
        self,
        verdict: Verdict,
        latest: Mapping[str, Received[Report] | None],
        car_obs: bool | None,
        net_exited: int | None,
    ) -> Verdict:
        self.state = CycleState.CONFIRMED
        self._leave_since = None
        self._mismatch_since = None
        self._stale_confirm_id = None
        self._reentry_mode = False
        self._confirmed_enter = {
            n: (boot, curr_enter)
            for n, (boot, _, curr_enter) in self._last_counters.items()
        }
        return self._attach(verdict, car_obs, net_exited, "confirmed", permit_allowed=True)

    def _reset_to_standby(self) -> None:
        self.state = CycleState.STANDBY
        self._enter_streak = 0
        self._leave_since = None
        self._mismatch_since = None
        self._peak_inside = 0
        self._stale_confirm_id = None
        self._need_confirm_reset = False
        self._reentry_mode = False
        self._exit_base = {}
        self._confirmed_enter = {}

    def _interior_occupied(self, verdict: Verdict) -> bool:
        return any(
            v.node in self.interior_nodes
            and v.alive
            and (v.count > 0 or v.state == State.OCCUPIED or v.confirm == "occupied")
            for v in verdict.nodes
        )

    def _observe_car(self, latest: Mapping[str, Received[Report] | None]) -> bool | None:
        saw_false = False
        for n in self.car_nodes:
            rec = latest.get(n)
            if rec is None or rec.msg.car_present is None:
                continue
            if rec.msg.car_present:
                return True
            saw_false = True
        return False if saw_false else None

    def _update_peak_inside(self, latest: Mapping[str, Received[Report] | None]) -> None:
        counts = [
            rec.msg.count
            for n in self.interior_nodes
            if (rec := latest.get(n)) is not None and rec.msg.state in _COUNTED
        ]
        if counts:
            self._peak_inside = max(self._peak_inside, max(counts))

    def _update_last_counters(self, latest: Mapping[str, Received[Report] | None]) -> None:
        for n in self.exit_nodes:
            rec = latest.get(n)
            if rec is not None and rec.msg.exit_total is not None:
                enter_val = rec.msg.enter_total if rec.msg.enter_total is not None else 0
                self._last_counters[n] = (rec.msg.boot, rec.msg.exit_total, enter_val)

    def _enter_increased(self, latest: Mapping[str, Received[Report] | None]) -> bool:
        for n in self.exit_nodes:
            rec = latest.get(n)
            conf = self._confirmed_enter.get(n)
            if rec is None or rec.msg.enter_total is None or conf is None:
                continue
            conf_boot, conf_enter = conf
            if rec.msg.boot == conf_boot and rec.msg.enter_total > conf_enter:
                return True
        return False

    def _compute_deltas(self, latest: Mapping[str, Received[Report] | None]) -> tuple[int, int] | None:
        if not self.exit_nodes:
            return None
        total_exit = 0
        total_enter = 0
        for n in self.exit_nodes:
            rec = latest.get(n)
            base = self._exit_base.get(n)
            if rec is None or rec.msg.exit_total is None or base is None:
                return None
            base_boot, base_exit, base_enter = base
            if rec.msg.boot != base_boot:
                return None                        # RGB 재시작 -> 기준선 무효 (보수적 처리)
            enter_val = rec.msg.enter_total if rec.msg.enter_total is not None else 0
            d_exit = rec.msg.exit_total - base_exit
            d_enter = enter_val - base_enter
            if d_exit < 0 or d_enter < 0:
                return None                        # 단조 증가 위반 -> 믿지 않음
            total_exit += d_exit
            total_enter += d_enter
        return total_exit, total_enter

    def _compute_net_exited(self, latest: Mapping[str, Received[Report] | None]) -> int | None:
        deltas = self._compute_deltas(latest)
        return None if deltas is None else deltas[0] - deltas[1]

    def _attach(
        self,
        verdict: Verdict,
        car_obs: bool | None,
        exited: int | None,
        reason: str,
        *,
        stuck: bool = False,
        permit_allowed: bool,
    ) -> Verdict:
        info = CycleInfo(
            state=self.state,
            car_present=car_obs,
            peak_inside=self._peak_inside,
            exited=exited,
            reason=reason,
            stuck=stuck,
            permit_allowed=permit_allowed,
        )
        return replace(verdict, cycle=info)
