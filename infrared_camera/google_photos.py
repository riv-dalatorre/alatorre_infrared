"""Adding photos and videos to a Google Photos library through its Library API.

Uses only the standard library, so authorize_google_photos runs on any computer with Python 3.
"""
from __future__ import annotations

import enum
import json
import logging
import os
import time
import urllib.parse
from typing import Any, BinaryIO, Callable, Dict, Optional

logger = logging.getLogger(__name__)

# Written by authorize_google_photos: the OAuth client's ID and secret and the refresh token it was given.
CREDENTIALS_PATH = os.path.expanduser("~/.config/infrared-camera/google-photos.json")
# Uploading to the library, and nothing else: no reading or deleting what is there.
SCOPE = "https://www.googleapis.com/auth/photoslibrary.appendonly"
ALBUM_TITLE = "infrared"  # of the album uploads also go into
TOKEN_URL = "https://oauth2.googleapis.com/token"
_UPLOAD_URL = "https://photoslibrary.googleapis.com/v1/uploads"
_CREATE_URL = "https://photoslibrary.googleapis.com/v1/mediaItems:batchCreate"
_ALBUMS_URL = "https://photoslibrary.googleapis.com/v1/albums"
# The album's id, beside the credentials file so that authorizing again keeps uploading into the same album.
_ALBUM_FILE = "google-photos-album"
# The message batchCreate's HTTP 400 carries for an album id Google doesn't know; measured, as it isn't documented.
_UNKNOWN_ALBUM = "Invalid album ID."
_WIFI_STATE = "/sys/class/net/wlan0/operstate"  # "up" while connected to a network
_CREDENTIAL_KEYS = ("client_id", "client_secret", "refresh_token")
_MIME_TYPES = {".jpg": "image/jpeg", ".png": "image/png", ".mp4": "video/mp4"}
_TIMEOUT = 60.0  # s a request waits for the network before failing
_ATTEMPTS = 3  # tries at a file through network failures and Google being busy
_RETRY_DELAY = 30.0  # s between tries; Google asks for at least 30 s after it answers 429
_EXPIRY_MARGIN = 60.0  # s before an access token expires that a new one is fetched


class Problem(enum.Enum):
    """Why uploading can't start or go on."""

    NOT_SET_UP = enum.auto()  # no credentials: authorize_google_photos has not been run
    SETUP_INVALID = enum.auto()  # unreadable credentials, an unknown client, or the API not enabled for it
    NO_WIFI = enum.auto()
    OFFLINE = enum.auto()  # on Wi-Fi, but Google can't be reached
    ACCESS_EXPIRED = enum.auto()  # the authorization was revoked, or went unused for six months
    REFUSED = enum.auto()  # Google kept answering with errors, such as when busy or over its quota
    ERROR = enum.auto()  # anything unforeseen, which the log describes


class GooglePhotosError(Exception):
    """Uploading can't start or go on; problem says why."""

    def __init__(self, problem: Problem, detail: str) -> None:
        super().__init__("%s: %s" % (problem.name, detail))
        self.problem = problem


class FileRejected(Exception):
    """Google won't take one file, though it may take others."""


class GooglePhotos:
    """The library of the Google account authorized for this camera, to add photos and videos to."""

    def __init__(self, credentials_path: str) -> None:
        self._credentials_path = credentials_path
        self._album_path = os.path.join(os.path.dirname(credentials_path), _ALBUM_FILE)
        self._album_id = ""  # "" until read from _album_path or made
        self._access_token = ""
        self._expires_at = float("-inf")  # time.monotonic() when _access_token stops working

    def connect(self) -> None:
        """Checks that uploading can start: the credentials are there, the Wi-Fi is up and Google accepts them.

        Raises GooglePhotosError saying what is wrong.
        """
        self._credentials()
        if not _wifi_connected():
            raise GooglePhotosError(Problem.NO_WIFI, "%s is not up" % _WIFI_STATE)
        self._refresh()

    def upload(self, path: str, sent: Callable[[int], None]) -> None:
        """Adds the photo or video at path to the library and to its ALBUM_TITLE album, which is made when there is
        none, calling sent with how many of its bytes have gone so far.

        Tries again through network failures and Google being busy, for up to _ATTEMPTS tries.
        Raises FileRejected when Google won't take this file, and GooglePhotosError when uploading can't go on.
        """
        for attempt in range(1, _ATTEMPTS + 1):
            try:
                self._upload_once(path, sent)
                return
            except _TransientError as error:
                if attempt == _ATTEMPTS:
                    raise
                logger.warning("Uploading %s failed, trying again in %d s: %s",
                               os.path.basename(path), _RETRY_DELAY, error)
            time.sleep(_RETRY_DELAY)

    def _upload_once(self, path: str, sent: Callable[[int], None]) -> None:
        """Sends the file's bytes, then creates a media item from them, as the Library API takes uploads."""
        name = os.path.basename(path)
        with open(path, "rb") as file:
            headers = {
                "Content-Type": "application/octet-stream",
                "Content-Length": str(os.fstat(file.fileno()).st_size),
                "X-Goog-Upload-Content-Type": _MIME_TYPES[os.path.splitext(name)[1].lower()],
                "X-Goog-Upload-Protocol": "raw",
            }
            upload_token = self._post_authorized(_UPLOAD_URL, _ReportingReader(file, sent), headers).decode()
        try:
            self._create_item(name, upload_token)
        except _UnknownAlbum as error:  # deleted in Google Photos, or made for another account
            logger.warning("Making another %s album: %s", ALBUM_TITLE, error)
            self._make_album()
            self._create_item(name, upload_token)

    def _create_item(self, name: str, upload_token: str) -> None:
        """Creates a media item called name in the library and the album from uploaded bytes.

        Raises FileRejected when Google won't, and _UnknownAlbum when it doesn't know the album.
        """
        item = {"simpleMediaItem": {"fileName": name, "uploadToken": upload_token}}
        body = json.dumps({"albumId": self._album(), "newMediaItems": [item]}).encode()
        reply = json.loads(self._post_authorized(_CREATE_URL, body, {"Content-Type": "application/json"}))
        status = reply["newMediaItemResults"][0]["status"]
        if status.get("code", 0):
            raise FileRejected("media item not created: %s" % status)

    def _album(self) -> str:
        """Returns the id of the album uploads go into, making the album when there is none yet."""
        if not self._album_id:
            try:
                with open(self._album_path) as file:
                    self._album_id = file.read().strip()
            except FileNotFoundError:
                pass
        if not self._album_id:
            self._make_album()
        return self._album_id

    def _make_album(self) -> None:
        """Creates an ALBUM_TITLE album and keeps its id for later uploads, in this run and the next."""
        body = json.dumps({"album": {"title": ALBUM_TITLE}}).encode()
        reply = json.loads(self._post_authorized(_ALBUMS_URL, body, {"Content-Type": "application/json"}))
        self._album_id = reply["id"]
        _replace_file(self._album_path, self._album_id)
        logger.info("Made the %s album in Google Photos", ALBUM_TITLE)

    def _post_authorized(self, url: str, body: Any, headers: Dict[str, str]) -> bytes:
        """Posts body to a Library API url with the access token, fetching a new one first when it is due."""
        if time.monotonic() > self._expires_at - _EXPIRY_MARGIN:
            self._refresh()
        try:
            return _post(url, body, {"Authorization": "Bearer " + self._access_token, **headers})
        except _HttpError as error:
            if error.status == 401:  # the access token stopped working early; the next try fetches another
                self._expires_at = float("-inf")
                raise _TransientError(Problem.REFUSED, str(error))
            if error.status == 429 or error.status >= 500:
                raise _TransientError(Problem.REFUSED, str(error))
            if error.status == 400:
                if _error_message(error.body) == _UNKNOWN_ALBUM:
                    raise _UnknownAlbum(Problem.REFUSED, str(error))
                raise FileRejected(str(error))
            if error.status == 403:  # such as the Photos Library API not enabled in the client's project
                raise GooglePhotosError(Problem.SETUP_INVALID, str(error))
            raise GooglePhotosError(Problem.REFUSED, str(error))

    def _refresh(self) -> None:
        """Fetches a new access token with the refresh token."""
        credentials = self._credentials()
        reply = request_token({**credentials, "grant_type": "refresh_token"})
        self._access_token = reply["access_token"]
        self._expires_at = time.monotonic() + reply["expires_in"]

    def _credentials(self) -> Dict[str, str]:
        """Returns the client ID, client secret and refresh token, or raises GooglePhotosError."""
        try:
            with open(self._credentials_path) as file:
                credentials = json.load(file)
        except FileNotFoundError:
            raise GooglePhotosError(Problem.NOT_SET_UP, "no %s" % self._credentials_path) from None
        except (OSError, ValueError) as error:
            raise GooglePhotosError(Problem.SETUP_INVALID, "%s: %s" % (self._credentials_path, error)) from None
        if not isinstance(credentials, dict) or not all(isinstance(credentials.get(key), str) for key in _CREDENTIAL_KEYS):
            raise GooglePhotosError(Problem.SETUP_INVALID, "%s lacks one of %s" % (self._credentials_path, _CREDENTIAL_KEYS))
        return {key: credentials[key] for key in _CREDENTIAL_KEYS}


def request_token(fields: Dict[str, str]) -> Dict[str, Any]:
    """Posts fields to Google's OAuth token endpoint and returns its JSON reply.

    Raises GooglePhotosError: ACCESS_EXPIRED when Google rejects the grant, such as a revoked refresh token,
    SETUP_INVALID when it doesn't know the client, and NO_WIFI or OFFLINE when it can't be reached.
    """
    try:
        return json.loads(_post(TOKEN_URL, urllib.parse.urlencode(fields).encode(), {}))
    except _HttpError as error:
        try:
            reason = json.loads(error.body).get("error", "")
        except ValueError:
            reason = ""
        if reason == "invalid_grant":
            raise GooglePhotosError(Problem.ACCESS_EXPIRED, str(error)) from None
        if reason in ("invalid_client", "unauthorized_client"):
            raise GooglePhotosError(Problem.SETUP_INVALID, str(error)) from None
        raise GooglePhotosError(Problem.REFUSED, str(error)) from None


def save_credentials(path: str, credentials: Dict[str, str]) -> None:
    """Writes the client ID, client secret and refresh token that GooglePhotos reads, readable only by this user,
    so that a power cut leaves either the old file or the new one."""
    _replace_file(path, json.dumps({key: credentials[key] for key in _CREDENTIAL_KEYS}, indent=2))


class _HttpError(Exception):
    """A reply with an error status."""

    def __init__(self, url: str, status: int, body: bytes) -> None:
        super().__init__("HTTP %d from %s: %s" % (status, url, body[:500].decode(errors="replace")))
        self.status = status
        self.body = body


class _TransientError(GooglePhotosError):
    """A failure that may pass: the network, Google being busy, or an access token that stopped working early."""


class _UnknownAlbum(GooglePhotosError):
    """Google doesn't know the album id given, such as after the album was deleted in Google Photos."""


class _ReportingReader:
    """A file being sent, which reports how much of it has been read."""

    def __init__(self, file: BinaryIO, report: Callable[[int], None]) -> None:
        self._file = file
        self._report = report

    def read(self, size: Optional[int] = -1) -> bytes:
        data = self._file.read(size)
        self._report(self._file.tell())
        return data


def _post(url: str, body: Any, headers: Dict[str, str]) -> bytes:
    """Posts body, bytes or a file, to url and returns the reply's body.

    Raises _HttpError for a reply with an error status, and _TransientError when none comes.
    """
    # Imported here: they take ~1 s on the Pi Zero, which every start of the user interface would wait for.
    import http.client
    import urllib.error
    import urllib.request

    request = urllib.request.Request(url, data=body, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=_TIMEOUT) as response:
            return response.read()
    except urllib.error.HTTPError as error:
        raise _HttpError(url, error.code, error.read()) from None
    except (OSError, http.client.HTTPException) as error:  # including timeouts and TLS failures
        problem = Problem.OFFLINE if _wifi_connected() else Problem.NO_WIFI
        raise _TransientError(problem, "%s: %s" % (url, error)) from None


def _error_message(body: bytes) -> str:
    """Returns the message in a Library API error reply, or "" when it has none."""
    try:
        return json.loads(body)["error"]["message"]
    except (ValueError, KeyError, TypeError):
        return ""


def _wifi_connected() -> bool:
    try:
        with open(_WIFI_STATE) as file:
            return file.read().strip() == "up"
    except OSError:
        return False


def _replace_file(path: str, text: str) -> None:
    """Writes text to path, readable only by this user, so that a power cut leaves either the old file or the new one."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temporary = path + ".tmp"
    with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as file:
        file.write(text)
        file.flush()
        os.fsync(file.fileno())
    os.replace(temporary, path)
