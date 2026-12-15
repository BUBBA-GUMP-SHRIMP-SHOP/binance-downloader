from math import log10
import unittest
from unittest.mock import patch

from signal_provider.model import load_model

from signal_provider.machine import SignalMachine


class SignalMachineTests(unittest.TestCase):
    def test_all_transitions(self):
        machine = SignalMachine()
        self.assertEqual(machine.state, "wait")
        for event, expected in [
            ("noop", "wait"),
            ("call", "holdCall"), ("noop", "holdCall"), ("sell", "wait"),
        ]:
            self.assertEqual(machine.transition(event), expected)
        self.assertEqual(machine.allowed_events, ["noop", "call"])

    def test_invalid_events_preserve_state(self):
        machine = SignalMachine()
        for event in [None, "call", "sell"]:
            if event:
                machine.transition(event)
            before = machine.state
            for invalid in {"start", "stop", "noop", "put", "call", "sell", "unknown"} - set(machine.allowed_events):
                with self.subTest(state=before, event=invalid):
                    with self.assertRaises(ValueError):
                        machine.transition(invalid)
                    self.assertEqual(machine.state, before)

    @patch("signal_provider.machine.load_model", side_effect=FileNotFoundError)
    def test_failed_load_does_not_start(self, loader):
        with patch.object(SignalMachine, "transition") as transition:
            with self.assertRaises(FileNotFoundError):
                SignalMachine()
            transition.assert_not_called()

    @patch("signal_provider.machine.load_model", wraps=load_model)
    def test_enter_loads_pipeline_and_reuses_it_after_start(self, loader):
        machine = SignalMachine()
        loader.assert_called_once_with()
        row = {f"low_{i}": i / 10 for i in reversed(range(7))}
        prediction = machine.predict_knn(row)
        self.assertGreaterEqual(prediction, 0.3)
        self.assertEqual(machine.state, "wait")
        self.assertEqual(machine.predict_knn(dict(row, low_7=123)), prediction)
        self.assertEqual(machine.state, "wait")
        loader.assert_called_once_with()
        with self.assertRaises(ValueError):
            machine.predict_knn({})
        with self.assertRaises(ValueError):
            machine.predict_knn(dict(row, low_2=float("nan")))

    def test_three_neighbors_in_distance_order(self):
        machine = SignalMachine()
        row = {f"low_{i}": i / 10 for i in range(7)}
        neighbors = machine.neighbors(row)
        self.assertEqual(len(neighbors), 3)
        self.assertEqual(len({n["index"] for n in neighbors}), 3)
        distances = [n["distance"] for n in neighbors]
        self.assertEqual(distances, sorted(distances))
        self.assertTrue(all(n["log10_pain"] >= 0.3 for n in neighbors))

    def test_call_requires_all_three_log_pains_strictly_above_prediction(self):
        machine = SignalMachine()
        for low in (0.2, 0.3):
            for i in range(3):
                neighbors = [{"distance": 1, "log10_pain": 0.4} for _ in range(3)]
                neighbors[i]["log10_pain"] = low
                _, action = machine.observe(100, "wait", 0.3, neighbors)
                self.assertEqual(action, "noop")
                self.assertEqual(machine.state, "wait")

        neighbors = [{"distance": 1, "log10_pain": 0.4}] * 3
        _, action = machine.observe(100, "entry", 0.3, neighbors)
        self.assertEqual(action, "call")
        self.assertEqual(machine.state, "holdCall")
        _, action = machine.observe(100, "hold", 0.3, neighbors)
        self.assertEqual(action, "noop")

    def test_pain_matrix(self):
        matrix = SignalMachine().pain_matrix
        self.assertEqual(matrix["samples"], 17478)
        self.assertEqual(len(matrix["buckets"]), 5)
        rows = matrix["probabilities"]
        self.assertEqual(len(rows), 5)
        self.assertTrue(all(len(row) == 5 for row in rows))
        self.assertAlmostEqual(sum(map(sum, rows)), 1.0)

    def test_ten_total_declines_after_strict_outperformance(self):
        machine = SignalMachine()
        neighbors = [{"distance": 1, "log10_pain": log10(3)}] * 3

        def sample(price):
            # Subsequent predictions must not move the entry target.
            return machine.observe(price, "later", log10(9), neighbors)

        machine.observe(100, "entry", log10(2), neighbors)
        for price in (98, 99, 100):
            point, action = sample(price)
            self.assertFalse(point["tracking"])
            self.assertEqual(point["declines_remaining"], 10)
            self.assertEqual(action, "noop")
        for remaining in range(10, 0, -1):
            for price in (97, 97):
                point, action = sample(price)
                self.assertTrue(point["tracking"])
                self.assertEqual(point["declines_remaining"], remaining)
                self.assertEqual(action, "noop")
            point, action = sample(99)
            self.assertEqual(point["declines_remaining"], remaining - 1)
            self.assertEqual(action, "sell" if remaining == 1 else "noop")
        self.assertEqual(machine.state, "wait")
        self.assertIsNone(machine.purchase)
        point, _ = machine.observe(100, "next", 0.0, neighbors)
        self.assertEqual(point["declines_remaining"], 10)
        self.assertFalse(point["tracking"])

    def test_purchase_tracks_actual_pain_and_freezes_prediction_until_sell(self):
        machine = SignalMachine()
        def sample(price, date, prediction, distance, event=None):
            neighbors = [{"distance": distance, "log10_pain": log10(3)}] * 3
            return machine.observe(price, date, log10(prediction), neighbors, event)

        entry, action = sample(100, "entry", 2, 0.25)
        self.assertEqual(action, "call")
        self.assertEqual(entry["actual_pain"], 0)
        low, action = sample(98, "low", 6, 0.2)
        self.assertEqual(action, "noop")
        self.assertAlmostEqual(low["kpi"], (3 * 0.25) ** 0.5)
        self.assertEqual(low["actual_pain"], 2)
        self.assertAlmostEqual(low["predicted_pain"], 6)
        sale, action = sample(101, "sale", 3, 0.3, "sell")
        self.assertEqual(action, "sell")
        self.assertEqual(sale["purchase_neighbors"], entry["purchase_neighbors"])
        self.assertAlmostEqual(sale["kpi"], (3 * 3 * 0.25) ** 0.5)
        self.assertEqual(sale["purchase_predicted_kpi"], entry["predicted_kpi"])
        self.assertEqual(sale["purchase_price"], 100)
        self.assertEqual(sale["purchase_date"], "entry")
        self.assertEqual(sale["purchase_predicted_pain"], 2)
        self.assertEqual(sale["actual_pain"], 0)
        self.assertEqual(machine.state, "wait")
        self.assertIsNone(machine.purchase)
        second, _ = sample(110, "second", 3, 0.2, "call")
        self.assertEqual(second["actual_pain"], 0)
        self.assertEqual(second["purchase_price"], 110)
        final, _ = sample(99, "last", 4, 0.2, "sell")
        self.assertEqual(final["actual_pain"], 10)
        self.assertEqual(machine.state, "wait")
