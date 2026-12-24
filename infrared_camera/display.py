"""The 160x80 colour LCD, an ST7735 on SPI."""
from __future__ import annotations

import numpy
import RPi.GPIO as GPIO
import ST7735
from PIL import Image

DC_PIN = 9
BACKLIGHT_PIN = 19
SPI_SPEED_HZ = 10000000
ROTATION = 90


class Display:
    """Shows whole-screen RGB images."""

    WIDTH = 160
    HEIGHT = 80

    def __init__(self) -> None:
        self._lcd = ST7735.ST7735(
            port=0,
            cs=ST7735.BG_SPI_CS_FRONT,
            dc=DC_PIN,
            backlight=BACKLIGHT_PIN,
            rotation=ROTATION,
            spi_speed_hz=SPI_SPEED_HZ,
        )
        self._lcd.begin()

    def show(self, image: Image.Image) -> None:
        """Draws a WIDTH x HEIGHT RGB image."""
        # The library's display() builds a Python list of every byte (~53 ms a frame on a Pi Zero);
        # converting with numpy and writing the buffer in one SPI call takes ~36 ms.
        pixels = numpy.rot90(numpy.asarray(image), ROTATION // 90).astype(numpy.uint16)
        rgb565 = ((pixels[..., 0] & 0xF8) << 8) | ((pixels[..., 1] & 0xFC) << 3) | (pixels[..., 2] >> 3)
        self._lcd.set_window()
        GPIO.output(DC_PIN, GPIO.HIGH)  # what follows is pixel data, not a command
        self._lcd._spi.writebytes2(rgb565.astype(">u2").tobytes())
