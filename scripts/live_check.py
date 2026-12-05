"""Check the deployed site from outside (docs/plans/phase-7.md, section 8; docs/DEPLOY.md,
step 7), and record the result in results/deploy/live_check.json.

It asks the site as any visitor would, with no login, no token and no AWS call:

- plain HTTP is redirected to HTTPS, and HTTPS answers with a certificate this machine
  trusts;
- a page carries the content security policy with a fresh nonce on every response and
  `frame-ancestors 'none'`, and no inline script or eval, with HSTS for a year or more,
  nosniff and no referrer;
- the health check answers;
- a question, or a trace, without a login gets 401 and no answer;
- the agent's and the MCP server's own paths are not served.

    uv run python -m scripts.live_check https://d111111abcdef8.cloudfront.net
"""

from __future__ import annotations

import argparse
import http.client
import json
import re
import ssl
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
RECORD = ROOT / "results" / "deploy" / "live_check.json"
TIMEOUT_S = 20
MAX_BODY_BYTES = 64 * 1024
MIN_HSTS_S = 31_536_000
QUESTION = {"question": "How many claims were there in 2025?"}
NO_TRACE = "0" * 32
INTERNAL_PATHS = ("/v1/ask", f"/v1/traces/{NO_TRACE}", "/mcp", "/healthz", "/readyz")
NONCE = re.compile(r"'nonce-([A-Za-z0-9+/=_-]+)'")


@dataclass(frozen=True)
class Answer:
    status: int
    headers: dict[str, str]  # names in lower case
    body: bytes


def fetch(
    method: str, url: str, body: bytes | None = None, headers: dict[str, str] | None = None
) -> Answer:
    """One request, redirects not followed, certificates checked against this machine's
    trusted ones."""
    parts = urlsplit(url)
    connection: http.client.HTTPConnection
    if parts.scheme == "https":
        connection = http.client.HTTPSConnection(
            parts.netloc, timeout=TIMEOUT_S, context=ssl.create_default_context()
        )
    else:
        connection = http.client.HTTPConnection(parts.netloc, timeout=TIMEOUT_S)
    try:
        connection.request(
            method,
            parts.path or "/",
            body=body,
            headers={"User-Agent": "claimlens-live-check", **(headers or {})},
        )
        response = connection.getresponse()
        return Answer(
            response.status,
            {name.lower(): value for name, value in response.getheaders()},
            response.read(MAX_BODY_BYTES),
        )
    finally:
        connection.close()


def origin_of(url: str) -> str:
    """The site's https origin, refusing anything with a path, query or another scheme."""
    parts = urlsplit(url.strip())
    if parts.scheme != "https" or not parts.hostname or parts.path not in ("", "/"):
        raise ValueError(f"give the site's https origin, such as https://example.net, not {url!r}")
    if parts.query or parts.fragment or parts.username or parts.password:
        raise ValueError(f"give the site's https origin alone, not {url!r}")
    return f"https://{parts.netloc}"


def _http_redirects_to_https(site: str) -> str:
    host = urlsplit(site).netloc
    answer = fetch("GET", f"http://{host}/")
    location = answer.headers.get("location", "")
    if answer.status not in (301, 302, 307, 308) or not location.startswith(f"https://{host}/"):
        raise CheckError(f"plain HTTP got {answer.status}, location {location or 'none'}")
    return f"{answer.status} to HTTPS"


def _security_headers(site: str) -> str:
    first, second = fetch("GET", f"{site}/"), fetch("GET", f"{site}/")
    if first.status >= 400:  # noqa: PLR2004 - an HTTP error status
        raise CheckError(f"the home page got {first.status}")
    policy = first.headers.get("content-security-policy", "")
    directives: dict[str, str] = {}
    for part in policy.split(";"):
        name, _, value = part.strip().partition(" ")
        if name:
            directives[name] = value.strip()
    nonces = [
        NONCE.search(page.headers.get("content-security-policy", "")) for page in (first, second)
    ]
    problems = []
    if not policy:
        problems.append("no content security policy")
    if "'nonce-" not in directives.get("script-src", ""):
        problems.append("no nonce in script-src")
    if any("unsafe" in value for value in directives.values()):
        problems.append("an unsafe- source")
    if directives.get("frame-ancestors") != "'none'" or directives.get("default-src") != "'self'":
        problems.append("frame-ancestors or default-src")
    if None in nonces or nonces[0][1] == nonces[1][1]:  # type: ignore[index]
        problems.append("the nonce is not fresh per response")
    hsts = re.search(r"max-age=(\d+)", first.headers.get("strict-transport-security", ""))
    if hsts is None or int(hsts[1]) < MIN_HSTS_S:
        problems.append("HSTS missing or under a year")
    if first.headers.get("x-content-type-options", "").lower() != "nosniff":
        problems.append("no nosniff")
    if first.headers.get("referrer-policy", "").lower() != "no-referrer":
        problems.append("a referrer is sent")
    if problems:
        raise CheckError("; ".join(problems))
    return "CSP with a fresh nonce, HSTS, nosniff, no referrer"


def _health(site: str) -> str:
    answer = fetch("GET", f"{site}/api/healthz")
    if answer.status != 200:  # noqa: PLR2004 - HTTP OK
        raise CheckError(f"the health check got {answer.status}")
    return "200"


def _ask_needs_a_login(site: str) -> str:
    answer = fetch(
        "POST",
        f"{site}/api/ask",
        body=json.dumps(QUESTION).encode(),
        headers={"Content-Type": "application/json"},
    )
    if answer.status != 401 or b'"answer"' in answer.body:  # noqa: PLR2004 - Unauthorized
        raise CheckError(f"a question without a login got {answer.status}")
    return "401, no answer"


def _trace_needs_a_login(site: str) -> str:
    answer = fetch("GET", f"{site}/api/traces/{NO_TRACE}")
    if answer.status != 401:  # noqa: PLR2004 - Unauthorized
        raise CheckError(f"a trace without a login got {answer.status}")
    return "401"


def _internal_paths_not_served(site: str) -> str:
    served = {path: fetch("GET", f"{site}{path}").status for path in INTERNAL_PATHS}
    wrong = {path: status for path, status in served.items() if status != 404}  # noqa: PLR2004
    if wrong:
        raise CheckError(f"served: {wrong}")
    return f"404 for {', '.join(INTERNAL_PATHS)}"


class CheckError(Exception):
    """A check's answer was not the deployed stack's."""


CHECKS: dict[str, Callable[[str], str]] = {
    "http_redirects_to_https": _http_redirects_to_https,
    "security_headers": _security_headers,
    "health": _health,
    "ask_needs_a_login": _ask_needs_a_login,
    "trace_needs_a_login": _trace_needs_a_login,
    "internal_paths_not_served": _internal_paths_not_served,
}


def check(site: str) -> dict[str, Any]:
    results: dict[str, dict[str, Any]] = {}
    for name, run in CHECKS.items():
        try:
            results[name] = {"ok": True, "detail": run(site)}
        except CheckError as failed:
            results[name] = {"ok": False, "detail": str(failed)}
        except (OSError, http.client.HTTPException) as error:
            results[name] = {"ok": False, "detail": f"no answer: {type(error).__name__}"}
    return {
        "checked_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "host": urlsplit(site).netloc,
        "checks": results,
        "ok": all(found["ok"] for found in results.values()),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m scripts.live_check", description=__doc__)
    parser.add_argument(
        "url", help="the site's https origin: terraform -chdir=infra output -raw app_url"
    )
    args = parser.parse_args(argv)
    try:
        site = origin_of(args.url)
    except ValueError as error:
        print(f"live_check: {error}", file=sys.stderr)
        return 2
    record = check(site)
    RECORD.parent.mkdir(parents=True, exist_ok=True)
    RECORD.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8", newline="\n")
    for name, found in record["checks"].items():
        print(f"{'ok  ' if found['ok'] else 'FAIL'} {name}: {found['detail']}")
    print(f"written to {RECORD.relative_to(ROOT).as_posix()}")
    return 0 if record["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
