"""Pi D 실기 시차 측정: 실행기 로그에서 화면·LED·음성이 바뀐 시각을 모아 표로 만든다.

    Pi D:  DISPLAY=:0 python3 deploy/pi_d/app_kiosk.py --server http://<C IP>:8080 --timing 2>&1 | tee /tmp/d.log
           (Pi C에서 키를 눌러 상태를 바꾼 뒤 ESC로 종료)
           python3 -m psafe.tools.sync_report /tmp/d.log

읽는 줄 (모두 Pi D 한 대의 시계라 서로 비교할 수 있다):
    12:00:01.093 [screen] yellow 차량 안에 사람이 있습니다       <- 화면 DOM이 바뀐 순간 (app.js -> 실행기)
    12:00:01.120 INFO  MainThread psafe.ui.gpio_led | LED yellow (ok)   <- GPIO LED를 바꾼 순간
    12:00:01.154 INFO  MainThread psafe.ui.voice | voice: occupied      <- aplay를 시작한 순간

LED·음성 변경을 가장 가까운 화면 변경(1.5초 안)에 짝지어 차이를 보여 준다.
실제 소리가 나는 시각은 aplay 시작보다 수십 ms 늦고, 화면이 실제로 그려지는 시각은 DOM 변경보다
한 프레임쯤 늦다. 풀어지는 쪽 음성은 C의 voice_gap_s 때문에 늦을 수 있다 (fake_states는 간격 없음).
"""

import re
import sys
from dataclasses import dataclass

WINDOW_S = 1.5

_TIME = r"(\d\d):(\d\d):(\d\d)\.(\d{3})"
_SCREEN = re.compile(rf"^{_TIME} \[screen\] (\w+) (.*)$")
_LED = re.compile(rf"^{_TIME} .*psafe\.ui\.gpio_led \| LED (\w+).*\((\w+)\)")
_VOICE = re.compile(rf"^{_TIME} .*psafe\.ui\.voice \| voice: (\w+)")


@dataclass
class Event:
    t: float
    kind: str        # screen | led | voice
    value: str
    text: str = ""


def _t(m: re.Match) -> float:
    h, mi, s, ms = (int(x) for x in m.groups()[:4])
    return h * 3600 + mi * 60 + s + ms / 1000.0


def parse(lines) -> list[Event]:
    events = []
    for line in lines:
        line = line.rstrip("\n")
        if m := _SCREEN.match(line):
            events.append(Event(_t(m), "screen", m.group(5), m.group(6)))
        elif (m := _LED.match(line)) and m.group(6) != "start":     # 켜질 때의 빨강은 전환이 아님
            events.append(Event(_t(m), "led", m.group(5), m.group(6)))
        elif m := _VOICE.match(line):
            events.append(Event(_t(m), "voice", m.group(5)))
    return sorted(events, key=lambda e: e.t)


def pair(events: list[Event]) -> list[dict]:
    """LED·음성 변경을 가장 가까운 화면 변경(1.5초 안)에 붙인다. 화면보다 조금 먼저 바뀐 것도 같은 전환이다."""
    screens = [e for e in events if e.kind == "screen"]
    assigned: dict[int, list[Event]] = {i: [] for i in range(len(screens))}
    for e in events:
        if e.kind == "screen" or not screens:
            continue
        lost = e.kind == "voice" and e.value == "link_lost"
        # link_lost는 D가 스스로 내는 음성이라 "화면 연결 끊김" 화면에만 붙인다 (반대도 마찬가지)
        cands = [(abs(e.t - s.t), i) for i, s in enumerate(screens)
                 if abs(e.t - s.t) <= WINDOW_S and (e.kind != "voice" or lost == ("연결 끊김" in s.text))]
        if cands:
            assigned[min(cands)[1]].append(e)
    rows = []
    for i, s in enumerate(screens):
        near = assigned[i]
        led = next((e for e in near if e.kind == "led" and e.value == s.value), None)
        before = [e for e in events if e.kind == "led" and e.t < s.t - 0.3]
        kept = led is None and bool(before) and before[-1].value == s.value     # LED가 이미 같은 색
        voice = next((e for e in near if e.kind == "voice"), None)
        rows.append({"screen": s, "led": led, "led_kept": kept, "voice": voice})
    return rows


def _clock(t: float) -> str:
    h, rem = divmod(t, 3600)
    m, s = divmod(rem, 60)
    return f"{int(h):02d}:{int(m):02d}:{s:06.3f}"


def report(rows: list[dict]) -> str:
    out = [f"{'화면 (색 / 제목)':34s} {'화면 시각':13s} {'LED':>9s} {'음성':>22s}",
           "-" * 82]
    led_d, voice_d = [], []
    for r in rows:
        s = r["screen"]
        led = ("유지" if r.get("led_kept") else "-") if r["led"] is None else f"{(r['led'].t - s.t) * 1000:+.0f}ms"
        voice = "-" if r["voice"] is None else f"{r['voice'].value} {(r['voice'].t - s.t) * 1000:+.0f}ms"
        if r["led"]:
            led_d.append(abs(r["led"].t - s.t))
        if r["voice"]:
            voice_d.append(abs(r["voice"].t - s.t))
        out.append(f"{(s.value + ' ' + s.text)[:34]:34s} {_clock(s.t):13s} {led:>9s} {voice:>22s}")
    out.append("-" * 82)
    if led_d:
        out.append(f"LED   차이: 최대 {max(led_d) * 1000:.0f} ms, 평균 {sum(led_d) / len(led_d) * 1000:.0f} ms ({len(led_d)}회)")
    if voice_d:
        out.append(f"음성  차이: 최대 {max(voice_d) * 1000:.0f} ms, 평균 {sum(voice_d) / len(voice_d) * 1000:.0f} ms ({len(voice_d)}회)")
    out.append("(+ = 화면보다 늦음, - = 화면보다 빠름. LED '유지' = 이미 같은 색. 음성 '-' = 그 상태에 음성 없음)")
    return "\n".join(out)


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    with open(sys.argv[1], encoding="utf-8", errors="replace") as f:
        rows = pair(parse(f))
    if not rows:
        print("[screen] 줄이 없습니다. 실행기를 --timing으로 실행했는지 확인하세요.")
        return 1
    print(report(rows))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
