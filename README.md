# 기계식 주차장 차량 내 잔류 인원 감지 시스템

**On-Device AI for Vehicle Occupant Detection**

> 현대 AI Campus · 온디바이스 AI 프로젝트  
> Team. 멈춰조 · 2026.11.20 ~ 2026.12.10

`On-Device AI` `Computer Vision` `Raspberry Pi 4` `Near-Infrared` `Blender`

## 1. 프로젝트 소개

기계식 주차장에 차량을 입고하기 전, 차량 외부에 설치된 카메라를 통해 차량 내부에 남아 있는 사람을 감지하는 온디바이스 AI 안전 시스템을 개발합니다.

운전자가 하차한 뒤에도 뒷좌석에 동승자나 잠든 탑승자가 남아 있을 수 있습니다. 차량 측면의 NoIR 카메라 A·B로 차량 내부의 잔류 인원을 확인합니다.

### 검사 회차 (DEC-013)

| 상태 | 기능 | 코드·동작 |
| --- | --- | --- |
| 구현됨(PR #33) | Q1에서 1회 검사·재검사 | `hub/wizard.py`의 `WizardFSM._start_inspection()`과 `Inspection.step()`이 Q1 ‘예’ 또는 재검사부터 A·B·RGB의 새 `confirm_id` 응답을 검사합니다. |
| 구현됨(PR #33) | Q2 응답과 모의 허가 | `WizardFSM.handle()`·`step()`이 검사 통과 결과를 유지하고 Q2 ‘예’에서만 허가 단계에 들어갑니다. ‘아니오’ 또는 입력 시간 초과 시 Q1으로 돌아갑니다. |
| 구현 전 | 가시성 | 선팅·가림으로 내부가 실제로 보이는지 판별하는 기준은 남아 있습니다. |
| 범위 밖(팀 결정) | Q2 근거 재검증·재진입 감지 | Q2 수락 시 근거를 다시 확인하지 않습니다. Q2 대기·허가 중 재진입은 판정에 반영하지 않습니다(DEC-013). |

단계와 현장 시험 기준은 [SCENARIOS.md](./docs/SCENARIOS.md), 모드별 판정은 [FSM_FLOW.md](./docs/FSM_FLOW.md)에 있습니다.

### 개발 목표

- 차량 내부 잔류 인원 감지와 회차별 미탐·오탐 감소
- 다중 카메라를 활용한 사각지대 및 미검출 감소
- Raspberry Pi 4 기반 실시간 영상 처리 및 로컬 AI 추론
- 위험 상황에서 주차설비 운행 제한 신호 및 이용자 안내 제공
- 기존 기계식 주차시설에도 적용하기 쉬운 저비용 시스템 구현

## 2. 주요 기능

| 기능 | 상태 | 설명 |
| --- | --- | --- |
| 차량 내부 인원 감지 | 구현 | NoIR A·B의 사람 검출 결과를 C에서 종합합니다. 좌석별 가시성과 감지 성능은 검증 항목입니다. |
| 상태 표시 및 경보 | 구현 | D가 C의 SSE 상태를 받아 화면·음성·신호등으로 출력합니다. |
| 위저드 버튼·상태 표시 | 구현됨(PR #33) | `web/screen/app.js`의 `renderWizard()`·`requestWizard()`가 C의 버튼 목록을 그리고 입력을 전달합니다. |
| 확인 불가 안내·관리자 호출 상태 | 구현됨(PR #33) | `ui/output_fsm.py`의 `DEFAULT_LOOKS`가 확인 불가 시 다시 확인할지 묻습니다. `WizardFSM.handle()`·`_finish_inspection()`은 SOS 또는 연속 실패 한도에서 `ALERT`(관리자 호출중, 시연용) → `MANAGER` → `STANDBY`로 전환합니다. 알림·기록은 남기지 않습니다. |
| 감지 근거 사진 | 구현 | 사람을 감지한 카메라가 감지 박스만 잘라 C로 보내고, 화면이 카메라 이름과 함께 표시합니다. 사진은 C 메모리에만 두고 다음 검사·처음 화면에서 지웁니다([COMM_PROTOCOL.md §9.3](docs/COMM_PROTOCOL.md#93-노드--c--d-탐지-근거-사진-http)). |
| 외부 관리자 알림 | 구현 전 | 실제 관리실 알림은 후속 항목입니다. |

## 3. 시스템 아키텍처

Raspberry Pi 4 5대의 역할과 실기 위저드 연결입니다.
보드별 역할, 판단 원칙, 상태 전이와 판정 규칙은 [시스템 구조 문서](./docs/ARCHITECTURE.md)에 정리되어 있습니다.

```mermaid
flowchart TD
    A[측면 NoIR 카메라 A] --> C[Raspberry Pi 4 A<br/>내부 인원 감지]
    B[측면 NoIR 카메라 B] --> D[Raspberry Pi 4 B<br/>내부 인원 감지]
    L[NIR 조명] -. 차량 내부 조사 .-> A
    L -. 차량 내부 조사 .-> B
    E[RGB 카메라] --> F["Raspberry Pi 4 RGB<br/>외부 인원 감지"]
    C -- UDP --> G[Raspberry Pi 4 C<br/>감지 결과 통합 및 잔류 인원 판정]
    D -- UDP --> G
    F -- UDP --> G
    G -- HTTP SSE --> O["Raspberry Pi 4 D<br/>상태 출력 + 이용자 입력"]
    O -- HTTP POST --> G
    O --> H[외부 터치스크린]
    O --> I[3색 LED 및 스피커]
```

### 카메라 배치

- NoIR 카메라: 차량 측면에 배치하며 앞좌석과 뒷좌석을 가능한 한 함께 촬영합니다.
- NIR 조명은 NoIR 카메라 가까이 오프셋을 두고 설치합니다. 카니발 기본안은 카메라보다 앞쪽 0.25 m, 유리 쪽 0.12 m, 아래 0.02 m입니다(DEC-010).
- RGB 카메라의 현재 설정은 차량 외부·출입문 쪽 사람 감지이며, A·B와 함께 1회 검사에 참여합니다. 역할 최종 확정은 팀 결정입니다. [RGB 현장 설정](./config/field/node_rgb.yaml)

소형 차량과 카니발급 대형 차량의 차체 크기 및 좌석 배치가 다르므로 카메라 높이, 거리, 화각을 차량별로 검증합니다.

### On-Device AI 적용 이유

- 별도 추론 서버 및 클라우드 운영 비용 절감 가능
- 외부 서버 의존성 감소 및 시스템 구성 간소화
- 기존 주차시설에 추가 설치하기 쉬운 구조
- 차량 내부 영상의 외부 전송 최소화

## 4. Hardware & Software

| 구분 | 구성 | 비고 |
| --- | --- | --- |
| Edge Device | Raspberry Pi 4 | 5대: 카메라 노드 3대(NoIR A·B, RGB) + 판정 1대(C) + 출력·입력 1대(D) |
| Interior Camera | Raspberry Pi NoIR Camera | 2대 기본안, 차량 측면 |
| RGB Camera | RGB Camera | 1대, 외부 인원 감지용 현장 설정 |
| Illumination | NIR LED | 카메라 가까이 오프셋 배치 (DEC-010) |
| User Interface | 터치스크린, 스피커, 3색 LED | 외부 이용자 안내 |
| Object Detection | YOLO 계열 | 최종 모델 및 입력 해상도 선정 예정 |
| Synthetic Dataset | Blender | 합성 영상 및 학습 라벨 생성 |
| Communication | 보드 간 결과 전송 및 통합 | 카메라 ↔ C UDP, C → D HTTP SSE, D → C 위저드 버튼 HTTP POST |

## 5. Dataset & Model Training

합성 데이터 기반으로 초기 모델을 구축하고, 실제 데이터를 단계적으로 추가하여 실제 환경에 대한 감지 성능을 보완합니다.

| 데이터셋 | 취득 방법 | 목적 |
| --- | --- | --- |
| Synthetic Dataset | Blender 기반 합성 데이터 생성 | 초기 모델 학습 및 MVP 구현 |
| DriveFace | 이용 승인 및 데이터 적합성 확인 후 확보 | 실사 데이터 추가 및 모델 보완 |
| Real-world Dataset | 팀 자체 촬영 (12/5~12/6 예정) | 실제 환경 평가 및 Edge Case 보완 |

### 데이터 생성 및 촬영 조건

| 항목 | 조건 |
| --- | --- |
| 실차 | 9인승 카니발 |
| Blender 차량 에셋 | 아이오닉 9 (활용 예정) |
| 좌석 범위 | 3열을 차단하고 1·2열만 사용하는 5인승 조건 |
| 탑승 인원 | 0~5명 |
| 자세 | 앉아 있는 자세, 누워 있는 자세 |
| 가림 요소 | 모자, 담요, 좌석 및 차체에 의한 가림 |
| 촬영 조건 | 차량 외부 측면, 조명, 선팅, 유리창 개방 여부 등 |
| 라벨 | 사람 Bounding Box 및 실제 탑승 인원 수 |

학습·검증·테스트 데이터는 차량 및 촬영 시퀀스 단위로 분리하여 데이터 누수를 방지합니다. DriveFace는 승인 및 이용 조건을 확인한 후 활용하며, 자체 촬영은 참여자와 시설 관리자의 동의를 받아 진행합니다.

## 6. Performance Evaluation

Raspberry Pi 4와 고사양 PC에서 동일한 모델과 입력 데이터를 사용해 추론 성능을 비교합니다. 워밍업 후 각 조건을 60초씩 측정하며 모델 추론 시간과 전체 파이프라인 처리 시간을 구분합니다.

| 평가 항목 | 지표 |
| --- | --- |
| 모델 크기 | Model Size (MB) |
| 처리 속도 | FPS, 평균 추론 지연시간 및 P95 (ms) |
| 병목 분석 | 전처리·추론·후처리 시간 (ms) |
| 자원 사용량 | CPU/GPU 사용률, 메모리 사용량 |
| 객체 검출 성능 | Precision, Recall, F1-score |
| 잔류 인원 감지 성능 | 검사 회차별 미탐률·오탐률 (핵심) |
| 인원 수 추정 성능 | MAE (보조 지표) |

추가적으로 단일/다중 카메라, 차량 크기, 선팅, 유리창 개방 여부, NIR 조명, 탑승 자세 및 가림 조건에 따른 감지 성능을 비교합니다.

> Pi 4 추론 성능, Wi-Fi 통신 및 12-01 실기 연동 결과는 [실험 기록](./docs/EXPERIMENTS.md)에 있습니다. 가림·선팅·누운 자세의 미탐과 확인 불가 처리를 우선 검증합니다.

## 7. User Interface & Safety

차량 내부에 남은 인원의 대응에 의존하지 않도록 이용자용 디스플레이는 차량 외부에 설치합니다. 큰 글씨와 높은 명암 대비를 적용합니다. 상태 카드는 위저드 단계에 맞춰 표시합니다. 현재 도움말에는 자동 모드의 색·상태 설명과 선팅 안내가 남아 있습니다.

위저드는 대기 화면(`STANDBY`)에서 시작합니다. 한 번 누르면 인사(`WELCOME`), 한 번 더 누르면 조명을 켜고 0.5초 뒤 카메라 3대가 3초 동안 분석합니다(`ANALYZING`). 사람이 없으면 초록 `SAFE` 뒤 차량 번호를 입력하고(`INBOUND`), 이때만 모의 운행 허가를 냅니다. 사람이 감지되면 빨강 `WARNING`(근거 사진) → `Q1` ‘사람이 전부 하차했나요?’로 묻고, 다시 감지되면 `ALERT`(관리자 호출, 시연용)로 갑니다. [화면과 버튼](./docs/UI_SCREEN.md#5-검사-회차-화면과-버튼)

> 운행 제한은 모의 인터록을 기준으로 개발합니다. 실제 설비 연동에는 제조사 협의 및 별도 안전성 검증이 필요합니다.

## 8. Project Schedule

| Phase | 기간 (2026년) | 주요 내용 |
| --- | --- | --- |
| Phase 0 | ~11/20 | 역할 분배 |
| Phase 0 | 11/21 ~ 11/24 | 사전 조사 및 지식 공유 |
| Phase 1 | 11/25 ~ 11/27 | 환경 구축, Dummy Test, 장비 세팅 |
| 시험 | 11/27 | 4과목 시험 (~Pruning) |
| Phase 2 | 11/28 ~ 12/02 | 합성 데이터 구축, 모델 학습·추론, MVP 구현 및 성능 측정 |
| Phase 3 | 12/03 ~ 12/07 | 성능 개선 및 주변 장치 연동 |
| Field Test | 12/05 ~ 12/06 | 실제 환경 테스트, 자체 데이터 촬영, Edge Case 보완 |
| Presentation | 12/08 ~ 12/09 | 최종 발표 자료 및 대본 작성 |
| Final Presentation | 12/10 | 최종 발표 |

## 9. Team

**멈춰조 (현대 AI Campus)**

팀원별 담당 업무 및 기여 내역은 역할 분배 내용을 바탕으로 업데이트할 예정입니다.

## 10. Project Documents

| 문서 | 내용 |
| --- | --- |
| [DECISIONS.md](./DECISIONS.md) | 기술 및 설계 의사결정, 결정 근거, 검증 항목, 후속 작업, 변경 이력 |
| [docs/ARCHITECTURE.md](./docs/ARCHITECTURE.md) | 시스템 구조: Pi 5대의 역할과 연결, 판단 원칙, 상태와 판정, 출력·관리자 알림, **코드 폴더 구조와 Pi별 설치·배포 규칙**, 아직 정하지 않은 항목, 알려진 약점과 위험 |
| [docs/CODE_STATUS.md](./docs/CODE_STATUS.md) | 코드 상태: psafe(핵심) · psafe_v2(하차 장면 녹화·분석) · psafe_v3(진입 확인)의 역할, 실행, 설정, 한계 |
| [docs/FSM_FLOW.md](./docs/FSM_FLOW.md) | 상태 기계: 터치 위저드(2026-12-04 흐름), v2 동결 트리거, v3 진입 확인, 기존 DEC-012 사이클 |
| [docs/SCENARIOS.md](./docs/SCENARIOS.md) | 위저드 흐름, 안전 불변식, 엣지 케이스 및 현장 시험 기준 |
| [docs/UI_SCREEN.md](./docs/UI_SCREEN.md) | SSE 상태 JSON v1, 위저드 화면과 버튼 규격 |
| [docs/COMM_PROTOCOL.md](./docs/COMM_PROTOCOL.md) | 프로토콜 v3 기준 r7, Wi-Fi 실측, 위저드 POST API 및 후속 통신 제안 |
| [docs/EXPERIMENTS.md](./docs/EXPERIMENTS.md) | 엣지 케이스와 실험 기록: Pi 4 추론 성능, ESP32 워치독, 보드 간 통신(UDP 채택, Wi-Fi 지연) |
| [deploy/pi_d/README.md](./deploy/pi_d/README.md) | 출력 Pi(D) 실행: 화면 · 음성 · 신호등 LED 동시 출력, 배선, 실기 시험 방법 |
| [docs/camera_study_2026-11-26/camera_study.md](./docs/camera_study_2026-11-26/camera_study.md) | 카메라 배치 측정 보고서: NoIR 카메라 위치·높이·각도별로 좌석이 얼마나 보이는지 비교 |
| [docs/dataset_v2_2026-11-30/README.md](./docs/dataset_v2_2026-11-30/README.md) | 합성 데이터셋 v2: 승하차장·카메라·선팅 설정, 클래스, 학습용/확인불가 분리, 파일 구조 |
| [comm_data/README.md](./comm_data/README.md) | 보드 연결, 통신 비교 및 진단용 카메라 전송 자료 |

---

현재 개발 중인 프로젝트이며, 확정된 실행 방법과 실험 결과는 개발 진행에 맞춰 업데이트할 예정입니다.
