from __future__ import annotations

import colorsys
import copy
import json
import os
from pathlib import Path
import struct
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import psutil

from deskbar.config import AppConfig, RGBProfile
from deskbar.openrgb import (
    DEVICE_TYPE_KEYBOARD,
    DEVICE_TYPE_MOTHERBOARD,
    OpenRGBClient,
    OpenRGBDevice,
    _should_skip_device,
    parse_controller_data,
)
from deskbar.performance import _task_process_running
from deskbar.presets import PRESETS, matches_preset
from deskbar.audio_bt import (
    AudioBluetoothManager,
    bluetooth_group_key,
    clean_audio_name,
    friendly_app_name,
    is_bluetooth_enumerator,
    is_handsfree_endpoint,
)
from deskbar.lamparray import LampArray, feature_lengths
from deskbar.network import NetworkManager, Adapter, format_link_speed, format_rate
from deskbar.razer import RazerBusyError, RazerMouse, RazerTimeoutError, packet
from deskbar.rgb_engine import RGBEngine, sample_palette
from deskbar.system_cleaner import SystemCleaner

TEST_TEMP = Path(__file__).resolve().parent.parent / "artifacts" / "test-tmp"
TEST_TEMP.mkdir(parents=True, exist_ok=True)


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=TEST_TEMP)
        self.path = Path(self.temp.name) / "settings.json"
        self.legacy_path = Path(self.temp.name) / "legacy.json"
        self.patch = patch("deskbar.config.CONFIG_PATH", self.path)
        self.legacy_patch = patch("deskbar.config.LEGACY_CONFIG_PATH", self.legacy_path)
        self.patch.start()
        self.legacy_patch.start()

    def tearDown(self):
        self.legacy_patch.stop()
        self.patch.stop()
        self.temp.cleanup()

    def test_old_config_preserves_custom_profile_and_preferences(self):
        self.path.write_text(json.dumps({"config_version": 1, "rgb_enabled": False,
            "profiles": [{"name": "My custom", "effect": "palette_wave", "colors": [[1,2,3],[4,5,6]]}]}))
        cfg = AppConfig.load()
        self.assertEqual(cfg.profiles[0].name, "My custom")
        self.assertEqual(cfg.profiles[0].colors[0], (1,2,3))
        self.assertFalse(cfg.rgb_enabled)

    def test_wave_wallpaper_migrates_without_changing_saved_lighting(self):
        original = json.dumps({
            "wallpaper_preset": "wave",
            "profiles": [{
                "name": "My Wave", "effect": "spectrum_wave", "speed": 0.17,
                "colors": [[30, 80, 150], [230, 100, 40]],
            }],
        })
        self.path.write_text(original)
        cfg = AppConfig.load()
        self.assertEqual(cfg.wallpaper_preset, "eclipse")
        profile = cfg.profiles[0]
        self.assertEqual(profile.effect, "spectrum_wave")
        self.assertEqual(profile.speed, 0.17)
        self.assertEqual(self.path.read_text(), original)
        engine = RGBEngine(cfg)
        self.assertNotEqual(engine.compute_frame(0, profile), engine.compute_frame(1, profile))

    def test_malformed_fields_are_bounded_without_discarding_profile(self):
        self.path.write_text(json.dumps({"fan_led_count": 999999, "rgb_enabled": "false",
            "profiles": [{"name": "Mine", "colors": [[999,-5,80]], "brightness": -1, "speed": "NaN", "spread": "bad", "effect": "unknown"}]}))
        cfg = AppConfig.load()
        self.assertEqual(cfg.fan_led_count, 60)
        self.assertEqual(cfg.profiles[0].colors, [(255,0,80)]*2)
        self.assertEqual(cfg.profiles[0].speed, .14)
        self.assertEqual(cfg.profiles[0].brightness, 0)
        self.assertEqual(cfg.profiles[0].effect, "palette_wave")

    def test_corrupt_file_is_not_overwritten_on_load(self):
        self.path.write_text("{bad")
        self.assertTrue(AppConfig.load().last_error)
        self.assertEqual(self.path.read_text(), "{bad")

    def test_failed_atomic_replace_preserves_good_file(self):
        cfg = AppConfig()
        self.assertTrue(cfg.save())
        original = self.path.read_bytes()
        cfg.active_profile_index = 2
        with patch("deskbar.config.os.replace", side_effect=PermissionError("blocked")):
            self.assertFalse(cfg.save())
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(len(list(self.path.parent.iterdir())), 1)

    def test_round_trip_and_independent_defaults(self):
        cfg = AppConfig()
        cfg.profiles[0].colors[0] = (10, 20, 30)
        cfg.profiles[0].spread = 0
        self.assertTrue(cfg.save())
        self.assertEqual(AppConfig.load().profiles[0].colors[0], (10,20,30))
        self.assertNotEqual(AppConfig().profiles[0].colors[0], (10,20,30))

    def test_hidden_sync_tasks_round_trip_and_deduplicate(self):
        self.path.write_text(
            json.dumps(
                {
                    "hidden_sync_tasks": [
                        "  Drive_Backup ",
                        "drive_backup",
                        "",
                        123,
                        "Archive_Mirror",
                    ]
                }
            )
        )
        cfg = AppConfig.load()
        self.assertEqual(cfg.hidden_sync_tasks, ["Drive_Backup", "Archive_Mirror"])
        self.assertTrue(cfg.save())
        self.assertEqual(AppConfig.load().hidden_sync_tasks, ["Drive_Backup", "Archive_Mirror"])

    def test_loads_legacy_config_when_deskbar_config_missing(self):
        self.legacy_path.write_text(json.dumps({"rgb_enabled": False, "hidden_sync_tasks": ["Weekly_Task"]}))
        cfg = AppConfig.load()
        self.assertFalse(cfg.rgb_enabled)
        self.assertEqual(cfg.hidden_sync_tasks, ["Weekly_Task"])

    def test_v6_accent_hotkey_and_flyout_defaults_round_trip(self):
        cfg = AppConfig()
        self.assertFalse(cfg.window_pinned)
        self.assertEqual(cfg.hotkey, "Ctrl+Shift+Space")
        self.assertTrue(cfg.hotkey_enabled)
        self.assertEqual(cfg.accent_color, "blue")
        cfg.hotkey = "Alt+Space"
        cfg.hotkey_enabled = False
        cfg.window_pinned = True
        cfg.accent_color = "emerald"
        self.assertTrue(cfg.save())
        loaded = AppConfig.load()
        self.assertEqual(loaded.hotkey, "Alt+Space")
        self.assertFalse(loaded.hotkey_enabled)
        self.assertTrue(loaded.window_pinned)
        self.assertEqual(loaded.accent_color, "emerald")
        self.assertEqual(loaded.network_preference, "Automatic")

        cfg.network_preference = "Ethernet"
        self.assertTrue(cfg.save())
        self.assertEqual(AppConfig.load().network_preference, "Ethernet")

        self.path.write_text(json.dumps({"accent_color": "neon-rainbow", "network_preference": "Satellite"}))
        reloaded = AppConfig.load()
        self.assertEqual(reloaded.accent_color, "blue")
        self.assertEqual(reloaded.network_preference, "Automatic")

        cfg.update_repo = "example/deskbar"
        self.assertTrue(cfg.save())
        self.assertEqual(AppConfig.load().update_repo, "example/deskbar")

    def test_fresh_load_uses_curated_presets(self):
        cfg = AppConfig.load()
        self.assertEqual(cfg.active_profile_index, 0)
        self.assertEqual(len(cfg.profiles), len(PRESETS))
        self.assertFalse(cfg.onboarding_dismissed)
        for actual, preset in zip(cfg.profiles, PRESETS):
            self.assertTrue(matches_preset(actual, preset))

        # Existing saved settings missing onboarding_dismissed treat it as already dismissed.
        self.path.write_text(json.dumps({"rgb_enabled": True}), encoding="utf-8")
        migrated = AppConfig.load()
        self.assertTrue(migrated.onboarding_dismissed)
        self.path.write_text(json.dumps({"update_repo": "not valid repo"}))
        self.assertEqual(AppConfig.load().update_repo, "")

    def test_critically_damped_spring_settles_without_overshoot_and_preserves_velocity(self):
        from deskbar.widgets import SpringValue

        spring = SpringValue(0.0, response=0.25)
        spring.target = 1.0
        max_seen = 0.0
        for _ in range(40):
            settled = spring.step(0.016)
            max_seen = max(max_seen, spring.value)
            if settled:
                break
        self.assertLessEqual(max_seen, 1.0 + 1e-6)
        self.assertAlmostEqual(spring.value, 1.0, places=3)

        # Mid-flight reversal preserves incoming velocity cleanly until damping turns it.
        rev = SpringValue(0.0, response=0.30)
        rev.target = 1.0
        for _ in range(4):
            rev.step(0.016)
        vel_before = rev.velocity
        self.assertGreater(vel_before, 0.0)
        rev.target = 0.0
        self.assertEqual(rev.velocity, vel_before)
        for _ in range(60):
            if rev.step(0.016):
                break
        self.assertAlmostEqual(rev.value, 0.0, places=3)

        with patch("deskbar.widgets.animations_enabled", return_value=False):
            snap = SpringValue(0.0, response=0.30)
            snap.set_target(1.0, animate=True)
            self.assertEqual(snap.value, 1.0)
            self.assertFalse(snap.is_running())


class RGBTests(unittest.TestCase):
    def setUp(self):
        self.config = AppConfig()
        self.config.save = Mock(return_value=True)
        self.engine = RGBEngine(self.config)

    def test_all_effects_produce_valid_frames(self):
        for profile in self.config.profiles + [RGBProfile("Breathe", "dual_breathe", [(255,0,0),(0,0,255)]), RGBProfile("Static", "static_gradient", [(0,255,0),(0,0,255)])]:
            for elapsed in (0, 0.033, 10, 999):
                fans, keyboard, mouse = self.engine.compute_frame(elapsed, profile)
                self.assertEqual((len(fans), len(keyboard), len(keyboard[0]), len(mouse)), (60,5,16,13))
                self.assertTrue(all(0 <= c <= 255 for rgb in fans + sum(keyboard,[]) + mouse for c in rgb))

    def test_spectrum_is_identical_on_all_devices(self):
        fans, keyboard, mouse = self.engine.compute_frame(23.6, self.config.profiles[0])
        self.assertEqual(len(set(fans + sum(keyboard,[]) + mouse)), 1)

    def test_curated_six_presets_and_unified_spectrum(self):
        self.assertEqual(len(PRESETS), 6)
        for preset in PRESETS:
            fans, keyboard, mouse = self.engine.compute_frame(4.2, preset)
            self.assertEqual((len(fans), len(keyboard), len(keyboard[0]), len(mouse)), (60, 5, 16, 13))
        spectrum_fans, spectrum_kb, spectrum_mouse = self.engine.compute_frame(9.1, PRESETS[0])
        self.assertEqual(len(set(spectrum_fans + sum(spectrum_kb, []) + spectrum_mouse)), 1)

    def test_color_check_preserves_paused_settings_and_profile(self):
        self.config.rgb_enabled = False
        original = copy.deepcopy(self.engine.active_profile)
        with patch.object(self.engine, '_check_hardware_and_conflicts'), patch.object(self.engine, 'release_to_vendor_mode') as release:
            self.engine.check_color((255,0,0))
            self.assertTrue(self.engine.rgb_enabled)
            fans, keyboard, mouse = self.engine.compute_frame(100, self.engine._test_profile)
            self.assertEqual(set(fans + sum(keyboard,[]) + mouse), {(255,0,0)})
            self.engine.end_color_check()
            release.assert_called_once()
        self.assertFalse(self.engine.rgb_enabled)
        self.assertEqual(self.engine.active_profile, original)
        self.config.save.assert_not_called()

    def test_failed_keyboard_write_does_not_advance_preview(self):
        native = Mock()
        native.send.side_effect = OSError('Disconnected')
        self.engine._kb_native = native
        original = copy.deepcopy(self.engine.preview_kb_grid)
        self.engine._send_razer_frame([[(255,0,0)]*16]*5, [(255,0,0)]*13)
        self.assertEqual(self.engine.preview_kb_grid, original)

    def test_successful_keyboard_write_advances_preview(self):
        self.engine._kb_native = Mock()
        grid = [[(255,0,0)]*16]*5
        self.engine._send_razer_frame(grid, [(255,0,0)]*13)
        self.assertEqual(self.engine.preview_kb_grid, grid)

    def test_discover_hardware_skips_lamparray_for_basilisk_and_backs_off_on_sleep(self):
        sleeping_mouse = Mock()
        sleeping_mouse.open_path.return_value = None
        enumerated = {
            (0x1532, 0x02B9): [],
            (0x1532, 0x00CD): [{"interface_number": 0, "path": b"mouse0"}],
            (0, 0): [{"vendor_id": 0x1532, "product_id": 0x00CD, "usage_page": 0x59, "usage": 1, "path": b"mouse_lamp"}],
            (0x0DB0, 0x0076): [],
        }
        with (
            patch("deskbar.rgb_engine.psutil.process_iter", return_value=[]),
            patch("deskbar.rgb_engine.hid.enumerate", side_effect=lambda v, p: enumerated.get((v, p), [])),
            patch("deskbar.rgb_engine.hid.device", return_value=sleeping_mouse),
            patch("deskbar.rgb_engine.RazerMouse", side_effect=RazerTimeoutError("asleep")),
            patch("deskbar.rgb_engine.LampArray") as lamp_cls,
        ):
            self.engine._discover_hardware()
        lamp_cls.assert_not_called()
        self.assertIsNone(self.engine._mouse_lamp)
        self.assertIsNone(self.engine._mouse_native)

        kb = Mock()
        mouse = Mock()
        mouse.send.side_effect = RazerTimeoutError("asleep")
        self.engine._kb_native = kb
        self.engine._mouse_native = mouse
        self.engine.mouse_connected = True
        with patch("deskbar.rgb_engine.time.monotonic", side_effect=[100.0, 100.0, 100.5]):
            self.engine._send_razer_frame([[(10, 20, 30)] * 16] * 5, [(10, 20, 30)] * 13)
            self.engine._send_razer_frame([[(11, 20, 30)] * 16] * 5, [(11, 20, 30)] * 13)
        self.assertIs(self.engine._mouse_native, mouse)
        self.assertTrue(self.engine.mouse_connected)
        self.assertEqual(kb.send.call_count, 2)
        mouse.send.assert_called_once()

    def test_two_fan_rings_share_phase(self):
        fans, _, _ = self.engine.compute_frame(1.2, self.config.profiles[1])
        self.assertEqual(fans[:30], fans[30:])

    def test_blackout_has_no_temporal_trailing_colors(self):
        self.engine._prev_fans = [(255,255,255)]*60
        fans, keyboard, mouse = self.engine.compute_frame(1, self.config.profiles[-1])
        self.assertEqual(set(fans+sum(keyboard,[])+mouse), {(0,0,0)})

    def test_msi_reports_split_the_two_headers(self):
        device = Mock()
        device.send_feature_report.side_effect = len
        self.engine._msi_dev = device
        self.engine._msi_adv_initialized = True
        colors = [(255,0,0)]*30+[(0,0,255)]*30
        self.engine._send_msi_frame(colors, self.config.profiles[0])
        reports = [call.args[0] for call in device.send_feature_report.call_args_list]
        self.assertEqual(len(reports), 2)
        self.assertEqual([r[2:4] for r in reports], [bytes([4,0]), bytes([4,1])])
        self.assertEqual([r[6] for r in reports], [30,30])
        self.assertEqual(reports[0][7:10], bytes([255,0,0]))
        self.assertEqual(reports[1][7:10], bytes([0,0,255]))

    def test_short_msi_write_disconnects_and_reports_failure(self):
        device = Mock()
        device.send_feature_report.return_value = 0
        self.engine._msi_dev = device
        self.engine._msi_adv_initialized = True
        self.engine.msi_connected = True
        self.engine._send_msi_frame([(0,0,0)]*60, self.config.profiles[0])
        self.assertFalse(self.engine.msi_connected)
        self.assertIsNone(self.engine._msi_dev)
        self.assertIn("Incomplete USB", self.engine.last_error)
        device.close.assert_called_once()

    def test_short_raw_razer_write_raises(self):
        device = Mock()
        device.send_feature_report.return_value = 0
        with self.assertRaises(OSError):
            self.engine._razer_send_pkt(device, 0x1F, 0x0F, 0x02, 6, [0,0,4])

    def test_fan_rate_reflects_completed_transfers_and_resets(self):
        device = Mock()
        device.send_feature_report.side_effect = len
        self.engine._msi_dev = device
        self.engine._msi_adv_initialized = True
        with patch('deskbar.rgb_engine.time.perf_counter', side_effect=[1,1.2,1.4,1.6,1.8,2]):
            for _ in range(6):
                self.engine._send_msi_frame([(0,0,0)]*60, self.config.profiles[0])
        self.assertAlmostEqual(self.engine.msi_frame_rate, 5)
        self.engine._close_devices()
        self.assertEqual(self.engine.msi_frame_rate, 0)

    def test_stopped_engine_never_writes(self):
        self.engine._msi_dev = Mock()
        self.engine._stop_event.set()
        self.engine._send_msi_frame([(0,0,0)]*60, self.config.profiles[0])
        self.engine._msi_dev.send_feature_report.assert_not_called()

    def test_lamparray_battery_poll_does_not_block_frame_lock(self):
        with self.engine._razer_io_lock, patch('deskbar.rgb_engine.hid.enumerate', return_value=[]):
            thread = threading.Thread(target=self.engine._poll_razer_batteries)
            thread.start()
            thread.join(.5)
            blocked = thread.is_alive()
        thread.join(1)
        self.assertFalse(blocked)

    def test_msi_conflict_prevents_write(self):
        self.engine._msi_dev = Mock()
        self.engine.msi_conflict_running = True
        self.engine._send_msi_frame([(0,0,0)]*60, self.config.profiles[0])
        self.engine._msi_dev.send_feature_report.assert_not_called()

    def test_workers_stop_and_no_discovery_after_stop(self):
        with patch.object(self.engine, "_discover_hardware"), patch.object(self.engine, "_poll_razer_batteries"):
            self.engine.start()
            time.sleep(.12)
            self.engine.stop()
            for thread in (self.engine._frame_thread, self.engine._razer_thread, self.engine._msi_thread, self.engine._monitor_thread):
                self.assertFalse(thread.is_alive())
            with patch.object(self.engine, "_discover_hardware") as discover:
                self.engine._check_hardware_and_conflicts()
                discover.assert_not_called()

    def test_both_writers_consume_same_published_frame(self):
        seen = {}
        self.engine._frame = ([(1,2,3)]*60, [[(4,5,6)]*16]*5, [(7,8,9)]*13, self.config.profiles[0])
        self.engine._frame_sequence = 1
        def msi(fans, profile):
            seen["fans"] = fans
        def razer(keyboard, mouse):
            seen["keyboard"] = keyboard
            seen["mouse"] = mouse
        with patch.object(self.engine, "_send_msi_frame", msi), patch.object(self.engine, "_send_razer_frame", razer):
            threads = [threading.Thread(target=self.engine._consume_frames, args=(kind,)) for kind in ("msi", "razer")]
            for thread in threads: thread.start()
            deadline=time.monotonic()+1
            while len(seen)<3 and time.monotonic()<deadline: time.sleep(.005)
            self.engine._stop_event.set()
            with self.engine._frame_ready: self.engine._frame_ready.notify_all()
            for thread in threads: thread.join(1)
        self.assertIs(seen["fans"], self.engine._frame[0])
        self.assertIs(seen["keyboard"], self.engine._frame[1])

    def test_power_and_session_lifecycle_pause_and_resume_lighting(self):
        self.assertFalse(self.engine.is_streaming_paused)
        with patch.object(self.engine, "release_to_vendor_mode") as release:
            self.engine.suspend_for_power()
            release.assert_called_once()
        self.assertTrue(self.engine.is_streaming_paused)
        self.assertTrue(self.config.rgb_enabled)

        with patch.object(self.engine, "_check_hardware_and_conflicts") as discover:
            self.engine.resume_from_power()
            discover.assert_called_once()
        self.assertFalse(self.engine.is_streaming_paused)

        with patch.object(self.engine, "release_to_vendor_mode") as release:
            self.engine.on_session_lock()
            release.assert_called_once()
        self.assertTrue(self.engine.is_streaming_paused)

        with patch.object(self.engine, "_check_hardware_and_conflicts") as discover:
            self.engine.on_session_unlock()
            discover.assert_called_once()
        self.assertFalse(self.engine.is_streaming_paused)

    def test_has_lighting_hardware_and_discovery_flag(self):
        self.assertFalse(self.engine.discovery_completed)
        self.assertFalse(self.engine.has_lighting_hardware)
        with (
            patch("deskbar.rgb_engine.psutil.process_iter", return_value=[]),
            patch("deskbar.rgb_engine.hid.enumerate", return_value=[]),
        ):
            self.engine._discover_hardware()
        self.assertTrue(self.engine.discovery_completed)
        self.assertFalse(self.engine.has_lighting_hardware)
        self.engine.kb_connected = True
        self.assertTrue(self.engine.has_lighting_hardware)

    def test_static_profile_deduplicates_frames_and_wakes_on_dirty(self):
        with (
            patch.object(self.engine, "_discover_hardware"),
            patch.object(self.engine, "_poll_razer_batteries"),
        ):
            self.engine.config.profiles = [RGBProfile("Warm", "static_gradient", [(255, 200, 150), (255, 200, 150)], 0.1, 0, 100)]
            self.engine.config.active_profile_index = 0
            prod = threading.Thread(target=self.engine._produce_frames)
            prod.start()
            deadline = time.monotonic() + 1.0
            while self.engine._frame_sequence < 1 and time.monotonic() < deadline:
                time.sleep(0.01)
            first_seq = self.engine._frame_sequence
            self.assertGreaterEqual(first_seq, 1)
            time.sleep(0.15)
            # No duplicate frame publishes during static hold before keepalive.
            self.assertEqual(self.engine._frame_sequence, first_seq)
            self.engine.update_profile(brightness=50)
            deadline = time.monotonic() + 0.5
            while self.engine._frame_sequence == first_seq and time.monotonic() < deadline:
                time.sleep(0.005)
            self.assertGreater(self.engine._frame_sequence, first_seq)
            self.engine._stop_event.set()
            self.engine._wake_clock.set()
            prod.join(timeout=1.0)
        self.assertFalse(prod.is_alive())

    def test_razer_busy_and_mouse_allow_asleep_handle_wireless_wake(self):
        req = bytearray(packet(0, 0x81, 2, []))
        busy_resp = bytearray(req)
        busy_resp[1] = 1  # Busy
        chk = 0
        for v in busy_resp[3:89]:
            chk ^= v
        busy_resp[89] = chk

        busy_dev = Mock()
        busy_dev.send_feature_report.side_effect = len
        busy_dev.get_feature_report.return_value = bytes(busy_resp)
        with patch("deskbar.razer.time.sleep"):
            with self.assertRaises(RazerBusyError):
                RazerMouse(busy_dev)

        stale_resp = bytearray(req)
        stale_resp[1] = 2
        stale_resp[8] = 0x99  # Mismatched command byte
        chk = 0
        for v in stale_resp[3:89]:
            chk ^= v
        stale_resp[89] = chk
        stale_dev = Mock()
        stale_dev.send_feature_report.side_effect = len
        stale_dev.get_feature_report.return_value = bytes(stale_resp)
        with patch("deskbar.razer.time.sleep"):
            with self.assertRaises(RazerBusyError):
                RazerMouse(stale_dev)

        sleep_resp = bytearray(req)
        sleep_resp[1] = 4  # Timeout / asleep
        chk = 0
        for v in sleep_resp[3:89]:
            chk ^= v
        sleep_resp[89] = chk
        sleep_dev = Mock()
        sleep_dev.send_feature_report.side_effect = len
        sleep_dev.get_feature_report.return_value = bytes(sleep_resp)
        asleep_mouse = RazerMouse(sleep_dev, allow_asleep=True)
        self.assertTrue(asleep_mouse.asleep)

    def test_mouse_resync_forces_send_after_timeout_backoff(self):
        mouse = Mock()
        mouse.send.side_effect = [RazerTimeoutError("asleep"), True]
        self.engine._mouse_native = mouse
        self.engine.mouse_connected = True
        leds = [(12, 34, 56)] * 13
        grid = [[(12, 34, 56)] * 16] * 5
        with patch("deskbar.rgb_engine.time.monotonic", side_effect=[100.0, 100.0, 100.3, 101.0]):
            self.engine._send_razer_frame(grid, leds)
            self.assertTrue(self.engine._mouse_needs_resync)
            self.engine._send_razer_frame(grid, leds)  # Skipped during 0.6s backoff
            self.engine._send_razer_frame(grid, leds)  # Forced resync once backoff expires
        self.assertEqual(mouse.send.call_count, 2)
        self.assertEqual(mouse.send.call_args_list[0].kwargs, {})
        self.assertEqual(mouse.send.call_args_list[1].kwargs, {"force": True})
        self.assertFalse(self.engine._mouse_needs_resync)

    def test_unlock_clears_residual_power_suspend_and_wakes_monitor(self):
        with patch.object(self.engine, "release_to_vendor_mode"):
            self.engine.suspend_for_power()
            self.engine.on_session_lock()
        self.engine._monitor_wake.clear()
        with patch.object(self.engine, "_check_hardware_and_conflicts") as discover:
            self.engine.on_session_unlock()
            discover.assert_called_once()
        self.assertFalse(self.engine._power_suspended)
        self.assertFalse(self.engine.is_streaming_paused)
        self.assertTrue(self.engine._mouse_needs_resync)
        self.assertTrue(self.engine._monitor_wake.is_set())

    def test_five_new_full_spectrum_presets_are_distinct_calm_and_round_trip(self):
        # 1. Exact order and untouched PRESETS[0] ("Spectrum").
        self.assertEqual([p.name for p in PRESETS], ["Spectrum", "Aurora", "Eclipse", "Orbit", "Prism", "Starlight"])
        legacy_ripple = copy.deepcopy(PRESETS[3])
        legacy_ripple.name = "Ripple"
        self.assertTrue(matches_preset(legacy_ripple, PRESETS[3]))
        self.assertEqual(PRESETS[0].effect, "spectrum_cycle")
        self.assertEqual(PRESETS[0].speed, 0.06)
        self.assertEqual(PRESETS[0].spread, 0)

        # 2. All 6 presets round-trip cleanly through AppConfig.save() / load().
        with tempfile.TemporaryDirectory(dir=TEST_TEMP) as tmpdir:
            tmp_cfg = Path(tmpdir) / "settings.json"
            tmp_leg = Path(tmpdir) / "legacy.json"
            with (
                patch("deskbar.config.CONFIG_PATH", tmp_cfg),
                patch("deskbar.config.LEGACY_CONFIG_PATH", tmp_leg),
            ):
                cfg = AppConfig()
                cfg.profiles = [copy.deepcopy(p) for p in PRESETS]
                self.assertTrue(cfg.save())
                loaded = AppConfig.load()
        self.assertEqual([p.effect for p in loaded.profiles], [p.effect for p in PRESETS])
        self.assertEqual([p.name for p in loaded.profiles], [p.name for p in PRESETS])

        # 3. Motion, smoothness, readable keyboard floor, cohesive instant color & 6-color cycle for PRESETS[1..5].
        fan_frames_at_t42 = {}
        for idx, preset in enumerate(PRESETS):
            fans, kb, mouse = self.engine.compute_frame(4.2, preset)
            fan_frames_at_t42[preset.name] = fans
            kb_floor = min(max(rgb) for rgb in sum(kb, []))
            self.assertGreaterEqual(kb_floor, 50, f"{preset.name} keyboard keys should stay legible ({kb_floor})")
            if preset.name in {"Orbit", "Eclipse", "Prism", "Starlight"}:
                self.assertGreaterEqual(kb_floor, 65, f"{preset.name} keyboard floor should be >= 65 ({kb_floor})")

            if idx == 0:
                self.assertEqual(len(set(fans + sum(kb, []) + mouse)), 1)
                continue

            fan_floor = min(max(rgb) for rgb in fans)
            self.assertGreaterEqual(fan_floor, 75, f"{preset.name} fans should avoid jumpy near-black dips ({fan_floor})")
            self.assertGreaterEqual(len(set(fans)), 10, f"{preset.name} should use fan LEDs independently")
            self.assertGreaterEqual(len(set(sum(kb, []))), 10, f"{preset.name} should use keyboard matrix")
            self.assertGreaterEqual(len(set(mouse)), 6, f"{preset.name} should use mouse LEDs independently")

            # Visible animation across 1.8s on fans, keyboard, and mouse.
            f_a, k_a, m_a = self.engine.compute_frame(2.0, preset)
            f_b, k_b, m_b = self.engine.compute_frame(3.8, preset)
            for label, seq_a, seq_b in (
                ("fans", f_a, f_b),
                ("keyboard", sum(k_a, []), sum(k_b, [])),
                ("mouse", m_a, m_b),
            ):
                motion_delta = max(abs(a - b) for p1, p2 in zip(seq_a, seq_b) for a, b in zip(p1, p2))
                self.assertGreaterEqual(motion_delta, 60, f"{preset.name} moved too little on {label} ({motion_delta})")

            # Smooth 30 Hz stepping AND smooth coarse 10 Hz MSI fan stepping (no jumpiness).
            f1, k1, m1 = self.engine.compute_frame(6.0, preset)
            f2, k2, m2 = self.engine.compute_frame(6.0 + (1.0 / 30.0), preset)
            f_coarse, _, _ = self.engine.compute_frame(6.1, preset)
            all_1 = f1 + sum(k1, []) + m1
            all_2 = f2 + sum(k2, []) + m2
            max_delta = max(abs(a - b) for p1, p2 in zip(all_1, all_2) for a, b in zip(p1, p2))
            self.assertLessEqual(max_delta, 18, f"{preset.name} stepped too fast ({max_delta}/frame)")
            coarse_fan_delta = max(abs(a - b) for p1, p2 in zip(f1, f_coarse) for a, b in zip(p1, p2))
            self.assertLessEqual(coarse_fan_delta, 32, f"{preset.name} fans jumped too fast over 100ms ({coarse_fan_delta})")

            # Desktop fans should be multi-tone (not monochrome) within the first 10 LEDs.
            fan_hues = sorted(
                colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)[0]
                for r, g, b in fans[:10]
                if max(r, g, b) >= 16
            )
            fan_gaps = [fan_hues[i + 1] - fan_hues[i] for i in range(len(fan_hues) - 1)] + [1.0 - fan_hues[-1] + fan_hues[0]]
            self.assertGreaterEqual(1.0 - max(fan_gaps), 0.08, f"{preset.name} fans look monochrome")

            # Harmonious multi-tone desk palette for Aurora/Eclipse/Ripple/Prism vs simultaneous multi-color for Starlight.
            hues = sorted(
                colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)[0]
                for r, g, b in (fans + sum(kb, []) + mouse)
                if max(r, g, b) >= 16
            )
            gaps = [hues[i + 1] - hues[i] for i in range(len(hues) - 1)] + [1.0 - hues[-1] + hues[0]]
            circular_span = 1.0 - max(gaps)
            if preset.effect == "spectrum_starlight":
                inst_warm = inst_gc = inst_bm = False
                for r, g, b in fans + sum(kb, []) + mouse:
                    if max(r, g, b) >= 16:
                        h, s, _ = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
                        if s > 0.35:
                            if h < 0.20 or h >= 0.85:
                                inst_warm = True
                            elif 0.25 <= h < 0.55:
                                inst_gc = True
                            elif 0.55 <= h < 0.88:
                                inst_bm = True
                self.assertTrue(inst_warm and inst_gc and inst_bm, "Starlight should keep multiple colors at once")
            else:
                self.assertLess(circular_span, 0.50, f"{preset.name} should stay harmonious across the desk")

            # All 6 major color families visited across a 25-second cycle.
            families = set()
            for sec in range(26):
                sf, sk, sm = self.engine.compute_frame(float(sec), preset)
                for r, g, b in sf + sum(sk, []) + sm:
                    h, s, v = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
                    if s > 0.35 and v > 0.05:
                        if h < 0.04 or h >= 0.94:
                            families.add("red")
                        elif 0.04 <= h < 0.22:
                            families.add("orange_yellow")
                        elif 0.25 <= h < 0.43:
                            families.add("green")
                        elif 0.43 <= h < 0.57:
                            families.add("cyan")
                        elif 0.57 <= h < 0.72:
                            families.add("blue")
                        elif 0.72 <= h < 0.94:
                            families.add("purple_pink")
            self.assertEqual(
                families,
                {"red", "orange_yellow", "green", "cyan", "blue", "purple_pink"},
                f"{preset.name} missed color families: {families}",
            )

        # 4. All 6 presets look distinct on the fans at the same timestamp.
        self.assertEqual(len({tuple(v) for v in fan_frames_at_t42.values()}), 6)

        # 5. Preset-specific hardware-aware checks.
        eclipse_f, _, _ = self.engine.compute_frame(3.5, PRESETS[2])
        self.assertNotEqual(eclipse_f[:10], eclipse_f[10:20])

        _, ripple_kb, _ = self.engine.compute_frame(3.5, PRESETS[3])
        self.assertEqual(ripple_kb[0][0], ripple_kb[0][15])
        self.assertEqual(ripple_kb[0][0], ripple_kb[4][0])

        prism_f, _, _ = self.engine.compute_frame(3.5, PRESETS[4])
        self.assertNotEqual(prism_f[:10], prism_f[10:20])
        self.assertNotEqual(prism_f[:30], prism_f[30:])

        star_f, star_kb, _ = self.engine.compute_frame(3.5, PRESETS[5])
        self.assertNotEqual(star_f[:10], star_f[10:20])
        self.assertNotEqual(star_f[:30], star_f[30:])
        star_fan_peaks = [max(rgb) for rgb in star_f]
        self.assertGreaterEqual(min(star_fan_peaks), 75)
        self.assertGreaterEqual(max(star_fan_peaks), 210)
        self.assertGreaterEqual(min(max(rgb) for rgb in sum(star_kb, [])), 65)

    def test_mouse_rate_limit_does_not_force_bypass_min_interval(self):
        mouse = Mock()
        mouse.send.side_effect = [False, True]
        self.engine._mouse_native = mouse
        self.engine.mouse_connected = True
        leds = [(12, 34, 56)] * 13
        grid = [[(12, 34, 56)] * 16] * 5
        self.engine._send_razer_frame(grid, leds)
        self.assertTrue(self.engine._mouse_rate_limited)
        self.assertFalse(self.engine._mouse_needs_resync)
        self.engine._send_razer_frame(grid, leds)
        self.assertFalse(self.engine._mouse_rate_limited)
        self.assertEqual(mouse.send.call_count, 2)
        self.assertEqual(mouse.send.call_args_list[0].kwargs, {})
        self.assertEqual(mouse.send.call_args_list[1].kwargs, {})


class LampTests(unittest.TestCase):
    def lamp(self, count=13):
        lamp = LampArray.__new__(LampArray)
        lamp.device = Mock()
        lamp.device.send_feature_report.side_effect = len
        lamp.count=count
        lamp.controlled=True
        lamp.last_sent=0
        lamp.min_interval=0
        lamp.levels=[(255,255,255,1)]*count
        lamp.original_control=bytes((6,1))
        return lamp

    def test_uniform_color_is_one_range_report(self):
        lamp = self.lamp()
        lamp.send([(20,30,40)]*13)
        self.assertEqual(lamp.device.send_feature_report.call_args.args[0], struct.pack("<BBHHBBBB",5,1,0,12,20,30,40,1))

    def test_partial_batch_commits_only_on_final_report(self):
        lamp=self.lamp()
        lamp.send([(i,30,40) for i in range(13)])
        reports=[call.args[0] for call in lamp.device.send_feature_report.call_args_list]
        self.assertEqual([len(r) for r in reports], [51,51])
        self.assertEqual([r[1:3] for r in reports], [bytes([8,0]), bytes([5,1])])
        self.assertEqual(struct.unpack_from('<H',reports[-1],3)[0], 8)
        self.assertEqual(reports[-1][19:23], bytes([8,30,40,1]))

    def test_short_write_is_error(self):
        lamp=self.lamp()
        lamp.device.send_feature_report.side_effect=None
        lamp.device.send_feature_report.return_value=0
        with self.assertRaises(OSError): lamp.send([(0,0,0)]*13)

    def test_close_restores_original_autonomous_mode(self):
        lamp=self.lamp()
        lamp.close()
        lamp.device.send_feature_report.assert_called_once_with(bytes((6,1)))
        lamp.device.close.assert_called_once()

    def test_invalid_descriptor_is_rejected_before_control(self):
        device=Mock()
        device.get_report_descriptor.return_value=b'\x85\x01\x75\x08\x95\x01\xb1\x02'
        with self.assertRaises(ValueError): LampArray(device,1)
        device.send_feature_report.assert_not_called()

    def test_descriptor_feature_lengths(self):
        descriptor=b'\x85\x04\x75\x08\x95\x02\xb1\x02\x75\x10\x95\x08\xb1\x02\x75\x08\x95\x20\xb1\x02'
        self.assertEqual(feature_lengths(descriptor), {4:51})

    def test_periodic_control_refresh_reasserts_host_mode(self):
        lamp = self.lamp()
        lamp.last_control = 0.0
        lamp.control_refresh_interval = 2.0
        with patch("deskbar.lamparray.time.monotonic", return_value=10.0), patch("deskbar.lamparray.time.sleep"):
            lamp.send([(20, 30, 40)] * 13)
        reports = [call.args[0] for call in lamp.device.send_feature_report.call_args_list]
        self.assertEqual(reports[0], bytes((6, 0)))
        self.assertEqual(lamp.last_control, 10.0)


class AudioTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "win32", "Windows pycaw/COM audio")
    def test_current_pycaw_volume_api_and_balanced_com(self):
        volume=Mock()
        volume.GetMasterVolumeLevelScalar.return_value=.37
        volume.GetMute.return_value=0
        speakers=Mock(EndpointVolume=volume)
        with patch('deskbar.audio_bt.AudioUtilities.GetSpeakers',return_value=speakers), patch('deskbar.audio_bt.comtypes.CoInitialize') as init, patch('deskbar.audio_bt.comtypes.CoUninitialize') as uninit:
            manager=AudioBluetoothManager()
            self.assertEqual(manager.get_master_volume(),(37,False))
            self.assertTrue(manager.set_master_volume(150))
            volume.SetMasterVolumeLevelScalar.assert_called_once_with(1.0,None)
            self.assertEqual(init.call_count,uninit.call_count)

    @unittest.skipUnless(sys.platform == "win32", "Windows pycaw/COM audio")
    def test_missing_output_is_not_a_fabricated_volume(self):
        with patch('deskbar.audio_bt.AudioUtilities.GetSpeakers',side_effect=OSError()):
            self.assertEqual(AudioBluetoothManager().get_master_volume(),(None,False))
            self.assertIsNone(AudioBluetoothManager().toggle_mute())

    def test_universal_bluetooth_helpers_and_name_cleanup(self):
        self.assertTrue(is_bluetooth_enumerator("BTHENUM"))
        self.assertTrue(is_bluetooth_enumerator("BTHHFENUM"))
        self.assertFalse(is_bluetooth_enumerator("HDAUDIO"))

        self.assertTrue(is_handsfree_endpoint("Headset (Studio Buds Hands-Free)", "BTHHFENUM"))
        self.assertFalse(is_handsfree_endpoint("Headphones (Studio Buds Stereo)", "BTHENUM"))

        self.assertEqual(
            bluetooth_group_key("WH-1000XM5", "Headphones (WH-1000XM5 Stereo)"),
            bluetooth_group_key("WH-1000XM5 Hands-Free AG Audio", "Headset (WH-1000XM5 Hands-Free AG Audio)"),
        )
        self.assertEqual(
            clean_audio_name("Studio Monitor (NVIDIA High Definition Audio)", device_desc="Studio Monitor", is_bluetooth=False),
            "Studio Monitor",
        )
        self.assertEqual(
            clean_audio_name("Speakers (Realtek(R) Audio)", device_desc="Speakers", iface_name="Realtek(R) Audio", is_bluetooth=False),
            "Speakers (Realtek)",
        )
        self.assertEqual(
            clean_audio_name("Headphones (WH-1000XM5 Stereo)", iface_name="WH-1000XM5 Stereo", is_bluetooth=True),
            "WH-1000XM5",
        )
        self.assertEqual(friendly_app_name("chrome.exe"), "Chrome")
        self.assertEqual(friendly_app_name("spotify.exe"), "Spotify")
        self.assertEqual(friendly_app_name("my_audio_app.exe"), "My Audio App")

    @unittest.skipUnless(sys.platform == "win32", "Windows pycaw/COM audio sessions")
    def test_mic_mute_and_app_sessions_handle_missing_devices_and_grouping(self):
        with (
            patch("deskbar.audio_bt.comtypes.CoCreateInstance", side_effect=OSError("no mic")),
            patch("deskbar.audio_bt.comtypes.CoInitialize"),
            patch("deskbar.audio_bt.comtypes.CoUninitialize"),
        ):
            mgr = AudioBluetoothManager()
            self.assertIsNone(mgr.get_mic_mute())
            self.assertIsNone(mgr.toggle_mic_mute())

        class _Vol:
            def __init__(self, v, m):
                self._v, self._m = v, m
            def GetMasterVolume(self): return self._v
            def GetMute(self): return self._m

        class _Proc:
            def __init__(self, name): self._n = name
            def name(self): return self._n

        from types import SimpleNamespace
        sessions = [
            SimpleNamespace(Process=_Proc("chrome.exe"), SimpleAudioVolume=_Vol(0.8, False), State=1),
            SimpleNamespace(Process=_Proc("chrome.exe"), SimpleAudioVolume=_Vol(0.4, False), State=0),
            SimpleNamespace(Process=_Proc("Discord.exe"), SimpleAudioVolume=_Vol(0.5, True), State=0),
            SimpleNamespace(Process=None, SimpleAudioVolume=None, State=1),
        ]
        with (
            patch("deskbar.audio_bt.AudioUtilities.GetAllSessions", return_value=sessions),
            patch("deskbar.audio_bt.comtypes.CoInitialize"),
            patch("deskbar.audio_bt.comtypes.CoUninitialize"),
        ):
            out = AudioBluetoothManager().list_app_sessions()
        self.assertEqual([s.name for s in out], ["Chrome", "Discord"])
        self.assertEqual(out[0].volume, 60)
        self.assertTrue(out[0].active)
        self.assertTrue(out[1].muted)

        cap1 = SimpleNamespace(
            id="{0.0.1.00000000}.{1111}",
            FriendlyName="Microphone (Yeti Nano)",
            state="AudioEndpointState.Active",
            properties={
                "{A45C254E-DF1C-4EFD-8020-67D146A850E0} 2": "Yeti Nano",
                "{A45C254E-DF1C-4EFD-8020-67D146A850E0} 24": "USB",
                "{B3F8FA53-0004-438E-9003-51A46E139BFC} 6": "Yeti Nano",
            },
        )
        cap2 = SimpleNamespace(
            id="{0.0.1.00000000}.{2222}",
            FriendlyName="Microphone (Webcam)",
            state="AudioEndpointState.Active",
            properties={},
        )
        with (
            patch("deskbar.audio_bt.AudioUtilities.GetAllDevices", return_value=[cap2, cap1]),
            patch.object(AudioBluetoothManager, "get_default_input_id", return_value="{0.0.1.00000000}.{1111}"),
            patch("deskbar.audio_bt.comtypes.CoInitialize"),
            patch("deskbar.audio_bt.comtypes.CoUninitialize"),
        ):
            inputs = AudioBluetoothManager().list_input_devices()
        self.assertEqual([(d.name, d.is_default) for d in inputs], [("Yeti Nano", True), ("Microphone (Webcam)", False)])

    @unittest.skipUnless(sys.platform == "win32", "Windows DXVA2/CCD brightness")
    def test_per_monitor_brightness_listing_and_updates(self):
        from deskbar.display_power import DisplayPowerManager, MonitorInfo

        desktop_mons = [MonitorInfo("dxva2:0", "Desktop Monitor", 64, "dxva2", 0)]
        with patch("deskbar.display_power.threading.Thread"):
            desktop_mgr = DisplayPowerManager()
        with (
            patch("deskbar.display_power.psutil.sensors_battery", return_value=None),
            patch("deskbar.display_power._native_dxva2_probe", return_value=desktop_mons),
            patch("deskbar.display_power._brightness_api") as sbc_loader,
            patch("deskbar.display_power._native_dxva2_set", return_value=True) as dxva_set,
        ):
            self.assertEqual(desktop_mgr._probe_methods(), ["dxva2"])
            sbc_loader.assert_not_called()
            self.assertTrue(desktop_mgr.set_brightness(72))
            dxva_set.assert_called_once_with(72)

        fake_api = Mock()
        fake_api.list_monitors_info.side_effect = lambda method=None: (
            [{"name": "Studio Monitor", "index": 0}, {"name": "Studio Monitor", "index": 1}] if method == "vcp" else []
        )
        fake_api.get_brightness.side_effect = lambda method=None: [70, 50] if method == "vcp" else []

        with patch("deskbar.display_power.threading.Thread"):
            mgr = DisplayPowerManager()
        with (
            patch("deskbar.display_power._native_dxva2_probe", return_value=[]),
            patch("deskbar.display_power._brightness_api", return_value=fake_api),
        ):
            methods = mgr._probe_methods()
            self.assertEqual(methods, ["vcp"])
            mons = mgr.list_monitors()
            self.assertEqual([(m.id, m.name, m.brightness) for m in mons], [("vcp:0", "Studio Monitor", 70), ("vcp:1", "Studio Monitor (2)", 50)])
            self.assertTrue(mgr.set_monitor_brightness("vcp:1", 90))
            fake_api.set_brightness.assert_called_once_with(90, display=1, method="vcp")
            self.assertEqual(mgr.get_brightness(), 80)

    @unittest.skipUnless(sys.platform == "win32", "Windows DXVA2 VCP input switching")
    def test_vcp_input_parsing_and_set_monitor_input(self):
        from deskbar.display_power import DisplayPowerManager, MonitorInfo, parse_vcp_inputs

        lenovo_caps = "(prot(monitor)type(LCD)model(Studio-27)cmds(01 02 03)vcp(10 12 14(01 05) 60(0F 11 13) D6(01 04))mccs_ver(2.2))"
        parsed = parse_vcp_inputs(lenovo_caps)
        self.assertEqual([(i.code, i.name, i.short_name) for i in parsed], [
            (0x0F, "DisplayPort", "DP"),
            (0x11, "HDMI", "HDMI"),
            (0x13, "USB-C", "USB-C"),
        ])

        multi_caps = "(vcp(10 60(0F 10 11 12 1B) 62))"
        parsed_multi = parse_vcp_inputs(multi_caps)
        self.assertEqual([(i.code, i.name, i.short_name) for i in parsed_multi], [
            (0x0F, "DisplayPort 1", "DP 1"),
            (0x10, "DisplayPort 2", "DP 2"),
            (0x11, "HDMI 1", "HDMI 1"),
            (0x12, "HDMI 2", "HDMI 2"),
            (0x1B, "USB-C", "USB-C"),
        ])

        with patch("deskbar.display_power.threading.Thread"):
            mgr = DisplayPowerManager()
        mgr._monitors = [MonitorInfo("dxva2:0", "Studio-27", 40, "dxva2", 0, inputs=parsed, current_input=0x11)]
        with patch("deskbar.display_power._native_dxva2_set_input", return_value=True) as mock_set_in:
            self.assertTrue(mgr.set_monitor_input("dxva2:0", 0x13))
            mock_set_in.assert_called_once_with(0x13, target_index=0)
            self.assertEqual(mgr.list_monitors()[0].current_input, 0x13)


class NetworkTests(unittest.TestCase):
    def test_human_readable_rate_and_link_speed(self):
        self.assertEqual(format_rate(125000), '1.0 Mbps')
        self.assertEqual(format_rate(125000000), '1.0 Gbps')
        self.assertEqual(format_rate(-99), '0 Kbps')
        self.assertEqual(format_link_speed(0), '0 bps')
        self.assertEqual(format_link_speed(2_500_000_000), '2.5 Gbps')
        self.assertEqual(format_link_speed(1_000_000_000), '1 Gbps')
        self.assertEqual(format_link_speed(866_000_000), '866 Mbps')

    def test_disconnected_preference_does_not_elevate(self):
        manager=NetworkManager()
        manager.adapters=[Adapter(1,'Wi-Fi','Wi-Fi',False,'0 bps')]
        with patch.object(manager,'refresh_adapters'), patch('deskbar.network.powershell') as ps:
            with self.assertRaises(OSError): manager.prefer('Wi-Fi')
            ps.assert_not_called()

    def test_unknown_preference_rejected(self):
        with self.assertRaises(ValueError): NetworkManager().prefer("anything; dangerous")

    @unittest.skipUnless(sys.platform == "win32", "Windows native/PowerShell network fallback")
    def test_empty_adapter_list_and_native_fallback(self):
        manager=NetworkManager()
        with patch('deskbar.network._native_list_adapters',return_value=[]), patch('deskbar.network.powershell') as ps:
            adapters,rates=manager.snapshot()
            self.assertEqual((adapters,rates),([],{}))
            ps.assert_not_called()

        manager2=NetworkManager()
        with patch('deskbar.network._native_list_adapters',side_effect=OSError('no win32')), patch('deskbar.network.powershell',return_value='[]'):
            adapters,rates=manager2.snapshot()
            self.assertEqual((adapters,rates),([],{}))


class CleanerTests(unittest.TestCase):
    def test_recent_files_survive_cleanup(self):
        with tempfile.TemporaryDirectory(dir=TEST_TEMP) as directory, patch.dict(os.environ,{'TEMP':directory}):
            recent=Path(directory)/'important.tmp'
            recent.write_text('still in use')
            self.assertEqual(SystemCleaner().clean_temp_files(),(0,0.0))
            self.assertTrue(recent.exists())

    def test_similar_names_are_not_killed(self):
        process=Mock(info={'name':'razer-personal-document.exe','pid':999,'memory_info':None})
        with patch('deskbar.system_cleaner.psutil.process_iter',return_value=[process]):
            self.assertEqual(SystemCleaner().kill_bloatware(),(0,0.0))
            process.kill.assert_not_called()

    @unittest.skipUnless(sys.platform == "win32", "Windows Razer/MSI bloatware scanner")
    def test_bloatware_stats_only_queries_memory_for_vendor_processes(self):
        other = Mock(info={'name': 'chrome.exe'})
        razer = Mock(info={'name': 'razer central.exe'})
        razer.memory_info.return_value = SimpleNamespace(rss=50 * 1024 * 1024)
        msi_denied = Mock(info={'name': 'ledkeeper2.exe'})
        msi_denied.memory_info.side_effect = psutil.AccessDenied(pid=1234)
        msi_ok = Mock(info={'name': 'mystic_light_service.exe'})
        msi_ok.memory_info.return_value = SimpleNamespace(rss=20 * 1024 * 1024)

        cleaner = SystemCleaner()
        with (
            patch('deskbar.system_cleaner.psutil.process_iter', return_value=[other, razer, msi_denied, msi_ok]) as mock_iter,
            patch.object(cleaner, 'installed_vendors', return_value=(True, True)),
            patch('deskbar.system_cleaner.psutil.virtual_memory', return_value=SimpleNamespace(percent=50.0, used=16 * 1024**3, total=32 * 1024**3)),
        ):
            stats = cleaner.get_bloatware_stats()

        mock_iter.assert_called_once_with(['name'])
        other.memory_info.assert_not_called()
        razer.memory_info.assert_called_once()
        msi_denied.memory_info.assert_called_once()
        msi_ok.memory_info.assert_called_once()
        self.assertEqual(stats.razer_count, 1)
        self.assertEqual(stats.razer_mb, 50.0)
        self.assertEqual(stats.msi_count, 2)
        self.assertEqual(stats.msi_mb, 20.0)

    def test_msi_stop_is_lighting_only_and_preserves_cooling_service(self):
        from deskbar.system_cleaner import MSI_LIGHTING_SERVICES, MSI_PROCESS_NAMES

        self.assertNotIn("MSI_Center_Service", MSI_LIGHTING_SERVICES)
        self.assertNotIn("MSI_Case_Service", MSI_LIGHTING_SERVICES)
        self.assertNotIn("msi.centralserver.exe", MSI_PROCESS_NAMES)
        self.assertNotIn("msi.terminalserver.exe", MSI_PROCESS_NAMES)
        self.assertIn("LightKeeperService", MSI_LIGHTING_SERVICES)
        self.assertIn("Mystic_Light_Service", MSI_LIGHTING_SERVICES)
        self.assertIn("ledkeeper2.exe", MSI_PROCESS_NAMES)

    def test_refresh_rate_normalization_and_macos_options(self):
        from deskbar.display_power import build_macos_refresh_options, normalize_refresh_rates

        self.assertEqual(normalize_refresh_rates([29, 30, 50, 59, 60, 119, 120, 144], current_hz=60), (30, 50, 60, 120, 144))
        self.assertEqual(normalize_refresh_rates([59, 60], current_hz=59), (59, 60))

        cur = (1920, 1080, 3840, 2160, 60.0, 0)
        usable = [
            (1920, 1080, 3840, 2160, 60.0, 0),
            (1920, 1080, 3840, 2160, 120.0, 0),
            (1280, 720, 2560, 1440, 60.0, 0),
        ]
        cur_hz, supported, spec_map = build_macos_refresh_options(usable, cur)
        self.assertEqual(cur_hz, 60)
        self.assertEqual(supported, (60, 120))
        self.assertIn(120, spec_map)


class GeneralizationTests(unittest.TestCase):
    def test_matches_preset_ignores_brightness(self):
        dimmed = copy.deepcopy(PRESETS[0])
        dimmed.brightness = 35
        self.assertTrue(matches_preset(dimmed, PRESETS[0]))
        self.assertFalse(matches_preset(dimmed, PRESETS[1]))
        dimmed.speed = 0.25
        self.assertFalse(matches_preset(dimmed, PRESETS[0]))

    def test_task_process_running_matches_script_marker(self):
        running = (r'"C:\Program Files\FreeFileSync\FreeFileSync_x64.exe" "C:\Sync\C_to_D.ffs_batch"',)
        self.assertTrue(_task_process_running("Sync_C_to_D", r'powershell.exe -File "C:\Sync\C_to_D.ffs_batch"', running))
        self.assertFalse(_task_process_running("Sync_D_to_E", r'powershell.exe -File "C:\Sync\D_to_E.ffs_batch"', running))

    def test_openrgb_parser_dedup_and_send(self):
        def bstr(s: str) -> bytes:
            raw = s.encode("utf-8") + b"\x00"
            return struct.pack("<H", len(raw)) + raw

        payload = bytearray()
        payload.extend(struct.pack("<Ii", 0, DEVICE_TYPE_MOTHERBOARD))
        payload.extend(bstr("MSI MAG Board"))
        payload.extend(bstr("MSI"))
        payload.extend(bstr("Desc"))
        payload.extend(bstr("1.0"))
        payload.extend(bstr("SER"))
        payload.extend(bstr("HID"))
        payload.extend(struct.pack("<Hi", 0, -1))
        payload.extend(struct.pack("<H", 1))
        payload.extend(bstr("JRGB1"))
        payload.extend(struct.pack("<iIIIH", 1, 1, 30, 8, 0))
        payload.extend(struct.pack("<H", 8))

        dev = parse_controller_data(bytes(payload), 0, protocol_version=2)
        self.assertIsNotNone(dev)
        self.assertEqual(dev.led_count, 8)
        self.assertTrue(_should_skip_device(dev, skip_kb=False, skip_mouse=False, skip_msi=True))
        self.assertFalse(_should_skip_device(dev, skip_kb=False, skip_mouse=False, skip_msi=False))

        kb_dev = OpenRGBDevice(1, "Keychron Q1", "Keychron", DEVICE_TYPE_KEYBOARD, 4)
        self.assertTrue(_should_skip_device(kb_dev, skip_kb=True, skip_mouse=False, skip_msi=False))

        client = OpenRGBClient()
        sock = Mock()
        client._sock = sock
        client.devices = [dev]
        ok = client.send_frame([(10, 20, 30)] * 20, [[(1, 2, 3)] * 4], [(4, 5, 6)] * 13, skip_msi=False)
        self.assertTrue(ok)
        sent = sock.sendall.call_args[0][0]
        self.assertEqual(sent[:4], b"ORGB")
        _, dev_idx, pkt_id, pkt_len = struct.unpack("<4sIII", sent[:16])
        self.assertEqual((dev_idx, pkt_id, pkt_len), (0, 1050, 4 + 2 + 8 * 4))


if __name__ == '__main__':
    unittest.main()
