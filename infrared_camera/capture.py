"""The capture service's logic: triggers, recordings and settings."""
from __future__ import annotations

import dataclasses
import logging
import queue
import subprocess
import time
from typing import Any, Callable, Optional

from .camera import Camera, CameraError
from .events import Event, EventKind
from .link import CaptureStatus, Command, UiConnection
from .settings import PHOTO, TIMELAPSE, Settings, SettingsFile
from .storage import MediaStore, media_name, stream_path
from .timelapse import EncoderError, TimelapseEncoder

logger = logging.getLogger(__name__)

STATUS_INTERVAL = 1.0  # s between status updates when nothing changes, for the free space
NOTICE_TIME = 3.0  # s an error stays on screen
LONG_EXPOSURE_US = 1000000  # photos with exposures from this long report exposing_since while they take
PHOTO_RETRY_TIME = 1.0  # s a held side-port trigger waits after a photo fails before trying again
_EXTENSIONS = {"jpeg": "jpg", "png": "png"}


class CaptureService:
    """Takes photos, records video and timelapses when asked, applies settings, and reports its status.

    The side port's trigger works whenever a plug is in: each closing takes a photo, holding it
    closed keeps taking photos, and in video and timelapse modes each closing starts or stops
    recording. The knob's button does the same when the side port is empty; the user interface
    reports it.
    """

    def __init__(self, camera: Camera, store: MediaStore, settings_file: SettingsFile, ui: UiConnection) -> None:
        self._camera = camera
        self._store = store
        self._settings_file = settings_file
        self._ui = ui
        self._port_connected = False
        self._port_trigger_closed = False
        self._button_capture: Optional[str] = None  # file started by the latest button press
        self._recording_path: Optional[str] = None  # of the video or timelapse under way
        self._recording_since: Optional[float] = None
        self._timelapse: Optional[TimelapseEncoder] = None  # encoding the recording under way in timelapse mode
        self._frame_due = 0.0  # time.monotonic() when the timelapse's next frame is due
        self._exposing_since: Optional[float] = None
        self._photo_failed_at = float("-inf")  # time.monotonic() when a photo last failed
        self._last_capture = ""
        self._notice = ""
        self._notice_until = 0.0
        self._power_off_failures = 0
        self._sent_status: Optional[CaptureStatus] = None
        self._sent_time = 0.0
        self._running = True

    def run(self, events: "queue.SimpleQueue[Event]") -> None:
        """Handles events until a QUIT event, then stops any recording."""
        while self._running:
            self._handle_events(events)
            if self._running and self._port_shooting():
                self._capture_photo()
            if self._running and self._timelapse is not None and time.monotonic() >= self._frame_due:
                self._capture_frame(self._timelapse)
            self._publish_status()
        if self._recording_path is not None:
            self._stop_recording()

    def _handle_events(self, events: "queue.SimpleQueue[Event]") -> None:
        """Waits for an event until a photo or timelapse frame is due, then handles every pending one."""
        timeout = 0 if self._port_shooting() else STATUS_INTERVAL
        if self._timelapse is not None:
            timeout = min(timeout, max(0.0, self._frame_due - time.monotonic()))
        try:
            event = events.get(timeout=timeout)
        except queue.Empty:
            return
        while True:
            self._handle(event)
            try:
                event = events.get_nowait()
            except queue.Empty:
                return

    def _handle(self, event: Event) -> None:
        if event.kind is EventKind.PORT_TRIGGER:
            self._port_trigger_closed = event.value
            if event.value and self._port_connected:
                logger.info("Side port trigger")
                self._trigger()
        elif event.kind is EventKind.PORT_CONNECTED:
            self._port_connected = event.value
            logger.info("Side port %s", "connected" if event.value else "empty")
        elif event.kind is EventKind.COMMAND:
            self._run_command(*event.value)
        elif event.kind is EventKind.QUIT:
            self._running = False

    def _run_command(self, command: Command, argument: Any) -> None:
        """Acts on command from the user interface; argument's type depends on it, as Command describes."""
        if command is Command.SHUTTER_BUTTON:
            logger.info("Shutter button%s", ", ignored: the side port has a plug in" if self._port_connected else "")
            self._button_capture = None if self._port_connected else self._trigger()
        elif command is Command.UNDO_BUTTON:
            self._discard_button_capture()
        elif command is Command.APPLY_SETTINGS:
            self._apply_settings(argument)
        elif command is Command.ZOOM:
            self._camera.set_zoom(argument)
        elif command is Command.STOP_PREVIEW:
            self._camera.stop_preview()
        elif command is Command.START_PREVIEW:
            self._camera.start_preview()
        elif command is Command.DELETE_FILE:
            self._store.discard(argument)
            self._forget(argument)
            logger.info("Deleted %s", argument)
        elif command is Command.DELETE_ALL:
            if self._recording_path is not None:
                self._stop_recording()
            self._store.discard_all()
            self._last_capture = ""
            logger.info("Deleted all photos and videos")
        elif command is Command.POWER_OFF:
            logger.info("Powering off")
            # systemd then stops this service, which finishes any recording and queued photos. A video
            # whose mux that cuts short is muxed at the next start.
            result = subprocess.run(["sudo", "systemctl", "poweroff"], check=False)
            if result.returncode:
                logger.error("Power off failed: systemctl exited with %d", result.returncode)
                self._power_off_failures += 1
                self._show_notice("Power err", NOTICE_TIME)

    def _port_shooting(self) -> bool:
        """Whether the side port's trigger is held for repeated photos, and the last one didn't just fail."""
        return (self._port_connected and self._port_trigger_closed and self._camera.settings.mode == PHOTO
                and time.monotonic() - self._photo_failed_at >= PHOTO_RETRY_TIME)

    def _trigger(self) -> Optional[str]:
        """Takes a photo, or starts or stops recording a video or timelapse; returns the path of a file it started."""
        mode = self._camera.settings.mode
        if mode == PHOTO:
            return self._capture_photo()
        if self._recording_path is not None:
            self._stop_recording()
            return None
        return self._start_timelapse() if mode == TIMELAPSE else self._start_recording()

    def _capture_photo(self) -> Optional[str]:
        settings = self._camera.settings
        try:
            data = self._expose(self._camera.capture_photo)
        except CameraError as error:
            logger.error("Photo failed: %s", error)
            self._show_notice("Photo err", NOTICE_TIME)
            self._photo_failed_at = time.monotonic()
            return None
        self._notice_until = 0.0
        path = self._store.new_path(_EXTENSIONS[settings.image_format])
        self._store.save(path, data)
        self._last_capture = media_name(path)
        logger.info("Photo %s", path)
        return path

    def _expose(self, capture: Callable[[], bytes]) -> bytes:
        """Returns what capture takes, reporting a long exposure while it takes it; raises what capture raises."""
        if self._camera.settings.shutter_us >= LONG_EXPOSURE_US:
            self._exposing_since = time.monotonic()
            self._publish_status()
        try:
            return capture()
        finally:
            self._exposing_since = None

    def _start_timelapse(self) -> Optional[str]:
        path = self._store.new_path("mp4")
        try:
            self._timelapse = TimelapseEncoder(stream_path(path))
        except OSError as error:
            logger.error("Timelapse failed to start: %s", error)
            self._show_notice("Video err", NOTICE_TIME)
            return None
        self._recording_path = path
        self._recording_since = self._frame_due = time.monotonic()
        self._last_capture = media_name(path)
        logger.info("Timelapse %s, a frame every %g s", path, self._camera.settings.timelapse_interval)
        return path

    def _capture_frame(self, timelapse: TimelapseEncoder) -> None:
        """Takes the timelapse's next frame and encodes it, stopping the timelapse if the encoder failed."""
        started = time.monotonic()
        # Due an interval after the last, or at once when that has passed, so a late frame never brings a burst.
        self._frame_due = max(self._frame_due + self._camera.settings.timelapse_interval, started)
        try:
            frame = self._expose(self._camera.capture_frame)
        except CameraError as error:
            logger.error("Timelapse frame failed: %s", error)
            self._show_notice("Frame err", NOTICE_TIME)
            return
        try:
            timelapse.add(frame)
        except EncoderError as error:
            logger.error("Timelapse %s stopped: %s", self._recording_path, error)
            self._show_notice("Video err", NOTICE_TIME)
            self._stop_recording()
            return
        self._notice_until = 0.0

    def _start_recording(self) -> Optional[str]:
        path = self._store.new_path("mp4")
        try:
            self._camera.start_recording(stream_path(path))
        except CameraError as error:
            logger.error("Recording failed to start: %s", error)
            self._show_notice("Video err", NOTICE_TIME)
            return None
        self._recording_path = path
        self._recording_since = time.monotonic()
        self._last_capture = media_name(path)
        logger.info("Recording %s", path)
        return path

    def _stop_recording(self) -> None:
        """Stops the video or timelapse under way and queues muxing it, or drops it if it has no frame."""
        path, self._recording_path = self._recording_path, None
        timelapse, self._timelapse = self._timelapse, None
        self._recording_since = None
        try:
            has_frames = self._camera.stop_recording() if timelapse is None else timelapse.finish()
        except (CameraError, EncoderError) as error:
            logger.error("Recording %s failed, keeping what was written: %s", path, error)
            self._show_notice("Video err", NOTICE_TIME)
            self._store.save_video(path)
            return
        if has_frames:
            self._store.save_video(path)
            logger.info("Recorded %s", path)
            return
        self._store.discard(stream_path(path))
        self._forget(path)
        logger.info("Dropped %s: stopped before its first frame", path)

    def _discard_button_capture(self) -> None:
        path, self._button_capture = self._button_capture, None
        if path is None:
            return
        if path == self._recording_path:
            self._stop_recording()
        self._store.discard(path)
        self._forget(path)
        logger.info("Discarded %s: the button press that started it opened the menu", path)

    def _forget(self, path: str) -> None:
        """Stops showing path as the last capture."""
        if self._last_capture == media_name(path):
            self._last_capture = ""

    def _apply_settings(self, settings: Settings) -> None:
        current = self._camera.settings
        if settings == current:
            return
        logger.info("Settings: %s", _changes(current, settings))
        if settings.mode != current.mode and self._recording_path is not None:
            self._stop_recording()
        self._camera.apply(settings)
        try:
            self._settings_file.save(settings)
        except OSError as error:  # such as a full card; the settings still apply until the camera restarts
            logger.error("Could not save settings: %s", error)
            self._show_notice("Save err", NOTICE_TIME)

    def _show_notice(self, text: str, duration: float) -> None:
        self._notice = text
        self._notice_until = time.monotonic() + duration

    def _publish_status(self) -> None:
        """Sends the status when it changed, or every STATUS_INTERVAL for the free space."""
        status = CaptureStatus(
            settings=self._camera.settings,
            port_connected=self._port_connected,
            recording_since=self._recording_since,
            timelapse_frames=None if self._timelapse is None else self._timelapse.frames,
            exposing_since=self._exposing_since,
            last_capture=self._last_capture,
            notice=self._notice,
            notice_until=self._notice_until,
            free_bytes=self._store.free_bytes(),
            write_failed=self._store.write_failed,
            power_off_failures=self._power_off_failures,
        )
        now = time.monotonic()
        if status == self._sent_status and now - self._sent_time < STATUS_INTERVAL:
            return
        self._ui.send_status(status)
        self._sent_status = status
        self._sent_time = now


def _changes(old: Settings, new: Settings) -> str:
    """Describes the settings that differ, such as "iso 100 -> 200"; 0 is AUTO."""
    return ", ".join(
        "%s %s -> %s" % (field.name, getattr(old, field.name), getattr(new, field.name))
        for field in dataclasses.fields(new) if getattr(old, field.name) != getattr(new, field.name))
