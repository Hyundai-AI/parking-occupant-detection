"""판정 규칙 시험 도구 (psafe.tools.fake_nodes): 키마다 실제 Aggregator가 판정 표 ①~⑥대로 판정하는지."""

import pytest

from psafe.common.clock import FakeClock
from psafe.tools.fake_nodes import NodeSimHub, table_row
from psafe.tools.fake_hub import KeyedStateServer


@pytest.fixture
def hub():
    srv = KeyedStateServer(FakeClock(), bind="127.0.0.1:0", static_dir="web/screen")
    h = NodeSimHub(srv)
    srv.hub = h
    return h


def run(hub, key, seconds):
    hub.on_key(key)
    rows, msg = [], None
    for _ in range(int(seconds / 0.2)):
        msg = hub.step()
        v = msg["verdict"]
        rows.append(table_row(*_kind(v)))
        hub.clock.advance(0.2)
    return rows, msg


def _kind(v):
    from psafe.common.verdict import VerdictKind
    return VerdictKind(v["kind"]), v["reason"]


def test_starts_unknown_init(hub):
    msg = hub.step()
    assert msg["verdict"]["kind"] == "UNKNOWN" and msg["display"]["color"] == "red"


@pytest.mark.parametrize("key, last_row, kind, reason, color", [
    ("2", "③", "CHECKING", "A_verifying", "yellow"),
    ("3", "①", "OCCUPIED", "person_B", "yellow"),
    ("4", "②", "UNKNOWN", "A_timeout", "red"),
    ("5", "②", "UNKNOWN", "B_fault", "red"),
    ("6", "②", "UNKNOWN", "A_init", "red"),
    ("7", "②", "UNKNOWN", "A_stale", "red"),
    ("p", "①", "OCCUPIED", "person_A", "yellow"),
])
def test_each_key_gives_table_row(hub, key, last_row, kind, reason, color):
    rows, msg = run(hub, key, 1.0)
    assert rows[-1] == last_row
    assert (msg["verdict"]["kind"], msg["verdict"]["reason"], msg["display"]["color"]) == (kind, reason, color)


def test_normal_goes_through_confirm_to_empty(hub):
    rows, msg = run(hub, "1", 2.0)
    assert "④" in rows and rows[-1] == "⑤"
    assert rows.index("④") < rows.index("⑤")
    assert msg["display"]["color"] == "green" and msg["signal"]["permit"] is True


def test_confirm_fault_is_row6(hub):
    rows, _ = run(hub, "8", 1.0)
    assert "⑥" in rows and "⑤" not in rows


def test_confirm_silence_times_out_to_row6(hub):
    rows, msg = run(hub, "9", 4.0)
    first6 = rows.index("⑥")
    assert all(r == "④" for r in rows[:first6]) and first6 * 0.2 >= 2.9      # 재확인 시간 초과 3초
    assert "⑤" not in rows
