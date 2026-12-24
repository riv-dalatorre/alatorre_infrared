"""User interface: the screen and the knob, driving the capture service."""
from __future__ import annotations

import contextlib
import logging
import queue
import signal
import sys
from types import FrameType
from typing import Optional

from .controls import Knob
from .display import Display
from .events import Event, EventKind
from .link import CaptureConnection
from .screen import RED, Screen
from .ui import Ui

logger = logging.getLogger(__name__)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    events: "queue.SimpleQueue[Event]" = queue.SimpleQueue()

    def request_quit(signal_number: int, frame: Optional[FrameType]) -> None:
        events.put(Event(EventKind.QUIT))

    signal.signal(signal.SIGTERM, request_quit)
    signal.signal(signal.SIGINT, request_quit)
    screen = Screen(Display())
    screen.show_message(["Starting"])
    try:
        with contextlib.ExitStack() as stack:
            capture = CaptureConnection(events)
            knob = Knob(events)
            stack.callback(knob.close)
            Ui(screen, capture).run(events)
    except Exception:
        logger.exception("User interface failed")
        screen.show_message(["UI error", "restarting"], RED)
        sys.exit(1)


if __name__ == "__main__":
    main()
