"""Persistent Python session. Runs inside the container.

Reads one JSON request per line on stdin, and writes one JSON reply per line.
"""

import ast
import json
import os
import signal
import sys
import tempfile
import traceback
import types

MAX_OUTPUT = 1_000_000


def main() -> None:
    # Keep the protocol on private descriptors. Anything the code prints, including
    # from subprocesses and C libraries, goes to a file instead.
    requests = os.fdopen(os.dup(0), encoding="utf-8")
    replies = os.fdopen(os.dup(1), "w", encoding="utf-8")
    os.dup2(os.open(os.devnull, os.O_RDONLY), 0)

    module = types.ModuleType("__main__")
    sys.modules["__main__"] = module
    sys.path.insert(0, "")
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    print(json.dumps({"pid": os.getpid()}), file=replies, flush=True)

    for line in requests:
        with tempfile.TemporaryFile() as captured:
            os.dup2(captured.fileno(), 1)
            os.dup2(captured.fileno(), 2)
            error = run(json.loads(line)["code"], module.__dict__)
            size = captured.seek(0, os.SEEK_END)
            captured.seek(0)
            output = captured.read(MAX_OUTPUT).decode("utf-8", "replace")
        if size > MAX_OUTPUT:
            output += f"\n[output stopped at {MAX_OUTPUT:,} of {size:,} bytes]"
        print(json.dumps({"output": output, "error": error}), file=replies, flush=True)


def run(code: str, namespace: dict) -> bool:
    """Run code, print the value of a final expression, and return whether it failed."""
    try:
        signal.signal(signal.SIGINT, signal.default_int_handler)
        tree = ast.parse(code, "<cell>")
        last = None
        if tree.body and isinstance(tree.body[-1], ast.Expr):
            last = ast.Expression(tree.body.pop().value)
        exec(compile(tree, "<cell>", "exec"), namespace)
        if last is not None:
            value = eval(compile(last, "<cell>", "eval"), namespace)
            if value is not None:
                namespace["_"] = value
                print(value if hasattr(value, "to_string") else repr(value))
        return False
    except BaseException as error:
        # Leave out this file's own frame.
        frames = error.__traceback__ and error.__traceback__.tb_next
        traceback.print_exception(type(error), error, frames)
        return True
    finally:
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        sys.stdout.flush()
        sys.stderr.flush()


if __name__ == "__main__":
    main()
