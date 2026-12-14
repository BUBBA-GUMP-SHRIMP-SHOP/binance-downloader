import asyncio
from math import log10
import unittest
from unittest.mock import AsyncMock

from starlette.applications import Starlette
from starlette.routing import WebSocketRoute
from starlette.testclient import TestClient
from starlette.websockets import WebSocket

from signal_provider.recommendations import Recommendations, calculate_kpi


class RecommendationTests(unittest.TestCase):
    def test_kpi_weights_each_absolute_difference_before_square_root(self):
        neighbors = [
            {"log10_pain": log10(2), "distance": 0.1},
            {"log10_pain": log10(5), "distance": 0.2},
            {"log10_pain": log10(7), "distance": 0.4},
        ]
        # Raw differences from 4 give 2 * 0.1 + 1 * 0.2 + 3 * 0.4 = 1.6
        self.assertAlmostEqual(calculate_kpi(log10(4), neighbors), 1.6 ** 0.5)
        self.assertIsNone(calculate_kpi(None, None))
        self.assertIsNone(calculate_kpi(0.4, neighbors[:2]))

    def test_broadcast_replay_and_noop(self):
        stream = Recommendations()
        app = Starlette(routes=[WebSocketRoute("/ws", stream.websocket)])
        with TestClient(app, base_url="http://localhost") as client:
            with client.websocket_connect("ws://localhost/ws") as first:
                neighbors = [
                    {"index": i, "distance": i / 10, "log10_pain": 0.4}
                    for i in range(1, 4)
                ]
                def observation(prediction):
                    return {
                        "updated_at": "2026-12-15T12:00:00+00:00",
                        "predicted_log10_pain": prediction,
                        "pain": 10 ** prediction,
                        "neighbors": neighbors,
                        "kpi": calculate_kpi(prediction, neighbors),
                    }

                client.portal.call(stream.publish, "call", "holdCall", "model", observation(0.4))
                event = first.receive_json()
                self.assertEqual(event["neighbors"], neighbors)
                self.assertEqual(event["kpi"], 0.0)
                self.assertEqual(event["signal"], "CALL")
                self.assertEqual(event["action"], "call")
                self.assertAlmostEqual(event["pain"], 10 ** 0.4)
                self.assertFalse(event["replay"])
                with client.websocket_connect("ws://localhost/ws") as second:
                    self.assertEqual(second.receive_json(), {**event, "replay": True})
                    for prediction in (0.32, 0.32, 0.45):
                        neighbors = [dict(n, distance=n["distance"] + 0.01) for n in neighbors]
                        client.portal.call(
                            stream.publish, "noop", "holdCall", "model", observation(prediction)
                        )
                        update = first.receive_json()
                        self.assertEqual(second.receive_json(), update)
                        self.assertEqual(update["neighbors"], neighbors)
                        self.assertEqual(update["signal"], "NOOP")
                        self.assertEqual(update["action"], "noop")
                        self.assertEqual(update["predicted_log10_pain"], prediction)
                        self.assertAlmostEqual(update["pain"], 10 ** prediction)
                        self.assertFalse(update["replay"])
                    client.portal.call(stream.publish, "sell", "wait", "manual", observation(0.45))
                    sale = first.receive_json()
                    self.assertEqual(second.receive_json(), sale)
                    self.assertEqual(sale["neighbors"], neighbors)
                    self.assertEqual(sale["kpi"], update["kpi"])
                    self.assertEqual(sale["signal"], "SELL")
                    self.assertEqual(sale["state"], "wait")
                    self.assertAlmostEqual(sale["pain"], 10 ** 0.45)
                    self.assertFalse(sale["replay"])
            self.assertFalse(stream._listeners)

    def test_rejects_external_browser_origin(self):
        stream = Recommendations()
        send = AsyncMock()
        socket = WebSocket(
            {"type": "websocket", "scheme": "ws", "path": "/ws",
             "headers": [(b"host", b"localhost"), (b"origin", b"https://example.com")]},
            receive=AsyncMock(), send=send,
        )
        asyncio.run(stream.websocket(socket))
        send.assert_awaited_once()
        self.assertEqual(send.call_args.args[0]["type"], "websocket.close")
        self.assertEqual(send.call_args.args[0]["code"], 1008)
