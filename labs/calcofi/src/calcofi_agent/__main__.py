"""Command line: python -m calcofi_agent {build,run,resume,show,reproduce,record}"""

import argparse
import fcntl
import hashlib
import json
import os
import platform
import shutil
import signal
import subprocess
import sys
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import asdict, replace
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path

import anthropic

from calcofi.catalog import data_dir
from calcofi_agent.config import Config, load_config
from calcofi_agent.console import Monitor
from calcofi_agent.findings import (
    TRACES,
    copy_for_review,
    load_stage,
    save_stage,
    save_trace,
)
from calcofi_agent.investigation import Investigation, State
from calcofi_agent.literature import Literature
from calcofi_agent.model import Claude
from calcofi_agent.sandbox import (
    LAB,
    Sandbox,
    SandboxError,
    build_image,
    image_digest,
    verify,
)
from calcofi_agent.tools import DEFINITIONS, Tools
from calcofi_agent.trace import Trace, read_events

RUNS = LAB / "runs"
KEYS = ("ANTHROPIC_API_KEY", "OPENALEX_API_KEY", "TAVILY_API_KEY")
RESEARCH_DIR = "AUTOLAB_RESEARCH_DIR"


def main() -> None:
    parser = argparse.ArgumentParser(prog="calcofi_agent", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("build", help="build the image and check the setup, for free")

    run = commands.add_parser("run", help="start an investigation")
    run.add_argument("config", type=Path, help="for example configs/smoke.toml")
    run.add_argument(
        "--original", metavar="FINDING/STAGE", help="the saved stage to review"
    )
    run.add_argument("--yes", action="store_true", help="do not ask before starting")

    resume = commands.add_parser("resume", help="continue or extend an investigation")
    resume.add_argument("run")
    resume.add_argument("--message", help="instructions, or the reply to a request")
    resume.add_argument("--add-cost", type=float, default=0, metavar="USD")
    resume.add_argument("--add-minutes", type=float, default=0)
    resume.add_argument("--add-calls", type=int, default=0)
    resume.add_argument(
        "--rebuild", action="store_true", help="use a new image, with added packages"
    )
    resume.add_argument("--yes", action="store_true", help="do not ask before starting")

    show = commands.add_parser("show", help="replay a run's trace")
    show.add_argument("run")
    reproduce = commands.add_parser(
        "reproduce", help="rerun the analysis that the agent last verified"
    )
    reproduce.add_argument("run")
    record = commands.add_parser(
        "record", help="save a run's trace and results outside this repository"
    )
    record.add_argument("run")
    record.add_argument(
        "--finding",
        help="save the results as a stage of this finding, such as example-finding. "
        "Without it, only the trace is saved",
    )

    arguments = parser.parse_args()
    try:
        {
            "build": _build,
            "run": _run,
            "resume": _resume,
            "show": _show,
            "reproduce": _reproduce,
            "record": _record,
        }[arguments.command](arguments)
    except (
        ValueError,
        FileNotFoundError,
        SandboxError,
        subprocess.CalledProcessError,
    ) as error:
        sys.exit(f"Error: {error}")


def load_keys() -> dict[str, str]:
    values = _settings(KEYS)
    if missing := [name for name, value in values.items() if not value]:
        path = LAB.parents[1] / ".env"
        raise ValueError(f"Missing in {path}: {', '.join(missing)}. See .env.example.")
    return values


def _settings(names: tuple[str, ...]) -> dict[str, str]:
    """Read settings from the repository's .env, then from the environment."""
    values = {name: os.environ.get(name, "") for name in names}
    path = LAB.parents[1] / ".env"
    for line in path.read_text().splitlines() if path.exists() else []:
        name, _, value = line.strip().removeprefix("export ").partition("=")
        if name.strip() in names and value.strip():
            values[name.strip()] = value.strip().strip("\"'")
    return values


def _findings() -> Path:
    """Where this lab's findings are kept."""
    value = _settings((RESEARCH_DIR,))[RESEARCH_DIR]
    if not value:
        raise ValueError(
            f"Set {RESEARCH_DIR} in .env to the directory for findings, such as a "
            "clone of a private repository."
        )
    directory = Path(value).expanduser()
    if not directory.is_absolute() or not directory.is_dir():
        raise ValueError(f"{RESEARCH_DIR} is not an existing absolute path: {value}")
    if directory.resolve().is_relative_to(LAB.parents[1]):
        raise ValueError(
            f"{RESEARCH_DIR} is inside this repository. Findings are kept apart from "
            "it, so that they are not published by accident."
        )
    return directory / LAB.name


def _build(_: argparse.Namespace) -> None:
    load_keys()
    _data_manifest()
    print(f"\nReady. Image: {build_image()}")


def _run(arguments: argparse.Namespace) -> None:
    config = load_config(arguments.config)
    if config.review != bool(arguments.original):
        needs = "needs" if config.review else "does not take"
        raise ValueError(f"{arguments.config.name} {needs} --original")
    keys = load_keys()
    data = _data_manifest()
    stage = reviewed = None
    if arguments.original:
        stage = _findings() / arguments.original
        reviewed = load_stage(stage)
        image = _image_for_review(reviewed, data)
    else:
        image = build_image()
    environment = (LAB / "prompts" / "environment.md").read_text()
    task = (LAB / "prompts" / config.prompt).read_text()
    _confirm(arguments.yes, config, State())

    name = f"{datetime.now(UTC):%Y%m%d-%H%M%S}-{arguments.config.stem}"
    directory = RUNS / name
    for part in ("trace", "workspace", "verifications", "snapshots"):
        (directory / part).mkdir(parents=True)
    original = None
    if stage:
        original = copy_for_review(stage, reviewed, directory / "original")
    # Everything that must stay the same when the run is continued.
    record = {
        "run": name,
        "config_file": arguments.config.name,
        "original_config": asdict(config),
        "config": asdict(config),
        "system_prompt": f"{environment}\n\n{task}",
        "tools": DEFINITIONS,
        "image": image,
        "data": data,
        "original": original,
    }
    _write_json(directory / "run.json", record)
    start = (
        f"Begin. Today is {datetime.now(UTC):%d %B %Y}. Limits: "
        f"${config.max_cost_usd:.2f} of model use, {config.max_minutes:.0f} minutes, "
        f"and {config.max_model_calls} model calls."
    )
    if reviewed and (command := reviewed["reproduction"].get("command")):
        start += (
            f" The original analysis was last checked by running `{command}`, from the "
            "directory that is now /original. Outcome of that check: "
            f"{reviewed['reproduction']['outcome']}."
        )
    _work(directory, record, State(message=start), keys)


def _resume(arguments: argparse.Namespace) -> None:
    directory = _find(arguments.run)
    record = json.loads((directory / "run.json").read_text())
    state = State.load(directory / "state.json")
    config = Config(**record["config"])
    config = replace(
        config,
        max_cost_usd=config.max_cost_usd + arguments.add_cost,
        max_minutes=config.max_minutes + arguments.add_minutes,
        max_model_calls=config.max_model_calls + arguments.add_calls,
    )
    keys = load_keys()
    _confirm(arguments.yes, config, state)
    record["config"] = asdict(config)
    if arguments.rebuild:
        record["image"] = build_image()
    _write_json(directory / "run.json", record)

    # If the agent asked something, the message is the answer. Otherwise it is passed
    # on with the news that the run continues.
    asked = any(call.name == "request_human" for call in state.calls)
    reply = arguments.message if asked else None
    instructions = None if asked else arguments.message
    state.message = (
        "The person supervising has continued this investigation. Limits are now "
        f"${config.max_cost_usd:.2f}, {config.max_minutes:.0f} minutes, and "
        f"{config.max_model_calls} model calls in total. Used so far: "
        f"${state.cost_usd:.2f}, {state.seconds / 60:.0f} minutes, and "
        f"{state.model_calls} calls. Your files are unchanged. The Python session was "
        "restarted, so its variables are gone.\n\n"
        + (instructions or "Continue the investigation.")
    )
    _work(directory, record, state, keys, reply)


def _work(
    directory: Path,
    record: dict,
    state: State,
    keys: dict[str, str],
    reply: str | None = None,
) -> None:
    config = Config(**record["config"])
    state.sessions += 1
    monitor = Monitor(record["config"])
    replies = [reply] if reply else []

    def ask(_: str) -> str | None:
        if replies:
            return replies.pop()
        if not sys.stdin.isatty():
            return None
        print("\a", end="")
        return input("Reply, or press Enter to pause the run: ").strip() or None

    trace = Trace(directory / "trace", list(keys.values()), monitor.show)
    _stop_cleanly_on_signals()
    with _lock(directory), _awake():
        trace.record(
            "session_started",
            run=record["run"],
            session=state.sessions,
            message=state.message or reply,
            config=record["config"],
            system_prompt=record["system_prompt"],
            tools=record["tools"],
            environment=_environment(record["image"]),
            data=record["data"],
            original=record.get("original"),
        )
        with _sandbox(directory, record, "main") as sandbox:
            investigation = Investigation(
                config,
                Claude(
                    config.model,
                    config.effort,
                    record["system_prompt"],
                    record["tools"],
                    state.messages,
                    config.cache_ttl,
                    anthropic.Anthropic(
                        api_key=keys["ANTHROPIC_API_KEY"], max_retries=0
                    ),
                ),
                Tools(
                    sandbox,
                    Literature(keys["OPENALEX_API_KEY"], keys["TAVILY_API_KEY"]),
                    trace,
                    _verification_sandboxes(directory, record),
                    config.max_tool_seconds,
                ),
                trace,
                state,
                directory / "state.json",
                ask,
            )
            try:
                investigation.run()
            finally:
                # Keeps what this session produced if a later one overwrites it.
                snapshot = f"snapshots/session-{state.sessions:02}.tar.gz"
                try:
                    sandbox.save_snapshot(directory / snapshot)
                    files = sandbox.manifest()
                    trace.record("artifacts", files=files, snapshot=snapshot)
                except SandboxError as error:
                    trace.record("artifacts_failed", error=str(error))
    print(f"\nRun: {directory}\nContinue with: resume {record['run']}")


def _show(arguments: argparse.Namespace) -> None:
    directory = _find(arguments.run)
    record = json.loads((directory / "run.json").read_text())
    monitor = Monitor(record["config"])
    for event in read_events(directory / "trace"):
        monitor.show(event)


def _reproduce(arguments: argparse.Namespace) -> None:
    directory = _find(arguments.run)
    record = json.loads((directory / "run.json").read_text())
    done = [e for e in read_events(directory / "trace") if e["event"] == "verification"]
    if not done:
        raise ValueError("The agent verified nothing in this run")
    last = done[-1]
    fresh = _verification_sandboxes(directory, record)()
    with _sandbox(directory, record, "reproduce", read_only=True) as source:
        recorded = {**last["input_files"], **last["original_outputs"]}
        current = source.manifest(list(recorded))
        changed = [path for path in recorded if current.get(path) != recorded[path]]
        result = verify(
            source,
            fresh,
            last["command"],
            last["files"],
            last["outputs"],
            record["config"]["max_tool_seconds"],
        )
    shown = ("command", "outcome", "exit_code", "comparison", "supplied_data")
    shown += ("seconds", "output")
    summary = {key: result[key] for key in shown}
    print(json.dumps({**summary, "changed_since_verification": changed}, indent=2))
    if changed:
        print("This is not what the agent verified: the files listed above changed.")
    sys.exit(bool(changed) or result["outcome"] != "reproduced")


def _record(arguments: argparse.Namespace) -> None:
    directory = _find(arguments.run)
    findings = _findings()
    saved = []
    with _lock(directory):
        if arguments.finding:
            saved.append(save_stage(directory, findings / arguments.finding))
        saved.append(save_trace(directory, findings / TRACES))
    for path in saved:
        size = sum(f.stat().st_size for f in path.rglob("*") if f.is_file())
        print(f"Saved {path} ({size / 1e6:.1f} MB)")
    print("Nothing was committed.")
    if arguments.finding:
        print(f"Update {findings / arguments.finding / 'README.md'} if needed.")


def _image_for_review(reviewed: dict, data: dict) -> str:
    """The image the original used, provided that the data are also the same."""
    if reviewed["data"]["datasets"] != data["datasets"]:
        raise ValueError("The prepared data differ from those the original run used")
    session = reviewed["sessions"][-1]
    if image_digest(session["image"]) != session["image_digest"]:
        raise ValueError(
            f"The original run's image, {session['image']}, is not on this computer. "
            "Restore it from a backup with `docker load`."
        )
    return session["image"]


def _original(directory: Path) -> Path | None:
    path = directory / "original"
    return path if path.exists() else None


def _sandbox(
    directory: Path, record: dict, role: str, read_only: bool = False
) -> Sandbox:
    return Sandbox(
        f"autolab-{record['run']}-{role}",
        record["image"],
        directory / "workspace",
        data_dir() / "prepared",
        record["config"]["memory"],
        record["config"]["cpus"],
        read_only,
        _original(directory),
    )


def _verification_sandboxes(directory: Path, record: dict) -> Callable[[], Sandbox]:
    def create() -> Sandbox:
        number = len(list((directory / "verifications").iterdir())) + 1
        workspace = directory / "verifications" / f"{number:02}"
        workspace.mkdir()
        return Sandbox(
            f"autolab-{record['run']}-verify",
            record["image"],
            workspace,
            data_dir() / "prepared",
            record["config"]["memory"],
            record["config"]["cpus"],
            original=_original(directory),
        )

    return create


def _environment(image: str) -> dict:
    """What is needed to know which code and software a session used."""

    def output(*command: str) -> str:
        return subprocess.run(
            command, cwd=LAB, capture_output=True, text=True
        ).stdout.strip()

    lock = (LAB / "uv.lock").read_bytes()
    return {
        "git_revision": output("git", "rev-parse", "HEAD"),
        "uncommitted_files": output("git", "status", "--porcelain", "."),
        "uncommitted_changes": output("git", "diff", "HEAD", "--", "."),
        "image": image,
        "image_digest": image_digest(image),
        "uv_lock_sha256": hashlib.sha256(lock).hexdigest(),
        "packages": output("docker", "run", "--rm", image, *_LIST_PACKAGES),
        "anthropic_sdk": version("anthropic"),
        "docker": output("docker", "version", "-f", "{{.Server.Version}}"),
        "platform": platform.platform(),
    }


_LIST_PACKAGES = (
    "python",
    "-c",
    "from importlib.metadata import distributions as d;"
    "print('\\n'.join(sorted(f'{x.name}=={x.version}' for x in d())))",
)


def _data_manifest() -> dict:
    path = data_dir() / "prepared" / "manifest.json"
    if not path.exists():
        raise ValueError("No prepared data. Run `uv run python -m calcofi.prepare`.")
    return json.loads(path.read_text())


def _find(name: str) -> Path:
    directory = RUNS / Path(name).name
    if not (directory / "run.json").exists():
        raise ValueError(f"No run named {name} in {RUNS}")
    return directory


def _confirm(skip: bool, config: Config, state: State) -> None:
    print(
        f"\nThis makes paid calls to {config.model}. Limit ${config.max_cost_usd:.2f} "
        f"(${state.cost_usd:.2f} used), {config.max_minutes:.0f} minutes."
    )
    if not skip and input("Start? [y/N] ").strip().lower() != "y":
        sys.exit("Not started.")


def _stop_cleanly_on_signals() -> None:
    """Treat a closed terminal or a request to terminate like Ctrl-C."""

    def stop(number: int, _: object) -> None:
        for name in (signal.SIGHUP, signal.SIGTERM):
            signal.signal(name, signal.SIG_IGN)
        if number == signal.SIGHUP:
            # The terminal is gone, and printing to it would fail.
            nowhere = os.open(os.devnull, os.O_WRONLY)
            os.dup2(nowhere, 1)
            os.dup2(nowhere, 2)
        raise KeyboardInterrupt

    signal.signal(signal.SIGHUP, stop)
    signal.signal(signal.SIGTERM, stop)


@contextmanager
def _lock(directory: Path):
    """Prevent two processes from continuing the same run."""
    with (directory / "lock").open("w") as file:
        try:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError(f"{directory.name} is already running") from None
        yield


@contextmanager
def _awake():
    """Keep a Mac from sleeping during a run."""
    process = None
    if shutil.which("caffeinate"):
        process = subprocess.Popen(["caffeinate", "-i", "-w", str(os.getpid())])
    try:
        yield
    finally:
        if process:
            process.terminate()


def _write_json(path: Path, content: dict) -> None:
    path.write_text(json.dumps(content, indent=2, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
