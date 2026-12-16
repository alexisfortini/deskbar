from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
import subprocess

from PIL import Image
from deskbar.display_power import DisplayPowerManager
from deskbar.wallpaper import WallpaperManager

ROOT = Path(__file__).resolve().parent.parent / 'artifacts' / 'test-tmp'
ROOT.mkdir(parents=True, exist_ok=True)


class DisplayTests(unittest.TestCase):
    def manager(self):
        with patch('deskbar.display_power.threading.Thread'):
            return DisplayPowerManager()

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


class WallpaperTests(unittest.TestCase):
    def test_four_styles_are_distinct_4k_images_without_changing_desktop(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as folder, patch('deskbar.wallpaper.WALLPAPER_DIR',Path(folder)):
            manager=WallpaperManager()
            signatures=[]
            with patch.object(manager,'set_wallpaper_file',return_value=True):
                for style in ('aurora_mesh','solar_horizon','cyber_grid','prism_rings'):
                    path=manager.generate_and_apply_palette_wallpaper([(10,120,240),(240,70,10)],style)
                    with Image.open(path) as image:
                        self.assertEqual(image.size,(3840,2160))
                        signatures.append(image.resize((64,36)).tobytes())
            self.assertEqual(len(set(signatures)),4)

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
