# 기계식 주차장 차량 내 잔류 인원 감지 시스템

**On-Device AI for Vehicle Occupant Detection**

> 현대 AI Campus · 온디바이스 AI 프로젝트  
> Team. 멈춰조 · 2026.11.25 ~ 2026.12.10  
> 📑 [최종 발표 자료 (PDF)](https://github.com/Hyundai-AI/parking-occupant-detection/releases/tag/v1.0-demo) · 발표 시점 코드 태그 `v1.0-demo`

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
| 💡 **적외선 조명 분석** | 검사를 시작하면 조명 Pi(E)로 적외선(NIR) 조명을 켜고, 켜짐 응답을 받은 뒤 0.5초 안정 후 3초 동안 분석합니다. 10초 안에 응답이 없으면 대기 화면에 점검 배너를 띄웁니다(현장 C 설정 `hub.light.url`에 조명 Pi 주소를 넣었을 때. 비우면 조명 없이 0.5초 뒤 분석). |
| 👆 **터치 안내 흐름** | 외부 7인치 터치스크린으로 대기 → 인사 → 분석 → 결과 순서로 안내합니다. 왼쪽 위 **자주 묻는 질문** 버튼([6문항](./docs/UI_SCREEN.md#54-자주-묻는-질문-화면-문구))은 지금 화면 색에 맞는 질문을 먼저 펼쳐 주고, HDMI 모니터에 같은 화면을 복제할 수 있습니다. |
| ✅ **이상 없음 → 입고** | 사람이 없으면 초록 안내 뒤 차량 번호를 입력해 입고를 진행합니다. |
| ⚠️ **잔류 인원 경고와 재검사** | 사람이 감지되면 경고("모든 인원이 하차한 뒤에 버튼을 눌러주세요.")와 감지 사진을 보여 주고, '하차했습니다'를 누르면 다시 검사합니다. 경고 화면은 아무도 누르지 않아도 대기 화면으로 돌아가지 않습니다. |
| 🚨 **관리자 호출** | 재검사에서도 사람이 감지되면 관리자 호출 화면으로 넘어갑니다. 화면 맨 위 [관리자 호출] 버튼으로 대기 화면을 포함해 어느 화면에서든 바로 호출할 수도 있습니다(시연용: 실제 알림·기록 없음). |
| 📷 **감지 근거 사진** | 사람으로 판단한 부분만 잘라 카메라 이름과 함께 화면에 보여 줍니다. 사진은 C 메모리에만 두고, 다음 검사를 시작하거나 경고·관리자 호출중 화면을 벗어나면 지웁니다. |
| 🔊 **화면 · 음성 · 신호등 안내** | 단계마다 화면 문구, 음성 안내, 3색 LED(초록·노랑·빨강)를 함께 출력합니다. |
| 🛡️ **장애 시 안전 쪽 표시** | 판정 Pi와 연결이 끊기거나 화면·출력 프로그램이 멈추면 빨강으로 바뀝니다. |
| 🔒 **온디바이스 처리** | 모든 추론을 Raspberry Pi 안에서 처리하며, 차량 내부 영상을 외부 서버로 보내지 않습니다. |

> 운행 제한은 모의 인터록 기준입니다.

### 🛡️ 안전 설계: 의심스러우면 막는 쪽으로

원칙은 "**막는 쪽(사람 있음·확인 불가)으로는 즉시, 푸는 쪽(비었음)으로는 확인을 거쳐 천천히**"입니다. 보드마다 스스로 이상을 판단해 막는 쪽으로 보냅니다.

| 보드 | 이상 상황 | 처리 |
| --- | --- | --- |
| Pi A · B (카메라) | 너무 어두움·밝음, 화면 멈춤, 빈 프레임, 오래된 판단 | 고장(FAULT)으로 C에 보고 |
| Pi C (판정) | 카메라 무응답·순서 어긋남·재시작 | 확인 불가(UNKNOWN). 사람 검출이 항상 우선 |
| Pi D (출력) | C와 1초 이상 끊김, 화면 멈춤, 출력 프로그램 종료 | 화면·신호등 빨강 유지 |

전체 상태 기계 사슬과 코드 위치: [FSM_FLOW.md §0~1](./docs/FSM_FLOW.md#0-요약)

#### 시연용 예외와 발표 뒤 되돌림

- **발표 시연([`v1.0-demo`](https://github.com/Hyundai-AI/parking-occupant-detection/tree/v1.0-demo)):** 현장 Wi-Fi 때문에 확인 불가가 너무 잦아(2026-12-05 현장 시험), 시연 동안 C에서 **확인 불가를 통과(SAFE)로 처리**했습니다. 카메라 한 대가 고장 나도, 전부 끊겨도 통과였습니다.
- **지금(2026-12-11 되돌림):** 확인 불가는 미검출로 보지 않고 사람 감지와 같은 경고 흐름을 탑니다. 화면은 "**경고! 차량 내부를 확인할 수 없습니다!**"와 [하차했습니다]이고, 다시 분석해도 감지되거나 확인 불가면 관리자 호출입니다. 카메라 한 대만 확인하지 못해도 마찬가지입니다. 동작 흐름 그림은 그대로입니다(그림의 '미검출'은 모든 카메라가 정상일 때만). [자세한 내용](./docs/FSM_FLOW.md#확인-불가--warning-2026-12-11-시연용-예외-되돌림)
- **운영 전 남은 일:** 현장 Wi-Fi에서는 확인 불가가 잦아 빈 차도 경고가 자주 날 수 있습니다. 유선 연결·Wi-Fi 절전 끄기 등 통신 개선이 필요합니다.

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
| Object Detection | 사람: 팀 파인튜닝 YOLO26n 1클래스, 입력 640×192, ONNX INT8 정적 양자화 (`best_int8_percentile_192x640.onnx`, 12/09) · 창문: side_v2 (YOLO26n, 640×320) | 회차 시작 때 창문을 찾아 그 높이의 띠(원본 1280×384)를 사람 모델에 넣음. 못 찾으면 예전 고정 띠(원본 y 344~728)를 같은 모델로 봄 (`window_band`) |
| Synthetic Dataset | Blender | 합성 영상 및 학습 라벨 생성 |
| Communication | 보드 간 결과 전송 및 통합 | 카메라 ↔ C UDP, C → D HTTP SSE, D → C 버튼 HTTP POST, C → E 조명 HTTP ([COMM_PROTOCOL.md](./docs/COMM_PROTOCOL.md)) |

### 사람 검출 모델 (최종)

COCO 사전학습 YOLO26n을 합성 데이터(Blender)·웹 이미지·실측 NoIR 사진으로 파인튜닝하고(입력 640×192, AdamW, 초기 학습률 0.002, batch 16, 100 epoch, 앞 10층 고정), ONNX Runtime 정적 양자화(QDQ, 가중치 INT8 채널별·활성값 UINT8, 검출 헤드는 FP32, Percentile 99.99% 보정)로 INT8을 만들었습니다. 수치는 최종 발표 자료(2026-12-10) 기준이며, 학습·양자화 원본은 실험 저장소([iyebin/exp-parking-occupant-detection](https://github.com/iyebin/exp-parking-occupant-detection))에 있습니다. 자세한 기록은 [EXPERIMENTS.md EXP-021](./docs/EXPERIMENTS.md)에 있습니다.

| 단계 | 정밀도 | 재현율 | mAP50 | mAP50-95 |
| --- | --- | --- | --- | --- |
| YOLO26n (COCO, 파인튜닝 전) | 62.32% | 60.09% | 58.46% | 26.38% |
| 파인튜닝 (FP32) | 96.54% | 92.96% | 96.11% | 78.81% |

| 양자화 비교 (검증 168장: 합성 140·웹 20·실측 8) | 평균 추론 | fps | 파일 | 박스 재현율 | mAP50-95 |
| --- | --- | --- | --- | --- | --- |
| FP32 | 227.9 ms | 4.39 | 9.70 MB | 92.49% | 77.41% |
| INT8 MinMax | 62.0 ms | 16.13 | 3.33 MB | 92.49% | 75.03% |
| **INT8 Percentile (현장 사용)** | 62.4 ms | 16.03 | 3.33 MB | 92.02% | 76.34% |

> INT8 Percentile은 FP32 대비 추론 시간이 약 3.65배 빨라지고(fps 약 12 향상), 객체 단위 F1은 0.918 → 0.914로 거의 그대로입니다. 남은 개선점은 실측 데이터 확장과 더 강한 적외선 조명으로의 시험입니다(발표 자체 평가).

## 5. Team

**멈춰조 (현대 AI Campus)**

| 이름 | 역할 | 담당 업무 |
| --- | --- | --- |
| 이예빈 | 팀장 | PM, 기획(아키텍처), 모델 파인튜닝, 양자화, 입력 해상도 비교, 데이터 라벨링, 모델 추론 속도 비교, 시연 영상 제작 |
| 공준기 | 팀원 | 합성 데이터셋 생성, 데이터 통합, 3D 시뮬레이션, AI 모델 학습 및 검증 |
| 신용우 | 팀원 | 개발 아키텍처 설계 및 시스템 구현, 판정·안내 흐름(FSM) 및 안전 처리 구현, 보드 간 통신 시간 동기화 설계 |
| 신준호 | 팀원 | 통합 문서 관리, 하드웨어·보드 간 통신(통신 규격·실측) |
| 오은혜 | 팀원 | 카메라 테스트, 모델 학습, 파인튜닝, 양자화, 프로젝트 발표 |
| 이호석 | 팀원 | UX/UI 개발 및 통합, 보드 간 통신, 양자화, 모델 비교분석, 프로세스 적용 및 검증 |
| 장원석 | 팀원 | 합성 데이터 구축, 사람 탐지 모델(SSD) 개발·경량화, 창문 검출 모델(YOLO26n) 개발 및 실차 검증 |
| 김정인 | 멘토 | 차량 지원, 방향성 피드백 |

## 6. Project Documents

| 문서 | 내용 |
| --- | --- |
| [최종 발표 자료 (Release `v1.0-demo`)](https://github.com/Hyundai-AI/parking-occupant-detection/releases/tag/v1.0-demo) | 2026-12-10 최종 발표 PDF와 발표 시점 코드 |
| [DECISIONS.md](./DECISIONS.md) | 기술 및 설계 의사결정, 결정 근거, 검증 항목, 후속 작업, 변경 이력 |
| [docs/ARCHITECTURE.md](./docs/ARCHITECTURE.md) | 시스템 구조: Pi 5대의 역할과 연결, 판단 원칙, 상태와 판정, 출력과 이용자 입력, 코드 폴더 구조와 배포 규칙 |
| [docs/FSM_FLOW.md](./docs/FSM_FLOW.md) | 상태 기계: 1204 최종 state 7단계 흐름, 위저드 아래의 상태 기계 사슬 |
| [docs/SCENARIOS.md](./docs/SCENARIOS.md) | 시연 환경과 절차, 흐름, 메인 시나리오 |
| [docs/COMM_PROTOCOL.md](./docs/COMM_PROTOCOL.md) | 보드 간 통신 규격: UDP v4 메시지, 현장 구성(IP·포트), 위저드 POST, 탐지 근거 사진, 조명 HTTP, 통신 실측 |
| [docs/UI_SCREEN.md](./docs/UI_SCREEN.md) | C → D 화면 상태 JSON 규격, 단계별 화면·음성, 연결 끊김 처리 |
| [docs/EXPERIMENTS.md](./docs/EXPERIMENTS.md) | 엣지 케이스와 실험 기록: Pi 4 추론 성능, 측면 모델(COCO → 팀 INT8), 창문 기준 띠, 보드 간 통신(UDP 채택, Wi-Fi 지연) |
| [docs/camera_study_2026-11-26/camera_study.md](./docs/camera_study_2026-11-26/camera_study.md) | 카메라 배치 측정 보고서: NoIR 카메라 위치·높이·각도별로 좌석이 얼마나 보이는지 비교 |
| [deploy/autostart](./deploy/autostart/README.md) · [deploy/pi_d](./deploy/pi_d/README.md) · [deploy/pi_light](./deploy/pi_light/README.md) | 현장 자동 실행, 출력 Pi D(키오스크·HDMI 복제·음성·LED), 조명 Pi E(릴레이 배선) |

---

2026-12-10 최종 발표 시점의 저장소는 태그 [`v1.0-demo`](https://github.com/Hyundai-AI/parking-occupant-detection/tree/v1.0-demo)입니다. 그 뒤 확인 불가를 통과로 처리하던 시연용 예외를 되돌렸습니다(§2 안전 설계). 현장 설정은 `config/field/`, 보드 실행은 `deploy/run.sh a·b·c·d·e`가 기준입니다. 관리자 호출(기록 없음)은 시연용이며 실제 운영 전에 보강해야 합니다.
