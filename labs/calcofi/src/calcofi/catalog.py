"""Packaged metadata and the location of the local data."""

import csv
import json
import os
from functools import cache
from importlib.resources import files
from pathlib import Path

# Increase this when a change to the preparation or column metadata alters the tables.
PREPARATION_VERSION = 1

_METADATA = files("calcofi") / "metadata"


def data_dir() -> Path:
    """Return the data directory: CALCOFI_DATA_DIR, or `data/` in this lab."""
    if override := os.environ.get("CALCOFI_DATA_DIR"):
        return Path(override)
    return Path(__file__).resolve().parents[2] / "data"


@cache
def dataset_info() -> dict[str, dict]:
    return json.loads((_METADATA / "datasets.json").read_text())


@cache
def columns(dataset: str | None = None) -> list[dict[str, str]]:
    with (_METADATA / "columns.csv").open(encoding="utf-8", newline="") as file:
        rows = list(csv.DictReader(file))
    return [row for row in rows if dataset in (None, row["dataset"])]


def split_source(column: dict[str, str]) -> tuple[str, str]:
    """Split a column's source, such as "Net.csv: Vol", into ("net", "Vol")."""
    file, _, name = column["source"].partition(": ")
    return file.removesuffix(".csv").lower(), name


@cache
def known_issues() -> list[dict]:
    return json.loads((_METADATA / "known_issues.json").read_text())
