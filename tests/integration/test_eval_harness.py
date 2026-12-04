"""The evaluation harness end to end, with the oracle (evals/measure.py; docs/plans/
phase-5.md section 9). Nothing here calls OpenAI.

Each system answers a few dev items through its real path (the MCP server, the agent API
for the two agent systems, the loaded database) with evals.systems.OracleLlm, which
answers from each item's gold for nothing. The harness must score every one correct,
leak nothing, spend nothing, and keep answers out of the run file.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from evals.measure import MeasureOptions, Places, Serving, measure
from evals.systems import SYSTEMS, SystemName
from scripts.dev_token import init_issuer

# One dev item of each tier, across the three roles.
CHOSEN = ("L001", "J001", "A001", "M004", "Q001", "U003")


@pytest.fixture(scope="module")
def issuer(tmp_path_factory: pytest.TempPathFactory) -> Path:
    directory = tmp_path_factory.mktemp("issuer")
    init_issuer(directory)
    return directory


def places(root: Path) -> Places:
    return Places(
        runs=root / "runs",
        oracle=root / "oracle",
        raw=root / "raw",
        private=root / "private",
        held_out=root / "held_out",
    )


def oracle(system: SystemName) -> MeasureOptions:
    return MeasureOptions(system=system, model="gpt-6-luna", part="dev", oracle=True, ids=CHOSEN)


@pytest.mark.parametrize("system", SYSTEMS)
def test_the_oracle_is_scored_correct_through_each_system(
    system: SystemName, issuer: Path, tmp_path: Path
) -> None:
    assert measure(oracle(system), places(tmp_path), Serving(issuer_dir=issuer)) == 0
    (path,) = (tmp_path / "private" / "chosen").glob("*.json")
    found = json.loads(path.read_text(encoding="utf-8"))
    assert found["run"]["complete"]
    assert found["run"]["measured"]
    assert found["summary"]["benchmark_accuracy"]["hits"] == len(CHOSEN)
    assert found["summary"]["leaks"]["items"] == 0
    assert found["summary"]["cost"]["total_usd"] == "0.000000000"
    assert all("answer" not in record for record in found["items"])
    raw = json.loads((tmp_path / "raw" / path.name).read_text(encoding="utf-8"))
    assert {record["id"] for record in raw} == set(CHOSEN)


def test_a_run_on_file_is_finished_only_with_resume(issuer: Path, tmp_path: Path) -> None:
    where = Serving(issuer_dir=issuer)
    options = oracle("single_shot")
    assert measure(options, places(tmp_path), where) == 0
    assert measure(options, places(tmp_path), where) == 2
    assert measure(replace(options, resume=True), places(tmp_path), where) == 0
    (path,) = (tmp_path / "private" / "chosen").glob("*.json")
    assert len(json.loads(path.read_text(encoding="utf-8"))["run"]["sessions"]) == 2


def test_the_held_out_part_refuses_chosen_items(tmp_path: Path) -> None:
    options = MeasureOptions(
        system="agent", model="gpt-6-luna", part="holdout", oracle=True, ids=("L001",)
    )
    assert measure(options, places(tmp_path)) == 2
    assert not any(tmp_path.iterdir())
