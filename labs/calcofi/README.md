# calcofi

An investigation of CalCOFI's long-running surveys of the California Current. The
surveys offer a view of how an ocean ecosystem changes across seasons, decades,
locations, and depths. The specific research questions remain open.

The data environment and the [research agent](docs/agent.md) are ready. No findings
have been published yet.

## Set up

You need [uv](https://docs.astral.sh/uv/getting-started/installation/) and about 250 MB
of free disk space for the data. From the repository root:

```shell
cd labs/calcofi
uv sync
uv run python -m calcofi.prepare
uv run pytest
```

`prepare` does the following:

1. Downloads six source files (212 MB) to `data/raw/`. Files already there are reused.
2. Checks each file against the MD5 checksum pinned in
   [prepare.py](src/calcofi/prepare.py). It stops on a mismatch and never substitutes
   another release.
3. Writes three Parquet tables (31 MB) and a manifest to `data/prepared/`.

With the data prepared, no tests should be skipped.

To keep the data somewhere else, set `CALCOFI_DATA_DIR` to an absolute path for every
command:

```shell
export CALCOFI_DATA_DIR=/path/to/calcofi-data
```

### Restore the source files from a backup

The source URLs are not versioned, so a pinned file may stop being available. Keep a
copy of `data/raw/`. To restore it, copy the files into an empty `data/raw/`, or
`$CALCOFI_DATA_DIR/raw/`, without renaming them:

```shell
mkdir -p data/raw
cp /path/to/backup/*.csv data/raw/
uv run python -m calcofi.prepare
```

Restored files go through the same checksum check, and nothing is downloaded when all
six are present.

## Use the data

```python
import calcofi

calcofi.datasets()  # what is available
calcofi.schema("bottle")  # columns, units, and how many values are present
calcofi.issues("bottle")  # known data problems

calcofi.coverage("bottle", ["Salnty", "ChlorA"], by=["year(Date)", "RecInd"])

calcofi.query(
    "bottle",
    columns=["Depthm", "T_degC", "Salnty"],
    where="Cruise = '199504' AND Rpt_Line = 93.3 AND Depthm <= 20",
    limit=10,
)
```

New to the data? Start with [docs/data.md](docs/data.md). It explains what CalCOFI
measures, how to read the tables, and what to watch for.

## Run the research agent

[docs/agent.md](docs/agent.md) explains how to run investigations, have a finding
independently reviewed, and save the results.

## Test

`uv run pytest` needs no network. Checks of the full data are skipped until it has been
prepared.

## Change the source release

Review what changed, then update `SOURCES` in
[prepare.py](src/calcofi/prepare.py), the row counts in
[known_issues.json](src/calcofi/metadata/known_issues.json), and `docs/data.md`.
Increase `PREPARATION_VERSION` in [catalog.py](src/calcofi/catalog.py), so that tables
prepared from the old release are rejected. Then move the old files out of `data/raw/`
and prepare again.

## Why these source files

The same data is published in several forms. This lab uses the providers' original
files because the alternatives are less suited to repeated local analysis:

- [NOAA's ERDDAP server](https://coastwatch.pfeg.noaa.gov/erddap/) supports filtered
  requests but limits how many can be made in a short time.
- The [CalCOFI integrated database](https://calcofi.io/datasets/release/) is versioned,
  but its main table leaves out interpolated bottle records and averages some duplicate
  bottles.
