import asyncio
import json
from datetime import datetime, timedelta
from math import log10
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from signal_provider.recommendations import Recommendations
from signal_provider.server import create_server


class PollTests(unittest.IsolatedAsyncioTestCase):
    async def test_neighbor_entry_and_buffer_exit(self):
        stream = Recommendations()
        prices = [100, 100, 100, 98] + [98 + i / 10 for i in range(1, 11)]
        responses = [httpx.Response(
            200, request=httpx.Request("GET", "http://localhost"),
            text=json.dumps({"price": price, "series": [[123, 0]]}) + '\n{"low_0":0}\n',
        ) for price in prices]
        events = []
        complete = asyncio.Event()

        async def tick(delay):
            result = await server.call_tool("get_latest_knn", {})
            events.append(result.structured_content)
            self.assertEqual(stream._latest["decision"], events[-1]["signal"])
            self.assertEqual(stream._latest["state"], events[-1]["state"])
            for key in ("purchase_price", "purchase_date", "purchase_predicted_pain",
                        "actual_pain", "tracking", "declines_remaining", "hold_deadline"):
                self.assertEqual(stream._latest[key], events[-1][key])
            if len(events) == len(prices):
                complete.set()
                await asyncio.Event().wait()

        # Two exact matches contribute zero. The third differs by one raw pain unit.
        neighbors = [
            [
                {"distance": 0, "log10_pain": 0.0},
                {"distance": 0, "log10_pain": 0.0},
                {"distance": kpi ** 2, "log10_pain": log10(2)},
            ]
            for kpi in [1, 0.9, 0.7] + [0.6] * 11
        ]
        # Only the third poll clears the strict entry condition.
        for neighbor in neighbors[2]:
            neighbor["log10_pain"] = log10(2)
        with (
            patch("signal_provider.machine.load_model"),
            patch("signal_provider.machine.pain_matrix"),
            patch("httpx.AsyncClient.get", new=AsyncMock(side_effect=responses)),
            patch("signal_provider.machine.SignalMachine.neighbors", side_effect=neighbors),
            patch("signal_provider.machine.SignalMachine.predict_knn", return_value=0.0),
            patch("asyncio.sleep", new=tick),
        ):
            async with create_server(stream) as server:
                await asyncio.wait_for(complete.wait(), 5)
        self.assertEqual([e["signal"] for e in events],
                         ["NOOP", "NOOP", "CALL"] + ["NOOP"] * 10 + ["SELL"])
        self.assertEqual([e["actual_pain"] for e in events[:4]], [None, None, 0, 2])
        self.assertIsNone(events[0]["hold_deadline"])
        self.assertEqual(stream._latest["sell_reason"], "buffer_exhausted")
        self.assertEqual(stream._latest["hold_deadline"], events[2]["hold_deadline"])
        self.assertEqual(events[-1]["declines_remaining"], 0)
        self.assertEqual(events[-1]["purchase_neighbors"], events[2]["neighbors"])
        self.assertNotEqual(events[-1]["neighbors"], events[2]["neighbors"])
        self.assertEqual(events[-1]["state"], "wait")

    async def test_deadline_sells_without_another_quote(self):
        stream = Recommendations()
        response = httpx.Response(
            200, request=httpx.Request("GET", "http://localhost"),
            text='{"price":100,"series":[[123,0]]}\n{"low_0":0}\n',
        )
        loop = asyncio.get_running_loop()
        scheduled = loop.call_later
        timers = []

        def capture(delay, callback, *args, **kwargs):
            handle = scheduled(delay, callback, *args, **kwargs)
            if delay == 360:
                timers.append((handle, callback))
            return handle

        with (
            patch("signal_provider.machine.load_model"),
            patch("signal_provider.machine.pain_matrix"),
            patch("httpx.AsyncClient.get", new=AsyncMock(return_value=response)),
            patch("signal_provider.machine.SignalMachine.neighbors",
                  return_value=[{"distance": 1, "log10_pain": 1}] * 3),
            patch("signal_provider.machine.SignalMachine.predict_knn", return_value=0.0),
            patch.object(loop, "call_later", side_effect=capture),
        ):
            async with create_server(stream) as server:
                await asyncio.sleep(0)
                self.assertEqual(stream._latest["decision"], "CALL")
                entry = stream._latest
                self.assertEqual(datetime.fromisoformat(entry["hold_deadline"]) -
                                 datetime.fromisoformat(entry["purchase_date"]), timedelta(minutes=6))
                (timer, expire), = timers
                timer.cancel()
                expire()
                self.assertEqual(stream._latest["decision"], "SELL")
                self.assertEqual(stream._latest["state"], "wait")
                self.assertEqual(stream._latest["sell_reason"], "timeout")
                self.assertEqual(stream._latest["purchase_date"], entry["purchase_date"])
                self.assertEqual(stream._latest["updated_at"], entry["updated_at"])
                result = await server.call_tool("get_latest_knn", {})
                self.assertEqual(result.structured_content["purchase_price"], 100)
                self.assertEqual(result.structured_content["actual_pain"], 0)
                trajectory = await server.call_tool("get_prediction_trajectory", {})
                self.assertEqual(trajectory.structured_content["points"], [])
