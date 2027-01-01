"""The tools offered to the research agent."""

import hashlib
import json
import re
from collections.abc import Callable

from calcofi_agent.literature import (
    Literature,
    NeedsApproval,
    SourceError,
    looks_like_data,
)
from calcofi_agent.model import ToolCall, ToolResult
from calcofi_agent.sandbox import Sandbox, SandboxError, verify
from calcofi_agent.trace import Trace

DEFAULT_SECONDS = 300
MAX_TEXT = 20_000

_STRING = {"type": "string"}
_INTEGER = {"type": "integer"}
_PATHS = {"type": "array", "items": _STRING}


def _tool(name: str, description: str, required: dict, optional: dict | None = None):
    return {
        "name": name,
        "description": description,
        "input_schema": {
            "type": "object",
            "properties": {**required, **(optional or {})},
            "required": list(required),
            "additionalProperties": False,
        },
    }


# Sent with every request. Changing these during a run would invalidate the
# conversation, so a continued run uses the definitions it started with.
DEFINITIONS = [
    _tool(
        "python",
        "Run Python in a persistent session. Variables and imports are kept between "
        "calls. Returns printed output and the value of a final expression.",
        {"code": _STRING},
        {"timeout_seconds": _INTEGER},
    ),
    _tool(
        "shell",
        "Run a bash command in /workspace, for example to run a script or search "
        "files. Each call starts a new shell.",
        {"command": _STRING},
        {"timeout_seconds": _INTEGER},
    ),
    _tool(
        "write_file",
        "Create or overwrite a text file. The path is relative to /workspace.",
        {"path": _STRING, "content": _STRING},
    ),
    _tool(
        "edit_file",
        "Replace text in a file. `old` must appear exactly once.",
        {"path": _STRING, "old": _STRING, "new": _STRING},
    ),
    _tool(
        "view_image",
        "Look at an image file in /workspace, such as a figure you saved.",
        {"path": _STRING},
    ),
    _tool(
        "search_literature",
        "Search scholarly works in OpenAlex. Returns bibliographic details and "
        "abstracts. `cites` limits results to works citing a DOI or OpenAlex ID, and "
        "always searches by words.",
        {"query": _STRING},
        {
            "from_year": _INTEGER,
            "to_year": _INTEGER,
            "cites": _STRING,
            "match": {
                **_STRING,
                "description": '"meaning" (default) finds related works however they '
                'are worded. "words" finds works containing the query\'s words.',
            },
            "limit": {**_INTEGER, "description": "At most 25. Default 10."},
        },
    ),
    _tool(
        "search_web",
        "Search the web. Returns titles, addresses, and excerpts.",
        {"query": _STRING},
        {"limit": {**_INTEGER, "description": "At most 20. Default 8."}},
    ),
    _tool(
        "retrieve_source",
        "Retrieve a web page or document by URL, or an open copy of a paper by DOI. "
        "Saves the original and its full text in /workspace/sources, and returns the "
        "beginning of the text. Data files are refused.",
        {"source": _STRING},
    ),
    _tool(
        "lookup_doi",
        "Get the registered bibliographic record of a DOI, to check a reference.",
        {"doi": _STRING},
    ),
    _tool(
        "verify_reproduction",
        "Check that an analysis reproduces. Starts a fresh container with the data and "
        "only the listed `files` from /workspace, runs `command` there, and compares "
        "each of `outputs` with your copy, byte for byte. Outputs that differ are "
        "placed in /workspace/reproduced for comparison. List code where possible: any "
        "other file, such as a saved result, is reported as supplied data that was not "
        "recomputed.",
        {"command": _STRING, "files": _PATHS, "outputs": _PATHS},
        {"timeout_seconds": _INTEGER},
    ),
    _tool(
        "request_human",
        "Ask the person supervising this investigation for a decision, approval, "
        "dataset, or package. Work pauses until they reply.",
        {"request": _STRING},
    ),
    _tool(
        "finish",
        "End the investigation. Requires /workspace/report.md. If the final analysis "
        "has no current, successful verification, explain why in `unverified_reason`.",
        {"summary": _STRING},
        {"unverified_reason": _STRING},
    ),
]


def check_arguments(call: ToolCall) -> str | None:
    """Return what is wrong with a call's arguments, if anything."""
    schema = next((t for t in DEFINITIONS if t["name"] == call.name), None)
    if schema is None:
        return f"There is no tool named {call.name}."
    properties = schema["input_schema"]["properties"]
    if missing := schema["input_schema"]["required"] - call.arguments.keys():
        return f"Missing arguments: {', '.join(sorted(missing))}"
    if unknown := call.arguments.keys() - properties.keys():
        return f"Unknown arguments: {', '.join(sorted(unknown))}"
    types = {"string": str, "integer": int, "array": list}
    for name, value in call.arguments.items():
        expected = properties[name]["type"]
        if not isinstance(value, types[expected]) or isinstance(value, bool):
            return f"{name} must be of type {expected}"
        if expected == "array" and not all(isinstance(item, str) for item in value):
            return f"{name} must be a list of strings"
    return None


class Tools:
    """Runs every tool except `request_human` and `finish`, which Investigation does."""

    def __init__(
        self,
        sandbox: Sandbox,
        literature: Literature,
        trace: Trace,
        fresh_sandbox: Callable[[], Sandbox],
        max_seconds: int,
    ):
        self.sandbox = sandbox
        self.literature = literature
        self._trace = trace
        self._fresh_sandbox = fresh_sandbox
        self._max_seconds = max_seconds

    def run(self, call: ToolCall, seconds_left: float) -> ToolResult:
        """Run one call. Problems are returned to the agent, not raised."""
        arguments = dict(call.arguments)
        if "timeout_seconds" in _properties(call.name):
            requested = arguments.get("timeout_seconds", DEFAULT_SECONDS)
            limit = max(10, min(self._max_seconds, seconds_left))
            arguments["timeout_seconds"] = max(1, min(requested, limit))
        try:
            result = getattr(self, f"_{call.name}")(**arguments)
        except (SandboxError, SourceError) as error:
            result = ToolResult(str(error), is_error=True)
        except Exception as error:
            # A fault in our code should not end an investigation.
            result = ToolResult(f"Tool failed: {error!r}", is_error=True)
            result.details["internal_error"] = repr(error)
        result.text = self._trace.redact(result.text)
        # The trace gets everything; the model gets the two ends.
        if len(result.text) > MAX_TEXT:
            result.details["full_text"] = result.text
            result.text = _shorten(result.text)
        return result

    def _python(
        self, code: str, timeout_seconds: float = DEFAULT_SECONDS
    ) -> ToolResult:
        output, failed = self.sandbox.python(code, timeout_seconds)
        return ToolResult(output, is_error=failed)

    def _shell(self, command: str, timeout_seconds: float) -> ToolResult:
        result = self.sandbox.execute(["bash", "-c", command], timeout=timeout_seconds)
        text = result.text
        if result.timed_out:
            text += f"\n[stopped after {timeout_seconds:.0f} s]"
        elif result.code:
            text += f"\n[exit code {result.code}]"
        return ToolResult(text, is_error=result.code != 0)

    def _write_file(self, path: str, content: str) -> ToolResult:
        self.sandbox.write(path, content.encode())
        return ToolResult(f"Wrote {path}")

    def _edit_file(self, path: str, old: str, new: str) -> ToolResult:
        request = json.dumps({"old": old, "new": new}).encode()
        self.sandbox.helper("edit", path, stdin=request)
        return ToolResult(f"Edited {path}")

    def _view_image(self, path: str) -> ToolResult:
        return ToolResult(path, image=self.sandbox.helper("image", path))

    def _search_literature(self, query: str, **options: object) -> ToolResult:
        papers = self.literature.search_papers(query, **options)
        return ToolResult(
            json.dumps(papers, ensure_ascii=False, indent=1) if papers else "No results"
        )

    def _search_web(self, query: str, limit: int = 8) -> ToolResult:
        found = self.literature.search_web(query, limit)
        return ToolResult(
            json.dumps(found, ensure_ascii=False, indent=1) if found else "No results"
        )

    def _lookup_doi(self, doi: str) -> ToolResult:
        return ToolResult(json.dumps(self.literature.cite(doi), ensure_ascii=False))

    def _retrieve_source(self, source: str) -> ToolResult:
        found = self.literature.retrieve(source)
        # Documents from the internet are only opened inside the container.
        text = self.sandbox.helper("text", found.kind, stdin=found.content, timeout=120)
        text = text.decode("utf-8", "replace")
        if found.kind != "pdf" and looks_like_data(text):
            raise NeedsApproval(f"{found.url} contains mostly rows of numbers.")
        name = re.sub(r"[^A-Za-z0-9]+", "-", source.split("//")[-1]).strip("-")[:80]
        # Keeps apart sources whose shortened names are the same.
        name += "-" + hashlib.sha256(source.encode()).hexdigest()[:6]
        original = f"sources/{name}.{found.kind}"
        extracted = f"sources/{name}.text.md"
        self.sandbox.write(original, found.content)
        self.sandbox.write(extracted, text.encode())
        header = (
            f"Retrieved {found.url}\nOriginal: {original}\n"
            f"Text: {extracted} ({len(text):,} characters)\n\n"
        )
        if not text.strip():
            header += "No text could be extracted. It may be a scan."
        body = text[: MAX_TEXT - 2000]
        if len(body) < len(text):
            body += "\n[continues in the text file]"
        return ToolResult(
            header + body,
            details={
                "url": found.url,
                "sha256": hashlib.sha256(found.content).hexdigest(),
                "original": self._trace.save_blob(found.content, found.kind),
                "failures": found.failures,
                "full_text": text,
            },
        )

    def _verify_reproduction(
        self, command: str, files: list[str], outputs: list[str], timeout_seconds: float
    ) -> ToolResult:
        if not files or not outputs:
            raise SandboxError("List at least one file and one output.")
        record = verify(
            self.sandbox,
            self._fresh_sandbox(),
            command,
            files,
            outputs,
            timeout_seconds,
        )
        shown = ("outcome", "exit_code", "timed_out", "comparison", "supplied_data")
        shown += ("seconds", "output")
        return ToolResult(
            json.dumps({key: record[key] for key in shown}, indent=1),
            is_error=record["outcome"] == "failed",
            details={"verification": record},
        )


def _properties(name: str) -> dict:
    return next(t for t in DEFINITIONS if t["name"] == name)["input_schema"][
        "properties"
    ]


def _shorten(text: str) -> str:
    head, tail = text[: MAX_TEXT * 2 // 3], text[-MAX_TEXT // 3 :]
    removed = len(text) - len(head) - len(tail)
    return (
        f"{head}\n\n[{removed:,} characters not shown. Write long output to a file and "
        f"read the parts you need.]\n\n{tail}"
    )
