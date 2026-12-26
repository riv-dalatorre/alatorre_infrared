"""The splash shown as soon as the kernel is up, long before the user interface has loaded.

`save` draws the splash with the screen's own code into FRAME_PATH as the panel's pixels; setup.sh runs it.
`show` sets up the panel, sends it that frame and turns on the backlight; infrared-splash.service runs it early in
boot. It imports only spidev and RPi.GPIO, which load in a fraction of the 3.6 s the display's own libraries take on
the Pi Zero; not logging or typing, which would add 0.35 s and 0.4 s, so it reports to stderr.
"""
from __future__ import annotations

import os
import sys
import time

import RPi.GPIO as GPIO
import spidev

from .lcd import BACKLIGHT_PIN, DC_PIN, SPI_CS, SPI_PORT, SPI_SPEED_HZ

FRAME_PATH = "/var/lib/infrared-camera/boot-splash.rgb565"
_COLUMNS, _ROWS = 80, 160  # the panel's, portrait
# Where the ST7735 library puts the panel in the controller's 132 x 162 memory: centred.
_FIRST_COLUMN, _FIRST_ROW = (132 - _COLUMNS) // 2, (162 - _ROWS) // 2
_WRITE_MEMORY, _DISPLAY_ON = 0x2C, 0x29

# The ST7735 library's start-up sequence, which it can't run without numpy: (command, parameters, s to wait after).
_START = (
    (0x01, b"", 0.15),  # software reset
    (0x11, b"", 0.5),  # out of sleep
    (0xB1, bytes([0x01, 0x2C, 0x2D]), 0.0),  # frame rate: normal mode
    (0xB2, bytes([0x01, 0x2C, 0x2D]), 0.0),  # idle mode
    (0xB3, bytes([0x01, 0x2C, 0x2D, 0x01, 0x2C, 0x2D]), 0.0),  # partial mode
    (0xB4, bytes([0x07]), 0.0),  # inversion control
    (0xC0, bytes([0xA2, 0x02, 0x84]), 0.0),  # power control
    (0xC1, bytes([0x0A, 0x00]), 0.0),
    (0xC3, bytes([0x8A, 0x2A]), 0.0),
    (0xC4, bytes([0x8A, 0xEE]), 0.0),
    (0xC5, bytes([0x0E]), 0.0),  # VCOM
    (0x21, b"", 0.0),  # inversion on
    (0x36, bytes([0xC8]), 0.0),  # memory access order
    (0x3A, bytes([0x05]), 0.0),  # 16-bit colour
    (0xE0, bytes([0x02, 0x1C, 0x07, 0x12, 0x37, 0x32, 0x29, 0x2D, 0x29, 0x25, 0x2B, 0x39, 0x00, 0x01, 0x03, 0x10]),
     0.0),  # gamma
    (0xE1, bytes([0x03, 0x1D, 0x07, 0x06, 0x2E, 0x2C, 0x29, 0x2D, 0x2E, 0x2E, 0x37, 0x3F, 0x00, 0x00, 0x02, 0x10]),
     0.0),
    (0x13, b"", 0.1),  # normal display mode
    (0x2A, bytes([0, _FIRST_COLUMN, 0, _FIRST_COLUMN + _COLUMNS - 1]), 0.0),  # the columns to write
    (0x2B, bytes([0, _FIRST_ROW, 0, _FIRST_ROW + _ROWS - 1]), 0.0),  # the rows to write
)


def main() -> None:
    action = sys.argv[1:]
    if action == ["save"]:
        save()
    elif action == ["show"]:
        show()
    else:
        print("usage: python3 -m infrared_camera.boot_splash save|show", file=sys.stderr)
        sys.exit(2)


def save() -> None:
    """Draws the splash with the screen's own code and saves it to FRAME_PATH as the panel's pixels."""
    from .display import panel_pixels  # imported here, as show must start without numpy
    from .screen import Screen

    kept = _KeptImage()
    Screen(kept).show_splash()  # type: ignore[arg-type]  # a stand-in for the display
    os.makedirs(os.path.dirname(FRAME_PATH), exist_ok=True)
    partial = FRAME_PATH + ".part"
    with open(partial, "wb") as file:
        file.write(panel_pixels(kept.image))
    os.replace(partial, FRAME_PATH)


def show() -> None:
    """Sets up the panel, sends it the saved frame and only then turns on the backlight, so nothing else shows.

    The pins stay set up after this ends, keeping the backlight on until the user interface takes over.
    """
    try:
        with open(FRAME_PATH, "rb") as file:
            frame = file.read()
    except FileNotFoundError:
        print("No boot splash: %s is missing; setup.sh saves it" % FRAME_PATH, file=sys.stderr)
        return
    if len(frame) != _COLUMNS * _ROWS * 2:
        print("No boot splash: %s has %d bytes, not %d" % (FRAME_PATH, len(frame), _COLUMNS * _ROWS * 2),
              file=sys.stderr)
        return
    GPIO.setwarnings(False)  # about the pins this leaves set up, when the user interface sets them up again
    GPIO.setmode(GPIO.BCM)
    GPIO.setup(DC_PIN, GPIO.OUT)
    GPIO.setup(BACKLIGHT_PIN, GPIO.OUT, initial=GPIO.LOW)
    spi = spidev.SpiDev(SPI_PORT, SPI_CS)
    spi.mode = 0
    spi.max_speed_hz = SPI_SPEED_HZ
    for command, parameters, wait in (*_START, (_WRITE_MEMORY, frame, 0.0), (_DISPLAY_ON, b"", 0.1)):
        _send(spi, command, parameters)
        time.sleep(wait)
    GPIO.output(BACKLIGHT_PIN, GPIO.HIGH)
    spi.close()
    print("Boot splash shown", file=sys.stderr)


class _KeptImage:
    """Stands in for the display, keeping the image the screen shows."""

    def __init__(self) -> None:
        self.image: object = None  # until shown

    def show(self, image: object) -> None:
        self.image = image


def _send(spi: spidev.SpiDev, command: int, parameters: bytes) -> None:
    GPIO.output(DC_PIN, GPIO.LOW)
    spi.writebytes2(bytes([command]))
    if parameters:
        GPIO.output(DC_PIN, GPIO.HIGH)
        spi.writebytes2(parameters)


if __name__ == "__main__":
    main()
