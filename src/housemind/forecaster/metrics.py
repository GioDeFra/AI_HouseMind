"""Scores of a quantile forecast and of data drift."""

import numpy as np

QUANTILES = np.array([0.1, 0.5, 0.9])


def pinball(y, q):
    """Mean pinball loss over P10, P50 and P90: the error a quantile forecast is trained and judged on."""
    y = np.asarray(y, dtype=float)[:, None]
    q = np.asarray(q, dtype=float)
    diff = y - q
    return float(np.mean(np.maximum(QUANTILES * diff, (QUANTILES - 1) * diff)))


def mae(y, p50):
    return float(np.mean(np.abs(np.asarray(y, dtype=float) - np.asarray(p50, dtype=float))))


def coverage(y, p10, p90):
    """Share of the observed values inside P10-P90: about 0.8 for a calibrated forecast."""
    y = np.asarray(y, dtype=float)
    return float(np.mean((y >= np.asarray(p10)) & (y <= np.asarray(p90))))


def scores(y, q):
    q = np.asarray(q, dtype=float)
    return {"pinball": pinball(y, q), "mae": mae(y, q[:, 1]), "coverage": coverage(y, q[:, 0], q[:, 2])}


def reference(values, bins=10):
    """Bin edges of a feature on the training data, kept with the model to measure drift later."""
    values = np.asarray(values, dtype=float)
    values = values[~np.isnan(values)]
    if values.size < bins:
        return None
    edges = np.unique(np.quantile(values, np.linspace(0, 1, bins + 1)))
    expected = np.histogram(np.clip(values, edges[0], edges[-1]), edges)[0] / values.size
    return {"edges": edges.tolist(), "expected": expected.tolist()}


def psi(ref, values, eps=1e-4):
    """Population stability index of recent values against the training reference.

    Usual reading: below 0.1 stable, 0.1-0.25 moderate change, above 0.25 the data have drifted.
    """
    values = np.asarray(values, dtype=float)
    values = values[~np.isnan(values)]
    if ref is None or values.size == 0:
        return None
    edges = np.asarray(ref["edges"])
    actual = np.histogram(np.clip(values, edges[0], edges[-1]), edges)[0] / values.size
    expected = np.asarray(ref["expected"])
    actual, expected = np.maximum(actual, eps), np.maximum(expected, eps)
    return float(np.sum((actual - expected) * np.log(actual / expected)))
