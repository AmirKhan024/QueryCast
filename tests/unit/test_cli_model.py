"""Dataset resolution for `querycast-model`: partial or corrupt runs are never used silently."""

import json

import pytest

from querycast.cli_model import resolve_run


def _run(root, name, complete=True, manifest="ok"):
    run = root / name
    run.mkdir()
    (run / "workload.parquet").write_bytes(b"")
    if manifest == "ok":
        (run / "manifest.json").write_text(json.dumps({"complete": complete}), encoding="utf-8")
    elif manifest == "corrupt":
        (run / "manifest.json").write_text("{not json", encoding="utf-8")
    return run


def test_latest_skips_incomplete_and_corrupt_runs(tmp_path):
    good = _run(tmp_path, "20261201T000000Z")
    _run(tmp_path, "20261202T000000Z", complete=False)
    _run(tmp_path, "20261203T000000Z", manifest="corrupt")
    _run(tmp_path, "20261204T000000Z", manifest=None)
    assert resolve_run("latest", tmp_path) == good


def test_explicit_partial_run_needs_override(tmp_path):
    partial = _run(tmp_path, "r", complete=False)
    with pytest.raises(ValueError, match="not a complete run"):
        resolve_run(str(partial))
    assert resolve_run(str(partial), allow_incomplete=True) == partial


def test_missing_data_is_an_error(tmp_path):
    with pytest.raises(FileNotFoundError):
        resolve_run(str(tmp_path / "nope"))
    with pytest.raises(FileNotFoundError):
        resolve_run("latest", tmp_path)
