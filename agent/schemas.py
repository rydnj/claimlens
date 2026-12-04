"""What each model call must return, as Structured Outputs schemas.

OpenAI's strict mode requires every field and forbids free-form objects, so optional
values are `X | None` and the metric filters are a list rather than a mapping. String
lengths are not constrained here, because strict mode does not accept `maxLength`; the
graph bounds what it uses instead.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class _Output(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Route(_Output):
    """The classifier's decision on a question."""

    route: Literal["answer", "clarify", "decline"] = Field(
        description="answer: the tables can answer it. clarify: one missing choice blocks "
        "it. decline: the data cannot answer it, or it asks for what the role may not see."
    )
    difficulty: Literal["easy", "hard"] = Field(
        description="hard: it needs several joins, window functions or several steps."
    )
    reason: str = Field(description="One short sentence on why.")
    clarifying_question: str | None = Field(
        description="With route clarify: the one question to ask the user. Otherwise null."
    )
    decline_message: str | None = Field(
        description="With route decline: one or two sentences for the user saying what the "
        "data cannot answer. Otherwise null."
    )


class MetricFilter(_Output):
    dimension: str = Field(description="A dimension the metric lists.")
    values: list[str] = Field(description="The values of that dimension to keep.")


class MetricCall(_Output):
    """A request to compile one defined metric (the get_metric tool)."""

    name: str = Field(description="The metric's name, from the catalog.")
    group_by: list[str] = Field(description="Dimensions to group by; empty for a total.")
    filters: list[MetricFilter] = Field(description="Filters on dimensions; empty for none.")
    time_grain: Literal["month", "quarter", "year"] | None = Field(
        description="Break the metric down by month, quarter or year, or null."
    )
    start: str | None = Field(description="First month as YYYY-MM-01, or null.")
    end: str | None = Field(description="The month after the last as YYYY-MM-01, or null.")


class Plan(_Output):
    """The planner's query: a defined metric, or one SELECT."""

    approach: Literal["metric", "sql"] = Field(
        description="metric when a defined metric answers the question, else sql."
    )
    metric: MetricCall | None = Field(description="With approach metric: the call. Else null.")
    sql: str | None = Field(description="With approach sql: one PostgreSQL SELECT. Else null.")
    purpose: str = Field(description="One short sentence on what the query finds.")


class Answer(_Output):
    """The final answer, written from the query result."""

    answer: str = Field(description="The answer in plain sentences, at most 120 words.")


class SqlPlan(_Output):
    """The planner's query when no metrics are offered: one SELECT."""

    sql: str = Field(description="One PostgreSQL SELECT.")
    purpose: str = Field(description="One short sentence on what the query finds.")
