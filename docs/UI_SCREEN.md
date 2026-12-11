# 이용자 안내 화면·출력 연결 규격 (UI_SCREEN)

- 갱신: 2026-12-09 · 현재 SSE 규격 버전 **v1**
- 대상: 터치스크린 화면(JS) 담당자, 판정 Pi(C)·출력 Pi(D) 담당자, 발표자(§5 화면 구성과 UX)
- 관련: [시스템 구조](ARCHITECTURE.md) §5·§6, [DECISIONS.md](../DECISIONS.md) DEC-006·007·008·011·013

> **한 줄 요약**
> §1~4는 C → D 연결 규격(SSE JSON v1)과 화면·음성·신호등이 지킬 규칙, **§5는 지금 구현된 화면 구성과 UX**(단계별 화면, 고령자 기준 설계, 버튼·사진·자주 묻는 질문), §6은 실행 방법, §8은 아직 하지 않은 것입니다.

---

## 1. 구성

```
 [Pi C] 판정 Pi
 ┌──────────────────────────────────────────────────────┐
 │  hub (판정) ──▶ ui: 출력 상태 서버 (Python, :8080)       │
 │                   GET  /            → web/screen/ 파일 │
 │                   GET  /api/state   → 현재 상태 JSON    │
 │                   GET  /api/events  → 상태 스트림 (SSE) │
 │                   POST /api/wizard/* → 위저드 버튼      │
 │                   POST /api/sos    → 관리자 호출 상태  │
 └───────────────────────────┬──────────────────────────┘
                             │ HTTP (내부 네트워크)
 [Pi D] 출력 Pi               ▼
 ┌──────────────────────────────────────────────────────┐
 │  화면 실행기 (app_kiosk) ── web/screen/ HTML·JS·CSS ─▶ 터치스크린│
 │  출력 프로그램 (Python, ui) ──┬─▶ 스피커 (음성 안내)        │
 │                             └─▶ 신호등 (GPIO LED)     │
 └──────────────────────────────────────────────────────┘
```

- 상태 서버는 **판정 Pi(C)**에서 돌고, 출력 Pi(D)의 화면 실행기(`deploy/pi_d/app_kiosk.py`, PyQt5 웹엔진. Chromium `--kiosk`로 띄워도 됨)가 `http://<C 주소>:8080/`에 접속합니다. 화면 파일(`web/screen/`)도 C가 제공하므로, 화면을 고치면 C만 업데이트하면 됩니다.
- D의 **화면(JS)과 출력 프로그램(Python)은 같은 `/api/events`를 각각 받습니다.**
- 서버는 프로젝트 내부망에서 사용합니다. 현재 인증 없이 상태를 읽고 위저드 입력을 보낼 수 있습니다. SOS 응답은 위저드 활성 여부에 따릅니다(§2·§5).
- 상태 서버는 Python 표준 라이브러리로 만들 수 있어 추가 설치가 필요 없습니다.
- 적외선 조명 Pi(E)는 C만 HTTP로 제어합니다. 화면은 조명이 켜지지 않았을 때 대기 화면 배너로만 알립니다(§5.3).

### 역할 분담

| 누가 | 하는 일 | 위치 |
|---|---|---|
| Python (판정 Pi C, 판정 담당) | 판정 → 출력 상태(`display`) 변환, 상태 서버, 이 규격 유지 | `src/psafe/ui/` |
| Python (출력 Pi D, 출력 담당) | 상태를 받아 음성 재생, 신호등(GPIO LED) 출력, 연결 끊김 처리 | `src/psafe/ui/` |
| JS (출력 Pi D, 화면 담당) | 화면 그리기, 연결 끊김 처리, 위저드 버튼·SOS 입력 전달과 실패 표시 | `web/screen/` |

**무엇을 보여 주고 들려줄지(색, 제목, 안내 문구, 음성)는 판정 Pi의 Python이 정합니다.** JS가 판정 종류(`kind`)를 보고 색이나 문구를 다시 계산하지 않습니다. 그래야 판정 규칙이 바뀌어도 화면 코드를 고치지 않고, 판정과 화면이 어긋나지 않습니다.

### 폴더

```
web/screen/
├─ index.html
├─ app.js
├─ style.css
└─ samples/         아래 §3.3 예시 JSON (PC에서 화면만 개발할 때 사용)
```

화면은 **외부 인터넷(CDN)을 쓰지 않습니다.** 아이콘은 `index.html` 안의 SVG, 글꼴은 Pi에 설치된 Noto Sans CJK(`sudo apt install fonts-noto-cjk`)입니다. Pi D가 인터넷 없이 켜져도 화면이 깨지지 않게 하기 위해서이며, `tests/ui/test_screen.py`가 검사합니다.

화면 주소 옵션: `?debug=1` 카메라별 상태 줄 · `?demo=1` `samples/`로 시연(판정 Pi 불필요, 자동 모드 `1`~`7`, 위저드 `a q w e r f t u o`, `g` = RGB를 쓰던 때의 하차 인원 경고 예시, `0` = 수신 중단) · `?testkeys=1` 키를 PC 시험용 가짜 허브로 보냄(§6).

---

## 2. 통신 방법

| 경로 | 방식 | 용도 |
|---|---|---|
| `GET /` | 정적 파일 | `web/screen/index.html`과 같은 폴더의 파일 |
| `GET /api/state` | JSON 한 번 | 현재 상태를 한 번 조회 |
| `GET /api/events` | **SSE** (Server-Sent Events) | 상태를 계속 받기. 화면은 `EventSource`로 직접 연결하며, 최초 연결과 재연결 때 SSE로 최신 상태를 받음 |
| `POST /api/wizard/<action>` | JSON | 터치 위저드 버튼 (`docs/SCENARIOS.md`). action: `start` `analyze` `exited` `proceed` `inbound` `sos` `admin_reset`(관리 도구, token 없이 어디서든 처음으로. `deploy/run.sh reset`). 본문 `{"token": <화면에 있던 wizard.token>}`, `inbound`만 `{"token": …, "plate": "12가3456"}`. 요청·응답 및 중복 처리는 [COMM_PROTOCOL.md §9.1](COMM_PROTOCOL.md#91-d--c-이용자-요청-http-post) |
| `POST /api/sos` | JSON | 별도 SOS 버튼. 위저드 활성 시 `wizard/sos`와 같음(관리자 호출 `ALERT`로 전환, 시연용), 비활성 시 501 (§5) |

### SSE를 쓰는 이유
- 상태는 서버 → 화면 한 방향으로 보냅니다. 브라우저의 `EventSource`는 끊기면 자동으로 다시 연결합니다.
- WebSocket보다 단순하고, Python 쪽에 별도 라이브러리가 필요 없습니다.

### 보내는 주기
- 판정 Pi는 **하트비트마다(200 ms) 상태를 보냅니다. 바뀌지 않아도 보냅니다.** 이 메시지가 "살아 있음" 신호입니다.
- 이벤트 이름은 `state`이고, `data`는 §3의 JSON 한 줄입니다.

```
event: state
data: {"v":1,"seq":1234,...}

```

---

## 3. 상태 JSON (v1, 현재 구현)

### 3.1 형식

```json
{
  "v": 1,
  "seq": 1234,
  "sent_at": "2026-12-03T14:03:21.120+09:00",
  "state": "CHECKING",
  "display": {
    "level": "WARNING",
    "color": "yellow",
    "title": "확인 중입니다",
    "message": "잠시만 기다려 주세요.",
    "action": null
  },
  "voice": {
    "name": "checking",
    "seq": 17
  },
  "signal": {
    "light": "yellow",
    "permit": false
  },
  "verdict": {
    "kind": "CHECKING",
    "reason": "A_verifying"
  },
  "nodes": [
    { "name": "A",   "role": "interior", "alive": true, "state": "VERIFYING", "count": 0, "reason": "clear", "evidence_age_ms": 210 },
    { "name": "B",   "role": "interior", "alive": true, "state": "CLEAR",     "count": 0, "reason": "clear", "evidence_age_ms": 190 }
  ],
  "estimate": {
    "interior": 0,
    "exterior": null
  }
}
```

| 필드 | 값 | 설명 |
|---|---|---|
| `v` | `1` | 규격 버전. 다르면 JS는 "확인 불가" 화면 + 버전 불일치 표시 |
| `seq` | 정수, 계속 증가 | 메시지 번호. **같은 연결 안에서** 이전보다 작거나 같으면 무시 (오래된 메시지). C가 재시작하면 0부터 다시 시작하므로, 다시 연결한 뒤 첫 메시지는 받아들임 |
| `sent_at` | 시각 문자열 (ISO 8601) | 판정 Pi가 보낸 시각. 화면의 ‘마지막 갱신’은 D가 마지막 유효 상태를 받은 시각 기준 |
| `state` | 출력 FSM 상태 이름 (§3.2) | 디버그·로그용. **출력을 정하는 데 쓰지 않음** |
| `display.level` | `IDLE` / `WARNING` / `BLOCKED` / `OFF` | 현행 v1 표시 단계. `OFF`는 위저드 `STANDBY`에서만 |
| `display.color` | `green` / `yellow` / `red` / `off` | 화면 색. `level`과 짝이 정해져 있음 (IDLE=green, WARNING=yellow, BLOCKED=red, OFF=off) |
| `display.title` | 문자열 | 큰 글씨 제목 |
| `display.message` | 문자열 | 안내 문구 |
| `display.action` | 아래 표 또는 `null` | 이용자에게 요청하는 행동 (아이콘·버튼 표시용) |
| `voice.name` | 음성 이름 또는 `null` | D의 출력 프로그램이 재생할 녹음 파일 이름 (`<name>.wav`). 이름 목록은 §3.2, 녹음 문구는 DEC-006 |
| `voice.seq` | 정수 | **이 값이 바뀔 때만 한 번 재생**합니다. 언제 말할지(상태가 바뀔 때, 반복할 때)는 C가 정해 이 값을 올립니다 |
| `signal.light` | `green` / `yellow` / `red` / `off` | 신호등 색. 항상 `display.color`와 같음 |
| `signal.permit` | `true` / `false` | 운행 허가 (모의 운행 제한 신호). **판정이 `EMPTY`이고 초록일 때만 `true`** |
| `verdict.kind` | `EMPTY` / `OCCUPIED` / `CHECKING` / `UNKNOWN` | 판정 종류. **화면 색·문구를 정하는 데 쓰지 않음** (디버그·로그용) |
| `verdict.reason` | 문자열 | 판정 사유 (디버그용) |
| `nodes[]` | 카메라 Pi별 상태 (현장 A·B) | 관리·디버그 화면용. 이용자 화면에서는 선택. **개수와 순서를 고정으로 가정하지 않습니다** (카메라가 늘거나 빠질 수 있음) |
| `nodes[].name` | 문자열 | 카메라 Pi 이름 (`A`, `B`) |
| `nodes[].role` | `interior` / `exterior` | `ui/state_server.py`의 `compose()`가 `exterior` 설정으로 구분합니다. 현장 설정은 A·B를 `interior`로 표시하고 `exterior: []`입니다(RGB Pi는 2026-12-07 제외). |
| `nodes[].alive` | `true` / `false` | 판정 Pi가 그 카메라의 보고를 제때 받고 있는지 |
| `nodes[].count` | 정수 | 그 카메라가 본 사람 수. **카메라끼리 더하지 않습니다** (겹치는 구역에서 두 번 세어질 수 있음) |
| `estimate.interior` | 정수 또는 `null` | 살아 있고 `OCCUPIED`·`VERIFYING`·`CLEAR`인 `interior` 노드의 `count` 최댓값. 후보가 없으면 `null` |
| `estimate.exterior` | 정수 또는 `null` | 같은 조건을 충족하는 `exterior` 노드의 `count` 최댓값. 후보가 없으면 `null` (현장은 항상 `null`) |

**화면 JS는 `display`와 `wizard`**, 음성은 `voice`, 신호등은 `signal`을 사용합니다.

**받는 쪽도 안전 규칙을 검사합니다.** 아래가 어긋난 메시지는 받지 못한 것과 같이 처리(빨간 표시)합니다. Python은 `src/psafe/ui/contract.py`에서 검사합니다.
- `display.level`과 `display.color`가 짝이 맞음, `signal.light` = `display.color`
- 초록은 `verdict.kind`가 `EMPTY`일 때만, `signal.permit: true`는 `EMPTY`이고 초록일 때만

`estimate`는 표시용 데이터입니다. 현재 디버그 줄은 개별 노드의 `count`를 표시합니다. 이 값으로 화면 색·문구를 바꾸지 않습니다.

`wizard` 블록 (터치 위저드, [SCENARIOS.md](SCENARIOS.md)). C에서 위저드가 꺼져 있으면 `null`입니다. 선택 필드라 버전은 1 그대로이고, 예전 화면은 이 필드를 무시합니다.

```json
"wizard": {
  "step": "WARNING",                  // STANDBY · ANALYZING · SAFE · INBOUND · WARNING · ALERT · MANAGER (인사 안내는 STANDBY + reason "welcome")
  "token": 7,                         // 상태가 바뀔 때마다 1씩 오름. 버튼을 누를 때 그대로 돌려보낸다
  "failures": 1, "max_retries": 2,    // 최초 포함 연속 실패 횟수 / 한도 (한도에 닿으면 ALERT)
  "reason": "person_B",
  "actions": ["exited"],              // 그릴 버튼 (순서대로). 화면은 이 목록만 그린다 (sos는 늘 있는 SOS 버튼)
  "occupied_nodes": ["B"], "unknown_nodes": [],
  "evidence": ["/api/evidence/1234/B/0"],  // 탐지 근거 사진 주소 (C가 받은 것만, 없으면 []). 선택 필드
  "plate": null                       // 입력한 차량 번호. INBOUND(입고 진행)에서만 있다. C는 기록하지 않는다
}
```

`exit_count`·`exit_gap`·`recap`·`occupant_count`·`entry`도 규격에 남아 있지만 RGB 출입문 카메라·녹화 요약·진입 확인을 쓰던 때의 필드입니다(2026-12-07 제외). 현장 C는 항상 `null`을 보내고, 화면은 값이 있을 때만 그립니다.

- `evidence`: 화면은 `WARNING`·`ALERT`에서만 이 주소의 사진을 `<img>`로 그립니다(`app.js` `wizardEvidence()`·`renderEvidence()`). 사진이 없거나 불러오지 못하면 카메라 이름만 표시합니다. 새 감지 결과(검사 번호)의 사진이 처음 오면 **'사람으로 인식된 화면' 배너**(`#modal-evidence`)를 크게 띄웁니다. 이용자가 '확인했습니다 · 닫기'로 닫으며, 같은 검사의 사진이 늦게 더 와도 다시 열지 않습니다. 닫은 뒤에는 화면의 사진 카드를 누르면 다시 열립니다. 사진 카드(`#card-evidence`)는 사진이 있는 동안 요청 사항(파란 카드) 자리에 대신 나오며, 빨간 상태 카드의 크기는 바뀌지 않습니다(`#body.has-evidence`). 재검사로 새 감지 결과가 나오면 다시 자동으로 열리고, 사진이 없는 단계(대기·인사·분석 중 등)로 넘어가면 닫힙니다(`app.js` `evidenceInfo()`·`renderEvidenceBanner()`). `/api/evidence/`로 시작하지 않는 주소가 있으면 메시지 전체를 규격 위반으로 봅니다(C의 `contract.py`, D의 `validate()`). 사진은 감지 박스만 자른 것이고 C 메모리에만 있습니다([COMM_PROTOCOL.md §9.3](COMM_PROTOCOL.md#93-노드--c--d-탐지-근거-사진-http)).

- 버튼을 누르면 `POST /api/wizard/<action>` 본문 `{"token": <wizard.token>}` (§2). 단계를 바꾸는 것은 C뿐입니다. 화면은 응답을 보고 스스로 바꾸지 않고, 새 상태가 `/api/events`로 돌아와야 다시 그립니다.
- 응답 `{"accepted": false}`는 별도 안내 없이 처리합니다. HTTP 오류·네트워크 실패·응답 시간 초과(3초)에는 "전송하지 못했습니다. 다시 눌러 주세요."를 띄웁니다. 응답을 기다리는 동안 위저드 패널의 버튼을 막습니다.
- 연결 끊김·규격 위반으로 빨강을 표시할 때는 위저드 패널을 숨깁니다. 분석 중에는 위저드 버튼이 없습니다. 상단 SOS는 패널과 별도이며 이때도 표시합니다.
- 추가 안전 규칙 (`wizard`가 있을 때): 초록은 `SAFE`·`INBOUND`에서만, `signal.permit: true`는 `INBOUND`(번호 입력 뒤 `reason: inbound_go`)에서만, `plate`도 `INBOUND`에서만.

`display.action` 값

| 값 | 뜻 |
|---|---|
| `check_inside` | 차량 내부를 확인해 주세요 |
| `call_admin` | 관리자 확인 대기 안내 |
| `null` | 요청 없음 |

### 3.2 출력 FSM: 판정 → 화면·음성·신호등 (Python이 정함)

판정 Pi(C)의 출력 FSM(`src/psafe/ui/output_fsm.py`)이 아래 상태와 문구를 정합니다. 첫 표의 `IDLE`·`CONFIRMED`는 위저드와 사이클을 모두 끈 기본 설정입니다.

| `state` | 들어가는 조건 | `level` / `color` | `title` (초안) | `action` | `voice.name` | `permit` |
|---|---|---|---|---|---|---|
| `STARTING` | 첫 판정 전 | `BLOCKED` / `red` | 확인할 수 없습니다 | `null` | — | `false` |
| `IDLE` | 판정 `EMPTY`, 켜진 뒤 아직 사람을 못 봄 (차 진입 전 대기) | `IDLE` / `green` | 대기 중입니다 | `null` | — | **`true`** |
| `CONFIRMED` | 판정 `EMPTY`, 사람을 본 뒤 재확인 통과 (검사 완료) | `IDLE` / `green` | 확인이 끝났습니다 | `null` | `confirmed` | **`true`** |
| `CHECKING` | 판정 `CHECKING` | `WARNING` / `yellow` | 확인 중입니다 | `null` | `checking` | `false` |
| `OCCUPIED` | 판정 `OCCUPIED` | `WARNING` / `yellow` | 차량 안에 사람이 있습니다 | `check_inside` | `occupied` | `false` |
| `OCCUPIED_BLOCKED` | `OCCUPIED`가 `occupied_block_s` 이상 계속 | `BLOCKED` / `red` | 운행할 수 없습니다 | `call_admin` | `blocked` | `false` |
| `UNKNOWN` | 판정 `UNKNOWN` | `BLOCKED` / `red` | 확인할 수 없습니다 | `null` (미정) | `unknown` | `false` |
| `SHUTDOWN` | 판정 Pi 종료 | `BLOCKED` / `red` | 확인할 수 없습니다 | `null` | — | `false` |

터치 위저드가 켜져 있으면 판정 종류 대신 **위저드 단계**로 고릅니다 (`state` 이름 = 단계 이름). 분석 중(`ANALYZING`)은 노랑, 사람 감지(`WARNING`)·관리자 호출은 빨강입니다. 카메라 확인 불가도 `WARNING`(빨강)이며 제목·안내 문구만 다릅니다([FSM_FLOW.md](FSM_FLOW.md#확인-불가--warning-2026-12-11-시연용-예외-되돌림)).

| `state` | `level` / `color` | `title` (초안) | `action` | `voice.name` | `permit` |
|---|---|---|---|---|---|
| `STANDBY` | **`OFF` / `off`** (신호등 끔) | 멈춰 시스템 (로고 대기 화면, 화면 어디든 누르면 `start`) | `null` | — | `false` |
| `STANDBY` (`reason` `welcome`) | **`OFF` / `off`** | 안녕하세요. / 기계식 주차 시스템 내 잔류 인원을 감지하는 멈춰 솔루션입니다. (터치 1 뒤 같은 단계의 인사 안내. 화면에는 안내 문구와 [AI 분석 시작]만 가운데에. 화면을 누르면 `analyze`, 30초 무조작이면 로고 화면) | `null` | `welcome` | `false` |
| `ANALYZING` | `WARNING` / `yellow` | 잔류인원 감지 AI 분석중입니다. (로고 + 로딩, 조명 Pi 조명 켬 → 0.5초 뒤 3초 분석) | `null` | `analysis` | `false` |
| `SAFE` | `IDLE` / `green` | 사람이 감지되지 않았습니다! / 승강기 이용이 가능합니다! (조명 끔, 좌우 분할: 오른쪽 큰 [차량 번호 입력] → INBOUND. 저절로 넘어가지 않고 30초 무조작이면 STANDBY) | `null` | `safe` | `false` |
| `INBOUND` | `IDLE` / `green` | 차량 번호를 입력해 주세요 (키패드) → `{번호} 입고를 진행합니다` (3초 뒤 STANDBY, 60초 무입력이면 STANDBY) | `null` | `inbound_car_num` → 번호 입력 뒤 `inbound` | 번호 입력 뒤 **`true`** |
| `WARNING` | `BLOCKED` / `red` | 경고! 차량 내에 사람이 탐지되었습니다! / 2회 검출 시, 관리자가 호출됩니다. 모든 인원이 하차한 뒤에 버튼을 눌러주세요. (+ 근거 사진 배너, 버튼 하차했습니다. 무조작이어도 STANDBY로 돌아가지 않음(2026-12-09). 예전 `Q1`을 합침, 2026-12-08). 카메라 확인 불가(판정 `UNKNOWN`)면 경고! 차량 내부를 확인할 수 없습니다! / 다시 확인되지 않으면 관리자가 호출됩니다. 모든 인원이 하차한 뒤에 버튼을 눌러주세요. (사진 없음, 2026-12-11) | `check_inside` | `warning` | `false` |
| `ALERT` | `BLOCKED` / `red` | 관리자 호출중입니다. / 차량 근처에 대기해주세요. (2차 감지·확인 불가 또는 [관리자 호출] 버튼. 시연용, 음성이 끝난 뒤(5.4초) MANAGER) | `call_admin` | `manager` | `false` |
| `MANAGER` | `BLOCKED` / `red` | 관리자 호출 완료 (사진·요청 카드 없음, 5초 뒤 STANDBY) | `null` | — | `false` |

설명 문구(`display.message`)는 큰 제목 아래 한 줄로 짧게 둔다. 화면 배치는 단계로 정한다: `STANDBY`는 로고 대기 화면(이미지 `web/screen/assets/hyundai_aic_logo.png`, 제목 "멈춰 시스템"이 가운데, 인사하는 두 캐릭터는 작게 오른쪽 아래), 인사 안내(`STANDBY` + `reason` `welcome`)는 상태 카드 없이 안내 문구와 예전의 약 2배(820×190) [AI 분석 시작] 버튼(`#root.lay-welcome`, 고령자용), `ANALYZING`은 노트북 캐릭터 + 로고 + 로딩, `SAFE`는 왼쪽 결과 카드(손 흔드는 캐릭터) · 오른쪽 큰 [차량 번호 입력]의 좌우 분할(`#root.lay-safe`) (`SAFE`의 캐릭터는 큰 아이콘 대신 서고, 아이콘은 캐릭터 오른쪽 아래 배지가 된다, `app.js` `mascotOf()`), `WARNING`은 "경고!"를 크게 뗀 빨간 경고 카드(테두리 깜빡임) + 근거 사진 + 큰 [하차했습니다] 버튼(`#root.lay-warning`, 요청 사항 카드는 두지 않음), `INBOUND`는 차량 번호 키패드(숫자 0~9, 한글 40자, 지우기·입고), 나머지는 상태 카드 + 버튼(`ALERT`에서는 근거 사진 포함). 제목이 "경고!"로 시작하면 화면은 그 낱말만 따로 크게 그린다(`app.js` `splitKicker()`). 버튼 문구와 키패드만 화면에 있고, 그 밖의 문구는 모두 C의 `display`다. 연결이 끊기면 어느 단계든 빨간 "확인할 수 없습니다" 카드다(로고 화면을 띄우지 않는다). 대기 화면의 "정상 가동 중 / 카메라 점검 필요"는 `nodes[].alive`로만 고른다(휴면 중에도 노드 보고는 계속 온다).

신호등 `off`는 위저드 `STANDBY`(로고·인사 안내)에서만 규격이 허용한다. GPIO LED는 세 색을 모두 끈다. D가 C의 메시지를 믿을 수 없으면 꺼 둔 상태에서도 빨강을 켠다.

규칙

- **모의 운행 허가는 `EMPTY`와 허가 가능한 출력 상태가 필요합니다.** 위저드에서는 차량 번호를 입력한 뒤의 `INBOUND`에서만 허가합니다. DEC-012 사이클 재현 설정(`config/hub_c_cycle.yaml`)에서는 `cycle.permit_allowed`를 따르며 `STANDBY`의 `IDLE`은 초록이어도 허가 없음입니다.
- 더 엄격한 쪽(초록 → 노랑 → 빨강)으로는 즉시 바뀝니다. 풀어 주는 쪽은 판정을 그대로 따릅니다. 판정이 이미 "푸는 건 느리게"를 지킵니다.
- 자동 재확인 모드에서는 `occupied_block_s`를 끄면 `OCCUPIED`가 노랑입니다. 위저드의 감지 경고(`WARNING`)는 빨강입니다.
- 자동 재확인의 기본 `UNKNOWN`에는 `action`이 없습니다. DEC-012의 `exit_count_mismatch`는 `call_admin` 안내를 표시합니다.
- 위저드와 사이클이 모두 꺼져 있을 때는 사람 감지 이력과 `confirmed_hold_s`로 `IDLE`과 `CONFIRMED`를 나눕니다. 현행 색은 `display.color`, 모의 허가는 `signal.permit`을 확인합니다. [FSM_FLOW.md](FSM_FLOW.md)

음성 (`voice.seq`를 올리는 때)

- 더 엄격한 상태에 음성이 지정돼 있으면 즉시 재생을 요청합니다.
- 음성이 지정된 상태로 풀어지거나 같은 수준으로 바뀌면, 마지막 음성에서 `voice_gap_s`(기본 3초)가 지난 뒤 말합니다(자동 모드).
- **위저드 단계는 바뀔 때마다 즉시 말합니다(화면과 동시).** D는 재생 중인 이전 음성을 끊고 새 음성을 냅니다. C의 위저드는 자동으로 넘어가는 단계(`ALERT`→`MANAGER`, `MANAGER`→`STANDBY`, 입고 진행 안내→`STANDBY`)를 그 단계 음성이 끝날 때까지 유지합니다(`hub.wizard.voice_dir`, 현장 `assets/voice`: 시간 설정과 음성 길이 중 긴 쪽). 분석 결과는 3초 분석을 다 채운 뒤(조명 안정 포함 약 3.5초) 나오므로 `analysis` 음성(6.1초)은 결과 화면에서 끊깁니다.
- 번호를 입력하면(입고 진행) 같은 `INBOUND` 단계 안이지만 `inbound` 음성을 새로 냅니다(음성이 끝날 때까지 입고 진행 화면 유지).
- 음성이 없는 위저드 화면(`STANDBY` 로고 화면·`MANAGER`. 같은 `STANDBY`의 인사 안내는 `welcome` 음성이 있음)에 들어가면 C가 `voice.name: null`로 `seq`를 올리고, D는 재생 중인 이전 음성을 멈춥니다(예: 분석 음성 중 관리자 호출). D는 이전 `aplay`가 끝난 것을 확인(최대 0.3초)한 뒤 다음 음성을 띄웁니다.
- 같은 상태가 계속되면 `voice_repeat_s`에 적은 상태만 그 간격으로 반복합니다(기본: 반복 없음).

설정 (`config/hub_c.yaml`의 `state_server` 옵션): `occupied_block_s`, `confirmed_hold_s`, `voice_repeat_s`, `voice_gap_s`, `exterior`(외부 인원 카메라 이름).

### 3.3 예시 (JS 개발용)

`web/screen/samples/`에 아래 파일이 있습니다. 판정 Pi 없이 화면만 개발할 때 이 파일을 읽어 그리면 됩니다. 실제 출력 FSM 코드로 만든 것이라 규격과 어긋나지 않습니다. 규격이 바뀌면 `python -m psafe.ui.samples`로 다시 만들고, 테스트가 최신인지 검사합니다.

| 파일 | 상황 |
|---|---|
| `starting.json` | 판정 Pi가 막 켜짐 (첫 판정 전) |
| `idle.json` | 켜진 뒤 사람 없음, 차 진입 전 대기 (출력 상태 `IDLE`) |
| `confirmed.json` | 사람이 나간 뒤 재확인 통과, 검사 완료 (출력 상태 `CONFIRMED`) |
| `checking.json` | 사람이 사라졌고 확인 중 |
| `occupied.json` | B 카메라가 사람 1명을 봄 |
| `unknown.json` | A 카메라 무응답 |
| `rgb_lost.json` | (RGB를 쓰던 때의 예시) RGB 카메라 무응답. 현장 구성에는 RGB가 없다 |
| `wizard_*.json` (10개) | 터치 위저드 단계별 화면: `standby` · `welcome` · `welcome_gap` · `analyzing` · `safe` · `inbound` · `inbound_go` · `warning` · `alert` · `manager`. 시연 모드(`?demo=1`)에서 키 `a q g w e r f t u o` |

---

## 4. 출력 Pi(D)가 꼭 지켜야 할 규칙

### 화면(JS)이 지킬 규칙

안전과 직결되는 규칙입니다. 화면 디자인은 자유지만, 아래는 지켜 주세요.

1. **판단하지 않습니다.** `display`와 `wizard`의 출력 지시를 따릅니다. `verdict.kind`나 `nodes`를 보고 색·문구를 바꾸지 않습니다.
2. **연결이 끊기면 스스로 빨간 화면으로 바꿉니다.** 마지막 메시지를 받은 뒤 **1초 넘게** 유효한 새 메시지가 없으면 다음 화면 갱신 틱(100 ms 주기)에, 받은 값과 상관없이 `BLOCKED` / `red` / "확인할 수 없습니다 (화면 연결 끊김)"을 표시합니다. 판정 Pi가 멈추거나 C–D 연결이 끊겼을 때 **멈춘 초록 화면이 남지 않게** 하기 위해서입니다(신호등의 500 ms 감시와 같은 원리).
3. **처음 켜질 때는 빨간 화면으로 시작합니다.** 첫 메시지를 받기 전에는 "확인할 수 없습니다 (연결 중)"을 표시합니다. 초록으로 시작하지 않습니다.
4. **살아 있음을 보여 줍니다.** 메시지마다 바뀌는 작은 표시(예: 점 깜빡임)와 "마지막 갱신 N초 전"을 화면 구석에 둡니다.
5. **색만으로 구분하지 않습니다.** 색과 함께 제목 글자(가능하면 아이콘)를 표시합니다. 고령자·색각 이상 이용자를 위한 것입니다(DEC-006).
6. **오래된 메시지는 버립니다.** 같은 연결 안에서 `seq`가 마지막으로 받은 값보다 작거나 같으면 무시합니다. `EventSource`가 다시 연결되면(`open` 이벤트) 마지막 `seq`를 잊습니다. 판정 Pi가 재시작하면 `seq`가 0부터 다시 시작하기 때문입니다.
7. **규격 버전이 다르면** "확인할 수 없습니다 (화면 버전 불일치)"를 표시합니다.

### 출력 프로그램(D의 Python)이 지킬 규칙

화면 JS와 같은 원칙입니다. 판정 담당이 구현합니다.

1. **판단하지 않습니다.** 신호등은 `signal`, 음성은 `voice`만 따릅니다. 구현: `src/psafe/ui/client.py` (실행), `receiver.py` (수신·끊김 감시), `sinks.py`·`gpio_led.py` (출력).
2. **1초 초과 무수신, 최초 수신 전, 규격 오류에는 빨강을 출력합니다.** 무수신은 출력 갱신 틱에서 반영합니다. GPIO 내부 감시는 감시 스레드가 실행 중일 때 500 ms 초과 무갱신을 100 ms마다 확인합니다. 키오스크 실행기는 자식 종료를 500 ms마다 확인하고 빨강 유지를 시도합니다.
3. **유효한 메시지는 `voice.seq`가 바뀌고 음성이 지정돼 있을 때 재생합니다.** 단절·규격 오류에는 `link_lost`를 한 번 요청합니다. 시작 중·종료 때는 요청하지 않습니다. 재연결 때 마지막 음성 번호를 초기화하므로 같은 음성이 다시 나올 수 있습니다.
4. **같은 연결 안에서 `seq`가 이전보다 작거나 같은 메시지는 버립니다.** 다시 연결한 뒤 첫 메시지는 받아들입니다.

---

## 5. 화면 구성과 UX (구현된 것)

화면(`web/screen/`)은 **처음 기계식 주차장을 쓰는 고령자**를 기준으로 만들었습니다. 무엇을 보여 줄지는 C가 정하고(§1 역할 분담), 화면은 그 지시를 크게·쉽게 보여 주고 입력을 C에 전달합니다.

### 5.1 한눈에 보기: 단계(state)별 화면

![키오스크 화면 흐름](images/ui_flow.png)

(실제 화면 코드를 시연 모드 `?demo=1`로 띄워 캡처. ⑦·⑨의 감지 사진은 시연 영상에서 자른 예시이며, 현장에서는 실내 카메라가 감지한 부분이 들어갑니다.)

| # | `wizard.step` | 색·신호등 | 화면 구성 | 이용자 입력 | 다음 단계 | 음성 |
|---|---|---|---|---|---|---|
| ① | `STANDBY` | 끔 | 로고 + "멈춰 시스템", 오른쪽 아래 캐릭터 2명, 정상 가동 / 카메라 점검 필요 표시 | 화면 아무 곳 | ② | 없음 |
| ② | `STANDBY` (`welcome`) | 끔 | 안내 문구 + 큰 [AI 분석 시작] (820×190, 60px) | 버튼 또는 화면 아무 곳 | ③ (30초 무조작 → ①) | `welcome` |
| ③ | `ANALYZING` | 노랑 | 노트북 캐릭터 + 로고 + 로딩, "분석 1/2회차" | 없음 (조명 켬 → 0.5초 → 3초 분석) | ④ 또는 ⑦ | `analysis` |
| ④ | `SAFE` | 초록 | 왼쪽: 결과 + 손 흔드는 캐릭터 / 오른쪽: 큰 [차량 번호 입력] | 버튼 | ⑤ (30초 무조작 → ①) | `safe` |
| ⑤ | `INBOUND` | 초록 | 차량 번호 키패드 (숫자 0~9, 한글 40자, 지우기·입고). 형식이 맞을 때만 [입고] 켜짐 | 번호 | ⑥ (60초 무조작 → ①) | `inbound_car_num` |
| ⑥ | `INBOUND` (`inbound_go`) | 초록 · 운행 허가 | "{번호} 입고를 진행합니다" 상태 카드 | 없음 | 3초(음성이 길면 음성 길이) 뒤 ① | `inbound` |
| ⑦ | `WARNING` | 빨강 (테두리 깜빡임) | "경고!"를 크게 뗀 경고 카드 + 감지 사진 카드 + 사진 배너 + 큰 [하차했습니다] | 버튼 | ⑧ (무조작이어도 ①로 돌아가지 않음) | `warning` |
| ⑧ | `ANALYZING` (2차) | 노랑 | ③과 같음, "분석 2/2회차" | 없음 | 사람 없음 → ④, 또 감지 → ⑨ | `analysis` |
| ⑨ | `ALERT` | 빨강 | "관리자 호출중입니다" + 감지 사진 카드 | 없음 ([관리자 호출] 버튼으로도 들어옴) | 음성이 끝난 뒤(5.4초) ⑩ | `manager` |
| ⑩ | `MANAGER` | 빨강 | "관리자 호출 완료" 상태 카드 하나 | 없음 | 5초 뒤 ① | 없음 |

모든 화면 공통: 왼쪽 위 [자주 묻는 질문], 오른쪽 위 [관리자 호출], 아래 줄에 마지막 갱신 시각. C와 연결이 끊기거나 메시지가 규격에 맞지 않으면 어느 단계든 빨간 "확인할 수 없습니다"(§4).

### 5.2 UX 설계와 구현

| 설계 | 구현 | 코드 |
|---|---|---|
| 한 화면에 할 일 하나, 버튼은 크게 | 인사 화면은 [AI 분석 시작] 하나만 가운데(예전의 약 2배), 화면 아무 곳을 눌러도 시작. SAFE는 좌우 분할로 오른쪽 절반이 버튼. 경고는 [하차했습니다] 하나. 예전의 하차 확인 질문(Q1)·[첫 화면으로]는 없앰(2026-12-08) | `style.css` `#root.lay-welcome`·`lay-safe`·`lay-warning`, `app.js` `layoutOf()`·`tapAction()` |
| 색만으로 구분하지 않음 | 색 + 큰 제목 + 아이콘(+캐릭터). 신호등 LED가 화면과 같은 색. "경고!"는 낱말만 따로 크게 | `app.js` `splitKicker()`·`mascotOf()`, §4 규칙 5 |
| 친근함 | 캐릭터: 대기(인사하는 두 명, 작게), 분석 중(노트북), SAFE(손 흔들기). 입고 진행·경고 화면에는 두지 않음 | `web/screen/assets/mascot_*.png`, `index.html` `.idle-mascot` |
| 화면·음성·신호등을 동시에 | 셋 다 같은 `/api/events`를 받음. 단계가 바뀌면 즉시 새 음성(이전 음성은 끊음). 자동 전환은 음성이 끝날 때까지 기다림 | `deploy/pi_d/output_runner.py`, §3.2 음성 |
| 화면은 판단하지 않음 | 제목·문구·색은 C의 `display` 그대로. 버튼 문구와 키패드만 화면에 있음 | `app.js` `render()`, §4 규칙 1 |
| 안전 버튼은 언제나 | [관리자 호출]은 대기 로고·사진 배너·도움말 창 위에서도 맨 위. 확인 창 없이 한 번 누르면 바로 호출 | `style.css` `.btn-sos`(z-index 20), `app.js` `requestSos()` |
| 왜 경고인지 보여 줌 | 사람으로 인식된 부분(감지 박스만 자른 사진)을 배너로 크게, 닫은 뒤에는 사진 카드로 | `app.js` `renderEvidenceBanner()`·`renderEvidence()` |
| 스스로 찾는 도움 | [자주 묻는 질문] 6개, 누르면 답이 펼쳐짐. 지금 화면 색의 질문을 먼저 펼침 | `app.js` `faqOpen()`·`FAQ_BY_STEP` |
| 멈추거나 방치되지 않게 | 무조작 30초(인사·SAFE)·60초(번호 입력) → 대기. 단 사람이 감지된 경고 화면은 버튼을 누를 때까지 유지(대기로 돌아가지 않음). 1초 무수신 → 빨강. 키오스크 실행기가 화면 멈춤(beat 끊김)을 감시해 다시 불러옴 | `hub/wizard.py` `input_timeout_s`·`inbound_timeout_s`, `app.js` `render()`, `deploy/pi_d/app_kiosk.py` |
| 현장 장비에서 그대로 | 1024×600 기준으로 그리고 실제 화면 크기에 맞춰 확대·축소. 인터넷 없이(CDN 없음, 글꼴 Noto Sans CJK). D의 브라우저(QtWebEngine 5.15, Chromium 87 기반)에서 되는 CSS·JS만 사용 | `app.js` `fitToScreen()`, `tests/ui/test_screen.py` |

### 5.3 화면 기능 상세

| 상태 | 화면 동작 | 코드 |
|---|---|---|
| 구현됨(2026-12-04, 12-08 변경) | 대기 화면을 누르면 인사 안내(`STANDBY` + `reason` `welcome`), 한 번 더 누르면 분석(`ANALYZING`)을 시작합니다. 위저드 버튼은 C의 `wizard.actions` 순서로 표시합니다(WARNING: [하차했습니다]). 분석 중에는 회차, 경고에는 감지한 카메라와 실패 횟수를 표시합니다. | `web/screen/index.html`, `style.css`, `app.js`의 `tapAction()`·`renderWizard()`·`pressWizard()` |
| 구현됨(2026-12-04) | `SAFE` 뒤 `INBOUND`에서 차량 번호 키패드를 그립니다. 형식(`12가3456`·`123가4567`)이 맞을 때만 [입고] 버튼이 켜지고 `inbound {plate}`를 보냅니다. 번호는 C·D 어디에도 기록하지 않습니다. | `app.js`의 `buildKeypad()`·`renderInbound()`·`validPlate()`, `index.html`의 `#inbound-view` |
| 구현됨(2026-12-08 변경) | 오른쪽 위 [관리자 호출] 버튼은 안전 버튼이라 **어느 화면에서든**(대기 로고 화면, 사진 배너·자주 묻는 질문 창 위 포함) 맨 위에 보입니다(창은 상단 줄 아래에서 열림). 누르면 **확인 창 없이 바로** `POST /api/sos`를 보내고, 접수되면 C가 `ALERT`(관리자 호출중, 시연용)로 바꿉니다. 이전 단계 음성은 멈추고 `manager` 음성만 나옵니다. 이미 `ALERT`·`MANAGER`이면 그대로입니다. 보내지 못하면(연결 끊김·3초 시간 초과) "지금은 화면으로 호출할 수 없습니다 / 비상 인터폰 또는 관리실 전화를 이용해 주세요" 창을 띄웁니다. | `hub/wizard.py`의 `WizardFSM.handle()`, `app.js`의 `requestSos()`·`showSosFailure()` |
| 구현됨(2026-12-02) | 감지 경고·관리자 호출 화면에서 파란 요청 사항 카드 자리에 감지 박스만 자른 사진 카드를 표시하고, 새 감지 결과마다 '사람으로 인식된 화면' 배너를 크게 띄웁니다(닫기, 사진 카드를 누르면 다시 열기). 자세한 규칙은 §3.1 `evidence`. | `app.js`의 `wizardEvidence()`·`renderEvidence()`·`renderEvidenceBanner()`, `index.html`의 `#card-evidence`·`#modal-evidence` |
| 구현됨(2026-12-08 변경) | 왼쪽 위 버튼의 이름은 **[자주 묻는 질문]**입니다(예전 '도움말'). 처음 이용하는 고령자 기준의 질문 6개입니다(처음 이용 방법 · 노란 화면 · 초록 화면 · 빨간 '경고!' 화면 · 아무도 없는데 빨간 화면 · 급할 때 관리자 호출). 질문을 누르면 그 아래로 답이 펼쳐집니다(한 번에 하나, 다시 누르면 접힘). 질문 왼쪽 띠 색이 화면 색과 같고, 답은 아이콘 + 굵은 핵심 한 줄 + 할 일 순서입니다. 창을 열면 지금 단계에 맞는 질문을 먼저 펼칩니다(분석 중 → 노란 화면, `SAFE`·`INBOUND` → 초록 화면, `WARNING`·`ALERT`·`MANAGER` → 빨간 화면, 그 밖에는 모두 접힘). 마지막으로 누른 뒤 60초가 지나면 저절로 닫히고, 더 엄격한 색으로 바뀌면 바로 닫힙니다. 답을 펼쳐 목록이 넘치면 목록만 스크롤하고(늘 보이는 스크롤 막대) 펼친 질문을 보이게 옮깁니다. 문구는 C의 화면 문구·버튼 이름(`AI 분석 시작`, `차량 번호 입력`, `하차했습니다`, `관리자 호출`)과 맞춥니다. | `index.html`의 `#modal-help`(`.faq-item`), `app.js`의 `faqOpen()`·`FAQ_BY_STEP`·`HELP_MS`, `style.css`의 `.faq-*` |
| 구현됨(2026-12-07) | 조명 Pi(E) 적외선 조명: C가 켬 확인 뒤 분석하고 결과가 나오면 끕니다. 10초 안에 켜졌다는 답이 없으면 분석하지 않고 대기 화면으로 돌아가 "적외선 조명이 켜지지 않아 시스템 점검이 필요합니다!" 배너를 띄웁니다(`wizard.reason = light_failed`). | `hub/light.py` `HttpLight`, `hub/runner.py` `_sync_light()`, `app.js` `lightFailed()` |
| 시연용 | 관리자 호출은 화면 전환만 하고 알림·기록을 남기지 않습니다. 확인 불가(카메라 무응답 등)는 `WARNING`입니다(`v1.0-demo`는 시연용으로 `SAFE`). | DECISIONS DEC-014, [FSM_FLOW.md](FSM_FLOW.md) |

현재 제목·색·음성은 §3.2를, 단계 흐름과 현장 확인 기준은 [SCENARIOS.md](SCENARIOS.md)를 봅니다.

### 5.4 자주 묻는 질문 (화면 문구)

화면 왼쪽 위 **[자주 묻는 질문]**을 누르면 열리는 6문항입니다. 원문은 [`web/screen/index.html`](../web/screen/index.html)의 `#modal-help`이고, 창을 열 때 지금 단계에 맞는 질문을 먼저 펼칩니다(`app.js` `FAQ_BY_STEP`). 아래는 화면 문구 그대로입니다.

| # | 띠 색 | 질문 | 답 | 먼저 펼치는 단계 |
|---|---|---|---|---|
| 1 | 파랑 | 처음이에요. 어떻게 이용하나요? | ① 차에서 **모든 분이 내립니다.** ② 화면을 누르고 **'AI 분석 시작'**을 누릅니다. ③ 초록 화면이 나오면 **'차량 번호 입력'**을 눌러 번호를 넣습니다. | — |
| 2 | 노랑 | 노란 화면은 무슨 뜻인가요? | **AI가 카메라로 차 안을 살펴보는 중**입니다. 몇 초면 끝납니다. 차에서 조금 떨어져 기다려 주세요. | `ANALYZING` |
| 3 | 초록 | 초록 화면은 무슨 뜻인가요? | **차 안에 사람이 없어 안전합니다.** '차량 번호 입력'을 눌러 번호를 넣으면 입고가 시작됩니다. 30초 동안 누르지 않으면 처음 화면으로 돌아갑니다. | `SAFE` · `INBOUND` |
| 4 | 빨강 | 빨간 '경고!' 화면은 무슨 뜻인가요? | **차 안에서 사람이 보였습니다.** 사진을 확인하고 모두 내린 뒤 '하차했습니다'를 누르면 한 번 더 확인합니다. 그때도 사람이 보이면 **관리자를 자동으로 부릅니다.** 차 근처에서 기다려 주세요. | `WARNING` · `ALERT` · `MANAGER` |
| 5 | 빨강 | 아무도 없는데 빨간 화면이 나와요. | 가방·옷·인형 같은 물건이 **사람처럼 보일 수 있습니다.** 사진에 표시된 자리의 물건을 치우고 '하차했습니다'를 눌러 주세요. '차량 내부를 확인할 수 없습니다'라고 나오면 **카메라가 차 안을 보지 못한 것**입니다. 모두 내린 뒤 '하차했습니다'를 눌러 다시 확인해 주세요. | — |
| 6 | 빨강 | 급할 때 관리자는 어떻게 부르나요? | 화면 **오른쪽 위 빨간 '관리자 호출'** 버튼을 한 번 누르세요. 어느 화면에서든 바로 부릅니다. 화면이 멈췄다면 비상 인터폰이나 관리실 전화를 이용해 주세요. | — |

질문을 누르면 그 아래로 답이 펼쳐지고(한 번에 하나), 마지막으로 누른 뒤 60초가 지나면 창이 저절로 닫힙니다(§5.3).

---

## 6. 실행

현장 보드에서는 `deploy/run.sh <a|b|c|d|e>`(별칭 `psafe`)로 실행합니다. 최신 코드를 받고, 가상환경 `~/psafe-venv`의 라이브러리 버전을 한 줄로 확인한 뒤 실행합니다. 현장 주소일 때 전원만 넣으면 자동 실행되게 하려면 `deploy/autostart/install.sh <역할> <현장 IP>`를 씁니다(A·B·C·E는 systemd 서비스 `psafe-auto`, D는 데스크톱 자동 실행). **화면 파일은 C가 요청마다 디스크에서 읽어 제공하므로, 화면(`web/screen/`)만 고쳤다면 C에서 코드를 받은 뒤 D 화면을 다시 불러오면(D에서 Ctrl+R 또는 D 재시작) 됩니다.** C의 판정 코드를 고쳤다면 C를 재시작합니다.

```
# Pi C: 현장 위저드와 출력 상태 서버
deploy/run.sh c                                  # = python -m psafe --config config/field/hub_c.yaml

# Pi D: 화면 + 음성 + 신호등 (명령 하나. 출력 프로그램을 자식 프로세스로 함께 띄움)
deploy/run.sh d                                  # = python3 deploy/pi_d/app_kiosk.py --server http://<C 주소>:8080 (C 주소: PSAFE_C_IP, 기본 192.168.20.42)

# Pi D 별도 실행: config/output_d.yaml의 server를 C 주소로, led backend를 gpiozero로,
# voice player를 command(디렉터리 assets/voice)로 설정한 뒤 실행
python -m psafe --config config/output_d.yaml
chromium --kiosk --noerrdialogs --disable-infobars http://<C 주소>:8080/        # 배포판에 따라 chromium-browser
```

Pi D 설치와 부팅 시 자동 실행은 [`deploy/pi_d/README.md`](../deploy/pi_d/README.md)를 봅니다.

### PC에서 화면 시험 (라즈베리파이 없이)

```
python -m psafe.tools.fake_hub --open
```

`fake_hub`는 키로 판정을 고릅니다. `python -m psafe.tools.fake_nodes`는 모의 A·B 보고에 실제 `Aggregator.step()`을 적용합니다([FSM_FLOW.md](FSM_FLOW.md) §1의 ①~⑥). 이 두 도구는 위저드를 끈 자동 모드 화면용입니다. 키는 터미널이나 브라우저(`?testkeys=1`)에서 누릅니다. `fake_nodes`의 사람 감지 우선순위 시험 키 `p`는 터미널에서 누릅니다.

두 도구의 옵션은 `--port`, `--bind 0.0.0.0`(다른 기기에서 보기), `--occupied-block-s 10`(사람 감지가 지속되면 빨강)입니다. 화면만 시연할 때는 `?demo=1`을 씁니다.

| 키 | 판정 | 화면 |
|---|---|---|
| (누르기 전) | UNKNOWN (켜진 직후, 카메라 노드 보고 전) | 빨강 "확인할 수 없습니다" |
| 1 | EMPTY | 초록 "대기 중입니다" (4로 사람을 본 뒤면 "확인이 끝났습니다") |
| 2 · 3 | CHECKING (확인 중 · 재확인 중) | 노랑 "확인 중입니다" |
| 4 | OCCUPIED (B가 1명) | 노랑 + 요청 "차량 내부 확인" |
| 5 · 6 · 7 | UNKNOWN (A 무응답 · B 카메라 가림 · RGB 무응답) | 빨강 "확인할 수 없습니다" |
| 8 | 판정 Pi 종료 | 빨강 "시스템이 멈췄습니다" |
| 0 | 송신 멈춤·재개 (C가 죽은 상황) | 1초 뒤 빨강 "화면 연결 끊김" |
| a · s · q | 자동 시나리오 · SOS 응답 전환(501 ↔ 성공) · 종료 | |

### 터치 위저드 시연 (카메라 없이)

```
python -m psafe.tools.fake_wizard                  # 브라우저 http://127.0.0.1:8080/
python -m psafe.tools.fake_wizard --wifi field     # 현장 Wi-Fi 지연 흉내 (왕복 약 0.8초)
```

모의 A·B·RGB와 C는 `LoopbackNetwork`로 메모리에서 메시지를 주고받습니다. C는 실제 `Hub`·`WizardFSM`·HTTP 상태 서버를 실행합니다. 화면을 두 번 눌러 분석을 시작하고 터미널 키로 모의 노드 상태를 바꿉니다. Pi D에서 보려면 `--bind 0.0.0.0`으로 띄우고 `app_kiosk.py --server http://<PC IP>:8080`으로 접속합니다. 표의 2초·5초는 모의 노드가 요청을 본 뒤 답을 만드는 시간입니다. 화면 전환에는 통신·판정·표시 주기가 추가됩니다. 이 도구는 지금도 모의 RGB 노드를 함께 띄웁니다(현장 구성에는 RGB가 없음). 확인 불가는 현장 위저드와 같이 `WARNING`입니다([FSM_FLOW.md](FSM_FLOW.md#확인-불가--warning-2026-12-11-시연용-예외-되돌림)).

| 키 | 카메라가 보는 것 | 분석을 시작하면 |
|---|---|---|
| 1 | 모두 비어 있음 (모의 응답 2초) | 조명 안정 0.5초 + 3초 분석 뒤 초록 `SAFE` → 차량 번호 입력 |
| 2 · 3 | B(실내) / RGB(외부) 사람 1명 | 빨강 `WARNING` + 감지한 카메라 이름 + [하차했습니다] (모의 노드는 사진을 올리지 않아 사진 배너는 없음) |
| 4 | A 카메라 고장 | 3초 뒤 빨강 `WARNING` "차량 내부를 확인할 수 없습니다!" (사유 `confirm_fault_A`, 사진 없음) |
| 5 | RGB 무응답 | RGB 답을 검사 제한(8초)까지 기다린 뒤 빨강 `WARNING` 확인 불가 (`confirm_timeout`) |
| 6 | A 느림 (모의 응답 5초) | 5초 뒤 초록 `SAFE` |
| 7 | 카메라 모두 고장 | 3초 뒤 빨강 `WARNING` 확인 불가. [하차했습니다] 뒤 또 확인 불가면 `ALERT` |
| w · 0 · q | 현장 Wi-Fi 지연 켜기/끄기 · C 송신 중단/재개 · 종료 | 무수신 1초 초과 후 다음 화면 갱신에서 빨강 |

사람 감지 또는 확인 불가가 `max_retries`(2)회째면 위 경고 대신 관리자 호출(`ALERT`)로 전환합니다. 감지와 확인 불가는 같은 횟수로 셉니다.

### 안내 음성 파일 (TTS)

음성은 D의 출력 프로그램이 `assets/voice/<voice.name>.wav`를 재생합니다(`aplay`). 파일은 TTS로 만듭니다. 문구는 `src/psafe/tools/make_voice.py`의 `VOICE_TEXTS` 한 곳에만 둡니다. 위저드 단계 음성(아래 첫 표)은 팀이 만든 녹음 파일을 그대로 저장소에 두며(`RECORDED_VOICES`, 문구는 참고용), 기본 실행은 이 파일을 덮어쓰지 않습니다(다시 만들 때만 `--only welcome …`).

```
python -m psafe.tools.make_voice                  # Windows 내장 한국어 음성 (오프라인)
python -m psafe.tools.make_voice --engine edge    # 신경망 음성 (인터넷, pip install edge-tts, ffmpeg)
python -m psafe.tools.make_voice --list           # 문구 확인
```

위저드 단계 음성 (녹음 파일, 2026-12-04)

| 파일 | 언제 | 길이 | 문구 (참고) |
|---|---|---|---|
| `welcome.wav` | 첫 터치 뒤 인사 안내 (`STANDBY` + `reason` `welcome`) | 6.9 s | 안녕하세요. 기계식 주차 시스템 내 잔류 인원을 감지하는 멈춰 솔루션입니다. |
| `analysis.wav` | `ANALYZING` | 6.1 s | 잔류인원 감지 AI 분석중입니다. 잠시만 기다려주십시오. (결과가 나오면 끊김) |
| `safe.wav` | `SAFE` | 3.6 s | 사람이 감지되지 않았습니다! 승강기 이용이 가능합니다! |
| `inbound_car_num.wav` | `INBOUND` 들어갈 때 (번호 입력) | 3.0 s | 차량 번호를 입력해주십시오. |
| `inbound.wav` | 번호 입력 뒤 입고 진행 (`INBOUND` `inbound_go`) | 2.4 s | 입고를 진행합니다. |
| `warning.wav` | `WARNING` ([하차했습니다] 버튼과 함께) | 5.6 s | 사람 감지 경고 (2026-12-05 팀 새 녹음, 앞 무음 0.2초로 다듬음). |
| `q1.wav` | (재생 안 함) | 4.8 s | 사람이 전부 하차했나요? … 2026-12-08에 `Q1` 화면을 `WARNING`에 합치면서 쓰지 않는다. 파일은 남겨 둠 |
| `manager.wav` | `ALERT` 관리자 호출중 (2차 감지·[관리자 호출] 버튼, 5.4초 동안 유지 뒤 MANAGER) | 5.4 s | 관리자 호출 안내 (2026-12-05 팀 새 녹음, 앞 무음 0.2초로 다듬음) |

`STANDBY`와 `MANAGER`(관리자 호출 완료 5초)에는 음성이 없습니다. 이 단계로 바뀌면 이전 음성을 멈춥니다.

자동 모드·공통 음성 (TTS)

| 파일 | 언제 (위저드·자동 모드·D 수신 장애) | 문구 (초안, DEC-006) |
|---|---|---|
| `confirmed.wav` | 자동 모드 `CONFIRMED`(초록) | 차량 내부 확인이 끝났습니다. |
| `checking.wav` | 자동 모드 `CHECKING` (노랑) | 확인 중입니다. 잠시만 기다려 주세요. |
| `occupied.wav` | 자동 모드 `OCCUPIED`(노랑) | 차량 안에 사람이 있습니다. 차량 내부를 확인해 주세요. |
| `blocked.wav` | 자동 모드에서 `OCCUPIED`가 `occupied_block_s` 이상 계속 (빨강, 기본 비활성) | 운행할 수 없습니다. 차량 안에 사람이 있습니다. 관리자를 기다려 주세요. |
| `unknown.wav` | 자동 모드 `UNKNOWN` (빨강) | 차량 내부를 확인할 수 없습니다. 잠시 기다려 주세요. |
| `link_lost.wav` | D가 무수신 또는 규격 오류를 감지 | 시스템 연결이 끊겼습니다. 확인할 수 없습니다. 관리자에게 문의해 주세요. |

Pi에서 미리 점검: D에서 `python -m psafe.tools.voice_check`(파일 검사 → 하나씩 재생 → 재생 중 끊고 바로 다음 재생, 마지막 줄 `OK`), C에서 `python -m psafe.tools.voice_check --hold`(자동 전환이 기다릴 음성 길이). 저장소 폴더에서 `PYTHONPATH=src`로 실행합니다.

PC에서 소리로 확인: `fake_hub`를 켠 뒤 다른 터미널에서 `python -m psafe --config config/output_d_pc.yaml` (Windows 재생기 `winsound`).

---

## 7. 규격 바꾸기

- **필드를 추가**하는 것은 `v`를 유지합니다. JS는 모르는 필드를 무시합니다.
- **필드의 뜻을 바꾸거나 지우는 것**은 `v`를 올리고, 이 문서와 Python·JS를 **같은 PR**에서 함께 고칩니다.

## 8. 아직 하지 않은 것·정하지 않은 것

| 항목 | 지금 상태 | 관련 |
|---|---|---|
| 관리자 알림·수신 확인·인증된 복구 | 시연용: 화면 전환만 하고 실제 알림·기록이 없음 | DEC-008·013·014, §5.3 |
| 확인 불가 처리 | 되돌림(2026-12-11): 확인 불가는 `WARNING`(문구 분리) → 2차 `ALERT`. 남은 일: 현장 Wi-Fi에서 잦은 확인 불가(빈 차 경고) 줄이기, 시야 확보(가림·선팅) 기준 | DEC-004·013·014 |
| 차량 번호의 주차 시스템 연동 | 번호는 입고 진행 안내에만 쓰고 어디에도 보내거나 기록하지 않음 | §5.3 |
| 경고 화면에서 이용자가 떠난 경우 | 경고 화면은 무조작이어도 유지되고(2026-12-09) 관리자 호출로 넘어가지도 않음. 이용자 이탈을 알아채 관리자에게 알리는 처리는 미구현 | DEC-013·014 |
| 도움말의 그림·시연 영상 안내 | 검토만 함(2026-12-08). 촬영해 둔 시연 영상은 예전 화면이라 다시 찍어야 하고, D 브라우저가 재생할 수 있는 형식(WebM 등)을 확인해야 함. 지금은 글로 된 자주 묻는 질문 | §5.3 |
| 화면 문구 확정 | 위저드 단계 문구·음성은 팀 녹음으로 쓰는 중. 자동 모드 문구는 초안 | DEC-006 |
| 근거 사진 요청의 인증·접근 제어 | 내부망 전제, 인증 없음 | [COMM_PROTOCOL.md §9.4](COMM_PROTOCOL.md#94-제안-항목과-구현-상태) |
| 출력 Pi(D) 고장을 C·관리자가 알 방법 | 없음 (D 스스로 빨강 표시만) | [ARCHITECTURE.md §1](ARCHITECTURE.md#1-전체-구성-pi-5대) |
| 시연 도구 정리 | `fake_wizard`는 아직 모의 RGB 노드를 함께 띄움(현장 구성에는 RGB 없음) | §6 |

출력 경로의 실기 측정은 [COMM_PROTOCOL.md §6.2](COMM_PROTOCOL.md#62-실측-실제-pi)에 정리되어 있습니다.
