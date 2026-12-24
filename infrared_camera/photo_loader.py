"""Photos at screen size, magnified about their centre: an embedded thumbnail at once, then a sharp render.

Decoding is slow on a Pi Zero (a 12 MP JPEG takes 1.3 s at the 1/8 scale enough for the screen and 6.5 s
in full, a PNG 9 s), so it runs in a background process at low priority, where it never delays a capture.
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
from typing import Optional, OrderedDict, Set, Tuple

from PIL import Image

logger = logging.getLogger(__name__)

_WORKER_NICENESS = 10  # added to the UI's
_RENDERS_KEPT = 64  # renders cached for going back to, about 25 kB each
_EXIF_SEGMENT = b"\xff\xe1"
_START_OF_SCAN = b"\xff\xda"
_JPEG_START = b"\xff\xd8"
_JPEG_END = b"\xff\xd9"

_Key = Tuple[str, int]  # (path, magnification)


class PhotoLoader:
    """Renders photos to fit `size`, magnified about their centre by whole-number factors.

    A worker process starts on first use, taking a few seconds (0.7 s of it blocking the caller); close() ends it.
    """

    def __init__(self, size: Tuple[int, int]) -> None:
        self._size = size
        self._executor: Optional[concurrent.futures.ProcessPoolExecutor] = None
        self._running: Optional[Tuple[_Key, concurrent.futures.Future]] = None
        self._wanted: Optional[_Key] = None  # the latest render asked for and not yet started
        self._renders: OrderedDict[_Key, Image.Image] = collections.OrderedDict()
        self._failed: Set[str] = set()
        self._thumbnails: OrderedDict[str, Optional[Image.Image]] = collections.OrderedDict()
        self._sharp_thumbnails: Set[str] = set()  # paths whose thumbnail is as sharp as a render

    def view(self, path: str, zoom: int) -> Tuple[Optional[Image.Image], bool]:
        """Returns the best image of path at zoom there is now, and whether a sharper one is on its way.

        Until the render is done the image is a magnified lower-resolution one, or None if there is
        nothing yet. A photo that cannot be decoded stays at its thumbnail, or None.
        """
        self._collect()
        key = (path, zoom)
        if key in self._renders:
            self._renders.move_to_end(key)
            return self._renders[key], False
        thumbnail = self.thumbnail(path)
        if zoom == 1 and path in self._sharp_thumbnails:
            return thumbnail, False
        if path in self._failed:
            return thumbnail, False
        if self._running is None or self._running[0] != key:
            self._wanted = key
            self._start_wanted()
        return self._approximation(path, zoom, thumbnail), True

    def thumbnail(self, path: str) -> Optional[Image.Image]:
        """Returns the thumbnail embedded in a JPEG, fitted to the size, or None if there is none."""
        if path not in self._thumbnails:
            thumbnail = embedded_thumbnail(path)
            if thumbnail is not None and thumbnail.size[0] >= self._size[0]:
                self._sharp_thumbnails.add(path)  # the camera embeds ones bigger than the screen; old photos have smaller
            self._thumbnails[path] = _fit(thumbnail, self._size)
            if len(self._thumbnails) > _RENDERS_KEPT:
                self._sharp_thumbnails.discard(self._thumbnails.popitem(last=False)[0])
        return self._thumbnails[path]

    def release(self) -> None:
        """Frees the memory photos take, keeping the worker process, which takes seconds to start, for next time."""
        self._renders.clear()
        self._thumbnails.clear()
        self._sharp_thumbnails.clear()
        self._failed.clear()
        self._wanted = None
        if self._executor is not None:
            self._executor.submit(_forget)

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
        (path, zoom), future = self._running
        self._running = None
        try:
            self._renders[(path, zoom)] = future.result()
            if len(self._renders) > _RENDERS_KEPT:
                self._renders.popitem(last=False)
        except BrokenProcessPool:
            logger.error("Photo worker stopped while rendering %s", path)
            self._executor = None  # started again for the next render
        except (OSError, ValueError, MemoryError) as error:
            logger.warning("Cannot render %s: %s", path, error)
            self._failed.add(path)
        self._start_wanted()

    def _start_wanted(self) -> None:
        if self._running is not None or self._wanted is None:
            return
        key, self._wanted = self._wanted, None
        if self._executor is None:
            self._executor = concurrent.futures.ProcessPoolExecutor(
                max_workers=1, mp_context=multiprocessing.get_context("spawn"),
                initializer=os.nice, initargs=(_WORKER_NICENESS,))
        self._running = (key, self._executor.submit(_render, key[0], key[1], self._size))

    def _approximation(self, path: str, zoom: int, thumbnail: Optional[Image.Image]) -> Optional[Image.Image]:
        """Magnifies the most magnified render of path short of zoom, or else its thumbnail."""
        renders = [(key[1], image) for key, image in self._renders.items() if key[0] == path and key[1] < zoom]
        rendered_zoom, image = max(renders, key=lambda render: render[0], default=(1, thumbnail))
        if image is None:
            return None
        return _magnify(image, zoom / rendered_zoom, image.size)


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
                segment = file.read(length - 2)
                if marker == _EXIF_SEGMENT:
                    break
        start = segment.find(_JPEG_START)
        end = segment.find(_JPEG_END, start)
        if start < 0 or end < 0:
            return None
        with Image.open(io.BytesIO(segment[start:end + 2])) as image:
            return image.convert("RGB")
    except (OSError, struct.error):
        return None


# The worker process's photo, kept decoded at the largest scale asked of it so far: (path, image).
_decoded: Optional[Tuple[str, Image.Image]] = None


def _render(path: str, zoom: int, size: Tuple[int, int]) -> Image.Image:
    """Runs in the worker process: returns path magnified zoom times about its centre, fitted to size."""
    global _decoded
    with Image.open(path) as image:
        full_width, full_height = image.size
        needed_width = min(full_width, size[0] * zoom)
        if _decoded is None or _decoded[0] != path or _decoded[1].size[0] < needed_width:
            _decoded = None  # frees the last photo before decoding the next
            # JPEGs decode at the smallest of 1/8, 1/4, 1/2 or full scale that is still big enough.
            image.draft("RGB", (size[0] * zoom, size[1] * zoom))
            _decoded = (path, image.convert("RGB"))
    return _fit(_magnify(_decoded[1], zoom, _decoded[1].size), size)


def _forget() -> None:
    """Runs in the worker process: frees the decoded photo."""
    global _decoded
    _decoded = None


def _magnify(image: Image.Image, factor: float, size: Tuple[int, int]) -> Image.Image:
    """Returns the centre 1/factor of image, scaled to size."""
    width, height = image.size
    crop_width, crop_height = width / factor, height / factor
    left, top = (width - crop_width) / 2, (height - crop_height) / 2
    box = (round(left), round(top), round(left + crop_width), round(top + crop_height))
    return image.resize(size, Image.BILINEAR, box=box)


def _fit(image: Optional[Image.Image], size: Tuple[int, int]) -> Optional[Image.Image]:
    """Returns image scaled to the largest size of its shape within size."""
    if image is None:
        return None
    scale = min(size[0] / image.size[0], size[1] / image.size[1])
    return image.resize((max(1, round(image.size[0] * scale)), max(1, round(image.size[1] * scale))), Image.BILINEAR)
