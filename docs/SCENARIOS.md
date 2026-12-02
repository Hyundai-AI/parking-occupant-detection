# 시나리오 — 터치 위저드 방식에서 무엇을 책임지고 무엇을 보류했나

- **작성일:** 2026-12-01 · **구현 반영:** 팀 `main`(PR #33)
- **용도:** 구현의 완료 기준(메인 시나리오), 다룬 엣지 케이스와 보류한 엣지 케이스의 목록, 현장 시험 체크리스트.
- **읽는 법:** 메인 시나리오(M)는 **반드시 통과**해야 하는 흐름, 안전 불변식(I)은 **어떤 경우에도 깨지면 안 되는** 규칙, 엣지 케이스(E)는 상태가 `대응함` 또는 `보류`.
- 테스트 이름이 `(예정)`인 항목은 아직 코드가 없다. 구현 단위가 끝날 때마다 실제 테스트 이름으로 바꾼다.

---

## 0. 왜 바꿨나 (요약)

현장 통합 시험(`e2e2`~`codex_e2e8`)에서 자동 검사 사이클(DEC-012)은 7회 모두 허가 0회였고, D 화면은 409번 바뀌었다.

| # | 문제 | 원인 |
|---|---|---|
| P1 | 노드 → C 통신 지연 중앙값 약 800 ms (최대 5.3 s) | Wi-Fi 절전·혼잡. 판정 기준(500 ms / 1000 ms)은 수십 ms를 전제로 잡혀 있었다 |
| P2 | RGB의 "차 진입" 트리거를 설계·시험하기 어렵다 | 차 검출 모델 없음, 출구선 튜닝 부담, 차·사람·조명을 한꺼번에 맞춰야 함 |
| P3 | 시작(차 진입)과 끝(전원 퇴장)이 분리되지 않았다 | 차 검출과 사람 계수가 한 노드에 묶임. 단발 오탐이 `peak_inside`에 영구히 남음(4, 7명) |
| P4 | 15초 리셋 타이머가 끝없이 처음부터 다시 셌다 | 통신 때문인 UNKNOWN 1틱에도 타이머를 0으로 되돌림 |

**종합:** 시스템이 이벤트의 시작과 끝을 흔들리는 연속 신호만 보고 스스로 알아내려 했다 → 상태가 너무 자주 바뀌고 지나치게 엄격했다.

**새 방향:** 시작과 끝은 이용자가 외부 화면(Pi D, DEC-001)에서 선언하고, 시스템은 그 순간 한 번만 검사한다. 민감한 모델은 "뭔가 보이면 직접 확인해 보세요"라는 알림으로 쓴다.

---

## 1. 흐름

```
Q1 ──────Y──► DETECTING ──모든 카메라 empty──► PASS_Q2 ──Y──► PERMIT ──permit_hold_s──► Q1
  ▲   └─N─┘        │                               └──N / input_timeout_s──► Q1
  │                ├──한 대라도 occupied──► WARN_OCCUPIED ──"확인했습니다 · 다시 검사"──► DETECTING (재검사)
  │                └──fault·무응답·시간 초과──► WARN_UNKNOWN ──"다시 검사"──► DETECTING (재검사)
  │                (최초 검사 포함 연속 실패가 max_retries(3)회가 되면 → CALL_ADMIN. 어느 단계든 SOS → CALL_ADMIN)
  └──────── 취소 (WARN_*) / 관리자 초기화 (CALL_ADMIN) ◄────────┘
```

| 단계 | 화면 | 신호등 | 허가 |
|---|---|---|---|
| Q1 | "사람이 모두 내렸습니까?" [예, 모두 내렸습니다 / 아니오] (시작 화면. 별도 '터치해서 시작' 단계는 두지 않는다) | 노랑 | 없음 |
| DETECTING | "차량 내부를 확인하고 있습니다" (로딩) | 노랑 | 없음 |
| PASS_Q2 | 제목 "사람이 감지되지 않았습니다", 본문 "주차하시겠습니까?" [예, 주차합니다 / 아니오] | 초록 | 없음 |
| PERMIT | "입고를 시작합니다" | 초록 | **있음** |
| WARN_OCCUPIED | "차량 안에서 무언가 감지되었습니다" + 감지한 카메라 이름 + 감지 박스만 자른 사진(받은 경우, E12·E14) [확인했습니다 · 다시 검사 / 취소] | 빨강 | 없음 |
| WARN_UNKNOWN | "차량 내부를 확인할 수 없습니다" + 확인하지 못한 카메라 이름, 유리창 개방 안내 [다시 검사 / 취소] | 빨강 | 없음 |
| CALL_ADMIN | "관리자의 확인이 필요합니다" [관리자 초기화]. 마지막 검사가 사람 감지였으면 그 사진도 표시. 실제 관리자 알림은 구현 전 | 빨강 | 없음 |

- SOS는 단계별 버튼이 아니라 화면의 별도 버튼이다. 어느 단계에서든 CALL_ADMIN으로 가고 허가를 풀지 않는다(I8). 관리자 호출 조건 확정은 TODO다.
- 판정은 C만 한다. D는 버튼 입력만 C에 전달하고, 화면·신호등·음성은 C가 SSE로 내려 준 상태만 그린다.
- C의 자동 검사 사이클(`CycleFSM`, DEC-012)은 현장 설정에서 끈다. 코드는 위저드가 실기에서 확인될 때까지 남겨 둔다.

---

## 2. 메인 시나리오 (반드시 통과)

| ID | 상황 | 기대 결과 | 테스트 | 현장 |
|---|---|---|---|---|
| M1 | 정상 통과: 모두 내림 → Q1 예 → 검사 → Q2 예 | DETECTING(노랑) → PASS_Q2(초록, 허가 없음) → PERMIT(초록, 허가) → `permit_hold_s` 뒤 Q1 | `test_wizard.py::test_m1_happy_path` | □ |
| M2 | 주차 거절: PASS_Q2에서 아니오 | Q1으로. 허가는 한 번도 나가지 않음 | `test_wizard.py::test_m2_q2_no` | □ |
| M3 | 사람(또는 물체) 감지 → 이용자 확인 → 재검사 통과 | WARN_OCCUPIED(빨강 + 감지 카메라 이름) → "확인했습니다 · 다시 검사" → DETECTING → PASS_Q2 | `test_wizard.py::test_m3_occupied_then_recheck_pass` | □ |
| M4 | 재검사를 계속 실패 | **최초 검사를 포함해 연속 실패 3회째**(= 재검사 2회 허용)에 CALL_ADMIN. 관리자 초기화 전까지 빨강 유지. 실패는 WARN_OCCUPIED와 WARN_UNKNOWN을 합쳐 센다 | `test_wizard.py::test_m4_retries_exhausted` | □ |
| M5 | 확인 불가 (카메라 고장 / 노드 무응답 / 검사 시간 초과) | `WARN_UNKNOWN`에서 ‘차량 내부를 확인할 수 없습니다’. 이번 실패로 연속 한도에 닿으면 `CALL_ADMIN` | `test_wizard.py::test_m5_unknown_separate_from_occupied` | □ |
| M6 | Q1에서 아니오 | Q1에 그대로 머무름 (검사하지 않음) | `test_wizard.py::test_m6_q1_no` | □ |
| M7 | PASS_Q2에서 아무것도 누르지 않음 | Q2 진입부터 `input_timeout_s`(현장 30초)를 센다. 제한에 이르면 Q1으로 돌아간다. 제한 시각에 도착한 ‘예’는 받지 않는다(입력 처리 전에도 시간 제한을 먼저 적용) | `test_wizard.py::test_m7_input_timeout`, `test_m7_q2_yes_at_deadline_is_ignored` | □ |
| M8 | WARN_* 에서 취소 | Q1으로. **연속 실패 횟수를 0으로 초기화**한다 (PASS_Q2 도달 시에도 0으로) | `test_wizard.py::test_m8_cancel_resets_failures` | □ |

---

## 3. 안전 불변식 (어떤 경우에도)

| ID | 규칙 | 테스트 |
|---|---|---|
| I1 | **허가는 PERMIT에서만.** 초록(허가 없음)은 PASS_Q2에서만. Q1·DETECTING은 초록이 될 수 없다 | `test_wizard.py::test_i1_green_only_after_pass` |
| I2 | **WARN_* 에서 PASS_Q2·PERMIT로 가는 길은 재검사(DETECTING) 통과뿐.** 어떤 버튼·API로도 건너뛸 수 없다 | `test_wizard.py::test_i2_no_bypass_from_warn` |
| I3 | `empty`·`occupied`는 이번 요청을 받은 뒤 찍은 프레임으로 판단한다. 프레임 없는 장애도 요청 뒤에 판단했으면 `fault`로 답한다. 검사 결과에는 현재 `confirm_id`의 `Report.confirm`만 사용한다. Q1 ‘예’와 재검사마다 새 번호를 쓴다 | 기존 `ConfirmTracker` 테스트 + `test_wizard.py::test_i3_fresh_confirm_per_detecting` |
| I4 | 통과하려면 이번 검사에서 모든 노드의 유효한 `empty`를 받아 둬야 한다. 아직 답이 없는 노드가 있으면 기다리고, 시간 초과 시 확인 불가다. `fault`가 남아 있으면 통과하지 않는다. 저장한 `empty`는 그 노드가 계속 살아 있고(같은 `boot`) 지금도 `empty`라고 보고할 때만 통과 근거가 된다(E2·E4). 제한 시간을 넘긴 뒤 도착한 `empty`로는 통과하지 않는다 | `test_wizard.py::test_i4_missing_node_is_unknown_after_timeout`, `test_no_new_empty_after_timeout` |
| I5 | 사람 감지가 확인 불가보다 우선한다. 한 대는 `occupied`, 한 대는 무응답이면 사람 감지다. 이번 실패로 합산 연속 한도에 닿으면 `CALL_ADMIN`, 그 전에는 `WARN_OCCUPIED`로 간다 | `test_wizard.py::test_i5_occupied_over_fault` |
| I6 | **결과 고정:** DETECTING이 끝나면 그 결과로 상태를 고정한다. 이후 통신이 흔들려도 화면은 이용자 입력이나 시간 제한으로만 바뀐다 (P4 대응) | `test_wizard.py::test_i6_result_latched` |
| I7 | D가 C와 연결을 잃으면 빨강으로 바꾸고 위저드 패널을 숨긴다. 상단 SOS는 별도 버튼이다 | 기존 D fail-safe 테스트 + `test_wizard_screen.py::test_js_buttons_follow_actions_and_hide_on_fault` |
| I8 | SOS는 허가를 풀지 않는다 (DEC-008) | `test_wizard.py::test_i8_sos_never_permits` |
| I9 | 지금 단계와 맞지 않는 버튼 입력은 무시한다 (예: DETECTING 중 `q2_yes`) | `test_wizard.py::test_i9_wrong_step_or_stale_token_ignored` |

---

## 4. 엣지 케이스

| ID | 상황 | 지금 동작 | 상태 |
|---|---|---|---|
| E1 | **PASS_Q2 또는 PERMIT 중 누군가 다시 탐** (실내 카메라가 사람을 봄) | 노드는 계속 추론하지만, PASS_Q2·PERMIT 중 재감지는 판정에 반영하지 않는다. 검사 결과를 그대로 유지한다 | **범위 밖** (2026-12-01 팀 결정, DEC-013). 운영(관리자·안내)으로 다룬다 |
| E2 | DETECTING 중 Wi-Fi 끊김 | `node_timeout_ms`(현장 2.5초)보다 짧은 끊김은 마지막 보고가 남아 있어 저장한 답을 유지한다. 그보다 길게 끊겨 무응답이 되면 그 노드의 저장한 `empty`를 버린다(끊긴 동안 사람이 보였을 수 있다). 다시 연결되어 새 `empty`를 보내면 받는다. 답이 부족한 채 `confirm_timeout_s`를 넘기면 확인 불가다. 연속 실패 한도 전에는 `WARN_UNKNOWN`, 한도에 닿으면 `CALL_ADMIN` | 대응함 (`test_inspection_remembers_answers_across_link_blips`, `test_e2_silent_node_loses_empty`, `test_e2_silent_node_can_answer_again`) |
| E3 | Q1 예 직후 사람이 아직 차 옆·문 근처에 있음 | 카메라에 잡히면 사람 감지 → 경고에서 확인 후 재검사. 연속 실패 한도에 닿으면 관리자 호출 | 대응함 (재검사로 해소). "Q1 예 후 N초 기다렸다 검사" 지연은 **보류** |
| E15 | **RGB(외부) 화면에 버튼을 누르는 이용자 자신이 잡힘** | RGB도 검사 대상이라 Q1 ‘예’ 뒤 사람 감지가 날 수 있다 (연속 실패 한도 전 `WARN_OCCUPIED`, 한도 도달 시 `CALL_ADMIN`) (`fake_wizard` 키 3으로 재현) | **설치 시 대응 필요:** RGB `fsm.roi`에서 화면(Pi D) 앞 자리를 뺀다 (`config/field/node_rgb.yaml` 머리말). 안 되면 RGB를 검사에서 빼는 결정이 필요 |
| E4 | 검사 중 노드 재부팅 | 노드는 같은 번호를 새로 받은 뒤의 프레임으로 다시 검사한다. C는 `boot`가 바뀌거나 같은 번호에 `pending`이 오면 그 노드의 이전 `empty`를 버리고, 재부팅 뒤 새로 확인한 `empty`(근거 나이 검사 포함)를 기다린다 | 대응함 (`test_e4_rebooted_node_loses_empty`, `test_e4_rebooted_node_with_new_boot_empty_still_needs_fresh_answer`, `test_pending_after_empty_drops_answer`) |
| E5 | 이전 검사의 늦은 응답이 도착 | confirm_id가 달라 무시 | 대응함 (기존 confirm_id 규칙) |
| E6 | C 재시작 | 위저드 상태를 잃고 Q1부터. PERMIT 중이었다면 허가가 사라진다 (안전한 쪽) | 대응함 |
| E7 | D → C 버튼 전송 실패 | 503이나 응답 시간 초과가 나도 이미 C의 큐에 들어간 요청은 처리될 수 있다. 실제 단계는 SSE로 확인한다. C가 처리하지 못하면 503 (`test_http_busy_when_hub_not_ticking`). 화면에 "전송하지 못했습니다. 다시 눌러 주세요." (응답 대기 3초, 그동안 버튼 막음) | 대응함 (`test_js_request_wizard_sends_token_and_reports_result`) |
| E8 | 버튼 연타 / 늦게 도착한 중복 입력 | 버튼 요청에 누를 때 화면에 있던 `token`(상태가 바뀔 때마다 1씩 오름)을 함께 보내고, 지금 token과 다르면 무시한다 (I9). 정수가 아닌 token(JSON `false` 등)도 무시. HTTP 버튼 경로에서 token이 없거나 `null`이면 400 (`sos`·`admin_reset`만 예외) | C 쪽 대응함 (`test_i9_wrong_step_or_stale_token_ignored`, HTTP `test_http_wizard_bool_token_ignored`, `test_http_missing_token_rejected`). D는 응답을 기다리는 동안 버튼을 막는다 |
| E9 | 오탐이 잦아 이용자가 습관적으로 "확인했습니다"를 누름 | 재검사는 반드시 다시 돌고, 3회 실패면 관리자 호출 | 부분 대응. **현장 지표 F3로 오탐률을 측정해야 한다** |
| E10 | 짙은 선팅·어두운 실내 | 화면 전체 평균 밝기가 기준 미만이면 `too_dark` → `fault`. 결과가 확인 불가면 유리창 개방을 안내한다. 합산 연속 한도에 닿으면 관리자 호출로 전환한다. 창문만 짙게 선팅되면 전체 밝기 검사를 통과해 `empty`가 될 수 있다 | **부분 대응** (창문 국소 선팅은 보류) |
| E11 | 정적 장면에서 `frozen_frame` 반복 (현장 B_fault 167틱, RGB_fault 89틱) | 현장 값은 이전 프레임과의 평균 차이가 0.5 미만인 비교가 15회 연속이면 `frozen_frame`이다. 첫 프레임에는 비교 대상이 없다. 빈 차의 노드 지표 `diff` 범위를 보고 기준을 다시 정한다 | 부분 대응 (`test_field_nodes_use_wizard_timing`) |
| E12 | 증거 사진 업로드 실패·지연 | 사진 없이 빨강(카메라 이름만). 판정(UDP)에는 영향 없음. 노드는 다시 보내지 않고, 업로드 큐가 차면 새 사진을 버린다(판정 루프는 기다리지 않음). 결과 화면이 뜬 뒤 도착한 사진도 같은 검사 번호면 받아 다음 틱부터 표시한다. 다른 번호의 늦은 사진은 409로 거부한다 | 대응함 (`tests/node/test_evidence.py`, `tests/hub/test_evidence.py`) |
| E13 | 관리자 초기화를 아무나 누를 수 있음 | 인증 없음 | **보류** (관리자 알림·인증 수단 미정, DEC-008 미확정 항목과 같음) |
| E14 | 증거 사진의 개인정보 | 감지한 객체의 박스 영역만 잘라 보낸다(FSM과 같은 기준: 사람, `person_conf_low` 이상, ROI에 닿음, 최대 3장, 긴 변 320 px). `fault`에는 사진을 보내지 않는다. C 메모리에만 두고 다음 검사 시작·Q1 복귀·통과 시 지운다. 파일로 저장하지 않으며, 화면 응답은 `Cache-Control: no-store`다. 사진 업로드·조회 요청의 인증은 없다([COMM_PROTOCOL.md §9.4](COMM_PROTOCOL.md#94-제안-항목과-구현-상태) 접근 제어와 같은 후속 항목) | 대응함 (인증 제외) |

---

## 5. 수치

> ⚠️ **아래 값은 출처가 확인되지 않은 잠정값이다. 추후 실제 출처(실측 또는 문헌)를 찾아 수치를 반드시 반영할 것.**
> 값을 바꾸면 이 표의 "근거" 칸도 함께 고친다.

| 이름 | 값 | 위치 | 지금 근거 | 확인 필요 |
|---|---|---|---|---|
| `confirm_frames` (카메라별 검사 프레임) | 10장 (추론 약 3~5 fps에서 약 2~3.3초) | `config/field/node_*.yaml` | 기존 설정값. FSM_FLOW §3 "요청 뒤 10장 연속 깨끗함". 현장 로그의 5.0 Hz는 노드 **송신(하트비트) 주기**이고, 추론 속도는 근거 나이 p50 약 320 ms로 추정한 값(약 3~5 fps)이다 | **출처 미확보.** 몇 장이면 충분한지 실측 필요 |
| `confirm_timeout_s` | 8.0 s | `config/field/hub_c.yaml` | 10장 × 약 0.33 s + 통신 지연 약 0.8 s + 지터 여유 | 실측 지연 분포(p99)로 재산정 |
| `node_timeout_ms` | 2500 ms | 노드·C 공통 | 현장 RTT 중앙값 769~812 ms 흡수 | Wi-Fi 절전 끈 뒤 재측정 |
| `max_evidence_age_ms` | 3000 ms | `config/field/hub_c.yaml` | 노드 근거 나이 p50 약 320 ms + RTT 약 800 ms + 여유 | 위와 같음 |
| `max_retries` | 3회 (최초 포함 연속 실패 횟수 = 재검사 2회 허용) | `config/field/hub_c.yaml` | 인계 문서 제안(2~3회) 중 큰 값 | 이용자 시험으로 결정 |
| `input_timeout_s` | 30 s | `config/field/hub_c.yaml` | 잠정 | 이용자 동선 관찰 |
| `permit_hold_s` | 10 s | `config/field/hub_c.yaml` | 잠정 | 실제 입고 소요 시간 |
| `health.freeze_frames` | 임계값 미만 비교 15회 연속 | `config/field/node_*.yaml` | 현장 정적 장면 FAULT 빈발 | 정지 화면 판정 기준 실측 |

**현장 쪽 선행 조치:** 각 Pi에서 Wi-Fi 절전을 끈다 (`sudo iw dev wlan0 set power_save off`). 같은 현장의 초기 시험은 RTT 25~35 ms였다 (PIVOT 인계 문서 §1, 실측 로그 기준). 위 시간값은 절전을 끈 뒤 다시 측정해 줄인다.

---

## 6. 현장 시험 지표

| ID | 지표 | 재는 법 | 목표 |
|---|---|---|---|
| F1 | 검사 성공률 (빈 차에서 PASS_Q2까지) | C 로그, 20회 | 기록 (잠정 ≥ 90 %) |
| F2 | 검사 소요 시간 (Q1 예 → 결과 화면) | C 로그 / 휴대폰 영상 | 기록 (잠정 ≤ 3 s) |
| F3 | 빈 차 오탐률 (빈 차인데 WARN_OCCUPIED, 또는 감지로 끝나 CALL_ADMIN) | 20회 | 기록. E9 판단 근거 |
| F4 | 사람 있을 때 놓침 (사람이 있는데 PASS_Q2) | 앞좌석·뒷좌석·누운 자세 등 조건별 | **0회** |
| F5 | 확인 불가 비율 (WARN_UNKNOWN, 또는 확인 불가로 끝나 CALL_ADMIN) | C 로그 reason별 | 기록. 높으면 통신·카메라 점검 |
| F6 | 화면 상태 변경 횟수 | D 로그 | 이용자 입력 1회당 1~2회 (409회 문제 재발 없음) |

---

## 7. 관련 결정

- DEC-001 (외부 디스플레이), DEC-006 (이용자 중심 UI), DEC-008 (SOS는 허가를 풀지 않음)과 일치한다.
- DEC-012 (자동 검사 사이클)는 DEC-013(이 방식)으로 대체됐다 (DECISIONS.md DEC-013, 2026-12-01 합의).
