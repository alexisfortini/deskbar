from __future__ import annotations

import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image

from deskbar.app_identity import apply_window_app_identity, generate_app_icon, set_process_app_id

TEST_TEMP = Path(__file__).resolve().parent.parent / "artifacts" / "test-tmp"
TEST_TEMP.mkdir(parents=True, exist_ok=True)


class AppIdentityTests(unittest.TestCase):
    def test_generate_app_icon_creates_valid_multi_size_ico(self):
        with tempfile.TemporaryDirectory(dir=TEST_TEMP) as tmp:
            out = Path(tmp) / "deskbar.ico"
            result = generate_app_icon(out)
            self.assertEqual(result, out)
            self.assertTrue(out.exists())
            self.assertGreater(out.stat().st_size, 1000)
            with Image.open(out) as ico:
                self.assertEqual(ico.format, "ICO")
                self.assertGreaterEqual(len(getattr(ico.info, "get", lambda *a: [])("sizes") or []), 5)

    def test_offscreen_app_identity_calls_are_safe_noops(self):
        with patch.dict(os.environ, {"QT_QPA_PLATFORM": "offscreen"}):
            self.assertFalse(set_process_app_id())
            self.assertFalse(apply_window_app_identity(12345))
        self.assertFalse(apply_window_app_identity(0))


if __name__ == "__main__":
    unittest.main()
