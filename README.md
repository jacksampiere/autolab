# AutoLab

Public scientific archives contain decades of observations collected to answer questions that represent only a fraction of what those data might reveal. AutoLab explores whether autonomous AI agents can uncover overlooked patterns, generate novel hypotheses, and advance our understanding of the systems those observations describe.

## Organization

- `labs/`: one directory per lab, each an independent scientific investigation
- `libs/autolab/`: shared package for reusable research infrastructure
- `scripts/`: repository development scripts

This repository has the code: agents, prompts, and data tools. What the agents produce
is kept in a separate private repository while it is being reviewed.

Each lab and package is a separate Python project with its own
`pyproject.toml`, `uv.lock`, and `.venv`, so labs can use different
dependency versions. The root project holds only shared development tooling.

Labs that use `autolab` pin a tagged release, so later changes to it do not affect
them. See the [autolab README](libs/autolab/README.md) for pinning a release, testing
local changes, and publishing a new version.

## Labs

| Lab | Status |
|-----|--------|
| [calcofi](labs/calcofi/) | Data environment and research agent ready |

## Setup

Install [uv](https://docs.astral.sh/uv/getting-started/installation/), then run from
the repository root:

```shell
uv sync
uv run pre-commit install
./scripts/each.sh uv sync
```

## Common commands

From the repository root:

| Task | Command |
|------|---------|
| Lint | `uv run ruff check .` |
| Format | `uv run ruff format .` |
| Test all projects | `./scripts/each.sh uv run pytest` |

From a project directory, such as `labs/calcofi/`:

| Task | Command |
|------|---------|
| Install | `uv sync` |
| Test | `uv run pytest` |
| Add a dependency | `uv add <package>` |
