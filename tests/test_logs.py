import unittest

from infrared_camera.logs import LoggedThread


def fail() -> None:
    raise ValueError("target failed")


class LoggedThreadTest(unittest.TestCase):
    def test_logs_the_exception_with_the_thread_name_when_its_target_raises(self) -> None:
        thread = LoggedThread(target=fail, name="failing")

        with self.assertLogs("infrared_camera.logs", "ERROR") as logs:
            thread.start()
            thread.join()

        self.assertEqual([(record.getMessage(), record.exc_info[0]) for record in logs.records],
                         [("Thread failing stopped", ValueError)])
