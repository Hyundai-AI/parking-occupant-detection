# psafe_v2 — 측면 카메라 실행 진입점

`python -m psafe_v2 --config config/field/node_a.yaml`은 **psafe 카메라 노드를 그대로 실행한다.** `deploy/run.sh a|b`가 이 명령을 쓴다.

- **2026-12-07 팀 결정: 판정은 실시간 YOLO만 쓴다.** 하차 장면 녹화(`recording/`), 사후 분석·8장 선별(`analysis/`), C 업로드(`recap_client.py`), 오프라인 재현 도구(`lab.py`)는 지웠다.
  - 근거: 녹화에서 고른 8장 분석이 실시간보다 인원을 적게 센 구간이 있었고([EXPERIMENTS.md](../../docs/EXPERIMENTS.md) EXP-018, E-35·E-37), 분석 스레드가 실시간 추론과 CPU를 나눠 썼다.
- 탐지 근거 사진은 이 패키지와 관계없다. 실시간 YOLO가 사람으로 본 프레임에서 `psafe/node/evidence.py`가 잘라 보낸다.
- C의 측면 요약 수신 코드(`hub/recap.py`)는 남아 있으나 현장 설정에서 꺼져 있다(`config/field/hub_c.yaml` `hub.recap.enabled: false`). 화면은 바뀌지 않는다.
- 의존 방향은 한쪽뿐이다: `psafe_v2 -> psafe` (`tests/psafe_v2/test_boundary.py`).
