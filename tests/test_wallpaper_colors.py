"""Shared timing between live wallpaper colors and RGB hardware presets."""
import colorsys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from deskbar.config import AppConfig
from deskbar.presets import PRESETS
from deskbar.rgb_engine import ECLIPSE_ROTATIONS_PER_SECOND, RGBEngine, wallpaper_hue
from deskbar.ui import DeskbarWindow


class WallpaperColorTests(unittest.TestCase):
    def test_all_stock_presets_cover_the_wheel_without_jumping_at_red(self):
        for preset in PRESETS:
            with self.subTest(effect=preset.effect):
                hues = [wallpaper_hue(preset.effect, i / 10) for i in range(801)]
                self.assertTrue(all(0 <= hue < 1 for hue in hues))
                self.assertEqual({int(hue * 12) for hue in hues}, set(range(12)))
                self.assertTrue(all(0 < (b - a) % 1 < 0.01 for a, b in zip(hues, hues[1:])))

    def test_anchor_matches_leds_without_spatial_offsets(self):
        engine = RGBEngine(AppConfig())
        # The mouse palm logo has no spatial hue offset in these effects.
        for effect in ("spectrum_cycle", "spectrum_eclipse", "spectrum_ripple"):
            profile = next(p for p in PRESETS if p.effect == effect)
            for elapsed in (3.1, 8.0, 15.0, 98.3):
                with self.subTest(effect=effect, elapsed=elapsed):
                    _, _, mouse = engine.compute_frame(elapsed, profile)
                    hue = colorsys.rgb_to_hsv(*mouse[0])[0]
                    delta = (wallpaper_hue(effect, elapsed) - hue + 0.5) % 1 - 0.5
                    self.assertAlmostEqual(delta, 0.0, delta=0.003)

    def test_eclipse_highlight_tracks_wallpaper_rotation_on_each_device(self):
        engine = RGBEngine(AppConfig())
        profile = next(p for p in PRESETS if p.effect == "spectrum_eclipse")
        # Nearest LEDs on the first fan, keyboard and mouse at right, top, left, bottom.
        positions = ((7, 2, 15, 10), (0, 0, 7, 1), (2, 2, 0, 4), (5, 4, 7, 7))
        for quarter, (fan, row, col, led) in enumerate(positions):
            with self.subTest(quarter=quarter):
                elapsed = quarter / (4 * ECLIPSE_ROTATIONS_PER_SECOND)
                fans, kb, mouse = engine.compute_frame(elapsed, profile)
                self.assertEqual(max(fans[fan]), max(map(max, fans[:10])))
                self.assertEqual(max(kb[row][col]), max(max(key) for line in kb for key in line))
                self.assertEqual(max(mouse[led]), max(map(max, mouse)))
                self.assertLess(max(mouse[0]), max(mouse[led]) / 2)

    def test_eclipse_swatch_uses_the_connected_device_perimeter(self):
        engine = RGBEngine(AppConfig())
        window = SimpleNamespace(rgb_engine=engine)
        profile = next(p for p in PRESETS if p.effect == "spectrum_eclipse")
        fans, kb, mouse = engine.compute_frame(0.0, profile)
        engine.preview_fans, engine.preview_kb_grid, engine.preview_mouse = fans, kb, mouse
        engine.msi_connected = True
        swatch = DeskbarWindow._live_swatch_state
        self.assertEqual(swatch(window, profile.effect), (None, tuple(fans[:10])))
        engine.msi_connected, engine.mouse_connected = False, True
        self.assertEqual(swatch(window, profile.effect), (None, tuple(mouse[1:])))
        engine.mouse_connected, engine.kb_connected = False, True
        _, ring = swatch(window, profile.effect)
        self.assertEqual(ring[::2], (kb[0][7], kb[2][0], kb[4][7], kb[2][15]))

    def test_wallpaper_uses_elapsed_lighting_time_only_when_synced(self):
        config = AppConfig(wallpaper_sync_lighting=True)
        with patch("deskbar.rgb_engine.time.perf_counter", return_value=50.0) as clock:
            window = SimpleNamespace(config=config, rgb_engine=RGBEngine(config))
            clock.return_value = 57.25
            self.assertEqual(DeskbarWindow._wallpaper_lighting_time(window), 7.25)
            config.wallpaper_sync_lighting = False
            self.assertIsNone(DeskbarWindow._wallpaper_lighting_time(window))

    def test_idle_trim_waits_until_live_wallpaper_stops(self):
        window = Mock(_closing=False, preview=False)
        window.isVisible.return_value = False
        window.live_wallpaper.is_running = True
        DeskbarWindow._trim_idle_memory(window)
        window._run.assert_not_called()
        window.live_wallpaper.is_running = False
        DeskbarWindow._trim_idle_memory(window)
        window._run.assert_called_once()
