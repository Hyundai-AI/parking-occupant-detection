# 측면 인원 vs RGB 하차 인원 비교 ("차 안을 다시 살펴 주세요")

차가 비었는지를 숫자 두 개로 참고한다. **표시 전용이다: 통과·허가 판정은 그대로(A·B·RGB 검사)다.**

| 숫자 | 누가 | 뜻 |
|---|---|---|
| 측면 인원 (`wizard.recap.count`) | 카메라 노드 psafe_v2 (녹화 → 8장 → YOLO) | 문이 열릴 때 **보인** 최소 인원. 차 안에 남은 사람도 들어간다 |
| 하차 인원 (`wizard.exit_count`) | RGB exit_tracker → C (`docs/RGB_EXIT_COUNT.md`) | 차 문 영역을 떠나 출구선을 넘은 사람 수 |

**측면 > 하차** 이면 `wizard.exit_gap` = 차이 → 화면:
"출입문 하차 감지 2명 (참고) · 측면 카메라에 3명 보임: 차 안을 다시 살펴 주세요".
같거나 적으면 경고 없음. **"모두 내렸다"는 뜻이 아니다** (측면은 하한이라 그 반대는 말할 수 없다). 둘 중 하나라도 모르면 경고 없음.

## 근거 (12-03, 하차 장면 7개, `runs/exit_scenes`)

- 문이 열려 몸이 나오는 순간은 원본(전처리 없음)으로도 모든 장면에서 사람을 잡았다 (차 안 뒷좌석·진한 선팅은 어떤 전처리로도 0%)
- 측면 숫자는 "내린 수"가 아니다: 하차 없이 문만 여닫은 장면(2개)에서도 차 안 인원을 셌고, 시차 하차는 덜 셌다 → 한 방향 비교만 쓴다
- 320은 겹쳐 내린 사람을 놓쳤다 (실제 3: 320=2, 640=3) → 분석은 640 (현장 노드 모델이 이미 640x256)
- 멀리 보는 화면은 하차 중에도 움직임 최대 2.47 → 녹화 시작 기준 3.0 → 2.0

## 흐름

```
측면 카메라 노드 A·B (deploy/run.sh a|b -> python -m psafe_v2. RGB는 psafe 그대로)
  대기 중에도 녹화(RAM, 120 s = exit_window_s) -> 화면 터치(FIRST)·검사 요청(SECOND)에 동결 -> 8장 -> YOLO -> min_count
  -> RecapUploader: POST http://<C>:8080/api/recap/<boot>/<session>/<node> {"count": n} (+ 사람 사진)
     세션 키는 C의 Control.session. 분석 전(동결 때) 잡는다: 분석 중 세션이 바뀌면 업로더가 stale로 거른다.
     대기·C 무응답이면 보내지 않는다
C (hub/recap.py RecapStore, 메모리 전용)
  세션 안 노드별 최댓값(두 번 동결 중 큰 값) -> 측면 노드들의 합 = recap.count (exit 노드 RGB는 받지 않음)
  합인 이유: A·B는 서로 다른 쪽 문을 본다. 측면은 넉넉하게(같은 사람 중복 = 헛경고 쪽), RGB는 엄격하게
  Hub.tick: exit_count(RGB) 와 비교 -> exit_gap
D: wizard-info 줄 (WELCOME·SAFE·WARNING·Q1·WARN_UNKNOWN·ALERT·MANAGER)
```

## 설정

| 파일 | 항목 | 현장 값 |
|---|---|---|
| `config/field/hub_c.yaml` | `hub.recap.enabled` | `true` |
| | `hub.wizard.exit_nodes` | `[RGB]` |
| `config/v2/recording.yaml` | `analysis.upload` | `true` (주소는 노드 `evidence.url`의 C 서버) |
| | `recording.motion_threshold` | `2.0` |
| `deploy/run.sh` | 카메라 실행 | A·B `python -m psafe_v2` (예전처럼: `PSAFE_NO_V2=1 deploy/run.sh a`), RGB `python -m psafe` |

**C·A·B·RGB를 같이 업데이트한다.** Control에 선택 필드 `session`이 생겨서, 새 C의 Control을 예전 노드가 거부할 수 있다.

## 12/05 현장 확인

1. 노드 로그: `recording attached ... upload=http://<C>:8080/api/recap`
2. 터치 후 노드 로그 `analysis first s1: min_count=N`, C 상태 JSON `wizard.recap.count`
3. 시행마다 기록: 실제 탑승·하차 인원 / 측면 인원 / 하차 인원 / 경고 여부 / 분석 걸린 시간
4. Pi 부하: A·B는 녹화 인코딩 + 분석(threads 1)이 더해진다 (대기 중 실시간 추론은 쉼). RGB는 대기 중에도 추론. 첫 10분 온도·stale_frame
5. motion 2.0: 대기 중 1분 동안 저장 장수 (헛녹화가 많으면 2.5)
6. 전 보드 같은 코드: `--no-pull`로 실행한 보드가 있으면 예전 노드가 새 Control(session)을 거부한다

## 한계

- 측면 인원에 차 밖 행인이 섞이면 경고가 더 뜬다 (참고 경고라 안전 쪽)
- 분석은 터치 뒤 수 초 걸린다 (Pi 640 8장 약 4 s). 그 전에는 경고 없음
- 사진은 아직 화면에 쓰지 않는다. 쓸 때는 count가 갱신될 때만 사진을 덮도록 맞춘다 (인원·사진 불일치 방지)
