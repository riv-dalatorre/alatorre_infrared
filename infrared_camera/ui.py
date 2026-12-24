"""The user interface: what the knob does and what the screen shows."""
from __future__ import annotations

import dataclasses
import enum
import logging
import queue
import time
from typing import Any, Callable, List, Optional, Union

import numpy

from .events import Event, EventKind
from .link import CaptureConnection, CaptureStatus, Command
from .screen import GREEN, GREY, RED, WHITE, Line, Screen
from .settings import AUTO, PHOTO, VIDEO_FPS

logger = logging.getLogger(__name__)

MENU_GESTURE_DETENTS = 5  # turned while the button is held: about 90 degrees on a 20-detent knob
HOLD_TO_CLOSE_MENU = 1.0  # s
MENU_TIMEOUT = 20.0  # s without input before the menu closes
FRAME_INTERVAL = 0.1  # s between screen updates; drawing one takes ~35 ms of the single CPU
IDLE_REFRESH_INTERVAL = 0.5  # s between updates when nothing changes, as during long exposures
FLASH_TIME = 0.2  # s the preview is outlined after each new photo or recording
FOCUS_ZOOMS = (2, 4, 8)
POWER_OFF_MESSAGE = ("Powering off", "Switch off once", "the LED stays off")


class _View(enum.Enum):
    VIEWFINDER = enum.auto()
    MENU = enum.auto()  # turning moves between items
    EDIT = enum.auto()  # turning changes the selected item
    FOCUS = enum.auto()  # magnified preview; turning changes the magnification


@dataclasses.dataclass(frozen=True)
class _Choice:
    """A menu item that edits a setting."""

    title: str
    setting: str
    label: Callable[[Any], str]


def _iso_label(iso: int) -> str:
    return "Auto" if iso == AUTO else str(iso)


def _shutter_label(shutter_us: int) -> str:
    if shutter_us == AUTO:
        return "Auto"
    if shutter_us < 1000000:
        return "1/%d" % round(1000000 / shutter_us)
    return "%ds" % (shutter_us // 1000000)


def _ir_balance_label(ir_balance: bool) -> str:
    return "Auto" if ir_balance else "Off"


_FORMAT_LABELS = {"jpeg": "JPG", "png": "PNG"}
_ISO = _Choice("ISO", "iso", _iso_label)
_SHUTTER = _Choice("Shutter", "shutter_us", _shutter_label)
_MODE = _Choice("Mode", "mode", str.capitalize)
_SIZE = _Choice("Size", "photo_size", str)
_FORMAT = _Choice("Format", "image_format", _FORMAT_LABELS.__getitem__)
_IR_BALANCE = _Choice("IR bal.", "ir_balance", _ir_balance_label)
_FOCUS = "Focus"
_POWER_OFF = "Power"
_EXIT = "Exit"
_MenuItem = Union[_Choice, str]


class Ui:
    """Runs the screen and the knob until a QUIT event.

    In the viewfinder, a press is reported to the capture service, which takes a photo or starts or
    stops recording unless the side port has a plug in. Holding the button and turning the knob
    opens the menu, and tells the service to discard whatever that press started.
    """

    def __init__(self, screen: Screen, capture: CaptureConnection) -> None:
        self._screen = screen
        self._capture = capture
        self._status: Optional[CaptureStatus] = None  # None until the capture service reports
        self._frame: Optional[numpy.ndarray] = None
        self._view = _View.VIEWFINDER
        self._menu_index = 0
        self._zoom_index = 1
        self._power_off_chosen = False
        self._powering_off = False
        self._press_time: Optional[float] = None  # when the button went down; None once released or used up
        self._press_turns = 0  # detents turned while the button is down
        self._last_input = 0.0
        self._flash_until = 0.0
        self._needs_render = True
        self._last_render = 0.0
        self._running = True

    def run(self, events: "queue.SimpleQueue[Event]") -> None:
        while self._running:
            self._handle_events(events)
            if self._view is not _View.VIEWFINDER and time.monotonic() - self._last_input > MENU_TIMEOUT:
                self._close_menu()
            self._render_when_due()
        if not self._powering_off:
            self._screen.show_message(["Camera", "stopped"])

    def _handle_events(self, events: "queue.SimpleQueue[Event]") -> None:
        """Waits for an event until the next screen update is due, then handles every pending one."""
        try:
            event = events.get(timeout=FRAME_INTERVAL if self._needs_render else IDLE_REFRESH_INTERVAL)
        except queue.Empty:
            return
        while True:
            self._handle(event)
            try:
                event = events.get_nowait()
            except queue.Empty:
                return

    def _handle(self, event: Event) -> None:
        self._needs_render = True
        if event.kind is EventKind.PREVIEW:
            self._frame = event.value
        elif event.kind is EventKind.STATUS:
            self._on_status(event.value)
        elif event.kind is EventKind.DISCONNECTED:
            logger.warning("Capture service disconnected")
            self._status = None
            self._frame = None
            self._close_menu()
        elif event.kind is EventKind.QUIT:
            self._running = False
        elif self._status is None:
            return  # without the capture service the knob has nothing to control
        elif event.kind is EventKind.BUTTON:
            self._on_button(event.value)
        elif event.kind is EventKind.TURN:
            self._on_turn(event.value)

    def _on_status(self, status: CaptureStatus) -> None:
        if self._status is None:
            logger.info("Capture service connected")
        elif status.last_capture and status.last_capture != self._status.last_capture:
            self._flash_until = time.monotonic() + FLASH_TIME
        self._status = status

    def _on_button(self, pressed: bool) -> None:
        now = time.monotonic()
        self._last_input = now
        if pressed:
            self._press_time = now
            self._press_turns = 0
            if self._view is _View.VIEWFINDER:
                self._capture.send(Command.BUTTON_PRESSED)
            return
        press_time, self._press_time = self._press_time, None
        if press_time is None or self._view is _View.VIEWFINDER:
            return
        if now - press_time >= HOLD_TO_CLOSE_MENU:
            self._close_menu()
        else:
            self._select()

    def _on_turn(self, detents: int) -> None:
        self._last_input = time.monotonic()
        if self._view is _View.VIEWFINDER:
            if self._press_time is None:
                return
            self._press_turns += abs(detents)
            if self._press_turns >= MENU_GESTURE_DETENTS:
                self._press_time = None  # used up: releasing it does nothing
                self._capture.send(Command.UNDO_BUTTON)
                self._view = _View.MENU
        elif self._view is _View.MENU:
            self._menu_index = (self._menu_index + detents) % len(self._menu_items())
        elif self._view is _View.EDIT:
            self._edit(detents)
        else:
            self._zoom_index = max(0, min(len(FOCUS_ZOOMS) - 1, self._zoom_index + detents))
            self._capture.send(Command.ZOOM, FOCUS_ZOOMS[self._zoom_index])

    def _select(self) -> None:
        """Acts on a short press in the menu."""
        item = self._menu_items()[self._menu_index]
        if self._view is _View.FOCUS:
            self._capture.send(Command.ZOOM, 1)
            self._view = _View.MENU
        elif self._view is _View.EDIT:
            if item == _POWER_OFF and self._power_off_chosen:
                self._capture.send(Command.POWER_OFF)
                self._powering_off = True
            else:
                self._view = _View.MENU
        elif item == _FOCUS:
            self._capture.send(Command.ZOOM, FOCUS_ZOOMS[self._zoom_index])
            self._view = _View.FOCUS
        elif item == _EXIT:
            self._close_menu()
        else:
            self._power_off_chosen = False
            self._view = _View.EDIT

    def _edit(self, detents: int) -> None:
        item = self._menu_items()[self._menu_index]
        if item == _POWER_OFF:
            self._power_off_chosen = detents > 0
        else:
            self._capture.send(Command.STEP_SETTING, (item.setting, detents))

    def _close_menu(self) -> None:
        if self._view is _View.FOCUS:
            self._capture.send(Command.ZOOM, 1)
        self._view = _View.VIEWFINDER

    def _menu_items(self) -> List[_MenuItem]:
        items: List[_MenuItem] = [_ISO, _SHUTTER, _MODE]
        if self._status.settings.mode == PHOTO:
            items += [_SIZE, _FORMAT]
        return items + [_IR_BALANCE, _FOCUS, _POWER_OFF, _EXIT]

    def _render_when_due(self) -> None:
        elapsed = time.monotonic() - self._last_render
        if elapsed < FRAME_INTERVAL or (not self._needs_render and elapsed < IDLE_REFRESH_INTERVAL):
            return
        now = time.monotonic()
        if self._powering_off:
            self._screen.show_message(POWER_OFF_MESSAGE)
        elif self._status is None:
            self._screen.show_message(["Waiting for", "camera"])
        elif self._view is _View.VIEWFINDER:
            border = WHITE if now < self._flash_until else None
            self._screen.show(self._frame, self._status_lines(now), border=border)
        else:
            self._screen.show(self._frame, self._menu_lines(), meter=self._meter())
        self._last_render = now
        self._needs_render = False

    def _status_lines(self, now: float) -> List[Line]:
        status = self._status
        settings = status.settings
        lines = []
        if now < status.notice_until:
            lines.append(Line(status.notice, RED))
        if status.write_failed:
            lines.append(Line("Save err", RED))
        if status.recording_since is not None:
            lines.append(Line("●%d:%02d" % divmod(int(now - status.recording_since), 60), RED, large=True))
        else:
            lines.append(Line(settings.mode.upper(), large=True))
        if settings.iso == AUTO and settings.shutter_us == AUTO:
            lines.append(Line("AUTO", GREEN))
        else:
            lines.append(Line("ISO " + _iso_label(settings.iso)))
            lines.append(Line("T " + _shutter_label(settings.shutter_us)))
        if settings.mode == PHOTO:
            lines.append(Line("%s %s" % (settings.photo_size, _FORMAT_LABELS[settings.image_format])))
        else:
            lines.append(Line("1080p%d" % VIDEO_FPS))
        lines.append(Line("Trig EXT" if status.port_connected else "Trig BTN", GREEN))
        if status.last_capture:
            lines.append(Line(status.last_capture, GREY))
        lines.append(Line(_size_label(status.free_bytes) + " free", GREY))
        return lines

    def _menu_lines(self) -> List[Line]:
        if self._view is _View.FOCUS:
            return [Line("Focus", GREY), Line("%dx" % FOCUS_ZOOMS[self._zoom_index], GREEN, large=True)]
        items = self._menu_items()
        item = items[self._menu_index]
        editing = self._view is _View.EDIT
        position = Line("%d/%d" % (self._menu_index + 1, len(items)), GREY)
        if isinstance(item, _Choice):
            value = item.label(getattr(self._status.settings, item.setting))
            return [Line(item.title, GREY), Line(value, GREEN if editing else WHITE, large=True), position]
        if item == _POWER_OFF and editing:
            answer = Line("Yes", RED, large=True) if self._power_off_chosen else Line("No", GREEN, large=True)
            return [Line("Power off", GREY), answer, position]
        return [Line("Menu", GREY), Line(item, large=True), position]

    def _meter(self) -> Optional[float]:
        """Mean preview brightness from 0 to 1 while ISO or shutter is selected, otherwise None."""
        if self._view is _View.FOCUS or self._frame is None:
            return None
        if self._menu_items()[self._menu_index] not in (_ISO, _SHUTTER):
            return None
        return float(self._frame.mean()) / 255


def _size_label(size_bytes: int) -> str:
    if size_bytes >= 10 ** 9:
        return "%dG" % (size_bytes // 10 ** 9)
    return "%dM" % (size_bytes // 10 ** 6)
