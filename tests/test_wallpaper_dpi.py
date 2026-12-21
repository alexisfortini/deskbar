"""Pixel mapping for live wallpapers, independent of the desktop or graphics driver."""
import unittest
from unittest.mock import MagicMock, patch

from PySide6.QtCore import QRect
from PySide6.QtGui import QColor, QImage, QPainter

from deskbar import live_wallpaper as lw


def _pattern(width, height):
    image = QImage(width, height, QImage.Format.Format_RGB32)
    for y in range(height):
        for x in range(width):
            image.setPixelColor(x, y, QColor(x % 256, y % 256, 120))
    return image


def _paint(frame, width, height, dpr):
    output = QImage(width, height, QImage.Format.Format_RGB32)
    output.setDevicePixelRatio(dpr)
    output.fill(0)
    with QPainter(output) as painter:
        lw._draw_frame(painter, frame, width, height)
    output.setDevicePixelRatio(1.0)
    return output


class WallpaperDpiTests(unittest.TestCase):
    def test_native_frame_maps_each_pixel_once_at_fractional_and_integer_dpi(self):
        # At 150% a 2560px display has a rounded Qt width of 1707.
        frame = _pattern(2560, 10)
        for dpr in (1.0, 1.5, 2.0):
            with self.subTest(dpr=dpr):
                self.assertEqual(_paint(frame, 2560, 10, dpr), frame)

    def test_secondary_display_crops_instead_of_stretching(self):
        frame = _pattern(16, 10)
        self.assertEqual(_paint(frame, 8, 10, 2.0), frame.copy(4, 0, 8, 10))
        self.assertEqual(_paint(frame, 16, 6, 1.5), frame.copy(0, 2, 16, 6))

    def test_retina_render_size_tracks_backing_pixels_and_battery_limit(self):
        screen = MagicMock()
        screen.geometry.return_value = QRect(0, 0, 1512, 982)
        screen.devicePixelRatio.return_value = 2.0
        canvas = MagicMock()
        canvas.monitor_rect = lw._screen_pixel_rect(screen)
        controller = lw.LiveWallpaperController(preview=True)
        with (
            patch.object(lw.sys, "platform", "darwin"),
            patch.object(lw.QGuiApplication, "screens", return_value=[screen]),
            patch.object(lw, "_DesktopCanvas", return_value=canvas) as create_canvas,
            patch.object(lw, "_attach_macos_canvas", return_value=True),
        ):
            self.assertTrue(controller._create_canvases())
            create_canvas.assert_called_once_with((0, 0, 3024, 1964))
            canvas.setGeometry.assert_called_once_with(screen.geometry())
            self.assertEqual(controller._render_size, (3024, 1964))
            with patch.object(lw, "_battery_state", return_value=(True, 80)):
                controller._apply_power_policy()
                self.assertEqual(controller._render_size, (1920, 1247))
            with patch.object(lw, "_battery_state", return_value=(False, None)):
                controller._apply_power_policy()
                self.assertEqual(controller._render_size, (3024, 1964))
