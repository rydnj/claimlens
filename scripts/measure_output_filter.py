"""How long the output filter takes, at its word budget, on text built to be costly to
check (POLICY.md section 8).

    uv run python scripts/measure_output_filter.py

Writes results/perf/output_filter_scan.txt. The filter holds as many fingerprints as the
real one (results/policy/fingerprints.json), so lookups cost what they cost in the
server; the fingerprints themselves are made up, so the run needs no key and no
database. Each time is the best of three runs on the machine the script runs on.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import os
import platform
import time
from pathlib import Path

from mcp_server.policy import output_filter
from mcp_server.policy.output_filter import MAX_SCAN_WORDS, OutputFilter, TooMuchTextError

ROOT = Path(__file__).resolve().parents[1]
REPORT = ROOT / "results" / "policy" / "fingerprints.json"
OUT = ROOT / "results" / "perf" / "output_filter_scan.txt"
KEY = bytes(range(32))
RUNS = 3


def costly_results(words: int) -> dict[str, list[str]]:
    """Results of `words` distinct words each, in the shapes that cost the most."""
    return {
        "one cell of distinct words": [" ".join(f"a{n}" for n in range(words))],
        "one cell of digit words with zeros at both ends": [
            " ".join(f"0{n}0" for n in range(words))
        ],
        "1,000 cells of distinct words": [
            " ".join(f"r{row}w{n}" for n in range(words // 1000)) for row in range(1000)
        ],
    }


def best_time(check: OutputFilter, values: list[str]) -> float:
    times = []
    for _ in range(RUNS):
        start = time.perf_counter()
        with contextlib.suppress(TooMuchTextError):
            check.scan(values)
        times.append(time.perf_counter() - start)
    return min(times)


def main() -> None:
    kinds = json.loads(REPORT.read_text("utf-8"))["kinds"]
    count = sum(kind["fingerprints"] for kind in kinds.values())
    made_up = {
        output_filter.fingerprint(KEY, f"identifier{n}"): frozenset({"name"}) for n in range(count)
    }
    check = OutputFilter(KEY, made_up)
    lines = [
        "Output filter cost at its word budget (scripts/measure_output_filter.py)",
        f"date: {dt.date.today().isoformat()}",
        f"python: {platform.python_version()}, {platform.machine()}, {os.cpu_count()} logical CPUs",
        f"fingerprints: {count:,} (as many as results/policy/fingerprints.json)",
        f"budget: MAX_SCAN_WORDS = {MAX_SCAN_WORDS:,} words",
        "",
    ]
    for label, values in costly_results(MAX_SCAN_WORDS).items():
        seconds = best_time(check, values)
        per_word = seconds / MAX_SCAN_WORDS * 1e6
        lines.append(f"checked, {label}: {seconds:.2f} s ({per_word:.1f} us a word)")
    over = [" ".join("x" for _ in range(1_000_000))]  # 2 MB, the executor's byte limit
    lines.append(f"refused, one cell of 1,000,000 words: {best_time(check, over):.2f} s")
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
