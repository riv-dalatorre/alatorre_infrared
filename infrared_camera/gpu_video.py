"""Decodes H.264 and scales it to screen size on the GPU, through picamera's MMAL wrapper.

Importing picamera takes seconds on a Pi Zero, so import this module only when playing video.
"""
from __future__ import annotations

import logging
import threading
from typing import Callable, Optional, Tuple

import numpy
from picamera import mmal, mmalobj

from .logs import LoggedThread
from .mp4 import Mp4Video

logger = logging.getLogger(__name__)

_INPUT_BUFFERS = 4
# With one, the resizer waits for each frame's Python callback: 31 fps. Four make 35 fps, above the camera's 30.
_OUTPUT_BUFFERS = 4


class GpuDecoder:
    """Decodes the frames of video from a keyframe onwards, one at a time, until closed.

    For each decoded frame it calls on_frame(index, rgb) from a GPU callback thread, rgb being a
    height x width x 3 array of `size`. Before sending each frame to the GPU it calls
    may_feed(index), which may block briefly, and waits while that returns False. If decoding fails
    part way, such as on a file that can no longer be read, it logs why, calls on_error() from
    either thread, and decodes no further.

    Raises picamera.PiCameraError if the GPU cannot set up the decoder, such as when out of memory.
    Uses the VPU resizer: the ISP, which would be faster, is the camera's.
    """

    def __init__(self, video: Mp4Video, start: int, size: Tuple[int, int],
                 on_frame: Callable[[int, numpy.ndarray], None], may_feed: Callable[[int], bool],
                 on_error: Callable[[], None]) -> None:
        self._video = video
        self._next = start
        self._size = size
        self._on_frame = on_frame
        self._may_feed = may_feed
        self._on_error = on_error
        self._stopping = threading.Event()
        self._decoder = mmalobj.MMALVideoDecoder()
        try:
            self._resizer = mmalobj.MMALResizer()
        except BaseException:
            self._decoder.close()
            raise
        self._input = self._decoder.inputs[0]
        self._input_pool: Optional[mmalobj.MMALPortPool] = None
        self._padded_size = size  # set by _connect
        # Fed directly rather than through picamera's Python source: its connection gives the input a callback
        # that sends an empty buffer back for each one the decoder returns, starving the feeder.
        self._input_callback = mmal.MMAL_PORT_BH_CB_T(_release)
        self._feeder = LoggedThread(target=self._feed, name="video-feeder", daemon=True)
        try:
            self._connect()
        except BaseException:
            self._close_components()
            raise
        self._feeder.start()

    def close(self) -> None:
        self._stopping.set()
        if self._feeder.is_alive():
            self._feeder.join()
        self._close_components()

    def _connect(self) -> None:
        self._input.format = mmal.MMAL_ENCODING_H264
        self._input.framesize = self._video.size
        self._input.framerate = round(self._video.frame_rate)
        self._input.commit()
        # A frame per buffer, so that each carries its index.
        self._input.buffer_size = max(self._video.largest_frame, self._input.buffer_size)
        self._input.buffer_count = _INPUT_BUFFERS
        self._resizer.inputs[0].connect(self._decoder.outputs[0]).enable()
        output = self._resizer.outputs[0]
        output.copy_from(self._resizer.inputs[0])
        output.format = mmal.MMAL_ENCODING_RGBA  # the VPU resizer cannot make RGB24
        output.framesize = self._size
        output.commit()
        video = output._port[0].format[0].es[0].video
        self._padded_size = (video.width, video.height)  # rows are padded to 32 pixels, columns to 16
        output.buffer_count = _OUTPUT_BUFFERS  # after commit, which resets it to one
        output.enable(self._on_output)
        self._resizer.enable()
        self._decoder.enable()
        self._input_pool = mmalobj.MMALPortPool(self._input)
        mmalobj.mmal_check(mmal.mmal_port_enable(self._input._port, self._input_callback),
                           prefix="Unable to enable port %s" % self._input.name)

    def _close_components(self) -> None:
        self._input.disable()
        if self._input_pool is not None:
            self._input_pool.close()
        for component in (self._resizer, self._decoder):
            component.disable()
        for component in (self._resizer, self._decoder):
            component.close()

    def _feed(self) -> None:
        try:
            while not self._stopping.is_set():
                if self._next >= self._video.frame_count:
                    if self._send(b"", mmal.MMAL_BUFFER_HEADER_FLAG_EOS):
                        return
                elif self._may_feed(self._next) and self._send(self._video.read_frame(self._next),
                                                             mmal.MMAL_BUFFER_HEADER_FLAG_FRAME_END):
                    self._next += 1
        except Exception:  # the thread's top level: whatever reading or sending a frame raised
            logger.exception("Cannot feed frame %d to the video decoder", self._next)
            self._on_error()

    def _send(self, data: bytes, flags: int) -> bool:
        """Sends data as frame self._next once a buffer is free; returns False if none came free in time."""
        buffer = self._input_pool.get_buffer(timeout=0.1)
        if buffer is None:
            return False
        buffer.data = data
        buffer.pts = self._next  # passes through the decoder, numbering the frame that comes out
        buffer.flags = flags
        self._input.send_buffer(buffer)
        return True

    def _on_output(self, port: mmalobj.MMALPort, buffer: mmalobj.MMALBuffer) -> bool:
        """Takes a frame from the GPU; returns True for no more."""
        try:
            # The end-of-stream buffer carries pixels too, but they are not a frame and its pts is garbage.
            if buffer.length and not buffer.flags & mmal.MMAL_BUFFER_HEADER_FLAG_EOS:
                width, height = self._size
                padded_width, padded_height = self._padded_size
                with buffer as data:  # the buffer's memory itself, read once by the copy below
                    pixels = numpy.frombuffer(data, numpy.uint8, padded_width * padded_height * 4)
                    rgb = pixels.reshape(padded_height, padded_width, 4)[:height, :width, :3].copy()
                self._on_frame(buffer.pts, rgb)
            return bool(buffer.flags & mmal.MMAL_BUFFER_HEADER_FLAG_EOS)
        except Exception:  # the GPU callback thread's top level: an error there would only reach stderr
            logger.exception("Cannot take a frame from the video decoder")
            self._on_error()
            return True


def _release(port: object, buffer: object) -> None:
    """Returns a buffer the decoder has finished reading to its pool."""
    mmal.mmal_buffer_header_release(buffer)
