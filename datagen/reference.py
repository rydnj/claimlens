"""Reference data that ships inside the pinned Synthea jar.

Synthea draws each patient's town from `geography/demographics.csv` in its jar. The
analyst view merges counties under 20,000 residents (POLICY.md section 4), and the
population behind that rule comes from the same file, so the rule and the generator
agree on who lives where.
"""

from __future__ import annotations

import csv
import io
import zipfile
from pathlib import Path

from datagen.lock import SyntheaLock
from datagen.synthea import JAR_PATH, DatagenError, verify_jar

DEMOGRAPHICS_ENTRY = "geography/demographics.csv"
DEMOGRAPHICS_COLUMNS = ("county", "town", "population")


def demographics_rows(archive: Path, state: str) -> list[tuple[str, str, int]]:
    """(county, town, 2015 population estimate) for every town of `state` in the archive."""
    with zipfile.ZipFile(archive) as jar, jar.open(DEMOGRAPHICS_ENTRY) as handle:
        reader = csv.DictReader(io.TextIOWrapper(handle, encoding="utf-8", newline=""))
        rows = [
            (row["CTYNAME"], row["NAME"], int(float(row["POPESTIMATE2015"])))
            for row in reader
            if row["STNAME"] == state
        ]
    if not rows:
        raise DatagenError(f"{DEMOGRAPHICS_ENTRY} has no towns for {state}")
    return rows


def extract_demographics(lock: SyntheaLock, out_path: Path, jar: Path = JAR_PATH) -> int:
    """Verify the jar, then write the state's towns as county,town,population; return rows."""
    verify_jar(lock, jar)
    rows = demographics_rows(jar, lock.generation.state)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8", newline="") as out:
        writer = csv.writer(out, lineterminator="\n")
        writer.writerow(DEMOGRAPHICS_COLUMNS)
        writer.writerows(rows)
    return len(rows)
