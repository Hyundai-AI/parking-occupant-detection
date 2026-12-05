# 시나리오 — 터치 위저드 방식에서 무엇을 책임지고 무엇을 보류했나

- **작성일:** 2026-12-01 · **구현 반영:** 팀 `main`(PR #33) · **흐름 개편:** 2026-12-04 (대기 → 인사 → 3초 분석 → 입고 / 경고 → 하차 확인 → 관리자 호출)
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

2026-12-04 UI 상태 로직을 반영한 흐름이다. 이전 흐름(분석 전 Q1 질문, STAY, "주차하시겠습니까?"(PASS_Q2), 취소(Q3·CANCELLED),
주차 안내 3단계(PERMIT), "SOS 관리자 호출하시겠습니까?"(CALL_ADMIN), ADMIN_WAIT, 미완료 세션 잠금)은 지웠다.

```
STANDBY (로고 + "멈춰 시스템", LED 끔, 조명 끔, A·B 노드 휴면)
   │ 화면 터치 1 (start) → C가 노드 기동(Control.active=true)
   ▼
WELCOME "안녕하세요. 기계식 주차 시스템 내 잔류 인원을 감지하는 멈춰 솔루션입니다." (LED 끔)
   │ 화면 터치 2 (analyze)
   ▼
ANALYZING "잔류인원 감지 AI 분석중입니다." (노랑, 조명 켬) ── 0.5초 조명 안정 뒤 분석 1회 (새 confirm_id, analysis_s = 3초) ──┐
   ├─ 카메라 3대 모두 3초 동안 미검출 ──► SAFE "사람이 감지되지 않았습니다! 승강기 이용이 가능합니다!" (초록, 조명 끔)
   │       └─ [차량 번호 입력] 또는 safe 음성 끝(3.6초) ──► INBOUND 차량 번호 입력 (키패드) ──[입고]──► "12가3456 입고를 진행합니다" (초록, **허가**) ──3초──► STANDBY
   ├─ 한 대라도 감지 (1차) ──► WARNING "하차를 확인해주십시오." + 감지 사진 배너 (빨강)
   │       └─ warning 음성 끝(5.6초) ──► Q1 "사람이 전부 하차했나요?" [하차했습니다 / 첫 화면으로] (빨강, 감지 사진 유지)
   │                   ├─ 하차했습니다 ──► ANALYZING (2차) ── 미검출 ──► SAFE → INBOUND
   │                   └─ 첫 화면으로 ──► STANDBY (세션 끝: 실패 횟수·사진·결과 지움, 조명 끔, 노드 휴면)
   ├─ 한 대라도 미검출, 나머지는 fault·무응답 ──► SAFE (그 카메라를 빼고 통과, 사유 confirmed_without_<노드>, 2026-12-05)
   ├─ 모든 카메라가 fault·무응답·시간 초과 ──► SAFE (`wizard.unknown_as_safe: true`, 현장 기본, 2026-12-05)
   │     `unknown_as_safe: false`면 WARN_UNKNOWN "내부를 확인할 수 없습니다" [예, 다시 확인합니다 / 첫 화면으로] (빨강)
   └─ 사람 감지로 끝난 분석이 max_retries(2)회 (확인 불가는 세지 않음) ──► ALERT "관리자 호출중입니다. 차량 근처에 대기해주세요" (빨강, 시연용)
           └─ manager 음성 끝(5.4초, SOS 결과 창도 이때 닫힘) ──► MANAGER "관리자 호출 완료" (빨강, 조명 끔, 사진 없음) ──5초──► STANDBY
화면 위 SOS 버튼: 대기 화면을 뺀 어느 단계에서든 ALERT (허가 없음). 도움말 버튼은 그대로.
무조작 시간 초과: WELCOME · Q1 · WARN_UNKNOWN 30초, INBOUND 번호 입력 60초 → STANDBY (관리자 대기로 가지 않는다)
```

| 단계 | 화면 | 신호등 | 조명(ESP32) | 허가 | 카메라 노드 |
|---|---|---|---|---|---|
| STANDBY | 대기 화면 시안: 로고 + "멈춰 시스템" + "화면을 터치하면 시작합니다". 카메라가 모두 보고하면 "정상 가동 중", 무응답이 있으면 "카메라 점검 필요" | **끔** | 끔 | 없음 | 휴면 (RGB는 하차 계수로 계속 추론) |
| WELCOME | 화면 가운데에 "화면을 터치하면 잔류인원 감지 AI 분석을 시작합니다" + [AI 분석 시작]만 둔다(인사 카드는 화면에 그리지 않음). 화면 아무 곳이나 눌러도 된다 | 끔 | 끔 | 없음 | 기동 |
| ANALYZING | 로고 + 로딩 "잔류인원 감지 AI 분석중입니다." + "분석 n/2회차" | 노랑 | **켬** | 없음 | 분석 |
| SAFE | "사람이 감지되지 않았습니다! 승강기 이용이 가능합니다!" + safe 음성 + [차량 번호 입력] 버튼(누르면 바로 INBOUND, 안 누르면 음성이 끝난 뒤 자동, 현장 3.6초) | 초록 | 끔 | 없음 | 기동 |
| INBOUND | 차량 번호 키패드 (숫자 2~3자리 + 한글 1자 + 숫자 4자리). [입고]를 누르면 "12가3456 입고를 진행합니다" 3초 | 초록 | 끔 | **입고 진행 안내 동안만** | 기동 |
| WARNING | "하차를 확인해주십시오." / "입고 전 모든 사람의 하차를 확인한 뒤 단말기 버튼을 눌러주세요." + 파란 카드 자리에 감지 사진 + 사진 배너 자동 표시 (음성이 끝난 뒤 Q1, 현장 6.9초) | 빨강 | 켬 | 없음 | 기동 |
| Q1 | "사람이 전부 하차했나요?" [하차했습니다 / 첫 화면으로]. 감지 사진 유지 | 빨강 | 켬 | 없음 | 기동 |
| WARN_UNKNOWN | "내부를 확인할 수 없습니다" [예, 다시 확인합니다 / 첫 화면으로] (현재 방식 유지) | 빨강 | 켬 | 없음 | 기동 |
| ALERT | "관리자 호출중입니다." + "차량 근처에 대기해주세요." + manager 음성 (음성이 끝난 뒤 MANAGER, 현장 5.4초. SOS로 왔으면 결과 창 "관리자 확인 상태로 바꿨습니다"가 이 동안만 떠 있다). **시연용: 실제 호출·기록 없음, C 로그에도 남기지 않음** (DEC-014) | 빨강 | 켬 | 없음 | 기동 |
| MANAGER | "관리자 호출 완료" (5초 뒤 대기, 무음) | 빨강 | **끔** | 없음 | 기동 |

**3초 분석 (`wizard.analysis_s`):** ANALYZING에 들어가 조명을 켠 뒤 `light_settle_s`(0.5초)를 기다렸다가 새 `confirm_id`를 보내고, A·B·RGB가 **그 뒤 찍은 프레임**으로 답한다(I3). 결과(감지·통과·확인 불가)는 분석 시작(진입 0.5초 뒤)부터 **3초를 다 채운 뒤에** 낸다(2026-12-05 팀 결정). 3초 안에 한 대라도 한 번 사람을 보면(노드의 답이 `empty`에서 `occupied`로 바뀌어도) 3초가 끝날 때 감지로 알린다. 그 사이 사람을 본 카메라는 모두 결과에 표시된다. 세 대 모두 `empty`면 SAFE다. **한 대라도 `empty`이고 나머지가 고장(`fault`)이거나 `confirm_timeout_s`까지 답하지 않으면, 그 카메라를 빼고 SAFE다**(2026-12-05 팀 결정: 확인 불가가 너무 자주 나와서. C 로그에 `wizard=SAFE(confirmed_without_A)`처럼 빠진 카메라가 남는다). 답하지 않은 카메라는 늦게라도 사람을 볼 수 있으므로 제한 시간까지는 기다린다. 정상으로 답한 카메라가 하나도 없어도 **`wizard.unknown_as_safe`(기본 true)면 SAFE**다(2026-12-05 팀 결정: "확인 불가는 사실상 통과로 둔다"). 이때 현장 흐름에서 WARN_UNKNOWN 화면은 나오지 않는다. `false`로 두면 예전처럼 확인 불가(WARN_UNKNOWN)다. `confirm_timeout_s`는 `analysis_s`보다 짧을 수 없다(설정 검증).

**조명 (`hub/light.py`):** C가 단계에 맞춰 켬/끔을 정하고, 값이 바뀔 때만 장치에 보낸다. ESP32 HTTP 규격은 **구현 예정**이라 지금은 아무것도 보내지 않는다(`NoLight`). 켜는 단계: ANALYZING · WARNING · Q1 · WARN_UNKNOWN · ALERT. 그 밖(STANDBY 포함)은 끈다.

**차량 번호:** 화면 키패드로 입력하고 `POST /api/wizard/inbound {"token", "plate"}`로 보낸다. C는 형식을 다시 검사하고, 입고 진행 안내 문구에만 쓴 뒤 대기 화면으로 가면 지운다. 로그·파일에 남기지 않는다.

**노드 휴면·기동 (프로토콜 v4, `Control.active`):** C는 STANDBY 동안 `active=false`를 보낸다. 노드는 모델을 메모리에 올려 둔 채 추론만 쉬고 `INIT/standby`로 보고한다. 터치 1(WELCOME)에 `active=true`가 나가고, 이용자가 인사 화면을 읽는 동안 노드가 FSM·카메라 상태 검사를 처음부터 다시 시작한다.

- 판정은 C만 한다. D는 버튼 입력만 C에 전달하고, 화면·신호등·음성은 C가 SSE로 내려 준 상태만 그린다.
- 단계 음성은 화면이 바뀔 때 동시에 나온다(파일·시점: [UI_SCREEN.md 안내 음성 파일](UI_SCREEN.md#안내-음성-파일-tts)). SAFE·WARNING·ALERT·MANAGER의 자동 전환은 시간 설정과 그 단계 음성 길이 중 긴 쪽을 따른다(현장: SAFE 3.6초, WARNING 5.6초, ALERT 5.4초, 입고 진행 3초).
- C의 자동 검사 사이클(`CycleFSM`, DEC-012)은 현장 설정에서 끈다.

---

## 2. 메인 시나리오 (반드시 통과)

| ID | 상황 | 기대 결과 | 테스트 | 현장 |
|---|---|---|---|---|
| M1 | 정상: 터치 → 터치 → 분석 → 입고 | WELCOME(노드 기동) → ANALYZING(조명 켬, 3초) → SAFE(초록, 허가 없음, 조명 끔) → INBOUND 번호 입력 → 입고 진행 안내(허가) → 대기 | `test_wizard.py::test_m1_happy_path_standby_welcome_analyze_safe_inbound` | □ |
| M2 | 분석 중 언제든 사람 감지 | 3초 안 어느 시점이든 한 대라도 감지하면, 3초를 다 채운 뒤 WARNING (2026-12-05: 바로 알리지 않음) | `test_analysis_detects_person_anytime_within_three_seconds`, `test_analysis_runs_full_three_seconds_even_after_early_detection`, `test_analysis_fault_also_waits_full_three_seconds` | □ |
| M3 | 1차 감지 → 하차 확인 → 2차 통과 | WARNING(사진 배너) → 3초 → Q1 → [하차했습니다] → ANALYZING(새 번호) → SAFE | `test_m3_warning_then_q1_exited_then_pass` | □ |
| M4 | 2차에서도 감지 | ALERT(시연용 호출) → 5초 → MANAGER(조명 끔) → 5초 → STANDBY. 감지 사진은 MANAGER까지 유지 | `test_m4_second_detection_calls_admin_demo_then_back_to_standby` | □ |
| M5 | 확인 불가 | 모든 카메라가 고장·무응답일 때만 WARN_UNKNOWN [다시 확인 / 첫 화면으로] (실패로 세지 않음). 한 대라도 정상이면 그 카메라로 SAFE (2026-12-05) | `test_m5_unknown_then_recheck_and_second_unknown_stays_unknown`, `test_unknown_then_recheck_pass`, `test_one_camera_fault_others_empty_is_safe_not_unknown` | □ |
| M6 | [첫 화면으로] | Q1·WARN_UNKNOWN에서 누르면 STANDBY (실패 횟수 0, 조명 끔, 사진 지움) | `test_first_screen_button_goes_to_standby` | □ |
| M7 | 아무것도 누르지 않음 | WELCOME · Q1 · WARN_UNKNOWN 30초, INBOUND 60초 → STANDBY. 관리자 대기로 가지 않는다. 마감 시각에 도착한 입력은 받지 않는다 | `test_m7_input_timeout_returns_to_standby`, `test_inbound_timeout_returns_to_standby_without_permit`, `test_m7_input_at_deadline_is_ignored` | □ |
| M8 | SOS 버튼 | 대기 화면을 뺀 어느 단계에서든 ALERT, 허가 없음. 감지 뒤라면 사진 유지. 입고 진행 중이면 허가가 사라진다 | `test_i8_sos_goes_to_alert_from_every_step_and_never_permits`, `test_sos_during_inbound_cancels_permit` | □ |
| M9 | 관리자 초기화 (`deploy/run.sh reset`) | 어디서든 STANDBY | `test_admin_reset_from_anywhere` | □ |
| M10 | 노드 휴면 → 기동 | 대기 중 노드는 `INIT/standby` 보고, 추론 안 함. 깨면 처음부터 다시 확인 | `tests/node/test_rest.py`, `test_nodes_light_and_photos_follow_step` | □ |

---

## 3. 안전 불변식 (어떤 경우에도)

| ID | 규칙 | 테스트 |
|---|---|---|
| I1 | **허가는 INBOUND에서 차량 번호를 입력한 뒤(입고 진행 안내)에만.** 초록(허가 없음)은 SAFE·INBOUND에서만. 신호등 끔은 STANDBY·WELCOME에서만 | `test_i1_permit_only_after_plate`, 규격 `test_contract_rejects_wizard_rule_violations` |
| I2 | **경고 단계(WARNING · Q1 · WARN_UNKNOWN · ALERT · MANAGER)에서 SAFE·INBOUND로 가는 길은 재분석 통과뿐.** 어떤 버튼·API로도 건너뛸 수 없다 | `test_i2_no_bypass_from_warning_steps` |
| I3 | `empty`·`occupied`는 이번 요청을 받은 뒤 찍은 프레임으로 판단한다. 분석마다 새 번호를 쓴다 | 기존 `ConfirmTracker` 테스트 + `test_i3_fresh_confirm_per_analysis` |
| I4 | 통과하려면 모든 노드의 유효한 `empty`가 있고 **시작부터 `analysis_s`(3초)가 지나야** 한다. 저장한 `empty`는 그 노드가 살아 있고(같은 `boot`) 지금도 `empty`일 때만 유효하다(E2·E4). 제한 시간을 넘긴 뒤 도착한 `empty`로는 통과하지 않는다 | `test_i4_missing_node_is_unknown_after_timeout`, `test_no_new_empty_after_timeout`, `test_m1_…` |
| I5 | 사람 감지가 확인 불가보다 우선한다 | `test_i5_occupied_over_fault` |
| I6 | **결과 고정:** 분석이 끝나면 그 결과로 상태를 고정한다. 이후 통신이 흔들려도 화면은 이용자 입력이나 시간 제한으로만 바뀐다 | `test_i6_result_latched_after_warning` |
| I7 | D가 C와 연결을 잃으면 빨강으로 바꾸고 위저드 패널·키패드를 숨긴다 | `test_wizard_screen.py::test_js_buttons_follow_actions_and_hide_on_fault` |
| I8 | SOS·관리자 호출은 허가를 풀지 않는다 (DEC-008) | `test_i8_sos_goes_to_alert_from_every_step_and_never_permits` |
| I9 | 지금 단계와 맞지 않는 버튼, 늦게 온 중복 입력(이전 token)은 무시한다 | `test_i9_wrong_step_or_stale_token_ignored` |

---

## 4. 엣지 케이스

| ID | 상황 | 동작 | 상태 |
|---|---|---|---|
| E1 | **SAFE·INBOUND 중 누군가 다시 탐** | 재감지는 판정에 반영하지 않는다. INBOUND는 60초 무조작이면 허가 없이 대기로 간다 | **범위 밖** (DEC-013). 운영으로 다룬다 |
| E2 | 분석 중 Wi-Fi 끊김 | `node_timeout_ms`(현장 2.5초)보다 짧은 끊김은 저장한 답을 유지한다. 그보다 길면 그 노드의 `empty`를 버리고 새 답을 기다린다. 답이 부족한 채 `confirm_timeout_s`를 넘기면 확인 불가 | 대응함 (`test_inspection_remembers_answers_across_link_blips`, `test_e2_…`) |
| E3 | 터치 2 직후 사람이 아직 차 옆에 있음 | 카메라에 잡히면 WARNING → 하차 확인 → 재분석 | 대응함 |
| E4 | 분석 중 노드 재부팅 | C는 `boot`가 바뀌거나 같은 번호에 `pending`이 오면 이전 `empty`를 버린다 | 대응함 (`test_e4_…`) |
| E5 | 이전 분석의 늦은 응답 | confirm_id가 달라 무시 | 대응함 |
| E6 | C 재시작 | 대기 화면(STANDBY)부터. 입고 진행 중이었다면 허가가 사라진다 (안전한 쪽) | 대응함 |
| E7 | D → C 버튼 전송 실패 | 화면에 "전송하지 못했습니다. 다시 눌러 주세요." 실제 단계는 SSE로 확인 | 대응함 |
| E8 | 버튼 연타 / 터치 1·2가 너무 빨리 이어짐 | token이 바뀌므로 같은 화면에서 두 번 눌러도 한 번만 받는다. 인사 화면이 그려진 뒤의 터치만 분석을 시작한다 | 대응함 (`test_i9_…`) |
| E9 | 오탐이 잦아 습관적으로 "하차했습니다"를 누름 | 2차 분석은 반드시 다시 돌고, 또 감지되면 관리자 호출(시연용) | 부분 대응. **현장 지표 F3로 오탐률을 측정해야 한다** |
| E10 | 짙은 선팅·어두운 실내 | `too_dark` → `fault` → WARN_UNKNOWN. 2회째면 ALERT. 조명(ESP32)을 켜서 완화할 예정 | **부분 대응** (ESP32 HTTP 구현 예정) |
| E11 | 정적 장면에서 `frozen_frame` 반복 | 기존과 같다 | 부분 대응 |
| E12 | 증거 사진 업로드 실패·지연 | 사진 없이 카메라 이름만. 판정에는 영향 없음. 같은 분석 번호의 늦은 사진은 받아 표시 | 대응함 |
| E13 | 관리자 초기화·SOS를 아무나 누를 수 있음 | 인증 없음 | **보류** (DEC-008) |
| E14 | 증거 사진의 개인정보 | 박스 영역만 잘라 C 메모리에만 둔다. 대기 화면·[첫 화면으로]·통과 시 지운다 | 대응함 (인증 제외) |
| E15 | RGB(외부) 화면에 버튼을 누르는 이용자 자신이 잡힘 | RGB도 분석 대상이라 감지가 날 수 있다 | **설치 시 대응 필요:** RGB `fsm.roi`에서 화면 앞 자리를 뺀다 |
| E16 | 확인을 끝내지 않고 떠남 | 무조작 시간 초과로 대기 화면(STANDBY)으로 돌아간다. 다음 이용자가 새로 시작할 수 있다 (세션 잠금은 2026-12-04 흐름에서 뺐다) | **운영으로 대응** |
| E17 | 차량 번호 형식 | 키패드가 형식을 벗어나는 키를 막고, C도 다시 검사한다(틀리면 accepted false). 번호는 기록하지 않는다 | 대응함 (`test_plate_format`, `test_js_plate_keypad_rules`) |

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
| `max_retries` | 2회 (사람 감지로 끝난 분석 2회째에 ALERT = 1차 경고 뒤 재분석에서도 감지. 확인 불가는 세지 않음, 2026-12-05) | `config/field/hub_c.yaml` | 2026-12-04 UI 상태 로직 | 이용자 시험으로 결정 |
| `analysis_s` | 3 s (카메라 3대가 이 시간 동안 사람을 한 번도 보지 않아야 SAFE) | `config/field/hub_c.yaml` | 2026-12-04 UI 상태 로직 | 조명 안정 대기 `light_settle_s` 0.5 s를 앞에 둔다(2026-12-04). ESP32 연동 뒤 실측 |
| `input_timeout_s` · `inbound_timeout_s` | 30 s (WELCOME · Q1 · WARN_UNKNOWN) · 60 s (번호 입력) | `config/field/hub_c.yaml` | 잠정 | 이용자 동선 관찰 |
| `notice_s` · `alert_s` · `manager_s` (+ 단계 음성 길이, `voice_dir`) | 3 s · 5 s · 5 s (음성이 더 길면 음성 길이) | `config/field/hub_c.yaml` | 2026-12-04 UI 상태 로직 (관리자 호출 5초 뒤 완료) | 시연 리허설로 조정 |
| `health.freeze_frames` | 임계값 미만 비교 15회 연속 | `config/field/node_*.yaml` | 현장 정적 장면 FAULT 빈발 | 정지 화면 판정 기준 실측 |

**현장 쪽 선행 조치:** 각 Pi에서 Wi-Fi 절전을 끈다 (`sudo iw dev wlan0 set power_save off`). 같은 현장의 초기 시험은 RTT 25~35 ms였다 (PIVOT 인계 문서 §1, 실측 로그 기준). 위 시간값은 절전을 끈 뒤 다시 측정해 줄인다.

---

## 6. 현장 시험 지표

| ID | 지표 | 재는 법 | 목표 |
|---|---|---|---|
| F1 | 분석 성공률 (빈 차에서 SAFE까지) | C 로그, 20회 | 기록 (잠정 ≥ 90 %) |
| F2 | 분석 소요 시간 (터치 2 → 결과 화면) | C 로그 / 휴대폰 영상 | 기록 (3 s + 통신) |
| F3 | 빈 차 오탐률 (빈 차인데 WARNING) | 20회 | 기록. E9 판단 근거 |
| F4 | 사람 있을 때 놓침 (사람이 있는데 SAFE) | 앞좌석·뒷좌석·누운 자세 등 조건별 | **0회** |
| F5 | 확인 불가 비율 (WARN_UNKNOWN) | C 로그 reason별 | 기록. 높으면 통신·카메라 점검 |
| F6 | 화면 상태 변경 횟수 | D 로그 | 이용자 입력 1회당 1~2회 (409회 문제 재발 없음) |

---

## 7. 관련 결정

- DEC-001 (외부 디스플레이), DEC-006 (이용자 중심 UI), DEC-008 (SOS는 허가를 풀지 않음)과 일치한다.
- DEC-012 (자동 검사 사이클)는 DEC-013(이 방식)으로 대체됐다 (DECISIONS.md DEC-013, 2026-12-01 합의).
