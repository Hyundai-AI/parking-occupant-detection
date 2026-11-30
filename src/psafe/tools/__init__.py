"""개발·측정 도구 (docs/ARCHITECTURE.md §7.1). Pi에 배포하는 실행 경로는 이 패키지를 import하지 않는다.

    fake_hub.py   PC 화면 시험용 가짜 판정 Pi(C): 숫자 키 -> 실제 출력 FSM·상태 서버 -> web/screen
    fake_nodes.py 판정 규칙 시험: 숫자 키 -> 가짜 노드 A·B 보고 -> 실제 Aggregator -> 출력 FSM·상태 서버
    make_voice.py 안내 음성 wav 만들기 (TTS)
"""
