# Running the research agent

An AI agent investigates the CalCOFI data on its own and writes a report. A second agent
can then try to refute it. This page is for the person who runs them.

Working files stay in `runs/`, which Git ignores. Results are saved to a separate repository, because this one is reserved for the agentic exploration infrastructure. [findings.md](findings.md) explains
what is saved there and how reviews work.

## Workflow

Run everything from `labs/calcofi`, with Docker running. Steps marked $ cost money and
ask for confirmation first. `<run>` is a folder name in `runs/`, and `<topic>` is a name
you choose, such as `example-finding`.

```shell
# 1. Set up, once. First add your keys and the private repository to .env (see Set up).
uv sync
uv run python -m calcofi.prepare
uv run python -m calcofi_agent build

# 2. Investigate. $
uv run python -m calcofi_agent run configs/research.toml

# 3. Save the result, even if it found nothing of interest.
uv run python -m calcofi_agent record <run> --finding <topic>

# 4. If it looks promising, have a new agent try to refute it. $
uv run python -m calcofi_agent run configs/review.toml --original <topic>/01-research

# 5. Save the review, whether or not the finding survives.
uv run python -m calcofi_agent record <review-run> --finding <topic>

# 6. Optional: have the first agent answer the review, and save its revision. $
cp runs/<review-run>/workspace/report.md runs/<run>/workspace/review.md
uv run python -m calcofi_agent resume <run> --add-cost 5 --add-minutes 60 --add-calls 100 \
    --message "An independent review is in review.md. Answer each objection, and correct the report where it is right."
uv run python -m calcofi_agent record <run> --finding <topic>
```

`record` does not commit.

| Also useful | Command, after `uv run python -m calcofi_agent` |
|---|---|
| Test every tool $ | `run configs/smoke.toml` |
| Continue a run $ | `resume <run>` |
| Replay a run's terminal output | `show <run>` |
| Rerun the analysis that the agent verified | `reproduce <run>` |
| Save only the trace, if a run failed or has no report | `record <run>` |

## Set up

Copy `.env.example` in the repository root to `.env`, fill it in, and run
`chmod 600 .env`. Values there take precedence over your shell's.

| Setting | Used for | Cost |
|---|---|---|
| `ANTHROPIC_API_KEY` | The model | Per token, within the run's limit |
| `OPENALEX_API_KEY` | Paper search and open copies | $1 of free use per day |
| `TAVILY_API_KEY` | Web search | 1,000 free searches per month |
| `AUTOLAB_RESEARCH_DIR` | Absolute path of a separate repository for saving and analyzing results | |

## What the agent can see

The agent's code runs in a Docker container with no internet access or keys. The program
outside it calls the model, searches the literature, and keeps the trace.

| In the container | Contents |
|---|---|
| `/docs/data.md` | [The data guide](data.md). Editing it changes what the agent is told |
| `/data/prepared` | The prepared tables and their manifest. Read-only |
| `calcofi` | The data package, with its column descriptions and known issues |
| `/workspace` | The agent's own files, kept in `runs/<run>/workspace/` |
| `/original` | In a review only: the finding under review. Read-only |

It also gets scientific Python packages, map coastlines, and its instructions:
[environment.md](../prompts/environment.md) plus [research.md](../prompts/research.md) or
[review.md](../prompts/review.md). It does not see this page, other runs, or the rest of
the repository.

## Change the settings

| To change | Edit |
|---|---|
| Budget, model, and effort | The file in [configs/](../configs/) that you run. [config.py](../src/calcofi_agent/config.py) lists every setting |
| The assignment, or what the agent is told about its tools | The files in [prompts/](../prompts/) |
| Installed packages | `uv add --group research <package>` |

Changes apply to new runs. Dollar amounts are estimates, and a run can slightly exceed
its cost limit.

## While it runs

A run ends when the agent finishes, a limit is reached, or you press Ctrl-C or close the
terminal. `resume` works after any of these. Add `--add-cost`, `--add-minutes`, or
`--add-calls` to raise the limits, which are totals over all sessions, and `--message` to
give instructions. The agent keeps its conversation and files, but loses its Python
variables.

If the agent asks for something, the run waits. Reply in the terminal, or press Enter to
pause and reply later with `resume <run> --message "..."`. To grant a request:

- **Package:** pause, run `uv add --group research <package>`, then
  `resume <run> --rebuild --message "..."`.
- **Dataset:** put the files in `runs/<run>/workspace/`, then reply with their location.

The agent is refused data files and pages made mainly of numbers, but it could still use
a short table from a page or paper. The trace lists everything it retrieved.

## Inspect the results

| In `runs/<run>/` | Contents |
|---|---|
| `workspace/` | The report, notes, scripts, and figures. Start with `report.md` |
| `trace/` | Everything that happened, in order. Long outputs are in `blobs/` |
| `verifications/` | What each reproduction check generated |
| `snapshots/` | The workspace at the end of each session |
| `run.json`, `state.json` | Settings, and what is needed to resume |

`reproduced` means that the code gives the same output again, not that the science is
right. Check that the outputs cover the main claims. Files listed under `supplied_data`
were given to the check, not recomputed.

Do not run the agent's scripts directly on your computer. `reproduce` runs them in a
container.
