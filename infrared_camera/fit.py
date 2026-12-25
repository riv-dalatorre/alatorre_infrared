"""Sizing pictures to fit the screen's boxes."""
from __future__ import annotations

from typing import Tuple


def fit_size(size: Tuple[int, int], box: Tuple[int, int]) -> Tuple[int, int]:
    """Returns the largest size of size's shape within box, at least one pixel each way."""
    scale = min(box[0] / size[0], box[1] / size[1])
    return max(1, round(size[0] * scale)), max(1, round(size[1] * scale))
