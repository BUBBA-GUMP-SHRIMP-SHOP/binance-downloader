# Signal provider

Run `uv run signal-provider` from this directory as a stdio MCP server.
Each process loads the model in `enter` and automatically applies `start` on success.
The first `get_state()` returns `wait`. A failed load stops startup.

- `get_state()` returns the current state and allowed events.
- `transition(event)` applies one event and returns the updated state and allowed events.
  Invalid events produce a tool error and leave the state unchanged.

```mermaid
---
config:
  theme: forest
---
stateDiagram-v2
    enter --> wait: start
    wait --> wait: noop
    wait --> holdCall: call
    holdCall --> wait: sell
    holdCall --> holdCall: noop
```

In `wait` only `noop` and `call` are available. In `holdCall` use `sell` to return to `wait`.
The tools only track state and never place orders.

Run tests with `uv run python -m unittest discover -s tests`.

## Timeseries resources

Set `KLINE_TIMESERIES_PROVIDER_BASE_URL` to the Rocket service URL
(default `http://127.0.0.1:8000`). Reads leave the signal state unchanged.

- `kline-timeseries-provider://ohlc` reads BTCUSDT with 10 history groups of 5 minutes each.
- `kline-timeseries-provider://ohlc/{symbol}/{groups}/{minutes_per_group}/{field}`
  accepts `open`, `high`, `low`, `close` or `all`.
  For example, `kline-timeseries-provider://ohlc/BTCUSDT/2/5/low` returns the
  metadata line followed by one row containing low_0, low_1 and low_2.

The first JSONL line contains newest-first timestamp and gain pairs. The
`all` option uses close gains for metadata and returns one OHLC row per group.
Index zero is the current group.

## KNN predictions

On startup in `enter`, the server loads the fitted pipeline once from
`notebooks/models/btcusdt-knn-n6-m4-w5.joblib` in the repository. Set
`SIGNAL_KNN_MODEL_PATH` to override the path. For Docker, mount the trusted
joblib file read-only at `/app/model.joblib`. Only load trusted files because
joblib can execute code. Restart the server after replacing the model.

Call `predict_knn` with the data row from
`kline-timeseries-provider://ohlc/BTCUSDT/6/5/low` as the `row` argument.
For example,

```json
{"row":{"low_0":0.0,"low_1":0.1,"low_2":0.2,"low_3":0.3,"low_4":0.4,"low_5":0.5,"low_6":0.6}}
```

The result is the predicted log10 pain for the negative-direction model.
Prediction does not advance the state machine.

## Automatic nearest neighbors

The server reads `kline-timeseries-provider://ohlc/BTCUSDT/6/5/low` at startup
and every 10 seconds in both `wait` and `holdCall`. Failed polls retry on the
next cycle without adding a trajectory point.

Call `get_latest_knn()` to read the cached result. Its status is `pending`,
`ready` or `error`. A ready result includes the UTC update time,
the newest group's opening timestamp in milliseconds, and three neighbors
in increasing distance order. Each neighbor contains its zero-based index
in the fitted training split, standardized Euclidean distance, and observed
log10 pain. The separate `predict_knn` tool still uses five neighbors.

## Pain evaluation and signals

During `enter`, the provider reads the matching `.holdout.npz` beside the model
and calculates the jointly normalized confusion matrix. Regenerate both files
with the notebook training cell. For Docker also mount the evaluation file at
`/app/model.holdout.npz` read-only. Missing evaluation data prevents startup.

`get_pain_confusion_matrix()` returns the sample count, ordered log10 pain
buckets for both axes, and probabilities with actual rows and predicted columns.
Empty buckets remain present.

## Simulated purchase and sale

Each observation uses the same Binance snapshot for the latest raw BTCUSDT
close (`price`) and model features. No orders are placed. A manual transition
also fetches a fresh snapshot and fails without changing state if unavailable.

In `wait`, `predicted_kpi` compares the current prediction against the three
live neighbors. CALL requires it to fall strictly below 90% of the previous
predicted KPI. The first poll sets a baseline. CALL enters `holdCall` and
records the price, UTC observation date, prediction, predicted KPI and a copy
of all three neighbors and distances. The timestamp is the observation time,
not the candle opening time or an exchange fill.

During the hold, `actual_pain` is the current percentage drop from purchase,
floored at zero. It falls on recovery. The entry observation starts at zero.
The trailing KPI compares that pain with the original three neighbors.
The first value initializes `kpi_threshold`, which follows the running minimum.
A strict rise above that minimum triggers SELL and returns to `wait`.
The SELL frame retains the purchase details and threshold. The next wait
comparison uses the SELL observation's predicted KPI as its baseline.

`get_prediction_trajectory()` returns the current hold's observations in
chronological order. SELL clears the trajectory. `get_latest_knn()` and the
WebSocket report both current and purchase values, including
`purchase_price`, `purchase_date`, `purchase_predicted_pain`,
`purchase_predicted_kpi` and `purchase_neighbors`. These fields and
`actual_pain` are null outside a purchase. Restarting clears in-memory state.

## Recommendation WebSocket

Connect to `ws://127.0.0.1:9102/ws` with the Docker HTTP transport.
The stream is read-only. Local browser origins and clients without an Origin
header are supported. Each frame is one JSON object. A new connection
receives the latest event with `replay: true`, if available. Each successful
poll and manual action emits a new frame, including `noop`. Slow subscribers
may be disconnected.

`pain` remains an alias for the current `predicted_pain`. Neighbor pain and
predicted pain are raw magnitudes obtained by raising 10 to the log10 value.
The model and confusion matrix retain log10 units. The following formulas
apply to the corresponding fields in each message.

```python
predicted_kpi = sqrt(sum(abs(n["pain"] - predicted_pain) * n["distance"] for n in neighbors))
if purchase_price is None:
    kpi = predicted_kpi
else:
    actual_pain = max(0, 100 * (purchase_price - price) / purchase_price)
    kpi = sqrt(sum(abs(n["pain"] - actual_pain) * n["distance"] for n in purchase_neighbors))
```
