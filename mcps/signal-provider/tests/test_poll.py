import asyncio
import json
from math import log10
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from signal_provider.recommendations import Recommendations
from signal_provider.server import create_server


class PollTests(unittest.IsolatedAsyncioTestCase):
    async def test_kpi_only_cycle(self):
        stream = Recommendations()
        responses = [httpx.Response(
            200, request=httpx.Request("GET", "http://localhost"),
            text=json.dumps({"price": price, "series": [[123, 0]]}) + '\n{"low_0":0}\n',
        ) for price in (100, 100, 100, 99, 99, 99.5)]
        events = []
        complete = asyncio.Event()

        async def tick(delay):
            events.append(stream._latest)
            if len(events) == 6:
                complete.set()
                await asyncio.Event().wait()

        # Two exact matches contribute zero. The third differs by one raw pain unit.
        neighbors = [
            [
                {"distance": 0, "log10_pain": 0.0},
                {"distance": 0, "log10_pain": 0.0},
                {"distance": kpi ** 2, "log10_pain": log10(2)},
            ]
            for kpi in [1, 0.9, 0.7, 0.6, 0.6, 0.61]
        ]
        # Pain stays below the former entry threshold throughout the cycle.
        with (
            patch("signal_provider.machine.load_model"),
            patch("signal_provider.machine.pain_matrix"),
            patch("httpx.AsyncClient.get", new=AsyncMock(side_effect=responses)),
            patch("signal_provider.machine.SignalMachine.neighbors", side_effect=neighbors),
            patch("signal_provider.machine.SignalMachine.predict_knn", return_value=0.0),
            patch("asyncio.sleep", new=tick),
        ):
            async with create_server(stream):
                await asyncio.wait_for(complete.wait(), 5)
        self.assertEqual([e["signal"] for e in events], ["NOOP", "NOOP", "CALL", "NOOP", "NOOP", "SELL"])
        self.assertAlmostEqual(events[2]["kpi_threshold"], (2 * 0.7 ** 2) ** 0.5)
        self.assertEqual([e["kpi_threshold"] for e in events[3:]], [0.7, 0.7, 0.7])
        self.assertEqual([e["actual_pain"] for e in events], [None, None, 0, 1, 1, 0.5])
        self.assertEqual(events[-1]["purchase_neighbors"], events[2]["neighbors"])
        self.assertNotEqual(events[-1]["neighbors"], events[2]["neighbors"])
        self.assertEqual(events[-1]["state"], "wait")
        for event in events:
            self.assertEqual(list(event)[:7], [
                "signal", "action", "state", "kpi", "kpi_threshold", "actual_pain", "predicted_pain"
            ])
