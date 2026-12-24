import io
import os
import struct
import tempfile
import unittest

from PIL import Image

from infrared_camera.photo_loader import embedded_thumbnail

THUMBNAIL_SIZE = (16, 12)


def encoded(image: Image.Image, image_format: str) -> bytes:
    stream = io.BytesIO()
    image.save(stream, image_format)
    return stream.getvalue()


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


if __name__ == "__main__":
    unittest.main()
