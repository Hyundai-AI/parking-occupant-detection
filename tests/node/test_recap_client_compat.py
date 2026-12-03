"""핵심 코드(Control.session) 반영 전에도 psafe_v2 클라이언트가 안전하게 동작하는지 확인한다."""

import pytest

from psafe.common.clock import FakeClock
from psafe.common.messages import Control, encode
from psafe.common.transport import LoopbackNetwork
from psafe.node.link import NodeLink
from psafe_v2.recap_client import RecapUploader, hub_session


def _link():
    clock = FakeClock()
    net = LoopbackNetwork(clock)
    hub = net.endpoint(("c", 5005))
    node_addr = ("a", 5006)
    link = NodeLink("A", net.endpoint(node_addr), hub.address, clock, hub_node="Hub", timeout_s=0.5)
    hub.open()
    link.open()
    return clock, link, hub, node_addr


def test_hub_session_is_none_for_control_without_session():
    clock, link, hub, node_addr = _link()
    hub.send(encode(Control("Hub", "cb", 1, None, True)), node_addr)
    assert link.poll(0)
    assert link.hub_alive(clock.now())
    assert hub_session(link, clock.now()) is None


def test_submit_rejects_bad_count():
    _, link, _, _ = _link()
    up = RecapUploader(link, "http://c:8080/api/recap")
    with pytest.raises(ValueError):
        up.submit(("cb", 0), 100, [])
