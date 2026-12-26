"""The 160x80 colour LCD, an ST7735 on SPI."""
from __future__ import annotations

from typing import Optional

import numpy
import RPi.GPIO as GPIO
import ST7735
from PIL import Image, ImageChops

from .lcd import BACKLIGHT_PIN, DC_PIN, SPI_CS, SPI_PORT, SPI_SPEED_HZ


class Display:
    """Shows whole-screen RGB images, sending the panel only the region that changed.

    The SPI transfer dominates: ~27 ms for the whole screen, so a screen that changes in a small
    region, or not at all, costs a few milliseconds.
    """

    WIDTH = 160
    HEIGHT = 80

    def __init__(self) -> None:
        self._lcd = ST7735.ST7735(
            port=SPI_PORT,
            cs=SPI_CS,
            dc=DC_PIN,
            backlight=BACKLIGHT_PIN,
            spi_speed_hz=SPI_SPEED_HZ,
        )
        self._lcd.begin()
        self._shown: Optional[Image.Image] = None

    def show(self, image: Image.Image) -> None:
        """Draws a WIDTH x HEIGHT RGB image, which must not change afterwards: it is kept to compare the next with."""
        if self._shown is None:
            box = (0, 0, self.WIDTH, self.HEIGHT)
        else:
            box = ImageChops.difference(image, self._shown).getbbox()
            if box is None:
                return
        self._shown = image
        left, top, right, bottom = box
        # The panel is portrait, addressed in its own rows and columns: landscape column x is its
        # row WIDTH - 1 - x, and landscape row y its column y.
        self._lcd.set_window(top, self.WIDTH - right, bottom - 1, self.WIDTH - 1 - left)
        GPIO.output(DC_PIN, GPIO.HIGH)  # what follows is pixel data, not a command
        # Through the library's SPI device: a whole screen took 23 ms this way on the Pi, and 42 ms
        # through the library's data(), which sends with spidev's full-duplex xfer3.
        self._lcd._spi.writebytes2(panel_pixels(image.crop(box)))


def panel_pixels(image: Image.Image) -> bytes:
    """Packs a landscape RGB image as the panel's pixels: turned into its portrait rows, big-endian 5-6-5."""
    return _rgb565(image.transpose(Image.ROTATE_90))


def _rgb565(image: Image.Image) -> bytes:
    """Packs an RGB image as the panel's big-endian 5-6-5 pixels."""
    # Worked in bytes rather than 16-bit words, which halves the time on the Pi Zero.
    pixels = numpy.asarray(image)
    packed = numpy.empty(pixels.shape[:2] + (2,), dtype=numpy.uint8)
    numpy.bitwise_or(pixels[..., 0] & 0xF8, pixels[..., 1] >> 5, out=packed[..., 0])
    numpy.bitwise_or((pixels[..., 1] & 0x1C) << 3, pixels[..., 2] >> 3, out=packed[..., 1])
    return packed.tobytes()
