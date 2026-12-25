import os
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from unittest import mock

from infrared_camera import storage
from infrared_camera.storage import MediaStore, media_files, stream_path

FAKE_FFMPEG = """#!/bin/sh
# Stands in for ffmpeg: marks itself started, waits for a release file beside it, then writes its last argument.
touch "$0.started"
while [ ! -e "$0.released" ]; do sleep 0.01; done
for output; do :; done
echo muxed > "$output"
"""
WAIT_TIMEOUT = 10.0  # s for a file to appear
SAVE_WAIT = 0.2  # s save() is given to return if it does not wait for room


def appears(path: str) -> bool:
    """Waits up to WAIT_TIMEOUT for path to exist and returns whether it does."""
    deadline = time.monotonic() + WAIT_TIMEOUT
    while not os.path.exists(path) and time.monotonic() < deadline:
        time.sleep(0.01)
    return os.path.exists(path)


def write_bytes(path: str, data: bytes) -> None:
    with open(path, "wb") as file:
        file.write(data)


def write_stream(path: str) -> None:
    """Writes a three-frame raw H.264 stream at path, as the camera records before muxing."""
    subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=64x48:rate=30",
         "-frames:v", "3", "-c:v", "libx264", "-f", "h264", path],
        check=True,
    )


class MediaStoreTest(unittest.TestCase):
    def setUp(self) -> None:
        self._sandbox = tempfile.TemporaryDirectory()
        self.directory = self._sandbox.name

    def tearDown(self) -> None:
        self._sandbox.cleanup()

    def use_fake_ffmpeg(self) -> str:
        """Puts FAKE_FFMPEG first on PATH for the rest of the test and returns its path."""
        tools = tempfile.TemporaryDirectory()
        self.addCleanup(tools.cleanup)
        ffmpeg = os.path.join(tools.name, "ffmpeg")
        write_bytes(ffmpeg, FAKE_FFMPEG.encode())
        os.chmod(ffmpeg, 0o700)
        path_patch = mock.patch.dict(os.environ, {"PATH": tools.name + os.pathsep + os.environ["PATH"]})
        path_patch.start()
        self.addCleanup(path_patch.stop)
        return ffmpeg

    def test_numbers_after_the_highest_existing_file_when_earlier_ones_were_deleted(self) -> None:
        for name in ("AIR0002.jpg", "AIR0007.png", "AIR0005.mp4", "notes.txt"):
            with open(os.path.join(self.directory, name), "w"):
                pass
        store = MediaStore(self.directory)

        paths = [store.new_path("jpg"), store.new_path("mp4")]
        store.close()

        self.assertEqual(paths, [os.path.join(self.directory, "AIR0008.jpg"),
                                 os.path.join(self.directory, "AIR0009.mp4")])

    def test_writes_each_saved_photo(self) -> None:
        store = MediaStore(self.directory)
        photos = {store.new_path("jpg"): b"first", store.new_path("jpg"): b"second"}

        for path, data in photos.items():
            store.save(path, data)
        store.close()

        written = {}
        for path in photos:
            with open(path, "rb") as file:
                written[path] = file.read()
        self.assertEqual(written, photos)

    def test_leaves_no_file_when_a_saved_photo_is_discarded(self) -> None:
        store = MediaStore(self.directory)
        kept = store.new_path("jpg")
        discarded = store.new_path("jpg")

        store.save(kept, b"kept")
        store.save(discarded, b"discarded")
        store.discard(discarded)
        store.close()

        self.assertEqual(sorted(os.listdir(self.directory)), [os.path.basename(kept)])

    def test_deletes_a_written_photo_when_discarded(self) -> None:
        store = MediaStore(self.directory)
        path = store.new_path("jpg")
        store.save(path, b"photo")
        store.close()
        store = MediaStore(self.directory)

        store.discard(path)
        store.close()

        self.assertEqual(os.listdir(self.directory), [])

    def test_logs_an_error_when_a_photo_to_discard_cannot_be_deleted(self) -> None:
        store = MediaStore(self.directory)
        path = store.new_path("jpg")
        store.save(path, b"photo")
        store.close()
        os.chmod(self.directory, 0o500)  # as a card the kernel remounted read-only

        with self.assertLogs("infrared_camera.storage", "ERROR"):
            store.discard(path)
        os.chmod(self.directory, 0o700)

    def test_leaves_no_file_when_a_video_waiting_to_be_muxed_is_discarded(self) -> None:
        ffmpeg = self.use_fake_ffmpeg()
        store = MediaStore(self.directory)
        muxing, waiting = store.new_path("mp4"), store.new_path("mp4")
        for path in (muxing, waiting):
            write_bytes(stream_path(path), b"stream")
            store.save_video(path)
        self.assertTrue(appears(ffmpeg + ".started"))

        store.discard(waiting)
        write_bytes(ffmpeg + ".released", b"")
        store.close()

        self.assertEqual(os.listdir(self.directory), [os.path.basename(muxing)])

    def test_leaves_no_file_when_a_video_is_discarded_while_being_muxed(self) -> None:
        ffmpeg = self.use_fake_ffmpeg()
        store = MediaStore(self.directory)
        path = store.new_path("mp4")
        write_bytes(stream_path(path), b"stream")
        store.save_video(path)
        self.assertTrue(appears(ffmpeg + ".started"))

        store.discard(path)
        write_bytes(ffmpeg + ".released", b"")
        store.close()

        self.assertEqual(os.listdir(self.directory), [])

    @unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
    def test_replaces_the_stream_with_an_mp4_when_a_video_is_saved(self) -> None:
        store = MediaStore(self.directory)
        path = store.new_path("mp4")
        write_stream(stream_path(path))

        store.save_video(path)
        store.close()

        with open(path, "rb") as file:
            box_type = file.read(8)[4:]
        self.assertEqual((os.listdir(self.directory), box_type), ([os.path.basename(path)], b"ftyp"))

    def test_deletes_partial_files_when_opened(self) -> None:
        for name in ("AIR0001.jpg", "AIR0002.jpg.part", "AIR0003.mp4.part"):
            with open(os.path.join(self.directory, name), "wb"):
                pass

        MediaStore(self.directory).close()

        self.assertEqual(os.listdir(self.directory), ["AIR0001.jpg"])

    @unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
    def test_muxes_each_stream_left_unmuxed_when_opened(self) -> None:
        names = ["AIR0001", "AIR0002"]
        for name in names:
            write_stream(os.path.join(self.directory, name + ".h264"))

        MediaStore(self.directory).close()

        self.assertEqual(sorted(os.listdir(self.directory)), [name + ".mp4" for name in names])

    @unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
    def test_keeps_the_stream_and_reports_a_failed_write_when_a_video_cannot_be_muxed(self) -> None:
        store = MediaStore(self.directory)
        path = store.new_path("mp4")
        with open(stream_path(path), "wb") as file:
            file.write(b"not a video stream")

        store.save_video(path)
        store.close()

        self.assertEqual(
            (os.listdir(self.directory), store.write_failed),
            ([os.path.basename(stream_path(path))], True),
        )

    def test_writes_a_photo_while_a_video_is_being_muxed(self) -> None:
        ffmpeg = self.use_fake_ffmpeg()
        store = MediaStore(self.directory)
        video, photo = store.new_path("mp4"), store.new_path("jpg")
        write_bytes(stream_path(video), b"stream")
        store.save_video(video)
        self.assertTrue(appears(ffmpeg + ".started"))

        store.save(photo, b"photo")
        written = appears(photo)
        write_bytes(ffmpeg + ".released", b"")
        store.close()

        self.assertTrue(written)

    def test_waits_for_room_when_saving_while_too_many_photos_wait_to_be_written(self) -> None:
        card_ready = threading.Event()
        store = MediaStore(self.directory)
        data = b"photo"
        with mock.patch.object(storage, "_QUEUED_PHOTO_BYTES", len(data)), \
                mock.patch("os.fsync", side_effect=lambda descriptor: card_ready.wait()):
            store.save(store.new_path("jpg"), data)
            saving = threading.Thread(target=store.save, args=(store.new_path("jpg"), data))

            saving.start()
            saving.join(SAVE_WAIT)
            waited = saving.is_alive()
            card_ready.set()
            saving.join()
            store.close()

        self.assertTrue(waited)

    def test_keeps_the_stream_when_muxing_a_video_takes_too_long(self) -> None:
        self.use_fake_ffmpeg()
        store = MediaStore(self.directory)
        path = store.new_path("mp4")
        write_bytes(stream_path(path), b"stream")

        with mock.patch.object(storage, "_MUX_TIMEOUT", 0.5):
            store.save_video(path)
            store.close()

        self.assertEqual(os.listdir(self.directory), [os.path.basename(stream_path(path))])

    def test_leaves_only_other_files_when_all_photos_and_videos_are_discarded(self) -> None:
        for name in ("AIR0001.jpg", "AIR0002.mp4", "notes.txt"):
            write_bytes(os.path.join(self.directory, name), b"kept until discarded")
        card_ready = threading.Event()
        store = MediaStore(self.directory)
        queued_photo, unmuxed_video = store.new_path("jpg"), store.new_path("mp4")
        write_bytes(stream_path(unmuxed_video), b"stream")
        with mock.patch("os.fsync", side_effect=lambda descriptor: card_ready.wait()):
            store.save(queued_photo, b"photo")

            store.discard_all()
            card_ready.set()
            store.close()

        self.assertEqual(os.listdir(self.directory), ["notes.txt"])


class MediaFilesTest(unittest.TestCase):
    def setUp(self) -> None:
        self._sandbox = tempfile.TemporaryDirectory()
        self.directory = self._sandbox.name

    def tearDown(self) -> None:
        self._sandbox.cleanup()

    def test_lists_finished_photos_and_videos_by_number_when_listing_media(self) -> None:
        finished = ["AIR0009.jpg", "AIR0010.mp4", "AIR0100.png", "AIR0101.JPG"]
        unfinished = ["AIR0102.h264", "AIR0103.jpg.part", "AIR0104.mp4.part", "notes.txt"]
        for name in finished + unfinished:
            with open(os.path.join(self.directory, name), "w"):
                pass

        listed = media_files(self.directory)

        self.assertEqual(listed, [os.path.join(self.directory, name) for name in finished])


if __name__ == "__main__":
    unittest.main()
