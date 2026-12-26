import importlib.util
import os
import queue
import subprocess
import tempfile
import threading
import unittest
from typing import Any, Callable, List

from infrared_camera.events import Event, EventKind
from infrared_camera.link import CaptureStatus, Command
from infrared_camera.settings import PHOTO, TIMELAPSE, TIMELAPSE_SIZE, VIDEO, Settings, SettingsFile
from infrared_camera.storage import MediaStore

if importlib.util.find_spec("picamera") is None:
    raise unittest.SkipTest("needs picamera, which only the Pi has")
from infrared_camera.capture import CaptureService  # noqa: E402  (imports picamera)

WAIT_TIMEOUT = 10.0  # s a held trigger or a timelapse is given to take its photos before the service is stopped anyway
GREY_FRAME = bytes([128]) * (TIMELAPSE_SIZE[0] * TIMELAPSE_SIZE[1] * 3 // 2)  # I420
SHORTEST_INTERVAL = Settings().choices("timelapse_interval")[0]


def queued(*events: Event) -> "queue.SimpleQueue[Event]":
    result: "queue.SimpleQueue[Event]" = queue.SimpleQueue()
    for event in events:
        result.put(event)
    return result


def command(command: Command, argument: Any = None) -> Event:
    return Event(EventKind.COMMAND, (command, argument))


def frames_in(video: str) -> int:
    """Returns how many frames the MP4 at video holds."""
    counted = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "stream=nb_frames", "-of", "csv=p=0", video],
        stdout=subprocess.PIPE, universal_newlines=True, check=True)
    return int(counted.stdout)


class FakeCamera:
    """Stands in for the camera: logs each call, takes each photo and timelapse frame at once, calling
    on_photo or on_frame after it, and stops every recording before its first frame."""

    def __init__(self, settings: Settings, on_photo: Callable[[], None] = lambda: None,
                 on_frame: Callable[[], None] = lambda: None) -> None:
        self.settings = settings
        self.calls: List[str] = []
        self._on_photo = on_photo
        self._on_frame = on_frame

    def apply(self, settings: Settings) -> None:
        self.calls.append("apply")
        self.settings = settings

    def capture_photo(self) -> bytes:
        self.calls.append("capture_photo")
        self._on_photo()
        return b"photo"

    def capture_frame(self) -> bytes:
        self.calls.append("capture_frame")
        self._on_frame()
        return GREY_FRAME

    def start_recording(self, path: str) -> None:
        self.calls.append("start_recording")
        with open(path, "wb") as file:
            file.write(b"stream headers")

    def stop_recording(self) -> bool:
        self.calls.append("stop_recording")
        return False


class FakeUi:
    """Stands in for the socket to the user interface, dropping the status sent to it."""

    def send_status(self, status: CaptureStatus) -> None:
        pass


class CaptureServiceTest(unittest.TestCase):
    def setUp(self) -> None:
        sandbox = tempfile.TemporaryDirectory()
        self.addCleanup(sandbox.cleanup)
        self.media_dir = os.path.join(sandbox.name, "DCIM")
        self.settings_file = SettingsFile(os.path.join(sandbox.name, "settings.json"))

    def run_service(self, camera: FakeCamera, events: "queue.SimpleQueue[Event]") -> None:
        """Runs a capture service with camera until it handles a QUIT from events, then finishes its files."""
        store = MediaStore(self.media_dir)
        CaptureService(camera, store, self.settings_file, FakeUi()).run(events)
        store.close()

    def test_discards_the_photo_when_the_button_press_that_took_it_goes_on_to_open_the_menu(self) -> None:
        camera = FakeCamera(Settings(mode=PHOTO))

        self.run_service(camera, queued(
            command(Command.SHUTTER_BUTTON), command(Command.UNDO_BUTTON), Event(EventKind.QUIT)))

        self.assertEqual(os.listdir(self.media_dir), [])

    def test_drops_a_recording_when_it_stops_before_its_first_frame(self) -> None:
        camera = FakeCamera(Settings(mode=VIDEO))

        self.run_service(camera, queued(
            command(Command.SHUTTER_BUTTON), command(Command.SHUTTER_BUTTON), Event(EventKind.QUIT)))

        self.assertEqual(os.listdir(self.media_dir), [])

    def test_stops_recording_before_applying_settings_when_switching_to_photo_mode(self) -> None:
        camera = FakeCamera(Settings(mode=VIDEO))

        self.run_service(camera, queued(
            command(Command.SHUTTER_BUTTON), command(Command.APPLY_SETTINGS, Settings(mode=PHOTO)),
            Event(EventKind.QUIT)))

        self.assertEqual(camera.calls, ["start_recording", "stop_recording", "apply"])

    def test_saves_a_video_of_each_frame_taken_when_a_timelapse_is_stopped(self) -> None:
        frames_taken = 3
        events = queued(command(Command.SHUTTER_BUTTON))

        def stop_after_frames() -> None:
            if camera.calls.count("capture_frame") == frames_taken:
                events.put(command(Command.SHUTTER_BUTTON))
                events.put(Event(EventKind.QUIT))

        camera = FakeCamera(Settings(mode=TIMELAPSE, timelapse_interval=SHORTEST_INTERVAL), on_frame=stop_after_frames)
        # Ends the run if the frames stop before frames_taken, so that the test fails rather than hangs.
        backstop = threading.Timer(WAIT_TIMEOUT, events.put, [Event(EventKind.QUIT)])

        backstop.start()
        self.run_service(camera, events)
        backstop.cancel()

        self.assertEqual(frames_in(os.path.join(self.media_dir, "AIR0001.mp4")), frames_taken)

    def test_drops_a_timelapse_when_it_stops_before_its_first_frame(self) -> None:
        camera = FakeCamera(Settings(mode=TIMELAPSE))

        self.run_service(camera, queued(
            command(Command.SHUTTER_BUTTON), command(Command.SHUTTER_BUTTON), Event(EventKind.QUIT)))

        self.assertEqual(os.listdir(self.media_dir), [])

    def test_keeps_taking_photos_while_the_side_port_trigger_is_held(self) -> None:
        photos_while_held = 3
        events = queued(Event(EventKind.PORT_CONNECTED, True), Event(EventKind.PORT_TRIGGER, True))

        def quit_after_photos() -> None:
            if camera.calls.count("capture_photo") == photos_while_held:
                events.put(Event(EventKind.QUIT))

        camera = FakeCamera(Settings(mode=PHOTO), on_photo=quit_after_photos)
        # Ends the run if the photos stop before photos_while_held, so that the test fails rather than hangs.
        backstop = threading.Timer(WAIT_TIMEOUT, events.put, [Event(EventKind.QUIT)])

        backstop.start()
        self.run_service(camera, events)
        backstop.cancel()

        self.assertEqual(len(os.listdir(self.media_dir)), photos_while_held)

    def test_deletes_every_photo_when_delete_all_is_chosen(self) -> None:
        camera = FakeCamera(Settings(mode=PHOTO))

        self.run_service(camera, queued(
            command(Command.SHUTTER_BUTTON), command(Command.SHUTTER_BUTTON), command(Command.DELETE_ALL),
            Event(EventKind.QUIT)))

        self.assertEqual(os.listdir(self.media_dir), [])


if __name__ == "__main__":
    unittest.main()
