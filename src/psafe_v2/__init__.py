"""ExitGuard v2 실행 진입점 (측면 카메라 A·B).

2026-12-07 팀 결정: 판정은 실시간 YOLO만 쓴다. 하차 장면 녹화·사후 분석·C 업로드 코드는 지웠다.
`python -m psafe_v2`는 psafe 카메라 노드를 그대로 실행한다 (deploy/run.sh a|b).
의존 방향은 한쪽뿐이다: psafe_v2 -> psafe. psafe는 이 패키지를 import하지 않는다.
"""
