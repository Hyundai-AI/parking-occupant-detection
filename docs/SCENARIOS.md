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

2026-12-02 UI 상태 로직(대기 화면 시안 포함)을 반영한 흐름이다.

```
STANDBY (로고 + "기계식 주차장", LED 끔, 카메라 노드 휴면)
   │ 화면 아무 곳이나 터치 (start) → C가 노드 기동(Control.active=true)
   ▼
Q1 "사람이 모두 내렸습니까?" (노랑) ──아니오──► STAY "사람이 있으면 이용할 수 없습니다" (노랑) ──[처음으로]──► STANDBY
   │ 예
   ▼
DETECTING (로고 + 로딩 "승강기 내부의 인원을 파악하고 있습니다") ── 검사 1회 (새 confirm_id) ──┐
   ├─ 모든 카메라 empty ──► PASS_Q2 "사람이 감지되지 않았습니다! 승강기 이용이 가능합니다!" (초록) + "주차하시겠습니까?"
   │                          ├─ 예 ──► PERMIT (초록, 허가): "빈 주차 공간을 탐색 중입니다" → "A1 구역으로 주차 진행하겠습니다"
   │                          │                                → "A1 구역에 주차를 완료하였습니다. 감사합니다." (3초 간격) ──► STANDBY
   │                          └─ 아니오 ──► Q3 "정말 주차를 취소하시겠습니까?" (노랑)
   │                                          ├─ 예 ──► CANCELLED "주차를 취소하였습니다" (3초) ──► STANDBY
   │                                          └─ 아니오 ──► Q1 (처음부터 다시 확인)
   ├─ 한 대라도 occupied ──► WARN_OCCUPIED "사람이 감지되었습니다!" + "승강기 이용을 중단합니다." (빨강)
   └─ fault·무응답·시간 초과 ──► WARN_UNKNOWN "내부를 확인할 수 없습니다" (빨강)
        WARN_* + "사람이 모두 내렸습니까?" ──예──► DETECTING (2차·3차 루프)   ──아니오──► STAY
        최초 포함 연속 실패 max_retries(3)회 ──► CALL_ADMIN "SOS 관리자 호출하시겠습니까?" (빨강)
              ├─ 예 ──► ADMIN_WAIT "관리자 확인을 기다리고 있습니다" ──[처음으로 (시연용)]──► STANDBY
              └─ 아니오, 처음으로 ──► STANDBY
화면 위 SOS 버튼: 대기 화면을 뺀 어느 단계에서든 ADMIN_WAIT. 무조작 시간 초과(30초): Q1 · STAY · PASS_Q2 · Q3 → STANDBY
```

**미완료 세션 잠금 (`wizard.lock_unclosed`, 현장 켬, 2026-12-03):** 화면 터치(start)부터 세션을 잠근다. 잠금 중에는 아래만 바뀐다.

```
무조작 시간 초과 (Q1 · STAY · PASS_Q2 · Q3) ──► ADMIN_WAIT "관리자 확인 대기" (reason unclosed_loop)
STAY [처음으로]                          ──► Q1 (처음부터 다시 확인. 대기 화면 아님)
CALL_ADMIN                               ──► [예, 관리자를 호출합니다]만. "처음으로"는 숨기고 C도 거부
ADMIN_WAIT (무조작·SOS·관리자 호출 어느 쪽으로 왔든) ──► [처음으로 (시연용)]은 그대로 → 잠금 해제 + 대기 화면
잠금이 풀리는 길: 주차 안내 완료 · 취소 안내 완료 · ADMIN_WAIT [처음으로] · 관리자 초기화
```
목적: 이용자가 확인을 끝내지 않고 떠났을 때 다음 사람이 새로 시작하지 못하게 한다(제3자 구분이 아니라 "미완료 세션 중 새 시작 차단"). 해제는 ADMIN_WAIT 화면의 [처음으로 (시연용)]이다(Hoseok-Lee01 원래 설계 유지, 현장 시험·디버깅용). 화면을 쓸 수 없으면 `PSAFE_C_IP=<C_IP> deploy/run.sh reset` (C의 `POST /api/wizard/admin_reset`) 또는 C 재시작. 잠금 중에는 카메라 노드가 계속 깨어 있다.

`wizard.start_screen: false`로 두면 STANDBY 없이 Q1이 시작·복귀 화면이다 (12-01 처음 방식, Q1 시간 초과 없음).

| 단계 | 화면 | 신호등 | 허가 | 카메라 노드 |
|---|---|---|---|---|
| STANDBY | 대기 화면 시안: 로고 + "기계식 주차장" + "화면을 터치하면 센서 탐색 및 주차가 시작됩니다". 카메라 노드가 모두 보고하면 "정상 가동 중", 무응답이 있으면 "카메라 점검 필요". 이름이 IDLE이 아닌 이유: 출력 상태 IDLE(초록·허가 가능)과 섞이지 않게 | **끔** | 없음 | 휴면 |
| Q1 | "사람이 모두 내렸습니까?" [예, 모두 내렸습니다 / 아니오] | 노랑 | 없음 | 기동 |
| STAY | "승강기를 이용할 수 없습니다" + "사람이 있으면 이용할 수 없습니다." [처음으로] | 노랑 | 없음 | 기동 (검사 요청 없음) |
| DETECTING | 로고 + 로딩 "승강기 내부의 인원을 파악하고 있습니다. 잠시만 기다려주십시오." + "확인 n/3회차" | 노랑 | 없음 | 검사 |
| PASS_Q2 | "사람이 감지되지 않았습니다! 승강기 이용이 가능합니다!" + "주차하시겠습니까?" [예, 주차합니다 / 아니오] | 초록 | 없음 | 기동 |
| Q3 | "정말 주차를 취소하시겠습니까?" [예, 취소합니다 / 아니오, 다시 확인합니다] | 노랑 | 없음 | 기동 |
| PERMIT | 주차 안내 3단계 (`parking_step_s` 간격, 구역 `parking_zone`) | 초록 | **있음** | 기동 |
| CANCELLED | "주차를 취소하였습니다" (`notice_s` 뒤 대기) | 노랑 | 없음 | 기동 |
| WARN_OCCUPIED | "사람이 감지되었습니다!" + 감지 카메라 + 감지 박스만 자른 사진(받은 경우, E12·E14) + "사람이 모두 내렸습니까?" [예, 모두 내렸습니다(재검사) / 아니오] | 빨강 | 없음 | 기동 |
| WARN_UNKNOWN | "내부를 확인할 수 없습니다" + "사람이 모두 내렸습니까?" [예, 다시 확인합니다 / 아니오] | 빨강 | 없음 | 기동 |
| CALL_ADMIN | "SOS 관리자 호출하시겠습니까?" + "n회 확인을 통과하지 못했습니다" [예, 관리자를 호출합니다 / 아니오, 처음으로]. **잠금 중에는 "아니오, 처음으로"를 숨기고 C도 거부**. 마지막 검사가 사람 감지였으면 그 사진도 표시 | 빨강 | 없음 | 기동 |
| ADMIN_WAIT | "관리자 확인을 기다리고 있습니다" [처음으로 (시연용)]. 잠금 중에도 이 버튼은 그대로이며 누르면 잠금이 풀린다. 사람 감지 뒤라면 사진 유지. 실제 관리자 알림 장치는 아직 없다 (DEC-008) | 빨강 | 없음 | 기동 |

**노드 휴면·기동 (프로토콜 v4, `Control.active`):** C는 STANDBY 동안 `active=false`를 보낸다. 노드는 모델을 메모리에 올려 둔 채 추론만 쉬고 `INIT/standby`로 보고한다(하트비트는 계속). 화면을 누르면 `active=true`가 다음 주기(200 ms)에 나가고, 노드는 FSM·카메라 상태 검사를 처음부터 다시 시작한다. 이용자가 Q1을 읽는 동안 준비되며, 모자라면 검사가 `confirm_timeout_s` 안에서 기다린다. 모델을 매번 새로 올리지 않는 이유: Pi에서 수 초가 걸리고, 고장을 이용자가 누른 뒤에야 알게 되기 때문이다. C가 무응답이면 노드는 깨어 있다(기존 동작).

- SOS는 단계별 버튼이 아니라 화면의 별도 버튼이다. 대기 화면을 뺀 어느 단계에서든 ADMIN_WAIT로 가고(`hub/wizard.py`) 허가를 풀지 않는다(I8). 관리자 호출 조건 확정은 TODO다.
- 판정은 C만 한다. D는 버튼 입력만 C에 전달하고, 화면·신호등·음성은 C가 SSE로 내려 준 상태만 그린다.
- C의 자동 검사 사이클(`CycleFSM`, DEC-012)은 현장 설정에서 끈다. 코드는 위저드가 실기에서 확인될 때까지 남겨 둔다.

---

## 2. 메인 시나리오 (반드시 통과)

| ID | 상황 | 기대 결과 | 테스트 | 현장 |
|---|---|---|---|---|
| M1 | 정상 통과: 터치 → Q1 예 → 검사 → Q2 예 | DETECTING(노랑) → PASS_Q2(초록, 허가 없음) → PERMIT(초록, 허가, 탐색 → A1 진행 → 완료 3초 간격) → 대기 | `test_wizard.py::test_m1_happy_path` | □ |
| M2 | 주차 거절: PASS_Q2 아니오 → Q3 예 | Q3(노랑) → CANCELLED "주차를 취소하였습니다" → 3초 뒤 대기. 허가는 한 번도 나가지 않음 | `test_wizard.py::test_m2_q2_no_asks_q3_then_cancel` | □ |
| M2b | Q3 아니오 | Q1부터 다시 (이전 검사 결과로 Q2에 가지 않음, 새 confirm_id로 재검사) | `test_wizard.py::test_m2b_q3_no_goes_back_to_q1_and_needs_new_inspection` | □ |
| M3 | 사람 감지 → 이용자 확인 → 재검사 통과 | WARN_OCCUPIED(빨강 + 감지 카메라) → "예, 모두 내렸습니다" → DETECTING → PASS_Q2 | `test_wizard.py::test_m3_occupied_then_recheck_pass` | □ |
| M4 | 재검사를 계속 실패 | **최초 검사를 포함해 연속 실패 3회째**에 CALL_ADMIN "SOS 관리자 호출하시겠습니까?" → 예 → ADMIN_WAIT → [처음으로] → 대기. 실패는 감지·확인 불가를 합쳐 센다 | `test_wizard.py::test_m4_retries_exhausted_asks_sos_then_admin_wait` | □ |
| M5 | 확인 불가 (카메라 고장 / 노드 무응답 / 확인 시간 초과) | WARN_UNKNOWN. 문구가 M3과 다름 ("감지"가 아니라 "확인할 수 없음"). 이번 실패로 연속 한도에 닿으면 CALL_ADMIN | `test_wizard.py::test_m5_unknown_separate_from_occupied` | □ |
| M6 | Q1에서 아니오 | STAY "사람이 있으면 이용할 수 없습니다" + [처음으로]. 검사하지 않음, 노드는 깨어 있음 | `test_wizard.py::test_m6_q1_no_goes_to_stay_then_home` | □ |
| M7 | Q1 · STAY · PASS_Q2 · Q3에서 아무것도 누르지 않음 | 단계 진입부터 `input_timeout_s`(현장 30초)를 세어 대기 화면으로. 제한 시각에 도착한 '예'는 받지 않는다(입력 처리 전에도 시간 제한을 먼저 적용) | `test_wizard.py::test_m7_input_timeout`, `test_m7_q2_yes_at_deadline_is_ignored`, `test_input_timeout_returns_to_standby` | □ |
| M8 | 경고 화면의 "사람이 모두 내렸습니까?"에 아니오 | STAY로. **연속 실패 횟수를 0으로 초기화** (PASS_Q2 도달 시에도 0으로) | `test_wizard.py::test_m8_no_from_warning_goes_to_stay_and_resets_failures` | □ |
| M9 | 대기 화면 터치 | STANDBY → Q1, 노드 기동. 대기 중에는 검사 요청을 보내지 않고, Q1 '예' 없이 바로 검사할 수 없다 | `test_wizard.py::test_standby_is_home_and_start_goes_to_q1`, `test_nodes_sleep_only_on_standby` | □ |
| M10 | 노드 휴면 → 기동 | 대기 중 노드는 `INIT/standby` 보고, 추론 안 함. 깨면 처음부터 다시 확인(쉬는 동안의 공백을 고장으로 보지 않음) | `tests/node/test_rest.py` | □ |
| M11 | 감지가 연속으로 반복됨 | 같은 경고 화면을 반복하고(유리창 개방 안내 없음, 2026-12-02 삭제) 연속 실패 3회째 CALL_ADMIN | `test_wizard.py::test_repeated_detection_keeps_same_warning_until_call_admin` | □ |
| M12 | **확인을 끝내지 않고 떠남** (잠금 켬) | Q1 · STAY · PASS_Q2 · Q3에서 무조작 30초 → 대기 화면이 아니라 ADMIN_WAIT(`unclosed_loop`). STAY [처음으로]는 Q1로(화면 문구 "처음부터 다시 확인"). 남은 10초부터 화면에 "N초 안에 선택하지 않으면 관리자 확인으로 넘어갑니다". 잠긴 관리자 확인 대기의 설명은 "확인이 끝나지 않았습니다." ADMIN_WAIT [처음으로] 또는 관리자 초기화(`deploy/run.sh reset`)로 대기 화면 | `test_wizard.py::test_lock_t3_input_timeout_goes_to_admin_wait_not_standby`, `test_lock_t4_stay_home_goes_back_to_q1`, `test_lock_t6_admin_wait_home_unlocks_to_standby`, `test_lock_t7_only_normal_end_or_admin_reset_unlocks` | □ |
---

## 3. 안전 불변식 (어떤 경우에도)

| ID | 규칙 | 테스트 |
|---|---|---|
| I1 | **허가는 PERMIT에서만.** 초록(허가 없음)은 PASS_Q2에서만. 그 밖의 단계는 초록이 될 수 없다. 신호등 끔은 STANDBY에서만 | `test_wizard.py::test_i1_green_only_after_pass` |
| I2 | **WARN_* 에서 PASS_Q2·PERMIT로 가는 길은 재검사(DETECTING) 통과뿐.** 어떤 버튼·API로도 건너뛸 수 없다 | `test_wizard.py::test_i2_no_bypass_from_warn` |
| I3 | `empty`·`occupied`는 이번 요청을 받은 뒤 찍은 프레임으로 판단한다. 프레임 없는 장애도 요청 뒤에 판단했으면 `fault`로 답한다. 검사 결과에는 현재 `confirm_id`의 `Report.confirm`만 사용한다. Q1 ‘예’와 재검사마다 새 번호를 쓴다 | 기존 `ConfirmTracker` 테스트 + `test_wizard.py::test_i3_fresh_confirm_per_detecting` |
| I4 | 통과하려면 이번 검사에서 모든 노드의 유효한 `empty`를 받아 둬야 한다. 아직 답이 없는 노드가 있으면 기다리고, 시간 초과 시 확인 불가다. `fault`가 남아 있으면 통과하지 않는다. 저장한 `empty`는 그 노드가 계속 살아 있고(같은 `boot`) 지금도 `empty`라고 보고할 때만 통과 근거가 된다(E2·E4). 제한 시간을 넘긴 뒤 도착한 `empty`로는 통과하지 않는다 | `test_wizard.py::test_i4_missing_node_is_unknown_after_timeout`, `test_no_new_empty_after_timeout` |
| I5 | 사람 감지가 확인 불가보다 우선한다. 한 대는 `occupied`, 한 대는 무응답이면 사람 감지다. 이번 실패로 합산 연속 한도에 닿으면 `CALL_ADMIN`, 그 전에는 `WARN_OCCUPIED`로 간다 | `test_wizard.py::test_i5_occupied_over_fault` |
| I6 | **결과 고정:** DETECTING이 끝나면 그 결과로 상태를 고정한다. 이후 통신이 흔들려도 화면은 이용자 입력이나 시간 제한으로만 바뀐다 (P4 대응) | `test_wizard.py::test_i6_result_latched` |
| I7 | D가 C와 연결을 잃으면 빨강으로 바꾸고 위저드 패널을 숨긴다. 상단 SOS는 별도 버튼이다 | 기존 D fail-safe 테스트 + `test_wizard_screen.py::test_js_buttons_follow_actions_and_hide_on_fault` |
| I8 | SOS는 허가를 풀지 않는다 (DEC-008) | `test_wizard.py::test_i8_sos_never_permits` |
| I9 | 지금 단계와 맞지 않는 버튼 입력은 무시한다 (예: DETECTING 중 `q2_yes`) | `test_wizard.py::test_i9_wrong_step_or_stale_token_ignored` |
| I10 | **잠금 중에는 정상 종료(주차·취소 안내 완료), ADMIN_WAIT [처음으로], 관리자 초기화 말고는 대기 화면에 갈 수 없다.** 무조작·STAY [처음으로]로는 대기 화면에 가지 않는다. 잠긴 CALL_ADMIN은 관리자 호출만 받는다(화면 버튼을 숨기는 것만이 아니라 C가 직접 받은 `POST /api/wizard/home`도 거부). 즉 대기 화면으로 가려면 반드시 "관리자 확인 대기" 화면을 거친다. `lock_unclosed: false`면 지금과 같다 | `test_wizard.py::test_lock_property_no_path_to_standby_while_locked` (무작위 입력), `test_lock_t5_call_admin_only_offers_sos_and_rejects_direct_home`, `test_lock_t6_admin_wait_home_unlocks_to_standby`, `test_lock_m7_q2_yes_at_deadline_locks_instead_of_permit` |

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
| E6 | C 재시작 | 위저드 상태를 잃고 대기 화면(STANDBY)부터. PERMIT 중이었다면 허가가 사라진다 (안전한 쪽) | 대응함 |
| E7 | D → C 버튼 전송 실패 | 503이나 응답 시간 초과가 나도 이미 C의 큐에 들어간 요청은 처리될 수 있다. 실제 단계는 SSE로 확인한다. C가 처리하지 못하면 503 (`test_http_busy_when_hub_not_ticking`). 화면에 "전송하지 못했습니다. 다시 눌러 주세요." (응답 대기 3초, 그동안 버튼 막음) | 대응함 (`test_js_request_wizard_sends_token_and_reports_result`) |
| E8 | 버튼 연타 / 늦게 도착한 중복 입력 | 버튼 요청에 누를 때 화면에 있던 `token`(상태가 바뀔 때마다 1씩 오름)을 함께 보내고, 지금 token과 다르면 무시한다 (I9). 정수가 아닌 token(JSON `false` 등)도 무시. HTTP 버튼 경로에서 token이 없거나 `null`이면 400 (`sos`·`admin_reset`만 예외) | C 쪽 대응함 (`test_i9_wrong_step_or_stale_token_ignored`, HTTP `test_http_wizard_bool_token_ignored`, `test_http_missing_token_rejected`). D는 응답을 기다리는 동안 버튼을 막는다 |
| E9 | 오탐이 잦아 이용자가 습관적으로 "확인했습니다"를 누름 | 재검사는 반드시 다시 돌고, 3회 실패면 관리자 호출 | 부분 대응. **현장 지표 F3로 오탐률을 측정해야 한다** |
| E10 | 짙은 선팅·어두운 실내 | 화면 전체 평균 밝기가 기준 미만이면 `too_dark` → `fault`. 결과가 확인 불가면 재검사를 묻는다(유리창 개방 절차는 두지 않는다). 합산 연속 한도에 닿으면 관리자 호출로 전환한다. 창문만 짙게 선팅되면 전체 밝기 검사를 통과해 `empty`가 될 수 있다 | **부분 대응** (창문 국소 선팅은 보류) |
| E11 | 정적 장면에서 `frozen_frame` 반복 (현장 B_fault 167틱, RGB_fault 89틱) | 현장 값은 이전 프레임과의 평균 차이가 0.5 미만인 비교가 15회 연속이면 `frozen_frame`이다. 첫 프레임에는 비교 대상이 없다. 빈 차의 노드 지표 `diff` 범위를 보고 기준을 다시 정한다 | 부분 대응 (`test_field_nodes_use_wizard_timing`) |
| E12 | 증거 사진 업로드 실패·지연 | 사진 없이 빨강(카메라 이름만). 판정(UDP)에는 영향 없음. 노드는 다시 보내지 않고, 업로드 큐가 차면 새 사진을 버린다(판정 루프는 기다리지 않음). 결과 화면이 뜬 뒤 도착한 사진도 같은 검사 번호면 받아 다음 틱부터 표시한다. 다른 번호의 늦은 사진은 409로 거부한다 | 대응함 (`tests/node/test_evidence.py`, `tests/hub/test_evidence.py`) |
| E13 | 관리자 초기화를 아무나 누를 수 있음 | 인증 없음. 잠금(I10)도 ADMIN_WAIT [처음으로 (시연용)]나 `deploy/run.sh reset`으로 누구나 풀 수 있다 | **보류** (관리자 알림·인증 수단 미정, DEC-008 미확정 항목과 같음) |
| E14 | 증거 사진의 개인정보 | 감지한 객체의 박스 영역만 잘라 보낸다(FSM과 같은 기준: 사람, `person_conf_low` 이상, ROI에 닿음, 최대 3장, 긴 변 320 px). `fault`에는 사진을 보내지 않는다. C 메모리에만 두고 다음 검사 시작·Q1 복귀·통과 시 지운다. 파일로 저장하지 않으며, 화면 응답은 `Cache-Control: no-store`다. 사진 업로드·조회 요청의 인증은 없다([COMM_PROTOCOL.md §9.4](COMM_PROTOCOL.md#94-제안-항목과-구현-상태) 접근 제어와 같은 후속 항목) | 대응함 (인증 제외) |
| E16 | **잠금의 한계**: 유령 터치(차 없이 누가 화면만 누름), 원래 운전자가 30초 넘게 늦게 돌아옴, 잠금 중 C 재시작 | 셋 다 자동으로 풀리지 않고 ADMIN_WAIT [처음으로] 또는 관리자 초기화로 푼다. C를 재시작하면 잠금이 사라지고 대기 화면부터 시작한다(전원 재투입은 관리 권한 행위로 본다, E6). 잠금 중 노드는 깨어 있어 오래 잠기면 발열이 생긴다 | **운영으로 대응** (현장 시험은 화면 [처음으로]로 해제. 시연(12/10)·실운영에서 이 버튼을 둘지는 E13과 함께 결정). 차량 신호로 유령 터치를 자동 해제하는 방안은 넣지 않았다: 위저드에 `car_present` 경로가 없고, 사람 전용 모델에 `exit_tracker`만 켜면 차가 있어도 `car_present=False`가 되어 잠금을 잘못 푼다. 차량 클래스 모델 + `exit_tracker`를 함께 켜는 것이 전제인 로드맵 항목 |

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
| `input_timeout_s` | 30 s (Q1 · STAY · PASS_Q2 · Q3, **단계에 들어온 시각부터**. 잠금 중이면 만료 시 ADMIN_WAIT) | `config/field/hub_c.yaml` | 잠정 | 이용자 동선 관찰. 잠금을 켰으므로 너무 짧으면 관리자 호출이 잦아진다 |
| `lock_unclosed` | 현장 `true` (기본 `false`) | `config/field/hub_c.yaml` | 트랙 1 (미완료 세션 차단). `start_screen: true` 필요 | 현장 시험에서 잠금 발생 횟수·해제까지 걸린 시간 기록 |
| `parking_step_s` · `parking_zone` · `notice_s` | 3 s · A1 · 3 s | `config/field/hub_c.yaml` | 2026-12-02 UI 상태 로직 ("3초 간격으로 연달아 문구 출력"). 구역은 시연용 고정값 | 실제 주차 설비와 연동하면 설비 신호로 바꾼다 |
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
| F7 | 잠금 발생 (ADMIN_WAIT `unclosed_loop`) | C 로그 reason, 해제(`deploy/run.sh reset`)까지 걸린 시간 | 기록. 정상 이용에서 잠기면 `input_timeout_s`·안내 문구를 다시 본다 |

---

## 7. 관련 결정

- DEC-001 (외부 디스플레이), DEC-006 (이용자 중심 UI), DEC-008 (SOS는 허가를 풀지 않음)과 일치한다.
- DEC-012 (자동 검사 사이클)는 DEC-013(이 방식)으로 대체됐다 (DECISIONS.md DEC-013, 2026-12-01 합의).
