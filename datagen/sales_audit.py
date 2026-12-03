"""Linear-programming audit of the published sales tables (POLICY.md section 5, D22).

The audit sees what the sales role sees: each published cell's level columns and
measures, with no values in a suppressed cell. Along every hierarchy a parent cell
equals the sum of its children, a cell that is not listed is a published zero, every
measure is at least zero, and every listed cell has at least one claim (or member
month). Linear programming then bounds each suppressed measure.

A finding is one of:
  pinned      a protected cell's measure can take only one value, and that value is
              above zero. Every suppressed cell is protected unless the caller names
              fewer;
  too_narrow  the range of a primary cell's measure does not reach 20% below its true
              value (or the smallest possible value) and 20% above it.

The smallest possible value is the cell's floor: what the list of cells alone implies.
A listed cell holds at least one claim (or member month), and a parent at least the sum
of its children's floors, so a quarter with three listed months holds at least three.
A value at its floor reveals only what the published list of cells already does.

A measure pinned at zero is not a finding. Non-negativity pins a zero only where the
published totals give a group of cells a total of zero, which says the same of every
person in the group, as a published zero total for 11 or more people does. A cell that
the equations alone determine is pinned in every measure, including claims and member
months, which are never zero in a listed cell, so it is always found.

Each LP is solved only when needed: the true values are one feasible point and every
LP optimum is another, so a requirement that a known point already meets needs no LP.
Groups of suppressed cells linked by equations (components) are independent, so a large
audit solves them in parallel worker processes.

The build (datagen/sales_repair.py) uses this audit to repair the suppression, and the
tests (tests/db/test_sales_cube.py) run it on what the sales login reads.
"""

from __future__ import annotations

import datetime as dt
import math
import os
from collections import defaultdict, deque
from collections.abc import Hashable, Iterable, Mapping, Sequence, Set
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, replace
from typing import Any, Literal

import numpy as np
import numpy.typing as npt
from scipy.optimize import linprog
from scipy.sparse import csr_matrix

MARGIN = 0.2
ALL = "All"
# A range narrower than this share of the value (or of 1, for values under 1) counts
# as a single value. LP solutions carry rounding error far below it; a range that is
# truly this narrow is as good as pinned.
PINNED_WIDTH = 1e-6
DUAL_ZERO = 1e-9
LP_UNBOUNDED = 3  # scipy.optimize.linprog's status for an unbounded problem
NOTHING: frozenset[Any] = frozenset()

Kind = Literal["pinned", "too_narrow"]
Sense = Literal["max", "min"]
Published = Mapping[str, float] | None
Row = tuple[int, dict[int, float], float]  # equation index, coefficients by local cell, rhs


@dataclass(frozen=True, order=True)
class SalesCell:
    """A cell's position, read from the level columns of a sales summary table."""

    payer_level: str
    payer: str
    plan_type: str
    region_level: str
    county: str
    period_level: str
    period_start: dt.date


@dataclass(frozen=True)
class Equation[K: Hashable]:
    """parent = sum(children) along one hierarchy; children are the listed cells."""

    family: str
    parent: K
    children: tuple[K, ...]


@dataclass(frozen=True)
class Finding[K: Hashable]:
    cell: K
    measure: str
    kind: Kind
    low: float
    high: float
    true: float


def targets(value: float, floor: float) -> tuple[float, float]:
    """What a primary cell's range must reach: 20% above its true value, and 20% below
    it or its floor, whichever is higher."""
    return value * (1 + MARGIN), max(value * (1 - MARGIN), floor)


def width(value: float) -> float:
    """A range no wider than this is a single value."""
    return PINNED_WIDTH * max(1.0, value)


def sales_parents(cell: SalesCell) -> list[tuple[str, SalesCell]]:
    """The cell's parent in each hierarchy that has it as a child."""
    parents: list[tuple[str, SalesCell]] = []
    if cell.payer_level == "payer":
        parents.append(("payer>plan_type", replace(cell, payer_level="plan_type", payer=ALL)))
    elif cell.payer_level == "plan_type":
        parents.append(("plan_type>all", replace(cell, payer_level="all", plan_type=ALL)))
    if cell.region_level == "county":
        parents.append(("county>all", replace(cell, region_level="all", county=ALL)))
    start = cell.period_start
    year = replace(cell, period_level="year", period_start=start.replace(month=1, day=1))
    if cell.period_level == "month":
        quarter_start = start.replace(month=(start.month - 1) // 3 * 3 + 1, day=1)
        quarter = replace(cell, period_level="quarter", period_start=quarter_start)
        parents += [("month>quarter", quarter), ("month>year", year)]
    elif cell.period_level == "quarter":
        parents.append(("quarter>year", year))
    return parents


def sales_equations(cells: Iterable[SalesCell]) -> list[Equation[SalesCell]]:
    """Every equation the published cells imply. A listed child needs a listed parent."""
    present = set(cells)
    children: dict[tuple[str, SalesCell], list[SalesCell]] = defaultdict(list)
    for cell in present:
        for family, parent in sales_parents(cell):
            children[(family, parent)].append(cell)
    equations: list[Equation[SalesCell]] = []
    for (family, parent), kids in sorted(children.items()):
        if parent not in present:
            raise ValueError(f"{family}: {kids[0]} is listed but its parent {parent} is not")
        equations.append(Equation(family, parent, tuple(sorted(kids))))
    return equations


def audit[K: Hashable](
    equations: Sequence[Equation[K]],
    published: Mapping[K, Published],
    truth: Mapping[K, Mapping[str, float]],
    primary: Set[K],
    lower_bounds: Mapping[str, float],
    *,
    protected: Set[K] | None = None,
    workers: int = 1,
) -> list[Finding[K]]:
    """Bound every suppressed measure; return the findings (an empty list passes).

    `published` maps each listed cell to its measures, or to None when suppressed.
    `truth` holds the true measures of every suppressed cell, `primary` the cells
    suppressed for covering 1 to 10 people, and `lower_bounds` each audited measure's
    smallest possible value in a listed cell. `protected` names the cells that must not
    be pinned; None protects every suppressed cell, as POLICY.md section 5 asks.
    """
    plan = AuditPlan(equations, published, truth, primary, lower_bounds, protected=protected)
    results: list[list[Finding[K]]] = plan.run("audit_component", workers)
    return [finding for found in results for finding in found]


def default_workers() -> int:
    """Worker processes for a full audit: most of the cores, at most eight."""
    return max(1, min(8, (os.cpu_count() or 1) - 2))


class AuditPlan[K: Hashable]:
    """One audit's inputs. Worker processes each receive a copy once and then audit one
    component of one measure per task."""

    def __init__(
        self,
        equations: Sequence[Equation[K]],
        published: Mapping[K, Published],
        truth: Mapping[K, Mapping[str, float]],
        primary: Set[K],
        lower_bounds: Mapping[str, float],
        *,
        protected: Set[K] | None = None,
    ) -> None:
        self.problems = {
            measure: MeasureProblem(equations, published, measure, lower)
            for measure, lower in lower_bounds.items()
        }
        for problem in self.problems.values():
            problem.check_published_sums()
        self.truth = truth
        self.primary = frozenset(primary)
        self.protected = None if protected is None else frozenset(protected)

    def components(self) -> list[list[K]]:
        """Groups of suppressed cells linked by equations; the same for every measure."""
        if not self.problems:
            return []
        problem = next(iter(self.problems.values()))
        done: set[K] = set()
        groups: list[list[K]] = []
        for start in problem.hidden_cells():
            if start not in done:
                cells, _ = problem.component(start)
                done.update(cells)
                groups.append(cells)
        return groups

    def run(self, method: str, workers: int) -> list[Any]:
        """Call `method(measure, first cell)` for every measure and component, in worker
        processes when `workers` > 1, and return the results in a fixed order."""
        groups = self.components()
        tasks = [(measure, cells[0]) for measure in self.problems for cells in groups]
        weights = [len(cells) for _ in self.problems for cells in groups]
        return run_tasks(self, method, tasks, weights, workers)

    def audit_component(self, measure: str, start: K) -> list[Finding[K]]:
        problem = self.problems[measure]
        cells, rows = problem.component(start)
        lp = _ComponentLP(rows, len(cells), problem.lower)
        true = np.array([float(self.truth[cell][measure]) for cell in cells])
        floor = np.array([problem.floor(cell) for cell in cells])
        primary = [cell in self.primary for cell in cells]
        protected = [self.protected is None or cell in self.protected for cell in cells]
        return [
            Finding(cells[j], measure, kind, low, high, float(true[j]))
            for j, kind, low, high in lp.findings(true, floor, primary, protected)
        ]


_WORKER_PAYLOAD: list[Any] = []


def _start_worker(payload: Any) -> None:
    _WORKER_PAYLOAD[:] = [payload]


def _run_task(method: str, task: tuple[Any, ...]) -> Any:
    return getattr(_WORKER_PAYLOAD[0], method)(*task)


def run_tasks(
    payload: Any,
    method: str,
    tasks: Sequence[tuple[Any, ...]],
    weights: Sequence[int],
    workers: int,
) -> list[Any]:
    """`getattr(payload, method)(*task)` for every task, results in task order. With
    several workers the payload is sent to each process once and the heaviest tasks
    start first."""
    if workers <= 1 or len(tasks) <= 1:
        return [getattr(payload, method)(*task) for task in tasks]
    order = sorted(range(len(tasks)), key=lambda i: -weights[i])
    with ProcessPoolExecutor(
        max_workers=min(workers, len(tasks)), initializer=_start_worker, initargs=(payload,)
    ) as pool:
        futures = {i: pool.submit(_run_task, method, tasks[i]) for i in order}
        return [futures[i].result() for i in range(len(tasks))]


class MeasureProblem[K: Hashable]:
    """The LP view of one measure: suppressed cells are variables, published cells
    constants. Methods that take `extra` treat those cells as suppressed too, so the
    build's repair can ask what suppressing more cells would do."""

    def __init__(
        self,
        equations: Sequence[Equation[K]],
        published: Mapping[K, Published],
        measure: str,
        lower: float,
    ) -> None:
        self.equations = equations
        self.published = published
        self.measure = measure
        self.lower = lower
        self.of_cell: dict[K, list[int]] = defaultdict(list)
        for index, equation in enumerate(equations):
            for cell in (equation.parent, *equation.children):
                self.of_cell[cell].append(index)
        self.floors = _floors(equations, lower)

    def floor(self, cell: K) -> float:
        return self.floors.get(cell, self.lower)

    def is_hidden(self, cell: K, extra: Set[K] = NOTHING) -> bool:
        return cell in extra or (cell in self.published and self.published[cell] is None)

    def value(self, cell: K) -> float:
        """A published value; a cell that is not listed is a zero."""
        values = self.published.get(cell) or {}
        return float(values.get(self.measure, 0.0))

    def hidden_cells(self) -> list[K]:
        return [cell for cell, values in self.published.items() if values is None]

    def check_published_sums(self) -> None:
        for equation in self.equations:
            cells = (equation.parent, *equation.children)
            if any(self.is_hidden(cell) for cell in cells):
                continue
            gap = sum(self.value(c) for c in equation.children) - self.value(equation.parent)
            if abs(gap) > PINNED_WIDTH * max(1.0, abs(self.value(equation.parent))):
                raise ValueError(f"published {self.measure} does not add up in {equation}")

    def component(self, start: K, extra: Set[K] = NOTHING) -> tuple[list[K], list[Row]]:
        """The suppressed cells linked to `start` by equations, `start` first, and those
        equations as rows of sum(children) - parent = 0 with published values moved to
        the right-hand side."""
        cells: list[K] = [start]
        local = {start: 0}
        seen: set[int] = set()
        rows: list[Row] = []
        queue = deque([start])
        while queue:
            for index in self.of_cell[queue.popleft()]:
                if index in seen:
                    continue
                seen.add(index)
                equation = self.equations[index]
                coefficients: dict[int, float] = {}
                rhs = 0.0
                for cell, sign in [(equation.parent, -1.0), *((c, 1.0) for c in equation.children)]:
                    if not self.is_hidden(cell, extra):
                        rhs -= sign * self.value(cell)
                        continue
                    if cell not in local:
                        local[cell] = len(cells)
                        cells.append(cell)
                        queue.append(cell)
                    coefficients[local[cell]] = coefficients.get(local[cell], 0.0) + sign
                rows.append((index, coefficients, rhs))
        return cells, rows

    def component_lp(self, cell: K, extra: Set[K] = NOTHING) -> tuple[list[Row], _ComponentLP]:
        """The LP of the component that holds `cell`, which is its variable 0."""
        cells, rows = self.component(cell, extra)
        return rows, _ComponentLP(rows, len(cells), self.lower)

    def bounds(self, cell: K, extra: Set[K] = NOTHING) -> tuple[float, float]:
        """The exact (min, max) of one suppressed cell."""
        _, lp = self.component_lp(cell, extra)
        return lp.optimum(0, "min").value, lp.optimum(0, "max").value

    def binding(self, rows: Sequence[Row], optimum: _Optimum) -> list[Equation[K]]:
        """The equations that hold an optimum of `component_lp`: those with a nonzero
        dual value."""
        return [
            self.equations[rows[r][0]]
            for r, dual in enumerate(optimum.duals)
            if abs(dual) > DUAL_ZERO
        ]


def _floors[K: Hashable](equations: Sequence[Equation[K]], lower: float) -> dict[K, float]:
    """Each parent's floor: the most, over its hierarchies, of its children's floors summed."""
    children: dict[K, list[tuple[K, ...]]] = defaultdict(list)
    for equation in equations:
        children[equation.parent].append(equation.children)
    floors: dict[K, float] = {}

    def floor(cell: K) -> float:
        if cell not in floors:
            sums = [sum(floor(child) for child in kids) for kids in children.get(cell, [])]
            floors[cell] = max([lower, *sums])
        return floors[cell]

    for cell in children:
        floor(cell)
    return floors


@dataclass(frozen=True)
class _Optimum:
    value: float
    point: npt.NDArray[np.float64] | None  # None when unbounded or without rows
    duals: npt.NDArray[np.float64]


class _ComponentLP:
    """min or max of one variable subject to the component's rows and lower bounds."""

    def __init__(self, rows: Sequence[Row], size: int, lower: float) -> None:
        data: list[float] = []
        row_index: list[int] = []
        col_index: list[int] = []
        for r, (_, coefficients, _) in enumerate(rows):
            for j, coefficient in coefficients.items():
                data.append(coefficient)
                row_index.append(r)
                col_index.append(j)
        self.size = size
        self.lower = lower
        self.a_eq = csr_matrix((data, (row_index, col_index)), shape=(len(rows), size))
        self.b_eq = np.array([rhs for _, _, rhs in rows])
        self.solved: dict[tuple[int, Sense], _Optimum] = {}

    def optimum(self, j: int, sense: Sense) -> _Optimum:
        if (j, sense) not in self.solved:
            self.solved[(j, sense)] = self._solve(j, sense)
        return self.solved[(j, sense)]

    def _solve(self, j: int, sense: Sense) -> _Optimum:
        no_duals = np.zeros(len(self.b_eq))
        if not len(self.b_eq):
            return _Optimum(math.inf if sense == "max" else self.lower, None, no_duals)
        c = np.zeros(self.size)
        c[j] = -1.0 if sense == "max" else 1.0
        lp = linprog(c, A_eq=self.a_eq, b_eq=self.b_eq, bounds=(self.lower, None), method="highs")
        if lp.status == LP_UNBOUNDED and sense == "max":
            return _Optimum(math.inf, None, no_duals)
        if lp.status != 0:
            raise RuntimeError(f"LP failed ({lp.status}): {lp.message}")
        point = np.asarray(lp.x, dtype=np.float64)
        return _Optimum(float(point[j]), point, np.asarray(lp.eqlin.marginals, dtype=np.float64))

    def findings(
        self,
        true: npt.NDArray[np.float64],
        floor: npt.NDArray[np.float64],
        primary: Sequence[bool],
        protected: Sequence[bool],
    ) -> list[tuple[int, Kind, float, float]]:
        """Check every variable, reusing each optimum as a witness for the others."""
        high_seen, low_seen = true.copy(), true.copy()

        def solve(j: int, sense: Sense) -> float:
            optimum = self.optimum(j, sense)
            if optimum.point is not None:
                np.maximum(high_seen, optimum.point, out=high_seen)
                np.minimum(low_seen, optimum.point, out=low_seen)
            return optimum.value

        found: list[tuple[int, Kind, float, float]] = []
        for j in range(self.size):
            value = float(true[j])
            if primary[j]:
                up, down = targets(value, float(floor[j]))
                high = high_seen[j] if high_seen[j] >= up else solve(j, "max")
                low = low_seen[j] if low_seen[j] <= down else solve(j, "min")
                if high < up or low > down:
                    high, low = solve(j, "max"), solve(j, "min")
                    pinned = value > 0 and high - low <= width(value)
                    found.append((j, "pinned" if pinned else "too_narrow", low, high))
                    continue
            if not protected[j] or value <= 0 or high_seen[j] - low_seen[j] > width(value):
                continue
            high = solve(j, "max")
            if high - low_seen[j] > width(value):
                continue
            low = solve(j, "min")
            if high - low <= width(value):
                found.append((j, "pinned", low, high))
        return found
