import os
import queue
import tempfile
import unittest
from multiprocessing.connection import Client, Connection
from typing import Any
from unittest import mock

from infrared_camera import link
from infrared_camera.events import Event, EventKind
from infrared_camera.link import CaptureStatus, Command, UiConnection
from infrared_camera.settings import Settings

WAIT_TIMEOUT = 10.0  # s for a message to arrive
STATUS = CaptureStatus(
    settings=Settings(), port_connected=False, recording_since=None, timelapse_frames=None, exposing_since=None,
    last_capture="AIR0001",
    notice="", notice_until=0.0, free_bytes=10 ** 9, write_failed=False, power_off_failures=0,
)


def received(connection: Connection) -> Any:
    """Returns the next message on connection, or None if none arrives within WAIT_TIMEOUT."""
    return connection.recv() if connection.poll(WAIT_TIMEOUT) else None


class UiConnectionTest(unittest.TestCase):
    def setUp(self) -> None:
        sandbox = tempfile.TemporaryDirectory()
        self.addCleanup(sandbox.cleanup)
        socket_patch = mock.patch.object(link, "SOCKET_PATH", os.path.join(sandbox.name, "camera.sock"))
        socket_patch.start()
        self.addCleanup(socket_patch.stop)
        self.events: "queue.SimpleQueue[Event]" = queue.SimpleQueue()
        self.ui = UiConnection(self.events)
        self.addCleanup(self.ui.close)

    def connect(self) -> Connection:
        """Connects as the user interface does; the connection is closed when the test ends."""
        connection = Client(link.SOCKET_PATH, family="AF_UNIX")
        self.addCleanup(connection.close)
        return connection

    def test_posts_a_command_event_when_the_user_interface_sends_a_command(self) -> None:
        user_interface = self.connect()

        user_interface.send((Command.ZOOM, 4))

        self.assertEqual(self.events.get(timeout=WAIT_TIMEOUT), Event(EventKind.COMMAND, (Command.ZOOM, 4)))

    def test_sends_the_status_to_the_user_interface_when_it_changes(self) -> None:
        user_interface = self.connect()

        self.ui.send_status(STATUS)

        self.assertEqual(received(user_interface), (EventKind.STATUS, STATUS))

    def test_sends_the_status_again_when_the_user_interface_reconnects(self) -> None:
        self.ui.send_status(STATUS)
        first = self.connect()
        received(first)
        first.close()

        second = self.connect()

        self.assertEqual(received(second), (EventKind.STATUS, STATUS))


if __name__ == "__main__":
    unittest.main()
