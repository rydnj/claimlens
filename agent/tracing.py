"""Tracing: OpenTelemetry spans for every question (docs/plans/phase-3.md, sections 3
and 5).

One trace per question: the API's root span (agent.ask), a span per graph node
(agent.node.<name>), one per model call (llm.call, with the GenAI semantic conventions'
attributes and the call's cost) and one per MCP tool call (mcp.tool, with the SQL that
ran). Spans go to a JSON lines file (JsonLinesExporter) and, when it is set up, to the
local Langfuse over OTLP (Phase 6): to this machine only, since a trace is a copy of the
data. The attributes Langfuse reads are set beside the project's own: the question's
user and tags on every span, model calls as generations, tool calls as tools.

What a span may hold: the question (withheld if it holds an SSN pattern), SQL, counts,
tokens, cost, codes and timings. Never a result's rows or the answer's text: POLICY.md
holds every copy of the data to the same rules, and a trace file is a copy. Spans record
an error's type, never its message, and never the exception itself.
"""

from __future__ import annotations

import base64
import json
import re
import threading
from collections import OrderedDict
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from opentelemetry.context import Context
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, SpanProcessor, TracerProvider
from opentelemetry.sdk.trace import Span as SdkSpan
from opentelemetry.sdk.trace.export import (
    BatchSpanProcessor,
    SimpleSpanProcessor,
    SpanExporter,
    SpanExportResult,
)
from opentelemetry.trace import Span, SpanKind, Status, StatusCode, Tracer
from opentelemetry.util.types import AttributeValue
from pydantic import BaseModel, SecretStr

from agent.config import AgentSettings
from agent.llm.client import LlmClient, LlmRequest, LlmResult
from agent.prompts import PROMPT_VERSION
from agent.safety import contains_ssn
from agent.schemas import MetricCall
from agent.tools import CompiledMetric, QueryResult, ToolRefusal, Tools
from scripts.private_files import OWNER_DIR_MODE, restrict_to_owner

SERVICE_NAME = "claimlens-agent"
# This machine only: by loopback, or by Compose's name for its own Langfuse service,
# which resolves on Compose's network alone (docker-compose.yml; Phase 7).
LANGFUSE_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "langfuse-web"})
LANGFUSE_OTLP_PATH = "/api/public/otel/v1/traces"
# Langfuse v4 makes ingested spans queryable at once only when asked for version 4.
LANGFUSE_INGESTION_VERSION = "4"
WITHHELD_QUESTION = "[withheld: the question holds an SSN pattern]"
WITHHELD_SQL = "[withheld: the SQL holds an SSN pattern]"
ROOT_SPAN = "agent.ask"
TRACE_ID = re.compile(r"[0-9a-f]{32}")
RECENT_TRACES = 200  # questions whose spans the API keeps for its trace view


def question_for_trace(question: str) -> str:
    """The question as a span may hold it: as asked, unless it holds an SSN pattern."""
    return WITHHELD_QUESTION if contains_ssn(question) else question


def sql_for_trace(sql: str) -> str:
    """SQL as a span may hold it: as written, unless it holds an SSN pattern, which the
    planner copies from a question the trace withheld (review 3)."""
    return WITHHELD_SQL if contains_ssn(sql) else sql


@contextmanager
def span(tracer: Tracer, name: str, kind: SpanKind = SpanKind.INTERNAL) -> Iterator[Span]:
    """A span that records an error's type only: never its message or traceback."""
    with tracer.start_as_current_span(
        name, kind=kind, record_exception=False, set_status_on_exception=False
    ) as current:
        try:
            yield current
        except Exception as error:
            current.set_status(Status(StatusCode.ERROR, type(error).__name__))
            current.set_attribute("error.type", type(error).__name__)
            raise


# -- Langfuse ---------------------------------------------------------------------------


@dataclass(frozen=True)
class LangfuseExport:
    """Where traces go besides the file: the local Langfuse's OTLP endpoint, and the
    project keys it takes them with. Any host but this machine is refused."""

    host: str
    public_key: str
    secret_key: SecretStr = field(repr=False)

    def __post_init__(self) -> None:
        url = urlsplit(self.host)
        if url.scheme not in ("http", "https") or url.hostname not in LANGFUSE_HOSTS:
            raise ValueError(
                "traces go only to a Langfuse on this machine (localhost, 127.0.0.1, ::1 "
                f"or Compose's langfuse-web), not to {self.host!r}: a trace is a copy of "
                "the data (POLICY.md)"
            )

    @property
    def endpoint(self) -> str:
        return self.host.rstrip("/") + LANGFUSE_OTLP_PATH

    def headers(self) -> dict[str, str]:
        """Basic auth with the project's keys, and the ingestion version."""
        pair = f"{self.public_key}:{self.secret_key.get_secret_value()}"
        return {
            "Authorization": "Basic " + base64.b64encode(pair.encode()).decode(),
            "x-langfuse-ingestion-version": LANGFUSE_INGESTION_VERSION,
        }


def langfuse_export(settings: AgentSettings) -> LangfuseExport | None:
    """Langfuse's export from the settings: None while its address is unset; with the
    address, both keys are needed."""
    if not settings.cl_langfuse_host:
        return None
    if settings.cl_langfuse_public_key is None or settings.cl_langfuse_secret_key is None:
        raise ValueError(
            "CL_LANGFUSE_HOST is set but CL_LANGFUSE_PUBLIC_KEY or CL_LANGFUSE_SECRET_KEY "
            "is not: run uv run python -m scripts.init_env"
        )
    return LangfuseExport(
        host=settings.cl_langfuse_host,
        public_key=settings.cl_langfuse_public_key.get_secret_value(),
        secret_key=settings.cl_langfuse_secret_key,
    )


_TRACE_ATTRIBUTES: ContextVar[Mapping[str, AttributeValue] | None] = ContextVar(
    "claimlens_trace_attributes", default=None
)


@contextmanager
def trace_attributes(attributes: Mapping[str, AttributeValue]) -> Iterator[None]:
    """While inside, every span that starts carries `attributes` (TraceAttributes)."""
    token = _TRACE_ATTRIBUTES.set(dict(attributes))
    try:
        yield
    finally:
        _TRACE_ATTRIBUTES.reset(token)


class TraceAttributes(SpanProcessor):
    """Copies the question's trace-level attributes, its user and tags, onto every span
    as it starts: Langfuse filters each span on its own attributes."""

    def on_start(self, span: SdkSpan, parent_context: Context | None = None) -> None:
        attributes = _TRACE_ATTRIBUTES.get()
        if attributes:
            span.set_attributes(attributes)

    def on_end(self, span: ReadableSpan) -> None:
        return None

    def shutdown(self) -> None:
        return None

    def force_flush(self, timeout_millis: int = 30_000) -> bool:
        return True


def usage_details(input_tokens: int, cached: int, output_tokens: int, reasoning: int) -> str:
    """A model call's tokens as Langfuse reads them."""
    return json.dumps(
        {
            "input": input_tokens,
            "input_cached_tokens": cached,
            "output": output_tokens,
            "output_reasoning_tokens": reasoning,
        }
    )


# -- the wrappers -----------------------------------------------------------------------


class TracedLlm:
    """An LlmClient whose every call is an llm.call span with its tokens and cost."""

    def __init__(self, inner: LlmClient, tracer: Tracer) -> None:
        self._inner = inner
        self._tracer = tracer

    async def structured[T: BaseModel](self, request: LlmRequest, schema: type[T]) -> LlmResult[T]:
        with span(self._tracer, "llm.call", SpanKind.CLIENT) as current:
            current.set_attributes(
                {
                    "gen_ai.operation.name": "chat",
                    "gen_ai.provider.name": "openai",
                    "gen_ai.request.model": request.model,
                    "gen_ai.request.max_tokens": request.max_output_tokens,
                    "langfuse.observation.type": "generation",
                    "langfuse.observation.model.name": request.model,
                    "claimlens.llm.purpose": request.purpose,
                    "claimlens.llm.effort": request.effort or "default",
                    "claimlens.prompt.version": PROMPT_VERSION,
                }
            )
            result = await self._inner.structured(request, schema)
            usage = result.usage
            current.set_attributes(
                {
                    "gen_ai.response.model": result.model,
                    "gen_ai.usage.input_tokens": usage.input_tokens,
                    "gen_ai.usage.output_tokens": usage.output_tokens,
                    "claimlens.llm.cached_tokens": usage.cached_tokens,
                    "claimlens.llm.reasoning_tokens": usage.reasoning_tokens,
                    "claimlens.llm.cost_usd": float(result.cost_usd),
                    "claimlens.llm.latency_s": result.latency_s,
                    "claimlens.llm.replayed": result.replayed,
                    "gen_ai.usage.cost": float(result.cost_usd),
                    "langfuse.observation.usage_details": usage_details(
                        usage.input_tokens,
                        usage.cached_tokens,
                        usage.output_tokens,
                        usage.reasoning_tokens,
                    ),
                }
            )
            return result


class TracedTools:
    """Tools whose every call is an mcp.tool span: the SQL and counts, never rows."""

    def __init__(self, inner: Tools, tracer: Tracer) -> None:
        self._inner = inner
        self._tracer = tracer

    @contextmanager
    def _span(self, tool: str) -> Iterator[Span]:
        with span(self._tracer, "mcp.tool", SpanKind.CLIENT) as current:
            current.set_attributes({"mcp.tool.name": tool, "langfuse.observation.type": "tool"})
            try:
                yield current
            except ToolRefusal as refusal:
                current.set_attribute("claimlens.refusal", refusal.code)
                raise

    async def describe_schema(self) -> dict[str, Any]:
        with self._span("describe_schema"):
            return await self._inner.describe_schema()

    async def metric_catalog(self) -> dict[str, Any]:
        with self._span("get_metric"):
            return await self._inner.metric_catalog()

    async def compile_metric(self, call: MetricCall) -> CompiledMetric:
        with self._span("get_metric") as current:
            current.set_attribute("claimlens.metric.name", call.name)
            return await self._inner.compile_metric(call)

    async def run_sql(self, sql: str, purpose: str | None) -> QueryResult:
        with self._span("run_readonly_sql") as current:
            current.set_attributes(
                {"db.system.name": "postgresql", "db.query.text": sql_for_trace(sql)}
            )
            result = await self._inner.run_sql(sql, purpose)
            current.set_attributes(
                {
                    "claimlens.sql.executed": sql_for_trace(result.executed_sql),
                    "claimlens.rows": result.row_count,
                    "claimlens.truncated": result.truncated,
                    "claimlens.suppressed_cells": result.suppressed_cells,
                    "claimlens.audit_id": result.audit_id,
                }
            )
            return result

    async def check_answer(self, text: str) -> None:
        # The length only: the text is what the server is about to judge.
        with self._span("check_answer") as current:
            current.set_attribute("claimlens.answer.chars", len(text))
            await self._inner.check_answer(text)


def trace_id_of(current: Span) -> str:
    """The span's trace id as 32 hex digits."""
    return format(current.get_span_context().trace_id, "032x")


class JsonLinesExporter(SpanExporter):
    """Writes each finished span as one JSON line, in a folder only the owner can open:
    traces hold questions and SQL."""

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(mode=OWNER_DIR_MODE, parents=True, exist_ok=True)
        restrict_to_owner(path.parent)
        self._path = path
        self._lock = threading.Lock()

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        lines = [json.dumps(_span_record(item), separators=(",", ":")) for item in spans]
        try:
            with self._lock, self._path.open("a", encoding="utf-8", newline="\n") as out:
                out.writelines(line + "\n" for line in lines)
        except OSError:
            return SpanExportResult.FAILURE
        return SpanExportResult.SUCCESS

    def shutdown(self) -> None:
        return None


def _span_record(item: ReadableSpan) -> dict[str, Any]:
    context = item.context
    parent = item.parent
    return {
        "trace_id": format(context.trace_id, "032x") if context else None,
        "span_id": format(context.span_id, "016x") if context else None,
        "parent_id": format(parent.span_id, "016x") if parent else None,
        "name": item.name,
        "start_ns": item.start_time,
        "end_ns": item.end_time,
        "status": item.status.status_code.name,
        "attributes": dict(item.attributes or {}),
    }


def span_kind(name: str) -> str:
    """What a span stands for in the trace view: a graph node, a model call, a tool
    call, or other (the question's root)."""
    if name.startswith("agent.node."):
        return "graph"
    if name == "llm.call":
        return "model"
    if name == "mcp.tool":
        return "tool"
    return "other"


class RecentTraces(SpanExporter):
    """The latest questions' spans, in memory, for the API's trace view
    (`GET /v1/traces/{trace_id}`; Phase 7). A trace is shown once its root span has
    ended, and only to the subject the root names: a question's trace is its asker's.
    Its spans hold what any span may hold (this module's docstring) and are written
    nowhere; past `capacity` questions, the oldest is dropped."""

    def __init__(self, capacity: int = RECENT_TRACES) -> None:
        self.capacity = capacity
        self._traces: OrderedDict[str, list[dict[str, Any]]] = OrderedDict()
        self._lock = threading.Lock()

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        with self._lock:
            for item in spans:
                record = _span_record(item)
                trace_id = record["trace_id"]
                if trace_id is None:
                    continue
                if trace_id not in self._traces:
                    self._traces[trace_id] = []
                    while len(self._traces) > self.capacity:
                        self._traces.popitem(last=False)
                self._traces[trace_id].append(record)
        return SpanExportResult.SUCCESS

    def shutdown(self) -> None:
        with self._lock:
            self._traces.clear()

    def trace(self, trace_id: str, subject: str) -> list[dict[str, Any]] | None:
        """The trace's spans for the view, if its question was `subject`'s and is done."""
        with self._lock:
            records = list(self._traces.get(trace_id, ()))
        roots = [one for one in records if one["parent_id"] is None and one["name"] == ROOT_SPAN]
        if len(roots) != 1 or roots[0]["attributes"].get("claimlens.subject") != subject:
            return None
        return [_shown(one) for one in records]


def _shown(record: Mapping[str, Any]) -> dict[str, Any]:
    start_ns, end_ns = record["start_ns"] or 0, record["end_ns"] or 0
    return {
        "span_id": record["span_id"],
        "parent_id": record["parent_id"],
        "name": record["name"],
        "kind": span_kind(record["name"]),
        "start": datetime.fromtimestamp(start_ns / 1e9, tz=UTC).isoformat(),
        "duration_ms": round(max(end_ns - start_ns, 0) / 1e6, 3),
        "attributes": {key: _shown_value(value) for key, value in record["attributes"].items()},
    }


def _shown_value(value: object) -> str | int | float | bool:
    if isinstance(value, str | int | float | bool):
        return value
    if isinstance(value, Sequence):
        return ", ".join(str(item) for item in value)
    return str(value)


def exporters(path: Path | None, langfuse: LangfuseExport | None) -> list[SpanExporter]:
    """Where spans go: the JSON lines file at `path`, and Langfuse when it is set up."""
    found: list[SpanExporter] = []
    if path is not None:
        found.append(JsonLinesExporter(path))
    if langfuse is not None:
        found.append(OTLPSpanExporter(endpoint=langfuse.endpoint, headers=langfuse.headers()))
    return found


def tracer_provider(
    path: Path | None,
    langfuse: LangfuseExport | None = None,
    recent: RecentTraces | None = None,
) -> TracerProvider:
    """A provider that batches spans to the JSON lines file at `path` and to Langfuse when
    it is set up, and hands each span to `recent` as it ends, so a question's trace can
    be viewed as soon as its answer is back."""
    provider = TracerProvider(resource=Resource.create({"service.name": SERVICE_NAME}))
    provider.add_span_processor(TraceAttributes())
    for exporter in exporters(path, langfuse):
        provider.add_span_processor(BatchSpanProcessor(exporter))
    if recent is not None:
        provider.add_span_processor(SimpleSpanProcessor(recent))
    return provider
