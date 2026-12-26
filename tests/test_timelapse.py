import os
import shutil
import subprocess
import tempfile
import unittest

from infrared_camera.settings import TIMELAPSE_SIZE
from infrared_camera.timelapse import TimelapseEncoder

if shutil.which("ffmpeg") is None or "h264_omx" not in subprocess.run(
        ["ffmpeg", "-hide_banner", "-encoders"], stdout=subprocess.PIPE, universal_newlines=True).stdout:
    raise unittest.SkipTest("needs ffmpeg with the GPU's h264_omx encoder, which only the Pi has")

GREY_FRAME = bytes([128]) * (TIMELAPSE_SIZE[0] * TIMELAPSE_SIZE[1] * 3 // 2)  # I420


def frames_in(stream: str) -> int:
    """Returns how many frames the raw H.264 stream holds, decoding it to count them."""
    counted = subprocess.run(
        ["ffprobe", "-v", "error", "-f", "h264", "-count_frames", "-show_entries", "stream=nb_read_frames",
         "-of", "csv=p=0", stream],
        stdout=subprocess.PIPE, universal_newlines=True, check=True)
    return int(counted.stdout)


class TimelapseEncoderTest(unittest.TestCase):
    def setUp(self) -> None:
        sandbox = tempfile.TemporaryDirectory()
        self.addCleanup(sandbox.cleanup)
        self.stream = os.path.join(sandbox.name, "AIR0001.h264")

    def test_writes_each_frame_added_to_the_stream_when_finished(self) -> None:
        frames_added = 3
        encoder = TimelapseEncoder(self.stream)
        for _ in range(frames_added):
            encoder.add(GREY_FRAME)

        encoder.finish()

        self.assertEqual(frames_in(self.stream), frames_added)

    def test_reports_no_frame_when_finished_before_the_first(self) -> None:
        encoder = TimelapseEncoder(self.stream)

        has_frames = encoder.finish()

        self.assertFalse(has_frames)


if __name__ == "__main__":
    unittest.main()
