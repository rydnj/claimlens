"""How the server connects to the database (POLICY.md section 6).

A query's own time limit is enforced by the database, so it cannot help when the
database, or the network to it, stops answering. The connection itself must then give
up: TCP keepalives notice a peer that has gone silent, and a user timeout bounds data
the peer never acknowledges, so no worker waits on a dead connection for hours.
"""

from __future__ import annotations

from mcp_server import db
from mcp_server.config import DatabaseSettings
from mcp_server.policy.roles import DbRole

SILENT_PEER_LIMIT_S = 120  # how long a dead connection may hold a worker, at most


def test_a_connection_gives_up_on_a_database_that_stops_answering() -> None:
    settings = DatabaseSettings(_env_file=None, cl_analyst_password="not-a-real-password")
    options = db._connect_kwargs(DbRole.ANALYST, settings)
    assert options["keepalives"] == 1
    noticed_after = (
        options["keepalives_idle"] + options["keepalives_interval"] * options["keepalives_count"]
    )
    assert noticed_after <= SILENT_PEER_LIMIT_S
    assert 0 < options["tcp_user_timeout"] <= SILENT_PEER_LIMIT_S * 1000  # milliseconds
