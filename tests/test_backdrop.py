"""Native window frame contracts use fake DLLs; no desktop window is touched."""
import os
import sys
import unittest
from unittest.mock import Mock, patch

from deskbar import backdrop


@unittest.skipUnless(sys.platform == "win32", "Windows DWM backdrop tests")
class BackdropTests(unittest.TestCase):
    def setUp(self):
        self.user = Mock()
        self.dwm = Mock()
        self.attribute_calls = []
        self.owner = os.getpid()
        self.failed_attribute = None
        self.user.IsWindow.return_value = True

        def ownership(hwnd, pointer):
            pointer._obj.value = self.owner
            return 100

        def set_attribute(hwnd, attribute, pointer, size):
            self.attribute_calls.append((attribute, pointer._obj.value))
            return 0x80070057 if attribute == self.failed_attribute else 0

        self.user.GetWindowThreadProcessId.side_effect = ownership
        self.dwm.DwmSetWindowAttribute.side_effect = set_attribute
        for item in (
            patch.object(backdrop.ctypes, "WinDLL", side_effect=lambda name, **kw: self.user if name == "user32" else self.dwm),
            patch.object(backdrop, "_windows_surface", return_value=True),
            patch.object(backdrop, "_build_number", return_value=26200),
        ):
            item.start()
            self.addCleanup(item.stop)

    def test_windows_11_applies_opaque_rounded_corners_and_theme_attribute(self):
        result = backdrop.apply_backdrop(123, dark=True)
        self.assertFalse(result.translucent)
        self.assertFalse(result.enabled)
        self.assertEqual(result.mode, "dark")
        self.assertEqual(result.error, "")
        self.assertEqual(self.attribute_calls, [(20, 1), (33, 2), (38, 1)])

    def test_light_mode_sets_immersive_dark_attribute_to_zero(self):
        result = backdrop.apply_backdrop(123, dark=False)
        self.assertEqual(result.mode, "light")
        self.assertIn((20, 0), self.attribute_calls)
        self.assertIn((33, 2), self.attribute_calls)

    def test_never_enables_acrylic_or_layered_style(self):
        backdrop.apply_backdrop(123, dark=True)
        self.assertNotIn((38, 3), self.attribute_calls)
        self.user.SetWindowLongPtrW.assert_not_called()
        self.user.SetWindowLongW.assert_not_called()

    def test_dwm_attribute_failure_is_reported_cleanly(self):
        self.failed_attribute = 33
        result = backdrop.apply_backdrop(123, dark=False)
        self.assertIn("80070057", result.error)
        self.assertIn((38, 1), self.attribute_calls)

    def test_other_process_window_is_never_modified(self):
        self.owner = os.getpid() + 1
        result = backdrop.apply_backdrop(123, dark=True)
        self.assertIn("this process", result.error)
        self.dwm.DwmSetWindowAttribute.assert_not_called()

    def test_older_windows_skips_win11_dwm_attributes(self):
        with patch.object(backdrop, "_build_number", return_value=19045):
            result = backdrop.apply_backdrop(123, dark=False)
        self.assertEqual(result.error, "")
        self.dwm.DwmSetWindowAttribute.assert_not_called()

    def test_offscreen_never_loads_windows_apis(self):
        with patch.object(backdrop, "_windows_surface", return_value=False), patch.object(backdrop.ctypes, "WinDLL") as dll:
            result = backdrop.apply_backdrop(123, dark=False)
        self.assertFalse(result.enabled)
        dll.assert_not_called()


if __name__ == "__main__":
    unittest.main()
