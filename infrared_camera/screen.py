"""What the screen shows: viewfinder, menu, setting editor, focus aid, playback, Wi-Fi networks, text entry and
messages."""
from __future__ import annotations

import dataclasses
import math
from typing import Callable, Dict, Optional, Sequence, Tuple

import numpy
from PIL import Image, ImageDraw, ImageFont

from . import icons
from .display import Display
from .link import PREVIEW_BOX

Colour = Tuple[int, int, int]
BLACK = (0, 0, 0)
PANEL = (18, 18, 22)
RULE = (46, 46, 54)
WHITE = (235, 235, 235)
GREY = (128, 128, 138)
DIM = (58, 58, 66)
ACCENT = (255, 145, 40)
ACCENT_SHADE = (70, 38, 8)
RED = (255, 60, 55)
RED_SHADE = (96, 16, 14)
GREEN = (70, 215, 120)

FLASH_TIME = 0.3  # s the preview flashes after each new photo or recording
TOAST_TIME = 2.0  # s the newest file's name shows over the preview

_UNSAVED_SHADE = 0.65  # how dark the parts of the preview that aren't saved are shaded, from 0 to 1
_FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
_BOLD_FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
_WIDTH, _HEIGHT = Display.WIDTH, Display.HEIGHT
_PANEL_LEFT = PREVIEW_BOX[0] + 1  # the status panel beside the preview, after a one-pixel rule
_PANEL_CENTRE = (_PANEL_LEFT + _WIDTH) // 2
_PANEL_TEXT_LEFT = _PANEL_LEFT + 3
_PANEL_TEXT_RIGHT = _WIDTH - 3
_CAROUSEL_SPACING = 40  # px between menu icons
_HISTOGRAM_BINS = 15
_SLIDE_GAP = 8  # px between photos sliding through the playback box
_VALUE_ICON = 11  # px
_MAP_SIZE = (24, 18)  # px of a magnified photo's map


@dataclasses.dataclass(frozen=True)
class _WheelLayout:
    box: Tuple[int, int, int, int]  # the rows turn through its middle, which marks the chosen one
    spacing: int  # px between the rows' centres
    background: Colour  # round the box, where the rows scroll out of sight


_EDITOR_WHEEL = _WheelLayout((22, 16, 138, _HEIGHT), 21, BLACK)
_PREVIEW_WHEEL = _WheelLayout((_PANEL_LEFT + 2, 13, _WIDTH - 2, 55), 14, PANEL)  # in the panel beside the preview
_NETWORKS_WHEEL = _WheelLayout((4, 23, 140, 73), 16, BLACK)  # three whole rows, none cut in half at rest
_CHARACTER_SPACING = 19  # px between characters on the text entry's wheel
_SPACE = "\u2423"  # how a space shows while typing: an open box


@dataclasses.dataclass(frozen=True, eq=False)
class ViewfinderView:
    """Everything the viewfinder shows. Times are in seconds."""

    frame: Optional[numpy.ndarray]  # latest preview; None before the first
    icon: str  # the mode's, an icons.icon name
    headline: str  # photo size, video resolution, or timelapse interval
    detail: str  # image format, video frame rate, or timelapse resolution
    # width / height of the middle band of frame that is saved, the rest shaded; None when all of it is
    saved_aspect: Optional[float]
    iso: Optional[str]  # None while automatic
    shutter: Optional[str]  # None while automatic
    ir_balance: bool
    external_trigger: bool  # the side port, not the knob, is the trigger
    free: str  # free storage
    write_failed: bool
    recording: Optional[float]  # time recorded so far; None when not recording
    frames: Optional[int]  # timelapse frames taken, shown in place of the time recorded; None for a video
    exposing: Optional[float]  # time into a long exposure; None when none is under way
    notice: str  # error to show; "" for none
    last_capture: str  # newest file's name; "" for none
    since_capture: float  # time since last_capture appeared
    gesture: float  # progress of the hold-and-turn that opens the menu, 0 to 1


@dataclasses.dataclass(frozen=True)
class MenuEntry:
    title: str
    icon: str  # an icons.icon name
    value: str  # current value; "" for an action


@dataclasses.dataclass(frozen=True, eq=False)
class EditorView:
    """A setting's choices on a wheel."""

    title: str
    icon: str
    values: Sequence[str]
    position: float  # index of the value at the centre, fractional while the wheel turns
    accent: Colour
    preview: bool  # True shows the preview and its histogram beside a narrow wheel
    frame: Optional[numpy.ndarray]
    hold: float  # progress of a hold on the button towards going back, 0 to 1


@dataclasses.dataclass(frozen=True, eq=False)
class PlaybackSlide:
    """A photo or video in the playback box."""

    offset: float  # where it sits, in slides from the box: -1 is a whole slide to the left
    image: Optional[Image.Image]  # fitted within PREVIEW_BOX; None while there is none to show
    video: bool


@dataclasses.dataclass(frozen=True, eq=False)
class PlaybackView:
    """Photos and videos in the box; beside them what is shown and what the knob does."""

    slides: Sequence[PlaybackSlide]
    title: str  # the file's name, or what the view is when there is none
    detail: str  # a line under the title
    value: str  # large text such as a magnification or a time; "" for none
    value_icon: str  # an icons.icon name drawn before value; "" for none
    progress: Optional[float]  # 0 to 1 along a bar under value; None for no bar
    # The part of a magnified photo shown, as (left, top, right, bottom) in fractions of its width and
    # height, for a map of it in the corner; None for none.
    region: Optional[Tuple[float, float, float, float]]
    notice: str  # in red in place of value, such as an error; "" for none
    hints: Sequence[Tuple[str, str]]  # (icon, label) for what turning, pressing and holding do
    loading: bool  # a sharper image or the frame due is on its way
    # Timed by whoever shows the view:
    spinner_step: int = 0
    hold: float = 0.0
    gesture: float = 0.0  # progress of the turn with the button held that deletes, 0 to 1


@dataclasses.dataclass(frozen=True)
class NetworkRow:
    name: str
    bars: int  # signal strength, 0 to 4; 0 when out of range
    secured: bool  # needs a passphrase
    saved: bool


@dataclasses.dataclass(frozen=True, eq=False)
class NetworksView:
    """Wi-Fi networks on a wheel, under the one the camera is on."""

    title: str  # the network the camera is on, or that it is on none
    connected: bool  # title names a network
    rows: Sequence[NetworkRow]  # at least one
    position: float  # index of the row at the centre, fractional while the wheel turns
    spinner_step: Optional[int]  # shows a spinner beside the title while the networks are updating; None for none
    hold: float


@dataclasses.dataclass(frozen=True, eq=False)
class TextEntryView:
    """Text being typed with the knob, a character at a time from a wheel of characters in groups."""

    title: str  # what the text is for
    icon: str
    notice: str  # shown in red in place of the title, such as why the text didn't work; "" for none
    text: str
    characters: str  # the chosen group's, on a wheel that wraps round; "" while finishing is chosen
    position: float  # index into characters at the centre, unwrapped, and fractional while the wheel turns
    groups: Sequence[str]  # names of the groups, the last of them finishing
    group: int  # index of the chosen group
    finish: str  # what finishing does, shown in place of the characters while it is chosen
    can_finish: bool  # finishing shows dim while False
    hold: float


class Screen:
    """Draws whole screens on the Display from cached text and icon masks."""

    def __init__(self, display: Display) -> None:
        self._display = display
        self._fonts = {
            "tiny": ImageFont.truetype(_BOLD_FONT, 8),
            "small": ImageFont.truetype(_FONT, 9),
            "body": ImageFont.truetype(_BOLD_FONT, 10),
            "label": ImageFont.truetype(_BOLD_FONT, 11),
            "title": ImageFont.truetype(_BOLD_FONT, 13),
            "value": ImageFont.truetype(_BOLD_FONT, 15),
            "big": ImageFont.truetype(_BOLD_FONT, 20),
            "logo": ImageFont.truetype(_BOLD_FONT, 32),
        }
        self._texts: Dict[Tuple[str, str], Image.Image] = {}

    def show_viewfinder(self, view: ViewfinderView) -> None:
        image = Image.new("RGB", (_WIDTH, _HEIGHT))
        frame_box = self._paste_frame(image, view.frame)
        saved_box = _middle_band(frame_box, view.saved_aspect)
        if saved_box != frame_box:
            left, top, right, bottom = frame_box
            _tint(image, (left, top, right, saved_box[1]), BLACK, _UNSAVED_SHADE)
            _tint(image, (left, saved_box[3], right, bottom), BLACK, _UNSAVED_SHADE)
        if view.since_capture < FLASH_TIME:
            _tint(image, saved_box, WHITE, 0.75 * (1 - view.since_capture / FLASH_TIME))
        if view.recording is not None:
            self._draw_recording(image, saved_box, view.recording)
        if view.exposing is not None:
            self._draw_exposing(image, view.exposing)
        if view.notice:
            self._draw_banner(image, view.notice)
        elif view.last_capture and view.since_capture < TOAST_TIME:
            self._draw_toast(image, view.last_capture, view.since_capture)
        self._draw_status_panel(image, view)
        _draw_gesture(image, view.gesture, ACCENT)
        self._display.show(image)

    def show_menu(self, entries: Sequence[MenuEntry], position: float, reveal: float, hold: float) -> None:
        """Draws entries as a carousel of icons centred on `position`, an index that is fractional while
        the carousel scrolls and may run past either end, wrapping round.

        reveal: 0 to 1 as the menu opens, sliding and fading in.
        """
        image = Image.new("RGB", (_WIDTH, _HEIGHT))
        shift = -round((1 - reveal) * 12)  # slides down into place as it opens
        tile_top = 4 + shift
        self._paste_mask(image, icons.rounded_rectangle(36, 34, 8), (62, tile_top), _scale(ACCENT_SHADE, reveal))
        self._paste_mask(image, icons.rounded_rectangle(36, 34, 8, line=1), (62, tile_top), _scale(ACCENT, reveal))
        first = math.floor(position) - 2
        for index in range(first, first + 6):
            offset = index - position
            distance = abs(offset)
            colour = _mix(ACCENT, GREY, distance) if distance < 1 else _mix(GREY, DIM, min(1.0, distance - 1))
            size = round(24 - 6 * min(1.0, distance))
            centre = (round(_WIDTH / 2 + offset * _CAROUSEL_SPACING), tile_top + 17)
            self._paste_icon(image, entries[index % len(entries)].icon, size, centre, _scale(colour, reveal))
        nearest = round(position)
        entry = entries[nearest % len(entries)]
        # Titles fade out as the carousel leaves an entry and in as it reaches the next.
        clarity = reveal * (1 - 0.85 * min(1.0, 2 * abs(position - nearest)))
        self._draw_text(image, entry.title, "title", (_WIDTH // 2, 41 + shift), _scale(WHITE, clarity), "centre")
        if entry.value:
            self._draw_text(image, entry.value, "label", (_WIDTH // 2, 58 + shift), _scale(ACCENT, clarity), "centre")
        self._draw_page_dots(image, len(entries), nearest % len(entries), _scale(ACCENT, reveal))
        _draw_hold(image, hold)
        self._display.show(image)

    def show_editor(self, view: EditorView) -> None:
        image = Image.new("RGB", (_WIDTH, _HEIGHT))
        if view.preview:
            self._paste_frame(image, view.frame)
            _draw_panel(image)
            self._draw_values(image, view, _PREVIEW_WHEEL, "body")
            self._draw_text(image, view.title, "body", (_PANEL_CENTRE, 1), WHITE, "centre")
            if view.frame is not None:
                self._draw_histogram(image, view.frame, (_PANEL_TEXT_LEFT, 58, _PANEL_TEXT_RIGHT, 78))
        else:
            self._draw_values(image, view, _EDITOR_WHEEL, "value")
            self._paste_icon(image, view.icon, 14, (11, 9), view.accent)
            self._draw_text(image, view.title, "label", (22, 2), WHITE)
        _draw_hold(image, view.hold)
        self._display.show(image)

    def show_focus(self, frame: Optional[numpy.ndarray], zoom: str, zoom_index: int, zoom_count: int,
                   hold: float) -> None:
        """Draws the magnified preview with a crosshair, and the magnification beside it."""
        image = Image.new("RGB", (_WIDTH, _HEIGHT))
        left, top, right, bottom = self._paste_frame(image, frame)
        x, y = (left + right) // 2, (top + bottom) // 2
        for box in ((x - 9, y, x - 3, y + 1), (x + 3, y, x + 9, y + 1), (x, y - 9, x + 1, y - 3), (x, y + 3, x + 1, y + 9)):
            image.paste(ACCENT, box)
        _draw_panel(image)
        self._paste_icon(image, "focus", 18, (_PANEL_CENTRE, 14), ACCENT)
        self._draw_text(image, zoom, "big", (_PANEL_CENTRE, 30), WHITE, "centre")
        dots_left = _PANEL_CENTRE - (zoom_count * 8 - 3) // 2
        for index in range(zoom_count):
            colour = ACCENT if index == zoom_index else DIM
            self._paste_mask(image, icons.disc(5), (dots_left + index * 8, 64), colour)
        _draw_hold(image, hold)
        self._display.show(image)

    def show_playback(self, view: PlaybackView) -> None:
        image = Image.new("RGB", (_WIDTH, _HEIGHT))
        box = Image.new("RGB", PREVIEW_BOX)
        for slide in view.slides:
            self._draw_slide(box, slide)
        image.paste(box, (0, 0))
        if view.loading:
            corner = (PREVIEW_BOX[0] - 14, PREVIEW_BOX[1] - 14)
            self._paste_mask(image, icons.rounded_rectangle(12, 12, 6, line=2), corner, DIM)
            self._paste_mask(image, icons.spinner(12, view.spinner_step), corner, ACCENT)
        if view.region is not None:
            self._draw_map(image, view.region)
        _draw_panel(image)
        self._draw_text(image, view.title, "body", (_PANEL_CENTRE, 2), WHITE, "centre")
        self._draw_text(image, view.detail, "small", (_PANEL_CENTRE, 14), GREY, "centre")
        if view.notice:
            font = "body" if self._text(view.notice, "body").size[0] <= _PANEL_TEXT_RIGHT - _PANEL_TEXT_LEFT else "tiny"
            self._draw_text(image, view.notice, font, (_PANEL_CENTRE, 28), RED, "centre")
        else:
            self._draw_value(image, view.value, view.value_icon, 26)
        if view.progress is not None:
            image.paste(DIM, (_PANEL_TEXT_LEFT, 42, _PANEL_TEXT_RIGHT, 44))
            filled = _PANEL_TEXT_LEFT + round((_PANEL_TEXT_RIGHT - _PANEL_TEXT_LEFT) * view.progress)
            image.paste(ACCENT, (_PANEL_TEXT_LEFT, 42, filled, 44))
        for row, (hint_icon, label) in enumerate(view.hints):
            top = 48 + 10 * row
            self._paste_mask(image, icons.icon(hint_icon, 9), (_PANEL_TEXT_LEFT, top), ACCENT)
            self._draw_text(image, label, "tiny", (_PANEL_TEXT_LEFT + 12, top), GREY)
        _draw_gesture(image, view.gesture, RED)
        _draw_hold(image, view.hold)
        self._display.show(image)

    def show_message(self, lines: Sequence[str], colour: Colour = WHITE, icon: str = "",
                     spinner_step: Optional[int] = None, progress: Optional[float] = None) -> None:
        """Draws an icon or a spinner (a step from 0 to icons.SPINNER_STEPS) above lines of text,
        the first in colour, all centred, and under them a bar filled to progress, from 0 to 1, unless it is None."""
        image = Image.new("RGB", (_WIDTH, _HEIGHT))
        bar_height = 0 if progress is None else 6
        y = (_HEIGHT - 14 * len(lines) - bar_height) // 2
        if icon or spinner_step is not None:
            y += 13
            centre = (_WIDTH // 2, y - 17)
            if icon:
                self._paste_icon(image, icon, 22, centre, colour)
            else:
                self._paste_mask(image, icons.rounded_rectangle(22, 22, 11, line=2), (centre[0] - 11, centre[1] - 11), DIM)
                self._paste_mask(image, icons.spinner(22, spinner_step), (centre[0] - 11, centre[1] - 11), ACCENT)
        for index, line in enumerate(lines):
            font, line_colour = ("label", colour) if index == 0 else ("small", GREY)
            self._draw_text(image, line, font, (_WIDTH // 2, y), line_colour, "centre")
            y += 14
        if progress is not None:
            left, right = 30, _WIDTH - 30
            image.paste(DIM, (left, y + 2, right, y + 5))
            image.paste(ACCENT, (left, y + 2, left + round((right - left) * progress), y + 5))
        self._display.show(image)

    def show_networks(self, view: NetworksView) -> None:
        image = Image.new("RGB", (_WIDTH, _HEIGHT))
        left, _, right, _ = _NETWORKS_WHEEL.box
        text_height = self._text("0", "body").size[1]

        def draw_network(index: int, centre_y: float, colour: Colour) -> None:
            row = view.rows[index]
            marks_left = self._draw_network_marks(image, row, (right - 4, round(centre_y)), colour)
            name = self._fitted(row.name, "body", marks_left - 4 - (left + 5))
            self._draw_text(image, name, "body", (left + 5, round(centre_y - text_height / 2 - 1)), colour)

        self._draw_wheel(image, _NETWORKS_WHEEL, len(view.rows), view.position, ACCENT, draw_network)
        title_colour = WHITE if view.connected else GREY
        self._paste_icon(image, "wifi", 12, (9, 7), title_colour)
        self._draw_text(image, self._fitted(view.title, "label", _WIDTH - 36), "label", (18, 1), title_colour)
        if view.spinner_step is not None:
            corner = (_WIDTH - 14, 1)
            self._paste_mask(image, icons.rounded_rectangle(12, 12, 6, line=2), corner, DIM)
            self._paste_mask(image, icons.spinner(12, view.spinner_step), corner, ACCENT)
        _draw_hold(image, view.hold)
        self._display.show(image)

    def show_text_entry(self, view: TextEntryView) -> None:
        image = Image.new("RGB", (_WIDTH, _HEIGHT))
        heading_colour = RED if view.notice else WHITE
        self._paste_icon(image, view.icon, 14, (11, 9), RED if view.notice else ACCENT)
        self._draw_text(image, self._fitted(view.notice or view.title, "label", _WIDTH - 26), "label", (22, 2),
                        heading_colour)
        self._draw_typed(image, view.text)
        if view.characters:
            self._draw_characters(image, view.characters, view.position)
        else:
            self._draw_finish(image, view.finish, view.can_finish)
        slot = _WIDTH // len(view.groups)
        for index, name in enumerate(view.groups):
            centre_x = slot * index + slot // 2
            colour = ACCENT if index == view.group else GREY
            if index == view.group:
                self._paste_mask(image, icons.rounded_rectangle(slot - 4, 13, 4, line=1), (centre_x - slot // 2 + 2, 62),
                                 ACCENT)
            self._draw_text(image, name, "body", (centre_x, 63), colour, "centre")
        _draw_hold(image, view.hold)
        self._display.show(image)

    def show_splash(self) -> None:
        image = Image.new("RGB", (_WIDTH, _HEIGHT))
        self._draw_text(image, "AIR", "logo", (_WIDTH // 2, 12), ACCENT, "centre")
        image.paste(ACCENT_SHADE, (52, 51, 108, 52))
        self._draw_text(image, " ".join("INFRARED"), "small", (_WIDTH // 2, 56), GREY, "centre")
        self._display.show(image)

    def _draw_status_panel(self, image: Image.Image, view: ViewfinderView) -> None:
        _draw_panel(image)
        header = (_PANEL_TEXT_LEFT + 6, 9)
        if view.recording is not None:
            blink = RED if view.recording % 1 < 0.6 else RED_SHADE
            self._paste_icon(image, "record", 11, header, blink)
            minutes, seconds = divmod(int(view.recording), 60)
            progress = "%d:%02d" % (minutes, seconds) if view.frames is None else str(view.frames)
            self._draw_text(image, progress, "body", (_PANEL_TEXT_RIGHT, 3), RED, "right")
        else:
            self._paste_icon(image, view.icon, 13, header, WHITE)
            self._draw_text(image, view.headline, "body", (_PANEL_TEXT_RIGHT, 3), WHITE, "right")
        if view.iso is None and view.shutter is None:
            self._paste_mask(image, icons.rounded_rectangle(46, 20, 5, line=1), (_PANEL_TEXT_LEFT, 21), GREEN)
            self._draw_text(image, "AUTO", "label", (_PANEL_CENTRE, 24), GREEN, "centre")
        else:
            self._draw_text(image, "ISO", "small", (_PANEL_TEXT_LEFT, 20), GREY)
            self._draw_setting(image, view.iso, 20)
            self._paste_icon(image, "shutter", 9, (_PANEL_TEXT_LEFT + 5, 38), GREY)
            self._draw_setting(image, view.shutter, 33)
        self._draw_text(image, view.detail, "small", (_PANEL_TEXT_LEFT, 46), GREY)
        if view.ir_balance:
            self._draw_text(image, "IR", "tiny", (_PANEL_TEXT_RIGHT, 47), ACCENT, "right")
        image.paste(RULE, (_PANEL_TEXT_LEFT, 61, _PANEL_TEXT_RIGHT + 1, 62))
        if view.external_trigger:
            self._paste_icon(image, "plug", 12, (_PANEL_TEXT_LEFT + 6, 71), GREEN)
        else:
            self._paste_icon(image, "button", 12, (_PANEL_TEXT_LEFT + 6, 71), GREY)
        storage_colour = RED if view.write_failed else GREY
        free = "ERR" if view.write_failed else view.free
        width = self._draw_text(image, free, "small", (_PANEL_TEXT_RIGHT, 66), storage_colour, "right")
        self._paste_icon(image, "card", 9, (_PANEL_TEXT_RIGHT - width - 6, 71), storage_colour)

    def _draw_setting(self, image: Image.Image, value: Optional[str], top: int) -> None:
        if value is None:
            self._draw_text(image, "Auto", "body", (_PANEL_TEXT_RIGHT, top), GREEN, "right")
        else:
            self._draw_text(image, value, "body", (_PANEL_TEXT_RIGHT, top), WHITE, "right")

    def _draw_recording(self, image: Image.Image, box: Tuple[int, int, int, int], seconds: float) -> None:
        left, top, right, bottom = box
        pulse = 0.55 + 0.45 * math.cos(seconds * 2 * math.pi)
        colour = _scale(RED, pulse)
        for edge in ((left, top, right, top + 2), (left, bottom - 2, right, bottom),
                     (left, top, left + 2, bottom), (right - 2, top, right, bottom)):
            image.paste(colour, edge)
        chip_left, chip_top = left + 5, top + 5
        _tint(image, (chip_left, chip_top, chip_left + 29, chip_top + 11), BLACK, 0.6)
        if seconds % 1 < 0.6:
            self._paste_mask(image, icons.disc(5), (chip_left + 3, chip_top + 3), RED)
        self._draw_text(image, "REC", "tiny", (chip_left + 10, chip_top + 1), WHITE)

    def _draw_exposing(self, image: Image.Image, seconds: float) -> None:
        centre_x, centre_y = PREVIEW_BOX[0] // 2, PREVIEW_BOX[1] // 2
        backdrop = icons.disc(46).point(lambda value: value * 180 // 255)
        image.paste(BLACK, (centre_x - 23, centre_y - 23), backdrop)
        corner = (centre_x - 17, centre_y - 17)
        self._paste_mask(image, icons.rounded_rectangle(34, 34, 17, line=3), corner, DIM)
        self._paste_mask(image, icons.spinner(34, icons.spinner_step(seconds)), corner, ACCENT)
        self._draw_text(image, "%ds" % seconds, "label", (centre_x, centre_y - 7), WHITE, "centre")

    def _draw_banner(self, image: Image.Image, text: str) -> None:
        width = PREVIEW_BOX[0] - 8
        self._paste_mask(image, icons.rounded_rectangle(width, 15, 4), (4, 61), RED_SHADE)
        self._paste_mask(image, icons.rounded_rectangle(width, 15, 4, line=1), (4, 61), RED)
        self._draw_text(image, text, "body", (PREVIEW_BOX[0] // 2, 62), WHITE, "centre")

    def _draw_toast(self, image: Image.Image, text: str, age: float) -> None:
        slide = min(1.0, age / 0.15)
        fade = min(1.0, (TOAST_TIME - age) / 0.4)
        mask = self._text(text, "body")
        width = mask.size[0] + 12
        top = 62 + round((1 - slide) ** 3 * 18)
        backdrop = icons.rounded_rectangle(width, 14, 7).point(lambda value: int(value * 0.7 * fade))
        image.paste(BLACK, (4, top), backdrop)
        self._paste_mask(image, mask, (10, top + 1), _scale(WHITE, fade))

    def _draw_values(self, image: Image.Image, view: EditorView, layout: _WheelLayout, font: str) -> None:
        """Draws view's values centred on a wheel."""
        text_height = self._text("0", font).size[1]
        centre_x = (layout.box[0] + layout.box[2]) // 2

        def draw_value(index: int, centre_y: float, colour: Colour) -> None:
            self._draw_text(image, view.values[index], font, (centre_x, round(centre_y - text_height / 2 - 1)), colour,
                            "centre")

        self._draw_wheel(image, layout, len(view.values), view.position, view.accent, draw_value)

    def _draw_wheel(self, image: Image.Image, layout: _WheelLayout, count: int, position: float, accent: Colour,
                    draw_row: Callable[[int, float, Colour], None]) -> None:
        """Draws count rows on a wheel turning through the middle of layout's box, which marks the row at position,
        an index that is fractional while the wheel turns. draw_row(index, centre_y, colour) draws one row."""
        left, top, right, bottom = layout.box
        middle = (top + bottom) // 2
        band_height = layout.spacing + 2
        band = (left, middle - band_height // 2)
        self._paste_mask(image, icons.rounded_rectangle(right - left, band_height, 5), band, _scale(accent, 0.28))
        self._paste_mask(image, icons.rounded_rectangle(right - left, band_height, 5, line=1), band, accent)
        first = max(0, math.floor(position) - 3)
        for index in range(first, min(count, first + 7)):
            offset = index - position
            centre_y = middle + offset * layout.spacing
            if top - layout.spacing <= centre_y <= bottom + layout.spacing:
                draw_row(index, centre_y, _wheel_colour(accent, abs(offset)))
        # The wheel's rows scroll under the area round it rather than over it.
        image.paste(layout.background, (left, 0, right, top))
        image.paste(layout.background, (left, bottom, right, _HEIGHT))
        arrows_x = right + 10 if right + 10 < _WIDTH else None
        if arrows_x is not None:
            nearest = round(position)
            up_colour = GREY if nearest > 0 else DIM
            down_colour = GREY if nearest < count - 1 else DIM
            self._paste_icon(image, "up", 12, (arrows_x, middle - 12), up_colour)
            self._paste_icon(image, "down", 12, (arrows_x, middle + 12), down_colour)

    def _draw_network_marks(self, image: Image.Image, row: NetworkRow, right_middle: Tuple[int, int],
                            colour: Colour) -> int:
        """Draws row's signal bars with their right edge and middle at right_middle, and before them a tick if it is
        saved or else a lock if it is secured; returns the left edge of what it drew."""
        right, middle = right_middle
        left = right - 11
        for bar in range(4):
            x = left + 3 * bar
            image.paste(colour if bar < row.bars else DIM, (x, middle + 1 - 2 * bar, x + 2, middle + 5))
        mark = "tick" if row.saved else "lock" if row.secured else ""
        if mark:
            left -= 13
            self._paste_icon(image, mark, 10, (left + 5, middle), colour)
        return left

    def _draw_typed(self, image: Image.Image, text: str) -> None:
        """Draws the text typed so far, its end if it is too long, followed by a cursor, on a rule."""
        shown = self._fitted_end(text.replace(" ", _SPACE), "label", _WIDTH - 20)
        width = self._draw_text(image, shown, "label", (6, 18), WHITE) if shown else 0
        image.paste(ACCENT, (7 + width, 29, 13 + width, 31))
        image.paste(RULE, (4, 33, _WIDTH - 4, 34))

    def _draw_characters(self, image: Image.Image, characters: str, position: float) -> None:
        """Draws characters on a wheel that turns sideways and wraps round, marking the one at position."""
        centre_x, centre_y = _WIDTH // 2, 47
        corner = (centre_x - 11, centre_y - 11)
        self._paste_mask(image, icons.rounded_rectangle(22, 22, 5), corner, _scale(ACCENT, 0.28))
        self._paste_mask(image, icons.rounded_rectangle(22, 22, 5, line=1), corner, ACCENT)
        text_height = self._text("0", "value").size[1]
        first = math.floor(position) - 5
        for index in range(first, first + 11):
            offset = index - position
            character = characters[index % len(characters)]
            self._draw_text(image, _SPACE if character == " " else character, "value",
                            (round(centre_x + offset * _CHARACTER_SPACING), centre_y - text_height // 2 - 1),
                            _wheel_colour(ACCENT, abs(offset)), "centre")

    def _draw_finish(self, image: Image.Image, label: str, enabled: bool) -> None:
        """Draws what finishing does where the characters' wheel goes, dim unless enabled."""
        colour = ACCENT if enabled else DIM
        width = self._text(label, "value").size[0] + 16
        corner = ((_WIDTH - width) // 2, 36)
        self._paste_mask(image, icons.rounded_rectangle(width, 22, 5), corner, _scale(colour, 0.28))
        self._paste_mask(image, icons.rounded_rectangle(width, 22, 5, line=1), corner, colour)
        self._draw_text(image, label, "value", (_WIDTH // 2, 38), colour if enabled else GREY, "centre")

    def _fitted(self, text: str, font: str, width: int) -> str:
        """Returns text, or as much of its start as fits in width followed by an ellipsis."""
        measure = self._fonts[font].getsize
        if measure(text)[0] <= width:
            return text
        while text and measure(text + "\u2026")[0] > width:
            text = text[:-1]
        return text + "\u2026"

    def _fitted_end(self, text: str, font: str, width: int) -> str:
        """Returns text, or an ellipsis followed by as much of its end as fits in width."""
        measure = self._fonts[font].getsize
        if measure(text)[0] <= width:
            return text
        while text and measure("\u2026" + text)[0] > width:
            text = text[1:]
        return "\u2026" + text

    def _draw_histogram(self, image: Image.Image, frame: numpy.ndarray, box: Tuple[int, int, int, int]) -> None:
        """Draws the preview's brightness histogram; the brightest bin shows red when highlights clip."""
        left, top, right, bottom = box
        levels = frame[..., 1].astype(numpy.uint16) * _HISTOGRAM_BINS >> 8
        counts = numpy.bincount(levels.ravel(), minlength=_HISTOGRAM_BINS)
        # Square roots of the counts, so sparse shadows and highlights still show.
        heights = numpy.rint(numpy.sqrt(counts / max(1, counts.max())) * (bottom - top)).astype(int)
        pitch = (right - left) // _HISTOGRAM_BINS
        image.paste(RULE, (left, bottom, left + pitch * _HISTOGRAM_BINS, bottom + 1))
        for index, height in enumerate(heights.tolist()):
            if height == 0:
                continue
            colour = RED if index == _HISTOGRAM_BINS - 1 else GREY
            x = left + index * pitch
            image.paste(colour, (x, bottom - height, x + pitch - 1, bottom))

    def _draw_page_dots(self, image: Image.Image, count: int, selected: int, colour: Colour) -> None:
        left = (_WIDTH - (count * 7 - 3)) // 2
        for index in range(count):
            self._paste_mask(image, icons.disc(4), (left + index * 7, 73), colour if index == selected else DIM)

    def _draw_slide(self, box: Image.Image, slide: PlaybackSlide) -> None:
        """Draws slide's image centred in the playback box, or an icon of what it is while there is none."""
        box_width, box_height = PREVIEW_BOX
        shift = round(slide.offset * (box_width + _SLIDE_GAP))
        if slide.image is None:
            self._paste_icon(box, "video" if slide.video else "camera", 22, (shift + box_width // 2, box_height // 2), DIM)
            return
        width, height = slide.image.size
        box.paste(slide.image, (shift + (box_width - width) // 2, (box_height - height) // 2))
        if slide.video:
            self._paste_mask(box, icons.icon("video", 9), (shift + 3, 1), GREY)  # in the bar above the wide frame

    def _draw_map(self, image: Image.Image, region: Tuple[float, float, float, float]) -> None:
        """Draws a map of a 4:3 photo in the playback box's lower left corner, marking region on it."""
        width, height = _MAP_SIZE
        left, top = 4, PREVIEW_BOX[1] - height - 4
        _tint(image, (left - 1, top - 1, left + width + 1, top + height + 1), BLACK, 0.6)
        self._paste_mask(image, icons.rounded_rectangle(width, height, 0, line=1), (left, top), GREY)
        # At least two pixels each way, so the most magnified view still shows.
        view_left = left + min(width - 2, round(region[0] * width))
        view_top = top + min(height - 2, round(region[1] * height))
        view_right = max(view_left + 2, left + round(region[2] * width))
        view_bottom = max(view_top + 2, top + round(region[3] * height))
        image.paste(ACCENT, (view_left, view_top, view_right, view_bottom))

    def _draw_value(self, image: Image.Image, text: str, icon_name: str, top: int) -> None:
        """Draws an icon and large text side by side, centred in the panel; smaller text if it would not fit,
        and with no text a bigger icon alone."""
        if not text:
            if icon_name:
                self._paste_icon(image, icon_name, 2 * _VALUE_ICON, (_PANEL_CENTRE, top + 8), GREY)
            return
        icon_width = _VALUE_ICON + 3 if icon_name else 0
        font = "value"
        if icon_width + self._text(text, font).size[0] > _PANEL_TEXT_RIGHT - _PANEL_TEXT_LEFT:
            font = "label"
        left = _PANEL_CENTRE - (icon_width + self._text(text, font).size[0]) // 2
        if icon_name:
            self._paste_mask(image, icons.icon(icon_name, _VALUE_ICON), (left, top + 3), ACCENT)
        self._draw_text(image, text, font, (left + icon_width, top + (0 if font == "value" else 2)), WHITE)

    def _paste_frame(self, image: Image.Image, frame: Optional[numpy.ndarray]) -> Tuple[int, int, int, int]:
        """Pastes frame centred in PREVIEW_BOX and returns the box it covers; all of it when there is none."""
        box_width, box_height = PREVIEW_BOX
        if frame is None:
            return 0, 0, box_width, box_height
        height, width = frame.shape[:2]
        left, top = (box_width - width) // 2, (box_height - height) // 2
        image.paste(Image.fromarray(frame), (left, top))
        return left, top, left + width, top + height

    def _draw_text(self, image: Image.Image, text: str, font: str, anchor: Tuple[int, int], colour: Colour,
                   align: str = "left") -> int:
        """Draws text with its top at anchor's y and its left, centre or right at anchor's x; returns its width."""
        mask = self._text(text, font)
        x, y = anchor
        width = mask.size[0]
        if align == "centre":
            x -= width // 2
        elif align == "right":
            x -= width
        image.paste(colour, (x, y), mask)
        return width

    def _text(self, text: str, font: str) -> Image.Image:
        key = (text, font)
        mask = self._texts.get(key)
        if mask is None:
            # Timers and free space make an open-ended set; start again rather than grow forever.
            if len(self._texts) > 400:
                self._texts.clear()
            mask = Image.new("L", self._fonts[font].getsize(text))
            ImageDraw.Draw(mask).text((0, 0), text, font=self._fonts[font], fill=255)
            self._texts[key] = mask
        return mask

    def _paste_icon(self, image: Image.Image, name: str, size: int, centre: Tuple[int, int], colour: Colour) -> None:
        self._paste_mask(image, icons.icon(name, size), (centre[0] - size // 2, centre[1] - size // 2), colour)

    def _paste_mask(self, image: Image.Image, mask: Image.Image, corner: Tuple[int, int], colour: Colour) -> None:
        image.paste(colour, corner, mask)


def _draw_panel(image: Image.Image) -> None:
    """Fills the panel beside the preview box, behind the one-pixel rule between them."""
    image.paste(PANEL, (_PANEL_LEFT, 0, _WIDTH, _HEIGHT))
    image.paste(RULE, (_PANEL_LEFT - 1, 0, _PANEL_LEFT, _HEIGHT))


def _draw_gesture(image: Image.Image, progress: float, colour: Colour) -> None:
    """Draws a bar filling along the top of the screen as the knob turns with the button held."""
    if progress > 0:
        image.paste(colour, (0, 0, round(_WIDTH * progress), 2))


def _draw_hold(image: Image.Image, hold: float) -> None:
    """Draws a bar filling along the foot of the screen while a hold on the button goes back."""
    if hold > 0:
        image.paste(ACCENT, (0, _HEIGHT - 2, round(_WIDTH * min(1.0, hold)), _HEIGHT))


def _middle_band(box: Tuple[int, int, int, int], aspect: Optional[float]) -> Tuple[int, int, int, int]:
    """Returns the full-width band across the middle of box whose width / height is aspect; all of box for None."""
    left, top, right, bottom = box
    if aspect is None:
        return box
    height = round((right - left) / aspect)
    band_top = top + (bottom - top - height) // 2
    return left, band_top, right, band_top + height


def _tint(image: Image.Image, box: Tuple[int, int, int, int], colour: Colour, strength: float) -> None:
    """Blends colour over box, strength 0 leaving it as it is and 1 covering it."""
    left, top, right, bottom = box
    image.paste(colour, box, Image.new("L", (right - left, bottom - top), round(255 * strength)))


def _wheel_colour(accent: Colour, distance: float) -> Colour:
    """The colour of a row on a wheel distance rows from its centre: accent there, fading to grey and then dim."""
    return _mix(accent, GREY, distance) if distance < 1 else _mix(GREY, DIM, min(1.0, distance - 1))


def _mix(start: Colour, end: Colour, amount: float) -> Colour:
    return tuple(round(a + (b - a) * amount) for a, b in zip(start, end))  # type: ignore[return-value]


def _scale(colour: Colour, amount: float) -> Colour:
    return _mix(BLACK, colour, amount)
