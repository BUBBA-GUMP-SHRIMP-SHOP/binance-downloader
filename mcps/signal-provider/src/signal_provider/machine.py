from math import log10
from typing import Literal
from .model import load_model, nearest_three, pain_matrix, predict

LOG10_CALL_THRESHOLD = log10(2.0)
type Event = Literal["noop", "call", "sell"]

_TRANSITIONS = {
    "enter": {"start": "wait"},
    "wait": {"noop": "wait", "call": "holdCall"},
    "holdCall": {"sell": "wait", "noop": "holdCall"},
}


class SignalMachine:
    def __init__(self) -> None:
        self._state = "enter"
        self._model = load_model()
        self.pain_matrix = pain_matrix(self._model)
        self.transition("start")

    def decide(self, predicted_log10_pain: float) -> str:
        if self.state != "wait":
            raise ValueError("Decisions require wait state")
        action = "call" if predicted_log10_pain > LOG10_CALL_THRESHOLD else "noop"
        self.transition(action)
        return action

    def neighbors(self, row: dict[str, float]) -> list[dict]:
        return nearest_three(self._model, row)

    def predict_knn(self, row: dict[str, float]) -> float:
        return predict(self._model, row)

    @property
    def state(self) -> str:
        return self._state

    @property
    def allowed_events(self) -> list[str]:
        return list(_TRANSITIONS[self._state])

    def transition(self, event: Event | Literal["start"]) -> str:
        transitions = _TRANSITIONS[self._state]
        if event not in transitions:
            raise ValueError(f"Event {event!r} is invalid in state {self._state!r}")
        self._state = transitions[event]
        return self._state
