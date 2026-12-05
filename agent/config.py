"""The agent's settings, read from the environment and, in development, from .env.

The token checks reuse the MCP server's own settings (mcp_server.config.ServerSettings):
the agent accepts exactly the tokens the server accepts, and forwards them. The OpenAI
key is a secret scripts/init_env.py does not write; the owner adds it to .env by hand.
Langfuse's project keys are made by init_env, and traces go to Langfuse only when its
address is set too (agent/tracing.py).
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from mcp_server.config import ENV_FILE, ROOT

DEV_DIR = ROOT / ".dev"


class AgentSettings(BaseSettings):
    """The agent API's address, its model, its spend caps and where it keeps files."""

    model_config = SettingsConfigDict(
        env_file=ENV_FILE, env_file_encoding="utf-8", extra="ignore", frozen=True
    )

    openai_api_key: SecretStr | None = None
    cl_agent_model: str = "gpt-6-luna"
    cl_agent_mcp_url: str = "http://127.0.0.1:8000/mcp"
    cl_agent_host: str = "127.0.0.1"
    cl_agent_port: int = 8100
    # How long one question may take, in seconds. Deployed, it stays below the web's and
    # CloudFront's waits (58 s and 60 s; Phase 7), so the agent's own answer arrives.
    cl_agent_timeout_s: float = Field(default=120.0, gt=0)
    # The OpenAI service tier to ask for: standard, or flex at half price where offered.
    cl_llm_tier: Literal["standard", "flex"] = "standard"
    # Spend caps in US dollars, held by the ledger that every spending process shares.
    cl_llm_budget_usd: Decimal = Decimal("9.00")
    cl_llm_daily_budget_usd: Decimal = Decimal("0.25")
    # One user's share of a day's spending, so no one user can spend the day's cap for
    # everyone (review 3). It must stay above the API's $0.02 headroom.
    cl_llm_subject_daily_budget_usd: Decimal = Decimal("0.05")
    cl_llm_ledger_path: Path = DEV_DIR / "llm_spend.jsonl"
    # What the wallet spent before this ledger, in US dollars: a ledger that does not
    # exist yet begins from it, once (the deployed agent's, Phase 7). Unset, a missing
    # ledger refuses to spend.
    cl_llm_spent_before: Decimal | None = None
    # readwrite: replay a stored response, else call and store; replay: never call;
    # off: always call.
    cl_llm_cache: Literal["readwrite", "replay", "off"] = "readwrite"
    cl_llm_cache_dir: Path = DEV_DIR / "llm_cache"
    # Empty: no trace file. The deployed agent keeps its recent traces in memory
    # only, for its trace view (agent.tracing.RecentTraces).
    cl_trace_path: Path | None = DEV_DIR / "traces" / "agent.jsonl"
    # The local Langfuse (docker-compose.yml), such as http://localhost:3000. Unset, the
    # traces go to the file alone. Its keys are the project's, made by init_env.
    cl_langfuse_host: str | None = None
    cl_langfuse_public_key: SecretStr | None = None
    cl_langfuse_secret_key: SecretStr | None = None
    cl_quota_per_minute: int = 6
    cl_quota_per_day: int = 200

    @field_validator("cl_trace_path", "cl_llm_spent_before", mode="before")
    @classmethod
    def _empty_means_unset(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value
