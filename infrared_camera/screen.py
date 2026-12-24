"""Screen layouts: the preview with a text column beside it, or a full-screen message."""
from __future__ import annotations

import dataclasses
from typing import Optional, Sequence, Tuple

import numpy
from PIL import Image, ImageDraw, ImageFont

from .display import Display
from .link import PREVIEW_BOX

Colour = Tuple[int, int, int]
WHITE = (255, 255, 255)
GREY = (140, 140, 140)
GREEN = (70, 255, 150)
RED = (255, 70, 70)

_FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
_BOLD_FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
_COLUMN_X = PREVIEW_BOX[0] + 2


@dataclasses.dataclass(frozen=True)
class Line:
    """A line of text in the column."""

    text: str
    colour: Colour = WHITE
    large: bool = False


class Screen:
    """Lays out and draws whole screens on the Display."""

    def __init__(self, display: Display) -> None:
        self._display = display
        self._small = ImageFont.truetype(_FONT, 10)
        self._large = ImageFont.truetype(_BOLD_FONT, 12)
        self._line_height = {False: 11, True: 14}

    def show(
        self,
        frame: Optional[numpy.ndarray],
        lines: Sequence[Line],
        meter: Optional[float] = None,
        border: Optional[Colour] = None,
    ) -> None:
        """Draws frame centred in PREVIEW_BOX and lines down the column beside it.

        meter: 0 to 1, shown as a marker on a scale at the foot of the column; None shows no scale.
        border: colour of an outline around the preview box; None draws none.
        """
        image = Image.new("RGB", (Display.WIDTH, Display.HEIGHT))
        box_width, box_height = PREVIEW_BOX
        if frame is not None:
            height, width = frame.shape[:2]
            image.paste(Image.fromarray(frame), ((box_width - width) // 2, (box_height - height) // 2))
        draw = ImageDraw.Draw(image)
        if border is not None:
            draw.rectangle((0, 0, box_width - 1, box_height - 1), outline=border)
        y = 0
        for line in lines:
            draw.text((_COLUMN_X, y), line.text, font=self._large if line.large else self._small, fill=line.colour)
            y += self._line_height[line.large]
        if meter is not None:
            scale_y = Display.HEIGHT - 3
            right = Display.WIDTH - 2
            draw.line((_COLUMN_X, scale_y, right, scale_y), fill=GREY)
            marker_x = _COLUMN_X + round(meter * (right - _COLUMN_X))
            draw.line((marker_x, scale_y - 4, marker_x, scale_y + 2), fill=WHITE, width=2)
        self._display.show(image)

    def show_message(self, lines: Sequence[str], colour: Colour = WHITE) -> None:
        """Draws lines centred on an otherwise black screen."""
        image = Image.new("RGB", (Display.WIDTH, Display.HEIGHT))
        draw = ImageDraw.Draw(image)
        line_height = self._line_height[True] + 4
        y = (Display.HEIGHT - line_height * len(lines)) // 2
        for text in lines:
            width = draw.textsize(text, font=self._large)[0]
            draw.text(((Display.WIDTH - width) // 2, y), text, font=self._large, fill=colour)
            y += line_height
        self._display.show(image)
