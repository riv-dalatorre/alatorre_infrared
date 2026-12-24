"""Capture service: keeps the camera running and takes photos and video for the side port and the UI."""
from __future__ import annotations

import contextlib
import logging
import os
import queue
import signal
import sys
from types import FrameType
from typing import Optional

from .camera import Camera
from .capture import CaptureService
from .controls import SidePort
from .events import Event, EventKind
from .link import PREVIEW_BOX, UiConnection
from .settings import SettingsFile
from .storage import MediaStore

logger = logging.getLogger(__name__)

MEDIA_DIR = os.path.expanduser("~/DCIM")
SETTINGS_PATH = os.path.expanduser("~/.config/infrared-camera/settings.json")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    events: "queue.SimpleQueue[Event]" = queue.SimpleQueue()

    def request_quit(signal_number: int, frame: Optional[FrameType]) -> None:
        events.put(Event(EventKind.QUIT))

    signal.signal(signal.SIGTERM, request_quit)
    signal.signal(signal.SIGINT, request_quit)
    try:
        settings_file = SettingsFile(SETTINGS_PATH)
        with contextlib.ExitStack() as stack:
            ui = UiConnection(events)
            stack.callback(ui.close)
            store = MediaStore(MEDIA_DIR)
            stack.callback(store.close)
            camera = Camera(settings_file.load(), PREVIEW_BOX, ui.send_preview)
            stack.callback(camera.close)
            side_port = SidePort(events)
            stack.callback(side_port.close)
            CaptureService(camera, store, settings_file, ui).run(events)
    except Exception:
        logger.exception("Capture service failed")
        sys.exit(1)


if __name__ == "__main__":
    main()
