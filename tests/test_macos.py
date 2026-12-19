from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from deskbar import audio_bt, display_power, network, performance, startup, system_cleaner, theme, wallpaper

ROOT = Path(__file__).resolve().parent.parent / "artifacts" / "test-tmp"
ROOT.mkdir(parents=True, exist_ok=True)


class MacOSAudioTests(unittest.TestCase):
    def test_parse_macos_volume_settings(self):
        self.assertEqual(
            audio_bt.parse_macos_volume_settings(
                "output volume:54, input volume:88, alert volume:100, output muted:false"
            ),
            (54, 88, False),
        )
        self.assertEqual(
            audio_bt.parse_macos_volume_settings(
                "output volume:0, input volume:missing value, alert volume:50, output muted:true"
            ),
            (0, None, True),
        )

    def test_parse_macos_audio_devices(self):
        sample = json.dumps(
            {
                "SPAudioDataType": [
                    {
                        "_items": [
                            {
                                "_name": "MacBook Pro Speakers",
                                "coreaudio_device_output": 2,
                                "coreaudio_default_audio_output_device": "spaudio_yes",
                                "coreaudio_device_transport": "coreaudio_device_type_builtin",
                            },
                            {
                                "_name": "AirPods Pro",
                                "coreaudio_device_output": 2,
                                "coreaudio_device_input": 1,
                                "coreaudio_device_transport": "coreaudio_device_type_bluetooth",
                            },
                            {
                                "_name": "MacBook Pro Microphone",
                                "coreaudio_device_input": 1,
                                "coreaudio_default_audio_input_device": "spaudio_yes",
                                "coreaudio_device_transport": "coreaudio_device_type_builtin",
                            },
                        ]
                    }
                ]
            }
        )
        outs, ins = audio_bt.parse_macos_audio_devices(sample)
        self.assertEqual([(d.name, d.is_default, d.is_bluetooth) for d in outs], [
            ("MacBook Pro Speakers", True, False),
            ("AirPods Pro", False, True),
        ])
        self.assertEqual([(d.name, d.is_default, d.is_bluetooth) for d in ins], [
            ("MacBook Pro Microphone", True, False),
            ("AirPods Pro", False, True),
        ])

    def test_audio_manager_macos_volume_mute_mic_and_empty_sessions(self):
        mgr = audio_bt.AudioBluetoothManager()
        with patch.object(sys, "platform", "darwin"):
            with patch(
                "deskbar.audio_bt.subprocess.run",
                return_value=subprocess.CompletedProcess([], 0, "output volume:42, input volume:75, output muted:false", ""),
            ) as mock_run:
                self.assertEqual(mgr.get_master_volume(), (42, False))
                self.assertFalse(mgr.get_mic_mute())
                self.assertTrue(mgr.set_master_volume(65))
                self.assertTrue(mgr.toggle_mute())
                self.assertTrue(mgr.toggle_mic_mute())
                self.assertEqual(mgr.list_app_sessions(), [])
                self.assertFalse(mgr.set_app_volume("spotify", 50))
                self.assertIsNone(mgr.toggle_app_mute("spotify"))
                self.assertFalse(mgr.toggle_bluetooth_device("mac-out:AirPods", True))
                cmds = [call.args[0] for call in mock_run.call_args_list]
                self.assertIn(["osascript", "-e", "set volume output volume 65"], cmds)
                self.assertIn(["osascript", "-e", "set volume with output muted"], cmds)
                self.assertIn(["osascript", "-e", "set volume input volume 0"], cmds)


class MacOSDisplayTests(unittest.TestCase):
    def test_macos_caffeine_sleep_and_dark_mode(self):
        with patch.object(sys, "platform", "darwin"):
            mgr = display_power.DisplayPowerManager()
            self.assertEqual(mgr.list_monitors(), [])
            fake_proc = Mock()
            fake_proc.poll.return_value = None
            with patch("deskbar.display_power.subprocess.Popen", return_value=fake_proc) as mock_popen:
                self.assertTrue(mgr.set_caffeine(True))
                self.assertTrue(mgr.caffeine_active)
                mock_popen.assert_called_once_with(["caffeinate", "-di"])
                self.assertTrue(mgr.set_caffeine(False))
                self.assertFalse(mgr.caffeine_active)
                fake_proc.terminate.assert_called_once()
                fake_proc.wait.assert_called_once()

            with (
                patch("deskbar.display_power.time.sleep"),
                patch("deskbar.display_power.subprocess.run", return_value=subprocess.CompletedProcess([], 0, "Dark\n", "")) as mock_run,
            ):
                self.assertTrue(mgr.turn_off_displays())
                self.assertTrue(mgr.sleep_pc())
                self.assertTrue(mgr.is_dark_mode())
                self.assertTrue(mgr.set_dark_mode(False))
                cmds = [call.args[0] for call in mock_run.call_args_list]
                self.assertIn(["pmset", "displaysleepnow"], cmds)
                self.assertIn(["pmset", "sleepnow"], cmds)
                self.assertIn(["defaults", "read", "-g", "AppleInterfaceStyle"], cmds)
                self.assertIn(
                    [
                        "osascript",
                        "-e",
                        'tell application "System Events" to tell appearance preferences to set dark mode to false',
                    ],
                    cmds,
                )


class MacOSWallpaperStartupTests(unittest.TestCase):
    def test_wallpaper_macos_uses_timestamped_png_and_prunes_old(self):
        with (
            tempfile.TemporaryDirectory(dir=ROOT) as tmp,
            patch.object(sys, "platform", "darwin"),
            patch("deskbar.wallpaper.WALLPAPER_DIR", Path(tmp)),
            patch("deskbar.wallpaper._apply_macos_wallpaper", return_value=True) as mock_apply,
        ):
            old_file = Path(tmp) / "deskbar_custom_1.png"
            old_file.write_bytes(b"old")
            src = Path(tmp) / "input.png"
            Image.new("RGB", (8, 8), (20, 40, 60)).save(src, "PNG")
            mgr = wallpaper.WallpaperManager()
            self.assertTrue(mgr.set_wallpaper_file(src))
            self.assertFalse(old_file.exists())
            applied_path = mock_apply.call_args.args[0]
            self.assertTrue(applied_path.name.startswith("deskbar_custom_"))
            self.assertTrue(applied_path.exists())
            self.assertTrue(mgr.restore_wallpaper(src))

        with (
            patch.object(sys, "platform", "darwin"),
            patch("deskbar.wallpaper.subprocess.run", return_value=subprocess.CompletedProcess([], 0, "/tmp/bg.png\n", "")),
        ):
            self.assertEqual(wallpaper.WallpaperManager().get_current_wallpaper(), "/tmp/bg.png")

    def test_startup_macos_launch_agent_lifecycle(self):
        with (
            tempfile.TemporaryDirectory(dir=ROOT) as tmp,
            patch.object(sys, "platform", "darwin"),
            patch("deskbar.startup._macos_launch_agent_path", return_value=Path(tmp) / "com.deskbar.app.plist"),
        ):
            mgr = startup.StartupManager()
            self.assertFalse(mgr.is_startup_enabled())
            self.assertFalse(mgr.is_boot_light_enabled())
            self.assertFalse(mgr.set_boot_light_enabled(True))
            self.assertTrue(mgr.set_startup_enabled(True))
            self.assertTrue(mgr.is_startup_enabled())
            self.assertTrue(mgr.set_startup_enabled(False))
            self.assertFalse(mgr.is_startup_enabled())


class MacOSPerformanceNetworkCleanerThemeTests(unittest.TestCase):
    def test_filter_macos_partitions_and_cpu_name(self):
        parts = [
            SimpleNamespace(mountpoint="/", opts="rw"),
            SimpleNamespace(mountpoint="/System/Volumes/VM", opts="rw"),
            SimpleNamespace(mountpoint="/Volumes/Work SSD", opts="rw"),
            SimpleNamespace(mountpoint="/Volumes/Google Drive", opts="rw"),
            SimpleNamespace(mountpoint="/dev/disk1", opts="ro"),
        ]
        self.assertEqual(
            performance._filter_macos_partitions(parts),
            [("/", "Macintosh HD", "/"), ("Work SSD", "Work SSD", "/Volumes/Work SSD")],
        )
        with (
            patch.object(sys, "platform", "darwin"),
            patch("deskbar.performance.subprocess.run", return_value=subprocess.CompletedProcess([], 0, "Apple M3 Max\n", "")),
        ):
            self.assertEqual(performance._read_cpu_name(), "Apple M3 Max")

    def test_parse_macos_hardware_ports(self):
        raw = (
            "Hardware Port: Wi-Fi\n"
            "Device: en0\n"
            "Ethernet Address: aa:bb:cc:dd:ee:ff\n\n"
            "Hardware Port: USB 10/100/1000 LAN\n"
            "Device: en5\n"
            "Ethernet Address: 11:22:33:44:55:66\n"
        )
        stats = {
            "en0": SimpleNamespace(isup=True, speed=866),
            "en5": SimpleNamespace(isup=False, speed=0),
        }
        adapters, services = network.parse_macos_hardware_ports(raw, "en0", stats)
        self.assertEqual(len(adapters), 2)
        self.assertEqual((adapters[0].name, adapters[0].kind, adapters[0].connected, adapters[0].default_route), ("en0", "Wi-Fi", True, True))
        self.assertEqual((adapters[1].name, adapters[1].kind, adapters[1].connected, adapters[1].default_route), ("en5", "Ethernet", False, False))
        self.assertEqual(services, {1: "Wi-Fi", 2: "USB 10/100/1000 LAN"})

    def test_cleaner_non_windows_fast_path(self):
        with patch.object(sys, "platform", "darwin"):
            cleaner = system_cleaner.SystemCleaner()
            self.assertEqual(cleaner.installed_vendors(), (False, False))
            self.assertEqual(cleaner.kill_bloatware(), (0, 0.0))
            self.assertEqual(cleaner.optimize_ram(), 0.0)
            stats = cleaner.get_bloatware_stats()
            self.assertFalse(stats.razer_installed)
            self.assertFalse(stats.msi_installed)
            self.assertEqual(stats.razer_count, 0)

    def test_theme_macos_font_and_dark_mode(self):
        with patch.object(sys, "platform", "darwin"):
            css = theme.stylesheet(dark=True)
            self.assertIn("SF Pro Text", css)
            with patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, "Dark\n", "")):
                self.assertTrue(theme.is_windows_dark())
            with patch("subprocess.run", return_value=subprocess.CompletedProcess([], 1, "", "")):
                self.assertFalse(theme.is_windows_dark())


if __name__ == "__main__":
    unittest.main()
