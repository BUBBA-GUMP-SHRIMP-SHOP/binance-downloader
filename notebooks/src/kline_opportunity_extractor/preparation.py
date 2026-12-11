import pandas as pd

def fix_timestamp(df):
    """Convert millisecond open times to microseconds in place."""
    open_time = df["open_time"].astype("int64")
    milliseconds = open_time < 100_000_000_000_000
    df["open_time"] = open_time.where(~milliseconds, open_time * 1000)
    df["open_time"] = pd.to_datetime(df["open_time"], unit="us")
    # df = df.sort_values("open_time", ascending=False)
    return df
def load_dataset(file="../data/indi-jsonl-BTCUSDT-w1-c1.jsonl"):
    return fix_timestamp(pd.read_json(file, lines=True))
def extract_columns(df, columns, mapping=None):
    """Extract specified columns and optionally rename them based on the provided mapping."""
    df_extracted = df[columns].copy()
    if mapping:
        df_extracted = df_extracted.rename(
            columns=dict(zip(columns, mapping))
        )
    return df_extracted

def _cut_nm(df, isM=True):
    columns = ["open", "high", "low", "close"]
    out = df[columns]
    if out.empty:
        return out
    out = out.sub(out["close"].iloc[0]) if isM else out.add(out["close"].iloc[0])
    out = out.cumsum()
    out["open_time"] = df["open_time"]
    return out
def cut_m(df, index, m):
    """Return rows through index + m, relative to the first close."""
    return _cut_nm(df.iloc[index:index + m], isM=True)
def cut_n(df, index, n):
    """Return up to n + 1 rows backward, relative to the first close."""
    return _cut_nm(df.iloc[index - n + 1:index + 1][::-1])

def _window_dataframe(df, w=1, isM=True):
    g = df.rolling(w)

    out = pd.DataFrame()
    out["open_time"]    = df["open_time"][::w]
    out["open"]         = g["open"] .first()    if isM else g["open"] .last()
    out["high"]         = g["high"] .max()
    out["low"]          = g["low"]  .min()
    out["close"]        = g["close"].last()     if isM else g["close"].first()
    out = out.dropna()
    out = pd.concat([df.iloc[[0]], out])
    return out
def window_dataframe_m(df, c=1, w=1):
    out = _window_dataframe(df.copy().iloc[:c * w + 1], w, isM=True)
    assert len(out) == c + 1, f"Expected length {c + 1}, but got {len(out)}"
    return out
def window_dataframe_n(df, c=1, w=1):
    out = _window_dataframe(df.copy().iloc[:c * w + 1], w, isM=False)
    assert len(out) == c + 1, f"Expected length {c + 1}, but got {len(out)}"
    return out

