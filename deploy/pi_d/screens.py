"""키오스크를 띄울 화면 고르기 (Qt 없이 시험할 수 있게 따로 둔다).

화면이 둘(HDMI 모니터 + 7인치 터치스크린)일 때 키오스크는 터치스크린에 떠야 한다 (HDMI는 mirror.sh가 복제).
Qt가 알려 주는 화면 이름은 실행 방식에 따라 다르다: Wayland면 'DSI-1', XWayland(xcb)면 'XWAYLAND1'처럼 나온다.
그래서 이름이 맞으면 그 화면, 아니면 가장 작은 화면(터치스크린이 HDMI 모니터보다 작다)을 고른다.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ScreenInfo:
    name: str
    width: int
    height: int


def pick_screen(screens: list[ScreenInfo], want: str) -> int | None:
    """want: ''(기본 화면 그대로) | 'touch'(가장 작은 화면) | 출력 이름(예: 'DSI-1', 대소문자 무시·부분 일치).
    고를 화면 번호를 돌려준다. None이면 기본 화면을 그대로 쓴다 (화면이 하나뿐이거나 want가 비었을 때)."""
    want = (want or "").strip()
    if not want or len(screens) < 2:
        return None
    if want.lower() != "touch":
        for i, s in enumerate(screens):
            if want.lower() in s.name.lower():
                return i
    return min(range(len(screens)), key=lambda i: screens[i].width * screens[i].height)
