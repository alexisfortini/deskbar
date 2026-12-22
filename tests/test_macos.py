from __future__ import annotations

import json
from pathlib import Path
import plistlib
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from deskbar import audio_bt, backdrop, display_power, macos_hotkey, network, performance, startup, system_cleaner, theme, updater, wallpaper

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
        with patch.object(sys, "platform", "darwin"), patch("deskbar.display_power.threading.Thread"):
            mgr = display_power.DisplayPowerManager()
            with patch.object(mgr, "_probe_macos_monitors", return_value=[]):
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

        with (
            patch.object(sys, "platform", "darwin"),
            patch("deskbar.wallpaper.subprocess.run", return_value=subprocess.CompletedProcess([], 0, "missing value\n", "")),
        ):
            self.assertEqual(wallpaper.WallpaperManager().get_current_wallpaper(), "")

    def test_startup_macos_launch_agent_lifecycle(self):
        with (
            tempfile.TemporaryDirectory(dir=ROOT) as tmp,
            patch.object(sys, "platform", "darwin"),
            patch("deskbar.startup._macos_launch_agent_path", return_value=Path(tmp) / "com.deskbar.app.plist"),
        ):
            plist_path = Path(tmp) / "com.deskbar.app.plist"
            real_py = Path(tmp) / "real-python"
            real_py.write_text("", encoding="utf-8")
            venv_bin = Path(tmp) / ".venv" / "bin"
            venv_bin.mkdir(parents=True)
            venv_py = venv_bin / "python"
            try:
                venv_py.symlink_to(real_py)
            except OSError:
                venv_py.write_text("", encoding="utf-8")
            mgr = startup.StartupManager()
            self.assertFalse(mgr.is_startup_enabled())
            self.assertFalse(mgr.is_boot_light_enabled())
            self.assertFalse(mgr.set_boot_light_enabled(True))
            with patch.object(sys, "executable", str(venv_py)):
                self.assertTrue(mgr.set_startup_enabled(True))
            self.assertTrue(mgr.is_startup_enabled())
            with plist_path.open("rb") as fh:
                payload = plistlib.load(fh)
            self.assertEqual(payload["ProgramArguments"][0], str(venv_bin.resolve() / "python"))
            self.assertTrue(mgr.set_startup_enabled(False))
            self.assertFalse(mgr.is_startup_enabled())


class MacOSPerformanceNetworkCleanerThemeTests(unittest.TestCase):
    def test_filter_macos_partitions_and_cpu_name(self):
        parts = [
            SimpleNamespace(mountpoint="/", opts="ro,local,rootfs"),
            SimpleNamespace(mountpoint="/System/Volumes/VM", opts="rw"),
            SimpleNamespace(mountpoint="/Volumes/Work SSD", opts="rw,local"),
            SimpleNamespace(mountpoint="/Volumes/Installer DMG", opts="ro,nosuid,local,quarantine"),
            SimpleNamespace(mountpoint="/Volumes/HiddenVol", opts="rw,dontbrowse"),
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

    def test_macos_apfs_data_volume_and_memory_used(self):
        mon = performance.PerformanceMonitor()
        fake_parts = [SimpleNamespace(mountpoint="/", opts="rw")]
        usage_calls: list[str] = []

        def fake_usage(path: str):
            usage_calls.append(path)
            return SimpleNamespace(used=279 * 1024**3, total=460 * 1024**3, free=157 * 1024**3, percent=65.0)

        fake_vm = SimpleNamespace(total=16 * 1024**3, available=4 * 1024**3, used=7 * 1024**3, percent=75.0)
        with (
            patch.object(sys, "platform", "darwin"),
            patch("deskbar.performance.os.path.exists", return_value=True),
            patch("deskbar.performance.psutil.disk_partitions", return_value=fake_parts),
            patch("deskbar.performance.psutil.disk_usage", side_effect=fake_usage),
            patch("deskbar.performance.psutil.virtual_memory", return_value=fake_vm),
            patch.object(mon, "_read_cloud_apps", return_value=[]),
        ):
            drives = mon._read_drives()
            snap = mon.snapshot(include_sync=False, include_gpu=False)
        self.assertEqual(usage_calls[0], "/System/Volumes/Data")
        self.assertEqual(drives[0].mountpoint, "/")
        self.assertAlmostEqual(drives[0].used_gb, 279.0)
        self.assertAlmostEqual(snap.memory_used_gb, 12.0)

    def test_parse_macos_hardware_ports(self):
        raw = (
            "Hardware Port: Wi-Fi\n"
            "Device: en0\n"
            "Ethernet Address: aa:bb:cc:dd:ee:ff\n\n"
            "Hardware Port: USB 10/100/1000 LAN\n"
            "Device: en5\n"
            "Ethernet Address: 11:22:33:44:55:66\n"
            "Hardware Port: Thunderbolt 1\n"
            "Device: en1\n"
            "Ethernet Address: 22:33:44:55:66:77\n"
        )
        stats = {
            "en0": SimpleNamespace(isup=True, speed=866),
            "en5": SimpleNamespace(isup=True, speed=0),
            "en1": SimpleNamespace(isup=True, speed=0),
        }
        adapters, services = network.parse_macos_hardware_ports(raw, "en0", stats)
        self.assertEqual(len(adapters), 3)
        self.assertEqual((adapters[0].name, adapters[0].kind, adapters[0].connected, adapters[0].default_route), ("en0", "Wi-Fi", True, True))
        self.assertEqual(services[1], "Wi-Fi")

        order_raw = (
            "(1) USB LAN\n"
            "(Hardware Port: USB 10/100/1000 LAN, Device: en5)\n\n"
            "(*) Disabled LAN\n"
            "(Hardware Port: Disabled LAN, Device: en9)\n\n"
            "(2) Wi-Fi\n"
            "(Hardware Port: Wi-Fi, Device: en0)\n"
        )
        order, dev_to_service = network._parse_macos_service_order(order_raw)
        self.assertEqual(order, ["USB LAN", "Wi-Fi"])
        self.assertEqual(dev_to_service, {"en5": "USB LAN", "en0": "Wi-Fi"})

        if_raw = (
            "en0: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500\n"
            "\tstatus: active\n"
            "en5: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500\n"
            "\tstatus: inactive\n"
        )
        active = network._parse_macos_ifconfig_active(if_raw)
        self.assertEqual(active, {"en0"})

        filtered, filtered_services = network.parse_macos_hardware_ports(
            raw, "en0", stats, active_devs=active, dev_to_service=dev_to_service
        )
        self.assertEqual([(a.name, a.kind, a.connected, a.default_route) for a in filtered], [
            ("en0", "Wi-Fi", True, True),
            ("en5", "Ethernet", False, False),
        ])
        self.assertEqual(filtered_services, {1: "Wi-Fi", 2: "USB LAN"})

    def test_macos_gpu_ioreg_parser(self):
        raw = (
            '"model" = "Apple M1 Pro"\n'
            '"PerformanceStatistics" = {"In use system memory"=370262016,'
            '"Alloc system memory"=4243636224,"Device Utilization %"=24,'
            '"Renderer Utilization %"=22}\n'
        )
        gpu = performance.parse_macos_gpu_ioreg(raw, 16 * 1024**3)
        self.assertIsNotNone(gpu)
        self.assertEqual(gpu.name, "Apple M1 Pro")
        self.assertEqual(gpu.utilization_pct, 24)
        self.assertAlmostEqual(gpu.vram_used_gb, 370262016 / (1024.0**3), places=3)
        self.assertAlmostEqual(gpu.vram_total_gb, 16.0, places=3)
        self.assertIsNone(gpu.temp_c)

    def test_macos_hidpi_scale_options_and_m1ddc_dispatch(self):
        modes = [
            (2056, 1329, 4112, 2658, 120.0, 0x3),
            (1728, 1117, 3456, 2234, 120.0, 0x2000007),
            (1728, 1080, 3456, 2160, 120.0, 0x3),  # wrong aspect ratio (16:10 vs notched)
            (1496, 967, 2992, 1934, 120.0, 0x3),
            (1312, 848, 2624, 1696, 120.0, 0x3),
            (1168, 755, 2336, 1510, 120.0, 0x3),
        ]
        cur_pct, rec_pct, supported, spec_map = display_power.build_macos_scale_options(modes, modes[1], modes[1])
        self.assertEqual(cur_pct, 200)
        self.assertEqual(rec_pct, 200)
        self.assertEqual(supported, (170, 200, 230, 265, 295))
        self.assertEqual(spec_map[200][:2], (1728, 1117))
        with patch.object(sys, "platform", "darwin"):
            mgr = display_power.DisplayPowerManager()
            mgr._monitors = [
                display_power.MonitorInfo("macos-cg:2", "Dell", 50, "m1ddc", 2, brightness_supported=True)
            ]
            mgr._macos_m1ddc_map = {2: 1}
            with patch("deskbar.display_power._macos_m1ddc_set_luminance", return_value=True) as mock_set:
                self.assertTrue(mgr.set_monitor_brightness("macos-cg:2", 75))
                mock_set.assert_called_once_with(1, 75)
                self.assertEqual(mgr.get_brightness(), 75)

    def test_macos_bluetooth_audio_parser_and_blueutil_toggle(self):
        raw_bt = json.dumps(
            {
                "SPBluetoothDataType": [
                    {
                        "device_connected": [
                            {"Bose QC45": {"device_address": "11:22:33:44:55:66", "device_minorType": "Headphones"}}
                        ],
                        "device_not_connected": [
                            {"AirPods Pro": {"device_address": "40:ED:CF:D4:62:D7", "device_minorType": "Headphones"}},
                            {"Magic Keyboard": {"device_address": "64:0B:D7:0F:5C:80", "device_minorType": "Keyboard"}},
                            {"iPhone": {"device_address": "44:63:B6:4B:5A:23"}},
                        ],
                    }
                ]
            }
        )
        bt_items = audio_bt.parse_macos_bluetooth_audio(raw_bt)
        self.assertEqual(
            bt_items,
            [
                ("Bose QC45", "11:22:33:44:55:66", True),
                ("AirPods Pro", "40:ED:CF:D4:62:D7", False),
            ],
        )
        with patch.object(sys, "platform", "darwin"):
            mgr = audio_bt.AudioBluetoothManager()
            connected_out = [
                audio_bt.AudioDeviceItem("mac-out:AirPods Pro", "AirPods Pro", "AirPods Pro", True, False, True, "bluetooth")
            ]
            with (
                patch("deskbar.audio_bt.shutil.which", side_effect=lambda name: f"/opt/homebrew/bin/{name}"),
                patch("deskbar.audio_bt.subprocess.run", return_value=subprocess.CompletedProcess([], 0, "", "")) as mock_run,
                patch.object(mgr, "_macos_devices", return_value=(connected_out, [])),
                patch.object(mgr, "set_default_endpoint", return_value=True) as mock_route,
            ):
                self.assertTrue(mgr.toggle_bluetooth_device("mac-bt:40:ED:CF:D4:62:D7", True))
                self.assertEqual(mock_run.call_args.args[0], ["blueutil", "--connect", "40:ED:CF:D4:62:D7"])
                mock_route.assert_called_once_with("mac-out:AirPods Pro")

    def test_macos_hotkey_parser_and_template_tray_icon(self):
        self.assertEqual(macos_hotkey.parse_macos_hotkey("Ctrl+Shift+Space"), (0x1200, 0x31))
        self.assertEqual(macos_hotkey.parse_macos_hotkey("Cmd+Option+K"), (0x0900, 0x28))
        self.assertIsNone(macos_hotkey.parse_macos_hotkey("Space"))
        self.assertIsNone(macos_hotkey.parse_macos_hotkey("Ctrl+UnknownKey"))

        from PySide6.QtWidgets import QApplication
        from deskbar.ui import create_tray_icon

        _ = QApplication.instance() or QApplication([])
        with patch.object(sys, "platform", "darwin"):
            icon = create_tray_icon(awake=True, template=True)
            self.assertFalse(icon.isNull())
            self.assertTrue(icon.isMask())

    def test_macos_coreaudio_switching_without_switchaudiosource(self):
        mgr = audio_bt.AudioBluetoothManager()
        with patch.object(sys, "platform", "darwin"):
            with (
                patch("deskbar.audio_bt._mac_coreaudio_set_default", return_value=True) as mock_ca,
                patch("deskbar.audio_bt.shutil.which", return_value=None),
            ):
                self.assertTrue(mgr.set_default_endpoint("mac-out:MacBook Pro Speakers"))
                mock_ca.assert_called_once_with("MacBook Pro Speakers", is_input=False)
            with (
                patch("deskbar.audio_bt._mac_coreaudio_set_default", return_value=False),
                patch("deskbar.audio_bt.shutil.which", return_value="/opt/homebrew/bin/SwitchAudioSource"),
                patch("deskbar.audio_bt.subprocess.run", return_value=subprocess.CompletedProcess([], 0, "", "")) as mock_run,
            ):
                self.assertTrue(mgr.set_default_endpoint("mac-out:External DAC"))
                self.assertEqual(mock_run.call_args.args[0], ["SwitchAudioSource", "-t", "output", "-s", "External DAC"])

    def test_macos_backdrop_and_vibrancy_stylesheet(self):
        with patch.object(sys, "platform", "darwin"):
            css_dark = theme.stylesheet(dark=True)
            css_light = theme.stylesheet(dark=False)
            css_hc = theme.stylesheet(dark=True, high_contrast=True)
            self.assertIn("rgba(11, 13, 18, 0.78)", css_dark)
            self.assertIn("rgba(235, 238, 243, 0.80)", css_light)
            self.assertIn("background: #000000;", css_hc)
            with patch.dict("os.environ", {"QT_QPA_PLATFORM": "offscreen"}):
                res = backdrop.apply_backdrop(123, dark=True)
                self.assertFalse(res.enabled)
                self.assertEqual(res.mode, "dark")
            fake_res = backdrop.BackdropResult(enabled=True, mode="dark", error="", translucent=True)
            with patch("deskbar.backdrop._apply_macos_backdrop", return_value=fake_res) as mock_mac:
                self.assertEqual(backdrop.apply_backdrop(123, dark=True), fake_res)
                mock_mac.assert_called_once_with(123, dark=True)

    def test_macos_link_speeds_and_dmg_updater(self):
        if_raw = (
            "en5: flags=8863<UP,BROADCAST,RUNNING> mtu 1500\n"
            "\tmedia: autoselect (1000baseT <full-duplex>)\n"
            "\tstatus: active\n"
            "en6: flags=8863<UP,BROADCAST,RUNNING> mtu 1500\n"
            "\tmedia: autoselect (2500baseT <full-duplex>)\n"
            "\tstatus: active\n"
        )
        self.assertEqual(network._parse_macos_ifconfig_speeds(if_raw), {"en5": 1_000_000_000, "en6": 2_500_000_000})

        ap_raw = (
            "          Status: Connected\n"
            "          Current Network Information:\n"
            "              PHY Mode: 802.11ac\n"
            "              Transmit Rate: 650\n"
            "          Other Local Wi-Fi Networks:\n"
            "              Transmit Rate: 999\n"
        )
        self.assertEqual(network._parse_macos_airport_tx_rate(ap_raw), 650_000_000)

        hw_raw = "Hardware Port: Wi-Fi\nDevice: en0\n"
        adapters, _ = network.parse_macos_hardware_ports(
            hw_raw,
            "en0",
            {"en0": SimpleNamespace(isup=True, speed=0)},
            active_devs={"en0"},
            dev_to_service={"en0": "Wi-Fi"},
            link_speeds={"en0": 650_000_000},
        )
        self.assertEqual(adapters[0].link_speed, "650 Mbps")

        fake_release = json.dumps(
            {
                "tag_name": "v9.0.0",
                "html_url": "https://github.com/example/deskbar/releases/tag/v9.0.0",
                "assets": [
                    {
                        "name": "Deskbar-Setup-9.0.0.exe",
                        "browser_download_url": "https://github.com/example/deskbar/releases/download/v9.0.0/Deskbar-Setup-9.0.0.exe",
                    },
                    {
                        "name": "Deskbar-9.0.0-macOS-arm64.dmg",
                        "browser_download_url": "https://github.com/example/deskbar/releases/download/v9.0.0/Deskbar-9.0.0-macOS-arm64.dmg",
                    },
                    {
                        "name": "SHA256SUMS-macOS.txt",
                        "browser_download_url": "https://github.com/example/deskbar/releases/download/v9.0.0/SHA256SUMS-macOS.txt",
                    },
                ],
            }
        ).encode("utf-8")

        class _Resp:
            def __init__(self, body: bytes):
                self._body = body
            def read(self, *_args):
                return self._body
            def __enter__(self):
                return self
            def __exit__(self, *_args):
                return False

        with (
            patch.object(sys, "platform", "darwin"),
            patch("deskbar.updater.platform.machine", return_value="arm64"),
            patch("deskbar.updater.urllib.request.urlopen", return_value=_Resp(fake_release)),
        ):
            res = updater.check_for_update("0.4.0", "example/deskbar")
        self.assertEqual(res.status, "update_available")
        self.assertEqual(res.installer_name, "Deskbar-9.0.0-macOS-arm64.dmg")
        self.assertTrue(res.checksums_url.endswith("SHA256SUMS-macOS.txt"))
        self.assertEqual(
            updater.parse_sha256sums("a" * 64 + "  /Users/dev/Deskbar-9.0.0-macOS-arm64.dmg"),
            {"Deskbar-9.0.0-macOS-arm64.dmg": "a" * 64},
        )

    def test_macos_tray_omits_context_menu_for_left_click_toggle(self):
        from PySide6.QtWidgets import QApplication
        from deskbar.config import AppConfig
        from deskbar.rgb_engine import RGBEngine
        from deskbar.ui import DeskbarWindow

        _ = QApplication.instance() or QApplication([])
        with patch.object(sys, "platform", "darwin"):
            cfg = AppConfig()
            win = DeskbarWindow(
                cfg,
                RGBEngine(cfg),
                audio_bt.AudioBluetoothManager(),
                display_power.DisplayPowerManager(),
                system_cleaner.SystemCleaner(),
                wallpaper.WallpaperManager(),
                preview=True,
            )
            try:
                self.assertIsNone(win.tray.contextMenu())
                self.assertIsNotNone(win._tray_menu)
            finally:
                win.shutdown()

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
            self.assertIn(".AppleSystemUIFont", css)
            with patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, "Dark\n", "")):
                self.assertTrue(theme.is_windows_dark())
            with patch("subprocess.run", return_value=subprocess.CompletedProcess([], 1, "", "")):
                self.assertFalse(theme.is_windows_dark())


if __name__ == "__main__":
    unittest.main()
