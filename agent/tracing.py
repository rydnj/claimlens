"""Tracing: OpenTelemetry spans for every question (docs/plans/phase-3.md, sections 3
and 5).

One trace per question: the API's root span (agent.ask), a span per graph node
(agent.node.<name>), one per model call (llm.call, with the GenAI semantic conventions'
attributes and the call's cost) and one per MCP tool call (mcp.tool, with the SQL that
ran). Spans go to a JSON lines file now (JsonLinesExporter) and to Langfuse over OTLP in
Phase 6.

What a span may hold: the question (withheld if it holds an SSN pattern), SQL, counts,
tokens, cost, codes and timings. Never a result's rows or the answer's text: POLICY.md
holds every copy of the data to the same rules, and a trace file is a copy. Spans record
an error's type, never its message, and never the exception itself.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter, SpanExportResult
from opentelemetry.trace import Span, SpanKind, Status, StatusCode, Tracer
from pydantic import BaseModel

from agent.llm.client import LlmClient, LlmRequest, LlmResult
from agent.prompts import PROMPT_VERSION
from agent.safety import contains_ssn
from agent.schemas import MetricCall
from agent.tools import CompiledMetric, QueryResult, ToolRefusal, Tools
from scripts.private_files import OWNER_DIR_MODE, restrict_to_owner

SERVICE_NAME = "claimlens-agent"
WITHHELD_QUESTION = "[withheld: the question holds an SSN pattern]"
WITHHELD_SQL = "[withheld: the SQL holds an SSN pattern]"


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
            current.set_attribute("mcp.tool.name", tool)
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


def tracer_provider(path: Path | None) -> TracerProvider:
    """A provider that batches spans to the JSON lines file at `path`, or keeps them
    nowhere when `path` is None."""
    provider = TracerProvider(resource=Resource.create({"service.name": SERVICE_NAME}))
    if path is not None:
        provider.add_span_processor(BatchSpanProcessor(JsonLinesExporter(path)))
    return provider
