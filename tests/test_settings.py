import json
import os
import tempfile
import unittest

from infrared_camera.settings import AUTO, VIDEO, Settings, SettingsFile

ONE_FRAME_AT_30_FPS_US = 33333


class SettingsTest(unittest.TestCase):
    def test_limits_the_shutter_to_one_frame_when_switched_to_video(self) -> None:
        settings = Settings(iso=800, shutter_us=2000000)

        video = settings.changed("mode", VIDEO)

        self.assertEqual(video, Settings(mode=VIDEO, iso=800, shutter_us=ONE_FRAME_AT_30_FPS_US))

    def test_stops_at_the_last_choice_when_stepped_past_it(self) -> None:
        settings = Settings(mode=VIDEO, shutter_us=16667)

        stepped = settings.stepped("shutter_us", 5)

        self.assertEqual(stepped.shutter_us, ONE_FRAME_AT_30_FPS_US)

    def test_stops_at_auto_when_stepped_below_the_first_choice(self) -> None:
        settings = Settings(iso=200)

        stepped = settings.stepped("iso", -5)

        self.assertEqual(stepped.iso, AUTO)


class SettingsFileTest(unittest.TestCase):
    def setUp(self) -> None:
        self._sandbox = tempfile.TemporaryDirectory()
        self.path = os.path.join(self._sandbox.name, "config", "settings.json")

    def tearDown(self) -> None:
        self._sandbox.cleanup()

    def test_loads_the_settings_it_saved(self) -> None:
        settings = Settings(
            mode=VIDEO, iso=400, shutter_us=8000, photo_size="3MP", image_format="png", ir_balance=False,
            timelapse_interval=30)

        SettingsFile(self.path).save(settings)

        self.assertEqual(SettingsFile(self.path).load(), settings)

    def test_loads_defaults_for_values_that_are_not_choices(self) -> None:
        os.makedirs(os.path.dirname(self.path))
        with open(self.path, "w") as file:
            json.dump({"iso": 123, "shutter_us": 8000, "image_format": "gif"}, file)

        loaded = SettingsFile(self.path).load()

        self.assertEqual(loaded, Settings(shutter_us=8000))

    def test_loads_defaults_when_the_file_is_missing(self) -> None:
        self.assertEqual(SettingsFile(self.path).load(), Settings())


if __name__ == "__main__":
    unittest.main()
