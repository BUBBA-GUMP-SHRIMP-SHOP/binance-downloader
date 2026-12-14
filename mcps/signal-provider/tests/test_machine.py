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

    def test_strict_call_threshold(self):
        machine = SignalMachine()
        for value in (log10(1.9999), log10(2.0)):
            self.assertEqual(machine.decide(value), "noop")
            self.assertEqual(machine.state, "wait")
        self.assertEqual(machine.decide(log10(2.0001)), "call")
        self.assertEqual(machine.state, "holdCall")
        with self.assertRaises(ValueError):
            machine.decide(3.0)

    def test_pain_matrix(self):
        matrix = SignalMachine().pain_matrix
        self.assertEqual(matrix["samples"], 17478)
        self.assertEqual(len(matrix["buckets"]), 5)
        rows = matrix["probabilities"]
        self.assertEqual(len(rows), 5)
        self.assertTrue(all(len(row) == 5 for row in rows))
        self.assertAlmostEqual(sum(map(sum, rows)), 1.0)
