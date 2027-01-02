# AutoLab

Public scientific archives contain decades of observations collected to answer questions that represent only a fraction of what those data might reveal. AutoLab explores whether autonomous AI agents can uncover overlooked patterns, generate novel hypotheses, and advance our understanding of the systems those observations describe.

## Structure and boundaries

- `labs/<name>/`: independent investigations. Each owns its scientific code,
  dataset access, prompts, tools, experiments, and research documentation.
- `libs/autolab/`: shared research infrastructure.
- `scripts/each.sh`: runs a command in every project.

Labs may depend on `autolab`. `autolab` must not reference any lab,
and labs must not depend on each other.

## Dependencies

- Each project has its own `pyproject.toml`, `uv.lock`, and `.venv`. This is
  deliberately not a uv workspace, so labs can use conflicting versions.
- Run `uv add <package>` or `uv add --dev <package>` from the directory of the project
  that uses it. The root `pyproject.toml` is only for repository-wide tooling.
- Labs that use `autolab` must pin a release tag (`autolab-vX.Y.Z`). Never commit a
  path or editable dependency on it.
- To test uncommitted `autolab` changes in a lab, run
  `uv run --with-editable ../../libs/autolab <command>` from the lab's directory.
- Record notable `autolab` changes under "Unreleased" in its `CHANGELOG.md`.
- Follow `libs/autolab/README.md` to pin, upgrade, or release `autolab`. Release only
  when asked, and never move or reuse a release tag.
- Commit lockfile changes. CI fails if any lockfile is out of date.

## Commands

| Task | Directory | Command |
|------|-----------|---------|
| Set up tooling | root | `uv sync && uv run pre-commit install` |
| Install all projects | root | `./scripts/each.sh uv sync` |
| Lint | root | `uv run ruff check .` |
| Format | root | `uv run ruff format .` |
| Test all projects | root | `./scripts/each.sh uv run pytest` |
| Test one project | project | `uv run pytest` |

## Conventions

- Use Python 3.12 and the `src` layout.
- All code must pass `ruff`. Pre-commit hooks enforce this locally.
- Tests live in each project's `tests/` and mirror its source structure.
- Downloaded data goes in a lab's `data/` and generated outputs in its
  `runs/`. Both are ignored by Git; commit selected artifacts elsewhere in the project.
- Keep docs short enough to read in full. Lead with commands, and state each fact in
  one place.

## Research runs and findings

- Do not start or resume agent runs unless asked. They cost money.
- Do not edit or delete anything in a lab's `runs/`.
- Keep unpublished findings out of code, docs, tests, commit
  messages, branch names, and pull requests.
- Saved findings name the commits that produced them. Merge pull requests with a merge
  commit. Never squash, rebase, or force-push commits that have been pushed.

## Design approach

- Build what the current lab needs, inside that lab.
- Move code to `autolab` only when a recurring need across labs is clear. Surface such opportunities proactively.
- Avoid speculative abstractions, placeholder modules, and unneeded dependencies.
