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

    def test_recommendation_broadcast_and_replay(self):
        stream = Recommendations()
        app = Starlette(routes=[WebSocketRoute("/ws", stream.websocket)])
        with TestClient(app, base_url="http://localhost") as client:
            with client.websocket_connect("ws://localhost/ws") as first:
                neighbors = [{"index": i, "distance": i / 10} for i in range(4)]
                hold = dict(
                    price=100, updated_at="2026-12-15T02:37:07+00:00",
                    purchase_price=100, purchase_date="2026-12-15T02:37:07+00:00",
                    purchase_predicted_pain=1, actual_pain=0, tracking=False,
                    declines_remaining=10, hold_deadline="2026-12-15T02:43:07+00:00",
                    sell_reason=None,
                )
                observation = dict(**hold, state="holdCall", signal="CALL", predicted_pain=1,
                                   predicted_log10_pain=0, neighbors=neighbors, kpi=42)
                expected = dict(**hold, state="holdCall", decision="CALL", predicted_pain=1,
                                predicted_log10_pain=0, neighbors=neighbors[:3])
                client.portal.call(stream.publish, observation)
                self.assertEqual(first.receive_json(), expected)
                with client.websocket_connect("ws://localhost/ws") as second:
                    self.assertEqual(second.receive_json(), expected)
                    for decision, state in [("NOOP", "holdCall"), ("SELL", "wait")]:
                        reason = "manual" if decision == "SELL" else None
                        observation.update(signal=decision, state=state, sell_reason=reason)
                        expected.update(decision=decision, state=state, sell_reason=reason)
                        client.portal.call(stream.publish, observation)
                        self.assertEqual(first.receive_json(), expected)
                        self.assertEqual(second.receive_json(), expected)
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
