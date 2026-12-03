"""The MCP server refuses to start without a working output filter (POLICY.md section 8,
control 6): the identifier fingerprints must be loaded, and made with the server's key,
or every identifier would pass unseen."""

from __future__ import annotations

import pytest

from mcp_server.db import StoredFingerprints
from mcp_server.policy.output_filter import key_check
from mcp_server.server import StartupError, check_fingerprints

KEY = bytes(range(32))
DIGEST = bytes(32)


def test_the_server_will_not_start_without_fingerprints() -> None:
    with pytest.raises(StartupError, match="empty"):
        check_fingerprints(StoredFingerprints(digests={}, key_check=key_check(KEY)), KEY)


@pytest.mark.parametrize("stored_check", [key_check(b"another key, 16+ bytes"), None])
def test_the_server_will_not_start_with_fingerprints_made_with_another_key(
    stored_check: bytes | None,
) -> None:
    stored = StoredFingerprints(digests={DIGEST: frozenset({"ssn"})}, key_check=stored_check)
    with pytest.raises(StartupError, match="key"):
        check_fingerprints(stored, KEY)


def test_the_server_starts_with_its_own_fingerprints() -> None:
    stored = StoredFingerprints(digests={DIGEST: frozenset({"ssn"})}, key_check=key_check(KEY))
    check_fingerprints(stored, KEY)
