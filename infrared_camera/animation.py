"""Values that glide to each new target instead of jumping."""
from __future__ import annotations


class Tween:
    """A number that eases from where it is to each new target over `duration` seconds."""

    def __init__(self, value: float, duration: float) -> None:
        self._duration = duration
        self._from = self._to = float(value)
        self._start = float("-inf")

    @property
    def target(self) -> float:
        return self._to

    def set(self, target: float, now: float) -> None:
        """Starts easing towards target from the current value; setting the current target does nothing."""
        if target == self._to:
            return
        self._from = self.value(now)
        self._to = float(target)
        self._start = now

    def jump(self, value: float) -> None:
        """Moves to value at once."""
        self._from = self._to = float(value)
        self._start = float("-inf")

    def value(self, now: float) -> float:
        progress = min(1.0, (now - self._start) / self._duration)
        return self._to + (self._from - self._to) * (1 - progress) ** 3  # ease out: fast start, gentle stop

    def moving(self, now: float) -> bool:
        return now - self._start < self._duration
