from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np
import pandas as pd

from kline_opportunity_extractor.knn import (
    train_knn_regressor,
    save_knn_regressor,
    load_knn_regressor,
    correct_pain,
    pain_bucket_codes,
    pain_confusion_matrix,
    gain_confusion_matrix,
)


class GainTests(unittest.TestCase):
    def test_gain_joint_probabilities(self):
        matrix = gain_confusion_matrix([0.31, 0.4, np.nan], [0.4, 2.5, 0.32])
        expected = np.zeros((5, 5))
        expected[0, 1] = expected[1, 4] = 0.5
        np.testing.assert_allclose(matrix, expected)
        self.assertEqual(matrix.index.name, "Actual")
        self.assertEqual(matrix.columns.name, "Predicted")


class PainTests(unittest.TestCase):
    def test_pain_threshold_and_edges(self):
        np.testing.assert_allclose(
            correct_pain([1, -1.99, -2, -10, np.nan]),
            [np.nan, np.nan, np.log10(2), 1, np.nan],
        )
        raw = -np.power(10.0, [0.31, 0.4, 0.8, 1.2, 1.6, 2.0, 3])
        np.testing.assert_array_equal(pain_bucket_codes(correct_pain(raw)), [3, 4, 8, 12, 16, 20, 20])

    def test_regression_predicts_continuous_log_pain(self):
        df = pd.DataFrame({f"low_{i}": range(10) for i in range(7)})
        df["pain"] = -np.arange(2, 12)
        result = train_knn_regressor(df)
        predictions = result["regressor"].predict(result["X_test"])
        self.assertEqual(predictions.dtype.kind, "f")
        self.assertTrue(np.all((predictions > 0.3) & (predictions < 1)))

    def test_joint_probabilities_include_empty_buckets(self):
        actual = pd.Series([0.31, 0.39, 2.1, np.nan], index=[7, 3, 9, 1])
        matrix = pain_confusion_matrix(actual, [0.4, 0.79, 2.5, 0.32])
        expected = np.zeros((21, 21))
        expected[3, 4] = 1 / 3
        expected[3, 7] = 1 / 3
        expected[20, 20] = 1 / 3
        np.testing.assert_allclose(matrix, expected)

    def test_pipeline_round_trip(self):
        df = pd.DataFrame({f"low_{i}": range(10) for i in range(7)})
        df["pain"] = -np.arange(2, 12)
        result = train_knn_regressor(df)
        original = result["regressor"]
        with TemporaryDirectory() as directory:
            path = Path(directory) / "models" / "knn.joblib"
            save_knn_regressor(original, path)
            loaded = load_knn_regressor(path)
        np.testing.assert_array_equal(loaded.feature_names_in_, original.feature_names_in_)
        np.testing.assert_array_equal(
            loaded.predict(result["X_test"]), original.predict(result["X_test"])
        )
