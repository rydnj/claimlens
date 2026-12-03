"""Fetch the pinned Synthea jar, run it in Docker, and checksum the CSVs it writes."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import time
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from datagen.lock import CHUNK_BYTES, ROOT, SyntheaLock, sha256_file

SYNTHEA_DIR = ROOT / "data" / "synthea"
JAR_PATH = SYNTHEA_DIR / "synthea-with-dependencies.jar"
RUNS_DIR = SYNTHEA_DIR / "runs"
CONTAINER_RUNS_DIR = "/work/runs"
RUN_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,40}$")
DOWNLOAD_TIMEOUT_S = 120


class DatagenError(RuntimeError):
    """A data-generation step failed one of its checks."""


def verify_jar(lock: SyntheaLock, jar: Path = JAR_PATH) -> None:
    """Fail unless the jar has exactly the pinned size and SHA-256."""
    if not jar.is_file():
        raise DatagenError(f"{jar} is missing; run `python -m datagen fetch`")
    size = jar.stat().st_size
    if size != lock.synthea.jar_bytes:
        raise DatagenError(f"{jar.name} is {size} bytes; the lock pins {lock.synthea.jar_bytes}")
    digest = sha256_file(jar)
    if digest != lock.synthea.jar_sha256:
        raise DatagenError(f"{jar.name} has SHA-256 {digest}; the lock pins another")


def fetch_jar(lock: SyntheaLock, jar: Path = JAR_PATH) -> bool:
    """Download the pinned jar unless a verified copy exists. Returns True if downloaded."""
    if jar.is_file():
        verify_jar(lock, jar)
        return False
    jar.parent.mkdir(parents=True, exist_ok=True)
    partial = jar.with_name(jar.name + ".part")
    # The URL comes from the committed lock and the model requires https://.
    with (
        urllib.request.urlopen(lock.synthea.jar_url, timeout=DOWNLOAD_TIMEOUT_S) as response,  # noqa: S310
        partial.open("wb") as out,
    ):
        shutil.copyfileobj(response, out, CHUNK_BYTES)
    try:
        verify_jar(lock, partial)
    except DatagenError:
        partial.unlink()
        raise
    partial.replace(jar)
    return True


def synthea_args(
    lock: SyntheaLock, run_name: str, population: int, threads: int | None = None
) -> list[str]:
    """Synthea command-line arguments for one run (the properties file holds the rest)."""
    gen = lock.generation
    args = [
        "-s",
        str(gen.seed),
        "-cs",
        str(gen.clinician_seed),
        "-p",
        str(population),
        "-r",
        gen.reference_date.strftime("%Y%m%d"),
        "-e",
        gen.end_date.strftime("%Y%m%d"),
        f"--exporter.baseDirectory={CONTAINER_RUNS_DIR}/{run_name}",
    ]
    if threads is not None:
        args.append(f"--generate.thread_pool_size={threads}")
    args.append(gen.state)
    return args


def csv_checksums(csv_dir: Path) -> dict[str, dict[str, Any]]:
    """SHA-256, size and data-row count of every CSV, keyed by table name.

    Synthea strips commas and line breaks from values instead of quoting them,
    so data rows are newline-terminated lines after the header.
    """
    files: dict[str, dict[str, Any]] = {}
    for path in sorted(csv_dir.glob("*.csv")):
        digest = hashlib.sha256()
        newlines = 0
        with path.open("rb") as handle:
            while chunk := handle.read(CHUNK_BYTES):
                digest.update(chunk)
                newlines += chunk.count(b"\n")
        files[path.stem] = {
            "sha256": digest.hexdigest(),
            "bytes": path.stat().st_size,
            "rows": max(newlines - 1, 0),
        }
    return files


def generate(lock: SyntheaLock, run_name: str, population: int, threads: int | None = None) -> Path:
    """Run Synthea once into data/synthea/runs/<run_name> and record run.json."""
    if not RUN_NAME.match(run_name):
        raise DatagenError("run names are lower-case letters, digits and hyphens")
    run_dir = RUNS_DIR / run_name
    if run_dir.exists():
        raise DatagenError(f"{run_dir} already exists; delete it or choose another --run")
    verify_jar(lock)
    docker = shutil.which("docker")
    if docker is None:
        raise DatagenError("docker is not on PATH")
    args = synthea_args(lock, run_name, population, threads)
    run_dir.mkdir(parents=True)
    log_path = run_dir / "synthea.log"
    started = datetime.now(UTC)
    clock = time.monotonic()
    with log_path.open("w", encoding="utf-8") as log:
        done = subprocess.run(  # noqa: S603 - fixed argv from the lock, no shell
            [docker, "compose", "run", "--rm", "synthea", *args],
            cwd=ROOT,
            stdout=log,
            stderr=subprocess.STDOUT,
            check=False,
        )
    seconds = round(time.monotonic() - clock, 1)
    if done.returncode != 0:
        raise DatagenError(f"synthea exited with {done.returncode}; see {log_path}")
    files = csv_checksums(run_dir / "csv")
    missing = sorted(set(lock.csv_tables) - set(files))
    if missing:
        raise DatagenError(f"synthea did not write {', '.join(missing)}; see {log_path}")
    record = {
        "run": run_name,
        "population": population,
        "threads": threads if threads is not None else "properties",
        "synthea_args": args,
        "started_utc": started.isoformat(timespec="seconds"),
        "seconds": seconds,
        "files": files,
    }
    (run_dir / "run.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    return run_dir


def load_run(run_name: str) -> dict[str, Any]:
    path = RUNS_DIR / run_name / "run.json"
    if not path.is_file():
        raise DatagenError(f"{path} is missing; generate the run first")
    record: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return record


def compare_runs(first: dict[str, Any], second: dict[str, Any]) -> dict[str, Any]:
    """Compare two runs' CSV checksums table by table."""
    tables = sorted(set(first["files"]) | set(second["files"]))
    per_table = {
        table: first["files"].get(table, {}).get("sha256")
        == second["files"].get(table, {}).get("sha256")
        for table in tables
    }
    return {
        "runs": [first["run"], second["run"]],
        "synthea_args": [first["synthea_args"], second["synthea_args"]],
        "identical": all(per_table.values()),
        "tables": per_table,
    }
