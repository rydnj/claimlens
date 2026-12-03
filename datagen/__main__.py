"""Dataset command line: `python -m datagen <command>`.

fetch      download the pinned Synthea jar and verify its size and SHA-256
generate   run Synthea in Docker into data/synthea/runs/<name>
compare    check that two runs wrote byte-identical CSVs (reproducibility)
load       build the database from a run by executing db/sql/*.sql in order, then
           audit, repair and publish the sales cubes when step 42 ran, and
           fingerprint the patients' identifiers when step 70 ran
report     write results/dataset/manifest.json and profile.json from the loaded run
"""

from __future__ import annotations

import argparse
import json
import sys

from datagen.fingerprints import FINGERPRINTS_SQL, build_fingerprint_tables
from datagen.load import load
from datagen.lock import ROOT, load_lock
from datagen.report import write_reports
from datagen.sales_cube import SALES_SQL, build_sales
from datagen.synthea import DatagenError, compare_runs, fetch_jar, generate, load_run

RESULTS_DIR = ROOT / "results" / "dataset"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m datagen", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("fetch", help="download and verify the pinned Synthea jar")
    gen = commands.add_parser("generate", help="run Synthea into data/synthea/runs/<name>")
    gen.add_argument("--run", required=True, help="run name, e.g. pilot-a or full")
    size = gen.add_mutually_exclusive_group(required=True)
    size.add_argument("--pilot", action="store_true", help="use the lock's pilot population")
    size.add_argument("--full", action="store_true", help="use the lock's full population")
    gen.add_argument("--threads", type=int, help="override generate.thread_pool_size")
    cmp = commands.add_parser("compare", help="compare the CSV checksums of two runs")
    cmp.add_argument("first")
    cmp.add_argument("second")
    cmp.add_argument("--record", action="store_true", help="write results/dataset/...json")
    ld = commands.add_parser("load", help="build the database from a generated run")
    ld.add_argument("--run", required=True, help="run name under data/synthea/runs")
    ld.add_argument("--from-step", type=int, default=0, help="start at this file number")
    commands.add_parser("report", help="write the dataset manifest and profile")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    lock = load_lock()
    try:
        if args.command == "fetch":
            downloaded = fetch_jar(lock)
            print("downloaded and verified" if downloaded else "already present and verified")
        elif args.command == "generate":
            population = (
                lock.generation.pilot_population if args.pilot else lock.generation.population
            )
            run_dir = generate(lock, args.run, population, args.threads)
            print(f"wrote {run_dir.relative_to(ROOT)}")
        elif args.command == "compare":
            report = compare_runs(load_run(args.first), load_run(args.second))
            print(json.dumps(report, indent=2))
            if args.record:
                RESULTS_DIR.mkdir(parents=True, exist_ok=True)
                out = RESULTS_DIR / "reproducibility.json"
                out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8", newline="\n")
            return 0 if report["identical"] else 1
        elif args.command == "load":
            timings = load(args.run, args.from_step)
            for name, seconds in timings:
                print(f"{name:28s} {seconds:7.1f} s")
            if any(name == SALES_SQL for name, _ in timings):
                print(f"wrote {build_sales().relative_to(ROOT)}")
            if any(name == FINGERPRINTS_SQL for name, _ in timings):
                print(f"wrote {build_fingerprint_tables().relative_to(ROOT)}")
        elif args.command == "report":
            for path in write_reports():
                print(f"wrote {path.relative_to(ROOT)}")
    except DatagenError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
