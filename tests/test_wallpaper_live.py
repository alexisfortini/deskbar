"""Tests for 6-preset shader wallpapers and cross-platform live wallpaper engine."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication

from deskbar import config as cfg_mod
from deskbar import live_wallpaper as lw
from deskbar.wallpaper import render_software_wallpaper
from deskbar.wallpaper_shaders import (
    WALLPAPER_PRESETS,
    WALLPAPER_STYLE_ALIASES,
    ShaderWallpaperRenderer,
    effect_to_wallpaper_preset,
    normalize_wallpaper_style,
)

ROOT = Path(__file__).resolve().parent.parent / "artifacts" / "test-tmp"


class WallpaperShaderHelpersTests(unittest.TestCase):
    def test_canonical_and_legacy_style_normalization(self):
        for slug, _label, effect in WALLPAPER_PRESETS:
            self.assertEqual(normalize_wallpaper_style(slug), slug)
            self.assertEqual(normalize_wallpaper_style(slug.upper()), slug)
            self.assertEqual(effect_to_wallpaper_preset(effect), slug)
        for alias, target in WALLPAPER_STYLE_ALIASES.items():
            self.assertEqual(normalize_wallpaper_style(alias), target)
        with self.assertRaises(ValueError):
            normalize_wallpaper_style("nonexistent_style")
        self.assertEqual(effect_to_wallpaper_preset("static_gradient", fallback="prism"), "prism")
        self.assertEqual(effect_to_wallpaper_preset("unknown", fallback="bad"), "aurora")
        self.assertEqual(effect_to_wallpaper_preset("spectrum_wave"), "eclipse")

    def test_config_round_trip_and_legacy_defaults(self):
        ROOT.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=ROOT) as tmp:
            cfg_path = Path(tmp) / "deskbar.json"
            with patch.object(cfg_mod, "CONFIG_PATH", cfg_path), patch.object(cfg_mod, "LEGACY_CONFIG_PATH", Path(tmp) / "legacy.json"):
                cfg = cfg_mod.AppConfig(
                    wallpaper_live=True,
                    wallpaper_preset="starlight",
                    wallpaper_sync_lighting=False,
                )
                self.assertTrue(cfg.save())
                loaded = cfg_mod.AppConfig.load()
                self.assertTrue(loaded.wallpaper_live)
                self.assertEqual(loaded.wallpaper_preset, "starlight")
                self.assertFalse(loaded.wallpaper_sync_lighting)

                # Legacy config lacking wallpaper fields should receive safe defaults
                cfg_path.write_text(json.dumps({"config_version": 5, "accent_color": "blue"}), encoding="utf-8")
                legacy = cfg_mod.AppConfig.load()
                self.assertFalse(legacy.wallpaper_live)
                self.assertEqual(legacy.wallpaper_preset, "aurora")
                self.assertTrue(legacy.wallpaper_sync_lighting)

                # The old Ripple slot and hardware matching both lead to Orbit.
                cfg_path.write_text(json.dumps({"wallpaper_preset": "ripple"}), encoding="utf-8")
                self.assertEqual(cfg_mod.AppConfig.load().wallpaper_preset, "orbit")
                self.assertEqual(effect_to_wallpaper_preset("spectrum_ripple"), "orbit")
                self.assertEqual(effect_to_wallpaper_preset("spectrum_orbit"), "orbit")

                # Invalid preset falls back cleanly to aurora
                cfg_path.write_text(json.dumps({"wallpaper_preset": "bogus"}), encoding="utf-8")
                invalid = cfg_mod.AppConfig.load()
                self.assertEqual(invalid.wallpaper_preset, "aurora")


class WallpaperShaderRenderTests(unittest.TestCase):
    def test_software_presets_are_distinct_repeatable_and_respond_to_theme(self):
        images = []
        for slug, _, _ in WALLPAPER_PRESETS:
            with self.subTest(slug=slug):
                image = render_software_wallpaper(slug, 384, 216, [])
                self.assertEqual((image.width(), image.height()), (384, 216))
                self.assertNotIn(image, images)
                self.assertEqual(image, render_software_wallpaper(slug, 384, 216, []))
                self.assertNotEqual(image, render_software_wallpaper(slug, 384, 216, [], light_mode=True))
                images.append(image)

    def test_shader_renderer_renders_six_distinct_presets_and_modes(self):
        if os.environ.get("QT_QPA_PLATFORM", "").lower() == "offscreen":
            self.skipTest("OpenGL offscreen shader test requires a native platform plugin")
        app = QGuiApplication.instance() or QGuiApplication([])
        if app.platformName().lower() == "offscreen":
            self.skipTest("OpenGL offscreen shader test requires a native platform plugin")
        renderer = ShaderWallpaperRenderer()
        try:
            if not renderer.ensure_initialized():
                self.skipTest("OpenGL 3.3 Core Context unavailable on this host")
            signatures = []
            for slug, _title, _eff in WALLPAPER_PRESETS:
                img = renderer.render_qimage(slug, 192, 108, light_mode=0.0)
                self.assertIsNotNone(img, f"{slug} returned None")
                assert img is not None
                self.assertEqual((img.width(), img.height()), (192, 108))
                # A stationary scene should retain exactly the same dither. All
                # presets should animate, accept tint, and have a daylight variant.
                self.assertEqual(img, renderer.render_qimage(slug, 192, 108))
                # Hold hue still to verify the geometry itself moves.
                start = renderer.render_qimage(slug, 192, 108, time_sec=0.0, hues=(0.0, 0.0))
                later = renderer.render_qimage(slug, 192, 108, time_sec=4.0, hues=(0.0, 0.0))
                self.assertNotEqual(start, later)
                self.assertNotEqual(img, renderer.render_qimage(slug, 192, 108, light_mode=1.0))
                tinted = renderer.render_qimage(slug, 192, 108, tint_rgb=(255, 64, 8), tint_mix=0.55)
                self.assertIsNotNone(tinted)
                self.assertNotEqual(img, tinted)
                # Sample a small grid of pixels as signature
                sig = tuple(
                    img.pixelColor(x, y).getRgb()[:3]
                    for x in (24, 96, 168)
                    for y in (20, 54, 88)
                )
                self.assertTrue(any(sum(px) > 12 for px in sig), f"{slug} rendered blank")
                signatures.append(sig)
            self.assertEqual(len(set(signatures)), len(WALLPAPER_PRESETS))

            # Light mode differs distinctly from dark mode
            dark_img = renderer.render_qimage("aurora", 160, 90, light_mode=0.0)
            light_img = renderer.render_qimage("aurora", 160, 90, light_mode=1.0)
            assert dark_img is not None and light_img is not None
            dark_avg = sum(dark_img.pixelColor(80, y).lightness() for y in (10, 45, 80)) / 3.0
            light_avg = sum(light_img.pixelColor(80, y).lightness() for y in (10, 45, 80)) / 3.0
            self.assertGreater(light_avg, dark_avg + 60)

            # Crossfade midpoint differs cleanly from both endpoints
            img_a = renderer.render_qimage("spectrum", 96, 54, time_sec=10.0, preset_from="spectrum", mix=0.0)
            img_b = renderer.render_qimage("eclipse", 96, 54, time_sec=10.0, preset_from="spectrum", mix=1.0)
            img_m = renderer.render_qimage("eclipse", 96, 54, time_sec=10.0, preset_from="spectrum", mix=0.5)
            assert img_a is not None and img_b is not None and img_m is not None
            self.assertNotEqual(img_m.pixelColor(48, 27).getRgb(), img_a.pixelColor(48, 27).getRgb())
            self.assertNotEqual(img_m.pixelColor(48, 27).getRgb(), img_b.pixelColor(48, 27).getRgb())
        finally:
            renderer.cleanup()


class LiveWallpaperPolicyTests(unittest.TestCase):
    def test_deadline_timer_corrects_jitter_and_skips_missed_deadlines(self):
        controller = lw.LiveWallpaperController()
        self.assertTrue(controller._frame_timer.isSingleShot())
        self.assertEqual(controller._frame_timer.timerType(), Qt.TimerType.PreciseTimer)
        controller._running = True
        controller._deadline = 10.0
        with (
            patch.object(controller, "_frame_timer") as timer,
            patch.object(controller, "_tick_frame"),
            patch.object(lw.time, "perf_counter", return_value=10.009) as clock,
        ):
            controller._on_frame()
            timer.start.assert_called_once_with(24)
            clock.return_value = 12.0
            controller._on_frame()
            timer.start.assert_called_with(33)
            self.assertAlmostEqual(controller._deadline, 12 + 1/30)

    def test_motion_does_not_jump_when_uncovered_or_stalled(self):
        controller = lw.LiveWallpaperController(lighting_clock=lambda: 0.0)
        controller._running = True
        controller._canvases = [MagicMock()]
        controller._renderer = MagicMock()
        controller._renderer.render_qimage.return_value = None
        with (
            patch.object(controller, "_is_headless", return_value=False),
            patch.object(controller, "_frame_timer") as timer,
            patch.object(lw.time, "perf_counter", return_value=10.0) as clock,
        ):
            timer.isActive.return_value = False
            controller._tick_frame()
            controller.set_system_paused(True)
            clock.return_value = 110.0
            controller._tick_frame()
            self.assertEqual(controller._renderer.render_qimage.call_count, 1)
            controller.set_system_paused(False)
            clock.return_value += 1/30
            controller._tick_frame()
            self.assertAlmostEqual(controller._elapsed, 1/30)
            clock.return_value += 0.45
            controller._tick_frame()
            self.assertLess(controller._elapsed, 0.09)

    def test_changes_while_paused_show_new_still_without_advancing(self):
        controller = lw.LiveWallpaperController()
        controller._running = True
        controller._canvases = [MagicMock()]
        controller._renderer = MagicMock()
        controller._renderer.render_qimage.return_value = None
        with patch.object(controller, "_is_headless", return_value=False):
            controller.set_system_paused(True)
            controller.set_preset("prism")
            controller.set_light_mode(True)
            frame = controller._renderer.render_qimage.call_args
            self.assertEqual(frame.args[0], "prism")
            self.assertEqual(frame.kwargs["mix"], 1.0)
            self.assertEqual(frame.kwargs["light_mode"], 1.0)
            self.assertEqual(controller._elapsed, 0.0)
            self.assertFalse(controller._frame_timer.isActive())

    def test_eclipse_position_follows_lighting_and_eases_after_pause(self):
        clock = MagicMock(return_value=4.0)
        controller = lw.LiveWallpaperController(lighting_clock=clock)
        controller._running = True
        controller._canvases = [MagicMock()]
        controller._renderer = MagicMock()
        render = controller._renderer.render_qimage
        render.return_value = None
        with (
            patch.object(controller, "_is_headless", return_value=False),
            patch.object(lw.time, "perf_counter", return_value=100.0) as timer,
        ):
            controller.set_preset("eclipse", animate=False)
            self.assertAlmostEqual(render.call_args.kwargs["eclipse_phase"], 0.25)
            clock.return_value = 10.0
            timer.return_value += 1 / 30
            controller._tick_frame()
            phase = render.call_args.kwargs["eclipse_phase"]
            self.assertGreater(phase, 0.25)
            self.assertLess(phase, 0.256)
            controller.set_preset("orbit", animate=False)
            self.assertIsNone(render.call_args.kwargs["eclipse_phase"])

    def test_sync_recovery_is_bounded_and_wraps_forward_at_red(self):
        controller = lw.LiveWallpaperController()
        controller._hues["eclipse"] = 0.999
        self.assertAlmostEqual(controller._frame_hue("eclipse", 0.0, 1/30), 0.0)
        self.assertLessEqual(abs(controller._frame_hue("eclipse", 8.0, 1/30)), 0.006)

    def test_power_policy_and_occlusion_math(self):
        self.assertEqual(lw.compute_live_render_policy(False, 100), (True, 33, 3840))
        self.assertEqual(lw.compute_live_render_policy(False, None), (True, 33, 3840))
        self.assertEqual(lw.compute_live_render_policy(True, 65), (True, 67, 1920))
        self.assertEqual(lw.compute_live_render_policy(True, 20), (False, 500, 1920))
        self.assertEqual(lw.compute_live_render_policy(True, 9), (False, 500, 1920))

        mon = (0, 0, 1920, 1080)
        self.assertTrue(lw.rect_is_occluded_by(mon, (0, 0, 1920, 1080)))
        self.assertTrue(lw.rect_is_occluded_by(mon, (100, 100, 1000, 800), is_zoomed=True))
        self.assertFalse(lw.rect_is_occluded_by(mon, (100, 100, 1000, 800), is_zoomed=False))
        self.assertFalse(lw.rect_is_occluded_by(mon, (2000, 0, 3920, 1080), is_zoomed=True))

    @unittest.skipUnless(sys.platform == "win32", "Windows desktop host lookup")
    def test_find_windows_desktop_host_24h2_and_legacy(self):
        fake_user = MagicMock()
        fake_user.FindWindowW.return_value = 0x100
        # 24H2 raised desktop: both SHELLDLL_DefView and WorkerW are children of Progman
        fake_user.FindWindowExW.side_effect = [0x200, 0x300]
        with patch.object(lw, "_win_user32", return_value=fake_user):
            self.assertEqual(lw.find_windows_desktop_host(), (0x100, 0x200, "raised_24h2"))

        # Legacy WorkerW layout: child WorkerW missing; EnumWindows finds owner WorkerW 0x400, sibling 0x500
        fake_legacy = MagicMock()
        fake_legacy.FindWindowW.return_value = 0x100

        def find_ex(parent, child_after, cls, title):
            if parent == 0x100 and cls == "SHELLDLL_DefView":
                return 0
            if parent == 0x100 and cls == "WorkerW":
                return 0
            if parent == 0x400 and cls == "SHELLDLL_DefView":
                return 0x200
            if parent == 0 and child_after == 0x400 and cls == "WorkerW":
                return 0x500
            return 0

        fake_legacy.FindWindowExW.side_effect = find_ex

        def enum_windows(cb, _lp):
            cb(0x400, 0)
            return True

        fake_legacy.EnumWindows.side_effect = enum_windows
        with patch.object(lw, "_win_user32", return_value=fake_legacy):
            self.assertEqual(lw.find_windows_desktop_host(), (0x500, 0, "legacy_workerw"))

    def test_macos_attach_sets_desktop_icon_level_minus_one(self):
        calls = []

        class _FakeLib:
            def __init__(self, name):
                self.name = name

            def __getattr__(self, sym):
                if sym == "CGWindowLevelForKey":
                    def fn(key):
                        calls.append(("CGWindowLevelForKey", key))
                        return -2147483608  # example icon level
                    return fn
                if sym == "objc_getClass":
                    return lambda cls: cls
                if sym == "sel_registerName":
                    return lambda sel: sel
                return MagicMock()

        def fake_cfunctype(*_sig):
            def builder(_spec):
                def call(obj, sel, *args):
                    calls.append((sel, args))
                    if sel == b"window":
                        return 0xDEADBEEF
                    return None
                return call
            return builder

        with (
            patch.object(sys, "platform", "darwin"),
            patch("deskbar.live_wallpaper.ctypes.CDLL", side_effect=_FakeLib),
            patch("deskbar.live_wallpaper.ctypes.CFUNCTYPE", side_effect=fake_cfunctype),
        ):
            self.assertTrue(lw._attach_macos_canvas(0x1234))

        call_map = {sel: args for sel, args in calls}
        self.assertIn(("CGWindowLevelForKey", 18), calls)
        self.assertEqual(call_map[b"setLevel:"][0], -2147483609)
        self.assertEqual(call_map[b"setCollectionBehavior:"][0], 81)
        self.assertEqual(call_map[b"setIgnoresMouseEvents:"][0], True)
        self.assertEqual(call_map[b"setHasShadow:"][0], False)
