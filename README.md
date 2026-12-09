# 기계식 주차장 차량 내 잔류 인원 감지 시스템

**On-Device AI for Vehicle Occupant Detection**

> 현대 AI Campus · 온디바이스 AI 프로젝트  
> Team. 멈춰조 · 2026.11.20 ~ 2026.12.10

`On-Device AI` `Computer Vision` `Raspberry Pi 4` `Near-Infrared` `Blender`

## 1. 프로젝트 소개

기계식 주차장에 차량을 입고하기 전, 차량 외부에 설치된 카메라를 통해 차량 내부에 남아 있는 사람을 감지하는 온디바이스 AI 안전 시스템을 개발합니다.

운전자가 하차한 뒤에도 뒷좌석에 동승자나 잠든 탑승자가 남아 있을 수 있습니다. 차량 측면의 NoIR 카메라 A·B로 차량 내부의 잔류 인원을 확인합니다.

### 개발 목표

- 차량 내부 잔류 인원 감지와 미탐·오탐 감소
- 다중 카메라를 활용한 사각지대 및 미검출 감소
- Raspberry Pi 4 기반 실시간 영상 처리 및 로컬 AI 추론
- 위험 상황에서 주차설비 운행 제한 신호 및 이용자 안내 제공
- 기존 기계식 주차시설에도 적용하기 쉬운 저비용 시스템 구현

## 2. 주요 기능

| 기능 | 설명 |
| --- | --- |
| 🔍 **차량 내부 잔류 인원 감지** | 차량 측면 NoIR 카메라 2대(A·B)가 YOLO로 사람을 실시간 검출하고, 판정 Pi(C)가 두 카메라의 결과를 종합합니다. |
| 💡 **적외선 조명 분석** | 검사를 시작하면 조명 Pi(E)로 적외선(NIR) 조명을 켜고, 켜짐 응답을 받은 뒤 0.5초 안정 후 3초 동안 분석합니다. 10초 안에 응답이 없으면 대기 화면에 점검 배너를 띄웁니다. |
| 👆 **터치 안내 흐름** | 외부 터치스크린으로 대기 → 인사 → 분석 → 결과 순서로 안내합니다. |
| ✅ **이상 없음 → 입고** | 사람이 없으면 초록 안내 뒤 차량 번호를 입력해 입고를 진행합니다. |
| ⚠️ **잔류 인원 경고와 재검사** | 사람이 감지되면 경고("모든 인원이 하차한 뒤에 버튼을 눌러주세요.")와 감지 사진을 보여 주고, '하차했습니다'를 누르면 다시 검사합니다. |
| 🚨 **관리자 호출** | 재검사에서도 사람이 감지되면 관리자 호출 화면으로 넘어갑니다. 화면의 버튼으로 직접 호출할 수도 있습니다. |
| 📷 **감지 근거 사진** | 사람으로 판단한 부분만 잘라 카메라 이름과 함께 화면에 보여 줍니다. 사진은 C 메모리에만 두고, 다음 검사를 시작하거나 경고·관리자 호출중 화면을 벗어나면 지웁니다. |
| 🔊 **화면 · 음성 · 신호등 안내** | 단계마다 화면 문구, 음성 안내, 3색 LED(초록·노랑·빨강)를 함께 출력합니다. |
| 🛡️ **장애 시 안전 쪽 표시** | 판정 Pi와 연결이 끊기거나 화면·출력 프로그램이 멈추면 빨강으로 바뀝니다. |
| 🔒 **온디바이스 처리** | 모든 추론을 Raspberry Pi 안에서 처리하며, 차량 내부 영상을 외부 서버로 보내지 않습니다. |

> 운행 제한은 모의 인터록 기준입니다.
>
> ⚠️ 안전 원칙은 "확인할 수 없으면 막는다"이지만, 지금 시연 코드는 카메라 고장·무응답·시간 초과(확인 불가)를 통과로 처리합니다(2026-12-05 팀 결정, 시연용). 실제 운영 전에는 차단으로 되돌려야 합니다. 자세한 내용은 [FSM_FLOW.md](./docs/FSM_FLOW.md#시연용-임의-수정-확인-불가--safe-2026-12-05-팀-결정)에 있습니다.

## 3. 시스템 아키텍처

### 동작 흐름

![멈춰 시스템의 동작 방식](./picture/final_state_flow.png)

상태 전이와 판정 규칙은 [FSM_FLOW.md](./docs/FSM_FLOW.md), 보드별 역할과 판단 원칙은 [ARCHITECTURE.md](./docs/ARCHITECTURE.md)에 정리되어 있습니다.

### 보드 구성

Raspberry Pi 4 5대로 구성합니다. 외부·출입문 쪽 RGB Pi는 12/05 현장 시험 뒤 팀 결정으로 뺐고(하차 인원을 셀 필요가 없음), 그 보드(rpi-lhs5979)를 적외선 조명 제어용 Pi E로 다시 씁니다(12/07).

| 보드 | 역할 | 연결 |
| --- | --- | --- |
| Pi A · Pi B | 차량 측면 NoIR 카메라로 내부 인원 감지 (YOLO) | → C: 감지 결과 (UDP), 감지 근거 사진 (HTTP) |
| Pi C | A·B 결과 종합, 잔류 인원 판정, 터치 안내 흐름 진행, 조명 제어 | → D: 화면 상태 (HTTP SSE) |
| Pi D | 외부 터치스크린 · 스피커 · 3색 LED 출력, 이용자 입력 | → C: 버튼 입력 (HTTP POST) |
| Pi E | 적외선 조명 릴레이 (GPIO26) | ← C: 켬·끔 (HTTP), 켜짐 확인 응답 |

### 카메라 배치

- NoIR 카메라: 차량 측면에 배치하며 앞좌석과 뒷좌석을 가능한 한 함께 촬영합니다.
- NIR 조명은 NoIR 카메라 가까이 오프셋을 두고 설치합니다. 카니발 기본안은 카메라보다 앞쪽 0.25 m, 유리 쪽 0.12 m, 아래 0.02 m입니다(DEC-010).

소형 차량과 카니발급 대형 차량의 차체 크기 및 좌석 배치가 다르므로 카메라 높이, 거리, 화각을 차량별로 검증합니다.

### On-Device AI 적용 이유

- 별도 추론 서버 및 클라우드 운영 비용 절감 가능
- 외부 서버 의존성 감소 및 시스템 구성 간소화
- 기존 주차시설에 추가 설치하기 쉬운 구조
- 차량 내부 영상의 외부 전송 최소화

### 프로젝트 구조

```
📦 ExitGuard
├── 📂 src
│   ├── 📂 psafe                # 5대 Pi가 함께 쓰는 본 코드 (실행할 때 주는 설정 파일로 역할이 정해짐)
│   │   ├── common              # 공통: 보드 간 메시지 형식, UDP 통신, 시계, 설정 읽기, 판정 종류
│   │   ├── node                # 카메라 Pi A·B: 카메라 입력 → 화면 상태 검사 → YOLO 사람 검출 → 판단 → C로 보고, 감지 사진 전송
│   │   ├── hub                 # 판정 Pi C: A·B 결과 종합, 터치 안내 흐름(7단계), 조명 제어
│   │   ├── ui                  # 출력: C의 화면 상태 서버(SSE) / D의 음성·신호등(GPIO LED)
│   │   ├── light               # 조명 Pi E: C의 HTTP로 적외선 조명 릴레이 켬·끔
│   │   └── tools               # 개발·시험 도구: 추론 속도 측정, 가짜 노드·허브, 시연용 가짜 위저드, 음성 점검
│   └── 📂 psafe_v2             # 카메라 Pi A·B 실행 진입점 (psafe 노드를 그대로 실행)
│
├── 📂 web/screen               # 외부 터치스크린 화면 (HTML·JS·CSS). C가 제공하고 D가 띄움
├── 📂 assets/voice             # 단계별 안내 음성 (인사, 분석, 안전, 경고, 하차 확인, 관리자 호출 등)
├── 📂 yoloModels               # Pi에서 쓰는 YOLO 모델 (ONNX)
│
├── 📂 config
│   ├── field                   # 현장 설정: Pi A·B·C (IP만 채워 실행)
│   └── *.yaml                  # PC 시험용 설정 (가짜 카메라·영상·웹캠, 출력 Pi D)
├── 📂 deploy
│   ├── run.sh                  # 보드 실행 한 줄: 코드 받기 → 실행 (a·b·c·d·e)
│   ├── setup_venv.sh           # 보드별 가상환경 ~/psafe-venv 만들기 (처음 한 번)
│   ├── autostart               # 현장 주소일 때만 전원만 넣으면 자동 실행
│   ├── pi_d                    # 출력 Pi D: 화면 키오스크·음성·LED 실행기
│   └── pi_light                # 조명 Pi E: 릴레이 배선·실행 안내
│
├── 📂 scripts/model            # 모델 변환(ONNX)·Pi 추론 속도 측정 스크립트
├── 📂 scenarios                # 카메라 판단 로직 시험용 가상 장면 (CI에서 자동 실행)
├── 📂 tests                    # 자동 테스트 (common·node·hub·ui·tools)
│
├── 📂 docs                     # 설계·실험·통신·화면 규격 문서
├── 📂 comm_data                # 보드 간 통신 비교 측정 자료
├── 📂 picture                  # 동작 흐름도, 카메라 배치 3면도
└── 📜 DECISIONS.md             # 기술·설계 의사결정 기록
```

> `hub/cycle.py`·`recap.py`·`exit_count.py`, `node/exit_tracker.py`는 RGB Pi를 쓰던 시절의 코드로, 현재 현장 구성에서는 쓰지 않습니다([ARCHITECTURE.md §6.1](./docs/ARCHITECTURE.md)).

| 보드 | 실행하는 코드 |
| --- | --- |
| Pi A · Pi B | `psafe/common` + `psafe/node` (`deploy/run.sh a`, `b`) |
| Pi C | `psafe/common` + `psafe/hub` + `psafe/ui` (화면 상태 서버) + `web/screen` (`deploy/run.sh c`) |
| Pi D | `psafe/ui` (음성·LED) + `deploy/pi_d` (화면 키오스크) (`deploy/run.sh d`) |
| Pi E | `psafe/light` (적외선 조명 릴레이 HTTP 서버) (`deploy/run.sh e`) |

## 4. Hardware & Software

| 구분 | 구성 | 비고 |
| --- | --- | --- |
| Edge Device | Raspberry Pi 4 | 5대: 카메라 노드 2대(NoIR A·B) + 판정 1대(C) + 출력·입력 1대(D) + 조명 1대(E) |
| Interior Camera | Raspberry Pi NoIR Camera | 2대, 차량 측면 |
| Illumination | NIR LED + 릴레이 | 카메라 가까이 오프셋 배치 (DEC-010). 조명 Pi E의 GPIO26 릴레이로 분석 중에만 켬 |
| User Interface | 터치스크린, 스피커, 3색 LED | 외부 이용자 안내 |
| Object Detection | YOLO26n (ONNX, COCO 사람 클래스, FP32) + 창문 검출 side_v2 | 회차 시작 때 창문을 찾아 그 높이의 띠(640×192)로 사람 검출, 못 찾으면 기본 영역(640×320) (`window_band`, 12/08) |
| Synthetic Dataset | Blender | 합성 영상 및 학습 라벨 생성 |
| Communication | 보드 간 결과 전송 및 통합 | 카메라 ↔ C UDP, C → D HTTP SSE, D → C 버튼 HTTP POST, C → E 조명 HTTP ([COMM_PROTOCOL.md](./docs/COMM_PROTOCOL.md)) |

## 5. Team

**멈춰조 (현대 AI Campus)**

팀원별 담당 업무 및 기여 내역은 역할 분배 내용을 바탕으로 업데이트할 예정입니다.

## 6. Project Documents

| 문서 | 내용 |
| --- | --- |
| [DECISIONS.md](./DECISIONS.md) | 기술 및 설계 의사결정, 결정 근거, 검증 항목, 후속 작업, 변경 이력 |
| [docs/ARCHITECTURE.md](./docs/ARCHITECTURE.md) | 시스템 구조: Pi 5대의 역할과 연결, 판단 원칙, 상태와 판정, 출력과 이용자 입력, 코드 폴더 구조와 배포 규칙 |
| [docs/FSM_FLOW.md](./docs/FSM_FLOW.md) | 상태 기계: 1204 최종 state 7단계 흐름, 위저드 아래의 상태 기계 사슬 |
| [docs/SCENARIOS.md](./docs/SCENARIOS.md) | 시연 환경과 절차, 흐름, 메인 시나리오 |
| [docs/COMM_PROTOCOL.md](./docs/COMM_PROTOCOL.md) | 보드 간 통신 규격: UDP v4 메시지, 현장 구성(IP·포트), 위저드 POST, 탐지 근거 사진, 조명 HTTP, 통신 실측 |
| [docs/UI_SCREEN.md](./docs/UI_SCREEN.md) | C → D 화면 상태 JSON 규격, 단계별 화면·음성, 연결 끊김 처리 |
| [docs/EXPERIMENTS.md](./docs/EXPERIMENTS.md) | 엣지 케이스와 실험 기록: Pi 4 추론 성능, 보드 간 통신(UDP 채택, Wi-Fi 지연) |
| [docs/camera_study_2026-11-26/camera_study.md](./docs/camera_study_2026-11-26/camera_study.md) | 카메라 배치 측정 보고서: NoIR 카메라 위치·높이·각도별로 좌석이 얼마나 보이는지 비교 |

---

현재 개발 중인 프로젝트이며, 확정된 실행 방법과 실험 결과는 개발 진행에 맞춰 업데이트할 예정입니다.
