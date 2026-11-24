# kline-web-provider

A Rocket web server for archived Binance spot klines.

Run from the workspace root:

```bash
cargo run -p kline-web-provider
```

Downloader settings can be passed after Cargo's `--` separator:

```bash
cargo run -p kline-web-provider -- --destination /mnt/archive --jobs 8 --no-progress
```

The provider shares the downloader's options: `--destination` / `-d`,
`--jobs` / `-j` (default 20, range 1–256), `--no-progress`, and `--quiet` / `-q`.
They apply to downloads prepared by all endpoints. The destination also controls
where the provider reads archives. Quiet mode suppresses routine downloader output
and takes precedence over `--no-progress`; Rocket logging is configured separately.
The provider accepts no URL filename or stdin input because HTTP requests determine
the required archives. Use `--help` to list the options.

The server listens at `http://127.0.0.1:8000` by default:

- `GET /` returns the service name.
- `GET /health` returns `ok`.

- `POST /klines` downloads required monthly archives first, then streams matching
  rows as `text/csv` in chronological month order.

```bash
curl http://127.0.0.1:8000/klines \
  -H 'Content-Type: application/json' \
  -d '{"date":"2026-11-17T18:00:00Z","symbol":"BTCUSDT","window":10,"clusters":3}'
```

All three POST endpoints take `kline_retriever::retrieval_config::RetrievalConfig`
as JSON payload:

- `date`: RFC 3339 anchor date, stored in UTC. Defaults to the current time.
- `symbol`: required symbol (`[A-Za-z0-9_]+`).
- `window`: positive integer (minutes). Defaults to 1.
- `clusters`: positive integer up to `50000`. Defaults to 1.

The resolved retrieval span is `window * clusters` minutes in the past from a
corrected start date. After download preparation, the server resolves the latest
available row at or before `date`:

- exact timestamp => `Match`
- earlier timestamp => `Corrected`
- none available => `None` and no data rows are emitted

Add `?includeConfigMeta=true` to `/klines`, `/klines-jsonl`, or `/indi-jsonl` to
prepend one JSON line containing `RetrievalConfigMeta` (`startDate`, `window`,
`clusters`, `correctedStartDate`, `endDate`) before normal output. The metadata
line does not count toward the row limit or an INDI aggregation window.

Without `--destination`, the archive root follows the shared `archive` crate: `ARCHIVE_BASE_PATH`, then the
OS data directory, then the current directory, with `binance-archive` appended.
Before streaming, the endpoint queues every month touched by the inclusive range
through `binance-downloader` and waits for completion. If correcting the anchor
adds earlier months to the span, the endpoint prepares them before streaming.
Existing nonempty files are
reused. Download preparation is serialized across requests to prevent conflicting
writes, and continues to completion if a waiting request disconnects.

Download failures and unavailable archives (including Binance HTTP 404) are
silently skipped in the HTTP response. The endpoint streams the locally available
rows, even when some months are missing. If no rows are available, it returns
HTTP 200 with an empty CSV body.

Extra fields, nulls, invalid dates, and spans outside the supported date range
return HTTP 422. Malformed
JSON returns HTTP 400. Archive errors before the first matching row return HTTP
500. Errors after streaming starts terminate the body with a read error, since
HTTP headers have already been sent. Client disconnects stop the publisher by
dropping the channel receiver.

## JSON Lines

`POST /klines-jsonl` accepts the same JSON request as `/klines` and reuses its
validation, download preparation, and chronological archive stream. Download
failures remain silent and only available data is returned.

```bash
curl --no-buffer http://127.0.0.1:8000/klines-jsonl \
  -H 'Content-Type: application/json' \
  -d '{"date":"2025-01-01T00:01:00Z","window":10,"clusters":1,"symbol":"BTCUSDT"}'
```

The response is `application/x-ndjson`, one JSON object per line, containing
CSV columns 0–5 as JSON numbers plus an `interpolated` marker:

```json
{"open_time":1735689600000000,"open":1.25,"high":2.5,"low":1.0,"close":2.0,"volume":100.5,"interpolated":0.0}
```

`open_time` preserves the archive's timestamp unit (milliseconds before 2025,
microseconds from January 2025). Decimal values retain their precision as JSON
numbers. Invalid numeric values or missing columns fail with HTTP 500 before the
first row, or a body read error if streaming has begun. `/klines` continues to
return the original CSV rows.

### Fill missing minutes

Add `?carry-forward=true` to `/klines-jsonl` to fill missing one-minute steps between
returned rows. Each inserted row gets the missing `open_time` and copies all five
other fields from the preceding row. The next real row replaces those values.
Filling is incremental, including gaps across ZIP files and the 2025 timestamp
unit transition. It does not add rows before the first real row or after the last.
Omitting `carry-forward` or using `carry-forward=false` returns only archived rows.

```bash
curl --no-buffer 'http://127.0.0.1:8000/klines-jsonl?carry-forward=true' \
  -H 'Content-Type: application/json' \
  -d '{"date":"2025-01-01T00:10:00Z","window":10,"clusters":1,"symbol":"BTCUSDT"}'
```

### Gain

Add `?gain=true` to return the GAIN percentage for consecutive rows, using
[Romeo Disca's GAIN formula](https://romeo-disca.medium.com/a-more-robust-kpi-for-profits-and-losses-c0aa5ea115c2).
For each of `open`, `high`, `low`, `close`, and `volume`, let `r = later / former`:

- `100 * (r - 1)` when `r >= 1`.
- `100 * (1 - 1/r)` when `r < 1`.

Each result keeps the former row's `open_time`. N input rows produce N−1 gain
rows; empty or single-row inputs produce an empty response. Combine with
`?carry-forward=true&gain=true` to fill gaps before calculating gain. Unchanged
carried values produce zero gain.

The calculation lives in `src/gain.rs`. Derived gains use finite floating-point
numbers truncated toward zero to at most five decimal places (without padding
trailing zeros). Equal nonnegative values, including two zeros, produce zero. Undefined
zero transitions, negative values, and non-finite calculations produce JSON `null`
for that field. Normal JSONL output keeps its original decimal precision.

Every JSONL row includes `interpolated`: `0.0` for an original archive row and
`1.0` for a row inserted by carry-forward. Gain output retains the former row's
marker, matching its `open_time`; this marker is not part of the gain calculation.

## INDI JSONL aggregation

`POST /indi-jsonl` first queues and awaits all monthly downloads required by the
fully resolved, cluster-expanded date range. Existing nonempty archives are
reused. Download preparation must succeed before any archive reader, gain
processing, or aggregation starts. A failed required download (including HTTP
404) returns HTTP 503 instead of serving partial data.

`POST /indi-jsonl` accepts the same JSON body and always applies carry-forward followed by gain, equivalent to
`/klines-jsonl?carry-forward=true&gain=true`. It then groups consecutive gain rows
into nonoverlapping windows of `window` rows, producing up to `clusters` NDJSON
lines (`clusters` defaults to 1). It emits complete windows only; insufficient
available data can result in fewer lines, including an empty response.

```bash
curl --no-buffer http://localhost:8000/indi-jsonl \
  -H 'Content-Type: application/json' \
  -d '{"date":"2026-07-01T00:00:00Z","window":10,"clusters":3,"symbol":"BTCUSDT"}'
```

This request resolves `endDate` to `2026-06-30T23:30:00Z` and aggregates the 30 gain
rows into three windows of ten, when all required data is available.
Each output object contains:

- `open_time`: the first gain row's opening timestamp, preserving archive units.
- `window`: the number of gain rows in the aggregation.
- `interpolated`: the sum of the rows' interpolation markers divided by `window`.
- `s_open`, `s_high`, `s_low`, `s_close`: first `open`, maximum `high`, minimum
  `low`, and last `close` across the gain rows, respectively.
- `v_open`, `v_high`, `v_low`, `v_close`: first, maximum, minimum, and last volume
  gain, respectively.

Undefined gains retain JSON `null`. An extremum is `null` if any contributing
value for that extremum is undefined. Open and close preserve the first and last
values, including nulls. Upstream streaming errors propagate as body read errors.
