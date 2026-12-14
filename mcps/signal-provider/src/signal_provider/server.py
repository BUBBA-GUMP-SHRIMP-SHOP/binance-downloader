import asyncio
import json
import logging
import os
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timezone
from typing import NotRequired, TypedDict

import httpx

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ResourceError, ToolError

from .machine import Event, SignalMachine
from .model import PainMatrix


class PollResult(TypedDict):
    status: str
    updated_at: NotRequired[str]
    open_time: NotRequired[int]
    neighbors: NotRequired[list[dict[str, int | float]]]
    message: NotRequired[str]
    predicted_log10_pain: NotRequired[float]
    action: NotRequired[str]
    signal: NotRequired[str]


class PredictionPoint(TypedDict):
    updated_at: str
    open_time: int
    predicted_log10_pain: float


class Trajectory(TypedDict):
    points: list[PredictionPoint]


class Status(TypedDict):
    state: str
    allowed_events: list[str]


@asynccontextmanager
async def create_server():
    machine = SignalMachine()
    latest = {"status": "pending"}
    points: list[PredictionPoint] = []
    generation = 0

    async def poll():
        nonlocal latest
        loop = asyncio.get_running_loop()
        while True:
            cycle = generation
            deadline = loop.time() + 10
            try:
                async with asyncio.timeout(10):
                    payload = await timeseries("BTCUSDT", 6, 5, "low")
                # Discard a request spanning a manual state change.
                if cycle != generation:
                    await asyncio.sleep(max(0, deadline - loop.time()))
                    continue
                header, data = payload.splitlines()
                row = json.loads(data)
                open_time = json.loads(header)["series"][0][0]
                neighbors = machine.neighbors(row)
                predicted = machine.predict_knn(row)
                action = machine.decide(predicted) if machine.state == "wait" else "noop"
                point = PredictionPoint(
                    updated_at=datetime.now(timezone.utc).isoformat(),
                    open_time=open_time,
                    predicted_log10_pain=predicted,
                )
                if machine.state == "holdCall":
                    points.append(point)
                latest = {
                    "status": "ready",
                    **point,
                    "action": action,
                    "neighbors": neighbors,
                }
                if action == "call":
                    latest["signal"] = "CALL"
                    logging.info("CALL at %s, predicted log10 pain %s", open_time, predicted)
            except Exception:
                logging.exception("KNN poll failed")
                if cycle == generation:
                    latest = {"status": "error", "message": "KNN poll failed, retrying"}
            await asyncio.sleep(max(0, deadline - loop.time()))

    mcp = MCPServer("signal-provider")

    base_url = os.getenv("KLINE_TIMESERIES_PROVIDER_BASE_URL", "http://127.0.0.1:8000")

    @mcp.resource(
        "kline-timeseries-provider://ohlc/{symbol}/{groups}/{minutes_per_group}/{field}",
        mime_type="application/x-ndjson",
    )
    async def timeseries(symbol: str, groups: int, minutes_per_group: int, field: str) -> str:
        """Read newest-first JSONL with metadata. Field is open, high, low, close or all."""
        if field not in {"open", "high", "low", "close", "all"}:
            raise ResourceError("Expected open, high, low, close or all")
        params = {
            "symbol": symbol,
            "groups": str(groups),
            "minutes_per_group": str(minutes_per_group),
            "meta": "true",
        }
        if field != "all":
            params[field] = "true"
        try:
            async with httpx.AsyncClient(base_url=base_url, timeout=30) as client:
                response = await client.get("/query_binance_ohlc", params=params)
                response.raise_for_status()
                return response.text
        except httpx.HTTPStatusError as exc:
            raise ResourceError(f"Timeseries provider returned HTTP {exc.response.status_code}") from exc
        except httpx.RequestError as exc:
            raise ResourceError("Cannot reach timeseries provider") from exc

    @mcp.resource("kline-timeseries-provider://ohlc", mime_type="application/x-ndjson")
    async def default_timeseries() -> str:
        """Read BTCUSDT OHLC with metadata and ten five-minute history groups."""
        return await timeseries("BTCUSDT", 10, 5, "all")

    def status() -> Status:
        return {"state": machine.state, "allowed_events": machine.allowed_events}

    @mcp.tool()
    async def predict_knn(row: dict[str, float]) -> float:
        """Predict log10 pain from low_0 through low_6, newest first. Extra columns are ignored."""
        try:
            return machine.predict_knn(row)
        except ValueError as exc:
            raise ToolError(str(exc)) from exc

    @mcp.tool()
    async def get_pain_confusion_matrix() -> PainMatrix:
        """Read held-out joint probabilities. Rows are actual and columns predicted log10 pain."""
        return machine.pain_matrix

    @mcp.tool()
    async def get_latest_knn() -> PollResult:
        """Read the three closest BTCUSDT training samples from the latest poll."""
        return latest

    @mcp.tool()
    async def get_prediction_trajectory() -> Trajectory:
        """Read the current holdCall predictions, oldest first, including the triggering CALL."""
        return {"points": points.copy()}

    @mcp.tool()
    async def get_state() -> Status:
        """Read the current signal state and allowed events without changing it."""
        return status()

    @mcp.tool()
    async def transition(event: Event) -> Status:
        """Apply one signal event. Invalid events leave the state unchanged."""
        nonlocal generation, latest
        previous = machine.state
        try:
            machine.transition(event)
        except ValueError as exc:
            raise ToolError(str(exc)) from exc
        if machine.state != previous:
            generation += 1
            points.clear()
            latest = {"status": "pending"}
        return status()

    # One poller for the entire process, shared by all HTTP requests.
    worker = asyncio.create_task(poll())
    try:
        yield mcp
    finally:
        worker.cancel()
        with suppress(asyncio.CancelledError):
            await worker
