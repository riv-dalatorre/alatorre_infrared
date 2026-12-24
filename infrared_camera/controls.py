"""The knob (a rotary encoder with a push button) and the side port, as Events."""
from __future__ import annotations

import queue
import threading
import time
from typing import List, Optional

import RPi.GPIO as GPIO

from .events import Event, EventKind
from .logs import LoggedThread
from .quadrature import QuadratureDecoder

BUTTON_PIN = 22
ENCODER_A_PIN = 23
ENCODER_B_PIN = 24
PORT_TRIGGER_PIN = 21  # side-port contact grounded while the plugged-in switch is closed
PORT_DETECT_PIN = 20  # side-port contact grounded while a plug is in

POLL_INTERVAL = 0.005  # s
SWITCH_SETTLE = 0.004  # s; so a change counts once two polls in a row see it
# A plug brushes the trigger contact as it slides in. Waiting for the detect contact to settle
# means that brush arrives while the port still counts as empty, so it takes no photo.
PORT_DETECT_SETTLE = 0.3  # s


class Knob:
    """Posts TURN events for the encoder and BUTTON events for its push button."""

    def __init__(self, events: "queue.SimpleQueue[Event]") -> None:
        _set_up_inputs(BUTTON_PIN, ENCODER_A_PIN, ENCODER_B_PIN)
        self._events = events
        self._decoder = QuadratureDecoder()
        for pin in (ENCODER_A_PIN, ENCODER_B_PIN):
            GPIO.add_event_detect(pin, GPIO.BOTH, callback=self._on_encoder_edge)
        self._poller = _SwitchPoller(events, [_Switch(BUTTON_PIN, SWITCH_SETTLE, EventKind.BUTTON)])

    def close(self) -> None:
        self._poller.close()
        for pin in (ENCODER_A_PIN, ENCODER_B_PIN):
            GPIO.remove_event_detect(pin)

    def _on_encoder_edge(self, channel: int) -> None:
        detents = self._decoder.update(GPIO.input(ENCODER_A_PIN), GPIO.input(ENCODER_B_PIN))
        if detents:
            self._events.put(Event(EventKind.TURN, detents))


class SidePort:
    """Posts PORT_CONNECTED once at start and on every change, and PORT_TRIGGER for the trigger."""

    def __init__(self, events: "queue.SimpleQueue[Event]") -> None:
        _set_up_inputs(PORT_TRIGGER_PIN, PORT_DETECT_PIN)
        detect = _Switch(PORT_DETECT_PIN, PORT_DETECT_SETTLE, EventKind.PORT_CONNECTED)
        events.put(Event(EventKind.PORT_CONNECTED, detect.closed))
        trigger = _Switch(PORT_TRIGGER_PIN, SWITCH_SETTLE, EventKind.PORT_TRIGGER)
        self._poller = _SwitchPoller(events, [trigger, detect])

    def close(self) -> None:
        self._poller.close()


def _set_up_inputs(*pins: int) -> None:
    GPIO.setwarnings(False)
    GPIO.setmode(GPIO.BCM)
    for pin in pins:
        GPIO.setup(pin, GPIO.IN, pull_up_down=GPIO.PUD_UP)


class _Switch:
    """Debounced state of a contact that grounds a pulled-up input."""

    def __init__(self, pin: int, settle: float, kind: EventKind) -> None:
        self.kind = kind
        self._pin = pin
        self._settle = settle
        self.closed = GPIO.input(pin) == GPIO.LOW
        self._change_seen: Optional[float] = None  # when the input was first seen differing from `closed`

    def update(self, now: float) -> bool:
        """Samples the input; returns True when `closed` changes."""
        if (GPIO.input(self._pin) == GPIO.LOW) == self.closed:
            self._change_seen = None
            return False
        if self._change_seen is None:
            self._change_seen = now
        if now - self._change_seen < self._settle:
            return False
        self.closed = not self.closed
        self._change_seen = None
        return True


class _SwitchPoller:
    """Polls switches every POLL_INTERVAL in a background thread and posts their changes."""

    def __init__(self, events: "queue.SimpleQueue[Event]", switches: List[_Switch]) -> None:
        self._events = events
        self._switches = switches
        self._stopping = threading.Event()
        self._thread = LoggedThread(target=self._poll, name="switch-poller", daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._stopping.set()
        self._thread.join()

    def _poll(self) -> None:
        while not self._stopping.wait(POLL_INTERVAL):
            now = time.monotonic()
            for switch in self._switches:
                if switch.update(now):
                    self._events.put(Event(switch.kind, switch.closed))
