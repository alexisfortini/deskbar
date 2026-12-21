"""Check the GL presentation path without attaching a window to the desktop."""
from __future__ import annotations

import sys
import unittest
from unittest.mock import Mock, patch

from PySide6.QtWidgets import QApplication

from deskbar import live_wallpaper as lw


@unittest.skipUnless(sys.platform == "win32", "Direct presentation uses a Windows child surface")
class DirectWallpaperTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        if not isinstance(cls.app, QApplication):
            raise unittest.SkipTest("A QWidget host requires QApplication")

    def test_direct_requires_single_native_ac_canvas(self):
        controller = lw.LiveWallpaperController(preview=True)
        monitor = Mock(monitor_rect=(0, 0, 2560, 1600))
        for rects, on_battery, eligible in (
            ([monitor], False, True),
            ([monitor], True, False),
            ([Mock(monitor_rect=(0, 0, 1920, 1080))], True, False),
            ([Mock(monitor_rect=(0, 0, 5120, 2880))], False, False),
            ([monitor, monitor], False, False),
        ):
            controller._canvases = rects
            controller._update_render_size()
            with patch.object(lw, "_battery_state", return_value=(on_battery, 80)):
                controller._apply_power_policy()
            self.assertEqual(controller._direct_allowed, eligible)

    def test_window_raster_switch_and_failed_swap(self):
        if self.app.platformName().lower() != "windows":
            self.skipTest("Requires native Windows OpenGL")
        controller = lw.LiveWallpaperController()
        renderer = controller._renderer
        if not renderer.ensure_initialized():
            self.skipTest("OpenGL 3.3 is unavailable")
        host = lw._DesktopCanvas((0, 0, 640, 360))
        host.setGeometry(-8000, -8000, 427, 240)
        host.show()
        controller._canvases = [host]
        controller._running = True
        controller._update_render_size()

        def frame(on_battery):
            with patch.object(lw, "_battery_state", return_value=(on_battery, 80)):
                controller._apply_power_policy()
            controller._tick_frame()

        try:
            frame(False)
            self.assertIsNotNone(host._gl_window)
            self.assertIsNone(renderer._fbo)
            self.assertIsNone(host._frame)
            frame(True)
            self.assertIsNone(host._gl_window)
            self.assertFalse(host._frame.isNull())
            frame(False)
            self.assertIsNotNone(host._gl_window)
            self.assertIsNone(host._frame)
            with patch.object(renderer, "render_window", return_value=False) as failed:
                with self.assertLogs(lw.log, level="WARNING"):
                    frame(False)
                frame(False)
                failed.assert_called_once()
            self.assertIsNone(host._gl_window)
            self.assertFalse(host._frame.isNull())
        finally:
            controller._canvases.clear()
            host._release_gl_window()
            host.close()
            controller.cleanup()
