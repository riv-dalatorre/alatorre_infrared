import contextlib
import io
import json
import os
import tempfile
import threading
import unittest
import urllib.parse
import urllib.request
from unittest import mock

from infrared_camera import authorize_google_photos
from tests.fake_google import CLIENT_ID, CLIENT_SECRET, REFRESH_TOKEN, start_fake_google


class AuthorizeGooglePhotosTest(unittest.TestCase):
    def test_saves_the_refresh_token_when_google_sends_the_browser_back_with_a_code(self) -> None:
        sandbox = tempfile.TemporaryDirectory()
        self.addCleanup(sandbox.cleanup)
        client_file = os.path.join(sandbox.name, "client_secret.json")
        with open(client_file, "w") as file:
            json.dump({"installed": {"client_id": CLIENT_ID, "client_secret": CLIENT_SECRET}}, file)
        credentials_path = os.path.join(sandbox.name, "google-photos.json")
        google = start_fake_google(self)
        google.code = "code-1"

        def consent(url: str) -> bool:
            """Stands in for the browser, sent back as Google does once access is allowed."""
            query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
            google.code_challenge = query["code_challenge"]
            reply = query["redirect_uri"] + "?" + urllib.parse.urlencode({"code": google.code, "state": query["state"]})
            threading.Thread(target=urllib.request.urlopen, args=(reply,), daemon=True).start()
            return True

        with mock.patch.object(authorize_google_photos, "CREDENTIALS_PATH", credentials_path), \
                mock.patch("webbrowser.open", consent), mock.patch("sys.argv", ["authorize", client_file]), \
                contextlib.redirect_stdout(io.StringIO()):
            authorize_google_photos.main()

        with open(credentials_path) as file:
            self.assertEqual(json.load(file)["refresh_token"], REFRESH_TOKEN)


if __name__ == "__main__":
    unittest.main()
