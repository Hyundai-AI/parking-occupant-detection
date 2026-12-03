"""진입 확인을 C(Hub)에 꽂는다 (psafe/hub/extension.py의 HubExtension).

    on_tick   입력(문·창문)과 노드 인원으로 EntryFSM 진행. 화면 터치(위저드가 대기를 벗어남)를 알린다
    wake      세는 동안(COUNTING) 노드를 깨운다 (위저드는 아직 대기)
    decorate  위저드 정보에 탑승 인원 N·진입 단계·안내 음성
    gate      (wizard.pass_gate) 모든 노드가 empty여도 아래면 통과하지 않는다 (WARN_UNKNOWN, 사유):
                N 모름                -> occupants_unverified
                M(RGB 하차) 모름      -> exit_count_unknown
                N != M                -> occupant_mismatch
              재검사(recheck)마다 다시 묻는다: 남아 있던 사람이 늦게 내려 RGB가 세면 N = M이 되어 풀린다.
              "비어 있음" 검사만으로는 풀리지 않는다 (닫힌 선팅 창문 너머는 비어 보이기 때문). 3회면 관리자 (기존 규칙)
    하차 M은 입구 문이 열린 시각부터 센다 (exit_counter.since_override)
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import replace

from psafe.common.verdict import Verdict, WizardStep
from psafe_v3.entry import EntryConfig, EntryFSM, EntryStep, node_counts
from psafe_v3.inputs import InputState

log = logging.getLogger("psafe_v3")


class EntryExtension:
    def __init__(self, cfg: EntryConfig, inputs: InputState):
        self.cfg = cfg
        self.inputs = inputs
        self.fsm = EntryFSM(cfg)
        self.hub = None
        self._was_standby = True
        self._last_step = self.fsm.step

    def attach(self, hub) -> None:
        if hub.wizard is None or hub.exit_counter is None:
            raise ValueError("psafe_v3 needs hub.wizard.enabled and hub.wizard.exit_nodes (RGB exit count)")
        unknown = [n for n in self.cfg.count_nodes if n not in hub.peers]
        if unknown:
            raise ValueError(f"entry.count_nodes: unknown node(s) {unknown} (known: {sorted(hub.peers)})")
        self.hub = hub
        hub.extension = self
        hub.wizard.pass_gate = self.gate
        hub.exit_counter.since_override = lambda: self.fsm.door_opened_at

    # ---- HubExtension --------------------------------------------------------

    def on_tick(self, hub, latest: Mapping, now: float) -> None:
        standby = hub.wizard.current == WizardStep.STANDBY
        if self._was_standby and not standby:
            self.fsm.session_started(now)
        self._was_standby = standby
        self.fsm.update(self.inputs.get("door"), self.inputs.get("window"),
                        node_counts(latest, self.cfg.count_nodes), now)
        if self.fsm.step != self._last_step:
            log.info("entry %s -> %s (N=%s%s)", self._last_step.value, self.fsm.step.value, self.fsm.occupants,
                     f", {self.fsm.unverified_reason}" if self.fsm.step == EntryStep.UNVERIFIED else "")
            self._last_step = self.fsm.step

    def wake(self, now: float) -> bool:
        return self.fsm.wake

    def decorate(self, verdict: Verdict, now: float) -> Verdict:
        w = verdict.wizard
        if w is None:
            return verdict
        return replace(verdict, wizard=replace(w, occupant_count=self.fsm.occupants, entry=self.fsm.step.value,
                                               announce=self.fsm.announce))

    # ---- 통과 전 확인 ----------------------------------------------------------

    def gate(self, now: float) -> str | None:
        n = self.fsm.occupants if self.fsm.step == EntryStep.COUNTED else None
        m = self.hub.exit_count_now(now) if self.hub is not None else None
        if n is None:
            why = "occupants_unverified"
        elif m is None:
            why = "exit_count_unknown"
        elif n != m:
            why = "occupant_mismatch"
        else:
            why = None
        log.info("entry gate: N=%s M=%s -> %s", n, m, why or "pass")
        return why
