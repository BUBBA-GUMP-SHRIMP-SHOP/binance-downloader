# Order of caluclations

- btcusdt get last 5 years
  - d
- btcusdt calc
  - features.to_csv("data/features-btcusdt-m4-w5.csv", index=False)
- analyze features
  - result.to_csv("data/btcusdt-learn-dataset-n6-m4-w5.result.csv")
- knn
  - generating model for further observations
  - save knn model
    ```python
    # save knn model

    KNN = knn.train_knn_regressor(df.copy())
    knn.save_knn_regressor(KNN["regressor"])
    knn.save_knn_holdout(KNN)

    ```

# MCP Server

## kline web provider

```python

    @mcp.resource("kline-web-provider://index")
    async def index() -> str:
        return await _get(client, "/")

    @mcp.resource("kline-web-provider://health")
    async def health() -> str:
        return await _get(client, "/health")

    @mcp.resource("kline-web-provider://klines/{symbol}/{date}/{window}/{clusters}")
    async def klines_csv(
        symbol: str,
        date: str,
        window: int,
        clusters: int,
    ) -> str:

    @mcp.resource("kline-web-provider://klines/meta/{symbol}/{date}/{window}/{clusters}")
    async def klines_csv_with_meta(
        symbol: str,
        date: str,
        window: int,
        clusters: int,
    ) -> str:

    @mcp.resource(
        "kline-web-provider://klines-jsonl/{symbol}/{date}/{window}/{clusters}/{carry_forward}/{gain}"
    )
    async def klines_jsonl(
        symbol: str,
        date: str,
        window: int,
        clusters: int,
        carry_forward: bool,
        gain: bool,
    ) -> str:

    @mcp.resource(
        "kline-web-provider://klines-jsonl/meta/{symbol}/{date}/{window}/{clusters}/{carry_forward}/{gain}"
    )
    async def klines_jsonl_with_meta(
        symbol: str,
        date: str,
        window: int,
        clusters: int,
        carry_forward: bool,
        gain: bool,
    ) -> str:

    @mcp.resource("kline-web-provider://indi-jsonl/{symbol}/{date}/{window}/{clusters}")
    async def indi_jsonl(
        symbol: str,
        date: str,
        window: int,
        clusters: int,
    ) -> str:

    @mcp.resource("kline-web-provider://indi-jsonl/meta/{symbol}/{date}/{window}/{clusters}")
    async def indi_jsonl_with_meta(
        symbol: str,
        date: str,
        window: int,
        clusters: int,
    ) -> str:

```


## signal provider

```python

    @mcp.resource(
        "kline-timeseries-provider://ohlc/{symbol}/{groups}/{minutes_per_group}/{field}",
        mime_type="application/x-ndjson",
    )
    async def timeseries(symbol: str, groups: int, minutes_per_group: int, field: str) -> str:
        """Read newest-first JSONL with metadata. Field is open, high, low, close or all."""

    @mcp.resource("kline-timeseries-provider://ohlc", mime_type="application/x-ndjson")
    async def default_timeseries() -> str:
        """Read BTCUSDT OHLC with metadata and ten five-minute history groups."""

    @mcp.tool()
    async def predict_knn(row: dict[str, float]) -> float:
        """Predict log10 pain from low_0 through low_6, newest first. Extra columns are ignored."""

    @mcp.tool()
    async def get_pain_confusion_matrix() -> PainMatrix:
        """Read held-out joint probabilities. Rows are actual and columns predicted log10 pain."""

    @mcp.tool()
    async def get_latest_knn() -> PollResult:
        """Read the three closest BTCUSDT training samples from the latest poll."""

    @mcp.tool()
    async def get_prediction_trajectory() -> Trajectory:
        """Read the current holdCall predictions, oldest first, including the triggering CALL."""

    @mcp.tool()
    async def get_state() -> Status:
        """Read the current signal state and allowed events without changing it."""

    @mcp.tool()
    async def transition(event: Event) -> Status:
        """Apply one signal event. Invalid events leave the state unchanged."""
```

