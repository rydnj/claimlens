"""Serving the MCP server and the agent API inside one process, each on a free local port
with real HTTP between them: the Phase 3 samples run (scripts/agent_samples.py) and the
Phase 5 evaluation harness (evals/harness.py) both run this way.
"""

from __future__ import annotations

import socket
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager

import uvicorn
from starlette.types import ASGIApp

from agent.__main__ import uvicorn_config as agent_uvicorn_config

START_TIMEOUT_S = 30.0
STOP_TIMEOUT_S = 15.0


def free_port() -> int:
    """A local TCP port that nothing listens on now."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port: int = probe.getsockname()[1]
        return port


@contextmanager
def serving(config: uvicorn.Config, name: str) -> Iterator[None]:
    """Runs a uvicorn server in a background thread until the block ends."""
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, name=name, daemon=True)
    thread.start()
    deadline = time.monotonic() + START_TIMEOUT_S
    while not server.started:
        if not thread.is_alive() or time.monotonic() > deadline:
            raise RuntimeError(f"the {name} did not start")
        time.sleep(0.05)
    try:
        yield
    finally:
        server.should_exit = True
        thread.join(timeout=STOP_TIMEOUT_S)


def agent_config(app: ASGIApp, port: int) -> uvicorn.Config:
    """The agent API as `python -m agent` serves it, on a free port."""
    return agent_uvicorn_config(app, host="127.0.0.1", port=port, log_level="warning")
