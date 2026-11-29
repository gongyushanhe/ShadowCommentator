"""Pure lane scheduling. Positions and speed use Qt logical pixels."""

from dataclasses import dataclass


@dataclass
class MovingComment:
    text: str
    width: float
    x: float
    lane: int
    color: str
    path: object = None
    trace_id: str = ""
    expires_at: float | None = None
    acknowledged: bool = False
    scene_revision: int | None = None
    origin: str = "ai"


class LaneScheduler:
    """All comments share one velocity: a clear tail cannot be overtaken."""

    def __init__(self, width: float, lanes: int, limit: int = 12, gap: float = 48):
        self.width = width
        self.lanes = max(1, lanes)
        self.limit = limit
        self.gap = gap
        self.items: list[MovingComment] = []
        self.next_lane = 0

    def add(self, text: str, width: float, color: str) -> MovingComment | None:
        if len(self.items) >= self.limit:
            return None
        for offset in range(self.lanes):
            lane = (self.next_lane + offset) % self.lanes
            occupants = [item for item in self.items if item.lane == lane]
            if any(item.x + item.width + self.gap > self.width for item in occupants):
                continue
            item = MovingComment(text, width, self.width + 2, lane, color)
            self.items.append(item)
            self.next_lane = (lane + 1) % self.lanes
            return item
        return None

    def advance(self, seconds: float, speed: float) -> None:
        distance = max(0, seconds) * max(0, speed)
        for item in self.items:
            item.x -= distance
        self.items[:] = [item for item in self.items if item.x + item.width >= -4]

    def add_visible(self, text: str, width: float, color: str) -> MovingComment | None:
        """Deprecated compatibility alias: ordinary comments always enter right."""
        return self.add(text, width, color)

    def clear(self) -> None:
        self.items.clear()
