from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import urllib.error

from deskbar.updater import (
    UpdateCheckResult,
    check_for_update,
    clean_repo_slug,
    download_and_verify_installer,
    is_newer_version,
    parse_sha256sums,
    parse_version,
    verify_sha256,
)


class UpdaterTests(unittest.TestCase):
    def test_version_parsing_and_comparison(self):
        self.assertEqual(parse_version("v0.4.0"), (0, 4, 0))
        self.assertEqual(parse_version("1.2"), (1, 2))
        self.assertTrue(is_newer_version("v0.4.1", "0.4.0"))
        self.assertTrue(is_newer_version("1.0", "0.9.9"))
        self.assertFalse(is_newer_version("0.4.0", "0.4.0"))
        self.assertFalse(is_newer_version("0.3.9", "0.4.0"))
        self.assertEqual(clean_repo_slug(" https://github.com/bad "), "")
        self.assertEqual(clean_repo_slug("owner/deskbar"), "owner/deskbar")

    def test_check_for_update_states(self):
        with patch.dict("os.environ", {"DESKBAR_GITHUB_REPO": ""}, clear=False):
            res = check_for_update("0.4.0", "")
            self.assertEqual(res.status, "unconfigured")

        class _Resp:
            def __init__(self, payload: dict):
                self._data = json.dumps(payload).encode("utf-8")
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def read(self):
                return self._data

        with patch("deskbar.updater.urllib.request.urlopen", return_value=_Resp({"tag_name": "v0.5.0", "html_url": "https://github.com/owner/deskbar/releases/tag/v0.5.0"})):
            avail = check_for_update("0.4.0", "owner/deskbar")
        self.assertEqual(avail.status, "update_available")
        self.assertEqual(avail.latest_version, "0.5.0")
        self.assertEqual(avail.release_url, "https://github.com/owner/deskbar/releases/tag/v0.5.0")

        with patch("deskbar.updater.urllib.request.urlopen", return_value=_Resp({"tag_name": "v0.4.0", "html_url": "https://evil.example/payload"})):
            up_to_date = check_for_update("0.4.0", "owner/deskbar")
        self.assertEqual(up_to_date.status, "up_to_date")
        self.assertEqual(up_to_date.release_url, "")

        with patch("deskbar.updater.urllib.request.urlopen", side_effect=urllib.error.URLError("offline")):
            err = check_for_update("0.4.0", "owner/deskbar")
        self.assertEqual(err.status, "error")

    def test_release_assets_and_verified_installer_download(self):
        payload = json.dumps({
            "tag_name": "v0.5.0",
            "html_url": "https://github.com/owner/deskbar/releases/tag/v0.5.0",
            "assets": [
                {
                    "name": "Deskbar-Setup-0.5.0.exe",
                    "browser_download_url": "https://github.com/owner/deskbar/releases/download/v0.5.0/Deskbar-Setup-0.5.0.exe",
                },
                {
                    "name": "SHA256SUMS.txt",
                    "browser_download_url": "https://github.com/owner/deskbar/releases/download/v0.5.0/SHA256SUMS.txt",
                },
            ],
        }).encode("utf-8")
        resp = Mock()
        resp.__enter__ = Mock(return_value=resp)
        resp.__exit__ = Mock(return_value=False)
        resp.read.return_value = payload
        with patch.object(sys, "platform", "win32"), patch("deskbar.updater.urllib.request.urlopen", return_value=resp):
            res = check_for_update("0.4.0", "owner/deskbar")
        self.assertEqual(res.status, "update_available")
        self.assertEqual(res.installer_name, "Deskbar-Setup-0.5.0.exe")
        self.assertTrue(res.checksums_url.endswith("SHA256SUMS.txt"))

        fake_exe = b"MZ-fake-deskbar-installer-bytes"
        good_sha = hashlib.sha256(fake_exe).hexdigest()
        sums_body = f"{good_sha}  Deskbar-Setup-0.5.0.exe\n".encode("utf-8")
        self.assertEqual(parse_sha256sums(sums_body.decode()), {"Deskbar-Setup-0.5.0.exe": good_sha})

        def make_resp(chunks):
            r = Mock()
            r.__enter__ = Mock(return_value=r)
            r.__exit__ = Mock(return_value=False)
            r.read = Mock(side_effect=chunks)
            return r

        with tempfile.TemporaryDirectory() as tmp, patch.object(sys, "platform", "win32"):
            tmp_path = Path(tmp)
            with patch(
                "deskbar.updater.urllib.request.urlopen",
                side_effect=[make_resp([sums_body]), make_resp([fake_exe, b""])],
            ):
                out_path = download_and_verify_installer(res, dest_dir=tmp_path)
            self.assertTrue(out_path.exists())
            self.assertTrue(verify_sha256(out_path, good_sha))

            bad_sums = ("0" * 64 + "  Deskbar-Setup-0.5.0.exe\n").encode("utf-8")
            with patch(
                "deskbar.updater.urllib.request.urlopen",
                side_effect=[make_resp([bad_sums]), make_resp([fake_exe, b""])],
            ):
                with self.assertRaises(ValueError):
                    download_and_verify_installer(res, dest_dir=tmp_path)


if __name__ == "__main__":
    unittest.main()
