"""개발·측정 도구 (docs/ARCHITECTURE.md §6.1). Pi에 배포하는 실행 경로는 이 패키지를 import하지 않는다.

    fake_hub.py   PC 화면 시험용 가짜 판정 Pi(C): 숫자 키 -> 실제 출력 FSM·상태 서버 -> web/screen
    fake_nodes.py 판정 규칙 시험: 숫자 키 -> 가짜 노드 A·B 보고 -> 실제 Aggregator -> 출력 FSM·상태 서버
    fake_states.py Pi C 대용 시험 서버: 숫자 키 -> 출력 상태 8종 -> Pi D (실기 종합 시험)
    sync_report.py Pi D 실행기 --timing 로그 -> 화면 대비 LED·음성 시차 표
    make_voice.py 안내 음성 wav 만들기 (TTS)
    bench_yolo.py 카메라·데이터셋 YOLO ONNX 속도·정확도 벤치마크 (DEC-003)
    voice_check.py Pi 위에서 음성 파일 검사와 스피커 재생 점검
"""
