from pathlib import Path

import pandas as pd


DEFAULT_DATASET = Path("data") / "indi-jsonl-BTCUSDT-w1-c1.jsonl"


def fix_timestamp(df):
    """Convert mixed millisecond and microsecond open times to datetimes in place."""
    open_time = df["open_time"].astype("int64")
    milliseconds = open_time < 100_000_000_000_000
    df["open_time"] = pd.to_datetime(
        open_time.where(~milliseconds, open_time * 1000), unit="us"
    )
    return df


def load_dataset(file=None):
    """Load a JSONL export from the given path or the repository's data directory."""
    if file is None:
        file = DEFAULT_DATASET
        if not file.is_file() and (Path("..") / file).is_file():
            file = Path("..") / file
    with pd.read_json(file, lines=True, chunksize=100_000) as reader:
        return pd.concat((fix_timestamp(chunk) for chunk in reader), ignore_index=True)


def extract_columns(df, columns, mapping=None):
    """Extract specified columns and optionally rename them."""
    out = df[columns].copy()
    if mapping:
        out = out.rename(columns=dict(zip(columns, mapping)))
    return out


def _cut_nm(df):
    out = df[["open", "high", "low", "close"]].copy()
    if not out.empty:
        out = (out - out["close"].iloc[0]).cumsum()
    out["open_time"] = df["open_time"]
    return out


def cut_m(df, index, m):
    """Return up to m rows going forward from index, relative to the first close."""
    return _cut_nm(df.iloc[index:index + m])


def cut_n(df, index, n):
    """Return up to n rows going backward from index, relative to the first close."""
    return _cut_nm(df.iloc[max(0, index - n + 1):index + 1][::-1])


def _window_dataframe(df, w=1, is_forward=True):
    rolling = df.rolling(w)
    out = pd.DataFrame()
    out["open_time"] = df["open_time"].iloc[w::w]
    out["open"] = rolling["open"].first() if is_forward else rolling["open"].last()
    out["high"] = rolling["high"].max()
    out["low"] = rolling["low"].min()
    out["close"] = rolling["close"].last() if is_forward else rolling["close"].first()
    out = pd.concat([df.iloc[[0]], out.dropna()])
    out[["open", "high", "low", "close"]] = out[["open", "high", "low", "close"]] * -1.0
    return out

def window_dataframe_m(df, c=1, w=1):
    out = _window_dataframe(df.iloc[:c * w + 1], w, is_forward=True)
    assert len(out) == c + 1, f"Expected length {c + 1}, but got {len(out)}"
    return out


def window_dataframe_n(df, c=1, w=1):
    out = _window_dataframe(df.iloc[:c * w + 1], w, is_forward=False)
    assert len(out) == c + 1, f"Expected length {c + 1}, but got {len(out)}"
    return out

def generate_opportunity(df):
    """Generate an opportunity DataFrame from the given windowed data."""
    # Placeholder implementation, replace with actual logic
    out = pd.Series()

    out["open_time"] = df["open_time"].iloc[0]

    out["d_gain"] = df["high"].argmax()
    out["gain"]   = df["high"].iloc[out["d_gain"]]

    out["d_pain"] = df["low" ].argmin()
    out["pain"]   = df["low"].iloc[out["d_pain"]]

    return out

def get_features(df, m=4, w=5):
    def fun(idx):
        if idx % 100 == 0:
            print(f"Processing index {idx}")
        try:
            cdm = cut_m(df, index=idx, m=m)
            wdm = window_dataframe_m(cdm, c=m, w=w)
            opp = generate_opportunity(wdm)
        except AssertionError as e:
            opp = pd.Series()
        return opp

    out = pd.concat(map(lambda s: s.to_frame().T, [ fun(idx) for idx in range(len(df)) ]), ignore_index=True)

    return out