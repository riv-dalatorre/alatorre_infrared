"""User interface: the screen and the knob, driving the capture service."""
from __future__ import annotations

import contextlib
import logging
import queue
import signal
import sys
from types import FrameType
from typing import Optional

from .events import Event, EventKind
from .logs import start_logging

logger = logging.getLogger(__name__)


def main() -> None:
    # Imported here: the photo worker process imports this module afresh, as multiprocessing's spawn
    # does, and with these at the top it took 6 s rather than 2 s to start on the Pi Zero.
    from .controls import Knob
    from .display import Display
    from .google_photos import CREDENTIALS_PATH
    from .link import CaptureConnection
    from .screen import RED, Screen
    from .storage import MEDIA_DIR
    from .sync import Sync
    from .ui import Ui
    from .wifi import Wifi

    start_logging("ui")
    events: "queue.SimpleQueue[Event]" = queue.SimpleQueue()

    def request_quit(signal_number: int, frame: Optional[FrameType]) -> None:
        events.put(Event(EventKind.QUIT))

    signal.signal(signal.SIGTERM, request_quit)
    signal.signal(signal.SIGINT, request_quit)
    screen = Screen(Display())
    screen.show_splash()
    try:
        with contextlib.ExitStack() as stack:
            capture = CaptureConnection(events)
            knob = Knob(events)
            stack.callback(knob.close)
            Ui(screen, capture, Sync(MEDIA_DIR, CREDENTIALS_PATH), Wifi()).run(events)
    except Exception:
        logger.exception("User interface failed")
        screen.show_message(["UI error", "restarting"], RED)
        sys.exit(1)


if __name__ == "__main__":
    main()
