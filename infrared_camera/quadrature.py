"""Turns a rotary encoder's two quadrature signals into detent steps."""
from __future__ import annotations

# Levels of (A, B) in the order they occur while turning with A leading; both are high at a detent.
_CYCLE = ((1, 1), (0, 1), (0, 0), (1, 0))
_TRANSITIONS_PER_DETENT = len(_CYCLE)


class QuadratureDecoder:
    """Counts detents from successive samples of the A and B levels.

    Contact bounce cancels out because it steps back and forth over one transition. A sample in
    which both levels changed is ignored, and the count is rounded to whole detents each time
    the encoder rests at a detent, so one missed sample does not lose a step.
    """

    def __init__(self) -> None:
        self._position = 0  # index in _CYCLE of the last sample
        self._transitions = 0  # signed transitions since the encoder last rested at a detent

    def update(self, a: int, b: int) -> int:
        """Takes the current levels and returns the detents completed: positive when A leads."""
        position = _CYCLE.index((a, b))
        step = (position - self._position) % _TRANSITIONS_PER_DETENT
        self._position = position
        if step == 1:
            self._transitions += 1
        elif step == _TRANSITIONS_PER_DETENT - 1:
            self._transitions -= 1
        if position != 0:
            return 0
        whole_detents = (abs(self._transitions) + _TRANSITIONS_PER_DETENT // 2) // _TRANSITIONS_PER_DETENT
        direction = 1 if self._transitions > 0 else -1
        self._transitions = 0
        return whole_detents * direction
