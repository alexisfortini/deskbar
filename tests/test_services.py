from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import subprocess

from PIL import Image
from deskbar.display_power import (
    DisplayPowerManager,
    DisplayScaleInfo,
    MonitorInfo,
    compute_dpi_scale_relative,
    resolve_dpi_scale_range,
)
from deskbar.wallpaper import WallpaperManager

ROOT = Path(__file__).resolve().parent.parent / 'artifacts' / 'test-tmp'
ROOT.mkdir(parents=True, exist_ok=True)


class DisplayTests(unittest.TestCase):
    def manager(self):
        with patch('deskbar.display_power.threading.Thread'):
            return DisplayPowerManager()

    @unittest.skipUnless(sys.platform == "win32", "Windows COM brightness backend")
    def test_failed_brightness_keeps_confirmed_value(self):
        manager=self.manager()
        manager._brightness_cached=66
        fake_api=Mock()
        fake_api.list_monitors_info.return_value=[]
        fake_api.set_brightness.side_effect=OSError('disconnected')
        with (
            patch('deskbar.display_power._native_dxva2_probe',return_value=[]),
            patch('deskbar.display_power._brightness_api',return_value=fake_api),
        ):
            self.assertFalse(manager.set_brightness(20))
        self.assertEqual(manager.get_brightness(),66)
        self.assertIn('disconnected',manager.last_error)

    @unittest.skipUnless(sys.platform == "win32", "Windows COM brightness probe")
    def test_desktop_probe_skips_wmi_and_syncs_multiple_methods(self):
        manager=self.manager()
        fake_api=Mock()
        fake_api.list_monitors_info.side_effect=lambda method=None: [{"name": "External Monitor"}] if method == "vcp" else []
        fake_api.get_brightness.side_effect=lambda method=None: [72] if method == "vcp" else []
        with (
            patch('deskbar.display_power._native_dxva2_probe',return_value=[]),
            patch('deskbar.display_power._brightness_api',return_value=fake_api),
        ):
            methods=manager._probe_methods()
            self.assertEqual(methods,['vcp'])
            self.assertEqual(manager.get_brightness(),72)
            fake_api.list_monitors_info.reset_mock()
            fake_api.set_brightness.reset_mock()
            self.assertTrue(manager.set_brightness(45))
            fake_api.set_brightness.assert_called_once_with(45,method='vcp')
            fake_api.list_monitors_info.assert_not_called()

    def test_powercfg_failure_not_reported_as_success(self):
        manager=self.manager()
        with patch('deskbar.display_power.subprocess.run',side_effect=subprocess.CalledProcessError(1,'powercfg')):
            self.assertFalse(manager.set_sleep_timeout_minutes(30))

    @unittest.skipUnless(sys.platform == "win32", "Windows SetThreadExecutionState")
    def test_caffeine_state_changes_only_after_windows_accepts(self):
        manager=self.manager()
        function=Mock(return_value=0)
        with patch('deskbar.display_power.ctypes.windll.kernel32.SetThreadExecutionState',function):
            self.assertFalse(manager.set_caffeine(True))
            self.assertFalse(manager.caffeine_active)
            function.return_value=1
            self.assertTrue(manager.set_caffeine(True))
            self.assertTrue(manager.caffeine_active)
            self.assertTrue(manager.set_caffeine(False))
            self.assertFalse(manager.caffeine_active)

    def test_dpi_scale_range_and_relative_offset_translation(self):
        # Recommended 100%, currently 150%, max 250%
        cur, rec, supported = resolve_dpi_scale_range(0, 2, 6)
        self.assertEqual(cur, 150)
        self.assertEqual(rec, 100)
        self.assertEqual(supported, (100, 125, 150, 175, 200, 225, 250))

        # Recommended 150% (minRel=-2), currently 150% (curRel=0), max 200% (maxRel=2)
        cur, rec, supported = resolve_dpi_scale_range(-2, 0, 2)
        self.assertEqual(cur, 150)
        self.assertEqual(rec, 150)
        self.assertEqual(supported, (100, 125, 150, 175, 200))

        # Relative target computation for DisplayConfigSetDeviceInfo
        self.assertEqual(compute_dpi_scale_relative(100, -2, 2), -2)
        self.assertEqual(compute_dpi_scale_relative(150, -2, 2), 0)
        self.assertEqual(compute_dpi_scale_relative(200, -2, 2), 2)
        with self.assertRaises(ValueError):
            compute_dpi_scale_relative(250, -2, 2)
        with self.assertRaises(ValueError):
            compute_dpi_scale_relative(133, -2, 2)

    @unittest.skipUnless(sys.platform == "win32", "Windows CCD display scaling")
    def test_display_scale_merge_and_set_monitor_scale_single_and_multi(self):
        manager = self.manager()
        scales = [
            DisplayScaleInfo(
                id="ccd:10:0:0",
                gdi_device=r"\\.\DISPLAY1",
                name="LEN P32p-20",
                adapter_low=10,
                adapter_high=0,
                source_id=0,
                scale_percent=150,
                recommended_scale=150,
                supported_scales=(100, 125, 150, 175, 200),
                is_primary=True,
            ),
            DisplayScaleInfo(
                id="ccd:10:0:1",
                gdi_device=r"\\.\DISPLAY2",
                name="Side Monitor",
                adapter_low=10,
                adapter_high=0,
                source_id=1,
                scale_percent=100,
                recommended_scale=100,
                supported_scales=(100, 125, 150),
                is_primary=False,
            ),
        ]

        # DDC/CI off on all monitors -> synthesizes CCD-only monitors with scaling
        with patch("deskbar.display_power._native_ccd_probe", return_value=scales):
            ccd_only = manager.list_monitors()
        self.assertEqual(len(ccd_only), 2)
        self.assertFalse(ccd_only[0].brightness_supported)
        self.assertEqual(ccd_only[0].scale_percent, 150)
        self.assertEqual(ccd_only[1].scale_percent, 100)

        # Mixed: primary has DXVA2 brightness, secondary has DDC/CI off -> both present
        manager._monitors = [
            MonitorInfo("dxva2:0", "Generic PnP Monitor", 70, "dxva2", 0, gdi_device=r"\\.\DISPLAY1"),
        ]
        with patch("deskbar.display_power._native_ccd_probe", return_value=scales):
            merged = manager.list_monitors()
        self.assertEqual(len(merged), 2)
        self.assertEqual(merged[0].id, "dxva2:0")
        self.assertEqual(merged[0].name, "LEN P32p-20")
        self.assertTrue(merged[0].brightness_supported)
        self.assertEqual(merged[0].scale_percent, 150)
        self.assertEqual(merged[1].id, "ccd:10:0:1")
        self.assertFalse(merged[1].brightness_supported)

        # Applying scale by MonitorInfo.id, CCD id, primary fallback, and rejecting unsupported/failed
        with (
            patch("deskbar.display_power._native_ccd_probe", return_value=scales),
            patch("deskbar.display_power._native_ccd_set_scale", return_value=True) as mock_set,
        ):
            self.assertTrue(manager.set_monitor_scale("dxva2:0", 125))
            mock_set.assert_called_with(10, 0, 0, 125)
            self.assertTrue(manager.set_monitor_scale("ccd:10:0:1", 150))
            mock_set.assert_called_with(10, 0, 1, 150)
            self.assertTrue(manager.set_monitor_scale(None, 200))
            mock_set.assert_called_with(10, 0, 0, 200)
            self.assertFalse(manager.set_monitor_scale("ccd:10:0:1", 200))
            self.assertIn("does not support 200%", manager.last_error)

        with (
            patch("deskbar.display_power._native_ccd_probe", return_value=scales),
            patch("deskbar.display_power._native_ccd_set_scale", return_value=False),
        ):
            self.assertFalse(manager.set_monitor_scale("dxva2:0", 125))
            self.assertIn("rejected 125%", manager.last_error)


class WallpaperTests(unittest.TestCase):
    def test_six_presets_and_legacy_aliases_are_distinct_4k_images(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as folder, patch('deskbar.wallpaper.WALLPAPER_DIR',Path(folder)):
            manager=WallpaperManager()
            signatures=[]
            with patch.object(manager,'set_wallpaper_file',return_value=True):
                for style in ('spectrum','aurora','eclipse','orbit','prism','starlight'):
                    path=manager.generate_and_apply_palette_wallpaper([(10,120,240),(240,70,10)],style)
                    with Image.open(path) as image:
                        self.assertEqual(image.size,(3840,2160))
                        signatures.append(image.resize((64,36)).tobytes())
                self.assertEqual(len(set(signatures)),6)
                for alias in ('aurora_mesh','solar_horizon','cyber_grid','prism_rings','ripple'):
                    path=manager.generate_and_apply_palette_wallpaper([(10,120,240),(240,70,10)],alias)
                    with Image.open(path) as image:
                        self.assertEqual(image.size,(3840,2160))

    def test_windows_wallpaper_failure_propagates(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as folder, patch('deskbar.wallpaper.WALLPAPER_DIR',Path(folder)):
            manager=WallpaperManager()
            with patch.object(manager,'set_wallpaper_file',return_value=False):
                with self.assertRaises(OSError):
                    manager.generate_and_apply_palette_wallpaper([(0,0,0)],'aurora_mesh')

    def test_missing_custom_image_is_rejected(self):
        with self.assertRaises(FileNotFoundError):
            WallpaperManager().set_wallpaper_file(ROOT/'missing-image.png')


if __name__=='__main__': unittest.main()
