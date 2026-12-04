"""The accuracy-versus-cost plot (docs/plans/phase-5.md section 7): an SVG of grid.json's
dev rows, made with the standard library only.

Each run is one mark at its benchmark accuracy and its mean cost per question, on a log
axis, with its Wilson 95% interval as a bar. Colour names the system, in the first three
slots of the dataviz reference palette, which pass its validator's all-pairs checks for
a scatter in light and in dark; shape names the model. Text wears the two text inks
only, each mark has a ring in the surface colour, gridlines are hairlines, and only the
best trade-off gets a direct label. Each mark's <title> is its tooltip, and the README's
table is the table view. A <style> block swaps in the dark steps under
prefers-color-scheme.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from decimal import Decimal, InvalidOperation
from typing import Any
from xml.sax.saxutils import escape

from evals.harness import MODELS
from evals.systems import SYSTEMS

WIDTH, HEIGHT = 760, 460
PLOT_LEFT, PLOT_RIGHT = 76, 560  # the plotting area, in the SVG's units
PLOT_TOP, PLOT_BOTTOM = 84, 396
LEGEND_X = 596
ROW = 22  # the legend's line height
SYSTEM_LABELS = {
    "single_shot": "Single-shot",
    "agent_no_metrics": "Agent without metrics",
    "agent": "Full agent",
}
SERIES = {system: f"series-{slot}" for slot, system in enumerate(SYSTEMS, 1)}
SHAPES = dict(zip(MODELS, ("circle", "square", "diamond"), strict=True))
LIGHT = {
    "surface": "#ffffff",
    "text-primary": "#191919",
    "text-secondary": "#666666",
    "grid": "#e7e7e7",
    "axis": "#c2c2c2",
    "series-1": "#257de0",
    "series-2": "#f47230",
    "series-3": "#00b894",
}
DARK = {
    "surface": "#191919",
    "text-primary": "#efefef",
    "text-secondary": "#9c9c9c",
    "grid": "#303030",
    "axis": "#474747",
    "series-1": "#338ced",
    "series-2": "#e76624",
    "series-3": "#00a888",
}
EN_DASH = chr(0x2013)  # between the ends of an interval
FONT = 'system-ui, -apple-system, "Segoe UI", sans-serif'


class PlotError(ValueError):
    """The rows cannot be plotted: none, an unknown system or model, a cost a log axis
    cannot show, or runs over different numbers of items."""


def _colours(ink: Mapping[str, str]) -> str:
    series = "".join(
        f".series-{n} .mark{{fill:{ink[f'series-{n}']}}}"
        f".interval.series-{n}{{stroke:{ink[f'series-{n}']}}}"
        for n in range(1, len(SERIES) + 1)
    )
    return (
        f".surface{{fill:{ink['surface']}}}"
        f".text-primary{{fill:{ink['text-primary']}}}"
        f".text-secondary{{fill:{ink['text-secondary']}}}"
        f".grid{{stroke:{ink['grid']}}}"
        f".axis{{stroke:{ink['axis']}}}"
        f".mark{{stroke:{ink['surface']}}}"
        f".key{{fill:{ink['text-secondary']};stroke:{ink['surface']}}}" + series
    )


STYLE = (
    f"svg{{font-family:{FONT}}}"
    "text{font-size:12px}"
    ".title{font-size:15px;font-weight:600}"
    ".tick{font-size:11px;font-variant-numeric:tabular-nums}"
    ".grid,.axis{stroke-width:1px}"
    ".mark,.key{stroke-width:4px;paint-order:stroke}"
    ".interval{stroke-width:1.5px;stroke-linecap:round}"
    + _colours(LIGHT)
    + f"@media (prefers-color-scheme: dark){{{_colours(DARK)}}}"
)


def _shape(model: str, kind: str = "mark") -> str:
    """The model's shape centred on the origin, of about the same area as a circle of
    radius 5 (a mark of at least 8px across)."""
    shape = SHAPES[model]
    if shape == "circle":
        return f'<circle class="{kind}" r="5"/>'
    if shape == "square":
        return f'<rect class="{kind}" x="-4.5" y="-4.5" width="9" height="9"/>'
    return f'<path class="{kind}" d="M0,-6.4 L6.4,0 L0,6.4 L-6.4,0 Z"/>'


def _cost(row: Mapping[str, Any]) -> Decimal:
    try:
        cost = Decimal(str(row["cost_per_question_usd"]))
    except InvalidOperation:
        raise PlotError(f"{row.get('id')} has no cost per question") from None
    if not cost.is_finite() or cost <= 0:
        raise PlotError(f"{row.get('id')}: a log axis cannot show a cost of {cost}")
    return cost


def _dollars(value: Decimal) -> str:
    """A cost to two significant figures, never in exponent form."""
    places = max(0, 1 - value.adjusted())
    return "$" + format(value.quantize(Decimal(1).scaleb(-places)), "f")


def _checked(rows: Sequence[Mapping[str, Any]]) -> int:
    """The number of items every row was scored on."""
    if not rows:
        raise PlotError("there are no runs to plot")
    totals = {row["benchmark_accuracy"]["total"] for row in rows}
    if len(totals) != 1:
        raise PlotError(f"the runs were scored on different numbers of items: {sorted(totals)}")
    for row in rows:
        if row["system"] not in SERIES or row["model"] not in SHAPES:
            raise PlotError(
                f"{row.get('id')}: no colour or shape for {row['system']}/{row['model']}"
            )
        accuracy = row["benchmark_accuracy"]
        if None in (accuracy["share"], accuracy["low"], accuracy["high"]):
            raise PlotError(f"{row.get('id')} has no accuracy")
        _cost(row)
    return int(next(iter(totals)))


def _x_axis(costs: Sequence[Decimal]) -> tuple[Callable[[Decimal], float], list[Decimal]]:
    """The log scale over whole decades that hold every cost, and its ticks: the decades,
    with 2 and 5 between them when the costs fit in one."""
    low = min(cost.adjusted() for cost in costs)
    high = max(cost.adjusted() for cost in costs) + 1
    width = PLOT_RIGHT - PLOT_LEFT

    def x(cost: Decimal) -> float:
        return PLOT_LEFT + (math.log10(cost) - low) / (high - low) * width

    ticks = [Decimal(1).scaleb(power) for power in range(low, high + 1)]
    if high - low == 1:
        ticks[1:1] = [Decimal(step).scaleb(low) for step in (2, 5)]
    return x, ticks


def _y_axis(rows: Sequence[Mapping[str, Any]]) -> tuple[Callable[[float], float], list[float]]:
    """The accuracy scale from the tenth below the lowest interval to 100%, and its ticks."""
    lowest = min(float(row["benchmark_accuracy"]["low"]) for row in rows)
    bottom = max(0.0, math.floor(lowest * 10 + 1e-9) / 10)
    if bottom >= 1.0:
        bottom = 0.9
    height = PLOT_BOTTOM - PLOT_TOP

    def y(share: float) -> float:
        return PLOT_TOP + (1.0 - share) / (1.0 - bottom) * height

    step = 5 if 1.0 - bottom <= 0.3 + 1e-9 else 10
    first = round(bottom * 100)
    return y, [percent / 100 for percent in range(first, 101, step)]


def _interval(
    row: Mapping[str, Any], x: Callable[[Decimal], float], y: Callable[[float], float]
) -> str:
    """The run's interval as a bar in its system's colour, drawn beneath every mark."""
    accuracy = row["benchmark_accuracy"]
    at_x = x(_cost(row))
    return (
        f'<line class="interval {SERIES[row["system"]]}" data-run="{escape(str(row.get("id")))}" '
        f'x1="{at_x:.2f}" x2="{at_x:.2f}" y1="{y(float(accuracy["low"])):.2f}" '
        f'y2="{y(float(accuracy["high"])):.2f}"/>'
    )


def _mark(
    row: Mapping[str, Any], x: Callable[[Decimal], float], y: Callable[[float], float]
) -> tuple[str, float, float]:
    system, model = row["system"], row["model"]
    accuracy = row["benchmark_accuracy"]
    share, low, high = (float(accuracy[name]) for name in ("share", "low", "high"))
    cost = _cost(row)
    at_x, at_y = x(cost), y(share)
    tip = (
        f"{SYSTEM_LABELS[system]}, {model}: {share * 100:.1f}% "
        f"({low * 100:.1f}{EN_DASH}{high * 100:.1f}%), {accuracy['hits']} of {accuracy['total']} "
        f"items; {_dollars(cost)} per question"
    )
    group = (
        f'<g class="point {SERIES[system]} shape-{SHAPES[model]}" data-system="{system}" '
        f'data-model="{model}" data-run="{escape(str(row.get("id")))}" '
        f'transform="translate({at_x:.2f},{at_y:.2f})">'
        f"<title>{escape(tip)}</title>{_shape(model)}</g>"
    )
    return group, at_x, at_y


def _legend() -> list[str]:
    parts = [f'<text class="text-secondary" x="{LEGEND_X}" y="{PLOT_TOP}">System (colour)</text>']
    for line, system in enumerate(SYSTEMS, 1):
        top = PLOT_TOP + line * ROW
        parts.append(
            f'<g class="{SERIES[system]}" transform="translate({LEGEND_X + 6},{top - 4})">'
            '<circle class="mark" r="5"/></g>'
            f'<text class="text-primary" x="{LEGEND_X + 18}" y="{top}">'
            f"{escape(SYSTEM_LABELS[system])}</text>"
        )
    start = PLOT_TOP + (len(SYSTEMS) + 2) * ROW
    parts.append(f'<text class="text-secondary" x="{LEGEND_X}" y="{start}">Model (shape)</text>')
    for line, model in enumerate(MODELS, 1):
        top = start + line * ROW
        parts.append(
            f'<g transform="translate({LEGEND_X + 6},{top - 4})">{_shape(model, "key")}</g>'
            f'<text class="text-primary" x="{LEGEND_X + 18}" y="{top}">{escape(model)}</text>'
        )
    return parts


def accuracy_vs_cost(rows: Sequence[Mapping[str, Any]], *, best: str | None = None) -> str:
    """The SVG: each row's benchmark accuracy against its cost per question; `best`, a
    row's id, gets the one direct label."""
    total = _checked(rows)
    x, x_ticks = _x_axis([_cost(row) for row in rows])
    y, y_ticks = _y_axis(rows)
    title = "Benchmark accuracy against cost per question"
    note = (
        f"{total} dev items per run. Bars are Wilson 95% intervals; cost is the mean per "
        "question at the standard tier, on a log scale."
    )
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {WIDTH} {HEIGHT}" '
        f'width="{WIDTH}" height="{HEIGHT}" role="img" aria-labelledby="plot-title plot-desc">',
        f'<title id="plot-title">{escape(title)}</title>',
        f'<desc id="plot-desc">{escape(note)}</desc>',
        f"<style>{STYLE}</style>",
        f'<rect class="surface" width="{WIDTH}" height="{HEIGHT}" rx="8"/>',
        f'<text class="text-primary title" x="{PLOT_LEFT - 52}" y="32">{escape(title)}</text>',
        f'<text class="text-secondary" x="{PLOT_LEFT - 52}" y="54">{escape(note)}</text>',
    ]
    for share in y_ticks:
        at = y(share)
        parts.append(
            f'<line class="grid" x1="{PLOT_LEFT}" x2="{PLOT_RIGHT}" y1="{at:.2f}" y2="{at:.2f}"/>'
            f'<text class="text-secondary tick" x="{PLOT_LEFT - 8}" y="{at + 4:.2f}" '
            f'text-anchor="end">{round(share * 100)}%</text>'
        )
    for cost in x_ticks:
        at = x(cost)
        parts.append(
            f'<line class="grid" x1="{at:.2f}" x2="{at:.2f}" y1="{PLOT_TOP}" y2="{PLOT_BOTTOM}"/>'
            f'<text class="text-secondary tick" x="{at:.2f}" y="{PLOT_BOTTOM + 18}" '
            f'text-anchor="middle">${format(cost, "f")}</text>'
        )
    parts.append(
        f'<line class="axis" x1="{PLOT_LEFT}" x2="{PLOT_RIGHT}" '
        f'y1="{PLOT_BOTTOM}" y2="{PLOT_BOTTOM}"/>'
        f'<text class="text-secondary" x="{(PLOT_LEFT + PLOT_RIGHT) / 2:.0f}" '
        f'y="{PLOT_BOTTOM + 42}" text-anchor="middle">'
        "Mean cost per question (US dollars, log scale)</text>"
        f'<text class="text-secondary" transform="translate(18,{(PLOT_TOP + PLOT_BOTTOM) / 2:.0f}) '
        'rotate(-90)" text-anchor="middle">Benchmark accuracy</text>'
    )
    parts.extend(_interval(row, x, y) for row in rows)
    for row in rows:
        group, at_x, at_y = _mark(row, x, y)
        parts.append(group)
        if best is not None and row.get("id") == best:
            parts.append(
                f'<text class="text-secondary direct-label" x="{at_x + 10:.2f}" '
                f'y="{at_y - 10:.2f}">best trade-off</text>'
            )
    parts.extend(_legend())
    parts.append("</svg>")
    return "\n".join(parts) + "\n"
