import json
from dataclasses import replace

import duckdb
import pytest

from calcofi import prepare


def test_manifest_records_sources_and_rows(prepared):
    manifest = json.loads((prepared / "prepared" / "manifest.json").read_text())
    assert manifest["datasets"]["bottle"]["rows"] == 7
    assert manifest["datasets"]["zooplankton"]["rows"] == 2
    source = manifest["sources"]["bottle"]
    assert source["md5"] == prepare.SOURCES["bottle"].md5
    assert source["retrieved_at"]


def test_verified_files_are_reused_without_downloading(prepared, monkeypatch):
    def no_network(*args, **kwargs):
        raise AssertionError("downloaded a file that was already present")

    monkeypatch.setattr(prepare.urllib.request, "urlopen", no_network)
    prepare.prepare()


def test_changed_upstream_file_is_rejected(upstream):
    changed = upstream / prepare.SOURCES["net"].filename
    changed.write_text(changed.read_text() + "N3,T1\n")
    with pytest.raises(prepare.SourceError, match="does not match the pinned release"):
        prepare.prepare()
    raw = upstream.parent / "data" / "raw"
    assert not list(raw.glob("Net.csv*"))
    assert not (upstream.parent / "data" / "prepared" / "manifest.json").exists()


def test_changed_local_file_is_rejected_and_kept(prepared):
    local = prepared / "raw" / prepare.SOURCES["cruise"].filename
    local.write_text("edited")
    with pytest.raises(prepare.SourceError, match="does not match"):
        prepare.prepare()
    assert local.read_text() == "edited"


def test_unavailable_source_is_reported(upstream):
    (upstream / prepare.SOURCES["tow"].filename).unlink()
    with pytest.raises(prepare.SourceError, match="Could not download"):
        prepare.prepare()


def edit_source(upstream, monkeypatch, name, old, new):
    """Change a source file and accept its new checksum."""
    source = prepare.SOURCES[name]
    path = upstream / source.filename
    text = path.read_text(encoding=source.encoding)
    assert old in text
    path.write_text(text.replace(old, new), encoding=source.encoding)
    monkeypatch.setitem(
        prepare.SOURCES, name, replace(source, md5=prepare.file_md5(path))
    )


def test_missing_column_is_reported(upstream, monkeypatch):
    edit_source(upstream, monkeypatch, "bottle", "RecInd", "Record")
    with pytest.raises(prepare.SourceError, match="RecInd"):
        prepare.prepare()


def test_unparseable_value_fails_instead_of_becoming_missing(upstream, monkeypatch):
    edit_source(upstream, monkeypatch, "bottle", "33.4", "bad")
    with pytest.raises(duckdb.ConversionException):
        prepare.prepare()


def test_duplicate_parent_rows_do_not_multiply_observations(upstream, monkeypatch):
    path = upstream / prepare.SOURCES["tow"].filename
    row = path.read_text().splitlines()[1]
    edit_source(upstream, monkeypatch, "tow", row, f"{row}\n{row}")
    with pytest.raises(prepare.SourceError, match="unique keys"):
        prepare.prepare()
