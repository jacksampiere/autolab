# Running the research agent

For the person who starts and supervises investigations. The research agent never sees this page. Coding agents should not start or resume a run unless asked, because runs cost money.

One Claude model works in a loop: it asks for a tool, the program runs it, and the result goes back to the model. This continues until the agent finishes or reaches a limit.

```text
Host                                          Docker container
  agent loop, limits, keys, trace  ──code──▶    Python session, shell, files
  literature tools ──▶ internet    ◀─output─    /data/prepared, /docs   read-only
  runs/<id>/trace/                              /workspace              writable
                                                no network, no keys
```

## Set up

1. Prepare the data as described in the [README](../README.md), and start Docker.
2. Copy `.env.example` in the repository root to `.env`, add the keys, and run `chmod 600 .env`. Values there take precedence over your shell's.
3. From `labs/calcofi`, run `uv sync`, then build the container image and check the setup. This is free:

   ```shell
   uv run python -m calcofi_agent build
   ```

| Key | Used for | Cost |
|---|---|---|
| `ANTHROPIC_API_KEY` | The model | Per token, within the run's limit |
| `OPENALEX_API_KEY` | Paper search and open copies | $1 of free use per day |
| `TAVILY_API_KEY` | Web search | 1,000 free searches per month |

## Run

```shell
uv run python -m calcofi_agent run configs/smoke.toml      # check every tool
uv run python -m calcofi_agent run configs/research.toml   # investigate
```

Each asks for confirmation before making paid calls. The terminal shows the agent's reasoning summaries, tool calls, errors, tokens, and cost.

A run ends when the agent finishes, a limit is reached, or you press Ctrl-C. Closing the terminal stops it too. It can be continued in every case.

| To change | Edit |
|---|---|
| Budget: `max_cost_usd`, `max_minutes`, `max_model_calls` | The file in [configs/](../configs/) that you run |
| `model`, `effort` | The same file. Models need a price in [model.py](../src/calcofi_agent/model.py) |
| Other settings, such as `compact_at_tokens` | The same file; [config.py](../src/calcofi_agent/config.py) lists them all |
| The scientific assignment | [prompts/research.md](../prompts/research.md) |
| What the agent is told about its tools | [prompts/environment.md](../prompts/environment.md) |
| Installed packages | `uv add --group research <package>` |

### Continue or extend a run

```shell
uv run python -m calcofi_agent resume <run> --add-cost 10 --add-minutes 60 --add-calls 150 \
    --message "Pursue the second question in your notes."
```

This works for finished, interrupted, and stopped runs. The agent keeps its conversation and files, but loses the variables in its Python session. New events are added to the same trace. Limits are totals over all sessions.

### When the agent asks for something

The run waits, and the time limit with it. Reply in the terminal, or press Enter to pause and reply later with `resume <run> --message "..."`. To grant a request:

- **Package:** pause the run, run `uv add --group research <package>`, then `resume <run> --rebuild --message "..."`.
- **Dataset:** put the files in `runs/<run>/workspace/`, then reply with their location.

## Inspect and reproduce

| In `runs/<run>/` | Contents |
|---|---|
| `workspace/` | The agent's notes, scripts, figures, and report |
| `trace/events.jsonl` | Everything that happened, one event per line |
| `trace/blobs/` | Long outputs, images, and retrieved documents |
| `verifications/` | What each reproduction check generated |
| `snapshots/` | The workspace at the end of each session |
| `run.json`, `state.json` | Settings, and what is needed to continue |

```shell
uv run python -m calcofi_agent show <run>        # replay the terminal output
uv run python -m calcofi_agent reproduce <run>   # rerun the verified analysis
```

`reproduce` uses the run's own image, and compares new outputs with the saved ones byte for byte. It also lists files that changed since the agent's check.

`reproduced` means the code gives the same output again. Before relying on it, check that the outputs cover the report's main claims, and that `supplied_data` is empty: files listed there, such as saved results, were not recomputed. It says nothing about whether the science is right.

Every session records the code revision and uncommitted changes, packages, data checksums, prompts, tools, and limits. Runs are not committed. Copy reviewed artifacts elsewhere in the lab to keep them.

Workspace files were written by the agent. Do not run its scripts directly on your computer; `reproduce` runs them in a container. Before copying a workspace, check it for links with `find runs/<run>/workspace -type l`. Traces and `sources/` hold full copies of papers, which you may not be allowed to publish.

## Costs and caching

Each call sends the whole conversation again. Claude caches it, and reading from the cache costs 5% of the input price on Opus 5.6. Writing to it costs 125%. The conversation is only added to, never edited, which keeps the cache valid. It expires after 5 minutes without a call; set `cache_ttl = "1h"` if tools often run longer, at 200% for writes.

Token counts are the provider's. Dollar amounts are estimates, from the prices in [model.py](../src/calcofi_agent/model.py). The cost limit can be passed slightly, because a call's cost is only known afterwards. Calls that fail partway may be billed without being counted.

## Limits of the design

- **Datasets.** Data files, data service addresses, and pages made mainly of numbers are refused. An agent could still use a short table, or one in a paper. Review the `retrieve_source` calls in the trace.
- **Full text.** Only open copies are available, and some sites refuse automated requests.
- **Disk.** Single files are limited to 4 GB, but the workspace as a whole is not.
- **Memory.** A verification starts a second container. Together they can use up to 8 GB.
- **Models.** Only Claude is supported. Another provider needs a class with the same methods as `Claude` in [model.py](../src/calcofi_agent/model.py).

## Test

`uv run pytest` makes no paid calls. Tests of the container are skipped until the image is built, and so do not run in CI.
