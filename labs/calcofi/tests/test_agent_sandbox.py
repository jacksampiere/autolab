"""Checks of the real container. Skipped until the image has been built:

uv run python -m calcofi_agent build
"""

import os
import subprocess
import sys
import time

import pytest

from calcofi_agent.literature import Source
from calcofi_agent.model import ToolCall
from calcofi_agent.sandbox import IMAGE, Sandbox, SandboxError
from calcofi_agent.tools import Tools
from calcofi_agent.trace import Trace


def _image_exists() -> bool:
    try:
        found = subprocess.run(
            ["docker", "image", "inspect", f"{IMAGE}:latest"], capture_output=True
        )
    except FileNotFoundError:
        return False
    return found.returncode == 0


pytestmark = pytest.mark.skipif(not _image_exists(), reason="image is not built")


@pytest.fixture(scope="module")
def paths(tmp_path_factory):
    root = tmp_path_factory.mktemp("sandbox")
    for name in ("workspace", "fresh", "prepared", "trace"):
        (root / name).mkdir()
    (root / "prepared" / "manifest.json").write_text("{}")
    (root / "private.txt").write_text("private")
    return root


@pytest.fixture(scope="module")
def sandbox(paths):
    name = f"autolab-test-{os.getpid()}"
    workspace, prepared = paths / "workspace", paths / "prepared"
    with Sandbox(name, f"{IMAGE}:latest", workspace, prepared, "1g") as running:
        yield running


@pytest.fixture
def tools(sandbox, paths):
    def fresh():
        name = f"{sandbox.name}-fresh"
        return Sandbox(
            name, f"{IMAGE}:latest", paths / "fresh", paths / "prepared", "1g"
        )

    found = Source("https://a.org/x", "html", b"<h1>Title</h1><script>x</script>")
    literature = type("L", (), {"retrieve": lambda self, source: found})()
    return Tools(sandbox, literature, Trace(paths / "trace", []), fresh, 60)


def call(tools, name, **arguments):
    return tools.run(ToolCall("id", name, arguments), seconds_left=600)


@pytest.mark.parametrize(
    "command",
    [
        "touch /data/prepared/x",
        "echo x > /data/prepared/manifest.json",
        "rm /data/prepared/manifest.json",
        "touch /opt/calcofi/calcofi/x",
        "touch /opt/sandbox/helper.py",
        "touch /docs/data.md",
    ],
)
def test_data_and_infrastructure_are_read_only(sandbox, command):
    result = sandbox.execute(["bash", "-c", command])
    assert result.code != 0
    assert "Read-only" in result.text or "Permission denied" in result.text


def test_a_reviewed_finding_is_read_only(paths):
    original, workspace = paths / "original", paths / "review"
    original.mkdir()
    workspace.mkdir()
    (original / "report.md").write_text("claim")
    name, image = f"autolab-test-{os.getpid()}-review", f"{IMAGE}:latest"
    with Sandbox(
        name, image, workspace, paths / "prepared", "1g", original=original
    ) as sandbox:
        assert sandbox.execute(["cat", "/original/report.md"]).text == "claim"
        for command in ("echo x > /original/report.md", "touch /original/x"):
            assert sandbox.execute(["bash", "-c", command]).code != 0
    assert (original / "report.md").read_text() == "claim"


def test_there_is_no_network(sandbox):
    code = "import socket; socket.create_connection(('1.1.1.1', 53), 3)"
    assert "unreachable" in sandbox.execute(["python", "-c", code]).text


def test_secrets_and_other_files_are_absent(sandbox, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "host-secret")
    assert "host-secret" not in sandbox.execute(["env"]).text
    assert sandbox.execute(["ls", "/Users", "/var/run/docker.sock"]).code != 0
    searched = "find / -name calcofi_agent -o -name maintainers -o -name raw -prune"
    listing = sandbox.execute(["bash", "-c", f"{searched} 2>/dev/null"]).text
    assert "calcofi_agent" not in listing and "maintainers" not in listing
    assert "/data/raw" not in listing
    assert "Uid:\t0" not in sandbox.execute(["cat", "/proc/self/status"]).text


def test_links_out_of_the_workspace_lead_nowhere(sandbox, tools, paths):
    secret = paths / "private.txt"
    sandbox.execute(["ln", "-s", str(secret), "link.png"])
    sandbox.execute(["ln", "-s", str(paths), "directory"])
    assert call(tools, "view_image", path="link.png").is_error
    assert call(tools, "edit_file", path="link.png", old="private", new="x").is_error
    call(tools, "write_file", path="directory/private.txt", content="changed")
    assert secret.read_text() == "private"
    assert "link.png" not in sandbox.manifest()
    sandbox.execute(["rm", "link.png", "directory"])


def test_python_keeps_variables_and_reports_errors(sandbox):
    assert sandbox.python("x = 20\nx + 1", 30) == ("21\n", False)
    assert sandbox.python("print(x)", 30) == ("20\n", False)
    output, failed = sandbox.python("1 / 0", 30)
    assert failed and "ZeroDivisionError" in output and "session.py" not in output
    output, _ = sandbox.python("import os; os.system('echo from a program')", 30)
    assert "from a program" in output


def test_slow_python_is_interrupted_without_losing_variables(sandbox):
    sandbox.python("kept = 1", 30)
    output, failed = sandbox.python("import time; time.sleep(60)", 2)
    assert failed and "interrupted" in output
    assert sandbox.python("kept", 30) == ("1\n", False)


def test_python_restarts_after_it_dies(sandbox):
    output, failed = sandbox.python("import os; os._exit(1)", 30)
    assert failed and "Variables are lost" in output
    assert sandbox.python("2", 30) == ("2\n", False)


def test_slow_commands_are_stopped(tools):
    result = call(tools, "shell", command="echo begun; sleep 60", timeout_seconds=2)
    assert result.is_error
    assert "begun" in result.text and "stopped after 2 s" in result.text


def test_long_output_is_shortened_for_the_model_only(tools):
    result = call(tools, "shell", command="seq 100000")
    assert len(result.text) < 21_000
    assert result.text.startswith("1\n") and "100000" in result.text[-20:]
    assert len(result.details["full_text"]) > 500_000


def test_files_can_be_written_edited_and_viewed(sandbox, tools):
    call(tools, "write_file", path="a/b.txt", content="one two")
    assert not call(tools, "edit_file", path="a/b.txt", old="two", new="2").is_error
    assert sandbox.execute(["cat", "a/b.txt"]).text == "one 2"
    assert call(tools, "edit_file", path="a/b.txt", old="absent", new="").is_error
    sandbox.python("import matplotlib.pyplot as p; p.plot([1]); p.savefig('f.png')", 60)
    assert call(tools, "view_image", path="f.png").image.startswith(b"\x89PNG")


def test_the_scientific_environment_works_offline(sandbox):
    code = (
        "import calcofi, gsw, scipy, sklearn, statsmodels, xarray\n"
        "import cartopy.crs as c, matplotlib.pyplot as p\n"
        "p.axes(projection=c.PlateCarree()).coastlines('50m'); p.savefig('map.png')\n"
        "print(len(calcofi.issues()) > 0)"
    )
    output, failed = sandbox.python(code, 60)
    assert not failed, output
    assert output.endswith("True\n")


def test_sources_are_saved_with_their_text(sandbox, tools):
    result = call(tools, "retrieve_source", source="https://a.org/x")
    assert "# Title" in result.text and "script" not in result.text
    saved = [path for path in sandbox.manifest() if path.startswith("sources/")]
    assert len(saved) == 2


@pytest.mark.parametrize(
    "script, outcome",
    [
        ("open('out.txt', 'w').write('same')", "reproduced"),
        ("import time; open('out.txt', 'w').write(str(time.time()))", "differs"),
        ("open('out.txt', 'w').write(open('unlisted.txt').read())", "failed"),
    ],
)
def test_verification_uses_only_the_listed_files(sandbox, tools, script, outcome):
    sandbox.write("unlisted.txt", b"x")
    sandbox.write("make.py", script.encode())
    sandbox.execute(["python", "make.py"])
    result = call(
        tools,
        "verify_reproduction",
        command="python make.py",
        files=["make.py"],
        outputs=["out.txt"],
    )
    assert result.details["verification"]["outcome"] == outcome


def test_verification_names_results_that_were_only_supplied(sandbox, tools):
    sandbox.write("cached.csv", b"1")
    sandbox.write("plot.py", b"open('p.txt', 'w').write(open('cached.csv').read())")
    sandbox.execute(["python", "plot.py"])
    result = call(
        tools,
        "verify_reproduction",
        command="python plot.py",
        files=["plot.py", "cached.csv"],
        outputs=["p.txt"],
    )
    assert result.details["verification"]["supplied_data"] == ["cached.csv"]
    assert "cached.csv" in result.text


def test_the_container_ends_with_the_process_that_started_it(paths):
    name = f"autolab-test-orphan-{os.getpid()}"
    script = (
        "import sys, time; from pathlib import Path\n"
        "from calcofi_agent.sandbox import Sandbox\n"
        "p = Path(sys.argv[2])\n"
        "Sandbox(sys.argv[1], sys.argv[3], p, p, '1g').__enter__()\n"
        "print('ready', flush=True); time.sleep(60)"
    )
    process = subprocess.Popen(
        [sys.executable, "-c", script, name, str(paths / "fresh"), f"{IMAGE}:latest"],
        stdout=subprocess.PIPE,
    )
    assert process.stdout.readline() == b"ready\n"
    process.kill()
    process.wait()
    for _ in range(50):
        running = ["docker", "ps", "--quiet", "--filter", f"name={name}"]
        if not subprocess.run(running, capture_output=True).stdout:
            return
        time.sleep(0.2)
    pytest.fail("The container is still running")


def test_helper_errors_are_short(sandbox):
    with pytest.raises(SandboxError, match="No such file"):
        sandbox.helper("edit", "nothing.txt", stdin=b'{"old": "a", "new": "b"}')
