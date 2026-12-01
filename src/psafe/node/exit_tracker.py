"""RGB 노드용 차량 존재(car_present) + 출구 양방향(exit_total/enter_total) 추적기 (DEC-012). 순수 로직.

카메라 프레임의 검출 결과(FrameDetections)를 받아 세 가지 신호를 만든다:
    * car_present  car_roi 안에 차량(car/truck/bus)이 보이는가 (검사 전/후의 선)
    * exit_total   부팅 이후 출구선을 퇴장 방향(안 -> 밖)으로 통과한 누적 인원 (단조 증가)
    * enter_total  부팅 이후 출구선을 진입 방향(밖 -> 안)으로 통과한 누적 인원 (단조 증가)

과다 계수·오탐 방어 규칙:
    1. 출구선 앞뒤에 히스테리시스 구간(`[line - h, line + h]`)을 둔다. 각 트랙의 확정 위치(`side`)가
       `inside -> outside`로 완전히 넘어가면 `exit_total += 1`, `outside -> inside`로 완전히 넘어가면
       `enter_total += 1`을 센다. 경계 구간 안에서의 흔들림(jitter)은 0건이며, 경계를 완전히 넘었다
       되돌아오면 `exit - enter` 순(net) 인원이 자동 상쇄된다.
    2. 차량 검출 영역(`car_roi`, 넓음)과 퇴장 출발·재진입 판정 영역(`exit_origin_roi`, 차 문 근처 좁음)을
       분리한다(`exit_origin_roi` 미지정 시 `car_roi` 폴백).
    3. 사람 위치 판정(추적·출구선·`exit_origin_roi`)은 박스 전체 겹침(`touches`)이 아니라
       **발 위치(박스 하단 중앙점 `((x1 + x2) / 2, y2)`)**를 기준으로 한다. 세로로 긴 사람 박스의
       머리나 끝부분이 차 문 영역에 스쳐 행인이 퇴장·진입으로 잘못 세어지는 문제를 막는다.
"""

import math
from dataclasses import dataclass

import numpy as np

from psafe.node.config import ExitTrackerConfig
from psafe.common.packets import FrameDetections
from psafe.node.roi import Roi


@dataclass(frozen=True, slots=True)
class ExitStatus:
    car_present: bool | None
    exit_total: int
    enter_total: int


@dataclass
class _Track:
    tid: int
    fx: float                 # 발 위치 x (박스 하단 중앙)
    fy: float                 # 발 위치 y (박스 하단 y2)
    last_t: float
    side: str | None          # "inside" | "outside" | None (히스테리시스 구간 안)
    touched_origin: bool      # 발 위치가 exit_origin_roi(차 문 영역)를 거쳤는가
    pending_enter: bool = False  # outside -> inside 통과 직후 exit_origin_roi 도달 대기


class ExitTracker:
    def __init__(self, cfg: ExitTrackerConfig):
        self.cfg = cfg
        self.car_roi = Roi(cfg.car_roi)
        # presence: change -> 화면 변화로 "무언가 들어왔다" (모델이 차를 못 찾아도 된다)
        self.presence = None
        if cfg.presence == "change":
            from psafe.node.presence import ChangePresence   # OpenCV를 쓰므로 change일 때만 import
            self.presence = ChangePresence(
                cfg.car_roi, diff=cfg.change_diff, area=cfg.change_area, hold_s=cfg.change_hold_s,
                learn_s=cfg.change_learn_s, warmup_frames=cfg.change_warmup_frames,
            )
        self.last_changed_ratio: float | None = None   # change 방식의 마지막 변화 비율 (로그·튜닝용)
        self.origin_roi = Roi(cfg.exit_origin_roi if cfg.exit_origin_roi is not None else cfg.car_roi)
        self.car_classes = frozenset(cfg.car_classes)
        self._tracks: list[_Track] = []
        self._next_id = 1
        self._exit_total = 0
        self._enter_total = 0

    @property
    def exit_total(self) -> int:
        return self._exit_total

    @property
    def enter_total(self) -> int:
        return self._enter_total

    def step(self, dets: FrameDetections | None, image: np.ndarray | None = None) -> ExitStatus:
        """프레임 1장의 검출 결과 반영. dets가 None(카메라·검출기 이상)이면 car_present=None.
        image: 그 프레임 (presence: change일 때만 쓴다. 없으면 car_present=None)."""
        if dets is None:
            return ExitStatus(None, self._exit_total, self._enter_total)

        car_present: bool | None
        if self.presence is not None:
            sample = self.presence.update(image, dets.timestamp)
            car_present, self.last_changed_ratio = sample.present, sample.changed_ratio
        else:
            car_present = any(
                o.cls in self.car_classes and o.conf >= self.cfg.car_conf_low and self.car_roi.touches(o.bbox)
                for o in dets.objects
            )
        # 발 위치(박스 하단 중앙점)를 기준점으로 사용한다.
        persons: list[tuple[float, float]] = [
            ((o.bbox[0] + o.bbox[2]) / 2.0, o.bbox[3])
            for o in dets.objects
            if o.cls == "person" and o.conf >= self.cfg.person_conf_low
        ]
        self._update_tracks(persons, dets.timestamp)
        return ExitStatus(car_present, self._exit_total, self._enter_total)

    def _side_of(self, pos: float) -> str | None:
        line, h = self.cfg.exit_line, self.cfg.exit_hysteresis
        if self.cfg.exit_direction == 1:
            if pos <= line - h if h > 0 else pos < line:
                return "inside"
            if pos >= line + h:
                return "outside"
            return None
        if pos >= line + h if h > 0 else pos > line:
            return "inside"
        if pos <= line - h:
            return "outside"
        return None

    def _update_tracks(self, persons: list[tuple[float, float]], ts: float) -> None:
        ttl = self.cfg.track_ttl_s
        self._tracks = [tr for tr in self._tracks if ts - tr.last_t <= ttl]

        pairs: list[tuple[float, int, int]] = []
        for ti, tr in enumerate(self._tracks):
            for pi, (fx, fy) in enumerate(persons):
                dist = math.hypot(fx - tr.fx, fy - tr.fy)
                if dist <= self.cfg.max_match_dist:
                    pairs.append((dist, ti, pi))
        pairs.sort(key=lambda x: x[0])

        used_t: set[int] = set()
        used_p: set[int] = set()
        use_x = self.cfg.exit_axis == "x"
        req_origin = self.cfg.require_car_origin

        for _, ti, pi in pairs:
            if ti in used_t or pi in used_p:
                continue
            used_t.add(ti)
            used_p.add(pi)
            tr = self._tracks[ti]
            fx, fy = persons[pi]
            curr_pos = fx if use_x else fy
            in_origin = self.origin_roi.contains((fx, fy))
            if in_origin:
                tr.touched_origin = True
            new_side = self._side_of(curr_pos)

            if new_side == "outside":
                if tr.side == "inside" and (not req_origin or tr.touched_origin):
                    self._exit_total += 1
                    tr.touched_origin = in_origin     # 퇴장 완료 후 원점 이력 초기화
                tr.pending_enter = False
                tr.side = "outside"
            elif new_side == "inside":
                if tr.side == "outside":
                    if not req_origin or tr.touched_origin:
                        self._enter_total += 1
                        tr.pending_enter = False
                        tr.touched_origin = True
                    else:
                        # 출구선은 넘었지만 아직 차 문 영역(exit_origin_roi)에 닿지 않음 -> 도달 시 카운트
                        tr.pending_enter = True
                elif tr.pending_enter and tr.touched_origin:
                    self._enter_total += 1
                    tr.pending_enter = False
                tr.side = "inside"

            tr.fx, tr.fy, tr.last_t = fx, fy, ts

        for pi, (fx, fy) in enumerate(persons):
            if pi not in used_p:
                pos = fx if use_x else fy
                self._tracks.append(
                    _Track(
                        tid=self._next_id,
                        fx=fx,
                        fy=fy,
                        last_t=ts,
                        side=self._side_of(pos),
                        touched_origin=self.origin_roi.contains((fx, fy)),
                    )
                )
                self._next_id += 1
