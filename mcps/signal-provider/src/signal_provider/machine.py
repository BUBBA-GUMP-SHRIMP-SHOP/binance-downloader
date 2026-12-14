from dataclasses import dataclass
from math import isfinite
from typing import Literal
from .recommendations import calculate_kpi, weighted_kpi
from .model import load_model, nearest_three, pain_matrix, predict

CALL_KPI_RATIO = 0.9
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

    def actual_pain(self, price: float) -> float:
        return max(0.0, 100 * (self.price - price) / self.price)


class SignalMachine:
    def __init__(self) -> None:
        self._state = "enter"
        self.previous_kpi: float | None = None
        self.kpi_threshold: float | None = None
        self.purchase: Purchase | None = None
        self._model = load_model()
        self.pain_matrix = pain_matrix(self._model)
        self.transition("start")

    def observe(
        self, price: float, date: str, predicted: float, neighbors: list[dict],
        event: Event | None = None,
    ) -> tuple[dict, Event]:
        """Use live estimates for entry and a fixed neighbor set for exit."""
        if not isfinite(price) or price <= 0:
            raise ValueError("Invalid purchase observation price")
        predicted_kpi = calculate_kpi(predicted, neighbors)
        if predicted_kpi is None or not isfinite(predicted_kpi):
            raise ValueError("Expected three neighbors with finite KPI")
        purchase = self.purchase
        kpi = (weighted_kpi(purchase.actual_pain(price), purchase.neighbors)
               if purchase else predicted_kpi)
        previous_threshold = self.kpi_threshold
        if event is None:
            action = self.decide(kpi)
        else:
            self.transition(event)
            action = event

        if action == "call":
            purchase = Purchase(price, date, predicted, [n.copy() for n in neighbors], predicted_kpi)
            self.purchase = purchase
            # Start the trailing minimum on the same scale used for future holds.
            kpi = weighted_kpi(0.0, purchase.neighbors)
            self.kpi_threshold = kpi
        # The next wait decision must compare two prediction-based KPIs.
        self.previous_kpi = predicted_kpi
        predicted_pain = 10 ** predicted
        return {
            "kpi": kpi,
            "kpi_threshold": previous_threshold if action == "sell" else self.kpi_threshold,
            "actual_pain": purchase.actual_pain(price) if purchase else None,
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

    def decide(self, kpi: float) -> Event:
        if not isfinite(kpi) or kpi < 0:
            raise ValueError("KPI must be finite and nonnegative")
        action: Event = "noop"
        if self.state == "wait":
            if self.previous_kpi is not None and kpi < CALL_KPI_RATIO * self.previous_kpi:
                action = "call"
        elif self.kpi_threshold is not None and kpi > self.kpi_threshold:
            action = "sell"
        else:
            # A manual CALL before the first sample starts tracking here.
            self.kpi_threshold = kpi

        self.previous_kpi = kpi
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
        if event == "call":
            self.kpi_threshold = self.previous_kpi
        elif event == "sell":
            self.purchase = None
            self.kpi_threshold = None
        self._state = transitions[event]
        return self._state
