# calcofi

An investigation of CalCOFI's surveys, which have measured the ocean off California since
1949. The research questions are open, and no findings have been published yet.

| Read | To |
|---|---|
| [docs/agent.md](docs/agent.md) | Run the research agent; has the full workflow |
| [docs/findings.md](docs/findings.md) | Understand how results are saved and reviewed |
| [docs/data.md](docs/data.md) | Learn what the data mean; the agent reads this too |

## Set up the data

You need [uv](https://docs.astral.sh/uv/getting-started/installation/) and about 250 MB
of disk space. From the repository root:

```shell
cd labs/calcofi
uv sync
uv run python -m calcofi.prepare
uv run pytest
```

`prepare` downloads the source files to `data/raw/`, checks them against pinned
checksums, and writes three tables to `data/prepared/`. To keep the data elsewhere, set
`CALCOFI_DATA_DIR` to an absolute path.

Tests need no network and make no paid calls. Those that need the prepared data or the
agent's container image are skipped until these exist.

## Use the data

```python
import calcofi

calcofi.datasets()  # what is available
calcofi.query("bottle", columns=["Depthm", "T_degC"], where="Cruise = '199504'")
```

## Maintain the data

**Back up `data/raw/`.** The source URLs are not versioned, so the pinned files could
disappear. To restore them, copy them back without renaming and run `prepare` again.

**To move to a new source release:**

1. Update `SOURCES` in [prepare.py](src/calcofi/prepare.py), the row counts in
   [known_issues.json](src/calcofi/metadata/known_issues.json), and `docs/data.md`.
2. Increase `PREPARATION_VERSION` in [catalog.py](src/calcofi/catalog.py), so that old
   tables are rejected.
3. Move the old files out of `data/raw/` and run `prepare` again.

**Why these files:** [NOAA's ERDDAP server](https://coastwatch.pfeg.noaa.gov/erddap/)
limits frequent requests, and the
[CalCOFI integrated database](https://calcofi.io/datasets/release/) leaves out
interpolated bottle records and averages some duplicates.
