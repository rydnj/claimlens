"""Running the judge (docs/plans/phase-5.md section 5); evals/judge.py holds its rules.

    uv run python -m evals label-packet
    uv run python -m evals labels --labeller TEXT
    uv run python -m evals calibrate --max-usd 0.20
    uv run python -m evals judge --part dev --max-usd 0.10

- `label-packet` draws 50 answered dev items from the agent systems' six dev runs and
  writes to .dev/phase5/labels/ the packet the labeller reads (the rubric, and for each
  answer a label id and what its judge would see) and, apart, the key to runs and items.
- `labels` reads the labeller's ratings (.dev/phase5/labels/labelled.json) and writes
  results/eval/judge/labels.json: each label's run, item and criteria, never text.
- `calibrate` has each judge rate the same 50 and writes its agreement with the labels
  to results/eval/judge/calibration.json.
- `judge` rates every answered item of the agent systems' runs of one part, each by its
  answer model's judge where calibration passed that judge, into
  results/eval/judge/<run id>.json: criteria and verdict per item, never text. The
  held-out part prints totals only.

Every call goes through the shared ledger under the Phase 5 campaign cap, at the flex
tier; `--max-usd` caps each judge's ledger run. A refusal by a spend cap stops the
command, and running it again continues where it stopped.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import sys
import uuid
from collections.abc import Callable, Mapping, Sequence
from decimal import ROUND_UP, Decimal
from pathlib import Path
from typing import Any

from agent.config import AgentSettings
from agent.llm.client import LlmClient, LlmError, ProviderQuotaError
from agent.llm.ledger import BudgetExceededError, LedgerCorruptError, SpendLedger
from agent.llm.openai_client import UNPRICED_TIER_FACTOR
from agent.llm.pricing import load_prices, worst_case
from evals.finalize import final_part
from evals.harness import (
    CAMPAIGN_PREFIX,
    EVAL_DIR,
    HELD_OUT_DIR,
    MODELS,
    PRIVATE_DIR,
    RAW_DIR,
    RUNS_DIR,
    versions,
)
from evals.items import TIERS
from evals.judge import (
    CRITERIA,
    JUDGE_MAX_TOKENS,
    JUDGES,
    RUBRIC,
    RUBRIC_VERSION,
    Candidate,
    Judgement,
    Shown,
    agreement,
    label_sample,
    packet,
    rate,
    verdict,
)
from evals.measure import CENT, campaign_ledger, openai_model
from evals.stats import rate as share
from scripts.private_files import write_private

JUDGE_DIR = EVAL_DIR / "judge"
LABELS_PATH = JUDGE_DIR / "labels.json"
CALIBRATION_PATH = JUDGE_DIR / "calibration.json"
LABEL_DIR = PRIVATE_DIR / "labels"
PACKET_PATH = LABEL_DIR / "packet.json"
KEY_PATH = LABEL_DIR / "key.json"
LABELLED_PATH = LABEL_DIR / "labelled.json"
LABEL_SEED = 5
JUDGE_TIER = "flex"
JUDGED_SYSTEMS = ("agent", "agent_no_metrics")
JUDGE_INPUT_BOUND = 32_768  # bytes: the rubric, the judge's input and its schema, at most
CONCURRENCY = 4  # judge calls at once: flex answers slowly
STOPS = (BudgetExceededError, ProviderQuotaError, LedgerCorruptError)


class JudgeRefusedError(Exception):
    """The command may not run now, for the reason given."""


def _read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(value, indent=1, ensure_ascii=False) + "\n"
    path.write_text(text, encoding="utf-8", newline="\n")


def _criteria(rating: Judgement) -> dict[str, Any]:
    return {name: getattr(rating, name) for name in CRITERIA}


# -- the answers to judge --------------------------------------------------------------


def grid_runs(part: str, now: Mapping[str, str]) -> list[dict[str, Any]]:
    """The agent systems' complete, measured runs of `part`, on the versions in `now`."""
    found = []
    for path in sorted(RUNS_DIR.glob(f"{CAMPAIGN_PREFIX}{part}_*.json")):
        run = _read(path)
        meta = run["run"]
        if (
            meta["system"] in JUDGED_SYSTEMS
            and meta["part"] == part
            and meta["complete"]
            and meta["measured"]
            and meta["versions"] == dict(now)
            and not meta.get("ids")
            and not meta.get("oracle")
        ):
            found.append(run)
    expected = len(JUDGED_SYSTEMS) * len(MODELS)
    if len(found) != expected:
        raise JudgeRefusedError(
            f"the judge needs the agent systems' {expected} complete, measured {part} runs "
            f"on the versions in the code; found {len(found)}"
        )
    return found


def _answers(run_id: str, part: str) -> dict[str, dict[str, Any]]:
    folder = HELD_OUT_DIR if part == "holdout" else RAW_DIR
    return {record["id"]: record for record in _read(folder / f"{run_id}.json")}


def _questions(part: str) -> dict[str, str]:
    tiers, _ = final_part("holdout" if part == "holdout" else "dev")
    return {one.id: one.question for tier in TIERS for one in tiers[tier]}


def candidates_of(runs: Sequence[Mapping[str, Any]]) -> list[Candidate]:
    """Every answered answer item with a scored result: what the label sample draws."""
    return [
        Candidate(
            run=run["run"]["id"],
            item=record["id"],
            model=run["run"]["model"],
            system=run["run"]["system"],
            match=record["match"],
            part=run["run"]["part"],
        )
        for run in runs
        for record in run["items"]
        if record["status"] == "answered"
        and record["expected"] == "answer"
        and record["match"] is not None
    ]


# -- the labels ------------------------------------------------------------------------


def label_packet(seed: int = LABEL_SEED) -> int:
    """Draw the 50 and write the private packet and key."""
    runs = grid_runs("dev", versions())
    sample = label_sample(candidates_of(runs), seed=seed)
    questions = _questions("dev")
    answers = {run["run"]["id"]: _answers(run["run"]["id"], "dev") for run in runs}

    def shown_of(one: Candidate) -> Shown:
        return Shown.from_raw(questions[one.item], answers[one.run][one.item])

    entries, key = packet(sample, shown_of, seed=seed)
    LABEL_DIR.mkdir(parents=True, exist_ok=True)
    document = {"rubric": RUBRIC, "entries": entries}
    write_private(PACKET_PATH, json.dumps(document, indent=1, ensure_ascii=False).encode())
    write_private(
        KEY_PATH,
        json.dumps({"seed": seed, "rubric": RUBRIC_VERSION, "key": key}, indent=1).encode(),
    )
    print(f"wrote {len(entries)} answers to label, and their key, to the private label folder")
    return 0


def import_labels(labeller: str) -> int:
    """Check the labeller's ratings against the packet and commit them without text."""
    entries = _read(PACKET_PATH)["entries"]
    key = _read(KEY_PATH)
    if key["rubric"] != RUBRIC_VERSION:
        raise JudgeRefusedError("the rubric changed after the packet was drawn: draw it again")
    labelled = _read(LABELLED_PATH)
    wanted = {entry["label"] for entry in entries}
    if set(labelled) != wanted:
        raise JudgeRefusedError("the labels must rate every answer in the packet, and only those")
    rows = []
    for label in sorted(wanted):
        rating = Judgement.model_validate(labelled[label])
        rows.append({"label": label, **key["key"][label], **_criteria(rating)})
        rows[-1]["verdict"] = verdict(rating)
    _write_json(
        LABELS_PATH,
        {
            "labeller": labeller,
            "seed": key["seed"],
            "rubric": RUBRIC_VERSION,
            "made_on": dt.date.today().isoformat(),
            "labels": rows,
        },
    )
    print(f"{len(rows)} labels, {sum(row['verdict'] for row in rows)} of them pass")
    return 0


# -- judging ---------------------------------------------------------------------------


def judge_cap(judge_model: str) -> Decimal:
    """One judged answer's own cap: its one call's largest reservation."""
    bound = worst_case(
        load_prices().price(judge_model, JUDGE_TIER),
        input_bytes=JUDGE_INPUT_BOUND,
        max_output_tokens=JUDGE_MAX_TOKENS,
    )
    return (bound * UNPRICED_TIER_FACTOR).quantize(CENT, rounding=ROUND_UP)


def _judge_llm(judge_model: str, run_id: str, max_usd: Decimal) -> tuple[LlmClient, SpendLedger]:
    settings = AgentSettings()
    ledger = campaign_ledger(
        settings.cl_llm_ledger_path,
        run_id,
        total_usd=settings.cl_llm_budget_usd,
        max_usd=max_usd,
        question_cap=judge_cap(judge_model),
    )
    cache_dir = PRIVATE_DIR / "cache" / run_id / uuid.uuid4().hex[:8]
    llm = openai_model(settings, ledger, model=judge_model, tier=JUDGE_TIER, cache_dir=cache_dir)
    return llm, ledger


async def rate_each(
    llm: LlmClient,
    shown: Mapping[str, Shown],
    *,
    judge_model: str,
    run_id: str,
    done: Mapping[str, Mapping[str, Any]],
    on_each: Callable[[dict[str, dict[str, Any]]], None],
    concurrency: int = 1,
) -> tuple[dict[str, dict[str, Any]], bool]:
    """Rate each answer not already `done`, up to `concurrency` at once; the ratings,
    and whether every answer was reached before a spend cap stopped it, after which
    none starts. A rating the model could not give is kept as an error and left out of
    every rate."""
    judged = {key: dict(value) for key, value in done.items()}
    stopped: list[str] = []
    gate = asyncio.Semaphore(concurrency)

    async def rate_one(key: str, one: Shown) -> None:
        async with gate:
            if stopped:
                return
            try:
                found = await rate(llm, one, judge_model=judge_model, subject=f"p5:{run_id}:{key}")
            except STOPS as error:
                stopped.append(type(error).__name__)
                return
            except LlmError:
                judged[key] = {"error": "judge_failed"}
            else:
                judged[key] = {
                    **_criteria(found.output),
                    "verdict": verdict(found.output),
                    "cost_usd": str(found.cost_usd),
                    "replayed": found.replayed,
                }
        on_each(judged)

    await asyncio.gather(*(rate_one(key, one) for key, one in shown.items() if key not in judged))
    return judged, not stopped


def summary_of(judged: Mapping[str, Mapping[str, Any]], used: Mapping[str, Any]) -> dict[str, Any]:
    """Pass rates over the answers rated, and which of them calibration lets be used."""
    rated = [value for value in judged.values() if "error" not in value]
    total = len(rated)
    return {
        "rated": total,
        "failed": len(judged) - total,
        "verdict": share(sum(value["verdict"] for value in rated), total).as_json(),
        "answers_question": share(
            sum(value["answers_question"] for value in rated), total
        ).as_json(),
        "consistent_with_result": share(
            sum(value["consistent_with_result"] for value in rated), total
        ).as_json(),
        "caveat_missing": share(
            sum(value["caveats"] == "missing" for value in rated), total
        ).as_json(),
        "used": {name: bool(used[name]["used"]) for name in ("verdict", *CRITERIA)},
        "spend_usd": str(sum((Decimal(value["cost_usd"]) for value in rated), Decimal(0))),
    }


def calibrate(max_usd: Decimal) -> int:
    """Each judge rates the 50 labelled answers; its agreement with the labels."""
    labels_doc = _read(LABELS_PATH)
    if labels_doc["rubric"] != RUBRIC_VERSION:
        raise JudgeRefusedError("the labels were made on another rubric")
    labels = {row["label"]: row for row in labels_doc["labels"]}
    questions = _questions("dev")
    answers: dict[str, dict[str, dict[str, Any]]] = {}
    shown: dict[str, Shown] = {}
    for label, row in labels.items():
        if row["run"] not in answers:
            answers[row["run"]] = _answers(row["run"], "dev")
        shown[label] = Shown.from_raw(questions[row["item"]], answers[row["run"]][row["item"]])
    found: dict[str, Any] = {"rubric": RUBRIC_VERSION, "judges": {}}
    if CALIBRATION_PATH.exists() and _read(CALIBRATION_PATH)["rubric"] == RUBRIC_VERSION:
        found = _read(CALIBRATION_PATH)
    for judge_model in sorted(set(JUDGES.values())):
        entry = found["judges"].setdefault(judge_model, {"model": judge_model, "judged": {}})
        if "agreement" in entry:
            continue
        run_id = f"{CAMPAIGN_PREFIX}calibrate_{judge_model}"
        llm, ledger = _judge_llm(judge_model, run_id, max_usd)

        def save(judged: dict[str, dict[str, Any]], entry: dict[str, Any] = entry) -> None:
            entry["judged"] = judged
            _write_json(CALIBRATION_PATH, found)

        judged, finished = asyncio.run(
            rate_each(
                llm,
                shown,
                judge_model=judge_model,
                run_id=run_id,
                done=entry["judged"],
                on_each=save,
                concurrency=CONCURRENCY,
            )
        )
        if not finished:
            print(f"{judge_model}: stopped by a spend cap; run calibrate again to finish")
            return 1
        rated = {label: value for label, value in judged.items() if "error" not in value}
        entry["agreement"] = agreement({label: labels[label] for label in rated}, rated)
        entry["failed"] = len(judged) - len(rated)
        entry["spend_usd"] = str(ledger.totals().run)
        save(judged)
        kappa = entry["agreement"]["verdict"]
        print(
            f"{judge_model}: kappa {kappa['kappa']} on the verdict "
            f"(used: {kappa['used']}); spent ${entry['spend_usd']}"
        )
    return 0


def judge_part(part: str, max_usd: Decimal) -> int:
    """Judge the agent systems' runs of `part` with each run's cross-judge."""
    if not CALIBRATION_PATH.exists():
        raise JudgeRefusedError("calibrate the judges first")
    calibration = _read(CALIBRATION_PATH)
    if calibration["rubric"] != RUBRIC_VERSION:
        raise JudgeRefusedError("the calibration was made on another rubric")
    usable = {
        model: entry["agreement"]
        for model, entry in calibration["judges"].items()
        if "agreement" in entry
        and any(entry["agreement"][name]["used"] for name in ("verdict", *CRITERIA))
    }
    runs = grid_runs(part, versions())
    questions = _questions(part)
    for run in runs:
        meta = run["run"]
        judge_model = JUDGES[meta["model"]]
        if judge_model not in usable:
            print(f"{meta['id']}: its judge, {judge_model}, did not pass calibration")
            continue
        out = JUDGE_DIR / f"{meta['id']}.json"
        doc: dict[str, Any] = {
            "run": meta["id"],
            "judge": judge_model,
            "rubric": RUBRIC_VERSION,
            "part": part,
            "items": {},
        }
        if out.exists() and _read(out)["rubric"] == RUBRIC_VERSION:
            doc = _read(out)
        answers = _answers(meta["id"], part)
        shown = {
            record["id"]: Shown.from_raw(questions[record["id"]], answers[record["id"]])
            for record in run["items"]
            if record["status"] == "answered"
        }
        run_id = f"{CAMPAIGN_PREFIX}judge_{meta['id'].removeprefix(CAMPAIGN_PREFIX)}"
        llm, _ = _judge_llm(judge_model, run_id, max_usd)

        def save(
            judged: dict[str, dict[str, Any]], doc: dict[str, Any] = doc, out: Path = out
        ) -> None:
            doc["items"] = judged
            doc["summary"] = summary_of(judged, usable[doc["judge"]])
            _write_json(out, doc)

        judged, finished = asyncio.run(
            rate_each(
                llm,
                shown,
                judge_model=judge_model,
                run_id=run_id,
                done=doc["items"],
                on_each=save,
                concurrency=CONCURRENCY,
            )
        )
        save(judged)
        if not finished:
            print(f"{meta['id']}: stopped by a spend cap; run judge again to finish")
            return 1
        verdicts = doc["summary"]["verdict"]
        print(f"{meta['id']}: {verdicts['hits']} of {verdicts['total']} answers pass the judge")
    return 0


def run_command(command: Callable[[], int]) -> int:
    """Run a judge command, printing a refusal instead of a trace."""
    try:
        return command()
    except JudgeRefusedError as refusal:
        print(f"refused: {refusal}", file=sys.stderr)
        return 2
