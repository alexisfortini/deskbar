"""Render Controls, Performance, and Settings tabs in Light and Dark modes."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from copy import deepcopy
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import Mock

from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import QApplication

from deskbar.audio_bt import AppAudioSession, AudioDeviceItem
from deskbar.config import AppConfig
from deskbar.display_power import MonitorInfo, MonitorInput
from deskbar.cooling import CoolingSensor, CoolingSnapshot
from deskbar.network import Adapter
from deskbar.performance import DriveStats, GpuStats, PerformanceSnapshot, SyncTaskInfo
from deskbar.presets import PRESETS
from deskbar.rgb_engine import RGBEngine
from deskbar.system_cleaner import BloatwareStats
from deskbar.ui import DeskbarWindow


def sample_performance_snapshot() -> PerformanceSnapshot:
    now = datetime.now()
    return PerformanceSnapshot(
        cpu_name="8-Core Processor",
        cpu_pct=18,
        cpu_cores=8,
        cpu_freq_ghz=4.2,
        gpu=GpuStats("Graphics Card", 42, 4.7, 16.0, 62),
        memory_used_gb=16.0,
        memory_total_gb=32.0,
        memory_pct=50,
        drives=[
            DriveStats("C:", "System", 420.0, 1024.0, 604.0, 41),
            DriveStats("D:", "Work", 810.0, 2048.0, 1238.0, 40),
            DriveStats("E:", "Backup", 640.0, 2048.0, 1408.0, 31),
        ],
        sync_tasks=[
            SyncTaskInfo("Project_Sync", "Project Sync", "Today, 10:00 AM", True, 0, now - timedelta(hours=2)),
            SyncTaskInfo("Drive_Backup", "Drive Backup", "Yesterday, 8:00 PM", True, 0, now - timedelta(days=1)),
        ],
        cloud_apps=["OneDrive", "Dropbox"],
        power_mode="balanced",
        cooling=CoolingSnapshot(
            sensors=(
                CoolingSensor("Coolant", "coolant", 31.4, "°C", "aquasuite"),
                CoolingSensor("Flow", "flow", 142.0, "L/h", "aquasuite"),
                CoolingSensor("Pump", "pump", 2850.0, "RPM", "aquasuite"),
                CoolingSensor("Radiator Fans", "fan", 920.0, "RPM", "aquasuite"),
                CoolingSensor("GPU Fan 1", "fan", 1240.0, "RPM", "NVML", percent=42),
                CoolingSensor("GPU Fan 2", "fan", 1255.0, "RPM", "NVML", percent=42),
            ),
            sources=("aquasuite", "NVML"),
        ),
    )


def make_window(app, dark: bool = True) -> DeskbarWindow:
    config = AppConfig()
    config.save = Mock(return_value=True)
    config.profiles = [deepcopy(p) for p in PRESETS]
    config.active_profile_index = 0
    engine = RGBEngine(config)
    engine.msi_connected = engine.kb_connected = engine.mouse_connected = True
    engine.kb_battery, engine.mouse_battery = 100, 87
    fans, keyboard, mouse = engine.compute_frame(5.0, config.profiles[0])
    engine.preview_fans, engine.preview_kb_grid, engine.preview_mouse = fans, keyboard, mouse
    engine.preview_kb = keyboard[2]

    display = Mock()
    display.is_dark_mode.return_value = dark
    display.get_brightness.return_value = 68
    display.brightness_available = True
    display.caffeine_active = False
    monitors = [
        MonitorInfo(
            "vcp:0",
            "Studio Monitor",
            68,
            "vcp",
            0,
            inputs=(
                MonitorInput(0x0F, "DisplayPort", "DP"),
                MonitorInput(0x11, "HDMI", "HDMI"),
                MonitorInput(0x13, "USB-C", "USB-C"),
            ),
            current_input=0x11,
            scale_percent=150,
            supported_scales=(100, 125, 150, 175, 200, 225, 250),
            recommended_scale=150,
            is_primary=True,
            refresh_hz=120,
            supported_refresh_rates=(60, 120, 144),
        ),
        MonitorInfo(
            "vcp:1",
            "Side Display",
            54,
            "vcp",
            1,
            scale_percent=100,
            supported_scales=(100, 125, 150, 175),
            recommended_scale=100,
        ),
        MonitorInfo(
            "wmi:0",
            "Built-in Display",
            82,
            "wmi",
            0,
            scale_percent=125,
            supported_scales=(100, 125, 150, 175, 200),
            recommended_scale=125,
        ),
    ]
    display.list_monitors.return_value = monitors

    audio = Mock()
    audio.get_master_volume.return_value = (42, False)
    audio.get_mic_mute.return_value = False
    audio.list_app_sessions.return_value = [
        AppAudioSession("Spotify", "spotify.exe", 75, False, True),
        AppAudioSession("Chrome", "chrome.exe", 60, False, True),
        AppAudioSession("Discord", "discord.exe", 85, False, True),
        AppAudioSession("VS Code", "code.exe", 40, True, False),
        AppAudioSession("Steam", "steam.exe", 55, False, False),
    ]
    devices = [
        AudioDeviceItem("out1", "Studio Monitor", "Studio Monitor", True, True, False, "output", "Studio Monitor (Display Audio)"),
        AudioDeviceItem("a", "Wireless Headphones", "Wireless Headphones", True, False, True, "bluetooth", "Headphones (Wireless Headphones Stereo)", "wireless headphones"),
        AudioDeviceItem("b", "Portable Speaker", "Portable Speaker", False, False, True, "bluetooth", "Speakers (Portable Speaker)", "portable speaker"),
    ]
    audio.list_audio_devices.return_value = devices
    inputs = [
        AudioDeviceItem("in1", "USB Condenser Mic", "USB Condenser Mic", True, True, False, "input"),
        AudioDeviceItem("in2", "Webcam Mic", "Webcam Mic", True, False, False, "input"),
    ]
    audio.list_input_devices.return_value = inputs

    startup = Mock()
    startup.is_startup_enabled.return_value = True
    startup.is_boot_light_enabled.return_value = True

    perf = Mock()
    snap = sample_performance_snapshot()
    perf.snapshot.return_value = snap
    perf.run_sync_task.return_value = True

    window = DeskbarWindow(
        config,
        engine,
        audio,
        display,
        Mock(),
        Mock(),
        network_mgr=Mock(),
        startup_mgr=startup,
        perf_mgr=perf,
        preview=True,
    )
    window._status_result(((42, False), devices, dark, BloatwareStats(0, 0, 0, 0, 51, 16.0, 31), False, audio.list_app_sessions.return_value, inputs, monitors), False)
    window.lighting_status.setText(window._hardware_text())
    window._sync_lighting()
    window._sync_startup(True, True)
    window._perf_result(snap, False)
    window._network_result(
        (
            [
                Adapter(1, "Wi-Fi", "Wi-Fi", True, "866 Mbps"),
                Adapter(2, "Ethernet", "Ethernet", True, "1 Gbps", True),
            ],
            {1: ("0 Kbps", "0 Kbps"), 2: ("24.6 Mbps", "1.2 Mbps")},
        ),
        False,
    )
    return window


if __name__ == "__main__":
    app = QApplication([])
    for font in ("segoeui.ttf", "seguisb.ttf", "segoeuib.ttf"):
        QFontDatabase.addApplicationFont(f"C:/Windows/Fonts/{font}")
    output = Path("artifacts/previews")
    output.mkdir(parents=True, exist_ok=True)

    samples = (4.2, 5.0, 4.6, 6.8, 8.1, 7.4, 6.2, 9.4, 11.2, 14.1, 12.6, 15.0, 18.7, 22.0, 23.9, 24.6)
    cpu_samples = (12, 15, 14, 19, 24, 21, 16, 15, 22, 27, 20, 17, 16, 19, 18)
    gpu_samples = (28, 30, 35, 34, 41, 46, 39, 36, 38, 44, 48, 43, 40, 41, 42)
    for dark, label_name in ((True, "dark"), (False, "light")):
        window = make_window(app, dark=dark)
        window.traffic_chart.clear()
        for value in samples:
            window.traffic_chart.append(value)
        window.cpu_sparkline.clear()
        for value in cpu_samples:
            window.cpu_sparkline.append(value)
        window.gpu_sparkline.clear()
        for value in gpu_samples:
            window.gpu_sparkline.append(value)
        window.show()
        window._apply_theme(dark)
        for index, tab in ((0, "controls"), (1, "performance"), (2, "settings")):
            window._open_page(index)
            app.processEvents()
            window.grab().save(str(output / f"{tab}-{label_name}.png"))
        window._open_page(1)
        window._set_perf_subview("cooling")
        app.processEvents()
        window.grab().save(str(output / f"cooling-{label_name}.png"))
        window._open_page(0)
        window._set_app_mixer_open(True)
        app.processEvents()
        window.grab().save(str(output / f"app-mixer-{label_name}.png"))
        window._set_controls_subview("displays")
        app.processEvents()
        window.grab().save(str(output / f"displays-{label_name}.png"))
        window.shutdown()
    print("Rendered 12 Control Center previews (controls/app-mixer/displays/performance/cooling/settings in dark and light modes)")
