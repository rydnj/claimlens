"""The raw DDL and the loader match the CSV headers the pinned Synthea release writes."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from datagen.load import SQL_DIR, check_csv_headers
from datagen.lock import load_csv_headers, load_lock
from datagen.synthea import DatagenError

HEADERS = load_csv_headers()
CREATE_TABLE = re.compile(r"CREATE TABLE raw\.(\w+) \((.*?)\n\);", re.DOTALL)
COPY = re.compile(r"\\set f :csv_dir '(\w+)\.csv'\nCOPY raw\.(\w+) FROM :'f' ")


def _ddl_columns() -> dict[str, list[str]]:
    sql = (SQL_DIR / "10_raw_tables.sql").read_text(encoding="utf-8")
    return {
        table: [line.split()[0] for line in body.strip().splitlines()]
        for table, body in CREATE_TABLE.findall(sql)
    }


def _write_csvs(directory: Path, headers: dict[str, list[str]]) -> None:
    for table, columns in headers.items():
        (directory / f"{table}.csv").write_text(",".join(columns) + "\n", encoding="utf-8")


def test_headers_cover_exactly_the_locked_tables() -> None:
    assert list(HEADERS) == list(load_lock().csv_tables)


def test_raw_ddl_columns_are_the_csv_headers_in_order() -> None:
    columns = _ddl_columns()
    assert sorted(columns) == sorted(HEADERS)
    for table, header in HEADERS.items():
        assert columns[table] == [name.lower() for name in header], table


def test_every_csv_is_copied_into_its_own_table() -> None:
    sql = (SQL_DIR / "11_raw_load.sql").read_text(encoding="utf-8")
    assert sorted(COPY.findall(sql)) == sorted((table, table) for table in HEADERS)


def test_header_check_accepts_the_pinned_headers(tmp_path: Path) -> None:
    _write_csvs(tmp_path, {table: list(columns) for table, columns in HEADERS.items()})
    check_csv_headers(tmp_path, HEADERS)


def test_header_check_rejects_swapped_columns(tmp_path: Path) -> None:
    headers = {table: list(columns) for table, columns in HEADERS.items()}
    headers["claims"][1], headers["claims"][2] = headers["claims"][2], headers["claims"][1]
    _write_csvs(tmp_path, headers)
    with pytest.raises(DatagenError, match=r"claims\.csv header differs .* column 2"):
        check_csv_headers(tmp_path, HEADERS)


def test_header_check_rejects_an_extra_column(tmp_path: Path) -> None:
    headers = {table: list(columns) for table, columns in HEADERS.items()}
    headers["payers"].append("NEW_COLUMN")
    _write_csvs(tmp_path, headers)
    with pytest.raises(DatagenError, match=r"payers\.csv header differs .* column 23"):
        check_csv_headers(tmp_path, HEADERS)


def test_header_check_rejects_a_missing_file(tmp_path: Path) -> None:
    with pytest.raises(DatagenError, match="missing"):
        check_csv_headers(tmp_path, HEADERS)
