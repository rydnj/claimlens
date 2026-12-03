"""Repair of the sales suppression until the audit passes (POLICY.md section 5, D22).

mart.suppress_cells applies the complementary rule one equation at a time, but linear
programming can combine several equations: it can pin a suppressed value down, or
narrow a primary cell's range to within 20% of its true value. So the build audits the
suppressed cubes (datagen/sales_audit.py) and, for each finding, suppresses one more
published cell (reason 'audit'), applies the rule to it, and audits again, until a
round finds nothing.

The cell comes from the equations that hold the finding's bound at the LP optimum,
those with a nonzero dual value: up to twelve of their published cells, fewest people
first. Each is tried together with what the rule would add for it, as the build will
add it. The candidate that clears the finding while newly suppressing the fewest people
wins; if none clears it alone, the one that comes closest does. Suppressing a cell only
widens the ranges, so a round never undoes an earlier one, and every round suppresses
at least one more cell, so the repair ends.

ComplementaryRule is mart.suppress_cells in memory, with the same order and tie-breaks.
The build checks that the two agree on the cubes before it repairs, and that the SQL
rule adds nothing to the repaired suppression.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable, Collection, Mapping, Sequence, Set
from dataclasses import dataclass

from datagen.sales_audit import (
    AuditPlan,
    Equation,
    Finding,
    MeasureProblem,
    Sense,
    targets,
    width,
)
from datagen.synthea import DatagenError

SMALL = 10  # a cell covering 1 to SMALL people is primary
# mart.sales_equations numbers the families 1 to 6 in this order.
FAMILY_ORDER = (
    "payer>plan_type",
    "plan_type>all",
    "county>all",
    "month>quarter",
    "quarter>year",
    "month>year",
)
MAX_CANDIDATES = 12
MAX_ROUNDS = 40


class RepairError(DatagenError):
    """The suppression cannot be repaired, or the two copies of the rule disagree."""


class ComplementaryRule:
    """The complementary rule of mart.suppress_cells, applied in memory.

    Family by family in FAMILY_ORDER, round after round, every unsafe equation has its
    published cell with the fewest people suppressed, a child before its parent, then
    the lowest id. An equation is unsafe when exactly one of its cells is suppressed, or
    several are and none covers more than SMALL people. Cells covering no one take no
    part in any equation.
    """

    def __init__(self, equations: Sequence[Equation[int]], people: Mapping[int, int]) -> None:
        rank = {family: number for number, family in enumerate(FAMILY_ORDER)}
        self.people = people
        self.equations = [
            (rank[e.family], e.parent, tuple(c for c in (e.parent, *e.children) if people[c] > 0))
            for e in equations
        ]
        self.of_cell: dict[int, list[int]] = defaultdict(list)
        for index, (_, _, cells) in enumerate(self.equations):
            for cell in cells:
                self.of_cell[cell].append(index)

    def primary(self) -> set[int]:
        return {cell for cell, people in self.people.items() if 1 <= people <= SMALL}

    def close(
        self, hidden: Set[int], new: Collection[int], also: Collection[int] = ()
    ) -> list[int]:
        """The cells the rule suppresses once `new` joins the suppressed cells `hidden`
        and `also`, in the order it picks them. `hidden` and `also` must already meet
        the rule, as a finished suppression does, so only equations that hold a new cell
        can need another."""
        suppressed = {*also, *new}  # suppressed besides `hidden`
        dirty: list[set[int]] = [set() for _ in FAMILY_ORDER]
        for cell in new:
            for index in self.of_cell[cell]:
                dirty[self.equations[index][0]].add(index)
        picks: list[int] = []
        while any(dirty):
            for family in range(len(FAMILY_ORDER)):
                todo, dirty[family] = dirty[family], set()
                # A pick depends only on its equation's cells, and no cell is in two
                # equations of one family, so a family is settled in one pass.
                chosen = [
                    pick
                    for index in sorted(todo)
                    if (pick := self._pick(index, hidden, suppressed)) is not None
                ]
                for pick in chosen:
                    suppressed.add(pick)
                    picks.append(pick)
                    for index in self.of_cell[pick]:
                        dirty[self.equations[index][0]].add(index)
        return picks

    def _pick(self, index: int, hidden: Set[int], suppressed: Set[int]) -> int | None:
        _, parent, cells = self.equations[index]
        hid = [c for c in cells if c in suppressed or c in hidden]
        if not hid or (len(hid) > 1 and any(self.people[c] > SMALL for c in hid)):
            return None
        visible = [c for c in cells if c not in suppressed and c not in hidden]
        if not visible:
            return None
        return min(visible, key=lambda c: (self.people[c], c == parent, c))


@dataclass
class CubeCells:
    """One cube as the build holds it in memory."""

    name: str
    equations: list[Equation[int]]
    people: dict[int, int]
    values: dict[int, dict[str, float]]  # every cell's true measures
    lower_bounds: dict[str, float]  # each audited measure's smallest value in a cell
    reasons: dict[int, str]  # each suppressed cell: primary, complementary or audit


@dataclass(frozen=True)
class Round:
    """One repair round: what the audit found and what was suppressed for it."""

    number: int
    findings: dict[str, int]  # count per "measure kind"
    audit: int  # cells chosen for the findings
    complementary: int  # cells the rule then added


class RepairPlan(AuditPlan[int]):
    """An audit round of one cube that also chooses the cells to suppress next."""

    def __init__(self, cube: CubeCells, rule: ComplementaryRule) -> None:
        hidden = frozenset(cube.reasons)
        published = {
            cell: None if cell in hidden else values for cell, values in cube.values.items()
        }
        primary = {cell for cell, reason in cube.reasons.items() if reason == "primary"}
        super().__init__(
            cube.equations,
            published,
            cube.values,
            primary,
            cube.lower_bounds,
        )
        self.rule = rule
        self.people = cube.people
        self.hidden = hidden

    def repair_component(self, measure: str, start: int) -> tuple[list[Finding[int]], list[int]]:
        """Audit one component of one measure and choose a cell for each finding."""
        findings = self.audit_component(measure, start)
        problem = self.problems[measure]
        added: set[int] = set()  # chosen cells and what the rule adds for them
        chosen: list[int] = []
        for finding in findings:
            if added and self._shortfall(problem, finding, added)[0] == 0:
                continue  # an earlier choice cleared it
            cell, hidden = self._choose(problem, finding, added)
            chosen.append(cell)
            added |= hidden
        return findings, chosen

    def _shortfall(
        self,
        problem: MeasureProblem[int],
        finding: Finding[int],
        extra: Set[int],
        *,
        binding: bool = False,
    ) -> tuple[float, list[Equation[int]]]:
        """How far the finding's cell stays from clearing it with `extra` suppressed too
        (0 once cleared) and, when asked, the equations that hold its short bounds."""
        rows, lp = problem.component_lp(finding.cell, extra)
        value = finding.true
        short: list[Sense] = []
        gap = 0.0
        if finding.cell in self.primary:
            up, down = targets(value, problem.floor(finding.cell))
            high = lp.optimum(0, "max").value
            if high < up:
                gap += (up - high) / max(up - value, width(value))
                short.append("max")
            low = lp.optimum(0, "min").value
            if low > down:
                gap += (low - down) / max(value - down, width(value))
                short.append("min")
        elif lp.optimum(0, "max").value - lp.optimum(0, "min").value <= width(value):
            gap, short = 1.0, ["max", "min"]
        if not binding:
            return gap, []
        return gap, [eq for sense in short for eq in problem.binding(rows, lp.optimum(0, sense))]

    def _choose(
        self, problem: MeasureProblem[int], finding: Finding[int], added: set[int]
    ) -> tuple[int, set[int]]:
        """The published cell to suppress for a finding, and every cell suppressing it
        hides, the rule's additions included."""
        _, held = self._shortfall(problem, finding, added, binding=True)
        candidates = self._published_cells(problem, held, added)
        if not candidates:  # fall back to every equation of the component
            _, rows = problem.component(finding.cell, added)
            candidates = self._published_cells(
                problem, [problem.equations[index] for index, _, _ in rows], added
            )
        best: tuple[tuple[float, int, int], int, set[int]] | None = None
        for cell in candidates[:MAX_CANDIDATES]:
            hidden = {cell, *self.rule.close(self.hidden, [cell], also=added)}
            gap, _ = self._shortfall(problem, finding, added | hidden)
            key = (gap, sum(self.people[c] for c in hidden), cell)
            if best is None or key < best[0]:
                best = (key, cell, hidden)
        if best is None:
            raise RepairError(f"no published cell can widen {finding}")
        return best[1], best[2]

    def _published_cells(
        self, problem: MeasureProblem[int], equations: Sequence[Equation[int]], added: set[int]
    ) -> list[int]:
        cells = {
            cell
            for equation in equations
            for cell in (equation.parent, *equation.children)
            if self.people.get(cell, 0) > 0 and not problem.is_hidden(cell, added)
        }
        return sorted(cells, key=lambda cell: (self.people[cell], cell))


def _quiet(_message: str) -> None:
    """The default log: say nothing."""


def repair(
    cube: CubeCells,
    rule: ComplementaryRule,
    *,
    workers: int = 1,
    log: Callable[[str], None] = _quiet,
) -> list[Round]:
    """Suppress cells until the audit of `cube` finds nothing, protecting every suppressed
    cell from being pinned, as POLICY.md section 5 asks. Updates cube.reasons and returns
    one Round for each round that found something."""
    rounds: list[Round] = []
    for number in range(1, MAX_ROUNDS + 1):
        plan = RepairPlan(cube, rule)
        results: list[tuple[list[Finding[int]], list[int]]] = plan.run("repair_component", workers)
        findings = [finding for found, _ in results for finding in found]
        if not findings:
            log(f"{cube.name}: audit round {number}: no findings")
            return rounds
        chosen = sorted({cell for _, cells in results for cell in cells})
        picked = rule.close(frozenset(cube.reasons), chosen)
        cube.reasons.update(dict.fromkeys(chosen, "audit"))
        cube.reasons.update(dict.fromkeys(picked, "complementary"))
        counts = Counter(f"{finding.measure} {finding.kind}" for finding in findings)
        rounds.append(Round(number, dict(sorted(counts.items())), len(chosen), len(picked)))
        log(
            f"{cube.name}: audit round {number}: {len(findings)} findings; suppressed "
            f"{len(chosen)} more cells and {len(picked)} that the rule then needed"
        )
    raise RepairError(f"{cube.name}: the audit still has findings after {MAX_ROUNDS} rounds")


def check_rule(cube: CubeCells, rule: ComplementaryRule) -> None:
    """Raise unless the in-memory rule reproduces the suppression mart.suppress_cells made."""
    primary = rule.primary()
    expected = dict.fromkeys(primary, "primary") | dict.fromkeys(
        rule.close(frozenset(), primary), "complementary"
    )
    if expected != cube.reasons:
        differ = len(set(expected.items()) ^ set(cube.reasons.items()))
        raise RepairError(
            f"{cube.name}: the in-memory rule and mart.suppress_cells disagree on {differ} cells"
        )
