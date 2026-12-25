import io
import multiprocessing
import os
import signal
import struct
import tempfile
import time
import unittest
from typing import Tuple
from unittest import mock

from PIL import Image

from infrared_camera import photo_loader
from infrared_camera.photo_loader import CENTRE, PhotoLoader, embedded_thumbnail

THUMBNAIL_SIZE = (16, 12)
PHOTO_SIZE = (400, 300)
BOX = (40, 30)
QUARTERS = {(0, 0): (255, 0, 0), (1, 0): (0, 255, 0), (0, 1): (0, 0, 255), (1, 1): (255, 255, 255)}  # by (column, row)
RENDER_TIMEOUT = 30.0  # s, mostly starting the worker process
WORKER_DEATH_NOTICE = 0.5  # s for a process pool to mark itself broken once its worker is gone


def encoded(image: Image.Image, image_format: str) -> bytes:
    stream = io.BytesIO()
    image.save(stream, image_format)
    return stream.getvalue()


def kill_worker_process() -> None:
    """Kills the loader's worker process, as the out-of-memory killer would, and gives its pool time to notice."""
    for child in multiprocessing.active_children():
        os.kill(child.pid, signal.SIGKILL)
        child.join()
    time.sleep(WORKER_DEATH_NOTICE)


def jpeg_with_thumbnail(thumbnail: Image.Image) -> bytes:
    """A JPEG with an EXIF segment holding thumbnail, after a minimal big-endian TIFF header, as cameras write."""
    exif = b"Exif\x00\x00" + b"MM\x00\x2a\x00\x00\x00\x08" + encoded(thumbnail, "JPEG")
    photo = encoded(Image.new("RGB", (64, 48), (90, 90, 90)), "JPEG")
    return photo[:2] + b"\xff\xe1" + struct.pack(">H", len(exif) + 2) + exif + photo[2:]


class EmbeddedThumbnailTest(unittest.TestCase):
    def setUp(self) -> None:
        self._sandbox = tempfile.TemporaryDirectory()

    def tearDown(self) -> None:
        self._sandbox.cleanup()

    def write(self, name: str, data: bytes) -> str:
        path = os.path.join(self._sandbox.name, name)
        with open(path, "wb") as file:
            file.write(data)
        return path

    def test_returns_the_thumbnail_when_a_jpeg_embeds_one(self) -> None:
        path = self.write("AIR0001.jpg", jpeg_with_thumbnail(Image.new("RGB", THUMBNAIL_SIZE, (200, 30, 30))))

        thumbnail = embedded_thumbnail(path)

        self.assertEqual(thumbnail.size, THUMBNAIL_SIZE)

    def test_returns_none_when_a_jpeg_has_no_exif_segment(self) -> None:
        path = self.write("AIR0001.jpg", encoded(Image.new("RGB", (64, 48)), "JPEG"))

        self.assertIsNone(embedded_thumbnail(path))

    def test_returns_none_when_the_photo_is_a_png(self) -> None:
        path = self.write("AIR0001.png", encoded(Image.new("RGB", (64, 48)), "PNG"))

        self.assertIsNone(embedded_thumbnail(path))

    def test_returns_none_when_a_segment_length_is_too_short_to_count_itself(self) -> None:
        path = self.write("AIR0001.jpg", b"\xff\xd8" + b"\xff\xe1" + struct.pack(">H", 0) + bytes(100))

        self.assertIsNone(embedded_thumbnail(path))


class PhotoLoaderTest(unittest.TestCase):
    def setUp(self) -> None:
        self._sandbox = tempfile.TemporaryDirectory()
        self._path = os.path.join(self._sandbox.name, "AIR0001.png")
        photo = Image.new("RGB", PHOTO_SIZE)
        for corner, colour in QUARTERS.items():
            left, top = corner[0] * PHOTO_SIZE[0] // 2, corner[1] * PHOTO_SIZE[1] // 2
            photo.paste(colour, (left, top, left + PHOTO_SIZE[0] // 2, top + PHOTO_SIZE[1] // 2))
        photo.save(self._path)
        self._loader = PhotoLoader(BOX)

    def tearDown(self) -> None:
        self._loader.close()
        self._sandbox.cleanup()

    def settled_view(self, zoom: int, centre: Tuple[float, float]) -> Image.Image:
        """Returns the view once its render is done."""
        deadline = time.monotonic() + RENDER_TIMEOUT
        image, loading = self._loader.view(self._path, zoom, centre)
        while loading and time.monotonic() < deadline:
            time.sleep(0.02)
            image, loading = self._loader.view(self._path, zoom, centre)
        return image

    def test_shows_the_quarter_about_the_centre_when_magnified_2x(self) -> None:
        for corner, colour in QUARTERS.items():
            with self.subTest(corner=corner):
                centre = (0.25 + 0.5 * corner[0], 0.25 + 0.5 * corner[1])

                image = self.settled_view(2, centre)

                self.assertEqual(image.getpixel((image.size[0] // 2, image.size[1] // 2)), colour)

    def test_shows_a_pan_within_the_rendered_margin_without_a_new_render(self) -> None:
        self.settled_view(4, (0.375, 0.375))

        _, loading = self._loader.view(self._path, 4, (0.4375, 0.375))

        self.assertFalse(loading)

    def test_stops_loading_when_a_png_chunk_has_the_wrong_length(self) -> None:
        with open(self._path, "r+b") as file:
            data = file.read()
            file.seek(data.find(b"IDAT") - 4)
            file.write(struct.pack(">I", 5))

        self.settled_view(1, CENTRE)
        _, loading = self._loader.view(self._path, 1, CENTRE)

        self.assertFalse(loading)

    def test_finishes_the_next_render_when_the_worker_process_died_while_idle(self) -> None:
        self.settled_view(2, CENTRE)
        kill_worker_process()

        self.settled_view(4, CENTRE)
        _, loading = self._loader.view(self._path, 4, CENTRE)

        self.assertFalse(loading)

    def test_stops_loading_a_photo_when_the_worker_process_died_rendering_it(self) -> None:
        self._loader.view(self._path, 2, CENTRE)
        kill_worker_process()

        _, loading = self._loader.view(self._path, 2, CENTRE)

        self.assertFalse(loading)

    def test_renders_again_after_release_when_a_render_was_under_way(self) -> None:
        self._loader.view(self._path, 2, CENTRE)

        self._loader.release()
        self._loader.close()  # waits for the render under way
        _, loading = self._loader.view(self._path, 2, CENTRE)

        self.assertTrue(loading)

    def test_keeps_the_thumbnail_shown_last_when_the_cache_overflows(self) -> None:
        paths = [os.path.join(self._sandbox.name, "AIR%04d.jpg" % number) for number in range(2, 5)]
        for path in paths:
            with open(path, "wb") as file:
                file.write(jpeg_with_thumbnail(Image.new("RGB", THUMBNAIL_SIZE)))
        with mock.patch.object(photo_loader, "_THUMBNAILS_KEPT", 2):
            first = self._loader.thumbnail(paths[0])
            self._loader.thumbnail(paths[1])
            self._loader.thumbnail(paths[0])

            self._loader.thumbnail(paths[2])

            self.assertIs(self._loader.thumbnail(paths[0]), first)

    def test_releases_its_memory_when_the_worker_process_died_while_idle(self) -> None:
        self.settled_view(2, CENTRE)
        kill_worker_process()

        self._loader.release()


if __name__ == "__main__":
    unittest.main()
