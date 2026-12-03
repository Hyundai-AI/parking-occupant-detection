"""ExitGuard v2 확장 (docs/V2_FINAL_DESIGN.md).

카메라 노드에 "하차 장면 녹화 + 터치 순간 분석"을 더한다 (트랙 2).
의존 방향은 한쪽뿐이다: psafe_v2 -> psafe. psafe는 이 패키지를 import하지 않는다.

    recording/  움직임 감지 · RAM 버퍼 · JPEG 인코딩 (1단위), 동결 신호 · RecordingSource · 디스크 저장 (2단위)
    node.py     기존 노드에 녹화를 끼운다 (attach_recording)
    __main__    python -m psafe_v2 --config config/field/node_a.yaml
"""
"""카메라 노드용 v2 확장 기능."""
