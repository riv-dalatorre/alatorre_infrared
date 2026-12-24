import os
import shutil
import subprocess
import tempfile
import unittest

from infrared_camera.storage import MediaStore, media_files, stream_path


class MediaStoreTest(unittest.TestCase):
    def setUp(self) -> None:
        self._sandbox = tempfile.TemporaryDirectory()
        self.directory = self._sandbox.name

    def tearDown(self) -> None:
        self._sandbox.cleanup()

    def test_numbers_after_the_highest_existing_file_when_earlier_ones_were_deleted(self) -> None:
        for name in ("AIR0002.jpg", "AIR0007.png", "AIR0005.mp4", "notes.txt"):
            open(os.path.join(self.directory, name), "w").close()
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

    def test_leaves_no_file_when_a_saved_video_is_discarded(self) -> None:
        store = MediaStore(self.directory)
        path = store.new_path("mp4")
        with open(stream_path(path), "wb") as file:
            file.write(b"stream")

        store.save_video(path)
        store.discard(path)
        store.close()

        self.assertEqual(os.listdir(self.directory), [])

    @unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
    def test_replaces_the_stream_with_an_mp4_when_a_video_is_saved(self) -> None:
        store = MediaStore(self.directory)
        path = store.new_path("mp4")
        subprocess.run(
            ["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=64x48:rate=30",
             "-frames:v", "3", "-c:v", "libx264", "-f", "h264", stream_path(path)],
            check=True,
        )

        store.save_video(path)
        store.close()

        with open(path, "rb") as file:
            box_type = file.read(8)[4:]
        self.assertEqual((os.listdir(self.directory), box_type), ([os.path.basename(path)], b"ftyp"))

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
            open(os.path.join(self.directory, name), "w").close()

        listed = media_files(self.directory)

        self.assertEqual(listed, [os.path.join(self.directory, name) for name in finished])


if __name__ == "__main__":
    unittest.main()
