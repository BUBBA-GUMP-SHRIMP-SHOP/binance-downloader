"""Load kline indicators and extract opportunities from cumulative OHLC windows."""

from pathlib import Path

import numpy as np
import pandas as pd
from numpy.lib.stride_tricks import sliding_window_view

DEFAULT_DATASET = Path("data") / "indi-jsonl-BTCUSDT-w1-c1.jsonl"
_OHLC = ["open", "high", "low", "close"]
_FEATURES = ["open_time", "d_gain", "gain", "d_pain", "pain"]


def fix_timestamp(df: pd.DataFrame) -> pd.DataFrame:
    """Convert mixed millisecond and microsecond open times in place."""
    open_time = df["open_time"].to_numpy(dtype=np.int64, copy=True)
    np.multiply(
        open_time, 1000, out=open_time, where=open_time < 100_000_000_000_000
    )
    df["open_time"] = pd.to_datetime(open_time, unit="us")
    return df


def load_dataset(file=None) -> pd.DataFrame:
    """Load a JSONL export from the given path, repository, or notebook directory."""
    if file is None:
        file = DEFAULT_DATASET
        if not file.is_file() and (Path("..") / file).is_file():
            file = Path("..") / file
    with pd.read_json(file, lines=True, chunksize=100_000) as reader:
        return pd.concat((fix_timestamp(chunk) for chunk in reader), ignore_index=True)


def extract_columns(df: pd.DataFrame, columns, mapping=None) -> pd.DataFrame:
    """Extract specified columns and optionally rename them."""
    out = df[columns].copy()
    if mapping is not None:
        out = out.rename(columns=dict(zip(columns, mapping)))
    return out


def _cut(df: pd.DataFrame) -> pd.DataFrame:
    prices = df[_OHLC]
    if not prices.empty:
        prices = (prices - prices["close"].iloc[0]).cumsum()
    return prices.assign(open_time=df["open_time"])


def cut_m(df: pd.DataFrame, index: int, m: int) -> pd.DataFrame:
    """Return up to m cumulative rows starting at index and moving forward."""
    return _cut(df.iloc[index:index + m])


def cut_n(df: pd.DataFrame, index: int, n: int) -> pd.DataFrame:
    """Return up to n cumulative rows starting at index and moving backward."""
    return _cut(df.iloc[max(0, index - n + 1):index + 1].iloc[::-1])


def _aggregate_blocks(blocks, is_forward=True):
    """Aggregate blocks whose last two axes contain rows and OHLC values."""
    first, last = (0, -1) if is_forward else (-1, 0)
    return np.stack(
        (
            blocks[..., first, 0],
            blocks[..., 1].max(axis=-1),
            blocks[..., 2].min(axis=-1),
            blocks[..., last, 3],
        ),
        axis=-1,
    )


def _window_dataframe(df: pd.DataFrame, c: int, w: int, is_forward: bool) -> pd.DataFrame:
    if c < 0 or w < 1:
        raise ValueError("c must be nonnegative and w must be positive")

    count = min(c, max(0, (len(df) - 1) // w))
    endpoints = df["open_time"].iloc[w:count * w + 1:w]
    blocks = df[_OHLC].iloc[1:count * w + 1].to_numpy(dtype=np.float64)
    blocks = blocks.reshape(count, w, len(_OHLC))
    valid = np.isfinite(blocks).all(axis=(1, 2)) & endpoints.notna().to_numpy()
    length = min(len(df), 1) + int(valid.sum())
    if length != c + 1:
        raise AssertionError(f"Expected length {c + 1}, but got {length}")

    windows = pd.DataFrame(
        _aggregate_blocks(blocks, is_forward), index=endpoints.index, columns=_OHLC
    )
    windows["open_time"] = endpoints.array
    out = pd.concat([df.iloc[:1], windows])
    out[_OHLC] = out[_OHLC] * -1.0
    return out


def window_dataframe_m(df: pd.DataFrame, c: int = 1, w: int = 1) -> pd.DataFrame:
    """Keep the anchor candle and aggregate c forward windows of width w."""
    return _window_dataframe(df, c, w, is_forward=True)


def window_dataframe_n(df: pd.DataFrame, c: int = 1, w: int = 1) -> pd.DataFrame:
    """Keep the anchor candle and aggregate c backward windows of width w."""
    return _window_dataframe(df, c, w, is_forward=False)


def generate_opportunity(df: pd.DataFrame) -> pd.Series:
    """Return the anchor time, extrema, and first window position of each extremum."""
    high, low = df["high"], df["low"]
    d_gain, d_pain = high.argmax(), low.argmin()
    return pd.Series(
        [df["open_time"].iloc[0], d_gain, high.iloc[d_gain], d_pain, low.iloc[d_pain]],
        index=_FEATURES,
        dtype=object,
    )


def get_features(df: pd.DataFrame, m: int = 4, w: int = 5) -> pd.DataFrame:
    """Extract m forward windows of width w per row, retaining missing results."""
    if m < 0 or w < 1:
        raise ValueError("m must be nonnegative and w must be positive")

    span = m * w + 1
    row_count = len(df)
    complete = max(0, row_count - span + 1)
    index = pd.RangeIndex(row_count)
    result = pd.DataFrame(
        {
            "open_time": df["open_time"].iloc[:0].reindex(index),
            "d_gain": pd.Series(pd.NA, index=index, dtype="Int64"),
            "gain": np.full(row_count, np.nan),
            "d_pain": pd.Series(pd.NA, index=index, dtype="Int64"),
            "pain": np.full(row_count, np.nan),
        }
    )
    if complete == 0:
        return result

    prices = df[_OHLC]
    if not prices.dtypes.eq(np.dtype("float64")).all():
        # Keep pandas arithmetic for nullable, integer, and lower-precision inputs.
        for start in range(complete):
            path = _cut(df.iloc[start:start + span])
            try:
                windows = window_dataframe_m(path, m, w)
            except AssertionError:
                continue
            if windows[["high", "low"]].notna().any().all():
                result.loc[start] = generate_opportunity(windows)
        return result

    prices = prices.to_numpy()
    slices = sliding_window_view(prices, span, axis=0).swapaxes(1, 2)
    has_time = df["open_time"].notna().to_numpy()
    # Limit the size of the materialized cumulative paths as window width grows.
    batch_size = max(1, 262_144 // span)
    for start in range(0, complete, batch_size):
        batch = slices[start:start + batch_size]
        relative = batch - batch[:, :1, 3:4]
        missing = np.isnan(relative)
        relative[missing] = 0
        cumulative = np.cumsum(relative, axis=1, out=relative)
        cumulative[missing] = np.nan

        blocks = cumulative[:, 1:].reshape(len(batch), m, w, len(_OHLC))
        valid = np.isfinite(blocks).all(axis=(1, 2, 3))
        for offset in range(w, span, w):
            valid &= has_time[start + offset:start + offset + len(batch)]
        if m == 0:
            valid &= ~np.isnan(cumulative[:, 0, [1, 2]]).any(axis=1)

        rows = start + np.flatnonzero(valid)
        windows = -_aggregate_blocks(blocks[valid])
        anchor = -cumulative[valid, 0]
        highs = np.column_stack((anchor[:, 1], windows[..., 1]))
        lows = np.column_stack((anchor[:, 2], windows[..., 2]))
        d_gain = np.argmax(np.where(np.isnan(highs), -np.inf, highs), axis=1)
        d_pain = np.argmin(np.where(np.isnan(lows), np.inf, lows), axis=1)
        positions = np.arange(len(rows))
        result.loc[rows, "open_time"] = df["open_time"].iloc[rows].array
        result.loc[rows, "d_gain"] = d_gain
        result.loc[rows, "gain"] = highs[positions, d_gain]
        result.loc[rows, "d_pain"] = d_pain
        result.loc[rows, "pain"] = lows[positions, d_pain]
    return result


def get_backward_highs(
    df: pd.DataFrame, features: pd.DataFrame, c: int = 6, w: int = 5
) -> pd.DataFrame:
    """Add backward window highs to dated feature rows, in feature order."""
    result = get_backward_extrema(df, features, c, w)
    return result[["open_time", *(f"high_{i}" for i in range(c + 1)), "gain"]]


def get_backward_extrema(
    df: pd.DataFrame, features: pd.DataFrame, c: int = 6, w: int = 5
) -> pd.DataFrame:
    """Keep dated feature rows and append the anchor and backward window extrema."""
    if c < 0 or w < 1:
        raise ValueError("c must be nonnegative and w must be positive")

    result = features.loc[features["open_time"].notna()].copy()
    anchors = pd.Index(df["open_time"]).get_indexer(result["open_time"])
    prices = df[_OHLC].to_numpy(dtype=np.float64, na_value=np.nan)
    has_time = df["open_time"].notna().to_numpy()
    span = c * w + 1
    offsets = np.arange(span)
    highs = np.full((len(result), c + 1), np.nan)
    lows = np.full_like(highs, np.nan)
    batch_size = max(1, 262_144 // span)

    for start in range(0, len(result), batch_size):
        batch = anchors[start:start + batch_size]
        matched = batch >= 0
        positions = batch[matched, None] - offsets
        rows = start + np.flatnonzero(matched)
        indices = positions.clip(min=0)
        relative = prices[indices] - prices[indices[:, :1], 3:4]
        missing = np.isnan(relative)
        relative[missing] = 0
        cumulative = np.cumsum(relative, axis=1, out=relative)
        cumulative[missing] = np.nan

        highs[rows, 0] = -cumulative[:, 0, 1]
        lows[rows, 0] = -cumulative[:, 0, 2]
        blocks = cumulative[:, 1:].reshape(len(rows), c, w, len(_OHLC))
        endpoints = indices[:, w::w]
        valid = np.isfinite(blocks).all(axis=(2, 3))
        valid &= (positions[:, w::w] >= 0) & has_time[endpoints]
        highs[rows, 1:] = np.where(valid, -blocks[..., 1].max(axis=2), np.nan)
        lows[rows, 1:] = np.where(valid, -blocks[..., 2].min(axis=2), np.nan)

    for window in range(c + 1):
        result[f"high_{window}"] = highs[:, window]
    for window in range(c + 1):
        result[f"low_{window}"] = lows[:, window]
    return result
