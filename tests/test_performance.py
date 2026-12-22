from __future__ import annotations

from datetime import datetime, timedelta
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from deskbar.performance import (
    BatteryStats,
    GpuStats,
    PerformanceMonitor,
    clean_gpu_name,
    classify_sync_result,
    _detect_sync_tool,
    format_battery_badge,
    format_bytes_gb,
    format_relative_time,
    friendly_task_name,
    read_battery_stats,
)


class PerformanceTests(unittest.TestCase):
    def test_format_bytes_relative_time_and_friendly_names(self):
        self.assertEqual(format_bytes_gb(538.3), "538 GB")
        self.assertEqual(format_bytes_gb(48.4), "48.4 GB")
        self.assertEqual(format_bytes_gb(1822.2), "1.8 TB")
        self.assertEqual(friendly_task_name("Project_C_to_D_Mirror"), "Project C to D Mirror")
        self.assertEqual(friendly_task_name("Weekly_Drive_Backup"), "Weekly Drive Backup")
        self.assertEqual(clean_gpu_name("NVIDIA GeForce Sample GPU"), "Sample GPU")
        self.assertEqual(clean_gpu_name("AMD Radeon(TM) Graphics"), "Radeon Graphics")

        now = datetime(2026, 5, 10, 14, 0, 0)
        self.assertEqual(format_relative_time(None, now), "Not run yet")
        self.assertEqual(format_relative_time(now - timedelta(seconds=20), now), "Just now")
        self.assertEqual(format_relative_time(now - timedelta(minutes=12), now), "12m ago")
        self.assertEqual(format_relative_time(now - timedelta(hours=3), now), "3h ago")
        self.assertEqual(format_relative_time(now - timedelta(days=1), now), "Yesterday")
        self.assertEqual(format_relative_time(now - timedelta(days=4), now), "4d ago")
        self.assertEqual(format_relative_time(now - timedelta(days=12), now), "Apr 28")

    @unittest.skipUnless(sys.platform == "win32", "Windows drive letter filtering")
    def test_drives_filter_cloud_mounts(self):
        mon = PerformanceMonitor()
        fake_parts = [
            SimpleNamespace(device="C:\\", mountpoint="C:\\", fstype="NTFS", opts="rw,fixed"),
            SimpleNamespace(device="G:\\", mountpoint="G:\\", fstype="FAT32", opts="rw,fixed"),
            SimpleNamespace(device="Z:\\", mountpoint="Z:\\", fstype="CDFS", opts="ro,cdrom"),
        ]
        usage = SimpleNamespace(used=500 * 1024**3, total=1000 * 1024**3, free=500 * 1024**3, percent=50.0)
        labels = {"C:\\": "Windows", "G:\\": "Google Drive"}
        with (
            patch("deskbar.performance.psutil.disk_partitions", return_value=fake_parts),
            patch("deskbar.performance.psutil.disk_usage", return_value=usage),
            patch("deskbar.performance._volume_label", side_effect=lambda m: labels.get(m, "")),
        ):
            drives = mon._read_drives()
        self.assertEqual(len(drives), 1)
        self.assertEqual(drives[0].letter, "C:")
        self.assertEqual(drives[0].label, "Windows")

    @unittest.skipUnless(sys.platform == "win32", "Windows NVML/DXGI/PDH GPU monitoring")
    def test_gpu_prefers_nvml_then_falls_back_to_dxgi_pdh_or_none(self):
        mon = PerformanceMonitor()
        nvml_gpu = GpuStats("Sample GPU", 55, 4.0, 16.0, 61)
        dxgi_gpu = GpuStats("Radeon Graphics", 24, 0.5, 8.0, None)
        with (
            patch.object(mon, "_read_gpu_nvml", return_value=nvml_gpu),
            patch.object(mon, "_read_gpu_dxgi_pdh", return_value=dxgi_gpu) as dxgi_mock,
        ):
            self.assertEqual(mon._read_gpu(), nvml_gpu)
            dxgi_mock.assert_not_called()

        with (
            patch.object(mon, "_read_gpu_nvml", return_value=None),
            patch.object(mon, "_read_gpu_dxgi_pdh", return_value=dxgi_gpu),
        ):
            self.assertEqual(mon._read_gpu(), dxgi_gpu)

        with (
            patch.object(mon, "_read_gpu_nvml", return_value=None),
            patch.object(mon, "_read_gpu_dxgi_pdh", return_value=None),
        ):
            self.assertIsNone(mon._read_gpu())

    def test_cloud_app_detection_and_sync_task_validation(self):
        mon = PerformanceMonitor()
        procs = [
            Mock(info={"name": "OneDrive.exe"}),
            Mock(info={"name": "GoogleDriveFS.exe"}),
            Mock(info={"name": "python.exe"}),
        ]
        with patch("deskbar.performance.psutil.process_iter", return_value=procs):
            self.assertEqual(mon._read_cloud_apps(), ["Google Drive", "OneDrive"])

        if sys.platform == "win32":
            with self.assertRaises(ValueError):
                mon.run_sync_task("UnknownTask")

            mon._sync_tasks = [SimpleNamespace(name="Project_Sync")]
            with (
                patch("deskbar.performance.subprocess.run", return_value=Mock(returncode=0)),
                patch.object(mon, "_read_sync_tasks", return_value=[]),
            ):
                self.assertTrue(mon.run_sync_task("Project_Sync"))

    @unittest.skipUnless(sys.platform == "win32", "Windows COM scheduled task reader")
    def test_com_sync_tasks_ole_dates_and_fallback(self):
        class _Collection:
            def __init__(self, items):
                self._items = items
                self.Count = len(items)
            def Item(self, idx):
                return self._items[idx - 1]

        ole_now = (datetime(2026, 12, 10, 14, 30) - datetime(1899, 12, 30)).total_seconds() / 86400.0
        tasks = [
            SimpleNamespace(
                Name="Project_Sync",
                Definition=SimpleNamespace(Actions=_Collection([SimpleNamespace(Path="robocopy.exe", Arguments="C:\\ D:\\")])),
                LastRunTime=ole_now,
                LastTaskResult=0,
            ),
            SimpleNamespace(
                Name="Deskbar_Helper",
                Definition=SimpleNamespace(Actions=_Collection([SimpleNamespace(Path="deskbar.exe", Arguments="sync")])),
                LastRunTime=ole_now,
                LastTaskResult=0,
            ),
            SimpleNamespace(
                Name="Unrelated_Update",
                Definition=SimpleNamespace(Actions=_Collection([SimpleNamespace(Path="updater.exe", Arguments="")])),
                LastRunTime=ole_now,
                LastTaskResult=0,
            ),
        ]
        svc = Mock()
        svc.GetFolder.return_value.GetTasks.return_value = _Collection(tasks)

        mon = PerformanceMonitor()
        with (
            patch("deskbar.performance.comtypes.client.CreateObject", return_value=svc),
            patch("deskbar.performance.comtypes.CoInitialize") as init,
            patch("deskbar.performance.comtypes.CoUninitialize") as uninit,
        ):
            out = mon._read_sync_tasks(force=True)
        self.assertEqual([t.name for t in out], ["Project_Sync"])
        self.assertTrue(out[0].last_ok)
        self.assertEqual(out[0].last_run_at.year, 2026)
        self.assertEqual(init.call_count, uninit.call_count)

        mon._last_sync_scan = -120.0
        with (
            patch.object(mon, "_read_sync_tasks_com", side_effect=OSError("COM blocked")),
            patch.object(mon, "_read_sync_tasks_powershell", return_value=[SimpleNamespace(name="Fallback_Sync")]) as ps_mock,
        ):
            out2 = mon._read_sync_tasks(force=True)
        ps_mock.assert_called_once()
        self.assertEqual([t.name for t in out2], ["Fallback_Sync"])

        with (
            patch.object(mon, "_read_gpu") as gpu_mock,
            patch.object(mon, "_read_drives", return_value=[]),
            patch.object(mon, "_read_cloud_apps", return_value=[]),
            patch.object(mon, "_read_sync_tasks") as sync_mock,
        ):
            snap = mon.snapshot(include_sync=False, include_gpu=False)
        gpu_mock.assert_not_called()
        sync_mock.assert_not_called()
        self.assertEqual([t.name for t in snap.sync_tasks], ["Fallback_Sync"])

    def test_sync_exit_code_classification_and_running_ttl(self):
        self.assertEqual(classify_sync_result(0, "robocopy"), (True, "ok", "No changes needed"))
        self.assertEqual(classify_sync_result(1, "robocopy"), (True, "ok", "Files synced successfully"))
        self.assertEqual(classify_sync_result(3, "robocopy")[0], True)
        self.assertEqual(classify_sync_result(8, "robocopy")[0], False)

        self.assertEqual(classify_sync_result(0, "freefilesync")[1], "ok")
        self.assertEqual(classify_sync_result(1, "freefilesync"), (True, "warn", "Synced with warnings (exit code 1)"))
        self.assertEqual(classify_sync_result(2, "freefilesync")[0], False)
        self.assertEqual(classify_sync_result(3, "freefilesync")[0], False)

        self.assertEqual(classify_sync_result(267009, "freefilesync"), (None, "running", "Syncing now"))
        self.assertEqual(classify_sync_result(0, "freefilesync", is_running=True), (None, "running", "Syncing now"))
        self.assertEqual(classify_sync_result(267011, "")[1], "never")

        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "sync_job.ps1"
            script.write_text("# run freefilesync\nexit 1\n", encoding="utf-8")
            self.assertEqual(_detect_sync_tool(f'powershell.exe -File "{script}"'), "freefilesync")

        if sys.platform == "win32":
            mon = PerformanceMonitor()
            mon._sync_tasks = [SimpleNamespace(is_running=True)]
            mon._last_sync_scan = 100.0
            with (
                patch("deskbar.performance.time.monotonic", return_value=105.0),
                patch.object(mon, "_read_sync_tasks_com", return_value=[SimpleNamespace(is_running=False)]) as com_mock,
            ):
                mon._read_sync_tasks(force=False)
            com_mock.assert_called_once()

    def test_gpu_stats_and_snapshot_cooling_defaults(self):
        gpu = GpuStats("Sample GPU", 40, 4.0, 16.0, 58)
        self.assertIsNone(gpu.fan_pct)
        self.assertEqual(gpu.fan_rpms, ())
        gpu_with_fans = GpuStats("Sample GPU", 40, 4.0, 16.0, 58, fan_pct=42, fan_rpms=(1240, 1260))
        self.assertEqual(gpu_with_fans.fan_pct, 42)
        self.assertEqual(gpu_with_fans.fan_rpms, (1240, 1260))

        mon = PerformanceMonitor()
        with (
            patch.object(mon, "_read_gpu", return_value=gpu_with_fans),
            patch.object(mon, "_read_drives", return_value=[]),
            patch.object(mon, "_read_cloud_apps", return_value=[]),
            patch.object(mon, "_read_sync_tasks", return_value=[]),
            patch("deskbar.performance.read_power_mode", return_value="balanced"),
            patch.object(mon._cooling, "read", wraps=mon._cooling.read) as cool_read,
        ):
            snap = mon.snapshot(include_sync=False, include_gpu=True)
        self.assertEqual(snap.power_mode, "balanced")
        cool_read.assert_called_once_with(gpu_fan_pct=42, gpu_fan_rpms=(1240, 1260), gpu_fan_source="NVML")
        self.assertGreaterEqual(len(snap.cooling.sensors), 1)

    def test_battery_stats_and_badge_formatting(self):
        with patch("deskbar.performance.psutil.sensors_battery", return_value=None):
            self.assertIsNone(read_battery_stats())
            self.assertEqual(format_battery_badge(None), ("", ""))

        with patch(
            "deskbar.performance.psutil.sensors_battery",
            return_value=SimpleNamespace(percent=84.4, power_plugged=False, secsleft=15600),
        ):
            bat = read_battery_stats()
        self.assertEqual(bat, BatteryStats(percent=84, plugged=False, secs_left=15600))
        short, tip = format_battery_badge(bat)
        self.assertEqual(short, "84%")
        self.assertIn("4h 20m", tip)

        charging = BatteryStats(percent=62, plugged=True, secs_left=None)
        c_short, c_tip = format_battery_badge(charging)
        self.assertEqual(c_short, "⚡ 62%")
        self.assertIn("Charging", c_tip)

        if sys.platform == "win32":
            mon = PerformanceMonitor()
            with patch("deskbar.performance.ctypes.CDLL", side_effect=OSError("missing")):
                self.assertEqual(mon._read_amd_adl_sensors(), (None, None, ()))
                self.assertEqual(mon._read_intel_igcl_sensors(), (None, None, ()))

    def test_snapshot_tolerates_cpu_freq_errors_on_apple_silicon(self):
        mon = PerformanceMonitor()
        for exc in (FileNotFoundError("no cpufreq"), OSError("unsupported"), NotImplementedError(), RuntimeError("pmgr")):
            with (
                self.subTest(exc=type(exc).__name__),
                patch("deskbar.performance.psutil.cpu_freq", side_effect=exc),
                patch.object(mon, "_read_drives", return_value=[]),
                patch.object(mon, "_read_cloud_apps", return_value=[]),
                patch.object(mon, "_read_sync_tasks", return_value=[]),
                patch.object(mon._cooling, "read", return_value=mon._cooling.read(gpu_fan_pct=None, gpu_fan_rpms=())),
            ):
                snap = mon.snapshot(include_sync=False, include_gpu=False)
            self.assertIsNone(snap.cpu_freq_ghz)


if __name__ == "__main__":
    unittest.main()
