"""The model-comparison script's own pieces: the ridge baseline is correct and stays finite."""

import importlib.util
from pathlib import Path

import numpy as np

_spec = importlib.util.spec_from_file_location(
    "compare_models", Path(__file__).with_name("compare_models.py")
)
cm = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cm)


def test_ridge_recovers_a_log_linear_relation():
    rng = np.random.default_rng(0)
    x = rng.normal(size=(500, 3))
    ms = np.exp(1.0 + 0.5 * x[:, 0] - 0.25 * x[:, 2])
    pred = cm.Ridge(alpha=1e-6).fit(x, ms).predict(x)
    assert np.allclose(pred, ms, rtol=1e-4)


def test_ridge_ignores_constant_columns_and_clips_wild_predictions():
    x = np.column_stack([np.linspace(0, 1, 50), np.ones(50)])
    ms = np.exp(3 * x[:, 0])
    model = cm.Ridge().fit(x, ms)
    far = model.predict(np.array([[1e9, 1.0], [-1e9, 1.0]]))
    assert np.all(np.isfinite(far))
    assert far[0] <= np.exp(cm.LOG_MAX) and far[1] >= np.exp(cm.LOG_MIN)


def test_every_model_name_is_known():
    assert cm.MODELS == ("cost_line", "linear", "random_forest", "gbm_plain", "gbm_residual")
