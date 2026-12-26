import hashlib
from pathlib import Path
import queue
import tempfile
import threading
import unittest
from unittest.mock import patch
import zipfile

import portable_update as update


class ProgramUpdate(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.get = self.enterContext(patch("portable_update.requests.get"))
        self.version = "v1.10.1"
        self.asset = {"name": "LOL-ARAM-Mayhem-Helper_Portable_v1.10.1.zip",
                      "size": 3, "digest": "sha256:"+hashlib.sha256(b"zip").hexdigest()}
        self.data = {"tag_name": self.version, "draft": False, "prerelease": False, "assets": [self.asset]}
        self.get.return_value.status_code = 200
        self.get.return_value.json.return_value = self.data

    def test_version_order_and_pinned_download(self):
        self.asset["browser_download_url"] = "https://example.org/"
        release = update.latest()
        self.assertEqual(release.url, f"https://github.com/{update.REPO}/releases/download/v1.10.1/"
                                      "LOL-ARAM-Mayhem-Helper_Portable_v1.10.1.zip")
        for tag in (update.VERSION, "v1.6", "v1.0.99"):
            self.data["tag_name"] = tag
            self.assertIsNone(update.latest())

    def test_reject_unverified_release(self):
        for key, value in (("draft", True), ("prerelease", True), ("tag_name", "../v2")):
            with patch.dict(self.data, {key: value}), self.assertRaises(ValueError):
                update.latest()
        for key, value in (("digest", ""), ("size", update.LIMIT+1), ("name", "wrong.zip")):
            with patch.dict(self.asset, {key: value}), self.assertRaises(ValueError):
                update.latest()

    def test_download_size_and_hash(self):
        response = self.get.return_value.__enter__.return_value
        release = update.latest()
        for i, blob in enumerate((b"x", b"zip!", b"bad")):
            response.iter_content.return_value = [blob]
            with self.assertRaises(ValueError):
                update.download(release, self.folder/str(i), lambda _: None)
        response.iter_content.return_value = [b"z", b"ip"]
        update.download(release, self.folder/"ok", lambda _: None)
        self.assertEqual((self.folder/"ok").read_bytes(), b"zip")

    def test_failed_update_discards_only_staging(self):
        events = queue.Queue()
        with patch.object(update, "ROOT", self.folder):
            (self.folder/"settings.json").write_bytes(b"old")
            update.prepare(update.latest(), events, threading.Event())
            self.assertEqual(events.get_nowait()[0], "app_error")
            self.assertEqual(list(self.folder.iterdir()), [self.folder/"settings.json"])
            self.assertEqual((self.folder/"settings.json").read_bytes(), b"old")

    def test_unexpected_paths_and_incomplete_bundle(self):
        for filename in ("../bad", "assets/../../bad", "assets/bad:stream", "assets/CON",
                         "custom.txt", "assets/icon.png"):
            with zipfile.ZipFile(self.folder/"archive", "w") as z:
                z.writestr(update.APP+"/"+filename, b"")
            with self.assertRaises(ValueError):
                update.unpack(self.folder/"archive", self.folder/"stage", self.version)
            self.assertFalse((self.folder/"stage"/"bad").exists())

    def test_source_cannot_self_replace(self):
        with patch("portable_update.subprocess.Popen") as launch, self.assertRaises(ValueError):
            update.install(self.folder)
        launch.assert_not_called()
