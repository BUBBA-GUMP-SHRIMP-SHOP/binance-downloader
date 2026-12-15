"""Read-only, process-local WebSocket stream of signal actions."""

import asyncio
from math import sqrt
from urllib.parse import urlsplit

from starlette.websockets import WebSocket, WebSocketDisconnect


def calculate_kpi(
    predicted_log10_pain: float | None, neighbors: list[dict[str, int | float]] | None
) -> float | None:
    if predicted_log10_pain is None or not neighbors or len(neighbors) != 3:
        return None
    return weighted_kpi(10 ** predicted_log10_pain, neighbors)


def weighted_kpi(pain: float, neighbors: list[dict[str, int | float]]) -> float:
    return sqrt(sum(
        abs(10 ** neighbor["log10_pain"] - pain) * neighbor["distance"]
        for neighbor in neighbors
    ))


class Recommendations:
    def __init__(self) -> None:
        self._latest: dict | None = None
        self._listeners: set[asyncio.Queue] = set()

    def publish(self, observation: dict) -> None:
        self._latest = {
            "state": observation["state"],
            "decision": observation["signal"],
            "predicted_pain": observation["predicted_pain"],
            "predicted_log10_pain": observation["predicted_log10_pain"],
            "neighbors": observation["neighbors"][:3],
            "price": observation["price"],
            "updated_at": observation["updated_at"],
            "purchase_price": observation["purchase_price"],
            "purchase_date": observation["purchase_date"],
            "purchase_predicted_pain": observation["purchase_predicted_pain"],
            "actual_pain": observation["actual_pain"],
            "tracking": observation["tracking"],
            "declines_remaining": observation["declines_remaining"],
            "hold_deadline": observation["hold_deadline"],
            "sell_reason": observation["sell_reason"],
        }
        for queue in self._listeners.copy():
            if queue.full():
                # Disconnect lagging clients instead of blocking prediction updates.
                self._listeners.discard(queue)
                queue.shutdown(immediate=True)
            else:
                queue.put_nowait(self._latest)

    async def websocket(self, socket: WebSocket) -> None:
        local = {"localhost", "127.0.0.1", "::1"}
        origin = socket.headers.get("origin")
        if socket.url.hostname not in local or (origin and urlsplit(origin).hostname not in local):
            await socket.close(code=1008)
            return

        await socket.accept()
        queue = asyncio.Queue(maxsize=32)
        self._listeners.add(queue)
        if self._latest is not None:
            queue.put_nowait(self._latest)

        async def send():
            try:
                while True:
                    await socket.send_json(await queue.get())
            except asyncio.QueueShutDown:
                await socket.close(code=1013)
            except WebSocketDisconnect:
                pass

        async def receive():
            while (await socket.receive())["type"] != "websocket.disconnect":
                pass

        try:
            async with asyncio.TaskGroup() as group:
                tasks = [group.create_task(send()), group.create_task(receive())]
                _, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in pending:
                    task.cancel()
        finally:
            self._listeners.discard(queue)
