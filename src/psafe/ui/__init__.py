"""출력 계층 (docs/ARCHITECTURE.md §5, docs/UI_SCREEN.md).

Pi C (판정 Pi): 판정을 받아 "무엇을 보여 줄지" 정한다. VerdictOutput 구현체
    output_fsm.py    출력 FSM: 판정 -> 화면·음성·신호등 내용
    state_server.py  출력 상태 서버 (HTTP/SSE)               "state_server"
    console.py       판정 로그                                "console"

Pi D (출력 Pi): 받은 대로 출력만 한다
    client.py        실행기 (OutputApp)
    receiver.py      상태 수신 + 1초 끊김 감시
    sink_api.py      출력(sink) 인터페이스 · 등록소
    sinks.py         음성                                      voice
    gpio_led.py      신호등 LED를 Pi D GPIO로 직접              led
    voice.py         음성 재생기                               log · command · winsound

C·D 공통
    contract.py      상태 메시지 규격 v1 (만들기·해석·안전 규칙 검사)
    config.py        Pi D 설정

이 파일은 아무것도 미리 import하지 않는다. 역할마다 필요한 구현체만 등록한다:
    Pi C   register_server_outputs()   (__main__의 hub 경로)
    Pi D   psafe.ui.client를 import하면 sink가 등록된다

hub는 이 패키지를 import하지 않는다(예외: hub/runner.py wizard_voice_hold가 음성 길이를 잴 때 ui.output_fsm을 늦게 읽음). 설정 파일의 이름으로 구현체를 고른다 (ARCHITECTURE §6.2).
"""


def register_server_outputs() -> None:
    """Pi C의 VerdictOutput 구현체(console, state_server)를 등록한다."""
    from psafe.ui import console, state_server  # noqa: F401  (구현체 등록용 import)
