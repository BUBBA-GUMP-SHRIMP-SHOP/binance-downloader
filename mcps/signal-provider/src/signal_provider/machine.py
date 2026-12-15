from dataclasses import dataclass
from math import isfinite
from typing import Literal
from .recommendations import calculate_kpi, weighted_kpi
from .model import load_model, nearest_three, pain_matrix, predict

type Event = Literal["noop", "call", "sell"]

_TRANSITIONS = {
    "enter": {"start": "wait"},
    "wait": {"noop": "wait", "call": "holdCall"},
    "holdCall": {"sell": "wait", "noop": "holdCall"},
}


@dataclass
class Purchase:
    price: float
    date: str
    predicted_log10_pain: float
    neighbors: list[dict]
    predicted_kpi: float
    tracking: bool = False
    declines_remaining: int = 10
    previous_pain: float = 0.0

    def track(self, pain: float) -> None:
        if self.tracking:
            if pain < self.previous_pain:
                self.declines_remaining -= 1
        elif pain > 10 ** self.predicted_log10_pain:
            self.tracking = True
        self.previous_pain = pain

    def actual_pain(self, price: float) -> float:
        return max(0.0, 100 * (self.price - price) / self.price)


class SignalMachine:
    def __init__(self) -> None:
        self._state = "enter"
        self.purchase: Purchase | None = None
        self._model = load_model()
        self.pain_matrix = pain_matrix(self._model)
        self.transition("start")

    def observe(
        self, price: float, date: str, predicted: float, neighbors: list[dict],
        event: Event | None = None,
    ) -> tuple[dict, Event]:
        """Track each hold against the prediction captured at CALL."""
        if not isfinite(price) or price <= 0:
            raise ValueError("Invalid purchase observation price")
        predicted_kpi = calculate_kpi(predicted, neighbors)
        if predicted_kpi is None or not isfinite(predicted_kpi):
            raise ValueError("Expected three neighbors with finite KPI")
        if event is not None and event not in self.allowed_events:
            raise ValueError(f"Event {event!r} is invalid in state {self.state!r}")
        purchase = self.purchase
        action: Event = event or "noop"
        if purchase:
            purchase.track(purchase.actual_pain(price))
            if purchase.declines_remaining == 0:
                action = "sell"
        elif event is None and all(n["log10_pain"] > predicted for n in neighbors):
            action = "call"

        self.transition(action)
        if action == "call":
            purchase = Purchase(price, date, predicted, [n.copy() for n in neighbors], predicted_kpi)
            self.purchase = purchase
        kpi = (weighted_kpi(purchase.previous_pain, purchase.neighbors)
               if purchase else predicted_kpi)
        predicted_pain = 10 ** predicted
        return {
            "kpi": kpi,
            "tracking": purchase.tracking if purchase else False,
            "declines_remaining": purchase.declines_remaining if purchase else None,
            "actual_pain": purchase.previous_pain if purchase else None,
            "predicted_pain": predicted_pain,
            "updated_at": date,
            "price": price,
            "pain": predicted_pain,
            "predicted_log10_pain": predicted,
            "predicted_kpi": predicted_kpi,
            "purchase_price": purchase.price if purchase else None,
            "purchase_date": purchase.date if purchase else None,
            "purchase_predicted_pain": 10 ** purchase.predicted_log10_pain if purchase else None,
            "purchase_predicted_kpi": purchase.predicted_kpi if purchase else None,
            "purchase_neighbors": purchase.neighbors if purchase else None,
        }, action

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
        if event == "sell":
            self.purchase = None
        self._state = transitions[event]
        return self._state
