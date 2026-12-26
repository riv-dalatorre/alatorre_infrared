"""The HQ camera, kept open: preview frames, photos and H.264 video."""
from __future__ import annotations

import contextlib
import ctypes
import io
import time
import warnings
from fractions import Fraction
from typing import Any, Callable, Iterator, Tuple

import numpy
import picamera
import picamera.array
from picamera import mmal

from .fit import fit_size
from .settings import AUTO, PHOTO_3MP, TIMELAPSE_SIZE, VIDEO, VIDEO_FPS, Settings

STILL_RESOLUTION = picamera.PiResolution(4056, 3040)  # 12 MP photos, from the still port
VIEWFINDER_RESOLUTION = picamera.PiResolution(2028, 1520)  # preview and 3 MP photos, from the video port
VIEWFINDER_FPS = 10
VIDEO_RESOLUTION = picamera.PiResolution(1920, 1080)
# The video port's whole view at the width of timelapse frames, which are cropped from it. Its width and height are
# multiples of 32 and 16, so picamera pads none of the YUV it captures.
_TIMELAPSE_VIEW = (TIMELAPSE_SIZE[0], TIMELAPSE_SIZE[0] * 3 // 4)
_SLOWEST_FPS = Fraction(1000000, max(Settings().choices("shutter_us")))
_ZOOM_SETTLE = 0.3  # s; a new zoom reaches the sensor a few frames after it is set
# (width, height, quality) of the EXIF thumbnail in JPEGs; bigger than the screen's photo box, so
# playback shows photos sharp without decoding them, which takes over a second.
_THUMBNAIL = (128, 96, 85)
_RECORDING_PORT = 1
_PREVIEW_PORT = 2
# Firmware parameters newer than picamera 1.13, numbered as in userland's mmal_parameters_camera.h.
_ANALOG_GAIN = mmal.MMAL_PARAMETER_GROUP_CAMERA + 0x59
_DIGITAL_GAIN = mmal.MMAL_PARAMETER_GROUP_CAMERA + 0x5A
_GREYWORLD_AWB = 10  # MMAL_PARAM_AWBMODE_GREYWORLD
# (ISP contrast, spread of levels about mid-grey relative to the ISP's 0), measured on the HQ camera. Its
# spread falls twice as fast below 0 as it rises above, so the ISP's own scale is not Settings.contrast's.
_ISP_CONTRAST_SPREADS = ((-100, 0.0), (-50, 0.065), (0, 1.0), (100, 1.97))


class CameraError(Exception):
    """The camera failed to take a photo or start a recording."""


class Camera:
    """Keeps the camera open, streaming preview frames, and takes photos and video per Settings.

    Photo mode previews from a 2028x1520 video port at VIEWFINDER_FPS and takes 12 MP photos from
    the still port (~0.9 s) or 3 MP photos from the video port (~0.15 s). Timelapse mode is photo
    mode's camera, taking TIMELAPSE_SIZE frames from the video port. Video mode records 1080p at
    VIDEO_FPS. The image is monochrome; Settings.ir_balance chooses greyworld white balance or none,
    as the original software had.
    """

    def __init__(
        self,
        settings: Settings,
        preview_box: Tuple[int, int],
        on_preview: Callable[[numpy.ndarray], None],
    ) -> None:
        """on_preview receives each preview frame, sized to fit preview_box, on picamera's thread."""
        # Preview sizes get padded by the GPU and cropped again by picamera; its warnings about that are noise.
        warnings.simplefilter("ignore", picamera.exc.PiCameraResolutionRounded)
        warnings.simplefilter("ignore", picamera.exc.PiCameraAlphaStripping)
        self._preview_box = preview_box
        self._on_preview = on_preview
        self._settings = settings
        self._zoom = 1.0
        self._preview_on = True  # streaming preview frames; stop_preview and start_preview change it
        self._open()
        self._apply_exposure()

    @property
    def settings(self) -> Settings:
        return self._settings

    def apply(self, settings: Settings) -> None:
        """Switches to settings; stop recording first.

        Changing to or from video mode reopens the camera, which takes about a second.
        """
        previous, self._settings = self._settings, settings
        if (settings.mode == VIDEO) != (previous.mode == VIDEO):
            self._picamera.close()
            self._open()
        elif settings.ir_balance != previous.ir_balance:
            self._apply_balance()
        self._picamera.contrast = _isp_contrast(settings.contrast)
        self._apply_exposure()

    def capture_photo(self) -> bytes:
        """Takes a photo with the current settings and returns it encoded.

        Blocks for the exposure and encoding. Photos are never zoomed, even while the zoom is on.
        """
        stream = io.BytesIO()
        with self._unzoomed():
            try:
                self._picamera.capture(
                    stream,
                    format=self._settings.image_format,
                    use_video_port=self._settings.photo_size == PHOTO_3MP,
                    thumbnail=_THUMBNAIL,
                )
            except picamera.PiCameraError as error:
                raise CameraError(str(error)) from error
        return stream.getvalue()

    def capture_frame(self) -> bytes:
        """Takes a timelapse frame with the current settings and returns it as TIMELAPSE_SIZE raw YUV 4:2:0 (I420).

        Blocks for the exposure. Frames are never zoomed, even while the zoom is on. Photo and timelapse modes only.
        """
        stream = io.BytesIO()
        with self._unzoomed():
            try:
                self._picamera.capture(stream, format="yuv", use_video_port=True, resize=_TIMELAPSE_VIEW)
            except picamera.PiCameraError as error:
                raise CameraError(str(error)) from error
        return _middle_rows(stream.getvalue(), _TIMELAPSE_VIEW, TIMELAPSE_SIZE[1])

    def start_recording(self, path: str) -> None:
        """Starts recording video without audio into a raw H.264 file at path. Video mode only."""
        try:
            self._picamera.start_recording(path, format="h264", splitter_port=_RECORDING_PORT)
        except (picamera.PiCameraError, OSError) as error:  # picamera opens the file itself
            raise CameraError(str(error)) from error

    def stop_recording(self) -> bool:
        """Stops recording and returns whether the file holds any frame; it is complete on return.

        A recording stopped within a couple of frames of starting holds only the stream's headers.
        Raises CameraError if writing the file failed, such as on a full card; the file keeps what
        was written before, and the camera can record again.
        """
        # picamera's public `frame` may describe the preview, and it forgets the encoder once stopped.
        encoder = self._picamera._encoders[_RECORDING_PORT]
        try:
            # A write that failed mid-recording stopped it then; picamera raises its OSError here.
            self._picamera.stop_recording(splitter_port=_RECORDING_PORT)
        except (picamera.PiCameraError, OSError) as error:
            raise CameraError(str(error)) from error
        return encoder.frame.index > 0  # counts the frames written after the headers

    def set_zoom(self, factor: float) -> None:
        """Magnifies the centre of the preview and video by factor; 1 shows the whole frame."""
        size = 1 / factor
        margin = (1 - size) / 2
        self._picamera.zoom = (margin, margin, size, size)
        self._zoom = factor

    def stop_preview(self) -> None:
        """Stops the preview frames, and the CPU time they take, until start_preview."""
        self._stop_preview()
        self._preview_on = False

    def start_preview(self) -> None:
        """Streams preview frames again after stop_preview."""
        if not self._preview_on:
            self._preview_on = True
            self._start_preview()

    def close(self) -> None:
        """Closes the camera, stopping any recording."""
        self._picamera.close()

    @contextlib.contextmanager
    def _unzoomed(self) -> Iterator[None]:
        """Shows the whole frame for the duration, then puts the zoom back."""
        zoom = self._zoom
        if zoom != 1:
            self.set_zoom(1)
            time.sleep(_ZOOM_SETTLE)
        try:
            yield
        finally:
            if zoom != 1:
                self.set_zoom(zoom)

    def _open(self) -> None:
        if self._settings.mode == VIDEO:
            camera = picamera.PiCamera(resolution=VIDEO_RESOLUTION, framerate=VIDEO_FPS)
        else:
            camera = _SplitResolutionCamera(resolution=VIEWFINDER_RESOLUTION, framerate=VIEWFINDER_FPS)
        camera.color_effects = (128, 128)
        # The GPU applies it to the preview, photos and video alike, so photos take no longer.
        camera.contrast = _isp_contrast(self._settings.contrast)
        self._picamera = camera
        self._long_frames = False
        self.set_zoom(self._zoom)  # a reopened camera starts unmagnified
        self._apply_balance()
        self._start_preview()

    def _start_preview(self) -> None:
        if not self._preview_on:
            return
        resolution = VIDEO_RESOLUTION if self._settings.mode == VIDEO else VIEWFINDER_RESOLUTION
        size = fit_size(resolution, self._preview_box)
        self._picamera.start_recording(
            _PreviewOutput(self._picamera, size, self._on_preview),
            format="rgb",
            resize=size,
            splitter_port=_PREVIEW_PORT,
        )

    def _stop_preview(self) -> None:
        if self._preview_on:
            self._picamera.stop_recording(splitter_port=_PREVIEW_PORT)

    def _apply_exposure(self) -> None:
        shutter_us = self._settings.shutter_us
        if self._settings.mode != VIDEO:
            self._allow_long_frames(shutter_us > 1000000 // VIEWFINDER_FPS)
            # A long-exposure photo waits for the preview's frame to end, then takes its own: measured 14 s for
            # a 5 s exposure and 186 s for a 60 s one. picamera gives up on any photo after its CAPTURE_TIMEOUT,
            # 60 s. Only photo mode's camera takes photos and frames, and only its class can change this:
            # PiCamera's __slots__ make it read-only on a plain PiCamera.
            self._picamera.CAPTURE_TIMEOUT = max(picamera.PiCamera.CAPTURE_TIMEOUT, 4 * shutter_us / 1000000 + 10)
        self._picamera.shutter_speed = shutter_us
        # ISO 100 is unity gain; ISO 1600 reaches the sensor's 16x analog ceiling. Gains of 0 hand
        # control back to automatic exposure.
        self._set_gain(_ANALOG_GAIN, self._settings.iso / 100)
        self._set_gain(_DIGITAL_GAIN, 0 if self._settings.iso == AUTO else 1)

    def _apply_balance(self) -> None:
        if not self._settings.ir_balance:
            self._picamera.awb_mode = "off"
            self._picamera.awb_gains = (1, 1)
            return
        # Greyworld white balance keeps scaling the channels to one level. Behind an infrared filter
        # that undoes the green and blue filters' attenuation before demosaicing, so every pixel
        # carries detail. picamera 1.13 predates the mode, so set it on its MMAL control port.
        header = mmal.MMAL_PARAMETER_HEADER_T(mmal.MMAL_PARAMETER_AWB_MODE, ctypes.sizeof(mmal.MMAL_PARAMETER_AWBMODE_T))
        self._picamera._camera.control.params[mmal.MMAL_PARAMETER_AWB_MODE] = mmal.MMAL_PARAMETER_AWBMODE_T(
            header, _GREYWORLD_AWB)

    def _allow_long_frames(self, allow: bool) -> None:
        """Lets frames stretch to the longest exposure, or holds them at VIEWFINDER_FPS."""
        if allow == self._long_frames:
            return
        # Only long manual exposures open the range: under automatic exposure an open range lets the
        # camera choose multi-second frames in the dark, and the viewfinder slows to a crawl.
        self._stop_preview()
        if allow:
            self._picamera.framerate_range = (_SLOWEST_FPS, VIEWFINDER_FPS)
        else:
            self._picamera.framerate = VIEWFINDER_FPS
        self._start_preview()
        self._long_frames = allow

    def _set_gain(self, parameter: int, gain: float) -> None:
        value = Fraction(gain).limit_denominator(1000)
        # picamera 1.13 has no API for the gain parameters, so set them on its MMAL control port.
        status = mmal.mmal_port_parameter_set_rational(
            self._picamera._camera.control._port,
            parameter,
            mmal.MMAL_RATIONAL_T(value.numerator, value.denominator),
        )
        picamera.exc.mmal_check(status, prefix="Failed to set gain")


def _middle_rows(frame: bytes, size: Tuple[int, int], rows: int) -> bytes:
    """Crops an I420 frame of size (width, height) to its middle rows, an even number, keeping its whole width."""
    width, height = size
    pixels = numpy.frombuffer(frame, numpy.uint8)
    luma = pixels[:width * height].reshape(height, width)
    chroma = pixels[width * height:].reshape(2, height // 2, width // 2)  # U, then V, at half the size
    top = (height - rows) // 2 // 2 * 2  # even, so that the chroma rows line up with the luma rows they cover
    return luma[top:top + rows].tobytes() + chroma[:, top // 2:(top + rows) // 2].tobytes()


def _isp_contrast(contrast: int) -> int:
    """Returns the ISP contrast that spreads levels about mid-grey 1 + contrast / 100 times as far as the ISP's 0."""
    settings, spreads = zip(*_ISP_CONTRAST_SPREADS)
    return round(float(numpy.interp(1 + contrast / 100, spreads, settings)))


class _SplitResolutionCamera(picamera.PiCamera):
    """PiCamera with its still port at STILL_RESOLUTION and preview and video ports at VIEWFINDER_RESOLUTION.

    picamera 1.13 gives all three ports one size, and three 12 MP ports exhaust the GPU's memory.
    """

    def _configure_camera(
        self,
        sensor_mode: int,
        framerate: Any,
        resolution: Any,
        clock_mode: int,
        old_sensor_mode: int = 0,
    ) -> None:
        # `resolution` is ignored: when picamera reconfigures for a new frame rate it passes back
        # the still port's size, which would put the preview and video ports at 12 MP.
        super()._configure_camera(sensor_mode, framerate, VIEWFINDER_RESOLUTION, clock_mode, old_sensor_mode)
        config = self._camera_config
        config.max_stills_w, config.max_stills_h = STILL_RESOLUTION
        self._camera.control.params[mmal.MMAL_PARAMETER_CAMERA_CONFIG] = config
        port = self._camera.outputs[self.CAMERA_CAPTURE_PORT]
        port.framesize = STILL_RESOLUTION
        port.commit()


class _PreviewOutput(picamera.array.PiRGBAnalysis):
    """Passes each preview frame to a callback, on picamera's thread."""

    def __init__(
        self,
        camera: picamera.PiCamera,
        size: Tuple[int, int],
        callback: Callable[[numpy.ndarray], None],
    ) -> None:
        super().__init__(camera, size=size)
        self._callback = callback

    def analyze(self, array: numpy.ndarray) -> None:
        self._callback(array)
