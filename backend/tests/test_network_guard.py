"""The suite-wide network guard (backend/conftest.py) must refuse internet access."""

import os
import socket

import pytest

import conftest

pytestmark = pytest.mark.skipif(
    os.environ.get("AGENTFORGE_ALLOW_NETWORK") == "1", reason="network guard disabled"
)


def test_outbound_connection_is_blocked_and_recorded():
    before = len(conftest._blocked_connections)
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        # 203.0.113.0/24 is TEST-NET-3: reserved, never routable.
        with pytest.raises(conftest.NetworkBlockedError):
            sock.connect(("203.0.113.1", 443))
    finally:
        sock.close()
    assert len(conftest._blocked_connections) == before + 1
    # This attempt was deliberate: don't let it fail the run.
    conftest._blocked_connections.pop()


def test_loopback_is_allowed():
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    client = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        client.connect(server.getsockname())
    finally:
        client.close()
        server.close()
