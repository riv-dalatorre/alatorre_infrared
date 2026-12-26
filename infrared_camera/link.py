"""The local socket between the capture service and the user interface.

The capture service listens; the user interface connects, sends Commands, and receives the latest
CaptureStatus and preview frame. Either side can restart without the other.
"""
from __future__ import annotations

import dataclasses
import enum
import logging
import os
import queue
import threading
import time
from multiprocessing.connection import Client, Connection, Listener
from typing import Any, Optional

import numpy

from .events import Event, EventKind
from .logs import LoggedThread
from .settings import Settings

logger = logging.getLogger(__name__)

SOCKET_PATH = "/tmp/infrared-camera.sock"
PREVIEW_BOX = (107, 80)  # preview frames are the largest size of the camera's aspect ratio that fits
# s between preview frames sent, for ~10 fps (the LCD takes ~35 ms to draw one). Just under 0.1 s so
# that a 10 fps stream's jitter doesn't drop every other frame.
_PREVIEW_INTERVAL = 0.09
_RECONNECT_INTERVAL = 0.5  # s


class Command(enum.Enum):
    """Requests from the user interface; COMMAND events carry (Command, argument)."""

    # The knob's button worked the shutter in the viewfinder: pressed in photo mode, released in video and
    # timelapse modes.
    SHUTTER_BUTTON = enum.auto()
    UNDO_BUTTON = enum.auto()  # that press went on to open the menu, so any file it started is unwanted
    APPLY_SETTINGS = enum.auto()  # argument: the Settings to switch to
    ZOOM = enum.auto()  # argument: magnification of the preview
    STOP_PREVIEW = enum.auto()  # the screen shows no preview for a while, so stop spending CPU time on it
    START_PREVIEW = enum.auto()
    DELETE_FILE = enum.auto()  # argument: the path of a photo or video chosen in playback
    POWER_OFF = enum.auto()
    DELETE_ALL = enum.auto()  # every photo and video, including any recording under way


@dataclasses.dataclass(frozen=True)
class CaptureStatus:
    """What the capture service is doing, for the screen."""

    settings: Settings
    port_connected: bool
    recording_since: Optional[float]  # time.monotonic() when a video or timelapse started; None when not recording
    timelapse_frames: Optional[int]  # frames taken so far by the timelapse under way; None when none is
    exposing_since: Optional[float]  # time.monotonic() when a long exposure started; None otherwise
    last_capture: str  # name of the newest photo or video; "" before the first or after a discard
    notice: str  # message to show until notice_until (time.monotonic()), such as an error
    notice_until: float
    free_bytes: int
    write_failed: bool
    power_off_failures: int  # since the capture service started


class UiConnection:
    """The capture service's end: posts commands as COMMAND events and sends status and preview.

    Sending never blocks the caller: a background thread sends the latest status and frame,
    skipping any that were replaced before it got to them.
    """

    def __init__(self, events: "queue.SimpleQueue[Event]") -> None:
        if os.path.exists(SOCKET_PATH):
            os.remove(SOCKET_PATH)  # left behind by a previous run
        self._listener = Listener(SOCKET_PATH, family="AF_UNIX")
        os.chmod(SOCKET_PATH, 0o600)  # messages are pickles, so only this user may connect
        self._events = events
        self._changed = threading.Condition()
        # Held while sending; closing waits for it, as a connection closed part way through a message
        # leaves the sending thread writing to no file descriptor.
        self._sending = threading.Lock()
        self._connection: Optional[Connection] = None
        self._status: Optional[CaptureStatus] = None
        self._status_sent = True
        self._frame: Optional[numpy.ndarray] = None
        self._frame_time = 0.0
        LoggedThread(target=self._receive, name="ui-receiver", daemon=True).start()
        LoggedThread(target=self._send, name="ui-sender", daemon=True).start()

    def send_status(self, status: CaptureStatus) -> None:
        with self._changed:
            self._status = status
            self._status_sent = False
            self._changed.notify()

    def send_preview(self, frame: numpy.ndarray) -> None:
        now = time.monotonic()
        if now - self._frame_time < _PREVIEW_INTERVAL:
            return
        self._frame_time = now
        with self._changed:
            self._frame = frame
            self._changed.notify()

    def close(self) -> None:
        self._listener.close()  # which also deletes the socket file

    def _receive(self) -> None:
        while True:
            try:
                connection = self._listener.accept()
            except OSError:
                return  # closed
            with self._changed:
                self._connection = connection
                self._status_sent = False  # a new user interface needs the current status
                self._changed.notify()
            logger.info("User interface connected")
            try:
                while True:
                    self._events.put(Event(EventKind.COMMAND, connection.recv()))
            except (EOFError, OSError):
                logger.info("User interface disconnected")
            except Exception:  # an unreadable message, such as from another version: dropped like a disconnection
                logger.exception("Dropped the user interface's connection")
            with self._changed:
                self._connection = None
            with self._sending:
                connection.close()

    def _send(self) -> None:
        while True:
            with self._changed:
                self._changed.wait_for(
                    lambda: self._connection is not None and (not self._status_sent or self._frame is not None))
                connection = self._connection
                status = None if self._status_sent else self._status
                frame, self._frame = self._frame, None
                self._status_sent = True
            with self._sending:
                try:
                    if status is not None:
                        connection.send((EventKind.STATUS, status))
                    if frame is not None:
                        connection.send((EventKind.PREVIEW, frame))
                except OSError:
                    pass  # the receiver notices the disconnection and waits for the next connection


class CaptureConnection:
    """The user interface's end: keeps connecting to the capture service and sends it Commands.

    Posts STATUS and PREVIEW events for what the service sends, and DISCONNECTED when it goes away.
    """

    def __init__(self, events: "queue.SimpleQueue[Event]") -> None:
        self._events = events
        # Guards _connection, and is held while sending, as one closed part way through a message
        # leaves the sender writing to no file descriptor.
        self._lock = threading.Lock()
        self._connection: Optional[Connection] = None
        LoggedThread(target=self._run, name="capture-link", daemon=True).start()

    def send(self, command: Command, argument: Any = None) -> None:
        """Sends a command; it is dropped while the capture service is not connected."""
        with self._lock:
            if self._connection is None:
                return
            try:
                self._connection.send((command, argument))
            except OSError:
                pass  # the receiving thread notices the disconnection

    def _run(self) -> None:
        while True:
            try:
                connection = Client(SOCKET_PATH, family="AF_UNIX")
            except OSError:
                time.sleep(_RECONNECT_INTERVAL)
                continue
            with self._lock:
                self._connection = connection
            try:
                while True:
                    kind, value = connection.recv()
                    self._events.put(Event(kind, value))
            except (EOFError, OSError):
                pass
            except Exception:  # an unreadable message, such as from another version: dropped like a disconnection
                logger.exception("Dropped the capture service's connection")
            with self._lock:
                self._connection = None
                connection.close()
            self._events.put(Event(EventKind.DISCONNECTED))
