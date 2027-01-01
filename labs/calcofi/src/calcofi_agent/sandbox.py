"""The Docker container in which everything the research agent writes is executed."""

import json
import os
import queue
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path

LAB = Path(__file__).resolve().parents[2]
IMAGE = "autolab-calcofi"
MAX_OUTPUT = 20_000_000
CODE = (".py", ".sh", ".sql", ".r", ".ipynb")


class SandboxError(RuntimeError):
    """The container could not do what was asked."""


@dataclass
class Result:
    output: bytes
    errors: bytes
    code: int
    timed_out: bool = False

    @property
    def text(self) -> str:
        return (self.output + self.errors).decode("utf-8", "replace")


def build_image() -> str:
    """Build the image, and return a tag naming its exact contents."""
    with tempfile.TemporaryDirectory() as directory:
        id_file = Path(directory) / "id"
        subprocess.run(
            [
                *("docker", "build", "--provenance=false", "--iidfile", str(id_file)),
                *("--file", "sandbox/Dockerfile", "."),
            ],
            cwd=LAB,
            check=True,
        )
        image_id = id_file.read_text().strip()
    # A tag of its own keeps an older run's image from being pruned.
    tag = f"{IMAGE}:{image_id.removeprefix('sha256:')[:12]}"
    for name in (tag, f"{IMAGE}:latest"):
        subprocess.run(["docker", "tag", image_id, name], check=True)
    return tag


def image_digest(image: str) -> str:
    """The exact contents of a local image, or "" if it is not there."""
    return subprocess.run(
        ["docker", "image", "inspect", "-f", "{{.Id}}", image],
        capture_output=True,
        text=True,
    ).stdout.strip()


class Sandbox:
    """One container: no network, no secrets, read-only data, a writable workspace."""

    def __init__(
        self,
        name: str,
        image: str,
        workspace: Path,
        prepared_data: Path,
        memory: str = "4g",
        cpus: int = 8,
        read_only_workspace: bool = False,
        original: Path | None = None,
    ):
        """`original` is a directory to show, read-only, as /original."""
        self.name = name
        self._container: subprocess.Popen | None = None
        self._python: subprocess.Popen | None = None
        self._replies: queue.Queue = queue.Queue()
        self._pid = 0
        mode = ":ro" if read_only_workspace else ""
        shown = ["--volume", f"{original.resolve()}:/original:ro"] if original else []
        self._command = [
            *("docker", "run", "--interactive", "--rm", "--init", "--name", name),
            *("--network", "none", "--read-only", "--cap-drop", "ALL"),
            *("--security-opt", "no-new-privileges", "--pids-limit", "512"),
            *("--memory", memory, "--memory-swap", memory, "--cpus", str(cpus)),
            # Stops one runaway file from filling the disk.
            *("--ulimit", "fsize=4294967296"),
            *("--user", f"{os.getuid()}:{os.getgid()}"),
            *("--tmpfs", "/tmp:size=2g,mode=1777"),
            *("--volume", f"{prepared_data.resolve()}:/data/prepared:ro"),
            *("--volume", f"{workspace.resolve()}:/workspace{mode}"),
            *shown,
            image,
            # Runs until its input closes, which happens however this process ends.
            "cat",
        ]

    def __enter__(self) -> "Sandbox":
        # A crash can leave the previous container of the same run behind.
        subprocess.run(["docker", "rm", "--force", self.name], capture_output=True)
        self._container = subprocess.Popen(
            self._command,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            # Ctrl-C would otherwise stop the container before its files are saved.
            start_new_session=True,
        )
        ready = ["docker", "exec", self.name, "true"]
        deadline = time.monotonic() + 60
        while subprocess.run(ready, capture_output=True).returncode:
            if self._container.poll() is not None or time.monotonic() > deadline:
                self._container.kill()
                problem = self._container.stderr.read().decode("utf-8", "replace")
                raise SandboxError(f"Could not start container: {problem.strip()}")
            time.sleep(0.1)
        return self

    def __exit__(self, *_: object) -> None:
        self._stop_python()
        subprocess.run(["docker", "rm", "--force", self.name], capture_output=True)
        self._container.stdin.close()
        self._container.wait(30)

    def execute(
        self, command: list[str], stdin: bytes = b"", timeout: float = 60
    ) -> Result:
        """Run a command in /workspace, stopping it inside the container if it is slow.

        Output beyond a limit is discarded.
        """
        process = subprocess.Popen(
            [
                *("docker", "exec", "--interactive", self.name),
                *("timeout", "--kill-after=5", str(max(1, int(timeout)))),
                *command,
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        output, errors = bytearray(), bytearray()

        def feed() -> None:
            try:
                process.stdin.write(stdin)
                process.stdin.close()
            except BrokenPipeError:
                pass

        def collect(stream, into: bytearray) -> None:
            while chunk := stream.read1(65536):
                into += chunk[: MAX_OUTPUT - len(into)]

        threads = []
        for target, arguments in (
            (feed, ()),
            (collect, (process.stdout, output)),
            (collect, (process.stderr, errors)),
        ):
            threads.append(threading.Thread(target=target, args=arguments, daemon=True))
            threads[-1].start()
        try:
            code = process.wait(timeout + 15)
        except subprocess.TimeoutExpired:
            process.kill()
            code = 124
        for thread in threads[1:]:
            thread.join(5)
        return Result(bytes(output), bytes(errors), code, code in (124, 137))

    def helper(self, *arguments: str, stdin: bytes = b"", timeout: float = 60) -> bytes:
        result = self.execute(
            ["python", "-I", "/opt/sandbox/helper.py", *arguments], stdin, timeout
        )
        if result.code:
            lines = result.errors.decode("utf-8", "replace").strip().splitlines()
            raise SandboxError(lines[-1] if lines else f"exit code {result.code}")
        return result.output

    def write(self, path: str, content: bytes) -> None:
        self.helper("write", path, stdin=content)

    def manifest(self, paths: list[str] | None = None) -> dict[str, dict]:
        """Sizes and checksums of the given paths, or of the whole workspace."""
        listing = json.dumps(paths or []).encode()
        return json.loads(self.helper("manifest", stdin=listing, timeout=300))

    def python(self, code: str, timeout: float) -> tuple[str, bool]:
        """Run code in the persistent session. Returns its output and whether it failed.

        A slow cell is interrupted, which keeps the session's variables. If that does
        not work, the session is restarted.
        """
        if self._python is None:
            self._start_python()
        try:
            self._python.stdin.write(json.dumps({"code": code}) + "\n")
            self._python.stdin.flush()
        except (BrokenPipeError, OSError):
            return self._session_lost("had stopped before this code ran")
        try:
            reply = self._replies.get(timeout=timeout)
            note = ""
        except queue.Empty:
            self.execute(["bash", "-c", f"kill -INT {self._pid}"])
            try:
                reply = self._replies.get(timeout=10)
            except queue.Empty:
                return self._session_lost(f"did not stop after {timeout:.0f} s")
            note = f"\n[interrupted after {timeout:.0f} s; variables are kept]"
        if reply is None:
            return self._session_lost("ended, possibly because it ran out of memory")
        return reply["output"] + note, reply["error"] or bool(note)

    def _session_lost(self, reason: str) -> tuple[str, bool]:
        self._stop_python()
        return (
            f"The Python session {reason}. A new one will start with your next call. "
            "Variables are lost; files are kept.",
            True,
        )

    def _start_python(self) -> None:
        self._replies = replies = queue.Queue()
        self._python = process = subprocess.Popen(
            [
                *("docker", "exec", "--interactive", self.name),
                *("python", "/opt/sandbox/session.py"),
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        )

        def collect() -> None:
            for line in process.stdout:
                replies.put(json.loads(line))
            replies.put(None)

        threading.Thread(target=collect, daemon=True).start()
        hello = replies.get(timeout=60)
        if hello is None:
            raise SandboxError("The Python session did not start")
        self._pid = hello["pid"]

    def _stop_python(self) -> None:
        if self._python is not None:
            self.execute(["bash", "-c", f"kill -KILL {self._pid}"], timeout=10)
            self._python.kill()
            self._python = None

    def copy_to(self, other: "Sandbox", paths: list[str], into: str = ".") -> None:
        """Copy files between workspaces without the host reading them."""
        other.execute(["mkdir", "-p", into])
        pack = subprocess.Popen(
            ["docker", "exec", self.name, "tar", "-cf", "-", "--", *paths],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        unpack = subprocess.run(
            ["docker", "exec", "-i", other.name, "tar", "-xf", "-", "-C", into],
            stdin=pack.stdout,
            capture_output=True,
        )
        pack.stdout.close()
        errors = pack.stderr.read().decode("utf-8", "replace").strip()
        if pack.wait() or unpack.returncode:
            raise SandboxError(f"Could not copy files: {errors}")

    def save_snapshot(self, path: Path) -> None:
        """Save the workspace as a compressed archive, unread by the host."""
        with path.open("wb") as file:
            subprocess.run(
                ["docker", "exec", self.name, "tar", "-czf", "-", "."],
                stdout=file,
                stderr=subprocess.DEVNULL,
            )


def verify(
    source: Sandbox,
    fresh: Sandbox,
    command: str,
    files: list[str],
    outputs: list[str],
    timeout: float,
) -> dict:
    """Run a command in a fresh container given only `files`, and compare `outputs`.

    `fresh` must not be started yet. Outputs are compared byte for byte.
    """
    started = time.monotonic()
    originals = source.manifest(outputs)
    inputs = source.manifest(files)
    record = {
        "command": command,
        "files": files,
        "outputs": outputs,
        "input_files": inputs,
        # These were given to the analysis, so the check does not recompute them.
        "supplied_data": [p for p in inputs if not p.lower().endswith(CODE)],
        "original_outputs": originals,
    }
    with fresh:
        source.copy_to(fresh, files)
        # An output that was supplied as an input would prove nothing.
        fresh.execute(["rm", "-rf", "--", *outputs])
        run = fresh.execute(["bash", "-c", command], timeout=timeout)
        reproduced = fresh.manifest(outputs)
        # A directory counts as present if anything in it was recreated.
        comparison = {
            path: "not produced"
            if path not in reproduced
            else "no original"
            if path not in originals
            else "identical"
            if reproduced[path]["sha256"] == originals[path]["sha256"]
            else "differs"
            for path in sorted({*originals, *reproduced})
        }
        for path in outputs:
            if not any(p == path or p.startswith(f"{path}/") for p in comparison):
                comparison[path] = "not produced"
        differing = [path for path, state in comparison.items() if state == "differs"]
        if differing:
            try:
                fresh.copy_to(source, differing, into="reproduced")
            except SandboxError:
                pass  # The source workspace is read-only when a user reproduces a run.
    if run.code:
        outcome = "failed"
    elif all(state == "identical" for state in comparison.values()):
        outcome = "reproduced"
    else:
        outcome = "differs"
    return {
        **record,
        "outcome": outcome,
        "exit_code": run.code,
        "timed_out": run.timed_out,
        "comparison": comparison,
        "output": run.text[-5000:],
        "seconds": round(time.monotonic() - started, 1),
    }
