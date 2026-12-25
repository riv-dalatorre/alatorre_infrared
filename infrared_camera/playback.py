"""Playback: browsing the photos and videos taken, magnifying photos and playing videos on the screen."""
from __future__ import annotations

import collections
import enum
import logging
import os
from typing import List, Optional, OrderedDict, Set, Tuple

import numpy
from PIL import Image

from .animation import Tween
from .link import PREVIEW_BOX
from .mp4 import Mp4Error
from .photo_loader import CENTRE, PhotoLoader, view_region
from .screen import PlaybackSlide, PlaybackView
from .storage import media_files
from .video_player import VideoPlayer

logger = logging.getLogger(__name__)

PHOTO_ZOOMS = (1, 2, 4, 8, 16, 32)  # 32 is about one pixel of a 12 MP photo to each on the screen
_PAN_STEP = 0.25  # of the view's width or height panned a detent
_SLIDE_TIME = 0.18  # s a photo takes to slide into place
_STILLS_KEPT = 64  # videos' stills kept for browsing past them, about 20 kB each


class _Mode(enum.Enum):
    BROWSE = enum.auto()  # turning moves between files
    PHOTO = enum.auto()  # turning magnifies or pans, pressing switches between them
    VIDEO = enum.auto()  # pressing plays and pauses, turning steps through frames


class _Turning(enum.Enum):
    """What turning does to a photo, in the order pressing goes through them; values are labels."""

    ZOOM = "Zoom"
    PAN_X = "Pan X"
    PAN_Y = "Pan Y"


class Playback:
    """Shows the photos and videos in a directory, newest first, until closed.

    view() draws nothing itself but starts loading whatever the view it returns shows.
    """

    def __init__(self, directory: str) -> None:
        self._directory = directory
        self._files: List[str] = []  # oldest first, as listed when opened
        self._scroll = Tween(0, _SLIDE_TIME)  # target: the selected file's index
        self._mode = _Mode.BROWSE
        self._zoom_index = 0
        self._turning = _Turning.ZOOM  # only ever ZOOM at 1x, where there is nothing to pan
        self._centre = CENTRE  # of the photo's view, in fractions of its width and height
        self._photos = PhotoLoader(PREVIEW_BOX)
        self._player: Optional[VideoPlayer] = None  # the selected video's, from when browsing stops on it
        self._player_path = ""
        self._video_stills: OrderedDict[str, Image.Image] = collections.OrderedDict()  # the frame last shown of each
        self._still_frame: Optional[numpy.ndarray] = None  # the player's frame its video's still was made from
        self._unplayable: Set[str] = set()
        self._loading = False  # the last view had something on its way

    def open(self) -> None:
        self._files = media_files(self._directory)
        self._scroll.jump(max(0, len(self._files) - 1))
        self._mode = _Mode.BROWSE
        logger.info("Playback opened, %d files", len(self._files))

    def close(self) -> None:
        """Stops any video and frees the memory photos take."""
        self._close_player()
        self._photos.release()
        self._video_stills.clear()
        self._unplayable.clear()
        self._files = []

    def shutdown(self) -> None:
        """Stops any video and ends the photo worker, waiting for any render under way (up to ~15 s)."""
        self._close_player()
        self._photos.close()

    @property
    def playing(self) -> bool:
        return self._mode is _Mode.VIDEO and self._player is not None and self._player.playing

    @property
    def finished_at(self) -> float:
        """time.monotonic() when a video last played to its end."""
        return self._player.finished_at if self._player is not None else float("-inf")

    def moving(self, now: float) -> bool:
        return self._scroll.moving(now) or self.playing

    def loading(self) -> bool:
        """Whether the last view had a sharper photo or a video frame on its way."""
        return self._loading

    def selected(self) -> Optional[str]:
        """Returns the path of the file shown, or None when there are none."""
        if not self._files:
            return None
        return self._files[round(self._scroll.target)]

    def turn(self, detents: int, now: float) -> None:
        if self._mode is _Mode.BROWSE:
            self._scroll.set(max(0, min(len(self._files) - 1, self._scroll.target + detents)), now)
        elif self._mode is _Mode.PHOTO:
            self._turn_photo(detents)
        elif self._player is not None:
            self._player.step(detents)

    def press(self, now: float, recording: bool) -> bool:
        """Acts on a short press; returns False if that leaves playback.

        Browsing, it opens the selected photo or plays the selected video, unless recording, which the
        GPU must not be slowed down for. On a magnified photo it switches turning between magnifying,
        panning across and panning down; at 1x it goes back. It plays or pauses a video.
        """
        if self._mode is _Mode.BROWSE:
            path = self.selected()
            if path is None:
                return False
            if not _is_video(path):
                logger.info("Opened %s", os.path.basename(path))
                self._mode = _Mode.PHOTO
                self._zoom_index = 0
                self._turning = _Turning.ZOOM
                self._centre = CENTRE
            elif not recording and path not in self._unplayable:
                player = self._player_for(path)
                if player is not None and not player.failed:
                    self._mode = _Mode.VIDEO
                    self._toggle_video(now)
        elif self._mode is _Mode.PHOTO:
            if PHOTO_ZOOMS[self._zoom_index] == 1:
                logger.info("Back to browsing")
                self._mode = _Mode.BROWSE
            else:
                self._turning = _next_turning(self._turning)
                logger.info("Turning: %s at %dx", self._turning.value, PHOTO_ZOOMS[self._zoom_index])
        elif self._player is not None:
            self._toggle_video(now)
        return True

    def back(self) -> bool:
        """Acts on a long press: goes back from a photo or video to browsing; returns False if already browsing."""
        if self._mode is _Mode.BROWSE:
            return False
        logger.info("Back to browsing")
        self.pause()
        self._mode = _Mode.BROWSE
        return True

    def pause(self) -> None:
        if self.playing:
            self._player.step(0)

    def remove_selected(self) -> None:
        """Takes the file shown out of the list, as it is being deleted, and goes back to browsing the next older one."""
        index = round(self._scroll.target)
        path = self._files.pop(index)
        if path == self._player_path:
            self._close_player()
        self._video_stills.pop(path, None)
        self._scroll.jump(max(0, index - 1))
        self._mode = _Mode.BROWSE

    def view(self, now: float, recording: bool) -> PlaybackView:
        """Returns what to show now, without the hold and gesture progress or the spinner step, which are the caller's."""
        path = self.selected()
        if path is None:
            self._loading = False
            return PlaybackView(slides=[], title="Playback", detail="No files", value="", value_icon="card",
                                progress=None, region=None, notice="", hints=[("hold", "Exit")], loading=False)
        if self._mode is _Mode.PHOTO:
            view = self._photo_view(path)
        elif self._mode is _Mode.VIDEO and self._player is not None:
            view = self._video_view(path, now)
        else:
            view = self._browse_view(path, now, recording)
        self._loading = view.loading
        return view

    def _toggle_video(self, now: float) -> None:
        player = self._player
        player.toggle(now)
        logger.info("%s %s at %s", "Playing" if player.playing else "Paused", os.path.basename(self._player_path),
                    _time_label(player.position / player.frame_rate, tenths=True))

    def _turn_photo(self, detents: int) -> None:
        if self._turning is _Turning.ZOOM:
            self._zoom_index = max(0, min(len(PHOTO_ZOOMS) - 1, self._zoom_index + detents))
        else:
            step = detents * _PAN_STEP / PHOTO_ZOOMS[self._zoom_index]
            x, y = self._centre
            self._centre = (x + step, y) if self._turning is _Turning.PAN_X else (x, y + step)
        # Kept where the view stays within the photo, so panning past an edge is not undone by turning back.
        half = 0.5 / PHOTO_ZOOMS[self._zoom_index]
        self._centre = tuple(min(1 - half, max(half, value)) for value in self._centre)

    def _browse_view(self, path: str, now: float, recording: bool) -> PlaybackView:
        position = self._scroll.value(now)
        settled = not self._scroll.moving(now)
        if _is_video(path) and settled and not recording:
            self._player_for(path)
        elif self._player is not None and (self._player_path != path or recording):
            self._close_player()
        slides = []
        loading = False
        for index in range(int(position) - 1, int(position) + 3):
            offset = index - position
            if 0 <= index < len(self._files) and abs(offset) < 1:
                image, slide_loading = self._still(self._files[index], settled and self._files[index] == path, now)
                loading = loading or slide_loading
                slides.append(PlaybackSlide(offset, image, _is_video(self._files[index])))
        video = _is_video(path)
        notice = ""
        if video and recording:
            notice = "Recording"
        elif path in self._unplayable or (self._player is not None and self._player.failed):
            notice = "Can't play"
        hints: List[Tuple[str, str]] = [("turn", "Browse")]
        if not notice:
            hints.append(("press", "Play" if video else "Open"))
        hints.append(("hold", "Exit"))
        return PlaybackView(slides=slides, title=_title(path),
                            detail="%d/%d" % (round(self._scroll.target) + 1, len(self._files)), value="",
                            value_icon="video" if video else "camera", progress=None, region=None, notice=notice,
                            hints=hints, loading=loading)

    def _photo_view(self, path: str) -> PlaybackView:
        zoom = PHOTO_ZOOMS[self._zoom_index]
        image, loading = self._photos.view(path, zoom, self._centre)
        notice = "Can't open" if image is None and not loading else ""
        press = "Back" if zoom == 1 else _next_turning(self._turning).value
        return PlaybackView(slides=[PlaybackSlide(0.0, image, False)], title=_title(path), detail="Zoom",
                            value="%dx" % zoom, value_icon="", progress=None,
                            region=None if zoom == 1 else view_region(zoom, self._centre), notice=notice,
                            hints=[("turn", self._turning.value), ("press", press), ("hold", "Back")], loading=loading)

    def _video_view(self, path: str, now: float) -> PlaybackView:
        player = self._player
        frame = player.frame(now)
        image = None if frame is None else Image.fromarray(frame)
        last = max(1, player.frame_count - 1)
        hints = [("turn", "Frame"), ("press", "Pause" if player.playing else "Play"), ("hold", "Back")]
        return PlaybackView(slides=[PlaybackSlide(0.0, image, True)], title=_title(path),
                            detail="of %s" % _time_label(player.frame_count / player.frame_rate, tenths=False),
                            # Tenths only when paused: a label changing every frame costs a text render each.
                            value=_time_label(player.position / player.frame_rate, tenths=not player.playing),
                            value_icon="play" if player.playing else "pause", progress=player.position / last,
                            region=None, notice="Can't play" if player.failed else "", hints=hints,
                            loading=player.waiting)

    def _still(self, path: str, selected: bool, now: float) -> Tuple[Optional[Image.Image], bool]:
        """Returns path's picture for browsing, and whether a better one is on its way.

        Only the selected photo, once browsing stops on it, is rendered sharper than its thumbnail.
        """
        if not _is_video(path):
            if selected:
                return self._photos.view(path, 1, CENTRE)
            return self._photos.thumbnail(path), False
        if selected and self._player is not None and self._player_path == path and not self._player.failed:
            frame = self._player.frame(now)
            if frame is not None and frame is not self._still_frame:
                self._still_frame = frame
                self._keep_still(path, Image.fromarray(frame))
            return self._video_stills.get(path), frame is None
        return self._video_stills.get(path), False

    def _keep_still(self, path: str, image: Image.Image) -> None:
        self._video_stills[path] = image
        self._video_stills.move_to_end(path)
        if len(self._video_stills) > _STILLS_KEPT:
            self._video_stills.popitem(last=False)

    def _player_for(self, path: str) -> Optional[VideoPlayer]:
        """Returns the player for path, opening it, or None if the file cannot be read."""
        if self._player is not None and self._player_path == path:
            return self._player
        self._close_player()
        if path in self._unplayable:
            return None
        try:
            self._player = VideoPlayer(path, PREVIEW_BOX)
            self._player_path = path
        except (Mp4Error, OSError) as error:
            logger.warning("Cannot play %s: %s", path, error)
            self._unplayable.add(path)
        return self._player

    def _close_player(self) -> None:
        if self._player is not None:
            self._player.close()
            self._player = None
            self._player_path = ""
            self._still_frame = None


def _next_turning(turning: _Turning) -> _Turning:
    members = list(_Turning)
    return members[(members.index(turning) + 1) % len(members)]


def _is_video(path: str) -> bool:
    return path.lower().endswith(".mp4")


def _title(path: str) -> str:
    return os.path.splitext(os.path.basename(path))[0]


def _time_label(seconds: float, tenths: bool) -> str:
    """Returns seconds as m:ss, or m:ss.t with tenths."""
    whole = int(seconds)
    label = "%d:%02d" % (whole // 60, whole % 60)
    return label + ".%d" % int((seconds - whole) * 10) if tenths else label
