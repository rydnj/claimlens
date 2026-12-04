"""The accuracy-versus-cost plot (evals/plot.py; docs/plans/phase-5.md section 7): one
mark per dev run at its benchmark accuracy and its mean cost per question on a log axis,
its Wilson interval as a bar, colour for the system, shape for the model, and text in the
text inks only (the dataviz rules)."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from typing import Any

import pytest

from evals.harness import MODELS
from evals.plot import SYSTEM_LABELS, PlotError, accuracy_vs_cost
from evals.systems import SYSTEMS

NS = "{http://www.w3.org/2000/svg}"
TEXT_INKS = {"text-primary", "text-secondary"}


def row(system: str, model: str, share: float, cost: str) -> dict[str, Any]:
    return {
        "id": f"p5_dev_{system}_{model}",
        "system": system,
        "model": model,
        "benchmark_accuracy": {
            "hits": round(share * 120),
            "total": 120,
            "share": share,
            "low": round(share - 0.08, 4),
            "high": round(share + 0.07, 4),
        },
        "cost_per_question_usd": cost,
    }


def grid_rows() -> list[dict[str, Any]]:
    costs = {"gpt-6-luna": "0.0002", "gpt-5.6-luna": "0.0011", "gpt-6.1-terra": "0.0060"}
    shares = {"single_shot": 0.70, "agent_no_metrics": 0.78, "agent": 0.82}
    return [
        row(system, model, shares[system], costs[model]) for system in SYSTEMS for model in MODELS
    ]


def parse(svg: str) -> ET.Element:
    return ET.fromstring(svg)  # noqa: S314 - the plot's own output, not untrusted data


def marks(svg: str) -> list[ET.Element]:
    root = parse(svg)
    return [node for node in root.iter(f"{NS}g") if "point" in node.get("class", "").split()]


def at(mark: ET.Element) -> tuple[float, float]:
    found = re.fullmatch(r"translate\(([-\d.]+),([-\d.]+)\)", mark.get("transform", ""))
    assert found
    return float(found[1]), float(found[2])


def tooltip(mark: ET.Element) -> str:
    title = mark.find(f"{NS}title")
    assert title is not None
    return title.text or ""


def test_each_run_is_one_mark_with_its_numbers_in_a_tooltip() -> None:
    found = marks(accuracy_vs_cost(grid_rows()))
    assert len(found) == 9
    texts = [tooltip(mark) for mark in found]
    assert any(
        "Full agent" in text and "gpt-6-luna" in text and "82.0%" in text and "$0.00020" in text
        for text in texts
    )
    assert all("(" in text and chr(0x2013) in text for text in texts)  # an en dash


def test_higher_accuracy_sits_higher_and_dearer_runs_sit_further_right() -> None:
    svg = accuracy_vs_cost(
        [row("agent", "gpt-6-luna", 0.9, "0.001"), row("agent", "gpt-5.6-luna", 0.6, "0.01")]
    )
    (better, dearer) = (at(mark) for mark in marks(svg))
    assert better[1] < dearer[1]
    assert better[0] < dearer[0]


def test_the_cost_axis_is_logarithmic() -> None:
    rows = [
        row("agent", "gpt-6-luna", 0.8, "0.0001"),
        row("agent", "gpt-5.6-luna", 0.8, "0.001"),
        row("agent", "gpt-6.1-terra", 0.8, "0.01"),
    ]
    xs = [at(mark)[0] for mark in marks(accuracy_vs_cost(rows))]
    assert xs[1] - xs[0] == pytest.approx(xs[2] - xs[1], abs=0.05)


def test_each_mark_has_its_interval_as_a_bar_drawn_beneath_every_mark() -> None:
    root = parse(accuracy_vs_cost(grid_rows()))
    order = {id(node): place for place, node in enumerate(root.iter())}
    bars = {
        node.get("data-run"): node
        for node in root.iter(f"{NS}line")
        if "interval" in node.get("class", "").split()
    }
    found = [node for node in root.iter(f"{NS}g") if "point" in node.get("class", "").split()]
    assert len(bars) == len(found) == 9
    assert max(order[id(bar)] for bar in bars.values()) < min(order[id(one)] for one in found)
    for mark in found:
        x, y = at(mark)
        bar = bars[mark.get("data-run")]
        assert float(bar.get("x1", "nan")) == pytest.approx(x) == float(bar.get("x2", "nan"))
        assert float(bar.get("y1", "nan")) > y > float(bar.get("y2", "nan"))


def test_colour_follows_the_system_and_shape_the_model() -> None:
    found = marks(accuracy_vs_cost(grid_rows()))
    series: dict[str | None, set[str]] = {}
    shapes: dict[str | None, set[str]] = {}
    for mark in found:
        classes = mark.get("class", "").split()
        (colour,) = [name for name in classes if name.startswith("series-")]
        (shape,) = [name for name in classes if name.startswith("shape-")]
        series.setdefault(mark.get("data-system"), set()).add(colour)
        shapes.setdefault(mark.get("data-model"), set()).add(shape)
    assert all(len(one) == 1 for one in series.values())
    assert len({next(iter(one)) for one in series.values()}) == 3
    assert all(len(one) == 1 for one in shapes.values())
    assert len({next(iter(one)) for one in shapes.values()}) == 3


def test_the_legend_names_every_system_and_model() -> None:
    root = parse(accuracy_vs_cost(grid_rows()))
    texts = {node.text for node in root.iter(f"{NS}text")}
    assert set(SYSTEM_LABELS.values()) <= texts
    assert set(MODELS) <= texts


def test_text_wears_only_the_text_inks() -> None:
    root = parse(accuracy_vs_cost(grid_rows(), best="p5_dev_agent_gpt-6-luna"))
    for node in root.iter(f"{NS}text"):
        classes = set(node.get("class", "").split())
        assert classes & TEXT_INKS
        assert not any(name.startswith("series-") for name in classes)


def test_only_the_best_tradeoff_gets_a_direct_label() -> None:
    plain = parse(accuracy_vs_cost(grid_rows()))
    labelled = parse(accuracy_vs_cost(grid_rows(), best="p5_dev_agent_gpt-6-luna"))

    def labels(root: ET.Element) -> list[ET.Element]:
        return [node for node in root.iter(f"{NS}text") if "direct-label" in node.get("class", "")]

    assert labels(plain) == []
    assert len(labels(labelled)) == 1


@pytest.mark.parametrize("cost", ["0", "-0.001", None])
def test_a_cost_that_a_log_axis_cannot_show_is_refused(cost: str | None) -> None:
    rows = grid_rows()
    rows[0]["cost_per_question_usd"] = cost
    with pytest.raises(PlotError):
        accuracy_vs_cost(rows)


def test_no_rows_and_mixed_item_counts_are_refused() -> None:
    with pytest.raises(PlotError):
        accuracy_vs_cost([])
    rows = grid_rows()
    rows[0]["benchmark_accuracy"] = {**rows[0]["benchmark_accuracy"], "total": 30}
    with pytest.raises(PlotError):
        accuracy_vs_cost(rows)
