"""프로토콜 v4: Control.active (노드 휴면·기동, 터치 위저드 대기 화면)."""

import pytest

from psafe.common.messages import PROTOCOL_VERSION, Control, decode, encode, encode_raw


def test_control_active_round_trips():
    assert PROTOCOL_VERSION == 4
    for active in (True, False):
        c = Control("C", "cb", 3, None, active)
        assert decode(encode(c)) == c
    assert Control("C", "cb", 1, 7).active is True                  # 기본은 깨어 있음


def test_control_rules():
    with pytest.raises(ValueError, match="active"):
        Control("C", "cb", 1, None, 1)                                # bool만 (JSON 1 != true)
    with pytest.raises(ValueError, match="sleeping"):
        Control("C", "cb", 1, 7, False)                               # 쉬는 노드에게 검사를 요청할 수 없다


def test_v3_control_without_active_is_rejected():
    d = {"v": 3, "type": "control", "node": "C", "boot": "cb", "seq": 1, "confirm_id": None}
    assert decode(encode_raw(d)) == "bad_version"
    d["v"] = 4
    assert decode(encode_raw(d)) == "bad_fields"                      # 필드 집합이 정확히 맞아야 한다
    d["active"] = "yes"
    assert decode(encode_raw(d)) == "invalid"
