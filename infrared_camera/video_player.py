"""Plays the camera's videos at screen size: play, pause and step frame by frame."""
from __future__ import annotations

import logging
import threading
from typing import Dict, Optional, Tuple

import numpy

from .logs import LoggedThread
from .mp4 import Mp4Video

logger = logging.getLogger(__name__)

_AHEAD = 15  # frames decoded ahead of the shown one
_BEHIND = 300  # decoded frames kept behind the shown one, so stepping back through them is instant (~6 MB)
_SEEK_AHEAD = 90  # frames: needed further ahead than this, decoding restarts at a keyframe rather than catch up
_FEED_WAIT = 0.1  # s the GPU feeder waits for room before checking whether it has been stopped
_PRUNE_EVERY = 30  # frames stored between prunings of the cache
_LATE = 6  # frames the shown one may trail the one due before it counts as waiting: decoding lags a few


class VideoPlayer:
    """Plays one MP4 video at the largest size of its shape within box, starting paused on its first frame.

    Frames decode on background threads. Until the frame at `position` has decoded, `frame` returns
    the latest one before it that has. Raises mp4.Mp4Error or OSError if the file cannot be read;
    `failed` turns True if the GPU cannot decode it.
    """

    def __init__(self, path: str, box: Tuple[int, int]) -> None:
        self._video = Mp4Video(path)
        width, height = self._video.size
        scale = min(box[0] / width, box[1] / height)
        self.size = (round(width * scale), round(height * scale))
        self.frame_count = self._video.frame_count
        self.frame_rate = self._video.frame_rate
        self.finished_at = float("-inf")  # time.monotonic() when playing last reached the end
        self.failed = False
        self._changed = threading.Condition()
        self._position = 0
        self._playing_since: Optional[Tuple[float, int]] = None  # (time, position) playing started; None when paused
        self._frames: Dict[int, numpy.ndarray] = {}
        self._run: Optional[_Run] = None
        self._closed = False
        # Not a daemon, so the UI's exit waits for it to close the GPU decoder rather than cutting it off.
        self._thread = LoggedThread(target=self._decode, name="video-decoder")
        self._thread.start()

    @property
    def position(self) -> int:
        return self._position

    @property
    def playing(self) -> bool:
        return self._playing_since is not None

    @property
    def waiting(self) -> bool:
        """Whether the frame shown is noticeably behind the one due, such as after a jump."""
        with self._changed:
            shown = self._shown_index()
        return not self.failed and (shown is None or self._position - shown > _LATE)

    def toggle(self, now: float) -> None:
        """Pauses, or plays from the current frame; from the start again if at the end. Once failed, it stays paused."""
        if self.playing or self.failed:
            self._playing_since = None
            return
        if self._position >= self.frame_count - 1:
            self._move_to(0)
        self._playing_since = (now, self._position)

    def step(self, frames: int) -> None:
        """Pauses and moves by frames, forwards when positive, stopping at either end."""
        self._playing_since = None
        self._move_to(max(0, min(self.frame_count - 1, self._position + frames)))

    def frame(self, now: float) -> Optional[numpy.ndarray]:
        """Moves on to the frame due now when playing, and returns the latest decoded frame up to it.

        Playing holds while `waiting`, such as while the decoder starts, so it never skips frames it has
        not shown, and stops if decoding fails.
        """
        if self.failed:
            self._playing_since = None
        elif self._playing_since is not None and self.waiting:
            self._playing_since = (now, self._position)
        elif self._playing_since is not None:
            started, start_position = self._playing_since
            due = start_position + int((now - started) * self.frame_rate)
            if due >= self.frame_count - 1:
                due = self.frame_count - 1
                self._playing_since = None
                self.finished_at = now
            self._move_to(due)
        with self._changed:
            shown = self._shown_index()
            return None if shown is None else self._frames[shown]

    def close(self) -> None:
        """Stops decoding and returns at once; the decoder thread then closes the GPU decoder and the file.

        Waiting for it took seconds while the thread still imported picamera, on the first video after boot.
        """
        with self._changed:
            self._closed = True
            self._changed.notify_all()

    def _shown_index(self) -> Optional[int]:
        """The latest decoded frame up to position; call holding self._changed."""
        if self._position in self._frames:
            return self._position
        return max((index for index in self._frames if index <= self._position), default=None)

    def _move_to(self, position: int) -> None:
        with self._changed:
            if position != self._position:
                self._position = position
                self._changed.notify_all()

    def _decode(self) -> None:
        """Keeps a GPU decoder running from the keyframe before the frame needed, restarting it on a jump."""
        try:
            from .gpu_video import GpuDecoder  # slow: imports picamera
            while True:
                with self._changed:
                    self._changed.wait_for(lambda: self._closed or self.failed or self._position not in self._frames)
                    if self._closed or self.failed:
                        return
                    run = _Run(self._video.keyframe_before(self._position))
                    self._run = run
                decoder = GpuDecoder(self._video, run.start, self.size,
                                     lambda index, rgb, run=run: self._store(run, index, rgb),
                                     lambda index, run=run: self._may_feed(run, index), self._fail)
                try:
                    with self._changed:
                        self._changed.wait_for(lambda: self._closed or self.failed or self._stale(run))
                finally:
                    decoder.close()
        except Exception:
            logger.exception("Cannot decode video")
            self._fail()
        finally:
            self._video.close()

    def _fail(self) -> None:
        with self._changed:
            self.failed = True
            self._changed.notify_all()

    def _stale(self, run: _Run) -> bool:
        """Whether run can no longer bring the frame at position in reasonable time."""
        position = self._position
        if position in self._frames:
            return False
        return position < run.start or position < run.next_output or position > run.next_output + _SEEK_AHEAD

    def _may_feed(self, run: _Run, index: int) -> bool:
        with self._changed:
            if index > self._position + _AHEAD:
                self._changed.wait(_FEED_WAIT)
            return run is self._run and not self._closed and index <= self._position + _AHEAD

    def _store(self, run: _Run, index: int, rgb: numpy.ndarray) -> None:
        with self._changed:
            run.next_output = max(run.next_output, index + 1)
            self._frames[index] = rgb
            if len(self._frames) > _BEHIND + _AHEAD + _PRUNE_EVERY:  # pruned in batches: a scan costs ~1 ms
                for old in [key for key in self._frames if abs(key - self._position) > _BEHIND]:
                    del self._frames[old]
            self._changed.notify_all()


class _Run:
    """One stretch of decoding from a keyframe."""

    def __init__(self, start: int) -> None:
        self.start = start
        self.next_output = start  # the frame after the last one decoded
