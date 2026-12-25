"""Sync: uploading the photos and videos that Google Photos doesn't have yet."""
from __future__ import annotations

import dataclasses
import enum
import logging
import os
import threading
from typing import Callable, List, Optional, Set

from .google_photos import FileRejected, GooglePhotos, GooglePhotosError, Problem
from .logs import LoggedThread
from .storage import media_files

logger = logging.getLogger(__name__)

# In the media directory: a line "name size mtime" for each file uploaded, so that a new file reusing a deleted
# one's name, as after Delete all and a restart, is uploaded too.
_RECORD_NAME = ".google-photos-uploaded"


class SyncPhase(enum.Enum):
    IDLE = enum.auto()  # nothing asked yet
    CHECKING = enum.auto()  # finding out whether it can upload, and what is waiting
    NOT_READY = enum.auto()  # can't upload; the problem says why
    READY = enum.auto()  # can upload the files waiting, which may be none
    UPLOADING = enum.auto()
    FINISHED = enum.auto()  # uploaded them all, or stopped early with a problem


@dataclasses.dataclass(frozen=True)
class SyncStatus:
    phase: SyncPhase
    problem: Optional[Problem]  # why NOT_READY, or why FINISHED early; None otherwise
    files: int  # waiting when last checked, which uploading goes through
    uploaded: int  # of files, added to Google Photos so far
    rejected: int  # of files, refused by Google, which stay waiting
    progress: float  # fraction of the bytes of files gone through so far, 0 to 1


class Sync:
    """Uploads to Google Photos the finished photos and videos in a directory that it hasn't uploaded before.

    A check finds out whether it can and what is waiting; starting then uploads those, oldest first.
    Each runs on a thread of its own that ends with it, so nothing runs between them.
    """

    def __init__(self, directory: str, credentials_path: str) -> None:
        self._directory = directory
        self._record = os.path.join(directory, _RECORD_NAME)
        self._photos = GooglePhotos(credentials_path)
        self._lock = threading.Lock()  # guards the fields below, which the check and upload threads change
        self._phase = SyncPhase.IDLE
        self._problem: Optional[Problem] = None
        self._waiting: List[str] = []  # paths, oldest first
        self._uploaded = 0
        self._rejected = 0
        self._bytes_waiting = 0
        self._bytes_done = 0  # of the files gone through
        self._file_sent = 0  # bytes of the file being uploaded

    def check(self) -> None:
        """Starts finding out whether it can upload and what is waiting, unless a check or upload is under way."""
        with self._lock:
            if self._phase in (SyncPhase.CHECKING, SyncPhase.UPLOADING):
                return
            self._phase = SyncPhase.CHECKING
            self._problem = None
            self._waiting = []
            self._uploaded = self._rejected = 0
            self._bytes_waiting = self._bytes_done = self._file_sent = 0
        LoggedThread(target=self._run, args=(self._check, SyncPhase.NOT_READY), name="sync-check", daemon=True).start()

    def start(self) -> None:
        """Starts uploading the files the last check found waiting, if it found any."""
        with self._lock:
            if self._phase is not SyncPhase.READY or not self._waiting:
                return
            self._phase = SyncPhase.UPLOADING
        LoggedThread(target=self._run, args=(self._upload, SyncPhase.FINISHED), name="sync-upload", daemon=True).start()

    def status(self) -> SyncStatus:
        with self._lock:
            sent = self._bytes_done + self._file_sent
            return SyncStatus(
                phase=self._phase,
                problem=self._problem,
                files=len(self._waiting),
                uploaded=self._uploaded,
                rejected=self._rejected,
                progress=sent / self._bytes_waiting if self._bytes_waiting else 0.0,
            )

    def _run(self, job: Callable[[], None], failed_phase: SyncPhase) -> None:
        try:
            job()
        except Exception:  # such as a full card, or a reply Google never documented: ended so the screen isn't stuck
            logger.exception("Sync failed")
            self._end(failed_phase, Problem.ERROR)

    def _check(self) -> None:
        try:
            self._photos.connect()
        except GooglePhotosError as error:
            logger.warning("Can't sync: %s", error)
            self._end(SyncPhase.NOT_READY, error.problem)
            return
        uploaded = self._read_record()
        files = media_files(self._directory)
        waiting = [path for path in files if _record_line(path) not in uploaded]
        size = sum(os.path.getsize(path) for path in waiting)
        logger.info("Sync: %d of %d files waiting, %.1f MB", len(waiting), len(files), size / 10 ** 6)
        with self._lock:
            self._waiting = waiting
            self._bytes_waiting = size
            self._phase = SyncPhase.READY

    def _upload(self) -> None:
        for path in self._waiting:
            size = os.path.getsize(path)
            try:
                self._upload_file(path)
            except GooglePhotosError as error:
                logger.error("Sync stopped at %s: %s", os.path.basename(path), error)
                self._end(SyncPhase.FINISHED, error.problem)
                return
            with self._lock:
                self._bytes_done += size
                self._file_sent = 0
        status = self.status()
        logger.info("Sync finished: %d uploaded, %d rejected", status.uploaded, status.rejected)
        self._end(SyncPhase.FINISHED, None)

    def _upload_file(self, path: str) -> None:
        """Uploads path and records it, or counts it rejected; raises GooglePhotosError when uploading can't go on."""
        line = _record_line(path)
        try:
            self._photos.upload(path, self._file_sending)
        except FileRejected as error:
            logger.error("Google Photos rejected %s, which stays waiting: %s", os.path.basename(path), error)
            with self._lock:
                self._rejected += 1
            return
        self._add_to_record(line)
        logger.info("Uploaded %s", os.path.basename(path))
        with self._lock:
            self._uploaded += 1

    def _file_sending(self, sent: int) -> None:
        with self._lock:
            self._file_sent = sent

    def _end(self, phase: SyncPhase, problem: Optional[Problem]) -> None:
        with self._lock:
            self._phase = phase
            self._problem = problem

    def _read_record(self) -> Set[str]:
        try:
            with open(self._record) as file:
                return set(file.read().splitlines())
        except FileNotFoundError:
            return set()

    def _add_to_record(self, line: str) -> None:
        with open(self._record, "a") as file:
            file.write(line + "\n")
            file.flush()
            os.fsync(file.fileno())


def _record_line(path: str) -> str:
    """Identifies the file at path in the record of uploads: by name, size and modification time."""
    stat = os.stat(path)
    return "%s %d %d" % (os.path.basename(path), stat.st_size, stat.st_mtime)
