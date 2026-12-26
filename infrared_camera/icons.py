"""Antialiased masks of icons and rounded shapes, to paste in any colour.

Each is drawn once at four times its size and scaled down, which smooths its edges.
"""
from __future__ import annotations

import functools
import math
from typing import Callable, Dict, Sequence, Tuple

from PIL import Image, ImageDraw, ImageFont

_SUPERSAMPLE = 4
_GRID = 24  # icons are drawn on a 24-unit square grid
_BOLD_FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
SPINNER_STEPS = 12

Point = Tuple[float, float]


@functools.lru_cache(maxsize=None)
def icon(name: str, size: int) -> Image.Image:
    """Returns the named icon as a size x size mask."""
    pen = _Pen(size)
    _DRAWINGS[name](pen)
    return pen.mask(size)


def spinner_step(seconds: float) -> int:
    """Returns the step a spinner turning once a second has reached after seconds."""
    return int(seconds * SPINNER_STEPS) % SPINNER_STEPS


@functools.lru_cache(maxsize=None)
def spinner(size: int, step: int) -> Image.Image:
    """Returns a size x size mask of a quarter ring at one of SPINNER_STEPS positions round the circle."""
    pen = _Pen(size)
    start = step * 360 / SPINNER_STEPS
    pen.arc((2, 2, 22, 22), start, start + 100, 3)
    return pen.mask(size)


@functools.lru_cache(maxsize=None)
def rounded_rectangle(width: int, height: int, radius: int, line: int = 0) -> Image.Image:
    """Returns a width x height mask of a rectangle with rounded corners; line > 0 draws only its outline."""
    scale = _SUPERSAMPLE
    canvas = Image.new("L", (width * scale, height * scale))
    draw = ImageDraw.Draw(canvas)
    _fill_rounded(draw, (0, 0, width * scale - 1, height * scale - 1), radius * scale, 255)
    if line:
        inset = line * scale
        inner = (inset, inset, width * scale - 1 - inset, height * scale - 1 - inset)
        _fill_rounded(draw, inner, max(0, radius - line) * scale, 0)
    return canvas.resize((width, height), Image.LANCZOS)


@functools.lru_cache(maxsize=None)
def disc(diameter: int) -> Image.Image:
    """Returns a diameter x diameter mask of a filled circle."""
    return rounded_rectangle(diameter, diameter, diameter // 2)


class _Pen:
    """Draws in grid units on a supersampled canvas."""

    def __init__(self, size: int) -> None:
        self._scale = size * _SUPERSAMPLE / _GRID
        self._canvas = Image.new("L", (size * _SUPERSAMPLE,) * 2)
        self._draw = ImageDraw.Draw(self._canvas)

    def mask(self, size: int) -> Image.Image:
        return self._canvas.resize((size, size), Image.LANCZOS)

    def line(self, points: Sequence[Point], width: float, ink: int = 255) -> None:
        self._draw.line(self._points(points), fill=ink, width=self._length(width))
        # Round the joints and ends, which PIL leaves square.
        for point in points:
            self.circle(point, width / 2, ink=ink)

    def polygon(self, points: Sequence[Point], ink: int = 255) -> None:
        self._draw.polygon(self._points(points), fill=ink)

    def circle(self, centre: Point, radius: float, ink: int = 255) -> None:
        x, y = centre
        self._draw.ellipse(self._points([(x - radius, y - radius), (x + radius, y + radius)]), fill=ink)

    def ring(self, centre: Point, radius: float, width: float) -> None:
        self.circle(centre, radius)
        self.circle(centre, radius - width, ink=0)

    def arc(self, box: Tuple[float, float, float, float], start: float, end: float, width: float) -> None:
        """Draws an arc clockwise from start to end degrees, measured from three o'clock."""
        self._draw.arc(self._points([box[:2], box[2:]]), start, end, fill=255, width=self._length(width))

    def rectangle(self, box: Tuple[float, float, float, float], radius: float = 0, ink: int = 255) -> None:
        left, top, right, bottom = (value * self._scale for value in box)
        _fill_rounded(self._draw, (left, top, right, bottom), radius * self._scale, ink)

    def frame(self, box: Tuple[float, float, float, float], radius: float, width: float) -> None:
        left, top, right, bottom = box
        self.rectangle(box, radius)
        self.rectangle((left + width, top + width, right - width, bottom - width), max(0.0, radius - width), ink=0)

    def text(self, centre: Point, text: str, height: float) -> None:
        font = ImageFont.truetype(_BOLD_FONT, self._length(height))
        width, text_height = font.getsize(text)
        x, y = self._points([centre])[0]
        self._draw.text((x - width / 2, y - text_height / 2), text, font=font, fill=255)

    def _points(self, points: Sequence[Point]) -> list:
        return [(x * self._scale, y * self._scale) for x, y in points]

    def _length(self, value: float) -> int:
        return max(1, round(value * self._scale))


def _fill_rounded(draw: ImageDraw.ImageDraw, box: Tuple[float, float, float, float], radius: float, ink: int) -> None:
    # PIL 5.4, the Pi's, has no rounded rectangle.
    left, top, right, bottom = box
    radius = min(radius, (right - left) / 2, (bottom - top) / 2)
    if radius <= 0:
        draw.rectangle(box, fill=ink)
        return
    draw.rectangle((left + radius, top, right - radius, bottom), fill=ink)
    draw.rectangle((left, top + radius, right, bottom - radius), fill=ink)
    diameter = 2 * radius
    for x, y in ((left, top), (right - diameter, top), (left, bottom - diameter), (right - diameter, bottom - diameter)):
        draw.ellipse((x, y, x + diameter, y + diameter), fill=ink)


def _camera(pen: _Pen) -> None:
    pen.rectangle((2, 7, 22, 20.5), radius=3)
    pen.polygon([(7.5, 7.5), (9.5, 4), (14.5, 4), (16.5, 7.5)])
    pen.circle((12, 13.7), 4.8, ink=0)
    pen.circle((12, 13.7), 2.8)


def _video(pen: _Pen) -> None:
    pen.rectangle((2, 7, 16, 18), radius=2.5)
    pen.polygon([(17, 12.5), (22.5, 8.5), (22.5, 16.5)])


def _timelapse(pen: _Pen) -> None:
    """A stopwatch."""
    pen.ring((12, 13.5), 8.5, 2)
    pen.rectangle((9.5, 1.5, 14.5, 3.6), radius=0.8)
    pen.line([(12, 3.5), (12, 5)], 1.8)
    pen.line([(12, 13.5), (12, 8.5)], 1.8)
    pen.line([(12, 13.5), (15.5, 15.5)], 1.8)


def _iso(pen: _Pen) -> None:
    pen.frame((1.5, 5, 22.5, 19), radius=3, width=1.8)
    pen.text((12, 12), "ISO", 8)


def _shutter(pen: _Pen) -> None:
    centre, outer, inner = 12.0, 10.0, 4.6
    pen.ring((centre, centre), outer, 1.8)
    vertices = [(centre + inner * math.cos(math.radians(60 * k)), centre + inner * math.sin(math.radians(60 * k)))
                for k in range(6)]
    for k, (x, y) in enumerate(vertices):
        # Each blade edge runs from a vertex of the central hexagon, along the hexagon's side, out to the rim.
        px, py = vertices[k - 1]
        dx, dy = x - px, y - py
        length = math.hypot(dx, dy)
        dx, dy = dx / length, dy / length
        fx, fy = x - centre, y - centre
        along = -(fx * dx + fy * dy) + math.sqrt((fx * dx + fy * dy) ** 2 - (fx * fx + fy * fy - outer * outer))
        pen.line([(x, y), (x + dx * along, y + dy * along)], 1.4)


def _size(pen: _Pen) -> None:
    pen.frame((2, 4, 22, 20), radius=2, width=1.8)
    pen.line([(7.5, 15.5), (16.5, 8.5)], 1.6)
    pen.line([(12.5, 8.5), (16.5, 8.5), (16.5, 12.5)], 1.6)
    pen.line([(7.5, 11.5), (7.5, 15.5), (11.5, 15.5)], 1.6)


def _format(pen: _Pen) -> None:
    outline = [(5, 2), (14, 2), (19.5, 7.5), (19.5, 22), (5, 22)]
    pen.polygon(outline)
    pen.polygon([(6.8, 3.8), (13.2, 3.8), (17.7, 8.3), (17.7, 20.2), (6.8, 20.2)], ink=0)
    pen.line([(14, 2.5), (14, 7.5), (19, 7.5)], 1.5)
    for y, right in ((12, 16), (15.5, 16), (19, 13)):
        pen.line([(8.5, y), (right, y)], 1.3)


def _balance(pen: _Pen) -> None:
    for left in (3.5, 10, 16.5):
        pen.rectangle((left, 8, left + 4, 20), radius=1)
    pen.line([(3, 4.5), (21, 4.5)], 1.6)


def _contrast(pen: _Pen) -> None:
    """A ring with its right half filled."""
    centre, outer, width = 12.0, 9.5, 1.8
    pen.ring((centre, centre), outer, width)
    inner = outer - width
    pen.polygon([(centre + inner * math.cos(math.radians(angle)), centre + inner * math.sin(math.radians(angle)))
                 for angle in range(-90, 91, 10)])


def _settings(pen: _Pen) -> None:
    """A gear: eight teeth round a ring."""
    centre = 12.0
    for k in range(8):
        angle = math.radians(45 * k)
        out_x, out_y = math.cos(angle), math.sin(angle)
        across_x, across_y = -out_y, out_x
        corners = ((6.5, 2.6), (10.8, 1.8), (10.8, -1.8), (6.5, -2.6))  # (distance out, half-width across)
        pen.polygon([(centre + out * out_x + side * across_x, centre + out * out_y + side * across_y)
                     for out, side in corners])
    pen.circle((centre, centre), 7.6)
    pen.circle((centre, centre), 3.4, ink=0)


def _sync(pen: _Pen) -> None:
    """A cloud with an arrow cut into it, pointing up."""
    pen.circle((7.5, 14.5), 4.5)
    pen.circle((12.5, 10), 6.5)
    pen.circle((17.5, 14.5), 4.5)
    pen.rectangle((7.5, 12, 17.5, 19))
    pen.line([(12.5, 17.5), (12.5, 9.5)], 2, ink=0)
    pen.line([(9.2, 12.8), (12.5, 9.5), (15.8, 12.8)], 2, ink=0)


def _wifi(pen: _Pen) -> None:
    """Three arcs fanning up from a dot."""
    for radius in (15, 10, 5):
        pen.arc((12 - radius, 20 - radius, 12 + radius, 20 + radius), 225, 315, 2.4)
    pen.circle((12, 19.5), 2)


def _lock(pen: _Pen) -> None:
    pen.arc((7, 3, 17, 13), 180, 360, 2.4)
    pen.line([(8.2, 8), (8.2, 11)], 2.4)
    pen.line([(15.8, 8), (15.8, 11)], 2.4)
    pen.rectangle((4.5, 10.5, 19.5, 21.5), radius=2)


def _tick(pen: _Pen) -> None:
    pen.line([(4.5, 12.5), (9.5, 17.5), (19.5, 6.5)], 3)


def _focus(pen: _Pen) -> None:
    pen.ring((10, 10), 7, 2)
    pen.line([(15.2, 15.2), (20.5, 20.5)], 3)


def _power(pen: _Pen) -> None:
    pen.arc((3.5, 4.5, 20.5, 21.5), -55, 235, 2.2)
    pen.line([(12, 3), (12, 11.5)], 2.2)


def _exit(pen: _Pen) -> None:
    pen.line([(6, 12), (19, 12)], 2.2)
    pen.line([(11, 7), (6, 12), (11, 17)], 2.2)


def _plug(pen: _Pen) -> None:
    pen.line([(9.5, 2), (9.5, 7)], 1.8)
    pen.line([(14.5, 2), (14.5, 7)], 1.8)
    pen.rectangle((6, 7, 18, 15), radius=2)
    pen.polygon([(9, 15), (15, 15), (13.5, 18.5), (10.5, 18.5)])
    pen.line([(12, 18), (12, 22.5)], 1.8)


def _button(pen: _Pen) -> None:
    pen.ring((12, 12), 9.5, 1.8)
    pen.circle((12, 12), 5)


def _card(pen: _Pen) -> None:
    pen.polygon([(5, 2), (15, 2), (19.5, 6.5), (19.5, 22), (5, 22)])
    for x in (8, 11, 14):
        pen.rectangle((x, 3.5, x + 1.6, 7.5), ink=0)


def _trash(pen: _Pen) -> None:
    pen.line([(4, 6), (20, 6)], 2)
    pen.line([(9.5, 5), (9.5, 3), (14.5, 3), (14.5, 5)], 1.6)
    pen.polygon([(6, 8.5), (18, 8.5), (16.8, 21.5), (7.2, 21.5)])
    for x in (10.2, 13.8):
        pen.line([(x, 11.5), (x, 18.5)], 1.4, ink=0)


def _record(pen: _Pen) -> None:
    pen.circle((12, 12), 8)


def _up(pen: _Pen) -> None:
    pen.line([(5, 16), (12, 9), (19, 16)], 2.4)


def _down(pen: _Pen) -> None:
    pen.line([(5, 8), (12, 15), (19, 8)], 2.4)


def _play(pen: _Pen) -> None:
    pen.polygon([(7, 4), (20.5, 12), (7, 20)])


def _pause(pen: _Pen) -> None:
    pen.rectangle((5.5, 4, 10.5, 20), radius=1)
    pen.rectangle((13.5, 4, 18.5, 20), radius=1)


def _turn(pen: _Pen) -> None:
    """Turning the knob: most of a circle, with an arrowhead going clockwise."""
    centre, radius, end = 12.0, 8.0, math.radians(40)
    pen.arc((centre - radius, centre - radius, centre + radius, centre + radius), -230, 40, 2.6)
    tip_x, tip_y = centre + radius * math.cos(end), centre + radius * math.sin(end)
    along_x, along_y = -math.sin(end), math.cos(end)  # clockwise on screen, where y points down
    out_x, out_y = math.cos(end), math.sin(end)
    pen.polygon([(tip_x + 4.5 * along_x, tip_y + 4.5 * along_y),
                 (tip_x + 4.5 * out_x, tip_y + 4.5 * out_y),
                 (tip_x - 4.5 * out_x, tip_y - 4.5 * out_y)])


def _press(pen: _Pen) -> None:
    pen.circle((12, 12), 6.5)


def _hold(pen: _Pen) -> None:
    """A press kept down: the press's dot inside a ring like the hold bar's."""
    pen.circle((12, 12), 4.5)
    pen.ring((12, 12), 10.5, 2.2)


_DRAWINGS: Dict[str, Callable[[_Pen], None]] = {
    "camera": _camera,
    "video": _video,
    "timelapse": _timelapse,
    "iso": _iso,
    "shutter": _shutter,
    "size": _size,
    "format": _format,
    "balance": _balance,
    "contrast": _contrast,
    "settings": _settings,
    "sync": _sync,
    "wifi": _wifi,
    "lock": _lock,
    "tick": _tick,
    "focus": _focus,
    "power": _power,
    "exit": _exit,
    "plug": _plug,
    "button": _button,
    "card": _card,
    "trash": _trash,
    "record": _record,
    "up": _up,
    "down": _down,
    "play": _play,
    "pause": _pause,
    "turn": _turn,
    "press": _press,
    "hold": _hold,
}
