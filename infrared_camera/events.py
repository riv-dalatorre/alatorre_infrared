"""Events each service's main loop reacts to, posted by its input, link and signal handlers."""
from __future__ import annotations

import enum
from typing import Any, NamedTuple


class EventKind(enum.Enum):
    TURN = enum.auto()  # value: detents turned, positive when the encoder's A phase leads
    BUTTON = enum.auto()  # value: True when pressed
    PORT_TRIGGER = enum.auto()  # value: True when the side port's trigger closes
    PORT_CONNECTED = enum.auto()  # value: True while a device is plugged into the side port
    COMMAND = enum.auto()  # value: (link.Command, argument) from the user interface
    STATUS = enum.auto()  # value: link.CaptureStatus from the capture service
    PREVIEW = enum.auto()  # value: preview frame as a rows x columns x RGB array
    DISCONNECTED = enum.auto()  # the capture service went away
    QUIT = enum.auto()


class Event(NamedTuple):
    kind: EventKind
    value: Any = None
