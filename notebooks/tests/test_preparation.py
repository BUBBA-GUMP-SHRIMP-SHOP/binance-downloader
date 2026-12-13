import unittest

import pandas as pd
from kline_opportunity_extractor import preparation


class PreparationTests(unittest.TestCase):
    def test_features_use_full_horizon_and_keep_incomplete_rows(self):
        candles = pd.DataFrame(
            {
                "open_time": pd.date_range("2020", periods=6, freq="min"),
                "open": [0.0] * 6,
                "high": [0.0, 3.0, -5.0, 1.0, -1.0, 2.0],
                "low": [0.0, 4.0, 1.0, -1.0, 2.0, -3.0],
                "close": [0.0] * 6,
            },
            index=[10, 10, 20, 20, 30, 30],
        )

        features = preparation.get_features(candles, m=2, w=2)

        self.assertEqual(len(features), len(candles))
        self.assertEqual(features.iloc[0].tolist(), [candles.open_time.iloc[0], 2, 1, 1, -4])
        self.assertEqual(features.iloc[1].open_time, candles.open_time.iloc[1])
        self.assertTrue(features.iloc[2:].isna().all().all())

    def test_backward_windows_reverse_open_and_close(self):
        path = pd.DataFrame(
            {
                "open_time": pd.date_range("2020", periods=3, freq="min")[::-1],
                "open": [0.0, 1.0, 2.0],
                "high": [0.0, 4.0, 5.0],
                "low": [0.0, -6.0, -7.0],
                "close": [0.0, 8.0, 9.0],
            }
        )

        windows = preparation.window_dataframe_n(path, c=1, w=2)

        self.assertEqual(windows.index.tolist(), [0, 2])
        self.assertEqual(windows.iloc[1].tolist(), [path.open_time.iloc[2], -2, -5, 7, -8])
