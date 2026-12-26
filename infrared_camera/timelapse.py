"""Timelapse videos, encoded frame by frame as the frames are taken."""
from __future__ import annotations

import subprocess
from typing import IO, cast

from .settings import TIMELAPSE_SIZE, VIDEO_FPS

# As picamera records video mode's at; the GPU's encoder makes a blur of ffmpeg's default, 200 kb/s.
_BITRATE = "17M"
_FINISH_TIMEOUT = 30.0  # s the encoder is given to finish the stream once the last frame is in


class EncoderError(Exception):
    """The encoder failed, such as on a full card."""


class TimelapseEncoder:
    """Encodes TIMELAPSE_SIZE frames, as they come, into a raw H.264 stream with the GPU's encoder, through ffmpeg.

    The stream plays at VIDEO_FPS however far apart its frames were taken, and muxes as a video's stream does.
    The encoder takes a few seconds to start, which the first frame waits for.
    """

    def __init__(self, stream: str) -> None:
        """Starts encoding into the file at stream. Raises OSError if ffmpeg can't be started."""
        width, height = TIMELAPSE_SIZE
        self._process = subprocess.Popen(
            ["ffmpeg", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "yuv420p", "-s", "%dx%d" % (width, height),
             "-r", str(VIDEO_FPS), "-i", "-", "-c:v", "h264_omx", "-b:v", _BITRATE, "-f", "h264", "-y", stream],
            stdin=subprocess.PIPE,
        )
        self._input = cast(IO[bytes], self._process.stdin)
        self.frames = 0  # handed to the encoder so far

    def add(self, frame: bytes) -> None:
        """Encodes frame, TIMELAPSE_SIZE raw YUV 4:2:0 (I420). Raises EncoderError if the encoder has stopped."""
        try:
            self._input.write(frame)
            self._input.flush()
        except OSError as error:  # BrokenPipeError once ffmpeg has exited
            raise EncoderError("ffmpeg stopped taking frames: %s" % error) from error
        self.frames += 1

    def finish(self) -> bool:
        """Finishes the stream, which is complete on return, and returns whether it holds any frame.

        Raises EncoderError if encoding failed after the first frame; the stream keeps what was written.
        """
        try:
            self._input.close()
        except OSError:  # ffmpeg exited; its status says why
            pass
        failure = ""
        try:
            status = self._process.wait(timeout=_FINISH_TIMEOUT)
            if status:
                failure = "ffmpeg exited with %d" % status
        except subprocess.TimeoutExpired:
            self._process.kill()
            self._process.wait()
            failure = "ffmpeg took over %d s to finish" % _FINISH_TIMEOUT
        if failure and self.frames:
            raise EncoderError(failure)
        return self.frames > 0
