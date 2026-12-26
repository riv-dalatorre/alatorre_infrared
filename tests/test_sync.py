import os
import tempfile
import time
import unittest
from unittest import mock

from infrared_camera import google_photos
from infrared_camera.google_photos import Problem, save_credentials
from infrared_camera.sync import Sync, SyncPhase, SyncStatus
from tests.fake_google import CREDENTIALS, start_fake_google

SETTLE_TIMEOUT = 10.0  # s for a check or upload to end
FINISHED_FILES = {"AIR0001.jpg": b"photo 1", "AIR0002.png": b"photo 2", "AIR0003.mp4": b"video 3", "AIR0005.jpg": b"photo 5"}
OTHER_FILES = {"AIR0004.h264": b"a recording not yet muxed", "notes.txt": b"notes"}
NEW_FILE = "AIR0006.jpg"  # taken after an upload


def write_bytes(path: str, data: bytes) -> None:
    with open(path, "wb") as file:
        file.write(data)


def settled(sync: Sync) -> SyncStatus:
    """Waits for sync's check or upload to end and returns its status."""
    deadline = time.monotonic() + SETTLE_TIMEOUT
    status = sync.status()
    while status.phase in (SyncPhase.CHECKING, SyncPhase.UPLOADING):
        if time.monotonic() > deadline:
            raise AssertionError("still %s after %d s" % (status.phase.name, SETTLE_TIMEOUT))
        time.sleep(0.01)
        status = sync.status()
    return status


class SyncTest(unittest.TestCase):
    def setUp(self) -> None:
        sandbox = tempfile.TemporaryDirectory()
        self.addCleanup(sandbox.cleanup)
        self.media = os.path.join(sandbox.name, "DCIM")
        os.makedirs(self.media)
        for name, data in {**FINISHED_FILES, **OTHER_FILES}.items():
            write_bytes(os.path.join(self.media, name), data)
        self.credentials = os.path.join(sandbox.name, "google-photos.json")
        save_credentials(self.credentials, CREDENTIALS)
        self.wifi_state = os.path.join(sandbox.name, "operstate")
        write_bytes(self.wifi_state, b"up\n")
        for name, value in (("_WIFI_STATE", self.wifi_state), ("_RETRY_DELAY", 0.0)):
            patcher = mock.patch.object(google_photos, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.google = start_fake_google(self)
        self.sync = Sync(self.media, self.credentials)

    def check(self) -> SyncStatus:
        self.sync.check()
        return settled(self.sync)

    def check_and_upload(self) -> SyncStatus:
        self.check()
        self.sync.start()
        return settled(self.sync)

    def test_finds_the_finished_photos_and_videos_waiting_when_checked(self) -> None:
        status = self.check()

        self.assertEqual((status.phase, status.files), (SyncPhase.READY, len(FINISHED_FILES)))

    def test_reports_not_set_up_when_checked_without_credentials(self) -> None:
        os.remove(self.credentials)

        status = self.check()

        self.assertEqual((status.phase, status.problem), (SyncPhase.NOT_READY, Problem.NOT_SET_UP))

    def test_reports_no_wifi_when_checked_while_the_wifi_is_down(self) -> None:
        write_bytes(self.wifi_state, b"dormant\n")

        status = self.check()

        self.assertEqual((status.phase, status.problem), (SyncPhase.NOT_READY, Problem.NO_WIFI))

    def test_reports_offline_when_checked_while_google_cant_be_reached(self) -> None:
        self.google.close()

        status = self.check()

        self.assertEqual((status.phase, status.problem), (SyncPhase.NOT_READY, Problem.OFFLINE))

    def test_reports_access_expired_when_checked_after_google_stops_taking_the_refresh_token(self) -> None:
        save_credentials(self.credentials, {**CREDENTIALS, "refresh_token": "revoked"})

        status = self.check()

        self.assertEqual((status.phase, status.problem), (SyncPhase.NOT_READY, Problem.ACCESS_EXPIRED))

    def test_adds_each_finished_photo_and_video_to_the_library_when_uploading(self) -> None:
        self.check_and_upload()

        self.assertEqual(self.google.library, FINISHED_FILES)

    def test_finds_nothing_waiting_when_checked_after_uploading(self) -> None:
        self.check_and_upload()

        status = self.check()

        self.assertEqual(status.files, 0)

    def test_finds_a_new_file_waiting_when_checked_after_it_took_an_uploaded_files_name(self) -> None:
        self.check_and_upload()
        write_bytes(os.path.join(self.media, "AIR0001.jpg"), b"a newer photo 1")

        status = self.check()

        self.assertEqual(status.files, 1)

    def test_uploads_the_other_files_when_google_rejects_one(self) -> None:
        self.google.rejected_names = {"AIR0002.png"}

        self.check_and_upload()

        self.assertEqual(set(self.google.library), set(FINISHED_FILES) - {"AIR0002.png"})

    def test_stops_with_google_refusing_when_uploads_keep_failing(self) -> None:
        self.google.upload_status = 503

        status = self.check_and_upload()

        self.assertEqual((status.phase, status.problem), (SyncPhase.FINISHED, Problem.REFUSED))

    def test_uploads_every_file_when_access_tokens_expire_during_the_upload(self) -> None:
        self.google.token_lifetime = 0.05

        self.check_and_upload()

        self.assertEqual(set(self.google.library), set(FINISHED_FILES))

    def test_puts_every_upload_in_one_album_called_infrared_when_uploading(self) -> None:
        self.check_and_upload()

        self.assertEqual(list(self.google.albums.values()), [("infrared", set(FINISHED_FILES))])

    def test_puts_later_uploads_in_the_same_album_when_uploading_again_after_a_restart(self) -> None:
        self.check_and_upload()
        write_bytes(os.path.join(self.media, NEW_FILE), b"photo 6")
        self.sync = Sync(self.media, self.credentials)

        self.check_and_upload()

        self.assertEqual(list(self.google.albums.values()), [("infrared", {*FINISHED_FILES, NEW_FILE})])

    def test_makes_another_album_for_later_uploads_when_the_album_was_deleted(self) -> None:
        self.check_and_upload()
        self.google.albums.clear()
        write_bytes(os.path.join(self.media, NEW_FILE), b"photo 6")

        self.check_and_upload()

        self.assertEqual(list(self.google.albums.values()), [("infrared", {NEW_FILE})])


if __name__ == "__main__":
    unittest.main()
