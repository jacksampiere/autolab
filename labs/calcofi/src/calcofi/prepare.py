"""Download the pinned source files and build the local Parquet tables.

Run with `uv run python -m calcofi.prepare`. Researchers never need to run this
themselves: they only read the prepared tables.
"""

import hashlib
import json
import shutil
import urllib.request
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

import duckdb

from calcofi.catalog import (
    PREPARATION_VERSION,
    columns,
    data_dir,
    dataset_info,
    split_source,
)

MIRROR = "https://storage.googleapis.com/calcofi-files-public/_sync"
BOTTLE_RELEASE = "CalCOFI_Database_194903-202105_csv_16October2023"
SWFSC_RELEASE = "SWFSC dbo export, 19 December 2026"


class SourceError(RuntimeError):
    """A source file is unavailable or differs from the pinned release."""


@dataclass(frozen=True)
class Source:
    filename: str
    url: str
    md5: str
    release: str
    encoding: str = "utf-8"


# The mirror's URLs are not versioned, so the checksum is what identifies a release.
SOURCES = {
    "bottle": Source(
        "194903-202105_Bottle.csv",
        f"{MIRROR}/calcofi/bottle/{BOTTLE_RELEASE}/194903-202105_Bottle.csv",
        "5e4609d5e0a5d5edda9089e0b8a3ce06",
        BOTTLE_RELEASE,
        "latin-1",
    ),
    "cast": Source(
        "194903-202105_Cast.csv",
        f"{MIRROR}/calcofi/bottle/{BOTTLE_RELEASE}/194903-202105_Cast.csv",
        "eff9759e2d8aad027b7f7eb5a6875584",
        BOTTLE_RELEASE,
    ),
    "net": Source(
        "Net.csv",
        f"{MIRROR}/swfsc/ichthyo/dbo/Net.csv",
        "b208331f5273be83a136b6a059d46fbf",
        SWFSC_RELEASE,
    ),
    "tow": Source(
        "Tow.csv",
        f"{MIRROR}/swfsc/ichthyo/dbo/Tow.csv",
        "ac1011208c4c357be4bc0a62825c134d",
        SWFSC_RELEASE,
    ),
    "station": Source(
        "Station.csv",
        f"{MIRROR}/swfsc/ichthyo/dbo/Station.csv",
        "408223af664d212727adcf534b502331",
        SWFSC_RELEASE,
    ),
    "cruise": Source(
        "Cruise.csv",
        f"{MIRROR}/swfsc/ichthyo/dbo/Cruise.csv",
        "c8d902f63950916d0e3ca3e32bd8ece2",
        SWFSC_RELEASE,
    ),
}

# How each dataset is assembled. Every join is many-to-one from the dataset's rows.
FROM = {
    "cast": '"cast"',
    "bottle": 'bottle LEFT JOIN "cast" USING (Cst_Cnt)',
    "zooplankton": (
        "net LEFT JOIN tow USING (TowId) LEFT JOIN station USING (StationId) "
        "LEFT JOIN cruise USING (CruiseId)"
    ),
}


def file_md5(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "md5").hexdigest()


def fetch(source: Source, raw_dir: Path) -> Path:
    """Return the verified local file, downloading it only if it is absent."""
    path = raw_dir / source.filename
    if path.exists():
        if file_md5(path) != source.md5:
            raise SourceError(
                f"{path} does not match the pinned checksum {source.md5}. "
                "Move it aside before preparing again."
            )
        return path

    print(f"Downloading {source.url}")
    partial = path.with_name(path.name + ".part")
    try:
        with (
            urllib.request.urlopen(source.url, timeout=60) as response,
            partial.open("wb") as file,
        ):
            shutil.copyfileobj(response, file)
    except OSError as error:
        partial.unlink(missing_ok=True)
        raise SourceError(f"Could not download {source.url}: {error}") from error
    found = file_md5(partial)
    if found != source.md5:
        partial.unlink()
        raise SourceError(
            f"The download of {source.url} does not match the pinned release "
            f"{source.release}: expected MD5 {source.md5}, found {found}. Nothing was "
            "kept. Try again in case the download was incomplete. If it fails the same "
            f"way, the file has changed upstream: restore {source.filename} from a "
            f"backup to {raw_dir}."
        )
    partial.replace(path)
    return path


def select_expression(column: dict[str, str]) -> str:
    """Return SQL that converts one source column to its documented type."""
    name = f'"{column["column"]}"'
    if column["column"] == "datetime_utc":
        return f'"cast".Date::DATE + "cast".Time::TIME AS {name}'
    table, source_column = split_source(column)
    source = f'"{table}"."{source_column}"'
    if column["type"] == "TIMESTAMP":
        return f"timezone('UTC', {source}::TIMESTAMPTZ) AS {name}"
    if column["type"] == "VARCHAR":
        return f"{source} AS {name}"
    return f"{source}::{column['type']} AS {name}"


def load_source(db: duckdb.DuckDBPyConnection, name: str, path: Path) -> None:
    """Load one CSV as text and check that it has the columns we expect."""
    # Dates are ISO after this step so that every later cast is strict.
    dates = (
        " REPLACE (strftime(strptime(Date, '%m/%d/%Y'), '%Y-%m-%d') AS Date)"
        if name == "cast"
        else ""
    )
    encoding = SOURCES[name].encoding
    db.execute(
        f'CREATE TABLE "{name}" AS SELECT *{dates} FROM read_csv(?, '
        f"header = true, all_varchar = true, encoding = '{encoding}')",
        [str(path)],
    )
    found = {row[0] for row in db.execute(f'DESCRIBE "{name}"').fetchall()}
    expected = {
        source_column
        for table, source_column in map(split_source, columns())
        if table == name
    }
    if missing := expected - found:
        raise SourceError(f"{path} is missing expected columns: {sorted(missing)}")


def build(paths: dict[str, Path], output_dir: Path) -> dict[str, int]:
    """Write one Parquet file per dataset and return the row counts."""
    output_dir.mkdir(parents=True, exist_ok=True)
    rows = {}
    with duckdb.connect() as db:
        for name, path in paths.items():
            load_source(db, name, path)
        for dataset, info in dataset_info().items():
            selected = ", ".join(map(select_expression, columns(dataset)))
            partial = output_dir / f"{dataset}.parquet.part"
            db.execute(
                f"COPY (SELECT {selected} FROM {FROM[dataset]} "
                f'ORDER BY "{info["key"]}") '
                f"TO '{str(partial).replace("'", "''")}' "
                "(FORMAT parquet, COMPRESSION zstd)"
            )
            total, unique = db.execute(
                f'SELECT count(*), count(DISTINCT "{info["key"]}") '
                "FROM read_parquet(?)",
                [str(partial)],
            ).fetchall()[0]
            base = {"zooplankton": "net"}.get(dataset, dataset)
            expected = db.execute(f'SELECT count(*) FROM "{base}"').fetchall()[0][0]
            if not total == unique == expected:
                partial.unlink()
                raise SourceError(
                    f"{dataset}: {expected} source rows became {total} rows with "
                    f"{unique} unique keys"
                )
            partial.replace(output_dir / f"{dataset}.parquet")
            rows[dataset] = total
    return rows


def prepare() -> None:
    raw_dir = data_dir() / "raw"
    output_dir = data_dir() / "prepared"
    raw_dir.mkdir(parents=True, exist_ok=True)
    paths = {name: fetch(source, raw_dir) for name, source in SOURCES.items()}

    # Without a manifest the tables are treated as unprepared, so an interrupted
    # build is never mistaken for a complete one.
    manifest_path = output_dir / "manifest.json"
    manifest_path.unlink(missing_ok=True)
    rows = build(paths, output_dir)
    manifest = {
        "preparation_version": PREPARATION_VERSION,
        "prepared_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "duckdb_version": duckdb.__version__,
        "sources": {
            name: asdict(source)
            | {
                "bytes": paths[name].stat().st_size,
                "retrieved_at": datetime.fromtimestamp(
                    paths[name].stat().st_mtime, UTC
                ).isoformat(timespec="seconds"),
            }
            for name, source in SOURCES.items()
        },
        "datasets": {
            name: {
                "rows": count,
                "md5": file_md5(output_dir / f"{name}.parquet"),
            }
            for name, count in rows.items()
        },
    }
    partial = manifest_path.with_name("manifest.json.part")
    partial.write_text(json.dumps(manifest, indent=2) + "\n")
    partial.replace(manifest_path)
    for name, count in rows.items():
        print(f"{name}: {count:,} rows")


if __name__ == "__main__":
    prepare()
