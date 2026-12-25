"""Authorizes the camera to add photos and videos to a Google Photos library, for Sync in its menu.

Takes the JSON file of a Google Cloud OAuth client of the Desktop app type, opens Google's consent page in
this computer's browser, if it has one, and prints its address. Once you allow access, Google sends the
browser back to this tool at http://127.0.0.1:8765, and it saves the credentials Sync uses. The README's
"Google Photos" section has the steps.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import http.server
import json
import secrets
import sys
import urllib.parse
import webbrowser
from typing import Dict, Optional, Tuple

from .google_photos import CREDENTIALS_PATH, SCOPE, GooglePhotosError, request_token, save_credentials

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
PORT = 8765  # fixed, so a browser on another computer can reach it through an SSH tunnel
REDIRECT_URI = "http://127.0.0.1:%d/" % PORT


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="python3 -m infrared_camera.authorize_google_photos",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="example:\n  %(prog)s ~/client_secret.json",
    )
    parser.add_argument("client_file", help="the OAuth client's JSON file, downloaded from Google Cloud")
    client_id, client_secret = _read_client(parser.parse_args().client_file)
    verifier = secrets.token_urlsafe(48)  # 64 characters, within PKCE's 43 to 128
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(16)
    url = AUTH_URL + "?" + urllib.parse.urlencode({
        "client_id": client_id,
        "redirect_uri": REDIRECT_URI,
        "response_type": "code",
        "scope": SCOPE,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": state,
        "access_type": "offline",  # for a refresh token, which lets the camera upload without asking again
        "prompt": "consent",  # Google gives a refresh token only on consent, including when access was given before
    })
    reply = _consent(url)
    if reply.get("state") != state:
        sys.exit("The reply wasn't for this request. Run this again.")
    if "code" not in reply:
        sys.exit("Not authorized: %s" % reply.get("error", "no code in Google's reply"))
    try:
        tokens = request_token({
            "client_id": client_id,
            "client_secret": client_secret,
            "code": reply["code"],
            "code_verifier": verifier,
            "grant_type": "authorization_code",
            "redirect_uri": REDIRECT_URI,
        })
    except GooglePhotosError as error:
        sys.exit("Google didn't accept the authorization: %s" % error)
    if "refresh_token" not in tokens:
        sys.exit("Google sent no refresh token. Run this again.")
    save_credentials(CREDENTIALS_PATH, {"client_id": client_id, "client_secret": client_secret,
                                        "refresh_token": tokens["refresh_token"]})
    print("Saved %s. Sync in the camera's menu now uploads to this Google account." % CREDENTIALS_PATH)


def _read_client(path: str) -> Tuple[str, str]:
    """Returns the client ID and secret from a Desktop app client's JSON file, or exits saying what is wrong."""
    try:
        with open(path) as file:
            client = json.load(file)
    except (OSError, ValueError) as error:
        sys.exit("Can't read %s: %s" % (path, error))
    # Google writes a Desktop app's client under "installed", and a web app's under "web".
    if not isinstance(client, dict) or "installed" not in client:
        sys.exit("%s isn't a Desktop app client's file. Create the OAuth client as a Desktop app." % path)
    return client["installed"]["client_id"], client["installed"]["client_secret"]


def _consent(url: str) -> Dict[str, str]:
    """Shows Google's consent page at url and returns the query Google sends the browser back with."""
    try:
        server = http.server.HTTPServer(("127.0.0.1", PORT), _RedirectHandler)
    except OSError as error:
        sys.exit("Can't take Google's reply on port %d: %s" % (PORT, error))
    server.reply = None  # type: ignore[attr-defined]
    with server:
        print("Open this page, sign in to the Google account to upload to and allow access:\n\n%s\n" % url)
        webbrowser.open(url)
        print("Waiting for Google to send the browser back to %s ..." % REDIRECT_URI)
        while server.reply is None:  # type: ignore[attr-defined]
            server.handle_request()
        return server.reply  # type: ignore[attr-defined]


class _RedirectHandler(http.server.BaseHTTPRequestHandler):
    """Takes the browser's request when Google sends it back, keeping the query on the server."""

    def do_GET(self) -> None:
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        if "code" not in query and "error" not in query:  # such as the browser asking for /favicon.ico
            self.send_error(404)
            return
        reply = {key: values[0] for key, values in query.items()}
        self.server.reply = reply  # type: ignore[attr-defined]
        text = ("The camera is authorized. You can close this page." if "code" in reply
                else "Not authorized: %s" % reply["error"])
        body = text.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: Optional[object]) -> None:
        pass  # keeps the terminal to the instructions


if __name__ == "__main__":
    main()
