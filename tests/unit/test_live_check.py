"""The deployed site's check from outside (scripts/live_check.py; docs/DEPLOY.md, step 7).

Each check asks the site as a visitor with no login would. These tests answer with a
fake site, the deployed one's behavior first, then one fault at a time.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

import pytest

from scripts import live_check
from scripts.live_check import Answer

HOST = "d111111abcdef8.cloudfront.net"
SITE = f"https://{HOST}"
POLICY = (
    "default-src 'self'; script-src 'self' 'nonce-{nonce}'; style-src 'self'; img-src 'self'; "
    "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
)
UNSAFE_POLICY = "default-src 'self'; script-src 'self' 'unsafe-inline'"


class FakeSite:
    """Answers as the deployed stack does; `faults` changes one answer at a time."""

    def __init__(self, **faults: Any) -> None:
        self.faults = faults
        self.asked: list[tuple[str, str, dict[str, str]]] = []
        self.nonces: Iterator[str] = iter(f"bm9uY2Ut{n:04d}" for n in range(100))

    def page_headers(self) -> dict[str, str]:
        headers = {
            "content-security-policy": POLICY.format(nonce=next(self.nonces)),
            "strict-transport-security": "max-age=31536000",
            "x-content-type-options": "nosniff",
            "referrer-policy": "no-referrer",
            "content-type": "text/html; charset=utf-8",
        }
        headers.update(self.faults.get("page_headers", {}))
        return {name: value for name, value in headers.items() if value is not None}

    def __call__(
        self,
        method: str,
        url: str,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> Answer:
        self.asked.append((method, url, headers or {}))
        answer = Answer(404, {}, b"not found")
        if url == f"http://{HOST}/":
            location = self.faults.get("redirect_to", f"{SITE}/")
            answer = Answer(301, {"location": location} if location else {}, b"")
        elif url == f"{SITE}/":
            answer = Answer(200, self.page_headers(), b"<html>ClaimLens</html>")
        elif url == f"{SITE}/api/healthz":
            answer = Answer(200, {"content-type": "application/json"}, b'{"status":"ok"}')
        elif url == f"{SITE}/api/ask":
            status, payload = self.faults.get("ask", (401, {"error": "login_required"}))
            json_type = {"content-type": "application/json"}
            answer = Answer(status, json_type, json.dumps(payload).encode())
        elif url.startswith(f"{SITE}/api/traces/"):
            answer = Answer(self.faults.get("trace_status", 401), {}, b"{}")
        elif url in self.faults.get("served", ()):
            answer = Answer(200, {}, b"{}")
        return answer


def run(site: FakeSite, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    monkeypatch.setattr(live_check, "fetch", site)
    return live_check.check(SITE)


def test_the_deployed_site_passes_every_check(monkeypatch: pytest.MonkeyPatch) -> None:
    site = FakeSite()
    record = run(site, monkeypatch)
    assert record["ok"] is True
    assert all(found["ok"] for found in record["checks"].values()), record["checks"]
    assert set(record["checks"]) == set(live_check.CHECKS)
    # As a visitor with no login: no cookie and no token is ever sent.
    for _method, _url, headers in site.asked:
        assert not {"cookie", "authorization"} & {name.lower() for name in headers}


@pytest.mark.parametrize(
    ("faults", "failed"),
    [
        ({"redirect_to": None}, "http_redirects_to_https"),
        ({"redirect_to": "http://elsewhere.example/"}, "http_redirects_to_https"),
        ({"page_headers": {"content-security-policy": None}}, "security_headers"),
        ({"page_headers": {"content-security-policy": UNSAFE_POLICY}}, "security_headers"),
        ({"page_headers": {"strict-transport-security": None}}, "security_headers"),
        ({"page_headers": {"strict-transport-security": "max-age=600"}}, "security_headers"),
        ({"page_headers": {"x-content-type-options": None}}, "security_headers"),
        ({"ask": (200, {"answer": "An answer, given without a login."})}, "ask_needs_a_login"),
        ({"ask": (500, {"error": "internal"})}, "ask_needs_a_login"),
        ({"trace_status": 200}, "trace_needs_a_login"),
        ({"served": (f"{SITE}/v1/ask",)}, "internal_paths_not_served"),
        ({"served": (f"{SITE}/mcp",)}, "internal_paths_not_served"),
    ],
)
def test_each_fault_fails_its_check(
    faults: dict[str, Any], failed: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = run(FakeSite(**faults), monkeypatch)
    assert record["ok"] is False
    assert record["checks"][failed]["ok"] is False
    assert [name for name, found in record["checks"].items() if not found["ok"]] == [failed]


def test_a_nonce_that_repeats_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    site = FakeSite()
    site.nonces = iter(["c2FtZS1ub25jZQ=="] * 10)
    record = run(site, monkeypatch)
    assert record["checks"]["security_headers"]["ok"] is False


def test_a_site_that_cannot_be_reached_fails_without_a_traceback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unreachable(*_args: Any, **_kwargs: Any) -> Answer:
        raise OSError("connection refused")

    monkeypatch.setattr(live_check, "fetch", unreachable)
    record = live_check.check(SITE)
    assert record["ok"] is False
    assert all(not found["ok"] for found in record["checks"].values())


@pytest.mark.parametrize(
    "url", [f"http://{HOST}", f"{SITE}/login", "ftp://example.com", f"{SITE}?a=1", "https://"]
)
def test_only_a_sites_https_origin_is_taken(url: str) -> None:
    with pytest.raises(ValueError, match="origin"):
        live_check.origin_of(url)
