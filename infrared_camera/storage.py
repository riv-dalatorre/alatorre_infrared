"""Numbered photo and video files, finished in the background."""
from __future__ import annotations

import logging
import os
import queue
import re
import subprocess
import threading
from typing import List, NamedTuple, Optional, Set

from .logs import LoggedThread
from .settings import VIDEO_FPS

logger = logging.getLogger(__name__)

MEDIA_DIR = os.path.expanduser("~/DCIM")
_NUMBERED_FILE = re.compile(r"^AIR(\d+)\.\w+$")
_FINISHED_EXTENSIONS = (".jpg", ".png", ".mp4")  # a video's .h264 is only there until muxed, or if muxing failed
# Bytes of photos waiting to be written before saving another waits for room: a few 12 MP photos,
# of the ~140 MB of memory the Pi Zero has free.
_QUEUED_PHOTO_BYTES = 40 * 10 ** 6
# A mux is given up after _MUX_TIMEOUT plus _MUX_TIME_PER_MB for each MB of stream: about four times
# the 15 s a 13 MB stream took on the Pi.
_MUX_TIMEOUT = 60.0  # s
_MUX_TIME_PER_MB = 5.0  # s


def media_files(directory: str) -> List[str]:
    """Returns the paths of the finished photos and videos in directory, oldest (lowest number) first."""
    numbered = []
    for name in os.listdir(directory):
        match = _NUMBERED_FILE.match(name)
        if match and os.path.splitext(name)[1].lower() in _FINISHED_EXTENSIONS:
            numbered.append((int(match.group(1)), name))
    return [os.path.join(directory, name) for _, name in sorted(numbered)]


def media_name(path: str) -> str:
    """Returns what a photo or video is called: its file's name without the extension, such as AIR0012."""
    return os.path.splitext(os.path.basename(path))[0]


def stream_path(path: str) -> str:
    """Where the video saved at path is recorded as raw H.264 before save_video muxes it."""
    return os.path.splitext(path)[0] + ".h264"


class MediaStore:
    """Hands out AIR#### paths in one directory and finishes photo and video files in the background.

    Photos are written as they come, and videos muxed on a thread of their own, so a photo never
    waits for a mux, which can take minutes. Numbering continues from the highest AIR number already
    in the directory, so deleting old files never makes a new one overwrite another. What an earlier
    run left unfinished, such as by a power cut or by stopping during a mux, is finished on opening:
    partial files are deleted and streams muxed.
    """

    def __init__(self, directory: str) -> None:
        os.makedirs(directory, exist_ok=True)
        self._directory = directory
        numbers = (int(match.group(1)) for match in map(_NUMBERED_FILE.match, os.listdir(directory)) if match)
        self._last_number = max(numbers, default=0)
        self._lock = threading.Lock()
        self._pending: Set[str] = set()  # saved paths whose file has not been finished yet
        self._room = threading.Condition()  # notified as queued photos are written
        self._queued_photo_bytes = 0
        self._photos: "queue.SimpleQueue[Optional[_Job]]" = queue.SimpleQueue()
        self._videos: "queue.SimpleQueue[Optional[_Job]]" = queue.SimpleQueue()
        self.write_failed = False  # True from a failed write until the next successful one
        self._writers = [LoggedThread(target=self._finish_queued, args=(jobs,), name=name, daemon=True)
                         for jobs, name in ((self._photos, "photo-writer"), (self._videos, "video-muxer"))]
        for writer in self._writers:
            writer.start()
        self._finish_leftovers()

    def new_path(self, extension: str) -> str:
        """Returns the next unused numbered path, with `extension` given without a dot."""
        self._last_number += 1
        return os.path.join(self._directory, "AIR%04d.%s" % (self._last_number, extension))

    def save(self, path: str, data: bytes) -> None:
        """Queues data to be written to path and returns: at once, unless _QUEUED_PHOTO_BYTES of photos
        are already waiting, as when photos come faster than the card takes them; then once there is room."""
        with self._room:
            self._room.wait_for(lambda: self._queued_photo_bytes < _QUEUED_PHOTO_BYTES)
            self._queued_photo_bytes += len(data)
        self._queue(_Job(path, data))

    def save_video(self, path: str) -> None:
        """Queues muxing the raw H.264 at stream_path(path) into an MP4 file at path and returns at once.

        The stream is deleted once muxed. If muxing fails it is kept, as it still plays as raw H.264.
        """
        self._queue(_Job(path, None))

    def discard(self, path: str) -> None:
        """Deletes path, whether it is still queued or already finished."""
        with self._lock:
            if path in self._pending:
                self._pending.remove(path)
                return
        _remove(path)

    def discard_all(self) -> None:
        """Deletes every photo and video: queued, finished, or a stream left unmuxed."""
        with self._lock:
            self._pending.clear()
        for name in os.listdir(self._directory):
            if _NUMBERED_FILE.match(name):
                _remove(os.path.join(self._directory, name))

    def free_bytes(self) -> int:
        stats = os.statvfs(self._directory)
        return stats.f_bavail * stats.f_frsize

    def close(self) -> None:
        """Finishes the queued files."""
        for jobs in (self._photos, self._videos):
            jobs.put(None)
        for writer in self._writers:
            writer.join()

    def _queue(self, job: _Job) -> None:
        with self._lock:
            self._pending.add(job.path)
        (self._videos if job.data is None else self._photos).put(job)

    def _finish_leftovers(self) -> None:
        """Deletes partial files and queues muxing each stream; one with an MP4 beside it is muxed again,
        in case that MP4 was cut short."""
        for name in sorted(os.listdir(self._directory)):
            path = os.path.join(self._directory, name)
            if name.startswith("AIR") and name.endswith(".part"):
                _remove(path)
            elif _NUMBERED_FILE.match(name) and name.endswith(".h264"):
                logger.info("Muxing %s, left unmuxed by the last run", name)
                self.save_video(os.path.splitext(path)[0] + ".mp4")

    def _finish_queued(self, jobs: "queue.SimpleQueue[Optional[_Job]]") -> None:
        for job in iter(jobs.get, None):
            self._finish(job)
            if job.data is not None:
                with self._room:
                    self._queued_photo_bytes -= len(job.data)
                    self._room.notify_all()
            del job  # or the last photo's data stays in memory while waiting for the next

    def _finish(self, job: _Job) -> None:
        """Writes job's file unless it is discarded, then deletes a video's stream unless muxing failed."""
        # Written under another name first, so a half-written file never carries an AIR name.
        temporary = job.path + ".part"
        failure: Optional[Exception] = None
        with self._lock:
            discarded = job.path not in self._pending
        if not discarded:
            try:
                _write(job, temporary)
            except (OSError, subprocess.SubprocessError) as error:  # such as ffmpeg failing or timing out
                failure = error
        with self._lock:
            # Checked again: discard() may have been called while the file was being written.
            wanted = job.path in self._pending
            self._pending.discard(job.path)
            if wanted and failure is None:
                try:
                    os.replace(temporary, job.path)
                except OSError as error:
                    failure = error
        failed = wanted and failure is not None
        if failed:
            logger.error("Could not write %s: %s", job.path, failure)
            self.write_failed = True
        elif wanted:
            self.write_failed = False
        _remove(temporary)  # still there only after a failed or discarded write
        if job.data is None and not failed:
            _remove(stream_path(job.path))


class _Job(NamedTuple):
    path: str
    data: Optional[bytes]  # None for a video, muxed from its stream


def _write(job: _Job, temporary: str) -> None:
    """Writes job's file at temporary, returning once it is on the card."""
    if job.data is not None:
        with open(temporary, "wb") as file:
            file.write(job.data)
    else:
        stream = stream_path(job.path)
        # Niced so muxing, which took 7 s of the Pi Zero's CPU for a 9 s video, never slows the camera.
        subprocess.run(
            ["nice", "-n", "19", "ffmpeg", "-loglevel", "error", "-f", "h264", "-r", str(VIDEO_FPS),
             "-i", stream, "-c", "copy", "-f", "mp4", "-y", temporary],
            check=True,
            timeout=_MUX_TIMEOUT + os.path.getsize(stream) / 10 ** 6 * _MUX_TIME_PER_MB,
        )
    # ext4 can put a rename on the card before the renamed file's data, so a power cut soon after
    # would leave a short file under its AIR name.
    with open(temporary, "rb") as file:
        os.fsync(file.fileno())


def _remove(path: str) -> None:
    """Deletes path if it is there, logging rather than raising when it cannot, such as on a failing card."""
    try:
        os.remove(path)
    except FileNotFoundError:
        pass
    except OSError as error:
        logger.error("Could not delete %s: %s", path, error)
