import pytest

from psafe.common.messages import MAX_SEQ, Control, Report, decode, encode, encode_raw
from psafe.common.packets import State


def test_control_without_session_preserves_wire_bytes():
    ctl = Control("C", "cb", 3, None, False)
    old = b'{"v":4,"type":"control","node":"C","boot":"cb","seq":3,"confirm_id":null,"active":false,"crc":172011756}'
    assert encode(ctl) == old
    assert decode(old) == ctl


@pytest.mark.parametrize("session", [0, MAX_SEQ])
def test_control_session_round_trip(session):
    ctl = Control("C", "cb", 3, 7, session=session)
    assert ctl.to_dict()["session"] == session
    assert decode(encode(ctl)) == ctl


@pytest.mark.parametrize("active, session", [(False, 0), (True, -1), (True, MAX_SEQ + 1), (True, True), (True, 1.0)])
def test_invalid_control_session(active, session):
    with pytest.raises(ValueError):
        Control("C", "cb", 3, None, active, session)
    ctl = Control("C", "cb", 3, None, active)
    assert decode(encode_raw({**ctl.to_dict(), "session": session})) == "invalid"


def test_optional_session_does_not_relax_field_checks():
    ctl = Control("C", "cb", 3, None, session=0).to_dict()
    assert decode(encode_raw({**ctl, "extra": 1})) == "bad_fields"
    del ctl["active"]
    assert decode(encode_raw(ctl)) == "bad_fields"
    report = Report("A", "ab", 3, State.INIT, False, 0, "standby", None, None, None)
    assert decode(encode_raw({**report.to_dict(), "session": 0})) == "bad_fields"
