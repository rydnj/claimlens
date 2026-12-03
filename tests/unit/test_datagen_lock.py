"""The Synthea pin is internally consistent and matches the compose file."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from datagen.lock import PROPERTIES_PATH, ROOT, load_lock, read_properties, sha256_file
from datagen.synthea import compare_runs, csv_checksums, synthea_args

LOCK = load_lock()


def _compose_service(name: str) -> dict[str, Any]:
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    service: dict[str, Any] = compose["services"][name]
    return service


def test_lock_pins_the_release_jar() -> None:
    assert LOCK.synthea.version == "v4.0.0"
    assert LOCK.synthea.jar_url.endswith("/v4.0.0/synthea-with-dependencies.jar")


def test_properties_hash_matches_the_lock() -> None:
    assert sha256_file(PROPERTIES_PATH) == LOCK.properties_sha256


def test_properties_export_exactly_the_lock_tables_single_threaded() -> None:
    settings = read_properties()
    included = settings["exporter.csv.included_files"].split(",")
    assert included == [f"{table}.csv" for table in LOCK.csv_tables]
    # Synthea ignores both lists if both are set, and the jar's default sets excluded_files.
    assert settings["exporter.csv.excluded_files"] == ""
    assert settings["generate.thread_pool_size"] == "1"
    assert settings["exporter.fhir.export"] == "false"


def test_compose_runs_synthea_on_the_locked_image_in_utc() -> None:
    synthea = _compose_service("synthea")
    assert synthea["image"] == LOCK.runtime.image
    assert "-Duser.timezone=UTC" in synthea["entrypoint"]


def test_compose_pins_postgres_by_digest_on_localhost() -> None:
    postgres = _compose_service("postgres")
    assert "@sha256:" in postgres["image"]
    assert all(port.startswith("127.0.0.1:") for port in postgres["ports"])


def test_synthea_args_carry_seeds_dates_and_run_directory() -> None:
    args = synthea_args(LOCK, "pilot-a", 1000)
    assert args[:10] == [
        "-s",
        "20261201",
        "-cs",
        "20261201",
        "-p",
        "1000",
        "-r",
        "20261201",
        "-e",
        "20261201",
    ]
    assert args[10] == "--exporter.baseDirectory=/work/runs/pilot-a"
    assert args[-1] == "Massachusetts"
    assert "--generate.thread_pool_size=8" in synthea_args(LOCK, "full", 10, threads=8)


def test_csv_checksums_count_data_rows(tmp_path: Path) -> None:
    content = b"Id,NAME\na,One\nb,Two\n"
    (tmp_path / "payers.csv").write_bytes(content)
    files = csv_checksums(tmp_path)
    assert files["payers"]["rows"] == 2
    assert files["payers"]["bytes"] == len(content)


def test_compare_runs_flags_any_differing_table() -> None:
    first = {"run": "a", "synthea_args": [], "files": {"x": {"sha256": "1"}, "y": {"sha256": "2"}}}
    second = {"run": "b", "synthea_args": [], "files": {"x": {"sha256": "1"}, "y": {"sha256": "3"}}}
    report = compare_runs(first, second)
    assert report["identical"] is False
    assert report["tables"] == {"x": True, "y": False}
