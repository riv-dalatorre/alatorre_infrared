"""The user interface: what the knob does and what the screen shows."""
from __future__ import annotations

import dataclasses
import enum
import logging
import os
import queue
import time
from typing import Any, Callable, List, Optional, Sequence, Tuple, Union

import numpy

from . import icons
from .animation import Tween
from .events import Event, EventKind
from .google_photos import Problem
from .link import CaptureConnection, CaptureStatus, Command
from .playback import Playback
from .screen import ACCENT, GREEN, RED, TOAST_TIME, Colour, EditorView, MenuEntry, Screen, ViewfinderView
from .settings import AUTO, PHOTO, TIMELAPSE, TIMELAPSE_SIZE, VIDEO, VIDEO_FPS, Settings
from .storage import MEDIA_DIR, media_name
from .sync import Sync, SyncPhase, SyncStatus
from .wifi import Wifi
from .wifi_menu import WifiMenu

logger = logging.getLogger(__name__)

# Turned while the button is held, then released, to open the menu, or in playback to delete: about
# 90 degrees on a 20-detent knob.
GESTURE_DETENTS = 5
HOLD_TO_GO_BACK = 1.0  # s
MENU_TIMEOUT = 20.0  # s without input before the menu closes
FOCUS_TIMEOUT = 60.0  # s; MENU_TIMEOUT for Focus, as fine-tuning the focus often takes longer
TYPING_TIMEOUT = 60.0  # s; MENU_TIMEOUT while typing, as choosing characters one by one takes longer
ANIMATION_INTERVAL = 1 / 30  # s between frames while something moves; the panel takes ~36 ms a full frame
TICK_INTERVAL = 0.1  # s between frames while a clock or spinner shows
IDLE_INTERVAL = 0.5  # s between frames otherwise
SLIDE_TIME = 0.18  # s the menu or a value wheel takes to follow a turn
REVEAL_TIME = 0.22  # s the menu takes to open
FOCUS_ZOOMS = (2, 4, 8, 16)
# The Pi's own LED, yellow; the power board's blue one stays on until the switch is off.
POWER_OFF_LINES = ("Powering off", "Switch off once the", "yellow LED stays off")


class _View(enum.Enum):
    VIEWFINDER = enum.auto()
    MENU = enum.auto()  # turning moves between the open menu's items
    EDIT = enum.auto()  # turning changes the selected item
    FOCUS = enum.auto()  # magnified preview; turning changes the magnification
    PLAYBACK = enum.auto()  # photos and videos taken
    DELETE = enum.auto()  # asks whether to delete the file playback shows
    SYNC = enum.auto()  # checks whether Sync can upload, asks whether to, and shows the upload and its result
    WIFI = enum.auto()  # networks to join or forget, and typing a new one's passphrase


class _Menu(enum.Enum):
    MAIN = enum.auto()  # opened from the viewfinder
    SETTINGS = enum.auto()  # opened from the main menu's Settings


@dataclasses.dataclass(frozen=True)
class _Choice:
    """A menu item that edits a setting."""

    title: str
    icon: str
    setting: str
    label: Callable[[Any], str]


@dataclasses.dataclass(frozen=True)
class _Action:
    """A menu item that does something when selected."""

    title: str
    icon: str


def _iso_label(iso: int) -> str:
    return "Auto" if iso == AUTO else str(iso)


def _shutter_label(shutter_us: int) -> str:
    if shutter_us == AUTO:
        return "Auto"
    if shutter_us < 1000000:
        return "1/%d" % round(1000000 / shutter_us)
    return "%ds" % (shutter_us // 1000000)


def _contrast_label(contrast: int) -> str:
    return "%+d" % contrast if contrast else "0"


def _ir_balance_label(ir_balance: bool) -> str:
    return "Auto" if ir_balance else "Off"


def _interval_label(seconds: float) -> str:
    return "%gs" % seconds if seconds < 60 else "%dm" % (seconds // 60)


_FORMAT_LABELS = {"jpeg": "JPG", "png": "PNG"}
_ISO = _Choice("ISO", "iso", "iso", _iso_label)
_SHUTTER = _Choice("Shutter", "shutter", "shutter_us", _shutter_label)
_CONTRAST = _Choice("Contrast", "contrast", "contrast", _contrast_label)
_MODE = _Choice("Mode", "camera", "mode", str.capitalize)
_SIZE = _Choice("Photo size", "size", "photo_size", str)
_FORMAT = _Choice("Format", "format", "image_format", _FORMAT_LABELS.__getitem__)
_IR_BALANCE = _Choice("IR balance", "balance", "ir_balance", _ir_balance_label)
_INTERVAL = _Choice("Interval", "timelapse", "timelapse_interval", _interval_label)
_FOCUS = _Action("Focus", "focus")
_PLAYBACK = _Action("Playback", "play")
_SETTINGS = _Action("Settings", "settings")
_SYNC = _Action("Sync", "sync")
_WIFI = _Action("Wi-Fi", "wifi")
_POWER_OFF = _Action("Power off", "power")
_EXIT = _Action("Exit", "exit")
_DELETE_ALL = _Action("Delete all", "trash")
_BACK = _Action("Back", "exit")  # to the main menu
_CONFIRMED_ACTIONS = (_POWER_OFF, _DELETE_ALL)  # edited on a No/Yes wheel; pressing at Yes acts
_PREVIEWED_ITEMS = (_ISO, _SHUTTER, _CONTRAST)  # edited beside the preview and its histogram, to see their effect
_MenuItem = Union[_Choice, _Action]
# What Sync says when it can't upload: the problem, then what to do about it.
_SYNC_PROBLEMS = {
    Problem.NOT_SET_UP: ("Not set up", "Set up Google Photos: README"),
    Problem.SETUP_INVALID: ("Setup invalid", "Check the setup: README"),
    Problem.NO_WIFI: ("No Wi-Fi", "Join a network in Wi-Fi"),
    Problem.OFFLINE: ("Can't reach Google", "Check the internet"),
    Problem.ACCESS_EXPIRED: ("Access expired", "Authorize again: README"),
    Problem.REFUSED: ("Google refused", "Try later; see logs/ui.log"),
    Problem.ERROR: ("Sync failed", "See logs/ui.log"),
}


class Ui:
    """Runs the screen and the knob until a QUIT event.

    In the viewfinder the button works the shutter: the capture service takes a photo on the press,
    or starts or stops recording a video or timelapse on the release, unless the side port has a plug in. Holding the
    button, turning the knob and letting go opens the menu instead, discarding any photo that press took.
    Holding goes back a step: from editing a setting to its menu, from the settings to the main menu, and
    from the main menu or Focus to the viewfinder. Playback, from the menu, browses the photos and videos
    taken; holding there goes back a step too, and holding, turning and letting go asks whether to
    delete the file shown. Sync, from the menu, uploads to Google Photos what it hasn't before; while it
    uploads, the knob does nothing. Wi-Fi, from the menu, joins and forgets networks, as WifiMenu describes.

    Input redraws the screen at once. Settings show their new value as soon as they are chosen,
    before the capture service confirms it.
    """

    def __init__(self, screen: Screen, capture: CaptureConnection, sync: Sync, wifi: Wifi) -> None:
        self._screen = screen
        self._capture = capture
        self._sync = sync
        self._wifi_menu = WifiMenu(wifi)
        self._sync_continue = False  # Continue, not Back, is chosen on Sync's wheel
        self._status: Optional[CaptureStatus] = None  # None until the capture service reports
        self._requested: Optional[Settings] = None  # sent to the capture service but not yet confirmed
        self._frame: Optional[numpy.ndarray] = None
        self._view = _View.VIEWFINDER
        self._menu = _Menu.MAIN  # the one the menu view shows
        # Targets: each menu's selected item's index, unwrapped; kept while it is not shown.
        self._menu_scrolls = {menu: Tween(0, SLIDE_TIME) for menu in _Menu}
        self._menu_reveal = Tween(0, REVEAL_TIME)
        self._wheel = Tween(0, SLIDE_TIME)  # target: the index of the edited item's value
        self._zoom_index = 1
        self._playback = Playback(MEDIA_DIR)
        self._confirmed = False  # Yes is chosen on the wheel of one of _CONFIRMED_ACTIONS
        self._delete_chosen = False
        self._powering_off = False
        self._power_off_failures = 0  # the capture service's count when power off was last chosen
        self._press_time: Optional[float] = None  # when the button went down; None once released
        self._press_turns = 0  # detents turned while the button is down
        self._press_shutter = False  # the current press worked the shutter
        self._last_input = 0.0
        self._capture_time = float("-inf")  # when the newest file appeared
        self._needs_render = True
        self._last_render = 0.0
        self._running = True

    def run(self, events: "queue.SimpleQueue[Event]") -> None:
        try:
            while self._running:
                self._handle_events(events)
                if self._timed_out(time.monotonic()):
                    self._close_menu("timed out")
                self._render_when_due()
        finally:
            self._playback.shutdown()
        if not self._powering_off:
            self._screen.show_message(["Camera stopped"], icon="power")

    def _handle_events(self, events: "queue.SimpleQueue[Event]") -> None:
        """Waits for an event until the next frame is due, then handles every pending one."""
        now = time.monotonic()
        wait = 0.0 if self._needs_render else max(0.0, self._last_render + self._frame_interval(now) - now)
        try:
            event = events.get(timeout=wait)
        except queue.Empty:
            return
        while True:
            self._handle(event)
            try:
                event = events.get_nowait()
            except queue.Empty:
                return

    def _handle(self, event: Event) -> None:
        if event.kind is EventKind.PREVIEW:
            self._frame = event.value
            self._needs_render = self._needs_render or self._shows_preview()
            return
        self._needs_render = True
        if event.kind is EventKind.STATUS:
            self._on_status(event.value)
        elif event.kind is EventKind.DISCONNECTED:
            logger.warning("Capture service disconnected")
            self._status = None
            self._requested = None
            self._frame = None
            self._close_menu("capture service disconnected")
        elif event.kind is EventKind.QUIT:
            self._running = False
        elif self._status is None:
            return  # without the capture service the knob has nothing to control
        elif self._uploading():
            return  # uploading takes most of the CPU, so the knob starts nothing else until it ends
        elif event.kind is EventKind.BUTTON:
            self._on_button(event.value)
        elif event.kind is EventKind.TURN:
            self._on_turn(event.value)

    def _on_status(self, status: CaptureStatus) -> None:
        if self._status is None:
            logger.info("Capture service connected")
            # A user interface that stopped in playback left the preview stopped, or in Focus, magnified.
            self._capture.send(Command.START_PREVIEW)
            self._capture.send(Command.ZOOM, 1)
        elif status.last_capture and status.last_capture != self._status.last_capture:
            self._capture_time = time.monotonic()
            if self._view in (_View.PLAYBACK, _View.DELETE):
                self._close_menu("side port capture")  # show it happening
        if self._powering_off and status.power_off_failures > self._power_off_failures:
            self._powering_off = False
            self._close_menu("power off failed")  # where the capture service's notice shows
        self._status = status
        if status.settings == self._requested:
            self._requested = None

    def _on_button(self, pressed: bool) -> None:
        now = time.monotonic()
        self._last_input = now
        if pressed:
            self._press_time = now
            self._press_turns = 0
            # Photos are taken on the press, as soon as possible. Recording waits for the release,
            # so a press that goes on to open the menu never starts one.
            self._press_shutter = self._view is _View.VIEWFINDER and self._settings().mode == PHOTO
            if self._press_shutter:
                self._capture.send(Command.SHUTTER_BUTTON)
            return
        press_time, self._press_time = self._press_time, None
        if press_time is None:
            return  # its press was ignored, or outlived the menu it was made in
        if self._view is _View.VIEWFINDER:
            self._release_in_viewfinder(now)
        elif self._press_turns:
            # Turned while held: Wi-Fi acted on it as it turned, and in playback a shorter turn is a delete given up on.
            if (self._view is _View.PLAYBACK and self._press_turns >= GESTURE_DETENTS
                    and self._playback.selected() is not None):
                self._open_delete()
        elif now - press_time < HOLD_TO_GO_BACK:
            self._select(now)
        elif self._view is _View.DELETE:
            logger.info("Kept %s", os.path.basename(self._playback.selected()))
            self._view = _View.PLAYBACK
        elif self._view is _View.PLAYBACK:
            if not self._playback.back():
                self._close_menu("held")
        elif self._view is _View.EDIT:
            self._view = _View.MENU
        elif self._view is _View.SYNC:
            self._close_to_menu()
        elif self._view is _View.WIFI:
            if not self._wifi_menu.back():
                self._close_to_menu()
        elif self._view is _View.MENU and self._menu is _Menu.SETTINGS:
            self._open_menu(_Menu.MAIN, now)
        else:
            self._close_menu("held")

    def _release_in_viewfinder(self, now: float) -> None:
        if self._press_turns >= GESTURE_DETENTS:
            if self._press_shutter:
                self._capture.send(Command.UNDO_BUTTON)
            self._open_menu(_Menu.MAIN, now)
        elif self._press_turns == 0 and self._settings().mode != PHOTO:
            # A shorter turn is a menu gesture given up on, not a shutter press.
            self._capture.send(Command.SHUTTER_BUTTON)

    def _on_turn(self, detents: int) -> None:
        now = time.monotonic()
        self._last_input = now
        if self._view is _View.VIEWFINDER:
            if self._press_time is not None:
                self._press_turns += abs(detents)  # the menu opens on the release
        elif self._view is _View.PLAYBACK and self._press_time is not None:
            self._press_turns += abs(detents)  # deleting is asked on the release
        elif self._view is _View.DELETE:
            self._delete_chosen = detents > 0
        elif self._view is _View.MENU:
            scroll = self._menu_scroll()
            scroll.set(scroll.target + detents, now)
        elif self._view is _View.EDIT:
            self._edit(detents)
        elif self._view is _View.PLAYBACK:
            self._playback.turn(detents, now)
        elif self._view is _View.SYNC:
            self._sync_continue = detents > 0
        elif self._view is _View.WIFI:
            if self._press_time is None:
                self._wifi_menu.turn(detents, now)
            else:
                self._press_turns += abs(detents)  # so that the release neither presses nor goes back
                self._wifi_menu.turn_held(detents, now)
        else:
            zoom_index = max(0, min(len(FOCUS_ZOOMS) - 1, self._zoom_index + detents))
            if zoom_index != self._zoom_index:
                self._zoom_index = zoom_index
                self._capture.send(Command.ZOOM, FOCUS_ZOOMS[zoom_index])
                logger.info("Focus %dx", FOCUS_ZOOMS[zoom_index])

    def _open_menu(self, menu: _Menu, now: float) -> None:
        """Slides menu into view with the item last selected in it selected."""
        logger.info("%s menu opened", menu.name.capitalize())
        self._view = _View.MENU
        self._menu = menu
        self._menu_scroll().jump(self._selected_index())
        self._menu_reveal.jump(0)
        self._menu_reveal.set(1, now)

    def _select(self, now: float) -> None:
        """Acts on a short press in the menu."""
        item = self._selected_item()
        if self._view is _View.PLAYBACK:
            if not self._playback.press(now, recording=self._status.recording_since is not None):
                self._close_menu("no files")
        elif self._view is _View.DELETE:
            path = self._playback.selected()
            logger.info("%s %s", "Deleting" if self._delete_chosen else "Kept", os.path.basename(path))
            if self._delete_chosen:
                self._capture.send(Command.DELETE_FILE, path)
                self._playback.remove_selected()
            self._view = _View.PLAYBACK
        elif self._view is _View.FOCUS:
            logger.info("Focus closed")
            self._capture.send(Command.ZOOM, 1)
            self._view = _View.MENU
        elif self._view is _View.SYNC:
            status = self._sync.status()
            if status.phase is SyncPhase.READY and status.files and self._sync_continue:
                logger.info("Sync started, %d files", status.files)
                self._sync.start()
            else:
                self._close_to_menu()
        elif self._view is _View.WIFI:
            self._wifi_menu.press()
        elif self._view is _View.EDIT:
            if item is _POWER_OFF and self._confirmed:
                logger.info("Power off chosen")
                self._capture.send(Command.POWER_OFF)
                self._powering_off = True
                self._power_off_failures = self._status.power_off_failures
                return
            if item is _DELETE_ALL and self._confirmed:
                logger.info("Delete all chosen")
                self._capture.send(Command.DELETE_ALL)
            self._view = _View.MENU
        elif item is _FOCUS:
            logger.info("Focus %dx", FOCUS_ZOOMS[self._zoom_index])
            self._capture.send(Command.ZOOM, FOCUS_ZOOMS[self._zoom_index])
            self._view = _View.FOCUS
        elif item is _PLAYBACK:
            self._capture.send(Command.STOP_PREVIEW)  # frees the CPU for decoding video
            self._playback.open()
            self._view = _View.PLAYBACK
        elif item is _SETTINGS:
            self._open_menu(_Menu.SETTINGS, now)
        elif item is _SYNC:
            logger.info("Sync opened")
            self._capture.send(Command.STOP_PREVIEW)  # Sync shows none, and uploading needs the CPU it takes
            self._sync.check()
            self._sync_continue = False
            self._wheel.jump(0)
            self._view = _View.SYNC
        elif item is _WIFI:
            self._capture.send(Command.STOP_PREVIEW)  # Wi-Fi shows none
            self._wifi_menu.open()
            self._view = _View.WIFI
        elif item is _BACK:
            self._open_menu(_Menu.MAIN, now)
        elif item is _EXIT:
            self._close_menu("Exit")
        else:
            logger.info("Editing %s", item.title)
            self._confirmed = False
            self._view = _View.EDIT
            self._wheel.jump(self._wheel_values(item)[1])

    def _edit(self, detents: int) -> None:
        item = self._selected_item()
        if item in _CONFIRMED_ACTIONS:
            self._confirmed = detents > 0
            return
        settings = self._settings()
        changed = settings.stepped(item.setting, detents)
        if changed == settings:
            return
        self._requested = changed
        self._capture.send(Command.APPLY_SETTINGS, changed)
        # A new mode adds or removes items, so put the selection back on this one.
        self._menu_scroll().jump(self._menu_items().index(item))

    def _open_delete(self) -> None:
        logger.info("Asked to delete %s", os.path.basename(self._playback.selected()))
        self._playback.pause()
        self._delete_chosen = False
        self._wheel.jump(0)
        self._view = _View.DELETE

    def _close_menu(self, reason: str) -> None:
        """Goes back to the viewfinder; reason says why, for the log."""
        if self._view is not _View.VIEWFINDER:
            logger.info("Back to the viewfinder from %s: %s", self._view.name.lower(), reason)
        if self._view is _View.FOCUS:
            self._capture.send(Command.ZOOM, 1)
        elif self._view in (_View.PLAYBACK, _View.DELETE):
            self._playback.close()
            self._capture.send(Command.START_PREVIEW)
        elif self._view in (_View.SYNC, _View.WIFI):
            self._capture.send(Command.START_PREVIEW)
        self._view = _View.VIEWFINDER
        self._press_time = None  # a press held through a timeout must not work the shutter on release

    def _close_to_menu(self) -> None:
        """Goes back from Sync or Wi-Fi to the main menu."""
        logger.info("Back to the main menu from %s", self._view.name.lower())
        self._capture.send(Command.START_PREVIEW)
        self._view = _View.MENU

    def _uploading(self) -> bool:
        return self._view is _View.SYNC and self._sync.status().phase is SyncPhase.UPLOADING

    def _settings(self) -> Settings:
        """The settings to show: the latest chosen, or else the capture service's."""
        return self._requested or self._status.settings

    def _menu_items(self) -> List[_MenuItem]:
        """The open menu's items."""
        if self._menu is _Menu.MAIN:
            return [_FOCUS, _PLAYBACK, _SETTINGS, _SYNC, _WIFI, _POWER_OFF, _EXIT]
        items: List[_MenuItem] = [_MODE, _ISO, _SHUTTER, _CONTRAST]
        mode = self._settings().mode
        if mode == PHOTO:
            items += [_FORMAT, _SIZE]
        elif mode == TIMELAPSE:
            items.append(_INTERVAL)
        return items + [_IR_BALANCE, _DELETE_ALL, _BACK]

    def _menu_scroll(self) -> Tween:
        return self._menu_scrolls[self._menu]

    def _selected_index(self) -> int:
        return round(self._menu_scroll().target) % len(self._menu_items())

    def _selected_item(self) -> _MenuItem:
        return self._menu_items()[self._selected_index()]

    def _wheel_values(self, item: _MenuItem) -> Tuple[List[str], int]:
        """Returns the labels of item's choices and the index of the current one."""
        if item in _CONFIRMED_ACTIONS:
            return ["No", "Yes"], int(self._confirmed)
        settings = self._settings()
        choices = settings.choices(item.setting)
        return [item.label(choice) for choice in choices], choices.index(getattr(settings, item.setting))

    def _shows_preview(self) -> bool:
        if self._view is _View.EDIT:
            return self._selected_item() in _PREVIEWED_ITEMS
        return self._view in (_View.VIEWFINDER, _View.FOCUS)

    def _frame_interval(self, now: float) -> float:
        """How soon the screen next changes when nothing happens."""
        playback = self._view is _View.PLAYBACK
        wifi = self._view is _View.WIFI
        moving = (self._menu_scroll().moving(now) or self._menu_reveal.moving(now) or self._wheel.moving(now)
                  or now - self._capture_time < TOAST_TIME or (playback and self._playback.moving(now))
                  or (wifi and self._wifi_menu.moving(now)))
        holding = self._press_time is not None and self._view is not _View.VIEWFINDER
        if moving or holding:
            return ANIMATION_INTERVAL
        status = self._status
        checking = ((self._view is _View.SYNC and self._sync.status().phase in (SyncPhase.IDLE, SyncPhase.CHECKING))
                    or (wifi and self._wifi_menu.waiting))
        if (status is None or status.recording_since is not None or status.exposing_since is not None
                or (playback and self._playback.loading()) or checking):
            return TICK_INTERVAL
        return IDLE_INTERVAL

    def _timed_out(self, now: float) -> bool:
        """Whether the menu has gone unused long enough to close, so the knob works the shutter again."""
        if self._view is _View.VIEWFINDER:
            return False
        if self._view is _View.PLAYBACK:
            if self._playback.playing:
                return False
            return now - max(self._last_input, self._playback.finished_at) > MENU_TIMEOUT
        if self._view is _View.SYNC and self._sync.status().phase in (SyncPhase.UPLOADING, SyncPhase.FINISHED):
            return False  # an upload can't be left, and its result waits to be seen
        if self._view is _View.WIFI and self._wifi_menu.waiting:
            return False  # connecting can't be left, and scanning ends soon
        if self._view is _View.FOCUS:
            timeout = FOCUS_TIMEOUT
        elif self._view is _View.WIFI and self._wifi_menu.typing:
            timeout = TYPING_TIMEOUT
        else:
            timeout = MENU_TIMEOUT
        return now - self._last_input > timeout

    def _render_when_due(self) -> None:
        now = time.monotonic()
        if not self._needs_render and now - self._last_render < self._frame_interval(now):
            return
        if self._powering_off:
            self._screen.show_message(POWER_OFF_LINES, RED, icon="power")
        elif self._status is None:
            self._screen.show_message(["Waiting for camera"], spinner_step=icons.spinner_step(now))
        elif self._view is _View.VIEWFINDER:
            self._screen.show_viewfinder(self._viewfinder_view(now))
        elif self._view is _View.MENU:
            entries = self._menu_entries()
            self._screen.show_menu(entries, self._menu_scroll().value(now), self._menu_reveal.value(now), self._hold(now))
        elif self._view is _View.EDIT:
            self._screen.show_editor(self._editor_view(now))
        elif self._view is _View.PLAYBACK:
            view = self._playback.view(now, recording=self._status.recording_since is not None)
            self._screen.show_playback(dataclasses.replace(
                view, hold=self._hold(now), gesture=self._gesture(), spinner_step=icons.spinner_step(now)))
        elif self._view is _View.DELETE:
            self._screen.show_editor(self._delete_view(now))
        elif self._view is _View.SYNC:
            self._show_sync(now)
        elif self._view is _View.WIFI:
            self._wifi_menu.show(self._screen, now, self._hold(now))
        else:
            zoom = FOCUS_ZOOMS[self._zoom_index]
            self._screen.show_focus(self._frame, "%dx" % zoom, self._zoom_index, len(FOCUS_ZOOMS), self._hold(now))
        self._last_render = now
        self._needs_render = False

    def _viewfinder_view(self, now: float) -> ViewfinderView:
        status = self._status
        settings = self._settings()
        icon, headline, detail = _mode_summary(settings)
        return ViewfinderView(
            frame=self._frame,
            icon=icon,
            headline=headline,
            detail=detail,
            # The preview shows the whole 4:3 view, of which timelapse frames keep the middle.
            saved_aspect=TIMELAPSE_SIZE[0] / TIMELAPSE_SIZE[1] if settings.mode == TIMELAPSE else None,
            iso=None if settings.iso == AUTO else str(settings.iso),
            shutter=None if settings.shutter_us == AUTO else _shutter_label(settings.shutter_us),
            ir_balance=settings.ir_balance,
            external_trigger=status.port_connected,
            free=_size_label(status.free_bytes),
            write_failed=status.write_failed,
            recording=None if status.recording_since is None else now - status.recording_since,
            frames=status.timelapse_frames,
            exposing=None if status.exposing_since is None else now - status.exposing_since,
            notice=status.notice if now < status.notice_until else "",
            last_capture=status.last_capture,
            since_capture=now - self._capture_time,
            gesture=self._gesture(),
        )

    def _menu_entries(self) -> Sequence[MenuEntry]:
        settings = self._settings()
        return [
            MenuEntry(item.title, item.icon, item.label(getattr(settings, item.setting)))
            if isinstance(item, _Choice) else MenuEntry(item.title, item.icon, "")
            for item in self._menu_items()
        ]

    def _editor_view(self, now: float) -> EditorView:
        item = self._selected_item()
        values, index = self._wheel_values(item)
        self._wheel.set(index, now)  # follows the shown value, whether chosen here or confirmed later
        danger = item in _CONFIRMED_ACTIONS and self._confirmed
        preview = item in _PREVIEWED_ITEMS
        return EditorView(
            title=item.title,
            icon=item.icon,
            values=values,
            position=self._wheel.value(now),
            accent=RED if danger else ACCENT,
            preview=preview,
            frame=self._frame if preview else None,
            hold=self._hold(now),
        )

    def _delete_view(self, now: float) -> EditorView:
        self._wheel.set(int(self._delete_chosen), now)
        return EditorView(
            title="Delete %s?" % media_name(self._playback.selected()),
            icon="trash",
            values=["No", "Yes"],
            position=self._wheel.value(now),
            accent=RED if self._delete_chosen else ACCENT,
            preview=False,
            frame=None,
            hold=self._hold(now),
        )

    def _show_sync(self, now: float) -> None:
        status = self._sync.status()
        if status.phase in (SyncPhase.IDLE, SyncPhase.CHECKING):
            self._screen.show_message(["Sync", "Checking Wi-Fi and Google"], spinner_step=icons.spinner_step(now))
        elif status.phase is SyncPhase.NOT_READY:
            self._screen.show_message(_SYNC_PROBLEMS[status.problem], RED, icon="sync")
        elif status.phase is SyncPhase.READY and not status.files:
            self._screen.show_message(["All synced", "Nothing new to upload"], GREEN, icon="sync")
        elif status.phase is SyncPhase.READY:
            self._wheel.set(int(self._sync_continue), now)
            self._screen.show_editor(EditorView(
                title="%s to sync" % _files_label(status.files),
                icon="sync",
                values=["Back", "Continue"],
                position=self._wheel.value(now),
                accent=ACCENT,
                preview=False,
                frame=None,
                hold=self._hold(now),
            ))
        elif status.phase is SyncPhase.UPLOADING:
            done = "%d of %s" % (status.uploaded + status.rejected, _files_label(status.files))
            self._screen.show_message(["Syncing", done], icon="sync", progress=status.progress)
        else:
            lines, colour = _sync_result(status)
            self._screen.show_message(lines, colour, icon="sync")

    def _hold(self, now: float) -> float:
        """Progress of the current press towards HOLD_TO_GO_BACK, from 0 to 1; turning while held stops it."""
        if self._press_time is None or self._press_turns:
            return 0.0
        return min(1.0, (now - self._press_time) / HOLD_TO_GO_BACK)

    def _gesture(self) -> float:
        """Progress of the current press's turn towards GESTURE_DETENTS, from 0 to 1."""
        if self._press_time is None:
            return 0.0
        return min(1.0, self._press_turns / GESTURE_DETENTS)


def _mode_summary(settings: Settings) -> Tuple[str, str, str]:
    """Returns what the viewfinder says of the mode: its icon, a headline and a detail."""
    if settings.mode == VIDEO:
        return "video", "1080p", "%d fps" % VIDEO_FPS
    if settings.mode == TIMELAPSE:
        return "timelapse", _interval_label(settings.timelapse_interval), "%dp" % TIMELAPSE_SIZE[1]
    return "camera", settings.photo_size, _FORMAT_LABELS[settings.image_format]


def _sync_result(status: SyncStatus) -> Tuple[List[str], Colour]:
    """Returns what the screen says when an upload ends, and the colour of its first line."""
    uploaded = "%d of %s uploaded" % (status.uploaded, _files_label(status.files))
    if status.problem is not None:
        return [*_SYNC_PROBLEMS[status.problem], uploaded], RED
    if status.rejected:
        return ["%d rejected by Google" % status.rejected, uploaded, "See logs/ui.log"], RED
    return ["Synced", uploaded], GREEN


def _files_label(count: int) -> str:
    return "1 file" if count == 1 else "%d files" % count


def _size_label(size_bytes: int) -> str:
    if size_bytes >= 10 ** 9:
        return "%dG" % (size_bytes // 10 ** 9)
    return "%dM" % (size_bytes // 10 ** 6)
