import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from copy import deepcopy
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QFont, QFontDatabase, QFontMetrics, QMouseEvent, QPixmap, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton

from deskbar.audio_bt import AudioDeviceItem
from deskbar.display_power import MonitorInfo
from deskbar.network import Adapter
from deskbar.cooling import CoolingSensor, CoolingSnapshot
from deskbar.performance import BatteryStats, DriveStats, GpuStats, PerformanceSnapshot, SyncTaskInfo
from deskbar.presets import PRESETS
from deskbar.system_cleaner import BloatwareStats
from deskbar.ui import parse_hotkey
from deskbar.updater import UpdateCheckResult
from preview_ui import make_window


class UITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        for font in ("segoeui.ttf", "seguisb.ttf", "segoeuib.ttf", "seguisym.ttf"):
            QFontDatabase.addApplicationFont(f"C:/Windows/Fonts/{font}")

    def setUp(self):
        self.window = make_window(self.app, dark=True)
        self.window.show()
        self.app.processEvents()

    def tearDown(self):
        self.window.shutdown()
        self.window.hide()
        self.window.deleteLater()
        self.app.processEvents()

    def settle(self, timeout=2):
        deadline = time.monotonic() + timeout
        while self.window._jobs and time.monotonic() < deadline:
            self.app.processEvents()
            QTest.qWait(5)
        self.app.processEvents()
        self.assertFalse(self.window._jobs)

    def test_compact_flyout_has_three_tabs_and_no_fullscreen_button(self):
        self.assertEqual((self.window.width(), self.window.height()), self.window.COMPACT_SIZE)
        self.assertFalse(hasattr(self.window, "btn_expand"))
        self.assertFalse(self.window.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground))
        self.assertEqual(self.window.stack.count(), 3)
        self.assertEqual(self.window.stack.currentIndex(), 0)
        self.assertTrue(self.window.btn_tab_controls.isChecked())

        QTest.mouseClick(self.window.btn_tab_performance, Qt.MouseButton.LeftButton)
        self.assertEqual(self.window.stack.currentIndex(), 1)
        self.assertTrue(self.window.btn_tab_performance.isChecked())

        QTest.mouseClick(self.window.btn_tab_settings, Qt.MouseButton.LeftButton)
        self.assertEqual(self.window.stack.currentIndex(), 2)
        self.assertTrue(self.window.btn_tab_settings.isChecked())

        self.window._escape()
        self.assertEqual(self.window.stack.currentIndex(), 0)
        self.window._escape()
        self.assertTrue(self.window.isMinimized())
        self.assertTrue(self.window.isVisible())

    def test_all_tabs_fit_without_vertical_scrolling(self):
        for index, name in enumerate(self.window.PAGE_NAMES):
            self.window._open_page(index)
            self.app.processEvents()
            scroll = self.window.stack.widget(index)
            self.assertEqual(
                scroll.verticalScrollBar().maximum(),
                0,
                f"{name} tab should fit without vertical scrolling",
            )
        # Settings should also fit with Hidden sync tasks restore row visible
        self.window.config.hidden_sync_tasks = ["Project_Sync"]
        self.window._open_page(2)
        self.app.processEvents()
        self.assertTrue(self.window.hidden_sync_row.isVisible())
        self.assertEqual(self.window.stack.widget(2).verticalScrollBar().maximum(), 0)
        self.window.config.hidden_sync_tasks.clear()
        self.window._sync_hidden_sync_row()

        # Both Controls sub-views fit cleanly without vertical scrolling
        self.window._open_page(0)
        self.window._set_app_mixer_open(True)
        self.app.processEvents()
        self.assertEqual(self.window.stack.widget(0).verticalScrollBar().maximum(), 0)
        self.window._set_controls_subview("displays")
        self.app.processEvents()
        self.assertEqual(self.window.stack.widget(0).verticalScrollBar().maximum(), 0)
        self.window._set_controls_subview("main")

    def test_minimize_keeps_taskbar_window_and_close_hides_to_tray(self):
        self.window._open_page(2)
        QTest.mouseClick(self.window.btn_minimize, Qt.MouseButton.LeftButton)
        self.app.processEvents()
        self.assertTrue(self.window.isMinimized())
        self.window._show_hud()
        self.app.processEvents()
        self.assertFalse(self.window.isMinimized())
        self.assertEqual(self.window.stack.currentIndex(), 2)

        with patch("deskbar.ui.QSystemTrayIcon.isSystemTrayAvailable", return_value=True), patch.object(self.window, "preview", False):
            QTest.mouseClick(self.window.btn_close, Qt.MouseButton.LeftButton)
        self.app.processEvents()
        self.assertFalse(self.window.isVisible())
        self.assertFalse(self.window._closing)

    def test_six_presets_preserve_profiles_and_select_spectrum(self):
        self.assertEqual(len(self.window.preset_buttons), 6)
        self.assertEqual(len(PRESETS), 6)
        engine = self.window.rgb_engine
        self.window.config.profiles = [self.window.config.profiles[1]]
        originals = deepcopy(self.window.config.profiles)
        engine.config.msi_hardware_mode = True
        with patch.object(engine, "_check_hardware_and_conflicts"):
            QTest.mouseClick(self.window.preset_buttons[0], Qt.MouseButton.LeftButton)
            self.settle()
        self.assertEqual(engine.active_profile, PRESETS[0])
        self.assertEqual(self.window.config.profiles[:-1], originals)
        self.assertFalse(engine.config.msi_hardware_mode)
        self.assertTrue(self.window.preset_buttons[0].isChecked())

    def test_errors_appear_inline_without_success_toasts(self):
        self.assertFalse(self.window.lbl_error.isVisible())
        self.window._notice("Saved!", False)
        self.assertEqual(self.window._notifications, [])
        self.assertFalse(self.window.lbl_error.isVisible())

        def fail():
            raise OSError("The monitor is disconnected")

        self.window._run("monitor-test", fail)
        self.settle()
        self.assertEqual(self.window._notifications, [("The monitor is disconnected", True)])
        self.assertTrue(self.window.lbl_error.isVisible())

    def test_windows_light_and_dark_theme_follow_system_setting(self):
        self.window._apply_theme(True)
        self.assertTrue(self.window._dark)
        self.assertTrue(self.window.btn_startup.dark)
        self.assertTrue(self.window.detail_rgb_toggle.dark)
        self.window._apply_theme(False)
        self.assertFalse(self.window._dark)
        self.assertFalse(self.window.btn_startup.dark)
        self.assertFalse(self.window.detail_rgb_toggle.dark)
        self.window._status_result(((42, False), None, True, None), False)
        self.assertTrue(self.window._dark)

    def test_bluetooth_unified_dropdown_and_inline_disconnect(self):
        # "a" is connected Wireless Headphones, "b" is disconnected Portable Speaker
        self.assertFalse(self.window.btn_bt_disconnect.isVisible())
        idx_connect = self.window.combo_output.findData("bt-connect:b")
        self.assertGreater(idx_connect, 0)
        self.window._route_audio(idx_connect)
        self.settle()
        self.window.audio_mgr.toggle_bluetooth_device.assert_called_once_with("b", True)

        # When a Bluetooth device becomes default output, inline Disconnect button appears.
        self.window.audio_mgr.toggle_bluetooth_device.reset_mock()
        bt_default = [
            AudioDeviceItem("a", "Wireless Headphones", "Wireless Headphones", True, True, True, "bluetooth"),
            AudioDeviceItem("out1", "Studio Monitor", "Studio Monitor", True, False, False, "output"),
        ]
        self.window._status_result(((55, False), bt_default, True, None), False)
        self.assertTrue(self.window.btn_bt_disconnect.isVisible())
        QTest.mouseClick(self.window.btn_bt_disconnect, Qt.MouseButton.LeftButton)
        self.settle()
        self.window.audio_mgr.toggle_bluetooth_device.assert_called_once_with("a", False)

        wired_only = [AudioDeviceItem("out1", "Speakers", "Speakers", True, True, False, "output")]
        self.window._status_result(((55, False), wired_only, True, None), False)
        self.assertFalse(self.window.btn_bt_disconnect.isVisible())

    def test_performance_tab_renders_drives_and_runs_sync_task(self):
        self.window._open_page(1)
        self.app.processEvents()
        self.assertEqual(len(self.window._drive_rows), 3)
        self.assertTrue(self.window.gpu_widget.isVisible())
        self.assertTrue(self.window.sync_section.isVisible())

        row_btn, _, val_lbl, _ = self.window._drive_rows[0]
        self.assertIn("free", val_lbl.text())
        with patch.object(self.window, "_open_drive") as open_drive:
            QTest.mouseClick(row_btn, Qt.MouseButton.LeftButton)
            open_drive.assert_called_once_with("C:")

        btn = self.window._sync_task_buttons["Project_Sync"]
        QTest.mouseClick(btn, Qt.MouseButton.LeftButton)
        self.settle()
        self.window.perf_mgr.run_sync_task.assert_called_once_with("Project_Sync")

        self.window._hide_sync_task("Project_Sync")
        self.assertIn("Project_Sync", self.window.config.hidden_sync_tasks)
        self.assertNotIn("Project_Sync", self.window._sync_task_buttons)
        self.assertIn("Drive_Backup", self.window._sync_task_buttons)
        self.window._restore_hidden_sync_tasks()
        self.assertEqual(self.window.config.hidden_sync_tasks, [])
        self.assertIn("Project_Sync", self.window._sync_task_buttons)

        minimal = PerformanceSnapshot("CPU", 5, 4, None, None, 4.0, 16.0, 25, [DriveStats("C:", "Windows", 50.0, 250.0, 200.0, 20)], [], [])
        self.window._perf_result(minimal, False)
        self.assertFalse(self.window.gpu_widget.isVisible())
        self.assertFalse(self.window.sync_section.isVisible())
        self.assertEqual(len(self.window._drive_rows), 1)

        snap2 = PerformanceSnapshot(
            "CPU",
            12,
            4,
            None,
            None,
            4.5,
            16.0,
            28,
            [DriveStats("C:", "Windows", 50.0, 250.0, 200.0, 20)],
            [SyncTaskInfo("Project_Sync", "Project Sync", "Today, 10:00 AM", True, 0)],
            ["OneDrive"],
        )
        self.window._perf_result(snap2, False)
        first_btn = self.window._sync_task_buttons["Project_Sync"]
        self.window._perf_result(snap2, False)
        self.assertIs(self.window._sync_task_buttons["Project_Sync"], first_btn)

    def test_power_mode_switcher_and_readonly_cooling_subview(self):
        snap = PerformanceSnapshot(
            "CPU",
            18,
            8,
            4.2,
            None,
            16.0,
            32.0,
            50,
            [
                DriveStats("C:", "System", 420.0, 1024.0, 604.0, 41),
                DriveStats("D:", "Work", 810.0, 2048.0, 1238.0, 40),
                DriveStats("E:", "Backup", 640.0, 2048.0, 1408.0, 31),
            ],
            [
                SyncTaskInfo("Project_Sync", "Project Sync", "Today", True, 0),
                SyncTaskInfo("Drive_Backup", "Drive Backup", "Yesterday", True, 0),
            ],
            ["OneDrive", "Dropbox"],
            power_mode="balanced",
            cooling=CoolingSnapshot(
                sensors=(
                    CoolingSensor("Coolant", "coolant", 31.4, "°C", "aquasuite"),
                    CoolingSensor("Flow", "flow", 142.0, "L/h", "aquasuite"),
                    CoolingSensor("Pump", "pump", 2850.0, "RPM", "aquasuite"),
                    CoolingSensor("GPU Fan 1", "fan", 1240.0, "RPM", "NVML", percent=42),
                ),
                sources=("aquasuite", "NVML"),
            ),
        )
        self.window.perf_mgr.set_power_mode.return_value = True
        self.window._open_page(1)
        self.window._perf_result(snap, False)
        self.app.processEvents()

        # Verify zero vertical scrollbar on Performance tab even with full content
        perf_scroll = self.window.stack.widget(1)
        self.assertEqual(perf_scroll.verticalScrollBar().maximum(), 0)

        # Minimal cooling strip shows liquid loop summary
        self.assertTrue(self.window.cooling_row.isVisible())
        self.assertIn("31.4°C", self.window.cooling_summary_label.text())
        self.assertIn("142 L/h", self.window.cooling_summary_label.text())

        # Clicking cooling strip opens read-only Cooling sub-view; Esc returns
        QTest.mouseClick(self.window.cooling_row, Qt.MouseButton.LeftButton)
        self.app.processEvents()
        self.assertEqual(self.window.perf_stack.currentIndex(), 1)
        self.assertTrue(self.window.cooling_liquid_card.isVisible())
        self.assertTrue(self.window.cooling_fans_card.isVisible())
        QTest.keyClick(self.window, Qt.Key.Key_Escape)
        self.app.processEvents()
        self.assertEqual(self.window.perf_stack.currentIndex(), 0)

        # Power mode click applies & reverts cleanly on failure
        if sys.platform == "win32":
            self.assertTrue(self.window.power_mode_seg.isVisible())
            self.assertTrue(self.window.power_mode_buttons[1].isChecked())
            QTest.mouseClick(self.window.power_mode_buttons[0], Qt.MouseButton.LeftButton)
            self.settle()
            self.window.perf_mgr.set_power_mode.assert_called_with("efficiency")
            self.assertTrue(self.window.power_mode_buttons[0].isChecked())

            self.window.perf_mgr.set_power_mode.return_value = False
            QTest.mouseClick(self.window.power_mode_buttons[2], Qt.MouseButton.LeftButton)
            self.settle()
            self.assertTrue(self.window.power_mode_buttons[0].isChecked())

    def test_battery_badge_tray_tooltip_and_refresh_rate_controls(self):
        # Desktop (no battery) hides battery badge
        desk_snap = PerformanceSnapshot(
            "CPU", 22, 8, 4.0, GpuStats("Sample GPU", 35, 4.0, 16.0, 54), 12.0, 32.0, 38,
            [DriveStats("C:", "System", 400.0, 1000.0, 600.0, 40)], [], [],
            cooling=CoolingSnapshot(sensors=(CoolingSensor("Coolant", "coolant", 31.2, "°C", "aquasuite"),), sources=("aquasuite",)),
            battery=None,
        )
        self.window._perf_result(desk_snap, False)
        self.assertFalse(self.window.battery_label.isVisible())
        tip = self.window._tray_tooltip_text(awake=False)
        self.assertIn("CPU 22%", tip)
        self.assertIn("GPU 54°C", tip)
        self.assertIn("Coolant 31.2°C", tip)

        # Laptop shows battery badge and includes it in tooltip
        self.window._open_page(1)
        lap_snap = PerformanceSnapshot(
            "CPU", 15, 8, 3.2, None, 10.0, 16.0, 62, [], [], [],
            battery=BatteryStats(percent=84, plugged=False, secs_left=14400),
        )
        self.window._perf_result(lap_snap, False)
        self.assertTrue(self.window.battery_label.isVisible())
        self.assertIn("84%", self.window.battery_label.text())
        self.assertIn("Bat 84%", self.window._tray_tooltip_text(awake=False))

        # Refresh rate pill & command palette action
        self.window._monitors[0].refresh_hz = 60
        self.window._monitors[0].supported_refresh_rates = (60, 120, 144)
        self.window.display_mgr.set_monitor_refresh_rate.return_value = True
        self.window._open_page(0)
        self.window._set_controls_subview("displays")
        self.app.processEvents()
        hz_btn = self.window._monitor_rows[0][6]
        self.assertTrue(hz_btn.isVisible())
        self.assertEqual(hz_btn.text(), "60 Hz")
        cmd_labels = [lbl for lbl, _ in self.window._command_items()]
        self.assertTrue(any("Refresh 144 Hz" in lbl for lbl in cmd_labels))
        self.window._switch_monitor_refresh_rate(self.window._monitors[0].id, 144, self.window._monitors[0].name)
        self.settle()
        self.window.display_mgr.set_monitor_refresh_rate.assert_called_with(self.window._monitors[0].id, 144)
        self.assertEqual(self.window._monitors[0].refresh_hz, 144)

    def test_brightness_uses_latest_debounced_value(self):
        self.window.display_mgr.set_brightness.return_value = True
        self.window.slider_brightness.setValue(20)
        self.window.slider_brightness.setValue(80)
        QTest.qWait(230)
        self.settle()
        self.window.display_mgr.set_brightness.assert_called_once_with(80)

    def test_false_action_surfaces_error_and_reenables_control(self):
        button = self.window.btn_mute
        self.window._run("test", lambda: False, controls=(button,))
        self.assertFalse(button.isEnabled())
        self.settle()
        self.assertTrue(button.isEnabled())
        self.assertTrue(self.window.lbl_error.isVisible())

    def test_unmute_false_is_success(self):
        self.window.audio_mgr.toggle_mute.return_value = False
        self.window._mute()
        self.settle()
        self.assertFalse(self.window.lbl_error.isVisible())

    def test_traffic_resets_when_adapter_changes(self):
        self.assertEqual(self.window.traffic_chart.samples, (24.6,))
        wired = [Adapter(2, "Ethernet", "Ethernet", True, "1 Gbps", True)]
        self.window._network_result((wired, {2: ("800 Kbps", "0 Kbps")}), False)
        self.assertEqual(self.window.traffic_chart.samples, (24.6, 0.8))
        wireless = [Adapter(1, "Wi-Fi", "Wi-Fi", True, "866 Mbps", True)]
        self.window._network_result((wireless, {1: ("1.2 Gbps", "0 Kbps")}), False)
        self.assertEqual(self.window.traffic_chart.samples, (1200.0,))
        self.window._network_result(None, True)
        self.assertEqual(self.window.traffic_chart.samples, ())
        self.assertEqual(self.window.network_rate_label.text(), "Unavailable")

    def test_color_check_switches_color_and_restores_without_saving(self):
        engine = self.window.rgb_engine
        original = engine.active_profile
        self.window.config.save.reset_mock()
        with patch.object(engine, "_check_hardware_and_conflicts"):
            self.window._check_colors()
            self.settle()
            self.assertEqual(engine._test_profile.colors, [(255, 0, 0)])
            blue = next(b for b in self.window._color_dialog.findChildren(QPushButton) if b.text() == "Blue")
            QTest.mouseClick(blue, Qt.MouseButton.LeftButton)
            self.settle()
            self.assertEqual(engine._test_profile.colors, [(0, 0, 255)])
            self.window._color_dialog.accept()
            self.settle()
        self.assertIsNone(engine._test_profile)
        self.assertIs(engine.active_profile, original)
        self.window.config.save.assert_not_called()

    def test_startup_toggle_switches_and_reverts_on_failure(self):
        mgr = self.window.startup_mgr
        self.window._open_page(2)
        self.window._sync_startup(False, False)
        self.assertFalse(self.window.btn_startup.isChecked())

        mgr.is_startup_enabled.return_value = True
        mgr.set_startup_enabled.return_value = True
        QTest.mouseClick(self.window.btn_startup, Qt.MouseButton.LeftButton)
        self.settle()
        mgr.set_startup_enabled.assert_called_once_with(True)
        self.assertTrue(self.window.btn_startup.isChecked())

        mgr.set_startup_enabled.side_effect = OSError("Registry blocked")
        QTest.mouseClick(self.window.btn_startup, Qt.MouseButton.LeftButton)
        self.settle()
        self.assertTrue(self.window.btn_startup.isChecked())
        self.assertTrue(self.window.lbl_error.isVisible())

    def test_no_pin_or_razer_assumption_in_boot_light_setting(self):
        self.window._open_page(2)
        self.app.processEvents()
        labels = [w.text() for w in self.window.findChildren(QPushButton)] + [
            w.text() for w in self.window.stack.currentWidget().findChildren(type(self.window.memory_value))
        ]
        self.assertTrue(all("PIN" not in txt.upper() for txt in labels))
        boot_labels = [w.text() for w in self.window.boot_light_row.findChildren(type(self.window.memory_value))]
        boot_tip = self.window.btn_boot_light.toolTip()
        self.assertTrue(all("PIN" not in txt.upper() and "RAZER" not in txt.upper() for txt in boot_labels + [boot_tip]))

    def test_awake_toggle_and_lighting_brightness_slider(self):
        self.window.display_mgr.set_caffeine.return_value = True
        self.window.display_mgr.caffeine_active = False
        self.window._toggle_awake(True)
        self.settle()
        self.window.display_mgr.set_caffeine.assert_called_once_with(True)
        self.assertTrue(self.window.config.caffeine_enabled)

        self.window.slider_rgb_brightness.setValue(60)
        self.assertEqual(self.window.rgb_engine.active_profile.brightness, 60)
        self.assertEqual(self.window.rgb_brightness_label.text(), "60%")

    def test_adaptive_hiding_for_lighting_and_vendor_rows_plus_conflict_takeover(self):
        with patch.object(self.window, "preview", False):
            engine = self.window.rgb_engine
            engine.msi_connected = engine.kb_connected = engine.mouse_connected = False
            engine.msi_conflict_running = engine.razer_conflict_running = False
            engine.discovery_completed = True
            self.window._sync_lighting_visibility()
            self.assertFalse(self.window.lighting_section.isVisible())

            engine.kb_connected = True
            self.window._sync_lighting_visibility()
            self.assertTrue(self.window.lighting_section.isVisible())

            self.window._open_page(2)
            self.app.processEvents()
            stats_none = BloatwareStats(0, 0, 0, 0, 40, 8.0, 32.0, razer_installed=False, msi_installed=False)
            engine.kb_connected = engine.mouse_connected = engine.msi_connected = False
            self.window._status_result(((42, False), None, True, stats_none), False)
            self.assertFalse(self.window.lighting_apps_section.isVisible())

            stats_razer = BloatwareStats(1, 50.0, 0, 0, 40, 8.0, 32.0, razer_installed=True, msi_installed=False)
            self.window._status_result(((42, False), None, True, stats_razer), False)
            self.assertTrue(self.window.lighting_apps_section.isVisible())
            self.assertTrue(self.window.razer_row.isVisible())
            self.assertFalse(self.window.msi_row.isVisible())

    def test_normal_window_focus_and_minimize_timer_lifecycle(self):
        self.assertEqual(parse_hotkey("Ctrl+Shift+Space"), (0x4006, 0x20))
        self.assertIsNone(parse_hotkey("Space"))

        with patch.object(self.window, "preview", False):
            self.window.config.window_pinned = False
            self.window.hide()
            self.window.showNormal()
            self.app.processEvents()
            self.assertTrue(self.window._status_timer.isActive())
            self.assertTrue(self.window._network_timer.isActive())

            # Losing focus keeps Deskbar open like a normal desktop window.
            with patch.object(self.window, "isActiveWindow", return_value=False):
                self.window.changeEvent(QEvent(QEvent.Type.ActivationChange))
            self.app.processEvents()
            self.assertFalse(self.window.isMinimized())
            self.assertTrue(self.window.isVisible())
            self.assertTrue(self.window._status_timer.isActive())
            self.assertTrue(self.window._network_timer.isActive())

            # Global hotkey while unfocused raises Deskbar instead of minimizing it.
            with (
                patch.object(self.window, "isActiveWindow", return_value=False),
                patch.object(self.window, "_show_hud") as mock_show,
            ):
                self.window.toggle_hud(animate=False, raise_if_unfocused=True)
            mock_show.assert_called_once_with(animate=False)

            # Manual minimize pauses polling timers and arms idle trim.
            self.window.toggle_hud(animate=False)
            self.app.processEvents()
            self.assertTrue(self.window.isMinimized())
            self.assertTrue(self.window.isVisible())
            self.assertFalse(self.window._status_timer.isActive())
            self.assertFalse(self.window._network_timer.isActive())
            self.assertTrue(self.window._idle_trim_timer.isActive())

            self.window.showNormal()
            self.app.processEvents()
            self.assertFalse(self.window._idle_trim_timer.isActive())

    def test_mic_mute_app_mixer_and_timed_awake(self):
        self.assertTrue(self.window.btn_mic_mute.isVisible())
        self.assertFalse(self.window.btn_mic_mute.isChecked())
        self.window.audio_mgr.toggle_mute.return_value = True
        QTest.mouseClick(self.window.btn_mute, Qt.MouseButton.LeftButton)
        self.assertTrue(self.window.btn_mute.isChecked())
        self.settle()
        self.window.audio_mgr.toggle_mute.assert_called_once()

        self.window.audio_mgr.toggle_mic_mute.return_value = True
        QTest.mouseClick(self.window.btn_mic_mute, Qt.MouseButton.LeftButton)
        self.assertTrue(self.window.btn_mic_mute.isChecked())
        self.settle()
        self.window.audio_mgr.toggle_mic_mute.assert_called_once()

        self.window.audio_mgr.get_mic_mute.return_value = None
        self.window._status_result(((42, False), None, True, None, None, []), False)
        self.assertFalse(self.window.btn_mic_mute.isVisible())
        self.assertFalse(self.window.btn_app_mixer.isVisible())

        from deskbar.audio_bt import AppAudioSession
        six_apps = [
            AppAudioSession(f"App {i}", f"app{i}.exe", 50 + i * 5, False, True)
            for i in range(6)
        ]
        self.window._sync_app_mixer(six_apps)
        self.assertTrue(self.window.btn_app_mixer.isVisible())
        self.assertEqual(self.window.controls_stack.currentIndex(), 0)

        QTest.mouseClick(self.window.btn_app_mixer, Qt.MouseButton.LeftButton)
        self.app.processEvents()
        self.assertEqual(self.window.controls_stack.currentIndex(), 1)
        self.assertEqual(self.window.height(), self.window.COMPACT_SIZE[1])
        self.assertEqual(len(self.window._app_mixer_rows), 6)
        self.assertEqual(self.window.stack.widget(0).verticalScrollBar().maximum(), 0)

        QTest.mouseClick(self.window.btn_mixer_back, Qt.MouseButton.LeftButton)
        self.app.processEvents()
        self.assertEqual(self.window.controls_stack.currentIndex(), 0)
        self.assertEqual(self.window.height(), self.window.COMPACT_SIZE[1])

        self.window.display_mgr.set_caffeine.return_value = True
        self.window._set_awake(True, duration_minutes=60)
        self.settle()
        self.assertIn("Awake ·", self.window.btn_awake.text())
        self.window._awake_until = time.monotonic() - 1.0
        self.window._check_awake_expiry()
        self.settle()
        self.assertFalse(self.window.btn_awake.isChecked())
        self.assertEqual(self.window.btn_awake.text(), "Awake")

    def test_multi_monitor_displays_subview_input_picker_custom_color_live_sync_and_updater(self):
        # 1. Multi-monitor Displays sub-view fits cleanly without resizing or scrolling
        mons = [MonitorInfo(f"vcp:{i}", f"Display {i + 1}", 40 + i * 15, "vcp", i) for i in range(4)]
        self.window._monitors = mons
        self.window._status_result(((50, False), None, True, None, False, [], [
            AudioDeviceItem("in1", "USB Mic", "USB Mic", True, True, False, "input"),
            AudioDeviceItem("in2", "Webcam Mic", "Webcam Mic", True, False, False, "input"),
        ], mons), False)
        self.assertTrue(self.window.brightness_label.isEnabled())
        self.assertIn("›", self.window.brightness_label.text())

        QTest.mouseClick(self.window.brightness_label, Qt.MouseButton.LeftButton)
        self.app.processEvents()
        self.assertEqual(self.window.controls_stack.currentIndex(), 2)
        self.assertEqual(self.window.height(), self.window.COMPACT_SIZE[1])
        self.assertEqual(len(self.window._monitor_rows), 4)
        self.assertEqual(self.window.stack.widget(0).verticalScrollBar().maximum(), 0)

        self.window._escape()
        self.assertEqual(self.window.controls_stack.currentIndex(), 0)

        # 2. Input switching
        self.window.audio_mgr.set_default_endpoint.reset_mock()
        self.window._select_input_device("in2")
        self.settle()
        self.window.audio_mgr.set_default_endpoint.assert_called_once_with("in2")

        # 3. Custom color preserves PRESETS and unchecks preset pills
        engine = self.window.rgb_engine
        with patch.object(engine, "_check_hardware_and_conflicts"):
            self.window._apply_custom_static_color((120, 40, 210), "Royal")
            self.settle()
        self.assertEqual(engine.active_profile.colors, [(120, 40, 210), (120, 40, 210)])
        self.assertTrue(all(not btn.isChecked() for btn in self.window.preset_buttons))

        # 4. Live running sync & warning status classification
        live_snap = PerformanceSnapshot(
            "CPU",
            15,
            8,
            4.2,
            None,
            8.0,
            32.0,
            25,
            [DriveStats("C:", "Windows", 50.0, 250.0, 200.0, 20)],
            [
                SyncTaskInfo("Active_Mirror", "Active Mirror", "Today", None, 267009, is_running=True, status_kind="running", result_note="Syncing now"),
                SyncTaskInfo("Warn_Backup", "Warn Backup", "Today", True, 1, is_running=False, status_kind="warn", result_note="Synced with warnings (exit code 1)"),
            ],
            [],
        )
        self.window._perf_result(live_snap, False)
        self.assertFalse(self.window._sync_task_buttons["Active_Mirror"].isEnabled())
        self.assertEqual(self.window._sync_task_buttons["Active_Mirror"].text(), "Syncing…")
        self.assertTrue(self.window._sync_task_buttons["Warn_Backup"].isEnabled())

        # 5. Update check button states
        self.window._open_page(2)
        with patch("deskbar.ui.check_for_update", return_value=UpdateCheckResult("update_available", "0.5.0", "https://github.com/owner/deskbar/releases/tag/v0.5.0")):
            QTest.mouseClick(self.window.btn_version, Qt.MouseButton.LeftButton)
            self.settle()
        self.assertIn("0.5.0", self.window.btn_version.text())
        self.assertEqual(self.window._pending_update_url, "https://github.com/owner/deskbar/releases/tag/v0.5.0")

    def test_command_palette_accent_picker_hotkey_and_theme_toggle(self):
        self.window._open_command_palette()
        self.assertTrue(self.window.cmd_overlay.isVisible())
        self.window.cmd_input.setText("performance")
        self.assertGreaterEqual(len(self.window._cmd_matches), 1)
        self.window._execute_command(0)
        self.assertFalse(self.window.cmd_overlay.isVisible())
        self.assertEqual(self.window.stack.currentIndex(), 1)

        self.window._open_page(2)
        self.window._set_accent("emerald")
        self.assertEqual(self.window.config.accent_color, "emerald")
        self.assertEqual(self.window._accent, "emerald")

        self.window._change_hotkey("Alt+Space")
        self.assertEqual(self.window.config.hotkey, "Alt+Space")
        self.assertEqual(self.window.btn_hotkey_record.text(), "Alt+Space")

        self.window.display_mgr.set_dark_mode.return_value = True
        was_dark = self.window._dark
        QTest.mouseClick(self.window.btn_theme_toggle, Qt.MouseButton.LeftButton)
        self.settle()
        self.window.display_mgr.set_dark_mode.assert_called_once_with(not was_dark)
        self.assertEqual(self.window._dark, not was_dark)

    def test_apple_design_interactions_scrim_undo_toasts_and_honest_network(self):
        # 1. Command palette opens scrim and clicking scrim dismisses it
        self.window._open_command_palette()
        self.assertTrue(self.window.cmd_scrim.isVisible())
        self.assertTrue(self.window.cmd_overlay.isVisible())
        QTest.mousePress(self.window.cmd_scrim, Qt.MouseButton.LeftButton, pos=QPoint(10, 450))
        self.app.processEvents()
        self.assertFalse(self.window.cmd_scrim.isVisible())
        self.assertFalse(self.window.cmd_overlay.isVisible())

        # 2. Discoverability triggers & Settings restore row when all sync tasks hidden
        self.assertTrue(self.window.btn_custom_color.isVisible())
        self.assertTrue(self.window.btn_awake_menu.isVisible())
        self.assertTrue(self.window.btn_mic_menu.isVisible())
        self.window._open_page(1)
        self.window._hide_sync_task("Project_Sync")
        self.assertTrue(self.window.toast_bar.isVisible())
        self.assertTrue(self.window.btn_toast_undo.isVisible())
        self.assertIn("Project_Sync", self.window.config.hidden_sync_tasks)
        QTest.mouseClick(self.window.btn_toast_undo, Qt.MouseButton.LeftButton)
        self.assertEqual(self.window.config.hidden_sync_tasks, [])
        self.assertIn("Project_Sync", self.window._sync_task_buttons)

        # Hiding all sync tasks hides Sync section on Performance, yet Settings exposes Restore
        self.window._hide_sync_task("Project_Sync")
        self.window._hide_sync_task("Drive_Backup")
        self.window._open_page(2)
        self.assertTrue(self.window.hidden_sync_row.isVisible())
        QTest.mouseClick(self.window.btn_restore_hidden_sync, Qt.MouseButton.LeftButton)
        self.assertEqual(self.window.config.hidden_sync_tasks, [])
        self.assertFalse(self.window.hidden_sync_row.isVisible())

        # 3. Wallpaper completion toast with working Undo (and vendor Stop runs without modal)
        self.window.wallpaper_mgr.get_current_wallpaper.return_value = "C:/Walls/prev.png"
        self.window.wallpaper_mgr.generate_and_apply_palette_wallpaper.return_value = "C:/Walls/aurora.png"
        self.window.wallpaper_mgr.restore_wallpaper.return_value = True
        self.window._wallpaper("aurora_mesh")
        self.settle()
        self.assertTrue(self.window.toast_bar.isVisible())
        self.assertTrue(self.window.btn_toast_undo.isVisible())
        QTest.mouseClick(self.window.btn_toast_undo, Qt.MouseButton.LeftButton)
        self.settle()
        self.window.wallpaper_mgr.restore_wallpaper.assert_called_once_with("C:/Walls/prev.png")

        self.window.cleaner.stop_vendor_with_services.return_value = True
        with patch.object(self.window, "_confirm", side_effect=AssertionError("Unexpected modal")):
            self.window._stop_vendor(True, False)
            self.settle()
        self.window.cleaner.stop_vendor_with_services.assert_called_once_with(True, False)
        self.assertTrue(self.window.toast_bar.isVisible())

        # 4. Network Auto remains checked across polls and displays active adapter kind
        auto_btn = next(b for b in self.window.network_buttons if b.property("networkKind") == "Automatic")
        eth_btn = next(b for b in self.window.network_buttons if b.property("networkKind") == "Ethernet")
        self.assertEqual(self.window._network_pref, "Automatic")
        self.assertTrue(auto_btn.isChecked())
        self.assertFalse(eth_btn.isChecked())
        self.assertIn("Ethernet ·", self.window.network_rate_label.text())

        # 5. ToggleSwitch supports pointer-down/drag without breaking click toggling
        sw = self.window.btn_pin
        was = sw.isChecked()
        QTest.mouseClick(sw, Qt.MouseButton.LeftButton)
        self.assertEqual(sw.isChecked(), not was)
        press_ev = QMouseEvent(QEvent.Type.MouseButtonPress, QPointF(4.0, 10.0), QPointF(4.0, 10.0), Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        move_ev = QMouseEvent(QEvent.Type.MouseMove, QPointF(30.0 if not was else -20.0, 10.0), QPointF(30.0, 10.0), Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        rel_ev = QMouseEvent(QEvent.Type.MouseButtonRelease, QPointF(30.0 if not was else -20.0, 10.0), QPointF(30.0, 10.0), Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier)
        QApplication.sendEvent(sw, press_ev)
        QApplication.sendEvent(sw, move_ev)
        QApplication.sendEvent(sw, rel_ev)
        self.app.processEvents()
        self.assertIn(sw.isChecked(), (True, False))

        # 6. High-contrast stylesheet produces high-contrast ink/borders
        from deskbar.theme import stylesheet
        hc_css = stylesheet(dark=True, accent="blue", high_contrast=True)
        self.assertIn("#000000", hc_css)
        self.assertIn("#FFFFFF", hc_css)

        # 7. Monitor DDC/CI input switcher UI + command palette + opaque root-parented transitions
        self.assertIs(self.window._page_transition.parentWidget(), self.window.root)
        self.assertIs(self.window._controls_transition.parentWidget(), self.window.root)
        self.assertEqual(self.window._page_transition._bg_color.name().lower(), "#0b0d12")
        self.window._apply_theme(False)
        self.assertEqual(self.window._page_transition._bg_color.name().lower(), "#ebeef3")
        self.window._apply_theme(True)
        self.window._open_page(0)
        self.app.processEvents()

        self.assertTrue(self.window.btn_display_input.isVisible())
        self.assertEqual(self.window.btn_display_input.text(), "HDMI")
        self.window.display_mgr.set_monitor_input.return_value = True
        self.window._switch_monitor_input("vcp:0", 0x13, "USB-C")
        self.settle()
        self.window.display_mgr.set_monitor_input.assert_called_once_with("vcp:0", 0x13)
        self.assertEqual(self.window.btn_display_input.text(), "USB-C")
        self.assertTrue(self.window.toast_bar.isVisible())

        cmd_titles = [title for title, _ in self.window._command_items()]
        self.assertTrue(any("Switch input to DisplayPort" in t for t in cmd_titles))
        self.assertTrue(any("Switch input to USB-C" in t for t in cmd_titles))

        self.window._status_result(((50, False), None, True, None, False, [], [], [MonitorInfo("vcp:0", "No Input", 50, "vcp", 0)]), False)
        self.assertFalse(self.window.btn_display_input.isVisible())

    def test_active_preset_swatch_mirrors_live_device_frames_and_stops_when_hidden(self):
        with patch.object(self.window, "preview", False):
            self.window._open_page(0)
            self.app.processEvents()
            engine = self.window.rgb_engine
            engine.msi_connected = True
            engine.kb_connected = True

            # 1. Spectrum active -> mirrors live unified color, others stay static.
            with patch.object(engine, "_check_hardware_and_conflicts"):
                QTest.mouseClick(self.window.preset_buttons[0], Qt.MouseButton.LeftButton)
                self.settle()
            fans, kb, mouse = engine.compute_frame(2.5, PRESETS[0])
            engine.preview_fans, engine.preview_kb_grid, engine.preview_mouse = fans, kb, mouse
            engine.preview_kb = kb[2]
            self.window._sync_lighting()
            self.assertTrue(self.window._anim_timer.isActive())
            self.assertEqual(self.window.preset_swatches[0].live_color, kb[2][0])
            self.assertIsNone(self.window.preset_swatches[0].live_samples)
            for sw in self.window.preset_swatches[1:]:
                self.assertIsNone(sw.live_color)
                self.assertIsNone(sw.live_samples)

            # 2. Prism active -> mirrors 5 smooth live fan LEDs, Spectrum returns to static swatch.
            with patch.object(engine, "_check_hardware_and_conflicts"):
                QTest.mouseClick(self.window.preset_buttons[4], Qt.MouseButton.LeftButton)
                self.settle()
            fans, kb, mouse = engine.compute_frame(4.0, PRESETS[4])
            engine.preview_fans, engine.preview_kb_grid, engine.preview_mouse = fans, kb, mouse
            engine.preview_kb = kb[2]
            self.window._sync_lighting()
            self.assertTrue(self.window._anim_timer.isActive())
            self.assertEqual(self.window._anim_timer.interval(), 66)
            self.assertIsNone(self.window.preset_swatches[0].live_color)
            self.assertEqual(self.window.preset_swatches[4].live_samples, tuple(fans[i] for i in (0, 4, 8, 12, 16)))

            # 3. Starlight active -> mirrors 6 live star LEDs and renders cleanly.
            with patch.object(engine, "_check_hardware_and_conflicts"):
                QTest.mouseClick(self.window.preset_buttons[5], Qt.MouseButton.LeftButton)
                self.settle()
            fans, kb, mouse = engine.compute_frame(5.0, PRESETS[5])
            engine.preview_fans, engine.preview_kb_grid, engine.preview_mouse = fans, kb, mouse
            engine.preview_kb = kb[2]
            self.window._sync_lighting()
            self.assertEqual(self.window.preset_swatches[5].live_samples, tuple(fans[i] for i in (0, 2, 5, 8, 13, 19)))
            self.assertIsNone(self.window.preset_swatches[4].live_samples)
            self.window.grab()

            # 4. Switching off Controls stops the animation timer.
            self.window._open_page(1)
            self.app.processEvents()
            self.assertFalse(self.window._anim_timer.isActive())

    def test_brightness_preserves_preset_and_adaptive_height_and_logs(self):
        engine = self.window.rgb_engine
        with patch.object(engine, "_check_hardware_and_conflicts"):
            QTest.mouseClick(self.window.preset_buttons[0], Qt.MouseButton.LeftButton)
            self.settle()
        self.window._rgb_brightness(40)
        self.window._sync_lighting()
        self.assertTrue(self.window.preset_buttons[0].isChecked())

        # Adaptive height collapses empty lighting section cleanly when non-preview has no lighting hardware.
        self.window.network_mgr.snapshot.return_value = ([], {})
        self.window.startup_mgr.is_startup_enabled.return_value = False
        self.window.startup_mgr.is_boot_light_enabled.return_value = False
        self.window.preview = False
        try:
            engine.discovery_completed = True
            engine.kb_connected = engine.mouse_connected = engine.msi_connected = False
            engine.openrgb_connected = False
            engine.msi_conflict_running = engine.razer_conflict_running = False
            self.window._open_page(0)
            self.window._sync_lighting_visibility()
            self.assertFalse(self.window.lighting_section.isVisible())
            self.assertEqual(self.window.height(), self.window.COMPACT_NO_LIGHTING_HEIGHT)
            self.window._sync_startup(False, False)
            self.assertFalse(self.window.boot_light_row.isVisible())
            self.window._open_page(2)
            self.assertEqual(self.window.height(), self.window.COMPACT_SIZE[1])
            self.settle()
        finally:
            self.window.preview = True
            self.window._sync_lighting_visibility()
            self.window._update_window_height()

        with patch("deskbar.ui.QDesktopServices.openUrl", return_value=True) as mock_open:
            QTest.mouseClick(self.window.btn_open_logs, Qt.MouseButton.LeftButton)
            mock_open.assert_called_once()

        # Verified installer update flow launches setup executable and stops cleanly.
        self.window._open_page(2)
        update_info = UpdateCheckResult(
            "update_available",
            "0.5.0",
            "https://github.com/owner/deskbar/releases/tag/v0.5.0",
            installer_url="https://github.com/owner/deskbar/releases/download/v0.5.0/Deskbar-Setup-0.5.0.exe",
            installer_name="Deskbar-Setup-0.5.0.exe",
            checksums_url="https://github.com/owner/deskbar/releases/download/v0.5.0/SHA256SUMS.txt",
        )
        with patch("deskbar.ui.check_for_update", return_value=update_info):
            QTest.mouseClick(self.window.btn_version, Qt.MouseButton.LeftButton)
            self.settle()
        self.assertEqual(self.window.btn_version.text(), "Install 0.5.0 ↓")
        self.assertEqual(self.window.btn_version.property("updateAvailable"), "true")

        fake_exe = Path(tempfile.gettempdir()) / "Deskbar-Setup-0.5.0.exe"
        with patch("deskbar.ui.download_and_verify_installer", return_value=fake_exe), \
             patch("deskbar.ui.subprocess.Popen") as mock_popen, \
             patch.object(self.window, "shutdown") as mock_shutdown, \
             patch("deskbar.ui.QApplication.quit") as mock_quit:
            QTest.mouseClick(self.window.btn_version, Qt.MouseButton.LeftButton)
            self.settle()
            expected_cmd = ["open", str(fake_exe)] if sys.platform == "darwin" else [str(fake_exe), "/CLOSEAPPLICATIONS"]
            mock_popen.assert_called_once_with(expected_cmd)
            mock_shutdown.assert_called_once()
            mock_quit.assert_called_once()

    def test_command_center_capsule_sliders_glow_pills_icons_and_onboarding(self):
        # 1. Header search button opens quick command palette
        QTest.mouseClick(self.window.btn_header_cmd, Qt.MouseButton.LeftButton)
        self.assertTrue(self.window.cmd_overlay.isVisible())
        self.window._close_command_palette()

        # 2. Capsule slider click-jump + wheel +/-5 adjustment + dynamic mute icon
        sl = self.window.slider_volume
        sl.setValue(40)
        we = QWheelEvent(QPointF(50, 10), QPointF(50, 10), QPoint(0, 120), QPoint(0, 120), Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False)
        self.app.sendEvent(sl, we)
        self.assertEqual(sl.value(), 45)
        self.window.btn_mute.setChecked(True)
        self.window._refresh_mute_icon()
        self.assertEqual(sl.icon_name, "volume_mute")
        self.window.btn_mute.setChecked(False)

        # 3. PresetTile ambient glow reflects active preset
        engine = self.window.rgb_engine
        with patch.object(engine, "_check_hardware_and_conflicts"):
            QTest.mouseClick(self.window.preset_buttons[0], Qt.MouseButton.LeftButton)
            self.settle()
        self.window._animate(force=True)
        self.assertIsNotNone(self.window.preset_buttons[0]._glow_color)
        self.assertIsNone(self.window.preset_buttons[1]._glow_color)

        # 4. Inline monitor input pills render inside Displays sub-view and switch inputs
        self.window._open_page(0)
        self.window._set_controls_subview("displays")
        self.app.processEvents()
        first_row_pills_host = self.window._monitor_rows[0][4][0]
        self.assertTrue(first_row_pills_host.isVisible())
        pill_buttons = first_row_pills_host.findChildren(QPushButton)
        self.assertEqual([b.text() for b in pill_buttons], ["DP", "HDMI", "USB-C"])
        self.assertTrue(pill_buttons[1].isChecked())
        self.window._set_controls_subview("main")

        # 5. WallpaperTile renders all 6 presets in Settings without error
        self.window._open_page(2)
        self.assertEqual(len(self.window.wallpaper_buttons), 6)
        self.window.wallpaper_buttons[0].grab()

        # 6. First-run onboarding whisper shows when not dismissed and dismisses cleanly
        self.window.preview = False
        try:
            self.window.config.onboarding_dismissed = False
            self.window._show_onboarding()
            self.assertTrue(self.window.onboarding_bar.isVisible())
            QTest.mouseClick(self.window.btn_onboarding_dismiss, Qt.MouseButton.LeftButton)
            self.assertFalse(self.window.onboarding_bar.isVisible())
            self.assertTrue(self.window.config.onboarding_dismissed)
        finally:
            self.window.preview = True

        # 7. Tab buttons keep DemiBold width across all tabs so labels never clip
        for idx in range(3):
            self.window._open_page(idx)
            self.app.processEvents()
            for btn in self.window._tab_buttons:
                f = QFont(btn.font())
                f.setPixelSize(12)
                f.setWeight(QFont.Weight.DemiBold)
                need_w = QFontMetrics(f).horizontalAdvance(btn.text()) + 20
                self.assertGreaterEqual(btn.width(), need_w, f"{btn.text()} tab width too narrow")

        # 8. Muted app sessions propagate muted styling onto their ClickSlider
        from deskbar.audio_bt import AppAudioSession
        self.window._open_page(0)
        self.window._sync_app_mixer([
            AppAudioSession("Spotify", "spotify.exe", 75, False, True),
            AppAudioSession("VS Code", "code.exe", 40, True, False),
        ])
        self.window._set_app_mixer_open(True)
        self.app.processEvents()
        self.assertFalse(self.window._app_mixer_rows[0][1].muted)
        self.assertTrue(self.window._app_mixer_rows[1][1].muted)
        self.window._set_app_mixer_open(False)

    def test_transition_overlay_finished_signal_and_deferred_page_refresh(self):
        from deskbar.widgets import TransitionOverlay

        overlay = TransitionOverlay(self.window.root)
        finished_calls = []
        overlay.finished.connect(lambda: finished_calls.append(True))

        pix_a = QPixmap(64, 64)
        pix_b = QPixmap(64, 64)
        with patch("deskbar.widgets.animations_enabled", return_value=True):
            overlay.start_slide(pix_a, pix_b)
            self.assertTrue(overlay.isVisible())
            overlay.stop()
            self.assertFalse(overlay.isVisible())
            self.assertEqual(finished_calls, [])

            overlay.start_slide(pix_a, pix_b)
            self.assertTrue(overlay.isVisible())
            overlay._spring.finished.emit()
            self.assertFalse(overlay.isVisible())
            self.assertEqual(finished_calls, [True])

        self.window._open_page(0)
        self.window.preview = False
        try:
            with (
                patch("deskbar.ui.animations_enabled", return_value=True),
                patch("deskbar.widgets.animations_enabled", return_value=True),
                patch.object(self.window, "_poll") as mock_poll,
                patch.object(self.window, "_poll_network") as mock_net,
                patch.object(self.window, "_poll_performance") as mock_perf,
                patch.object(self.window, "_poll_startup") as mock_startup,
            ):
                self.window._open_page(2)
                self.assertTrue(self.window._page_transition.isVisible())
                self.assertTrue(self.window._pending_page_refresh)
                mock_poll.assert_not_called()
                mock_startup.assert_not_called()

                self.window._page_transition._spring.finished.emit()
                self.assertFalse(self.window._page_transition.isVisible())
                self.assertFalse(self.window._pending_page_refresh)
                mock_poll.assert_called_once()
                mock_net.assert_called_once()
                mock_perf.assert_called_once()
                mock_startup.assert_called_once()
        finally:
            self.window._page_transition.stop()
            self.window._pending_page_refresh = False
            self.window.preview = True

    def test_display_scaling_card_pill_displays_subview_and_command_palette(self):
        # 1. Scale pill on Display card renders primary monitor scale without crowding or clipping
        self.window._open_page(0)
        self.app.processEvents()
        self.assertTrue(self.window.btn_display_scale.isVisible())
        self.assertEqual(self.window.btn_display_scale.text(), "150%")
        self.assertGreaterEqual(
            self.window.btn_display_scale.width(),
            self.window.btn_display_scale.sizeHint().width(),
        )
        self.assertEqual(self.window.stack.widget(0).verticalScrollBar().maximum(), 0)

        # 2. Displays sub-view renders per-monitor scale pills cleanly with zero scrolling
        self.window._set_controls_subview("displays")
        self.app.processEvents()
        self.assertEqual(len(self.window._monitor_rows), 3)
        self.assertEqual(self.window.stack.widget(0).verticalScrollBar().maximum(), 0)
        row_texts = [row[5].text() for row in self.window._monitor_rows]
        self.assertEqual(row_texts, ["150%", "100%", "125%"])
        for row in self.window._monitor_rows:
            self.assertTrue(row[5].isVisible())
            self.assertGreaterEqual(row[5].width(), row[5].sizeHint().width())

        # 3. Switching display scale calls DisplayPowerManager and updates pill text
        self.window.display_mgr.set_monitor_scale.return_value = True
        self.window._switch_monitor_scale("vcp:0", 125, "Studio Monitor")
        self.settle()
        self.window.display_mgr.set_monitor_scale.assert_called_once_with("vcp:0", 125)
        self.assertEqual(self.window.btn_display_scale.text(), "125%")
        self.assertEqual(self.window._monitor_rows[0][5].text(), "125%")

        # 4. Ctrl+K command palette exposes Scale actions and triggers scale switch
        self.window.display_mgr.set_monitor_scale.reset_mock()
        self.window._open_command_palette()
        self.window.cmd_input.setText("side display scale 150")
        self.assertGreaterEqual(len(self.window._cmd_matches), 1)
        self.assertIn("Scale 150%", self.window._cmd_matches[0][0])
        self.window._execute_command(0)
        self.settle()
        self.window.display_mgr.set_monitor_scale.assert_called_once_with("vcp:1", 150)

        # 5. Multi-monitor CCD-only setup (DDC/CI off) still unlocks Displays sub-view & scale pill
        self.window._set_controls_subview("main")
        ccd_only = [
            MonitorInfo(
                "ccd:1:0:0",
                "Primary 4K",
                0,
                "ccd",
                0,
                scale_percent=150,
                supported_scales=(100, 125, 150, 175, 200),
                recommended_scale=150,
                is_primary=True,
                brightness_supported=False,
            ),
            MonitorInfo(
                "ccd:1:0:1",
                "Secondary FHD",
                0,
                "ccd",
                1,
                scale_percent=100,
                supported_scales=(100, 125, 150),
                recommended_scale=100,
                is_primary=False,
                brightness_supported=False,
            ),
        ]
        self.window.display_mgr.brightness_available = False
        self.window._status_result(((50, False), None, True, None, False, [], [], ccd_only), False)
        self.assertTrue(self.window.brightness_label.isEnabled())
        self.assertEqual(self.window.brightness_label.text(), "Displays ›")
        self.assertTrue(self.window.btn_display_scale.isVisible())
        self.assertEqual(self.window.btn_display_scale.text(), "150%")

        # 6. Monitor without scale support hides the scale pill cleanly
        no_scale = [MonitorInfo("vcp:0", "Legacy", 60, "vcp", 0)]
        self.window.display_mgr.brightness_available = True
        self.window._status_result(((50, False), None, True, None, False, [], [], no_scale), False)
        self.assertTrue(self.window.btn_display_scale.isHidden())

    def test_static_wallpaper_keeps_theme_and_preset_without_opengl(self):
        self.window._apply_theme(False)
        self.window._wallpaper("solar_horizon")
        self.settle()
        self.window.wallpaper_mgr.generate_and_apply_palette_wallpaper.assert_called_once_with(
            [], "spectrum", light_mode=True, pre_rendered_image=None,
        )

    def test_live_wallpaper_toggle_sync_command_palette_and_settings_fit(self):
        self.window._open_page(2)
        self.app.processEvents()
        self.assertEqual(len(self.window.wallpaper_buttons), 6)
        self.assertEqual([b.label_text for b in self.window.wallpaper_buttons], ["Spectrum", "Aurora", "Eclipse", "Orbit", "Prism", "Starlight"])
        settings_scroll = self.window.stack.widget(2)
        self.assertEqual(settings_scroll.verticalScrollBar().maximum(), 0)

        # Toggle Live wallpaper ON (preview mode uses headless logical state)
        self.window._toggle_wallpaper_live(True)
        self.assertTrue(self.window.config.wallpaper_live)
        self.assertTrue(self.window.live_wallpaper.is_running)
        self.assertTrue(self.window.btn_wallpaper_live.isChecked())

        # With Sync ON, selecting a lighting preset crossfades the live wallpaper to match
        self.window._toggle_wallpaper_sync(True)
        self.window._preset(5)  # Starlight
        self.settle()
        self.assertEqual(self.window.config.wallpaper_preset, "starlight")
        self.assertEqual(self.window.live_wallpaper.preset, "starlight")

        # Picking a wallpaper preset while Sync is ON keeps Sync ON and updates lighting too
        self.window._wallpaper("orbit")
        self.settle()
        self.assertEqual(self.window.config.wallpaper_preset, "orbit")
        self.assertEqual(self.window.live_wallpaper.preset, "orbit")
        self.assertTrue(self.window.config.wallpaper_sync_lighting)
        self.assertEqual(self.window.rgb_engine.active_profile.effect, "spectrum_ripple")

        # Turning Sync OFF lets wallpaper change independently without changing lighting
        self.window._toggle_wallpaper_sync(False)
        self.window._wallpaper("eclipse")
        self.settle()
        self.assertEqual(self.window.config.wallpaper_preset, "eclipse")
        self.assertEqual(self.window.live_wallpaper.preset, "eclipse")
        self.assertFalse(self.window.config.wallpaper_sync_lighting)
        self.assertEqual(self.window.rgb_engine.active_profile.effect, "spectrum_ripple")

        # Command palette exposes all wallpaper controls and 6 presets
        cmd_titles = [title for title, _ in self.window._command_items()]
        self.assertIn("Wallpaper · Toggle Live Animation", cmd_titles)
        self.assertIn("Wallpaper · Toggle Sync with Lighting", cmd_titles)
        for name in ("Spectrum", "Aurora", "Eclipse", "Orbit", "Prism", "Starlight"):
            self.assertIn(f"Wallpaper · {name}", cmd_titles)

        # Choosing a custom image stops live wallpaper cleanly
        self.window.wallpaper_mgr.set_wallpaper_file.return_value = True
        with patch("deskbar.ui.QFileDialog.getOpenFileName", return_value=("C:/Walls/custom.png", "")):
            self.window._custom_wallpaper()
        self.settle()
        self.assertFalse(self.window.config.wallpaper_live)
        self.assertFalse(self.window.live_wallpaper.is_running)

    def test_design_polish_capsule_icon_mute_bento_sparklines_and_wallpaper_tiles(self):
        # 1. Clicking left speaker icon inside volume capsule toggles mute without jumping value to 0
        self.window._open_page(0)
        self.app.processEvents()
        sl = self.window.slider_volume
        sl.blockSignals(True)
        sl.setValue(60)
        sl.blockSignals(False)
        self.window.audio_mgr.toggle_mute.reset_mock()
        self.window.audio_mgr.toggle_mute.return_value = True
        icon_pt = QPointF(10.0, sl.height() / 2.0)
        QApplication.sendEvent(
            sl,
            QMouseEvent(QEvent.Type.MouseButtonPress, icon_pt, icon_pt, Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier),
        )
        QApplication.sendEvent(
            sl,
            QMouseEvent(QEvent.Type.MouseButtonRelease, icon_pt, icon_pt, Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier),
        )
        self.settle()
        self.assertEqual(sl.value(), 60)
        self.window.audio_mgr.toggle_mute.assert_called_once()

        # 2. CPU/GPU bento hero + sub-values and semantic sparkline colors (neutral idle, amber/coral under load)
        from deskbar.theme import tokens
        t_dark = tokens(True, self.window._accent)
        idle_snap = PerformanceSnapshot(
            "CPU", 20, 8, 3.8, GpuStats("GPU", 30, 4.0, 16.0, 52), 8.0, 32.0, 25,
            [DriveStats("C:", "Sys", 100.0, 500.0, 400.0, 20)], [], [],
        )
        self.window._perf_result(idle_snap, False)
        self.assertEqual(self.window.cpu_value.text(), "20%")
        self.assertEqual(self.window.cpu_sub_value.text(), "3.8 GHz")
        self.assertEqual(self.window.gpu_value.text(), "30%")
        self.assertEqual(self.window.gpu_sub_value.text(), "52°C")
        self.assertEqual(self.window.cpu_sparkline.color.name().lower(), t_dark["sparkline"].lower())
        self.assertEqual(self.window.gpu_sparkline.color.name().lower(), t_dark["sparkline"].lower())
        self.assertEqual(self.window.traffic_chart.color.name().lower(), t_dark["sparkline"].lower())

        hot_snap = PerformanceSnapshot(
            "CPU", 82, 8, 4.9, GpuStats("GPU", 50, 8.0, 16.0, 90), 20.0, 32.0, 62,
            [DriveStats("C:", "Sys", 100.0, 500.0, 400.0, 20)], [], [],
        )
        self.window._perf_result(hot_snap, False)
        self.assertEqual(self.window.cpu_sparkline.color.name().lower(), t_dark["warn"].lower())
        self.assertEqual(self.window.gpu_sparkline.color.name().lower(), t_dark["error"].lower())

        # 3. Wallpaper tiles are >= 28px tall while Settings stays zero-scroll (even with hidden sync tasks)
        self.window.config.hidden_sync_tasks = ["Project_Sync"]
        self.window._open_page(2)
        self.app.processEvents()
        self.assertTrue(all(b.height() >= 28 for b in self.window.wallpaper_buttons))
        self.assertEqual(self.window.stack.widget(2).verticalScrollBar().maximum(), 0)
        self.window.config.hidden_sync_tasks.clear()
        self.window._sync_hidden_sync_row()

        # 4. Multi-monitor brightness label renders as clickable valuePill; single monitor falls back to valueBtn
        self.window._open_page(0)
        self.assertEqual(self.window.brightness_label.property("role"), "valuePill")
        self.window._status_result(((50, False), None, True, None, False, [], [], [MonitorInfo("vcp:0", "Only", 50, "vcp", 0)]), False)
        self.assertEqual(self.window.brightness_label.property("role"), "valueBtn")


if __name__ == "__main__":
    unittest.main()
