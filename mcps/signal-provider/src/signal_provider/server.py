import asyncio
import json
import logging
from math import isfinite
import os
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timedelta, timezone
from typing import TypedDict

import httpx

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ResourceError, ToolError

from .machine import Event, SignalMachine
from .model import PainMatrix
from .recommendations import Recommendations


GROUPS = 6
MINUTES_PER_GROUP = 5
MAX_HOLD = timedelta(minutes=GROUPS)


class Decision(TypedDict, total=False):
    signal: str
    action: str
    state: str


class PredictionPoint(TypedDict, total=False):
    kpi: float
    tracking: bool
    declines_remaining: int | None
    actual_pain: float | None
    hold_deadline: str | None
    sell_reason: str | None
    predicted_pain: float
    updated_at: str
    open_time: int
    price: float
    pain: float
    predicted_log10_pain: float
    predicted_kpi: float
    purchase_predicted_kpi: float | None
    purchase_neighbors: list[dict[str, int | float]] | None
    purchase_price: float | None
    purchase_date: str | None
    purchase_predicted_pain: float | None


class PollResult(Decision, PredictionPoint, total=False):
    status: str
    neighbors: list[dict[str, int | float]]
    message: str


class Trajectory(TypedDict):
    points: list[PredictionPoint]


class Status(TypedDict):
    state: str
    allowed_events: list[str]
    tracking: bool
    declines_remaining: int | None


@asynccontextmanager
async def create_server(recommendations: Recommendations | None = None):
    recommendations = recommendations or Recommendations()
    machine = SignalMachine()
    latest = {"status": "pending"}
    points: list[PredictionPoint] = []
    observation_lock = asyncio.Lock()
    loop = asyncio.get_running_loop()
    expiry: asyncio.TimerHandle | None = None
    last_hold: PollResult | None = None

    def expire_hold():
        nonlocal latest, expiry, last_hold
        if last_hold is None:
            return
        machine.transition("sell")
        points.clear()
        # Keep the timestamp of the last successful quote, even during an outage.
        latest = {**last_hold, "signal": "SELL", "action": "sell", "state": machine.state,
                  "sell_reason": "timeout", "message": "Hold expired using the last available observation"}
        recommendations.publish(latest)
        logging.info("SELL at hold deadline")
        expiry = last_hold = None

    async def observe(event: Event | None = None):
        nonlocal latest, expiry, last_hold
        async with observation_lock:
            if event is not None and event not in machine.allowed_events:
                raise ValueError(f"Event {event!r} is invalid in state {machine.state!r}")
            current = machine.purchase
            async with asyncio.timeout(10):
                payload = await timeseries("BTCUSDT", GROUPS, MINUTES_PER_GROUP, "low")
            if current is not machine.purchase:
                # The deadline already emitted SELL while this request was in flight.
                return
            header, data = payload.splitlines()
            metadata = json.loads(header)
            price = float(metadata["price"])
            if not isfinite(price) or price <= 0:
                raise ValueError("Invalid BTCUSDT price")
            open_time = metadata["series"][0][0]
            row = json.loads(data)
            neighbors = machine.neighbors(row)
            predicted = machine.predict_knn(row)
            updated_at = datetime.now(timezone.utc).isoformat()
            timed_out = expiry is not None and loop.time() >= expiry.when()
            if timed_out:
                event = "sell"
            point, action = machine.observe(price, updated_at, predicted, neighbors, event)
            point["open_time"] = open_time
            entry = point["purchase_date"]
            point["hold_deadline"] = (
                (datetime.fromisoformat(entry) + MAX_HOLD).isoformat() if entry else None
            )
            point["sell_reason"] = None
            if action == "sell":
                point["sell_reason"] = (
                    "timeout" if timed_out else "manual" if event == "sell" else "buffer_exhausted"
                )
            if machine.state == "holdCall":
                points.append(point)
            elif action == "sell":
                points.clear()
            latest = {
                "signal": action.upper(),
                "action": action,
                "state": machine.state,
                **point,
                "status": "ready",
                "neighbors": neighbors,
            }
            if action == "call":
                expiry = loop.call_later(MAX_HOLD.total_seconds(), expire_hold)
            elif action == "sell" and expiry is not None:
                expiry.cancel()
                expiry = None
            last_hold = latest if machine.purchase else None
            recommendations.publish(latest)
            if action != "noop":
                logging.info("%s at %s, price %s, KPI %s", action.upper(), updated_at, price, point["kpi"])

    async def poll():
        nonlocal latest
        while True:
            deadline = loop.time() + 10
            try:
                await observe()
            except Exception:
                logging.exception("KNN poll failed")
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
        return {
            "state": machine.state,
            "allowed_events": machine.allowed_events,
            "tracking": machine.purchase.tracking if machine.purchase else False,
            "declines_remaining": machine.purchase.declines_remaining if machine.purchase else None,
        }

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
        try:
            await observe(event)
        except (ValueError, KeyError, TimeoutError, ResourceError) as exc:
            raise ToolError(f"Cannot apply {event}: {exc}") from exc
        return status()

    # One poller for the entire process, shared by all HTTP requests.
    worker = asyncio.create_task(poll())
    try:
        yield mcp
    finally:
        if expiry is not None:
            expiry.cancel()
        worker.cancel()
        with suppress(asyncio.CancelledError):
            await worker
