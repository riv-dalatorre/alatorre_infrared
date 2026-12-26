"""Camera settings chosen in the menu, kept between runs in a JSON file."""
from __future__ import annotations

import dataclasses
import json
import logging
import os
from typing import Any, Tuple

logger = logging.getLogger(__name__)

AUTO = 0
PHOTO = "photo"
VIDEO = "video"
TIMELAPSE = "timelapse"  # frames taken timelapse_interval apart, with photo mode's camera, played as a video
PHOTO_12MP = "12MP"
PHOTO_3MP = "3MP"
VIDEO_FPS = 30  # video mode's fixed frame rate, which caps its exposure time at one frame; timelapses play at it too
TIMELAPSE_SIZE = (1920, 1080)  # timelapse frames: the middle 16:9 band of the camera's 4:3 view

_CHOICES = {
    "mode": (PHOTO, VIDEO, TIMELAPSE),
    "iso": (AUTO, 100, 200, 320, 400, 500, 640, 800, 1600),
    "shutter_us": (
        AUTO, 500, 1000, 2000, 4000, 8000, 16667, 33333, 66666, 125000, 250000, 500000,
        1000000, 2000000, 3000000, 4000000, 5000000, 10000000, 15000000, 20000000,
        25000000, 30000000, 40000000, 50000000, 60000000,
    ),
    "contrast": tuple(range(-100, 101, 10)),
    "photo_size": (PHOTO_12MP, PHOTO_3MP),
    "image_format": ("jpeg", "png"),
    "ir_balance": (False, True),
    "timelapse_interval": (0.5, 1, 2, 5, 10, 30, 60, 120, 300, 600),
}


@dataclasses.dataclass(frozen=True)
class Settings:
    """One consistent set of camera settings; make changed copies with `changed`."""

    mode: str = PHOTO
    iso: int = AUTO  # ISO speed; AUTO lets the camera choose the gain
    shutter_us: int = AUTO  # exposure time in microseconds; AUTO lets the camera choose
    # Levels spread about mid-grey 1 + contrast / 100 times as far as the camera makes them: -100 is flat
    # grey, -50 half the spread, 100 twice.
    contrast: int = 0
    photo_size: str = PHOTO_12MP
    image_format: str = "jpeg"
    # Scale green and blue to red's level, undoing the Bayer filter's infrared attenuation;
    # False leaves every channel's gain at 1.
    ir_balance: bool = True
    # s from the start of one timelapse frame to the next; a frame that takes longer is followed at once.
    timelapse_interval: float = 5

    def choices(self, name: str) -> Tuple[Any, ...]:
        """Returns the values setting `name` can take alongside the other current settings."""
        if name == "shutter_us" and self.mode == VIDEO:
            return tuple(value for value in _CHOICES[name] if value <= 1000000 // VIDEO_FPS)
        return _CHOICES[name]

    def changed(self, name: str, value: Any) -> Settings:
        """Returns a copy with setting `name` set to `value`, limiting the others to their choices."""
        result = dataclasses.replace(self, **{name: value})
        shutter_choices = result.choices("shutter_us")
        if result.shutter_us not in shutter_choices:
            result = dataclasses.replace(result, shutter_us=shutter_choices[-1])
        return result

    def stepped(self, name: str, steps: int) -> Settings:
        """Returns a copy with setting `name` moved `steps` places along its choices, stopping at the ends."""
        choices = self.choices(name)
        index = choices.index(getattr(self, name)) + steps
        return self.changed(name, choices[max(0, min(len(choices) - 1, index))])


class SettingsFile:
    """The JSON file settings are kept in between runs."""

    def __init__(self, path: str) -> None:
        self._path = path

    def load(self) -> Settings:
        """Returns the saved settings; anything missing, unreadable or not a valid choice is the default."""
        try:
            with open(self._path) as file:
                stored = json.load(file)
        except FileNotFoundError:
            return Settings()
        except (OSError, ValueError) as error:
            logger.warning("Ignoring unreadable settings file %s: %s", self._path, error)
            return Settings()
        if not isinstance(stored, dict):
            logger.warning("Ignoring settings file %s: not a JSON object", self._path)
            return Settings()
        settings = Settings()
        for name, choices in _CHOICES.items():
            if name not in stored:
                continue
            if stored[name] in choices:
                settings = settings.changed(name, stored[name])
            else:
                logger.warning("Ignoring saved setting %s=%r", name, stored[name])
        return settings

    def save(self, settings: Settings) -> None:
        """Writes settings so that a power cut leaves either the old file or the new one."""
        os.makedirs(os.path.dirname(self._path), exist_ok=True)
        temporary = self._path + ".tmp"
        with open(temporary, "w") as file:
            json.dump(dataclasses.asdict(settings), file, indent=2)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, self._path)
