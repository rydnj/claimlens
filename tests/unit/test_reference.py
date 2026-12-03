"""Town populations are read from the jar's demographics file for the generated state."""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from datagen.reference import DEMOGRAPHICS_ENTRY, demographics_rows
from datagen.synthea import DatagenError

SAMPLE = (
    ",ID,COUNTY,NAME,STNAME,POPESTIMATE2015,CTYNAME,TOT_POP\n"
    "0,1,1,Nantucket,Massachusetts,11000.0,Nantucket County,10925\n"
    "1,2,2,Boston,Massachusetts,667137,Suffolk County,778121\n"
    "2,3,3,Providence,Rhode Island,179219,Providence County,626667\n"
)


def _fake_jar(tmp_path: Path) -> Path:
    jar = tmp_path / "fake.jar"
    with zipfile.ZipFile(jar, "w") as archive:
        archive.writestr(DEMOGRAPHICS_ENTRY, SAMPLE)
    return jar


def test_rows_are_filtered_to_the_state_with_town_populations(tmp_path: Path) -> None:
    rows = demographics_rows(_fake_jar(tmp_path), "Massachusetts")
    # The town estimate, not the county total that TOT_POP repeats on every town row.
    assert rows == [("Nantucket County", "Nantucket", 11000), ("Suffolk County", "Boston", 667137)]


def test_a_state_with_no_towns_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(DatagenError, match="no towns"):
        demographics_rows(_fake_jar(tmp_path), "Vermont")
