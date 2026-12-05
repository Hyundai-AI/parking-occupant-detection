"""신호등 LED (Pi D GPIO 직접, sink "led"). mock 백엔드로 검사한다 (gpiozero 없이)."""

import time

import pytest

from psafe.common.clock import RealClock
from psafe.ui.client import SINKS, parse_output_config
from psafe.ui.contract import from_json
from pathlib import Path

SAMPLES = Path(__file__).resolve().parents[2] / "web" / "screen" / "samples"


def sample(name):
    return from_json((SAMPLES / f"{name}.json").read_text(encoding="utf-8"))


def lit(sink):
    return [c for c, led in sink.leds.items() if led.is_lit]


@pytest.fixture
def led():
    s = SINKS.create("led", {"clock": RealClock()}, backend="mock", permit_pin=23, watchdog_ms=300)
    s.open()
    yield s
    s.close()


def test_starts_red(led):
    assert lit(led) == ["red"] and not led.permit.is_lit


@pytest.mark.parametrize("name, color, permit", [
    ("idle", "green", True), ("checking", "yellow", False), ("occupied", "yellow", False),
    ("unknown", "red", False), ("starting", "red", False),
])
def test_follows_signal_exactly_one_color(led, name, color, permit):
    led.render(sample(name), "ok")
    assert lit(led) == [color]
    assert led.permit.is_lit == permit


def test_no_message_is_red(led):
    led.render(sample("idle"), "ok")
    led.render(None, "link_lost")
    assert lit(led) == ["red"] and not led.permit.is_lit


def test_watchdog_turns_red_when_not_refreshed(led):
    led.render(sample("idle"), "ok")
    time.sleep(0.6)                                   # 출력 프로그램이 멈춘 상황
    assert lit(led) == ["red"] and not led.permit.is_lit
    led.render(sample("idle"), "ok")                  # 다시 갱신되면 따른다
    assert lit(led) == ["green"]


def test_close_leaves_red(led):
    led.render(sample("idle"), "ok")
    led.close()
    assert lit(led) == ["red"]


@pytest.mark.parametrize("kw", [
    {"pins": {"red": 1, "yellow": 2}},
    {"pins": {"red": 1, "yellow": 1, "green": 2}},
    {"permit_pin": 17},                               # 기본 빨강 핀과 겹침
    {"backend": "rpi"},
])
def test_bad_options(kw):
    with pytest.raises(ValueError):
        SINKS.create("led", {"clock": RealClock()}, **kw)


def test_watchdog_uses_injected_clock():
    from psafe.common.clock import FakeClock
    clock = FakeClock()
    s = SINKS.create("led", {"clock": clock}, backend="mock", watchdog_ms=300)
    s.open()
    try:
        s.render(sample("idle"), "ok")
        assert lit(s) == ["green"]
        clock.advance(0.4)
        time.sleep(0.25)
        assert lit(s) == ["red"]
    finally:
        s.close()


def test_output_d_config_uses_led():
    from psafe.common.config import read_yaml
    cfg = parse_output_config(read_yaml(str(Path(__file__).resolve().parents[2] / "config" / "output_d.yaml")))
    assert [s.name for s in cfg.sinks][:1] == ["led"]


def test_standby_turns_all_lights_off_and_failsafe_still_red(led):
    led.render(sample("wizard_standby"), "ok")                      # 대기 화면: 신호등 끔
    assert lit(led) == [] and not led.permit.is_lit
    led.render(sample("wizard_analyzing"), "ok")
    assert lit(led) == ["yellow"]
    led.render(sample("wizard_q1"), "ok")                           # 사람 감지 뒤 하차 확인: 빨강
    assert lit(led) == ["red"]
    led.render(sample("wizard_standby"), "ok")
    led.render(None, "link_lost")                                   # 끈 상태에서도 연결이 끊기면 빨강
    assert lit(led) == ["red"]


def test_permit_phase_is_green_with_permit(led):
    led.render(sample("wizard_inbound_go"), "ok")       # 차량 번호 입력 뒤 입고 진행 (허가)
    assert lit(led) == ["green"] and led.permit.is_lit
