import dataclasses
import importlib.util
import queue
import threading
import time
import unittest
from typing import Any, List, Sequence, Tuple
from unittest import mock

from infrared_camera.events import Event, EventKind
from infrared_camera.google_photos import Problem
from infrared_camera.link import CaptureStatus, Command
from infrared_camera.settings import TIMELAPSE, Settings
from infrared_camera.sync import SyncPhase, SyncStatus
from infrared_camera.wifi import Network, WifiPhase, WifiStatus

if importlib.util.find_spec("RPi") is None:
    raise unittest.SkipTest("needs RPi.GPIO, which only the Pi has")
from infrared_camera import ui  # noqa: E402  (imports RPi.GPIO)
from infrared_camera.ui import GESTURE_DETENTS, Ui  # noqa: E402

STATUS = CaptureStatus(
    settings=Settings(), port_connected=False, recording_since=None, timelapse_frames=None, exposing_since=None,
    last_capture="",
    notice="", notice_until=0.0, free_bytes=10 ** 9, write_failed=False, power_off_failures=0,
)
TIMELAPSE_STATUS = dataclasses.replace(STATUS, settings=Settings(mode=TIMELAPSE))
HOLD = 0.1  # s, patched in as ui.HOLD_TO_GO_BACK
SETTLE = 0.3  # s past a hold or timeout before the user interface is checked
# Turns from the main menu's first item, Focus, to two of its items; and from the settings' first item, Mode, to two of its.
TO_SETTINGS = 2
TO_SYNC = 3
TO_WIFI = 4
TO_CONTRAST = 3
TO_INTERVAL = 4  # in timelapse mode, where it follows Contrast
TO_DELETE_ALL = -2  # back past Back, the last item
HOTSPOT = Network("Hotspot", -50, secured=True, saved=False)
HOME = Network("Home", -60, secured=True, saved=True)
TO_HOME = 1  # in the Wi-Fi list, from Hotspot
TO_FORGET = 2  # in a saved network's options, from Back past Connect


def press() -> List[Event]:
    return [Event(EventKind.BUTTON, True), Event(EventKind.BUTTON, False)]


def turn(detents: int) -> Event:
    return Event(EventKind.TURN, detents)


def held_turn(detents: int) -> List[Event]:
    return [Event(EventKind.BUTTON, True), turn(detents), Event(EventKind.BUTTON, False)]


# Types TYPED_PASSPHRASE on a new passphrase, which starts on "a" in abc, and leaves ABC chosen.
TYPED_PASSPHRASE = "abz09AAA"
TYPING_IT = [*press(), turn(1), *press(), turn(-2), *press(), *held_turn(2), *press(), turn(-1), *press(),
             *held_turn(-1), *press(), *press(), *press()]
TO_FINISHING = -2  # held, from ABC back past abc to OK


def open_menu() -> List[Event]:
    """The hold, turn and release that opens the main menu from the viewfinder."""
    return [Event(EventKind.BUTTON, True), turn(GESTURE_DETENTS), Event(EventKind.BUTTON, False)]


def queued(events: Sequence[Event]) -> "queue.SimpleQueue[Event]":
    result: "queue.SimpleQueue[Event]" = queue.SimpleQueue()
    for event in events:
        result.put(event)
    return result


class FakeScreen:
    """Stands in for the screen, keeping what it last showed before the camera stopped: the kind of view
    and, for a menu or editor, the item at its centre, or for a message its first line."""

    def __init__(self) -> None:
        self.showing: Tuple[str, ...] = ()

    def show_viewfinder(self, view: Any) -> None:
        self.showing = ("viewfinder",)

    def show_menu(self, entries: Sequence[Any], position: float, reveal: float, hold: float) -> None:
        self.showing = ("menu", entries[round(position) % len(entries)].title)

    def show_editor(self, view: Any) -> None:
        self.showing = ("editor", view.title)

    def show_focus(self, *args: Any) -> None:
        self.showing = ("focus",)

    def show_playback(self, view: Any) -> None:
        self.showing = ("playback",)

    def show_message(self, lines: Sequence[str], colour: Any = None, icon: str = "", **kwargs: Any) -> None:
        if icon != "power":  # the camera stopping, as every run ends
            self.showing = ("message", lines[0])

    def show_networks(self, view: Any) -> None:
        self.showing = ("networks", view.rows[round(view.position)].name)

    def show_text_entry(self, view: Any) -> None:
        self.showing = ("text entry", view.text)


class FakeCapture:
    """Stands in for the link to the capture service, logging the commands sent."""

    def __init__(self) -> None:
        self.sent: List[Tuple[Command, Any]] = []

    def send(self, command: Command, argument: Any = None) -> None:
        self.sent.append((command, argument))


class FakeSync:
    """Stands in for Sync, reporting the status a test gives it and noting whether uploading was started."""

    def __init__(self) -> None:
        self.reported = SyncStatus(SyncPhase.READY, problem=None, files=3, uploaded=0, rejected=0, progress=0.0)
        self.started = False

    def check(self) -> None:
        pass

    def start(self) -> None:
        self.started = True

    def status(self) -> SyncStatus:
        return self.reported


class FakeWifi:
    """Stands in for Wifi with HOTSPOT and HOME in range, noting what it was asked to do; connecting fails."""

    def __init__(self) -> None:
        self.reported = WifiStatus(WifiPhase.IDLE, connected="", address="", networks=(HOTSPOT, HOME))
        self.asked: List[Tuple[str, ...]] = []

    def scan(self) -> None:
        pass

    def connect(self, network: Network, passphrase: str = "") -> None:
        self.asked.append(("connect", network.ssid, passphrase))
        self.reported = dataclasses.replace(self.reported, phase=WifiPhase.FAILED)

    def forget(self, network: Network) -> None:
        self.asked.append(("forget", network.ssid))

    def status(self) -> WifiStatus:
        return self.reported


class UiTest(unittest.TestCase):
    def setUp(self) -> None:
        self.screen = FakeScreen()
        self.capture = FakeCapture()
        self.sync = FakeSync()
        self.wifi = FakeWifi()
        hold_patch = mock.patch.object(ui, "HOLD_TO_GO_BACK", HOLD)
        hold_patch.start()
        self.addCleanup(hold_patch.stop)

    def run_ui(self, events: Sequence[Event]) -> None:
        """Runs a user interface through events after the capture service's status, then quits."""
        Ui(self.screen, self.capture, self.sync, self.wifi).run(
            queued([Event(EventKind.STATUS, STATUS), *events, Event(EventKind.QUIT)]))

    def run_ui_settled(self, events: Sequence[Event]) -> None:
        """Runs a user interface through events, then quits once SETTLE has let it finish moving."""
        pending = queued([Event(EventKind.STATUS, STATUS), *events])
        running = threading.Thread(target=Ui(self.screen, self.capture, self.sync, self.wifi).run, args=(pending,))
        running.start()
        time.sleep(SETTLE)
        pending.put(Event(EventKind.QUIT))
        running.join()

    def run_ui_holding(self, events: Sequence[Event]) -> None:
        """Runs a user interface through events, then holds the button down for HOLD and lets go."""
        held = queued([Event(EventKind.STATUS, STATUS), *events, Event(EventKind.BUTTON, True)])
        running = threading.Thread(target=Ui(self.screen, self.capture, self.sync, self.wifi).run, args=(held,))
        running.start()
        time.sleep(HOLD + SETTLE)
        held.put(Event(EventKind.BUTTON, False))
        held.put(Event(EventKind.QUIT))
        running.join()

    def test_applies_the_contrast_turned_to_when_editing_contrast(self) -> None:
        self.run_ui([*open_menu(), turn(TO_SETTINGS), *press(), turn(TO_CONTRAST), *press(), turn(2)])

        self.assertEqual(self.capture.sent[-1], (Command.APPLY_SETTINGS, Settings(contrast=20)))

    def test_deletes_all_photos_and_videos_when_yes_is_pressed_on_delete_all(self) -> None:
        self.run_ui([*open_menu(), turn(TO_SETTINGS), *press(), turn(TO_DELETE_ALL), *press(), turn(1), *press()])

        self.assertEqual(self.capture.sent[-1], (Command.DELETE_ALL, None))

    def test_deletes_nothing_when_no_is_pressed_on_delete_all(self) -> None:
        self.run_ui([*open_menu(), turn(TO_SETTINGS), *press(), turn(TO_DELETE_ALL), *press(), *press()])

        self.assertNotIn((Command.DELETE_ALL, None), self.capture.sent)

    def test_goes_back_to_the_main_menu_when_holding_in_the_settings(self) -> None:
        self.run_ui_holding([*open_menu(), turn(TO_SETTINGS), *press()])

        self.assertEqual(self.screen.showing, ("menu", "Settings"))

    def test_goes_back_to_the_settings_when_holding_while_editing_one(self) -> None:
        self.run_ui_holding([*open_menu(), turn(TO_SETTINGS), *press(), turn(TO_CONTRAST), *press()])

        self.assertEqual(self.screen.showing, ("menu", "Contrast"))

    def test_keeps_focus_open_when_left_longer_than_the_menu_timeout(self) -> None:
        with mock.patch.object(ui, "MENU_TIMEOUT", SETTLE / 3):
            self.run_ui_settled([*open_menu(), *press()])  # Focus is the first item

        self.assertEqual(self.screen.showing, ("focus",))

    def test_starts_uploading_when_continue_is_pressed_in_sync(self) -> None:
        self.run_ui([*open_menu(), turn(TO_SYNC), *press(), turn(1), *press()])

        self.assertTrue(self.sync.started)

    def test_goes_back_to_the_main_menu_when_pressed_on_a_problem_in_sync(self) -> None:
        self.sync.reported = SyncStatus(SyncPhase.NOT_READY, Problem.NO_WIFI, files=0, uploaded=0, rejected=0, progress=0.0)

        self.run_ui_settled([*open_menu(), turn(TO_SYNC), *press(), *press()])

        self.assertEqual(self.screen.showing, ("menu", "Sync"))

    def test_keeps_showing_the_upload_when_holding_while_uploading(self) -> None:
        self.sync.reported = SyncStatus(SyncPhase.UPLOADING, problem=None, files=3, uploaded=1, rejected=0, progress=0.4)

        self.run_ui_holding([*open_menu(), turn(TO_SYNC), *press()])

        self.assertEqual(self.screen.showing, ("message", "Syncing"))

    def test_works_no_shutter_on_the_press_in_timelapse_mode(self) -> None:
        self.run_ui([Event(EventKind.STATUS, TIMELAPSE_STATUS), Event(EventKind.BUTTON, True)])

        self.assertNotIn((Command.SHUTTER_BUTTON, None), self.capture.sent)

    def test_works_the_shutter_on_the_release_in_timelapse_mode(self) -> None:
        self.run_ui([Event(EventKind.STATUS, TIMELAPSE_STATUS), *press()])

        self.assertEqual(self.capture.sent[-1], (Command.SHUTTER_BUTTON, None))

    def test_offers_the_interval_in_the_settings_in_timelapse_mode(self) -> None:
        self.run_ui_settled([Event(EventKind.STATUS, TIMELAPSE_STATUS), *open_menu(), turn(TO_SETTINGS), *press(),
                             turn(TO_INTERVAL)])

        self.assertEqual(self.screen.showing, ("menu", "Interval"))

    def test_connects_with_the_passphrase_typed_when_connect_is_pressed(self) -> None:
        self.run_ui([*open_menu(), turn(TO_WIFI), *press(), *press(), *TYPING_IT, *held_turn(TO_FINISHING), *press()])

        self.assertEqual(self.wifi.asked[-1], ("connect", HOTSPOT.ssid, TYPED_PASSPHRASE))

    def test_deletes_the_last_character_typed_when_holding_while_typing(self) -> None:
        self.run_ui_holding([*open_menu(), turn(TO_WIFI), *press(), *press(), *press(), turn(1), *press()])

        self.assertEqual(self.screen.showing, ("text entry", "a"))

    def test_brings_the_passphrase_back_when_connecting_with_it_fails(self) -> None:
        self.run_ui_settled([*open_menu(), turn(TO_WIFI), *press(), *press(), *TYPING_IT, *held_turn(TO_FINISHING),
                             *press()])

        self.assertEqual(self.screen.showing, ("text entry", TYPED_PASSPHRASE))

    def test_forgets_a_saved_network_when_forget_is_pressed(self) -> None:
        self.run_ui([*open_menu(), turn(TO_WIFI), *press(), turn(TO_HOME), *press(), turn(TO_FORGET), *press()])

        self.assertEqual(self.wifi.asked[-1], ("forget", HOME.ssid))


if __name__ == "__main__":
    unittest.main()
