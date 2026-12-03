"""The pinned Synthea run: generator release, runtime image and generation arguments.

`datagen/synthea.lock.json` is the single record of how the dataset was made.
`datagen/synthea.properties` holds Synthea's own settings, and the lock stores its
SHA-256, so changing a setting means deliberately updating the lock as well.
`datagen/csv_headers.json` is the exact header line of every CSV the pinned release
writes; the raw DDL and the loader are both checked against it.
"""

from __future__ import annotations

import hashlib
from datetime import date
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

ROOT = Path(__file__).resolve().parents[1]
LOCK_PATH = ROOT / "datagen" / "synthea.lock.json"
PROPERTIES_PATH = ROOT / "datagen" / "synthea.properties"
CSV_HEADERS_PATH = ROOT / "datagen" / "csv_headers.json"

_HEADERS = TypeAdapter(dict[str, tuple[str, ...]])

SHA256_HEX = r"^[0-9a-f]{64}$"
CHUNK_BYTES = 1 << 20


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class SyntheaPin(_Frozen):
    """The Synthea release jar, pinned by size and SHA-256."""

    version: str
    tag_commit: str = Field(pattern=r"^[0-9a-f]{40}$")
    jar_url: str = Field(pattern=r"^https://")
    jar_bytes: int = Field(gt=0)
    jar_sha256: str = Field(pattern=SHA256_HEX)


class RuntimePin(_Frozen):
    """The Java image Synthea runs on (the same digest as docker-compose.yml)."""

    image: str = Field(pattern=r"@sha256:[0-9a-f]{64}$")
    java_version: str


class Generation(_Frozen):
    """Command-line arguments that, with the properties file, fix the output."""

    state: str
    seed: int
    clinician_seed: int
    reference_date: date
    end_date: date
    population: int = Field(gt=0)
    pilot_population: int = Field(gt=0)


class SyntheaLock(_Frozen):
    synthea: SyntheaPin
    runtime: RuntimePin
    generation: Generation
    properties_sha256: str = Field(pattern=SHA256_HEX)
    csv_tables: tuple[str, ...] = Field(min_length=1)


def load_lock(path: Path = LOCK_PATH) -> SyntheaLock:
    return SyntheaLock.model_validate_json(path.read_text(encoding="utf-8"))


def load_csv_headers(path: Path = CSV_HEADERS_PATH) -> dict[str, tuple[str, ...]]:
    """Table name to the exact CSV header columns, in file order."""
    return _HEADERS.validate_json(path.read_text(encoding="utf-8"))


def read_properties(path: Path = PROPERTIES_PATH) -> dict[str, str]:
    """Parse the simple `key = value` subset of the Java properties format we use."""
    settings: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith(("#", "!")):
            continue
        key, sep, value = line.partition("=")
        if sep:
            settings[key.strip()] = value.strip()
    return settings


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(CHUNK_BYTES):
            digest.update(chunk)
    return digest.hexdigest()
