"""Findings and traces worth keeping, saved outside this repository.

<research directory>/<lab>/<finding>/01-research/, 02-review/, 03-revision/, ...
<research directory>/<lab>/traces/<run>/

A stage is one run as it stood at the end of a session. It is never edited. A trace
covers all sessions of a run, and only grows.
"""

import hashlib
import json
import re
import shutil
import tarfile
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from calcofi_agent.trace import read_events

PROVENANCE = "provenance.json"
TRACES = "traces"
BLOB = re.compile(r"blobs/[0-9a-f]{32}\.\w+")
# Copies of papers. They are listed by address and checksum instead.
NOT_COPIED = "sources/"
# The first agent's own reasoning, which a reviewer should not inherit.
WITHHELD = ("notes.md",)

README = """# {finding}

**Status:** not yet reviewed

## Finding

## Caveats

## Stages

Each numbered folder is one run as it ended, and is never edited. Corrections and
caveats go here or in a later stage. The `{provenance}` in each folder gives the run,
code revision, packages, data checksums, sources, and the command that reproduces it.
"""


def save_stage(run: Path, finding: Path) -> Path:
    """Copy the last session of a run into the next stage of a finding."""
    if not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", finding.name):
        raise ValueError("Name a finding with lowercase letters, digits, and hyphens")
    if finding.name == TRACES:
        raise ValueError(f"{TRACES} is where traces are kept. Choose another name.")
    record = json.loads((run / "run.json").read_text())
    events = read_events(run / "trace")
    trace = (run / "trace" / "events.jsonl").read_bytes()
    session, saved = _last_snapshot(events)
    if "report.md" not in saved["files"]:
        raise ValueError(f"{run.name} has no report.md")
    if PROVENANCE in saved["files"]:
        raise ValueError(f"The agent wrote a {PROVENANCE}, a name that is needed here")

    original = record.get("original")
    if original and original["finding"] != finding.name:
        raise ValueError(f"{run.name} reviewed {original['finding']}, not this finding")
    earlier = {path.name: _provenance(path) for path in _stages(finding)}
    for name, stage in earlier.items():
        if (stage["run"], stage["session"]) == (run.name, session):
            raise ValueError(f"This session is already saved as {finding.name}/{name}")

    if original:
        kind, builds_on = "review", [original["stage"]]
    else:
        # A revision continues a saved run. It may also have been given a review.
        sums = {file["sha256"] for file in saved["files"].values()}
        same_run = any(stage["run"] == run.name for stage in earlier.values())
        kind = "revision" if same_run else "research"
        builds_on = [
            name
            for name, stage in earlier.items()
            if stage["run"] == run.name or stage["files"]["report.md"]["sha256"] in sums
        ]
    stage = finding / f"{len(earlier) + 1:02}-{kind}"
    copied = {p: f for p, f in saved["files"].items() if not p.startswith(NOT_COPIED)}
    partial = finding / f".{stage.name}.partial"
    shutil.rmtree(partial, ignore_errors=True)
    partial.mkdir(parents=True)
    try:
        _unpack(run / saved["snapshot"], copied, partial)
        provenance = {
            "finding": finding.name,
            "stage": stage.name,
            "builds_on": builds_on,
            "run": run.name,
            "session": session,
            "saved_at": datetime.now(UTC).isoformat(timespec="seconds"),
            **_history(events),
            "original": original,
            "data": record["data"],
            "files": copied,
            # The trace grows if the run is continued. It began with these bytes.
            "trace": {"bytes": len(trace), "sha256": _sha256(trace)},
        }
        text = json.dumps(provenance, indent=2, ensure_ascii=False) + "\n"
        (partial / PROVENANCE).write_text(text)
        partial.rename(stage)
    except BaseException:
        shutil.rmtree(partial, ignore_errors=True)
        raise
    readme = finding / "README.md"
    if not readme.exists():
        readme.write_text(README.format(finding=finding.name, provenance=PROVENANCE))
    return stage


def save_trace(run: Path, traces: Path) -> Path:
    """Copy a run's trace, or bring an earlier copy of it up to date.

    Retrieved documents are left out. The trace still has their addresses and
    checksums, and the excerpts that the agent was shown.
    """
    source, target = run / "trace", traces / run.name
    content = (source / "events.jsonl").read_bytes()
    saved = target / "events.jsonl"
    if saved.exists() and not content.startswith(saved.read_bytes()):
        raise ValueError(f"{saved} is not an earlier copy of this run's trace")
    (target / "blobs").mkdir(parents=True, exist_ok=True)
    for line in content.decode().splitlines():
        event = json.loads(line)
        if (event["event"], event.get("tool")) == ("tool_result", "retrieve_source"):
            continue
        for name in BLOB.findall(line):
            if (source / name).is_file() and not (target / name).exists():
                shutil.copyfile(source / name, target / name)
    partial = target / "events.jsonl.partial"
    partial.write_bytes(content)
    partial.replace(saved)
    return target


def load_stage(stage: Path) -> dict:
    """Return a stage's provenance, after checking that its files are unchanged."""
    if not (stage / PROVENANCE).is_file():
        raise ValueError(f"No saved stage at {stage}. Give it as <finding>/<stage>.")
    provenance = _provenance(stage)
    changed = [
        path
        for path, file in provenance["files"].items()
        if not (stage / path).is_file()
        or _sha256((stage / path).read_bytes()) != file["sha256"]
    ]
    if changed:
        raise ValueError(f"Changed since {stage.name} was saved: {', '.join(changed)}")
    return provenance


def copy_for_review(stage: Path, provenance: dict, target: Path) -> dict:
    """Copy what a reviewer may see. Returns a description for the run's record."""
    shown = {p: f for p, f in provenance["files"].items() if p not in WITHHELD}
    for path in shown:
        (target / path).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(stage / path, target / path)
    return {
        "finding": provenance["finding"],
        "stage": provenance["stage"],
        "run": provenance["run"],
        "session": provenance["session"],
        "provenance_sha256": _sha256((stage / PROVENANCE).read_bytes()),
        "files": shown,
        "withheld": [path for path in WITHHELD if path in provenance["files"]],
    }


def _stages(finding: Path) -> list[Path]:
    return sorted(path.parent for path in finding.glob(f"[0-9]*/{PROVENANCE}"))


def _provenance(stage: Path) -> dict:
    return json.loads((stage / PROVENANCE).read_text())


def _last_snapshot(events: list[dict]) -> tuple[int, dict]:
    session, saved = 0, None
    for event in events:
        if event["event"] == "session_started":
            session, saved = event["session"], None
        elif event["event"] == "artifacts":
            saved = event
    if saved is None:
        raise ValueError(
            "The last session has no snapshot. It is still running, or was killed. In "
            "that case, resume the run and let it end."
        )
    return session, saved


def _unpack(archive: Path, files: dict[str, dict], target: Path) -> None:
    """Extract the listed files and nothing else, checking each against its checksum.

    The agent made the archive's contents, so its paths and links are not trusted.
    """
    missing = set(files)
    with tarfile.open(archive) as tar:
        for member in tar:
            name = str(PurePosixPath(member.name))
            if name not in missing or member.issym():
                continue
            if name.startswith("/") or ".." in PurePosixPath(name).parts:
                raise ValueError(f"Unsafe path in {archive.name}: {name}")
            content = tar.extractfile(member).read()
            if _sha256(content) != files[name]["sha256"]:
                raise ValueError(f"{name} in {archive.name} does not match the trace")
            (target / name).parent.mkdir(parents=True, exist_ok=True)
            (target / name).write_bytes(content)
            missing.remove(name)
    if missing:
        raise ValueError(f"Not in {archive.name}: {', '.join(sorted(missing))}")


def _history(events: list[dict]) -> dict:
    """How the run was made, from its trace."""
    sessions, sources, people = [], [], []
    calls, check, status, stopped = {}, {}, {}, {}
    for event in events:
        kind = event["event"]
        if kind == "session_started":
            sessions.append(
                {
                    "session": event["session"],
                    "started": event["time"],
                    "message": event["message"],
                    "config": event["config"],
                    **event["environment"],
                }
            )
        elif kind == "tool_call":
            calls[event["id"]] = event["arguments"]
        elif kind == "tool_result" and event["tool"] == "retrieve_source":
            if not event["is_error"]:
                source = {"requested": calls[event["id"]]["source"]}
                source |= {key: event["details"][key] for key in ("url", "sha256")}
                sources.append(source)
        elif kind in ("human_request", "human_reply"):
            people.append({key: event[key] for key in event if key != "event"})
        elif kind == "verification":
            keys = ("command", "files", "outputs", "outcome", "comparison")
            check = {key: event[key] for key in keys}
        elif kind == "verification_status":
            keys = ("status", "supplied_data", "unverified_reason")
            status = {key: event[key] for key in keys}
        elif kind == "stopped":
            stopped = event
    keys = ("status", "model_calls", "minutes", "estimated_cost_usd")
    return {
        "outcome": {key: stopped.get(key) for key in keys},
        "sessions": sessions,
        "approvals": people,
        # Whether the code gives the same output again, not whether it is right.
        "reproduction": {**check, "when_finished": status or None},
        "sources": sources,
    }


def _sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()
