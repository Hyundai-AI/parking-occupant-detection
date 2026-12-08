import json
from dataclasses import replace

import pytest

from psafe.ui.contract import (
    ContractError, Display, RecapMsg, Signal, StateMessage, Voice, WizardMsg, from_json, to_json,
)


def _message(recap=None):
    return StateMessage(
        1, "2026-12-03T00:00:00+09:00", "WARNING", Display("WARNING", "yellow", "하차", "확인"),
        Voice(None, 0), Signal("yellow", False), "CHECKING", "q1", wizard=WizardMsg("WARNING", 1, 0, 3, "q1", recap=recap),
    )


def test_no_recap_preserves_existing_json():
    old = ('{"v":1,"seq":1,"sent_at":"2026-12-03T00:00:00+09:00","state":"WARNING",'
           '"display":{"level":"WARNING","color":"yellow","title":"하차","message":"확인","action":null},'
           '"voice":{"name":null,"seq":0},"signal":{"light":"yellow","permit":false},'
           '"verdict":{"kind":"CHECKING","reason":"q1"},"nodes":[],"estimate":{"interior":null,"exterior":null},'
           '"wizard":{"step":"WARNING","token":1,"failures":0,"max_retries":3,"reason":"q1","actions":[],'
           '"occupied_nodes":[],"unknown_nodes":[],"evidence":[]}}')
    # recap이 없으면 recap 키를 내지 않는다. exit_count·exit_gap(null)만 붙는다. 예전 JSON은 그대로 읽힌다
    assert to_json(_message()) == old[:-2] + ',"exit_count":null,"exit_gap":null}}'
    assert from_json(old) == _message()


@pytest.mark.parametrize("count", [None, 0, 99])
def test_recap_round_trip(count):
    url = "/api/recap/cb/0/A/0"
    message = _message(RecapMsg(count, (url,)))
    text = to_json(message)
    assert json.loads(text)["wizard"]["recap"] == {"count": count, "photos": [url]}
    assert from_json(text) == message


@pytest.mark.parametrize("payload", [
    {"count": 1, "photos": ["/api/evidence/0/A/0"]},
    {"count": 1, "photos": ["https://example.com/api/recap/cb/0/A/0"]},
    {"count": 1, "photos": [1]}, {"count": True, "photos": []}, {"count": 100, "photos": []},
])
def test_invalid_recap_is_rejected(payload):
    text = json.loads(to_json(_message()))
    text["wizard"]["recap"] = payload
    with pytest.raises(ContractError):
        from_json(json.dumps(text))


def test_outgoing_recap_checks_photo_prefix():
    message = _message()
    with pytest.raises(ContractError, match="wizard.recap.photos"):
        replace(message, wizard=replace(message.wizard, recap=RecapMsg(1, ("/photo",))))
