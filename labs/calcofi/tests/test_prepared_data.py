"""Checks of the real prepared data. Skipped where it has not been prepared."""

import duckdb
import pytest

import calcofi
from calcofi.catalog import data_dir, known_issues
from calcofi.prepare import SOURCES

pytestmark = [
    pytest.mark.skipif(
        not (data_dir() / "prepared" / "manifest.json").exists(),
        reason="run `uv run python -m calcofi.prepare` first",
    ),
    pytest.mark.filterwarnings("ignore::calcofi.KnownIssueWarning"),
]


@pytest.mark.parametrize("issue", known_issues(), ids=lambda issue: issue["id"])
def test_issue_matches_the_documented_rows(issue):
    for dataset, expected in issue["datasets"].items():
        columns = None if issue["columns"] == ["*"] else issue["columns"]
        result = calcofi.query(dataset, columns, where=issue["where"])
        assert len(result) == expected
        assert all(issue["id"] in ids.split(";") for ids in result["known_issues"])


def test_record_types():
    counts = calcofi.coverage("bottle", [], "RecInd").set_index("RecInd")["rows"]
    assert counts.to_dict() == {3: 474987, 4: 2, 5: 81177, 6: 4202, 7: 335003}


@pytest.mark.parametrize(
    ("dataset", "source", "key"),
    [
        ("cast", "cast", "Cst_Cnt"),
        ("bottle", "bottle", "Btl_Cnt"),
        ("zooplankton", "net", "NetId"),
    ],
)
def test_every_value_equals_the_source(dataset, source, key):
    """Compare every column of every row with the original CSV text."""
    pinned = SOURCES[source]
    schema = calcofi.schema(dataset)
    own = schema[schema["source"].str.startswith(source.capitalize() + ".csv")]
    checks = []
    for column in own.itertuples():
        original = f'raw."{column.source.partition(": ")[2]}"'
        if column.type == "DATE":
            original = f"strptime({original}, '%m/%d/%Y')"
        checks.append(
            f'count(*) FILTER (tidy."{column.column}" IS DISTINCT FROM '
            f'{original}::{column.type}) AS "{column.column}"'
        )
    with duckdb.connect() as db:
        differences = db.execute(
            f"SELECT count(*) AS n, {', '.join(checks)} FROM read_parquet(?) AS tidy "
            "FULL JOIN read_csv(?, header = true, all_varchar = true, "
            f"encoding = '{pinned.encoding}') AS raw "
            f'ON tidy."{key}"::VARCHAR = raw."{key}"',
            [
                str(data_dir() / "prepared" / f"{dataset}.parquet"),
                str(data_dir() / "raw" / pinned.filename),
            ],
        ).df()
    assert differences.pop("n").item() == calcofi.query(dataset, [key]).shape[0]
    assert differences.iloc[0].sum() == 0
