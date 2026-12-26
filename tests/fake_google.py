"""A stand-in for Google's OAuth token endpoint and Photos Library upload API, on a local HTTP server."""
import base64
import hashlib
import http.server
import itertools
import json
import threading
import time
import unittest
import urllib.parse
from typing import Any, Dict, Set, Tuple, Union
from unittest import mock

from infrared_camera import google_photos

CLIENT_ID = "client-1.apps.googleusercontent.com"
CLIENT_SECRET = "secret-1"
REFRESH_TOKEN = "refresh-1"
CREDENTIALS = {"client_id": CLIENT_ID, "client_secret": CLIENT_SECRET, "refresh_token": REFRESH_TOKEN}


def start_fake_google(test: unittest.TestCase) -> "FakeGoogle":
    """Starts a FakeGoogle that google_photos talks to for the rest of test."""
    google = FakeGoogle()
    test.addCleanup(google.close)
    for name, path in (("TOKEN_URL", "/token"), ("_UPLOAD_URL", "/v1/uploads"),
                       ("_CREATE_URL", "/v1/mediaItems:batchCreate"), ("_ALBUMS_URL", "/v1/albums")):
        patcher = mock.patch.object(google_photos, name, google.url + path)
        patcher.start()
        test.addCleanup(patcher.stop)
    return google


class FakeGoogle:
    """Gives access tokens for REFRESH_TOKEN, or for an authorization code, takes uploads made with them,
    and keeps the media items created from them and the albums made to put them in."""

    def __init__(self) -> None:
        self.library: Dict[str, bytes] = {}  # file name: bytes, of each media item created
        self.albums: Dict[str, Tuple[str, Set[str]]] = {}  # album id: (title, file names of the media items in it)
        self.rejected_names: Set[str] = set()  # files whose media items aren't created
        self.upload_status = 200  # the HTTP status uploads are answered with
        self.token_lifetime = 3600.0  # s each access token works for
        self.code = ""  # an authorization code the token endpoint takes, with the PKCE challenge below
        self.code_challenge = ""
        self._lock = threading.Lock()
        self._uploads: Dict[str, bytes] = {}  # upload token: bytes
        self._album_numbers = itertools.count()
        self._access_tokens: Dict[str, float] = {}  # access token: time.monotonic() when it expires
        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._server.google = self  # type: ignore[attr-defined]
        self.url = "http://127.0.0.1:%d" % self._server.server_address[1]
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    def token(self, form: Dict[str, str]) -> Tuple[int, Any]:
        if (form.get("client_id"), form.get("client_secret")) != (CLIENT_ID, CLIENT_SECRET):
            return 401, {"error": "invalid_client"}
        if form.get("grant_type") == "refresh_token":
            granted = form.get("refresh_token") == REFRESH_TOKEN
        else:
            verifier = form.get("code_verifier", "").encode()
            challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier).digest()).rstrip(b"=").decode()
            granted = (form.get("grant_type") == "authorization_code" and form.get("code") == self.code
                       and challenge == self.code_challenge)
        if not granted:
            return 400, {"error": "invalid_grant"}
        with self._lock:
            access_token = "access-%d" % len(self._access_tokens)
            self._access_tokens[access_token] = time.monotonic() + self.token_lifetime
        return 200, {"access_token": access_token, "expires_in": self.token_lifetime, "refresh_token": REFRESH_TOKEN}

    def authorized(self, header: str) -> bool:
        with self._lock:
            expires = self._access_tokens.get(header[len("Bearer "):], float("-inf"))
        return time.monotonic() < expires

    def upload(self, protocol: str, data: bytes) -> Tuple[int, Any]:
        if self.upload_status != 200:
            return self.upload_status, b"unavailable"
        if protocol != "raw":
            return 400, b"unknown upload protocol"
        with self._lock:
            upload_token = "upload-%d" % len(self._uploads)
            self._uploads[upload_token] = data
        return 200, upload_token.encode()

    def make_album(self, request: Dict[str, Any]) -> Tuple[int, Any]:
        title = request["album"]["title"]
        with self._lock:
            album_id = "album-%d" % next(self._album_numbers)  # never reused, as a deleted album's id isn't
            self.albums[album_id] = (title, set())
        return 200, {"id": album_id, "title": title, "isWriteable": True}

    def create(self, request: Dict[str, Any]) -> Tuple[int, Any]:
        album = self.albums.get(request.get("albumId", ""))
        if "albumId" in request and album is None:  # as the real one answers, measured
            return 400, {"error": {"code": 400, "message": "Invalid album ID.", "status": "INVALID_ARGUMENT"}}
        results = []
        for item in request["newMediaItems"]:
            name = item["simpleMediaItem"]["fileName"]
            with self._lock:
                data = self._uploads.get(item["simpleMediaItem"]["uploadToken"])
            if data is None or name in self.rejected_names:
                results.append({"status": {"code": 3, "message": "Failed: There was an error while trying to create this media item."}})
            else:
                self.library[name] = data
                if album is not None:
                    album[1].add(name)
                results.append({"status": {"message": "Success"}, "mediaItem": {"filename": name}})
        created = all("code" not in result["status"] for result in results)
        return (200 if created else 207), {"newMediaItemResults": results}


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        google: FakeGoogle = self.server.google  # type: ignore[attr-defined]
        body = self.rfile.read(int(self.headers["Content-Length"]))
        path = urllib.parse.urlsplit(self.path).path
        if path == "/token":
            self._reply(*google.token(dict(urllib.parse.parse_qsl(body.decode()))))
        elif not google.authorized(self.headers.get("Authorization", "")):
            self._reply(401, {"error": {"code": 401, "status": "UNAUTHENTICATED"}})
        elif path == "/v1/uploads":
            self._reply(*google.upload(self.headers.get("X-Goog-Upload-Protocol", ""), body))
        elif path == "/v1/mediaItems:batchCreate":
            self._reply(*google.create(json.loads(body)))
        elif path == "/v1/albums":
            self._reply(*google.make_album(json.loads(body)))
        else:
            self._reply(404, b"")

    def _reply(self, status: int, body: Union[bytes, Any]) -> None:
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format: str, *args: Any) -> None:
        pass
