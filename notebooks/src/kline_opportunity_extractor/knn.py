from pathlib import Path

import joblib
import pandas as pd
import numpy as np

from sklearn.metrics import confusion_matrix
from sklearn.model_selection import train_test_split
from sklearn.neighbors import KNeighborsRegressor
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler


PAIN_EDGES = [i / 10 + .3 for i in range(5)] + [np.inf]
PAIN_BUCKETS = pd.IntervalIndex.from_breaks(PAIN_EDGES, closed="left")


def correct_pain(pain):
    """Return log10(-pain), masking magnitudes below 2 before taking the log."""
    magnitude = -pd.Series(pain, dtype=float)
    return np.log10(magnitude.where(magnitude >= 2.0))


def pain_bucket_codes(pain):
    """Convert continuous log10 pain to zero-based log10 bucket codes."""
    return pd.cut(pain, PAIN_EDGES, right=False, labels=False)


def pain_confusion_matrix(actual, predicted):
    """Joint probabilities for continuous log10 pain pairs, excluding missing pairs."""
    return _log_confusion_matrix(actual, predicted, "pain")


def gain_confusion_matrix(actual, predicted):
    """Joint probabilities for log10 gain pairs using the same buckets as pain."""
    return _log_confusion_matrix(actual, predicted, "gain")


def _log_confusion_matrix(actual, predicted, metric):
    pairs = pd.DataFrame({"Actual": np.asarray(actual), "Predicted": np.asarray(predicted)}).dropna()
    if pairs.empty or not np.isfinite(pairs).all().all() or (pairs < PAIN_EDGES[0]).any().any():
        raise ValueError(f"Expected finite log10 {metric} pairs at or above {PAIN_EDGES[0]}")
    pairs = pairs.apply(pain_bucket_codes)
    labels = range(len(PAIN_BUCKETS))
    probabilities = confusion_matrix(
        pairs["Actual"], pairs["Predicted"], labels=list(labels), normalize="all"
    )
    return pd.DataFrame(
        probabilities,
        index=PAIN_BUCKETS.rename("Actual"),
        columns=PAIN_BUCKETS.rename("Predicted"),
    )


def _train_knn_regressor(df, target, features):
    """Fit on raw signed pain and return a regressor predicting log10 pain."""
    y = df.dropna()
    X = df.loc[y.index, features]

    X_train, X_test, y_train, y_test = train_test_split(
        X, y, test_size=0.2, random_state=42
    )
    regressor = make_pipeline(
        StandardScaler(),
        KNeighborsRegressor(n_neighbors=5, weights="uniform", metric="minkowski", p=2),
    )
    regressor.fit(X_train, y_train)

    return {
        "regressor": regressor,
        "X_test": X_test,
        "y_test": y_test
    }
def train_knn_regressor(df):
    return _train_knn_regressor(
        df,
        target=["pain", "gain"],
        features=["low_0", "low_1", "low_2", "low_3", "low_4", "low_5", "low_6"]
        + ["high_0", "high_1", "high_2", "high_3", "high_4", "high_5", "high_6"]
    )


DEFAULT_MODEL = Path("models/btcusdt-knn-n6-m4-w5.joblib")


def save_knn_regressor(regressor, path=DEFAULT_MODEL):
    """Persist the fitted scaler and regressor together, excluding evaluation data."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    joblib.dump(regressor, path, compress=3)


def load_knn_regressor(path=DEFAULT_MODEL):
    """Load a trusted pipeline using the same scikit-learn environment as training."""
    return joblib.load(path)


def save_knn_holdout(result, path=DEFAULT_MODEL):
    """Save evaluation data and bucket boundaries for the signal provider."""
    np.savez_compressed(
        Path(path).with_suffix(".holdout.npz"),
        features=result["X_test"].to_numpy(),
        actual=result["y_test"].to_numpy(),
        edges=PAIN_EDGES,
    )
