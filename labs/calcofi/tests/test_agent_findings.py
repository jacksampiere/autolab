import hashlib
import io
import json
import tarfile

import pytest

from calcofi_agent import __main__ as cli
from calcofi_agent import findings
from calcofi_agent.findings import (
    copy_for_review,
    load_stage,
    save_stage,
    save_trace,
)
from calcofi_agent.trace import Trace, read_events

FILES = {
    "report.md": b"claim",
    "notes.md": b"reasoning",
    "analysis/run.py": b"print(1)",
    "sources/paper.pdf": b"paper",
}


def digest(content):
    return hashlib.sha256(content).hexdigest()


def add_session(run, files, session=1, link=None):
    """Add what the command line leaves behind after a session."""
    trace = Trace(run / "trace", [])
    environment = {"image": "lab:1", "image_digest": "sha256:1", "git_revision": "abc"}
    trace.record(
        "session_started",
        session=session,
        message="Begin",
        config={},
        environment=environment,
    )
    source = {"source": "10.1/a"}
    trace.record("tool_call", id="1", tool="retrieve_source", arguments=source)
    trace.record(
        "tool_result",
        id="1",
        tool="retrieve_source",
        is_error=False,
        details={"url": "https://a.org/1", "sha256": "s", "full_text": "paper"},
    )
    trace.record("stopped", status="finished", detail="a claim")
    snapshot = f"snapshots/session-{session:02}.tar.gz"
    (run / "snapshots").mkdir(exist_ok=True)
    with tarfile.open(run / snapshot, "w:gz") as tar:
        for name, content in files.items():
            member = tarfile.TarInfo(f"./{name}")
            member.size = len(content)
            tar.addfile(member, io.BytesIO(content))
        if link:
            member = tarfile.TarInfo("./" + link[0])
            member.type, member.linkname = tarfile.SYMTYPE, link[1]
            tar.addfile(member)
    listing = {p: {"bytes": len(c), "sha256": digest(c)} for p, c in files.items()}
    trace.record("artifacts", files=listing, snapshot=snapshot)


@pytest.fixture
def new_run(tmp_path):
    def create(name, files=FILES, original=None, **options):
        run = tmp_path / "runs" / name
        run.mkdir(parents=True)
        record = {"data": {"datasets": {"cast": 1}}, "original": original}
        (run / "run.json").write_text(json.dumps(record))
        add_session(run, files, **options)
        return run

    return create


@pytest.fixture
def finding(tmp_path):
    return tmp_path / "research" / "calcofi" / "example"


def contents(directory):
    return {p: p.read_bytes() for p in directory.rglob("*") if p.is_file()}


def test_a_stage_has_the_results_and_lists_the_papers(new_run, finding):
    run = new_run("first")
    before = contents(run)
    stage = save_stage(run, finding)
    assert stage.name == "01-research"
    assert (stage / "analysis/run.py").read_bytes() == b"print(1)"
    assert not (stage / "sources").exists()
    provenance = load_stage(stage)
    assert provenance["sources"] == [
        {"requested": "10.1/a", "url": "https://a.org/1", "sha256": "s"}
    ]
    assert provenance["sessions"][0]["git_revision"] == "abc"
    assert contents(run) == before


def test_a_finding_keeps_every_stage_and_how_they_relate(new_run, finding):
    run = new_run("first")
    first = save_stage(run, finding)
    original = copy_for_review(first, load_stage(first), run.parent / "shown")
    review = save_stage(
        new_run("second", {"report.md": b"objection"}, original), finding
    )
    add_session(run, {"report.md": b"better", "review.md": b"objection"}, session=2)
    (finding / "README.md").write_text("mine")
    revision = save_stage(run, finding)
    assert [review.name, revision.name] == ["02-review", "03-revision"]
    assert load_stage(review)["builds_on"] == ["01-research"]
    assert load_stage(revision)["builds_on"] == ["01-research", "02-review"]
    assert (first / "report.md").read_bytes() == b"claim"
    assert (finding / "README.md").read_text() == "mine"


def test_the_same_session_is_not_saved_twice(new_run, finding):
    run = new_run("first")
    save_stage(run, finding)
    with pytest.raises(ValueError, match="already saved as example/01-research"):
        save_stage(run, finding)


def test_a_review_belongs_to_the_finding_it_reviewed(new_run, finding):
    run = new_run("second", original={"finding": "other", "stage": "01-research"})
    with pytest.raises(ValueError, match="reviewed other"):
        save_stage(run, finding)


def test_a_session_without_a_snapshot_is_not_saved(new_run, finding):
    run = new_run("first")
    Trace(run / "trace", []).record("session_started", session=2)
    with pytest.raises(ValueError, match="no snapshot"):
        save_stage(run, finding)


def test_a_snapshot_that_differs_from_the_trace_is_refused(new_run, finding):
    run = new_run("first")
    other = new_run("other", {**FILES, "report.md": b"CLAIM"})
    snapshot = "snapshots/session-01.tar.gz"
    (run / snapshot).write_bytes((other / snapshot).read_bytes())
    with pytest.raises(ValueError, match="does not match the trace"):
        save_stage(run, finding)
    assert list(finding.iterdir()) == []


def test_links_made_by_the_agent_are_not_followed(new_run, finding, tmp_path):
    (tmp_path / "private.txt").write_text("private")
    run = new_run("first", link=("x.txt", str(tmp_path / "private.txt")))
    stage = save_stage(run, finding)
    assert not (stage / "x.txt").is_symlink() and not (stage / "x.txt").exists()


def test_a_reviewer_gets_neither_notes_nor_provenance(new_run, finding, tmp_path):
    stage = save_stage(new_run("first"), finding)
    shown = copy_for_review(stage, load_stage(stage), tmp_path / "original")
    names = {
        p.relative_to(tmp_path / "original").as_posix(): c
        for p, c in contents(tmp_path / "original").items()
    }
    assert names == {"report.md": b"claim", "analysis/run.py": b"print(1)"}
    assert shown["withheld"] == ["notes.md"]


def test_an_edited_stage_cannot_be_reviewed(new_run, finding):
    stage = save_stage(new_run("first"), finding)
    (stage / "report.md").write_text("edited")
    with pytest.raises(ValueError, match="Changed since 01-research was saved: report"):
        load_stage(stage)


def test_a_review_needs_the_same_data_and_image(new_run, finding, monkeypatch):
    provenance = load_stage(save_stage(new_run("first"), finding))
    same = {"datasets": {"cast": 1}}
    monkeypatch.setattr(cli, "image_digest", lambda image: "sha256:1")
    assert cli._image_for_review(provenance, same) == "lab:1"
    with pytest.raises(ValueError, match="data differ"):
        cli._image_for_review(provenance, {"datasets": {"cast": 2}})
    monkeypatch.setattr(cli, "image_digest", lambda image: "")
    with pytest.raises(ValueError, match="not on this computer"):
        cli._image_for_review(provenance, same)


@pytest.mark.parametrize(
    "arguments, problem",
    [
        (["configs/review.toml"], "needs --original"),
        (["configs/research.toml", "--original", "a/b"], "does not take --original"),
    ],
)
def test_only_a_review_takes_an_original(monkeypatch, arguments, problem):
    arguments[0] = str(cli.LAB / arguments[0])
    monkeypatch.setattr("sys.argv", ["calcofi_agent", "run", *arguments])
    with pytest.raises(SystemExit, match=problem):
        cli.main()


def test_findings_cannot_be_kept_in_this_repository(monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "_settings", lambda names: {names[0]: str(cli.LAB)})
    with pytest.raises(ValueError, match="inside this repository"):
        cli._findings()
    monkeypatch.setattr(cli, "_settings", lambda names: {names[0]: str(tmp_path)})
    assert cli._findings() == tmp_path / "calcofi"


def test_the_agent_cannot_supply_its_own_provenance(new_run, finding):
    run = new_run("first", {**FILES, findings.PROVENANCE: b"{}"})
    with pytest.raises(ValueError, match="provenance.json"):
        save_stage(run, finding)


def test_a_trace_is_saved_without_papers_and_grows(new_run, tmp_path):
    run = new_run("first")
    trace = Trace(run / "trace", [])
    trace.record("tool_result", tool="shell", text="output " * 5000)
    paper = trace.save_blob(b"paper", "pdf")
    details = {"original": paper}
    trace.record("tool_result", tool="retrieve_source", details=details)
    saved = save_trace(run, tmp_path / "traces")
    (output,) = (saved / "blobs").iterdir()
    assert output.read_text() == "output " * 5000
    assert read_events(saved) == read_events(run / "trace")

    trace.record("compacted", summary="short")
    save_trace(run, tmp_path / "traces")
    assert read_events(saved) == read_events(run / "trace")


def test_a_different_trace_is_not_overwritten(new_run, tmp_path):
    run = new_run("first")
    saved = save_trace(run, tmp_path / "traces") / "events.jsonl"
    saved.write_text("{}")
    with pytest.raises(ValueError, match="not an earlier copy"):
        save_trace(run, tmp_path / "traces")
    assert saved.read_text() == "{}"


@pytest.mark.parametrize("finding_name", [None, "example"])
def test_record_always_saves_the_trace(new_run, tmp_path, monkeypatch, finding_name):
    new_run("first")
    monkeypatch.setattr(cli, "RUNS", tmp_path / "runs")
    monkeypatch.setattr(cli, "_findings", lambda: tmp_path / "research")
    chosen = ["--finding", finding_name] if finding_name else []
    monkeypatch.setattr("sys.argv", ["calcofi_agent", "record", "first", *chosen])
    cli.main()
    assert (tmp_path / "research/traces/first/events.jsonl").exists()
    stage = tmp_path / "research/example/01-research"
    assert stage.exists() == bool(finding_name)
