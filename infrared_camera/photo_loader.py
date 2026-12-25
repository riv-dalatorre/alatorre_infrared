"""Photos at screen size, magnified about any point: an embedded thumbnail at once, then a sharp render.

Decoding is slow on a Pi Zero (a 12 MP JPEG takes 1.3 s at the 1/8 scale enough for the screen and 6.5 s
in full, a PNG 9 s), so it runs in a background process at low priority, where it never delays a capture.
A magnified render covers a view's width and height more than it shows on each side, so panning shows
sharp at once while the render for further on is made.
"""
from __future__ import annotations

import collections
import concurrent.futures
import io
import logging
import multiprocessing
import os
import struct
from concurrent.futures.process import BrokenProcessPool
from typing import NamedTuple, Optional, OrderedDict, Set, Tuple

from PIL import Image

logger = logging.getLogger(__name__)

CENTRE = (0.5, 0.5)
_WORKER_NICENESS = 10  # added to the UI's
_PIXELS_KEPT = 1000000  # in renders cached for going back to, about 4 MB: a hundred photos, or a few magnified
_THUMBNAILS_KEPT = 64  # about 34 kB each
_MARGIN = 1.0  # views rendered beyond each side of a magnified view
_PREFETCH_MARGIN = 0.5  # views of rendered margin left on a side when the next render starts
_EXIF_SEGMENT = b"\xff\xe1"
_START_OF_SCAN = b"\xff\xda"
_JPEG_START = b"\xff\xd8"
_JPEG_END = b"\xff\xd9"

Region = Tuple[float, float, float, float]  # (left, top, right, bottom) in fractions of a photo's width and height
_FULL: Region = (0.0, 0.0, 1.0, 1.0)


class _Render(NamedTuple):
    image: Image.Image
    region: Region  # the part of the photo image shows
    zoom: int  # image's magnification, 1 being the whole photo fitted to the size


class _Job(NamedTuple):
    path: str
    zoom: int
    region: Region


class PhotoLoader:
    """Renders photos to fit `size`, magnified by whole-number factors about any point.

    A worker process starts on first use, taking a few seconds (0.7 s of it blocking the caller); close() ends it.
    """

    def __init__(self, size: Tuple[int, int]) -> None:
        self._size = size
        self._executor: Optional[concurrent.futures.ProcessPoolExecutor] = None
        self._running: Optional[Tuple[_Job, concurrent.futures.Future]] = None
        self._wanted: Optional[_Job] = None  # the latest render asked for and not yet started
        self._renders: OrderedDict[Tuple[str, int], _Render] = collections.OrderedDict()  # by (path, zoom)
        self._failed: Set[str] = set()
        self._thumbnails: OrderedDict[str, Optional[Image.Image]] = collections.OrderedDict()
        self._sharp_thumbnails: Set[str] = set()  # paths whose thumbnail is as sharp as a render

    def view(self, path: str, zoom: int, centre: Tuple[float, float]) -> Tuple[Optional[Image.Image], bool]:
        """Returns the best image there is now of path magnified zoom times about centre, and whether a
        sharper one is on its way.

        centre is in fractions of the photo's width and height, and keeps view_region within the photo.
        Until the render is done the image is a scaled one of another resolution, or None if there is
        nothing yet. A photo that cannot be decoded stays at its thumbnail, or None.
        """
        self._collect()
        region = view_region(zoom, centre)
        render = self._renders.get((path, zoom))
        if render is not None and _covers(render.region, region):
            self._renders.move_to_end((path, zoom))
            self._want(_Job(path, zoom, view_region(zoom, centre, _MARGIN)), view_region(zoom, centre, _PREFETCH_MARGIN))
            return _crop(render, region, zoom), False
        thumbnail = self.thumbnail(path)
        if zoom == 1 and path in self._sharp_thumbnails:
            return thumbnail, False
        approximation = self._approximation(path, zoom, region, thumbnail)
        if path in self._failed:
            return approximation, False
        self._want(_Job(path, zoom, view_region(zoom, centre, _MARGIN)), region)
        return approximation, True

    def thumbnail(self, path: str) -> Optional[Image.Image]:
        """Returns the thumbnail embedded in a JPEG, fitted to the size, or None if there is none."""
        if path in self._thumbnails:
            self._thumbnails.move_to_end(path)
            return self._thumbnails[path]
        thumbnail = embedded_thumbnail(path)
        if thumbnail is not None and thumbnail.size[0] >= self._size[0]:
            self._sharp_thumbnails.add(path)  # the camera embeds ones bigger than the screen; old photos have smaller
        self._thumbnails[path] = _fit(thumbnail, self._size)
        if len(self._thumbnails) > _THUMBNAILS_KEPT:
            self._sharp_thumbnails.discard(self._thumbnails.popitem(last=False)[0])  # the least recently shown
        return self._thumbnails[path]

    def release(self) -> None:
        """Frees the memory photos take, keeping the worker process, which takes seconds to start, for next time."""
        self._renders.clear()
        self._thumbnails.clear()
        self._sharp_thumbnails.clear()
        self._failed.clear()
        self._wanted = None
        self._running = None  # its render, if still under way, is dropped when done
        if self._executor is not None:
            try:
                self._executor.submit(_forget)
            except BrokenProcessPool:  # the worker died while idle, so holds no memory to free
                self._executor = None

    def close(self) -> None:
        """Ends the worker process once any render under way has finished."""
        if self._executor is not None:
            # Waiting: an executor left to shut down by itself fails with tracebacks as the interpreter exits.
            self._executor.shutdown(wait=True)
            self._executor = None

    def _collect(self) -> None:
        """Keeps a finished render and starts the one wanted next."""
        if self._running is None or not self._running[1].done():
            return
        job, future = self._running
        self._running = None
        try:
            self._renders[(job.path, job.zoom)] = _Render(future.result(), job.region, job.zoom)
            self._renders.move_to_end((job.path, job.zoom))
            self._evict()
        except BrokenProcessPool:
            logger.error("Photo worker stopped while rendering %s", job.path)
            self._executor = None  # started again for the next render
            # Not tried again until playback reopens: rendering it, such as by running out of memory, may be
            # what stopped the worker, and a new one takes seconds to start.
            self._failed.add(job.path)
        # Pillow raises SyntaxError for some corrupt files, such as a PNG chunk with the wrong length.
        except (OSError, ValueError, MemoryError, SyntaxError, Image.DecompressionBombError) as error:
            logger.warning("Cannot render %s: %s", job.path, error)
            self._failed.add(job.path)
        self._start_wanted()

    def _evict(self) -> None:
        """Drops the least recently shown renders beyond _PIXELS_KEPT, keeping the newest."""
        pixels = sum(render.image.size[0] * render.image.size[1] for render in self._renders.values())
        while pixels > _PIXELS_KEPT and len(self._renders) > 1:
            _, oldest = self._renders.popitem(last=False)
            pixels -= oldest.image.size[0] * oldest.image.size[1]

    def _want(self, job: _Job, needed: Region) -> None:
        """Renders job next, unless a render of its photo and zoom covering needed is done or under way."""
        done = self._renders.get((job.path, job.zoom))
        if done is not None and _covers(done.region, needed):
            return
        if self._running is not None:
            running = self._running[0]
            if (running.path, running.zoom) == (job.path, job.zoom) and _covers(running.region, needed):
                return
        self._wanted = job
        self._start_wanted()

    def _start_wanted(self) -> None:
        if self._running is not None or self._wanted is None:
            return
        job, self._wanted = self._wanted, None
        if self._executor is not None:
            try:
                self._running = (job, self._executor.submit(_render, job.path, job.region, job.zoom, self._size))
                return
            except BrokenProcessPool:  # the worker died while idle, such as killed for memory
                logger.error("Photo worker stopped while idle")
        self._executor = concurrent.futures.ProcessPoolExecutor(
            max_workers=1, mp_context=multiprocessing.get_context("spawn"),
            initializer=os.nice, initargs=(_WORKER_NICENESS,))
        self._running = (job, self._executor.submit(_render, job.path, job.region, job.zoom, self._size))

    def _approximation(self, path: str, zoom: int, region: Region,
                       thumbnail: Optional[Image.Image]) -> Optional[Image.Image]:
        """Scales the most magnified render of path covering region, or else its thumbnail, to zoom."""
        sources = [render for (render_path, _), render in self._renders.items()
                   if render_path == path and _covers(render.region, region)]
        if thumbnail is not None:
            sources.append(_Render(thumbnail, _FULL, 1))
        if not sources:
            return None
        return _crop(max(sources, key=lambda source: source.zoom), region, zoom)


def view_region(zoom: int, centre: Tuple[float, float], margin: float = 0.0) -> Region:
    """Returns the part of a photo shown magnified zoom times about centre, with margin views more on
    each side, cut off at the photo's edges."""
    half = (0.5 + margin) / zoom
    x, y = centre
    return max(0.0, x - half), max(0.0, y - half), min(1.0, x + half), min(1.0, y + half)


def embedded_thumbnail(path: str) -> Optional[Image.Image]:
    """Returns the thumbnail in a JPEG's EXIF segment, or None if it has none or cannot be read."""
    try:
        with open(path, "rb") as file:
            if file.read(2) != _JPEG_START:
                return None
            while True:
                marker, length = struct.unpack(">2sH", file.read(4))
                if marker == _START_OF_SCAN:
                    return None  # the image data starts: no EXIF segment before it
                if length < 2:
                    return None  # corrupt: a segment's length counts its own two bytes
                segment = file.read(length - 2)
                if marker == _EXIF_SEGMENT:
                    break
        start = segment.find(_JPEG_START)
        end = segment.find(_JPEG_END, start)
        if start < 0 or end < 0:
            return None
        with Image.open(io.BytesIO(segment[start:end + 2])) as image:
            return image.convert("RGB")
    except (OSError, struct.error, Image.DecompressionBombError):
        return None


# The worker process's photo, kept decoded at the largest scale asked of it so far: (path, image).
_decoded: Optional[Tuple[str, Image.Image]] = None


def _render(path: str, region: Region, zoom: int, size: Tuple[int, int]) -> Image.Image:
    """Runs in the worker process: returns region of path at zoom times the scale that fits it all in size."""
    global _decoded
    # The file rather than the image is closed on leaving: closing the image would free the pixels kept.
    with open(path, "rb") as file:
        image = Image.open(file)
        fitted = _fit_size(image.size, size)
        scaled = (fitted[0] * zoom, fitted[1] * zoom)  # the whole photo's size at this zoom
        if _decoded is None or _decoded[0] != path or _decoded[1].size[0] < min(image.size[0], scaled[0]):
            _decoded = None  # frees the last photo before decoding the next
            # JPEGs decode at the smallest of 1/8, 1/4, 1/2 or full scale that is still big enough.
            image.draft("RGB", scaled)
            image.load()
            # Kept as decoded where it can be: converting copies even to the same mode, which took a
            # 12 MP photo's peak from 58 MB to 104 MB on the Pi.
            _decoded = (path, image if image.mode == "RGB" else image.convert("RGB"))
    decoded = _decoded[1]
    left, top, right, bottom = region
    box = (left * decoded.size[0], top * decoded.size[1], right * decoded.size[0], bottom * decoded.size[1])
    output = (max(1, round((right - left) * scaled[0])), max(1, round((bottom - top) * scaled[1])))
    return decoded.resize(output, Image.BILINEAR, box=box)


def _forget() -> None:
    """Runs in the worker process: frees the decoded photo."""
    global _decoded
    _decoded = None


def _covers(outer: Region, inner: Region) -> bool:
    tolerance = 1e-6
    return (outer[0] <= inner[0] + tolerance and outer[1] <= inner[1] + tolerance
            and outer[2] >= inner[2] - tolerance and outer[3] >= inner[3] - tolerance)


def _crop(render: _Render, region: Region, zoom: int) -> Image.Image:
    """Returns the part of render showing region, scaled to zoom."""
    width, height = render.image.size
    left, top, right, bottom = render.region
    x_scale, y_scale = width / (right - left), height / (bottom - top)  # pixels per photo width and height
    box = ((region[0] - left) * x_scale, (region[1] - top) * y_scale,
           (region[2] - left) * x_scale, (region[3] - top) * y_scale)
    if zoom == render.zoom:
        # Whole pixels of a constant size, so panning copies them exactly rather than resampling between them.
        crop_width, crop_height = round(box[2] - box[0]), round(box[3] - box[1])
        crop_left = min(max(0, round(box[0])), width - crop_width)
        crop_top = min(max(0, round(box[1])), height - crop_height)
        return render.image.crop((crop_left, crop_top, crop_left + crop_width, crop_top + crop_height))
    factor = zoom / render.zoom
    size = (max(1, round((box[2] - box[0]) * factor)), max(1, round((box[3] - box[1]) * factor)))
    return render.image.resize(size, Image.BILINEAR, box=box)


def _fit_size(size: Tuple[int, int], box: Tuple[int, int]) -> Tuple[int, int]:
    """Returns the largest size of size's shape within box."""
    scale = min(box[0] / size[0], box[1] / size[1])
    return max(1, round(size[0] * scale)), max(1, round(size[1] * scale))


def _fit(image: Optional[Image.Image], size: Tuple[int, int]) -> Optional[Image.Image]:
    """Returns image scaled to the largest size of its shape within size."""
    if image is None:
        return None
    return image.resize(_fit_size(image.size, size), Image.BILINEAR)
