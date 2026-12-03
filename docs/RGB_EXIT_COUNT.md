# RGB 하차 인원 ("출입문 하차 감지 N명 (참고)")

출입문 쪽 RGB 카메라가 **차에서 내려 출입문 쪽으로 나간 사람 수**를 세고, D 화면 Q1 등에 "출입문 하차 감지 N명 (참고)"를 보여 준다.
운전자는 자기가 아는 탑승 인원과 비교한다. **표시 전용**이다: 통과·허가 판정에는 쓰지 않는다 (판정은 지금처럼 A·B·RGB 검사).

## 흐름

```
RGB 노드 (대기 중에도 추론, link.rest_on_standby: false)
  exit_tracker: 발 위치(박스 하단 중앙)가 차 문 영역(exit_origin_roi)을 거쳐 출구선을 넘으면 exit_total +1
                (되돌아 넘으면 enter_total +1 -> 상쇄)
  -> Report.exit_total / enter_total (부팅 이후 누적, 기존 프로토콜 필드)
C (hub/exit_count.py)
  누적값이 바뀔 때마다 사건으로 기록. 세션(화면 터치 ~ 대기 복귀)마다
  [max(터치 - exit_window_s, 앞 세션이 끝난 시각), 지금] 동안의 (퇴장 - 재진입), 음수면 0
  (앞 세션 끝 이전은 앞 차량의 하차: 다음 차량에 더하지 않는다)
  -> 상태 JSON wizard.exit_count (모르면 null)
D (web/screen/app.js)
  Q1·STAY·PASS_Q2·WARN_OCCUPIED·WARN_UNKNOWN·CALL_ADMIN·ADMIN_WAIT 에서 "출입문 하차 감지 N명 (참고)". null이면 표시 안 함
```

"모름(null)"은 0명이 아니다. 이럴 때 null: RGB 무응답, exit_tracker 꺼짐, 센 구간 안에 RGB 재부팅(누적값 초기화).
C·RGB를 켜자마자 시험해도 숫자가 뜬다 (C가 켜지기 전 하차는 셀 수 없을 뿐이라 적게 셀 수는 있어도 더 세지는 않는다).

## 설정

| 파일 | 항목 | 값 |
|---|---|---|
| `config/field/node_rgb.yaml` | `link.rest_on_standby` | `false` (A·B는 기본 true = 대기 중 쉼) |
| | `exit_tracker.*` | **좌표는 임시값 — 현장에서 채운다 (아래)** |
| `config/field/hub_c.yaml` | `hub.wizard.exit_nodes` | `[RGB]` (빼면 표시 안 함) |
| | `hub.wizard.exit_window_s` | `120` 잠정: 내린 뒤 화면을 누르기까지의 상한 |

모델은 사람 박스만 있으면 된다. `model.options.weights`만 바꾼다 (팀 사람 모델 또는 COCO yolo26n ONNX, `end2end=False`로 내보낸 [1, 84, N] 출력).

## 12/05 현장에서 좌표 채우기 (RGB Pi)

1. RGB 노드 서비스를 멈추고 (카메라를 놓아 준다) 화면 1장에 격자를 그린다
   ```
   python -m psafe.tools.exitcheck --config config/field/node_rgb.yaml --snapshot runs/exit_grid.jpg
   ```
   구도: 출입문 쪽 위에서 차를 향해 **비스듬히** (정수리만 보이면 검출이 안 된다). 출구선 근처에서 머리~발이 다 보이게.
   설정 기본값이 이 구도다 (`exit_axis: y`, `exit_direction: 1` = 화면 아래쪽이 출입문). 보통 아래 2번은 영역·선 높이만 고친다
2. `exit_grid.jpg`를 PC로 가져와 0.1 격자를 보고 정한다
   - `exit_origin_roi`: 차 문 옆, 사람이 내려서 처음 서는 곳 (주황 사각형). 너무 좁으면 못 세고, 넓으면 행인도 센다
   - `exit_axis`: 출구선이 세로선이면 `x`, 가로선이면 `y`
   - `exit_line`: 차 문 영역과 출입문 사이 (빨간 선). 문 영역 바깥쪽에 둔다
   - `exit_direction`: 출입문 쪽이 좌표가 커지는 방향이면 `1`, 작아지는 방향이면 `-1` (빨간 화살표 EXIT)
3. PC에서 고쳐 커밋 -> Pi `git pull` -> 1번을 `--image`로 다시 그려 확인
4. 하차 장면을 녹화해(가능하면) PC에서 재생 확인: 실제 내린 인원과 `net_exits` 비교
   ```
   python -m psafe.tools.exitcheck --config config/field/node_rgb.yaml --video clip.mp4 --out runs/exitcheck --fps 4
   ```
   RGB에 `source.options.crop`을 켰다면 사진·영상도 같은 crop 화면이어야 좌표가 맞는다 (도구가 경고한다).
   `annotated.mp4`에서 발 위치 점이 주황 영역을 지나 빨간 선을 넘을 때 exit 가 오르는지 본다. `--fps`는 RGB 노드의 실제 추론 속도.

## 현장 기록 (시행마다)

실제 탑승 인원 · 실제 하차 인원 · 화면의 "출입문 하차 감지 N명" · 내린 뒤 터치까지 걸린 시간(exit_window_s 근거). C 로그에 `exit count A -> B` 줄이 남는다.

## 한계 (잠정)

- 여러 명이 붙어 걸으면 박스가 합쳐져 **덜 셀** 수 있다 (화면 숫자 < 실제 -> 운전자가 이상하다고 느끼는 쪽)
- 추적은 가장 가까운 발 위치 매칭(`max_match_dist`)이라 추론이 느리면(낮은 fps) 사람이 끊겨 못 셀 수 있다
- RGB는 대기 중에도 추론하므로 발열을 본다 (A·B는 그대로 쉰다)
