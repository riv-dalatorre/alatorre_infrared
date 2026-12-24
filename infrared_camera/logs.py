"""Log files in the checkout's logs directory, beside the journal, including errors Python only prints to stderr."""
from __future__ import annotations

import logging
import logging.handlers
import os
import subprocess
import sys
import threading
from types import TracebackType
from typing import Type

logger = logging.getLogger(__name__)

REPO_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOG_DIR = os.path.join(REPO_DIR, "logs")
_FILE_BYTES = 1000000  # a log file's size before it is rotated
_OLD_FILES = 10  # rotated files kept for each service


def start_logging(service: str) -> None:
    """Sends INFO and above to stderr, for the journal, and to LOG_DIR/<service>.log, rotated by size.

    Also logs Python warnings and uncaught exceptions, including those in C callbacks such as
    RPi.GPIO's. Threads started as LoggedThread log their own.
    """
    os.makedirs(LOG_DIR, exist_ok=True)
    file_handler = logging.handlers.RotatingFileHandler(
        os.path.join(LOG_DIR, service + ".log"), maxBytes=_FILE_BYTES, backupCount=_OLD_FILES)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        handlers=[logging.StreamHandler(), file_handler])
    logging.captureWarnings(True)
    sys.excepthook = _log_uncaught
    logger.info("Started %s, version %s", service, _version())


class LoggedThread(threading.Thread):
    """A Thread that logs an exception ending its target, which Python 3.7 only prints to stderr."""

    def run(self) -> None:
        try:
            super().run()
        except Exception:
            logger.exception("Thread %s stopped", self.name)


def _log_uncaught(kind: Type[BaseException], error: BaseException, traceback: TracebackType) -> None:
    logger.error("Uncaught exception", exc_info=(kind, error, traceback))


def _version() -> str:
    """The checked-out commit, marked "-dirty" with uncommitted changes; takes ~0.1 s on the Pi Zero."""
    try:
        result = subprocess.run(["git", "describe", "--always", "--dirty"], cwd=REPO_DIR, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, universal_newlines=True, check=False)
    except OSError:
        return "unknown"
    return result.stdout.strip() or "unknown"
