"""Model artifacts: safe ids, text-only formats, and refusal of mismatched or tampered models.

A model directory is loaded by the API service later, so a bad or tampered artifact must fail
loudly instead of silently producing nonsense predictions (or running code, as pickle could).
"""

import json

import numpy as np
import pytest

from querycast.predictor.features import FEATURE_NAMES
from querycast.predictor.model import CostBaseline, GbmModel, TrainedPredictor, load, save


@pytest.fixture
def saved(tmp_path):
    rng = np.random.default_rng(0)
    x = rng.uniform(0, 10, (100, len(FEATURE_NAMES)))
    model = GbmModel(num_rounds=5).fit(x, np.exp(x[:, 0] / 3))
    save(TrainedPredictor(model, CostBaseline(), 2.0, {}), tmp_path, "m1")
    return tmp_path


@pytest.mark.parametrize(
    "bad_id", ["", "..", "../m1", "a/b", "a\\b", "m1 ", "-x", "x" * 65, "m1;rm", "C:"]
)
def test_unsafe_model_ids_are_rejected(saved, bad_id):
    with pytest.raises(ValueError, match="invalid model id"):
        load(saved, bad_id)
    with pytest.raises(ValueError, match="invalid model id"):
        save(load(saved, "m1"), saved, bad_id)


def test_existing_model_is_never_overwritten(saved):
    with pytest.raises(FileExistsError):
        save(load(saved, "m1"), saved, "m1")


def test_artifacts_are_text_only(saved):
    for path in (saved / "m1").iterdir():
        path.read_text(encoding="utf-8")  # raises on binary content
        assert path.suffix in {".txt", ".json"}


def _tamper(saved, **changes):
    meta_path = saved / "m1" / "meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta.update(changes)
    meta_path.write_text(json.dumps(meta), encoding="utf-8")


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"format": "pickle"}, "unsupported model format"),
        ({"feature_version": "0"}, "features v0"),
        ({"feature_names": [*FEATURE_NAMES[:-1], "actual_rows"]}, "doesn't produce"),
        ({"feature_names": list(reversed(FEATURE_NAMES))}, "disagree on features"),
        ({"interval_factor": 0.5}, "invalid interval_factor"),
        ({"interval_factor": float("nan")}, "invalid interval_factor"),
        ({"interval_factor": 1e9}, "invalid interval_factor"),
        ({"feature_names": [FEATURE_NAMES[0], FEATURE_NAMES[0]]}, "doesn't produce"),
        ({"model_sha256": "0" * 64}, "hash does not match"),
        ({"baseline": {"intercept": 0, "slope": 1, "evil": 2}}, "invalid baseline"),
        ({"offset": {"intercept": float("inf"), "slope": 1}}, "invalid baseline"),
    ],
)
def test_tampered_metadata_is_refused(saved, changes, message):
    _tamper(saved, **changes)
    with pytest.raises(ValueError, match=message):
        load(saved, "m1")


def test_modified_model_file_is_refused(saved):
    """The model file can't be swapped or edited without updating the hash in its metadata."""
    path = saved / "m1" / "model.txt"
    path.write_text(
        path.read_text(encoding="utf-8").replace("leaf_value=", "leaf_value=9"), encoding="utf-8"
    )
    with pytest.raises(ValueError, match="hash does not match"):
        load(saved, "m1")
