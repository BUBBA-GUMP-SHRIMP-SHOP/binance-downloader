import os
from math import isfinite
from pathlib import Path

from typing import TypedDict

import joblib
import numpy as np
from sklearn.metrics import confusion_matrix
import pandas as pd
from sklearn.pipeline import Pipeline
from sklearn.utils.validation import check_is_fitted

FEATURES = tuple(f"low_{i}" for i in range(7))
DEFAULT_MODEL = (
    Path(__file__).resolve().parents[4]
    / "notebooks/models/btcusdt-knn-n6-m4-w5.joblib"
)


def model_path() -> Path:
    return Path(os.getenv("SIGNAL_KNN_MODEL_PATH", str(DEFAULT_MODEL)))


def load_model() -> Pipeline:
    path = model_path()
    if not path.is_file():
        raise FileNotFoundError(f"Missing KNN pipeline at {path}. Set SIGNAL_KNN_MODEL_PATH.")
    model = joblib.load(path)
    if not isinstance(model, Pipeline) or tuple(getattr(model, "feature_names_in_", ())) != FEATURES:
        raise ValueError(f"Expected a fitted pipeline with inputs {FEATURES}")
    check_is_fitted(model)
    return model


def _features(row: dict[str, float]) -> pd.DataFrame:
    if not row.keys() >= set(FEATURES):
        raise ValueError("Provide all seven features low_0 through low_6")
    values = [row[name] for name in FEATURES]
    if not all(map(isfinite, values)):
        raise ValueError("Low features must be finite")
    return pd.DataFrame([values], columns=FEATURES)


def predict(model: Pipeline, row: dict[str, float]) -> float:
    return float(model.predict(_features(row))[0])


def nearest_three(model: Pipeline, row: dict[str, float]) -> list[dict]:
    scaled = model[:-1].transform(_features(row))
    regressor = model[-1]
    distances, indices = regressor.kneighbors(scaled, n_neighbors=3)
    # The pinned sklearn regressor stores the fitted targets in training order.
    return [
        {
            "index": int(i),
            "distance": float(d),
            "log10_pain": float(regressor._y[i]),
            "pain": 10 ** float(regressor._y[i]),
        }
        for i, d in zip(indices[0], distances[0], strict=True)
    ]

class PainMatrix(TypedDict):
    buckets: list[str]
    samples: int
    probabilities: list[list[float]]


def pain_matrix(model: Pipeline) -> PainMatrix:
    """Notebook joint probabilities, actual rows and predicted columns."""
    with np.load(model_path().with_suffix(".holdout.npz"), allow_pickle=False) as data:
        actual = data["actual"]
        features = pd.DataFrame(data["features"], columns=FEATURES)
        edges = data["edges"]
    predicted = model.predict(features)
    buckets = pd.IntervalIndex.from_breaks(edges, closed="left")
    rows = buckets.get_indexer(actual)
    columns = buckets.get_indexer(predicted)
    if not len(actual) or (rows < 0).any() or (columns < 0).any():
        raise ValueError("Pain values outside configured buckets")
    matrix = confusion_matrix(rows, columns, labels=list(range(len(buckets))), normalize="all")
    return {
        "buckets": [f"[{b.left:g}, {b.right:g})" for b in buckets],
        "samples": len(actual),
        "probabilities": matrix.tolist(),
    }
