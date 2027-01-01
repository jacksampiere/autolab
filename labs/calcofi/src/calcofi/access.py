"""Discover, inspect, and retrieve CalCOFI observations."""

import json
import warnings
from collections.abc import Sequence
from difflib import get_close_matches
from pathlib import Path

import duckdb
import pandas as pd

from calcofi.catalog import (
    PREPARATION_VERSION,
    data_dir,
    dataset_info,
    known_issues,
    split_source,
)
from calcofi.catalog import columns as _dataset_columns


class KnownIssueWarning(UserWarning):
    """Returned rows include measurements with a known issue."""


def _manifest() -> dict:
    path = data_dir() / "prepared" / "manifest.json"
    if not path.exists():
        raise FileNotFoundError(
            f"No prepared data at {path.parent}. "
            "Run `uv run python -m calcofi.prepare`."
        )
    manifest = json.loads(path.read_text())
    if manifest["preparation_version"] != PREPARATION_VERSION:
        raise RuntimeError(
            f"Data at {path.parent} was prepared with version "
            f"{manifest['preparation_version']}, but this code needs version "
            f"{PREPARATION_VERSION}. Run `uv run python -m calcofi.prepare`."
        )
    return manifest


def _check_dataset(dataset: str) -> None:
    if dataset not in dataset_info():
        raise ValueError(
            f"Unknown dataset {dataset!r}. Available: {', '.join(dataset_info())}"
        )


def _check_columns(dataset: str, requested: Sequence[str]) -> None:
    if isinstance(requested, str):
        raise TypeError("columns must be a list of names, not a single string")
    names = [column["column"] for column in _dataset_columns(dataset)]
    for name in requested:
        if name not in names:
            matches = get_close_matches(name.lower(), [n.lower() for n in names])
            hints = [n for n in names if n.lower() in matches]
            hint = f" Did you mean {', '.join(hints)}?" if hints else ""
            raise ValueError(
                f"{dataset} has no column {name!r}.{hint} "
                f"See calcofi.schema({dataset!r})."
            )


def _parquet(dataset: str) -> Path:
    return data_dir() / "prepared" / f"{dataset}.parquet"


def _run(sql: str, dataset: str) -> pd.DataFrame:
    try:
        with duckdb.connect() as db:
            return db.execute(sql, [str(_parquet(dataset))]).df()
    except (duckdb.ProgrammingError, duckdb.DataError) as error:
        raise ValueError(f"Invalid filter or grouping: {error}") from error


def _where(where: str | None) -> str:
    # The newline keeps a trailing SQL comment from hiding the closing parenthesis.
    return f"WHERE ({where}\n)" if where else ""


def datasets() -> pd.DataFrame:
    """List the datasets with their row counts, date ranges, and descriptions."""
    manifest = _manifest()
    date = {"cast": "Date", "bottle": "Date", "zooplankton": "TowStartTime"}
    rows = []
    for name, info in dataset_info().items():
        span = _run(
            f"SELECT min({date[name]})::DATE AS first, max({date[name]})::DATE AS last "
            "FROM read_parquet(?)",
            name,
        ).iloc[0]
        rows.append(
            {
                "dataset": name,
                "rows": manifest["datasets"][name]["rows"],
                "first_date": span["first"].date(),
                "last_date": span["last"].date(),
                "key": info["key"],
                "observation_unit": info["observation_unit"],
                "description": info["description"],
            }
        )
    return pd.DataFrame(rows)


def schema(dataset: str) -> pd.DataFrame:
    """Describe every column: type, unit, availability, source, and quality column."""
    _check_dataset(dataset)
    _manifest()
    table = pd.DataFrame(_dataset_columns(dataset)).drop(columns="dataset")
    counts = ", ".join(f'count("{name}")' for name in table["column"])
    available = _run(f"SELECT {counts} FROM read_parquet(?)", dataset)
    table.insert(3, "non_missing", available.iloc[0].to_numpy())
    return table


def coverage(
    dataset: str,
    columns: Sequence[str],
    by: str | Sequence[str],
    where: str | None = None,
) -> pd.DataFrame:
    """Count rows and non-missing values within groups.

    `by` is one or more column names or SQL expressions, such as `"year(Date)"`.
    Counts include every record type unless `where` restricts them.
    """
    _check_dataset(dataset)
    _check_columns(dataset, columns)
    _manifest()
    by = [by] if isinstance(by, str) else list(by)
    if not by:
        raise ValueError("by needs at least one column or expression")
    groups = ", ".join(f"{expression} AS {_quote(expression)}" for expression in by)
    counts = "".join(f', count("{name}") AS "{name}"' for name in columns)
    positions = ", ".join(str(i + 1) for i in range(len(by)))
    return _run(
        f"SELECT {groups}, count(*) AS rows{counts} FROM read_parquet(?) "
        f"{_where(where)} GROUP BY {positions} ORDER BY {positions}",
        dataset,
    )


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def issues(dataset: str | None = None) -> pd.DataFrame:
    """List known data issues.

    Each issue's `where` is a filter that `query` accepts, so the affected rows can be
    retrieved directly. `columns` is `["*"]` when the whole row is affected.
    """
    if dataset is not None:
        _check_dataset(dataset)
    table = pd.DataFrame(known_issues())
    if dataset is not None:
        table = table[[dataset in affected for affected in table["datasets"]]]
    return table.reset_index(drop=True)


def query(
    dataset: str,
    columns: Sequence[str] | None = None,
    where: str | None = None,
    limit: int | None = None,
) -> pd.DataFrame:
    """Retrieve rows and columns, ordered by the dataset's key.

    `where` is a DuckDB SQL condition on any of the dataset's columns, whether or not
    they are returned. Row identifiers, record types, and the columns listed under
    `accompanied_by` in the schema are always added to the result.

    The `known_issues` column holds the semicolon-separated IDs of issues that affect
    the returned columns in that row, or a missing value. No value is changed and no
    row is dropped. `result.attrs["provenance"]` records how to reproduce the query.
    """
    _check_dataset(dataset)
    if columns is not None:
        _check_columns(dataset, columns)
    if limit is not None and (not isinstance(limit, int) or limit < 0):
        raise ValueError("limit must be a non-negative integer")
    manifest = _manifest()
    info = dataset_info()[dataset]
    selected = _columns_to_return(dataset, columns)

    applicable = [
        issue
        for issue in known_issues()
        if dataset in issue["datasets"]
        and (issue["columns"] == ["*"] or set(issue["columns"]) & set(selected))
    ]
    cases = [
        f"CASE WHEN {issue['where']} THEN '{issue['id']}' END" for issue in applicable
    ]
    flags = f"nullif(concat_ws(';', {', '.join(cases)}), '')" if cases else "NULL"
    result = _run(
        f"SELECT {', '.join(map(_quote, selected))}, "
        f"{flags}::VARCHAR AS known_issues "
        f"FROM read_parquet(?) {_where(where)} ORDER BY {_quote(info['key'])}"
        + (f" LIMIT {limit}" if limit is not None else ""),
        dataset,
    )
    sources_used = {split_source(column)[0] for column in _dataset_columns(dataset)}
    result.attrs["provenance"] = {
        "dataset": dataset,
        "columns": None if columns is None else list(columns),
        "where": where,
        "limit": limit,
        "preparation_version": manifest["preparation_version"],
        "dataset_md5": manifest["datasets"][dataset]["md5"],
        "sources": {
            name: {key: source[key] for key in ("release", "url", "md5")}
            for name, source in manifest["sources"].items()
            if name in sources_used
        },
    }
    _warn_about_issues(result, applicable)
    return result


def _columns_to_return(dataset: str, requested: Sequence[str] | None) -> list[str]:
    details = {column["column"]: column for column in _dataset_columns(dataset)}
    if requested is None:
        return list(details)
    selected = [*dataset_info()[dataset]["always_returned"], *requested]
    for name in requested:
        selected += filter(None, details[name]["accompanied_by"].split(";"))
    return list(dict.fromkeys(selected))


def _warn_about_issues(result: pd.DataFrame, applicable: list[dict]) -> None:
    flagged = result["known_issues"].dropna()
    if flagged.empty:
        return
    counts = flagged.str.split(";").explode().value_counts()
    lines = [
        f"  {issue['id']} ({issue['status']}, {counts[issue['id']]:,} rows): "
        f"{issue['summary']}"
        for issue in applicable
        if issue["id"] in counts
    ]
    warnings.warn(
        f"{len(flagged):,} of {len(result):,} returned rows have known issues:\n"
        + "\n".join(lines),
        KnownIssueWarning,
        stacklevel=3,
    )
