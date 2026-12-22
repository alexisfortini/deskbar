"""Generic CPU, GPU, memory, storage, and sync status reader."""
from __future__ import annotations

import ctypes
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import json
import os
import pathlib
import re
import subprocess
import sys
import threading
import time
from typing import List, Optional

if sys.platform == "win32":
    from ctypes import wintypes
    import winreg
    import comtypes
    import comtypes.client
    from comtypes import COMMETHOD, GUID, IUnknown
else:
    wintypes = None  # type: ignore[assignment]
    winreg = None  # type: ignore[assignment]
    comtypes = None  # type: ignore[assignment]
import psutil

from .cooling import (
    CoolingReader,
    CoolingSnapshot,
    read_power_mode,
    set_power_mode as _set_system_power_mode,
)
from .network import powershell

_CLOUD_MOUNT_LABELS = {"google drive", "onedrive", "icloud drive", "dropbox"}
_CLOUD_PROCESSES = {
    "onedrive.exe": "OneDrive",
    "onedrive": "OneDrive",
    "googledrivefs.exe": "Google Drive",
    "google drive": "Google Drive",
    "iclouddrive.exe": "iCloud Drive",
    "bird": "iCloud Drive",
    "dropbox.exe": "Dropbox",
    "dropbox": "Dropbox",
    "syncthing.exe": "Syncthing",
    "syncthing": "Syncthing",
}
_SYNC_TASK_RE = re.compile(r"(sync|backup|mirror|freefilesync|robocopy|rclone|restic|borg)", re.IGNORECASE)
_SYNC_EXCLUDE_RE = re.compile(r"^(onedrive|nvdriver|deskbar|desktopcontrolcenter)", re.IGNORECASE)
_SYNC_PROC_NAMES = {
    "freefilesync.exe",
    "freefilesync_x64.exe",
    "freefilesync_win32.exe",
    "robocopy.exe",
    "rclone.exe",
    "restic.exe",
    "borg.exe",
    "powershell.exe",
    "pwsh.exe",
    "wscript.exe",
    "cscript.exe",
    "cmd.exe",
    "python.exe",
    "pythonw.exe",
}
_SYNC_SCRIPT_RE = re.compile(
    r"[\w.\-]+\.(?:ffs_batch|ffs_gui|ps1|bat|cmd|py|toml|conf|yaml)",
    re.IGNORECASE,
)
_SYNC_WRAPPER_NAMES = {"run-hidden.vbs", "powershell.exe", "pwsh.exe", "cmd.exe", "wscript.exe", "cscript.exe"}


def _running_sync_cmdlines() -> tuple[str, ...]:
    cmdlines: list[str] = []
    try:
        for proc in psutil.process_iter(["name", "cmdline"]):
            name = (proc.info.get("name") or "").lower()
            cmdline = " ".join(proc.info.get("cmdline") or ()).strip().lower()
            if not cmdline:
                continue
            if name in _SYNC_PROC_NAMES or _SYNC_TASK_RE.search(cmdline):
                cmdlines.append(cmdline)
    except Exception:
        pass
    return tuple(cmdlines)


def _task_process_running(
    task_name: str,
    actions_str: str,
    running_cmdlines: tuple[str, ...],
) -> bool:
    if not running_cmdlines:
        return False
    markers = [
        m.lower()
        for m in _SYNC_SCRIPT_RE.findall(actions_str or "")
        if m.lower() not in _SYNC_WRAPPER_NAMES
    ]
    tool = _detect_sync_tool(actions_str)
    path_markers = [
        p.lower().strip('"').strip("'")
        for p in re.findall(r'[A-Za-z]:\\[^\s"]+', actions_str or "")
        if not any(p.lower().endswith(w) for w in _SYNC_WRAPPER_NAMES)
    ]
    required = markers or path_markers
    if not required and tool in {"freefilesync", "robocopy", "rclone", "restic", "borg"}:
        required = [tool]
    if not required:
        return False
    for cmdline in running_cmdlines:
        lowered = cmdline.lower()
        if any(marker in lowered for marker in required):
            return True
    return False


@dataclass
class GpuStats:
    name: str
    utilization_pct: int
    vram_used_gb: float
    vram_total_gb: float
    temp_c: Optional[int] = None
    fan_pct: Optional[int] = None
    fan_rpms: tuple[int, ...] = ()
    fan_source: str = "NVML"


@dataclass(frozen=True)
class BatteryStats:
    percent: int
    plugged: bool
    secs_left: Optional[int] = None


@dataclass
class DriveStats:
    letter: str
    label: str
    used_gb: float
    total_gb: float
    free_gb: float
    percent: int
    mountpoint: str = ""


@dataclass
class SyncTaskInfo:
    name: str
    display_name: str
    last_run: str
    last_ok: Optional[bool]
    result_code: Optional[int] = None
    last_run_at: Optional[datetime] = None
    is_running: bool = False
    status_kind: str = ""
    result_note: str = ""


_SCRIPT_TOOL_CACHE: dict[str, str] = {}
_SCRIPT_QUOTED_RE = re.compile(r'"([^"]+\.(?:ps1|bat|cmd))"', re.IGNORECASE)
_SCRIPT_BARE_RE = re.compile(r"(\S+\.(?:ps1|bat|cmd))", re.IGNORECASE)


def _detect_sync_tool(actions_text: str) -> str:
    lower = str(actions_text or "").lower()
    if "robocopy" in lower:
        return "robocopy"
    if "freefilesync" in lower:
        return "freefilesync"
    match = _SCRIPT_QUOTED_RE.search(actions_text or "") or _SCRIPT_BARE_RE.search(actions_text or "")
    if not match:
        return ""
    raw_path = match.group(1).strip()
    if raw_path in _SCRIPT_TOOL_CACHE:
        return _SCRIPT_TOOL_CACHE[raw_path]
    tool = ""
    try:
        path = pathlib.Path(raw_path)
        if path.is_file() and path.stat().st_size <= 65536:
            body = path.read_text(encoding="utf-8", errors="ignore").lower()
            if "robocopy" in body:
                tool = "robocopy"
            elif "freefilesync" in body:
                tool = "freefilesync"
    except OSError:
        tool = ""
    _SCRIPT_TOOL_CACHE[raw_path] = tool
    return tool


def classify_sync_result(
    code: Optional[int],
    tool: str = "",
    *,
    is_running: bool = False,
    has_run: bool = True,
) -> tuple[Optional[bool], str, str]:
    if is_running or code == 267009:
        return None, "running", "Syncing now"
    if not has_run or code is None or code == 267011:
        return None, "never", ""
    if tool == "robocopy":
        if code == 0:
            return True, "ok", "No changes needed"
        if 1 <= code <= 7:
            return True, "ok", "Files synced successfully" if code == 1 else f"Files synced (code {code})"
        return False, "failed", f"Robocopy error (exit code {code})"
    if tool == "freefilesync":
        if code == 0:
            return True, "ok", "Completed cleanly"
        if code == 1:
            return True, "warn", "Synced with warnings (exit code 1)"
        if code == 2:
            return False, "failed", "Completed with errors (exit code 2)"
        if code == 3:
            return False, "failed", "Sync aborted (exit code 3)"
        return False, "failed", f"Exit code {code}"
    if code == 0:
        return True, "ok", "Completed cleanly"
    return False, "failed", f"Exit code {code}"


@dataclass
class PerformanceSnapshot:
    cpu_name: str
    cpu_pct: int
    cpu_cores: int
    cpu_freq_ghz: Optional[float]
    gpu: Optional[GpuStats]
    memory_used_gb: float
    memory_total_gb: float
    memory_pct: int
    drives: List[DriveStats]
    sync_tasks: List[SyncTaskInfo]
    cloud_apps: List[str]
    power_mode: Optional[str] = None
    cooling: CoolingSnapshot = field(default_factory=CoolingSnapshot)
    battery: Optional[BatteryStats] = None


def read_battery_stats() -> Optional[BatteryStats]:
    """Read laptop battery status via psutil; returns None on desktops."""
    try:
        bat = psutil.sensors_battery()
    except Exception:
        return None
    if bat is None or bat.percent is None:
        return None
    secs = getattr(bat, "secsleft", None)
    clean_secs: Optional[int] = None
    if isinstance(secs, (int, float)) and secs > 0 and secs not in (
        getattr(psutil, "POWER_TIME_UNLIMITED", -2),
        getattr(psutil, "POWER_TIME_UNKNOWN", -1),
    ):
        if secs < 7 * 86400:
            clean_secs = int(secs)
    return BatteryStats(
        percent=max(0, min(100, int(round(bat.percent)))),
        plugged=bool(getattr(bat, "power_plugged", False)),
        secs_left=clean_secs,
    )


def format_battery_badge(battery: Optional[BatteryStats]) -> tuple[str, str]:
    """Return (short_label, tooltip) for a laptop battery, or ('', '') if absent."""
    if battery is None:
        return "", ""
    if battery.plugged:
        short = f"⚡ {battery.percent}%"
        tip = f"Plugged in · {battery.percent}%" if battery.percent >= 100 else f"Charging · {battery.percent}%"
        return short, tip
    short = f"{battery.percent}%"
    if battery.secs_left and battery.secs_left >= 60:
        mins = int(battery.secs_left // 60)
        hrs, rem = divmod(mins, 60)
        eta = f"{hrs}h {rem}m" if hrs > 0 else f"{rem}m"
        tip = f"Battery {battery.percent}% · {eta} remaining"
    else:
        tip = f"Battery {battery.percent}%"
    return short, tip


def format_bytes_gb(gb: float) -> str:
    if gb >= 1000.0:
        return f"{gb / 1024.0:.1f} TB"
    if gb >= 100.0:
        return f"{gb:.0f} GB"
    return f"{gb:.1f} GB"


def format_relative_time(dt: Optional[datetime], now: Optional[datetime] = None) -> str:
    if dt is None:
        return "Not run yet"
    if now is None:
        now = datetime.now(dt.tzinfo) if dt.tzinfo is not None else datetime.now()
    elif dt.tzinfo is not None and now.tzinfo is None:
        now = now.replace(tzinfo=dt.tzinfo)
    elif dt.tzinfo is None and now.tzinfo is not None:
        now = now.replace(tzinfo=None)
    seconds = max(0, int((now - dt).total_seconds()))
    if seconds < 60:
        return "Just now"
    if seconds < 3600:
        return f"{seconds // 60}m ago"
    if seconds < 86400:
        return f"{seconds // 3600}h ago"
    if seconds < 172800:
        return "Yesterday"
    days = seconds // 86400
    if days < 7:
        return f"{days}d ago"
    return dt.strftime("%b %d")


def clean_gpu_name(raw: str) -> str:
    text = str(raw or "").strip()
    for prefix in ("NVIDIA GeForce ", "NVIDIA ", "AMD Radeon(TM) ", "AMD Radeon ", "Intel(R) "):
        if text.startswith(prefix):
            if prefix.startswith("AMD "):
                text = "Radeon " + text[len(prefix):]
            elif prefix.startswith("Intel"):
                text = "Intel " + text[len(prefix):]
            else:
                text = text[len(prefix):]
            break
    return re.sub(r"\s+", " ", text).strip() or "GPU"


def friendly_task_name(name: str) -> str:
    cleaned = re.sub(r"[_-]+", " ", str(name or "")).strip()
    return cleaned or "Sync task"


if sys.platform == "win32":
    class _NvmlUtilization(ctypes.Structure):
        _fields_ = [("gpu", ctypes.c_uint), ("memory", ctypes.c_uint)]


    class _NvmlMemory(ctypes.Structure):
        _fields_ = [("total", ctypes.c_ulonglong), ("free", ctypes.c_ulonglong), ("used", ctypes.c_ulonglong)]


    class _NvmlFanSpeedInfo(ctypes.Structure):
        _fields_ = [("version", ctypes.c_uint), ("fan", ctypes.c_uint), ("speed", ctypes.c_uint)]


    class _AdlTemperature(ctypes.Structure):
        _fields_ = [("iSize", ctypes.c_int), ("iTemperature", ctypes.c_int)]


    class _AdlFanSpeedValue(ctypes.Structure):
        _fields_ = [
            ("iSize", ctypes.c_int),
            ("iSpeedType", ctypes.c_int),
            ("iFanSpeed", ctypes.c_int),
            ("iFlags", ctypes.c_int),
        ]


    class _AdlSingleSensorData(ctypes.Structure):
        _fields_ = [("supported", ctypes.c_int), ("value", ctypes.c_int)]


    class _AdlPMLogDataOutput(ctypes.Structure):
        _fields_ = [("size", ctypes.c_int), ("sensors", _AdlSingleSensorData * 256)]


    class _CtlInitArgs(ctypes.Structure):
        _fields_ = [
            ("Size", ctypes.c_uint32),
            ("Version", ctypes.c_uint8),
            ("AppVersion", ctypes.c_uint32),
            ("flags", ctypes.c_uint32),
            ("SupportedVersion", ctypes.c_uint32),
            ("ApplicationUID", ctypes.c_ubyte * 16),
        ]


    _ADL_PMLOG_TEMPERATURE_EDGE = 8
    _ADL_PMLOG_FAN_RPM = 14
    _ADL_PMLOG_FAN_PERCENTAGE = 15
    _GPU_VENDOR_AMD = 0x1002
    _GPU_VENDOR_INTEL = 0x8086


    class _DxgiLuid(ctypes.Structure):
        _fields_ = [("LowPart", wintypes.DWORD), ("HighPart", wintypes.LONG)]


    class _DxgiAdapterDesc1(ctypes.Structure):
        _fields_ = [
            ("Description", ctypes.c_wchar * 128),
            ("VendorId", ctypes.c_uint),
            ("DeviceId", ctypes.c_uint),
            ("SubSysId", ctypes.c_uint),
            ("Revision", ctypes.c_uint),
            ("DedicatedVideoMemory", ctypes.c_size_t),
            ("DedicatedSystemMemory", ctypes.c_size_t),
            ("SharedSystemMemory", ctypes.c_size_t),
            ("AdapterLuid", _DxgiLuid),
            ("Flags", ctypes.c_uint),
        ]


    class _IDXGIAdapter1(IUnknown):
        _iid_ = GUID("{29038f61-3839-4626-91fd-086879011a05}")
        _methods_ = [
            COMMETHOD([], ctypes.HRESULT, "SetPrivateData"),
            COMMETHOD([], ctypes.HRESULT, "SetPrivateDataInterface"),
            COMMETHOD([], ctypes.HRESULT, "GetPrivateData"),
            COMMETHOD([], ctypes.HRESULT, "GetParent"),
            COMMETHOD([], ctypes.HRESULT, "EnumOutputs"),
            COMMETHOD([], ctypes.HRESULT, "GetDesc"),
            COMMETHOD([], ctypes.HRESULT, "CheckInterfaceSupport"),
            COMMETHOD([], ctypes.HRESULT, "GetDesc1", (["out"], ctypes.POINTER(_DxgiAdapterDesc1), "pDesc")),
        ]


    class _IDXGIFactory1(IUnknown):
        _iid_ = GUID("{770aae78-f26f-4dba-a829-253c83d1b387}")
        _methods_ = [
            COMMETHOD([], ctypes.HRESULT, "SetPrivateData"),
            COMMETHOD([], ctypes.HRESULT, "SetPrivateDataInterface"),
            COMMETHOD([], ctypes.HRESULT, "GetPrivateData"),
            COMMETHOD([], ctypes.HRESULT, "GetParent"),
            COMMETHOD([], ctypes.HRESULT, "EnumAdapters"),
            COMMETHOD([], ctypes.HRESULT, "MakeWindowAssociation"),
            COMMETHOD([], ctypes.HRESULT, "GetWindowAssociation"),
            COMMETHOD([], ctypes.HRESULT, "CreateSwapChain"),
            COMMETHOD([], ctypes.HRESULT, "CreateSoftwareAdapter"),
            COMMETHOD([], ctypes.HRESULT, "EnumAdapters1", (["in"], ctypes.c_uint, "Adapter"), (["out"], ctypes.POINTER(ctypes.POINTER(_IDXGIAdapter1)), "ppAdapter")),
        ]


    class _PdhFmtCounterValue(ctypes.Structure):
        _fields_ = [("CStatus", wintypes.DWORD), ("doubleValue", ctypes.c_double)]


    class _PdhFmtCounterItemW(ctypes.Structure):
        _fields_ = [("szName", ctypes.c_wchar_p), ("FmtValue", _PdhFmtCounterValue)]


def _read_cpu_name() -> str:
    if sys.platform == "darwin":
        try:
            res = subprocess.run(
                ["sysctl", "-n", "machdep.cpu.brand_string"],
                capture_output=True,
                text=True,
                timeout=2,
            )
            name = res.stdout.strip()
            if name:
                return re.sub(r"\s+", " ", name)
        except Exception:
            pass
        return "Apple Silicon"
    if sys.platform != "win32":
        return "CPU"
    try:
        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"HARDWARE\DESCRIPTION\System\CentralProcessor\0",
        ) as key:
            raw, _ = winreg.QueryValueEx(key, "ProcessorNameString")
        text = re.sub(r"\s+", " ", str(raw)).strip()
        for suffix in ("12-Core Processor", "16-Core Processor", "8-Core Processor", "6-Core Processor", "Processor"):
            text = text.replace(suffix, "").strip()
        return text or "CPU"
    except OSError:
        return "CPU"


def _volume_label(mountpoint: str) -> str:
    if sys.platform != "win32":
        return ""
    try:
        buf = ctypes.create_unicode_buffer(261)
        fs = ctypes.create_unicode_buffer(261)
        ok = ctypes.windll.kernel32.GetVolumeInformationW(
            mountpoint, buf, 261, None, None, None, fs, 261
        )
        return buf.value.strip() if ok else ""
    except Exception:
        return ""


def parse_macos_gpu_ioreg(raw: str, total_mem_bytes: int) -> Optional[GpuStats]:
    """Parse `ioreg -r -d 1 -w 0 -c IOAccelerator` output into Apple Silicon GpuStats."""
    text = str(raw or "")
    if not text:
        return None
    stats_m = re.search(r'"PerformanceStatistics"\s*=\s*\{([^}]+)\}', text)
    if not stats_m:
        return None
    body = stats_m.group(1)
    util_m = re.search(r'"Device Utilization %"\s*=\s*(\d+)', body)
    if not util_m:
        util_m = re.search(r'"Renderer Utilization %"\s*=\s*(\d+)', body)
    util_pct = max(0, min(100, int(util_m.group(1)))) if util_m else 0
    mem_m = re.search(r'"In use system memory"\s*=\s*(\d+)', body)
    if not mem_m or int(mem_m.group(1)) == 0:
        mem_m = re.search(r'"Alloc system memory"\s*=\s*(\d+)', body)
    used_bytes = int(mem_m.group(1)) if mem_m else 0
    model_m = re.search(r'"model"\s*=\s*"([^"]+)"', text)
    raw_model = model_m.group(1).strip() if model_m else "Apple Silicon GPU"
    return GpuStats(
        name=clean_gpu_name(raw_model),
        utilization_pct=util_pct,
        vram_used_gb=max(0.0, used_bytes / (1024.0**3)),
        vram_total_gb=max(0.0, float(total_mem_bytes) / (1024.0**3)),
        temp_c=None,
    )


def _filter_macos_partitions(partitions) -> list[tuple[str, str, str]]:
    """Filter psutil partitions on macOS into (letter, label, mountpoint) tuples."""
    selected: list[tuple[str, str, str]] = []
    seen_mounts: set[str] = set()
    for part in partitions:
        opts = (part.opts or "").lower()
        opt_set = {o.strip() for o in opts.split(",") if o.strip()}
        mp = str(getattr(part, "mountpoint", "") or "")
        if not mp or "cdrom" in opt_set:
            continue
        if mp.startswith(("/System/Volumes/", "/dev", "/private/")):
            continue
        if mp == "/":
            letter, label = "/", "Macintosh HD"
        elif mp.startswith("/Volumes/"):
            # Skip mounted read-only .dmg installer images and hidden system volumes.
            if "ro" in opt_set or "dontbrowse" in opt_set or "nobrowse" in opt_set:
                continue
            vol_name = mp[len("/Volumes/"):].strip("/")
            if not vol_name or vol_name.lower() in _CLOUD_MOUNT_LABELS:
                continue
            letter, label = vol_name, vol_name
        else:
            continue
        if mp in seen_mounts:
            continue
        seen_mounts.add(mp)
        selected.append((letter, label, mp))
    return selected


class PerformanceMonitor:
    """Collects CPU, GPU, memory, storage, and sync status without hardcoding a specific PC."""

    def __init__(self, aquasuite_export: str = "") -> None:
        self._cpu_name = _read_cpu_name()
        self._cooling = CoolingReader(aquasuite_export=aquasuite_export)
        self._gpu_lock = threading.Lock()
        self._nvml = None
        self._nvml_handle = None
        self._nvml_probed = False
        self._pdh = None
        self._pdh_query = None
        self._pdh_util = None
        self._pdh_mem = None
        self._dxgi_name: str = ""
        self._dxgi_total_gb: float = 0.0
        self._dxgi_luid_prefix: str = ""
        self._dxgi_vendor_id: int = 0
        self._dxgi_probed = False
        self._adl = None
        self._adl_ctx = None
        self._adl_malloc_cb = None
        self._adl_probed = False
        self._igcl = None
        self._igcl_api = None
        self._igcl_probed = False
        self._last_gpu: Optional[GpuStats] = None
        self._sync_tasks: List[SyncTaskInfo] = []
        self._last_sync_scan = -120.0
        try:
            psutil.cpu_percent(interval=None)
        except Exception:
            pass

    def _init_nvml(self) -> bool:
        if self._nvml_probed:
            return self._nvml_handle is not None
        self._nvml_probed = True
        if sys.platform != "win32":
            return False
        try:
            nvml = ctypes.WinDLL("nvml.dll")
            if nvml.nvmlInit_v2() != 0:
                return False
            handle = ctypes.c_void_p()
            if nvml.nvmlDeviceGetHandleByIndex_v2(0, ctypes.byref(handle)) != 0 or not handle:
                nvml.nvmlShutdown()
                return False
            self._nvml = nvml
            self._nvml_handle = handle
            return True
        except OSError:
            return False
        except Exception:
            return False

    def _read_gpu_nvml(self) -> Optional[GpuStats]:
        if not self._init_nvml():
            return None
        try:
            nvml = self._nvml
            handle = self._nvml_handle
            name_buf = ctypes.create_string_buffer(96)
            nvml.nvmlDeviceGetName(handle, name_buf, 96)
            util = _NvmlUtilization()
            if nvml.nvmlDeviceGetUtilizationRates(handle, ctypes.byref(util)) != 0:
                return None
            mem = _NvmlMemory()
            if nvml.nvmlDeviceGetMemoryInfo(handle, ctypes.byref(mem)) != 0 or mem.total == 0:
                return None
            temp = ctypes.c_uint()
            temp_c = int(temp.value) if nvml.nvmlDeviceGetTemperature(handle, 0, ctypes.byref(temp)) == 0 else None
            fan_pct: Optional[int] = None
            try:
                pct_val = ctypes.c_uint()
                if nvml.nvmlDeviceGetFanSpeed(handle, ctypes.byref(pct_val)) == 0:
                    fan_pct = max(0, min(100, int(pct_val.value)))
            except Exception:
                fan_pct = None
            fan_rpms_list: list[int] = []
            try:
                num_fans = ctypes.c_uint()
                if hasattr(nvml, "nvmlDeviceGetNumFans") and hasattr(nvml, "nvmlDeviceGetFanSpeedRPM"):
                    if nvml.nvmlDeviceGetNumFans(handle, ctypes.byref(num_fans)) == 0:
                        for fan_idx in range(min(int(num_fans.value), 8)):
                            info = _NvmlFanSpeedInfo(
                                version=(1 << 24) | ctypes.sizeof(_NvmlFanSpeedInfo),
                                fan=fan_idx,
                                speed=0,
                            )
                            if nvml.nvmlDeviceGetFanSpeedRPM(handle, ctypes.byref(info)) == 0:
                                fan_rpms_list.append(max(0, int(info.speed)))
            except Exception:
                fan_rpms_list = []
            return GpuStats(
                name=clean_gpu_name(name_buf.value.decode("utf-8", errors="replace")),
                utilization_pct=max(0, min(100, int(util.gpu))),
                vram_used_gb=max(0.0, mem.used / (1024.0**3)),
                vram_total_gb=max(0.1, mem.total / (1024.0**3)),
                temp_c=temp_c,
                fan_pct=fan_pct,
                fan_rpms=tuple(fan_rpms_list),
            )
        except Exception:
            return None

    def _init_dxgi_pdh(self) -> bool:
        if self._dxgi_probed:
            return self._pdh_query is not None
        self._dxgi_probed = True
        if sys.platform != "win32":
            return False
        comtypes.CoInitialize()
        try:
            dxgi = ctypes.WinDLL("dxgi")
            factory = ctypes.POINTER(_IDXGIFactory1)()
            if dxgi.CreateDXGIFactory1(ctypes.byref(_IDXGIFactory1._iid_), ctypes.byref(factory)) != 0:
                return False
            best_desc = None
            idx = 0
            while True:
                try:
                    adapter = factory.EnumAdapters1(idx)
                    desc = adapter.GetDesc1()
                    idx += 1
                except Exception:
                    break
                if desc.Flags & 2:  # DXGI_ADAPTER_FLAG_SOFTWARE
                    continue
                if best_desc is None or (desc.DedicatedVideoMemory, desc.SharedSystemMemory) > (
                    best_desc.DedicatedVideoMemory,
                    best_desc.SharedSystemMemory,
                ):
                    best_desc = desc
            if best_desc is None:
                return False
            vram_bytes = best_desc.DedicatedVideoMemory if best_desc.DedicatedVideoMemory >= (256 * 1024**2) else best_desc.SharedSystemMemory
            self._dxgi_name = clean_gpu_name(best_desc.Description)
            self._dxgi_total_gb = max(0.1, vram_bytes / (1024.0**3))
            self._dxgi_vendor_id = int(best_desc.VendorId)
            self._dxgi_luid_prefix = (
                f"luid_0x{best_desc.AdapterLuid.HighPart & 0xFFFFFFFF:08x}"
                f"_0x{best_desc.AdapterLuid.LowPart & 0xFFFFFFFF:08x}"
            )

            pdh = ctypes.WinDLL("pdh")
            query = ctypes.c_void_p()
            if pdh.PdhOpenQueryW(None, 0, ctypes.byref(query)) != 0:
                return False
            c_util = ctypes.c_void_p()
            c_mem = ctypes.c_void_p()
            if pdh.PdhAddEnglishCounterW(query, r"\GPU Engine(*engtype_3D)\Utilization Percentage", 0, ctypes.byref(c_util)) != 0:
                pdh.PdhCloseQuery(query)
                return False
            if pdh.PdhAddEnglishCounterW(query, r"\GPU Adapter Memory(*)\Dedicated Usage", 0, ctypes.byref(c_mem)) != 0:
                pdh.PdhCloseQuery(query)
                return False
            pdh.PdhCollectQueryData(query)
            self._pdh = pdh
            self._pdh_query = query
            self._pdh_util = c_util
            self._pdh_mem = c_mem
            return True
        except Exception:
            return False
        finally:
            comtypes.CoUninitialize()

    def _read_pdh_array(self, counter) -> list[tuple[str, float]]:
        buf_size = wintypes.DWORD(0)
        item_count = wintypes.DWORD(0)
        self._pdh.PdhGetFormattedCounterArrayW(counter, 0x00000200, ctypes.byref(buf_size), ctypes.byref(item_count), None)
        if buf_size.value == 0:
            return []
        buf = ctypes.create_string_buffer(buf_size.value)
        rc = self._pdh.PdhGetFormattedCounterArrayW(counter, 0x00000200, ctypes.byref(buf_size), ctypes.byref(item_count), buf)
        if rc != 0 or item_count.value == 0:
            return []
        arr = ctypes.cast(buf, ctypes.POINTER(_PdhFmtCounterItemW * item_count.value)).contents
        return [(item.szName or "", float(item.FmtValue.doubleValue)) for item in arr if item.FmtValue.CStatus in (0, 1)]

    def _init_amd_adl(self) -> bool:
        if self._adl_probed:
            return self._adl_ctx is not None
        self._adl_probed = True
        if sys.platform != "win32":
            return False
        try:
            adl = ctypes.CDLL("atiadlxx.dll")
            crt = ctypes.CDLL("msvcrt")
            crt.malloc.argtypes = [ctypes.c_size_t]
            crt.malloc.restype = ctypes.c_void_p
            alloc_t = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_int)
            malloc_cb = alloc_t(lambda sz: crt.malloc(max(1, int(sz))))
            adl.ADL2_Main_Control_Create.argtypes = [alloc_t, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p)]
            adl.ADL2_Main_Control_Create.restype = ctypes.c_int
            ctx = ctypes.c_void_p()
            if adl.ADL2_Main_Control_Create(malloc_cb, 1, ctypes.byref(ctx)) != 0 or not ctx:
                return False
            self._adl = adl
            self._adl_ctx = ctx
            self._adl_malloc_cb = malloc_cb
            return True
        except Exception:
            return False

    def _read_amd_adl_sensors(self) -> tuple[Optional[int], Optional[int], tuple[int, ...]]:
        if not self._init_amd_adl():
            return None, None, ()
        adl, ctx = self._adl, self._adl_ctx
        temp_c: Optional[int] = None
        fan_pct: Optional[int] = None
        fan_rpms: list[int] = []
        try:
            if hasattr(adl, "ADL2_New_QueryPMLogData_Get"):
                adl.ADL2_New_QueryPMLogData_Get.argtypes = [
                    ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(_AdlPMLogDataOutput)
                ]
                adl.ADL2_New_QueryPMLogData_Get.restype = ctypes.c_int
                out = _AdlPMLogDataOutput()
                if adl.ADL2_New_QueryPMLogData_Get(ctx, 0, ctypes.byref(out)) == 0:
                    s_t = out.sensors[_ADL_PMLOG_TEMPERATURE_EDGE]
                    if s_t.supported and -20 <= s_t.value <= 130:
                        temp_c = int(s_t.value)
                    s_r = out.sensors[_ADL_PMLOG_FAN_RPM]
                    if s_r.supported and 0 <= s_r.value <= 20000:
                        fan_rpms.append(int(s_r.value))
                    s_p = out.sensors[_ADL_PMLOG_FAN_PERCENTAGE]
                    if s_p.supported and 0 <= s_p.value <= 100:
                        fan_pct = int(s_p.value)
        except Exception:
            pass
        if temp_c is None:
            try:
                if hasattr(adl, "ADL2_Overdrive5_Temperature_Get"):
                    adl.ADL2_Overdrive5_Temperature_Get.argtypes = [
                        ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.POINTER(_AdlTemperature)
                    ]
                    adl.ADL2_Overdrive5_Temperature_Get.restype = ctypes.c_int
                    t_st = _AdlTemperature(iSize=ctypes.sizeof(_AdlTemperature))
                    if adl.ADL2_Overdrive5_Temperature_Get(ctx, 0, 0, ctypes.byref(t_st)) == 0:
                        val = int(round(t_st.iTemperature / 1000.0))
                        if -20 <= val <= 130:
                            temp_c = val
            except Exception:
                pass
        if not fan_rpms and fan_pct is None:
            try:
                if hasattr(adl, "ADL2_Overdrive5_FanSpeed_Get"):
                    adl.ADL2_Overdrive5_FanSpeed_Get.argtypes = [
                        ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.POINTER(_AdlFanSpeedValue)
                    ]
                    adl.ADL2_Overdrive5_FanSpeed_Get.restype = ctypes.c_int
                    rpm_st = _AdlFanSpeedValue(iSize=ctypes.sizeof(_AdlFanSpeedValue), iSpeedType=2)
                    if adl.ADL2_Overdrive5_FanSpeed_Get(ctx, 0, 0, ctypes.byref(rpm_st)) == 0 and 0 <= rpm_st.iFanSpeed <= 20000:
                        fan_rpms.append(int(rpm_st.iFanSpeed))
                    pct_st = _AdlFanSpeedValue(iSize=ctypes.sizeof(_AdlFanSpeedValue), iSpeedType=1)
                    if adl.ADL2_Overdrive5_FanSpeed_Get(ctx, 0, 0, ctypes.byref(pct_st)) == 0 and 0 <= pct_st.iFanSpeed <= 100:
                        fan_pct = int(pct_st.iFanSpeed)
            except Exception:
                pass
        return temp_c, fan_pct, tuple(fan_rpms)

    def _init_intel_igcl(self) -> bool:
        if self._igcl_probed:
            return self._igcl_api is not None
        self._igcl_probed = True
        if sys.platform != "win32":
            return False
        try:
            lib = ctypes.CDLL("ControlLib.dll")
            lib.ctlInit.argtypes = [ctypes.POINTER(_CtlInitArgs), ctypes.POINTER(ctypes.c_void_p)]
            lib.ctlInit.restype = ctypes.c_int
            args = _CtlInitArgs(Size=ctypes.sizeof(_CtlInitArgs), Version=0)
            api = ctypes.c_void_p()
            if lib.ctlInit(ctypes.byref(args), ctypes.byref(api)) != 0 or not api:
                return False
            self._igcl = lib
            self._igcl_api = api
            return True
        except Exception:
            return False

    def _read_intel_igcl_sensors(self) -> tuple[Optional[int], Optional[int], tuple[int, ...]]:
        if not self._init_intel_igcl():
            return None, None, ()
        lib, api = self._igcl, self._igcl_api
        temp_c: Optional[int] = None
        fan_pct: Optional[int] = None
        fan_rpms: list[int] = []
        try:
            count = ctypes.c_uint32(0)
            lib.ctlEnumerateDevices.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p]
            lib.ctlEnumerateDevices.restype = ctypes.c_int
            if lib.ctlEnumerateDevices(api, ctypes.byref(count), None) != 0 or count.value == 0:
                return None, None, ()
            devs = (ctypes.c_void_p * int(count.value))()
            if lib.ctlEnumerateDevices(api, ctypes.byref(count), devs) != 0:
                return None, None, ()
            dev = devs[0]

            t_cnt = ctypes.c_uint32(0)
            lib.ctlEnumTemperatureSensors.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p]
            lib.ctlEnumTemperatureSensors.restype = ctypes.c_int
            if lib.ctlEnumTemperatureSensors(dev, ctypes.byref(t_cnt), None) == 0 and t_cnt.value > 0:
                t_handles = (ctypes.c_void_p * int(t_cnt.value))()
                if lib.ctlEnumTemperatureSensors(dev, ctypes.byref(t_cnt), t_handles) == 0:
                    lib.ctlTemperatureGetState.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_double)]
                    lib.ctlTemperatureGetState.restype = ctypes.c_int
                    val = ctypes.c_double(0.0)
                    for th in t_handles:
                        if lib.ctlTemperatureGetState(th, ctypes.byref(val)) == 0 and -20.0 <= val.value <= 130.0:
                            temp_c = max(temp_c or -20, int(round(val.value)))

            f_cnt = ctypes.c_uint32(0)
            lib.ctlEnumFans.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p]
            lib.ctlEnumFans.restype = ctypes.c_int
            if lib.ctlEnumFans(dev, ctypes.byref(f_cnt), None) == 0 and f_cnt.value > 0:
                f_handles = (ctypes.c_void_p * int(f_cnt.value))()
                if lib.ctlEnumFans(dev, ctypes.byref(f_cnt), f_handles) == 0:
                    lib.ctlFanGetState.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_int32)]
                    lib.ctlFanGetState.restype = ctypes.c_int
                    spd = ctypes.c_int32(-1)
                    for fh in f_handles[:8]:
                        if lib.ctlFanGetState(fh, 0, ctypes.byref(spd)) == 0 and 0 <= spd.value <= 20000:
                            fan_rpms.append(int(spd.value))
                        elif fan_pct is None and lib.ctlFanGetState(fh, 1, ctypes.byref(spd)) == 0 and 0 <= spd.value <= 100:
                            fan_pct = int(spd.value)
        except Exception:
            pass
        return temp_c, fan_pct, tuple(fan_rpms)

    def _read_gpu_dxgi_pdh(self) -> Optional[GpuStats]:
        if not self._init_dxgi_pdh():
            return None
        try:
            self._pdh.PdhCollectQueryData(self._pdh_query)
            prefix = self._dxgi_luid_prefix
            util_sum = sum(v for n, v in self._read_pdh_array(self._pdh_util) if prefix in n.lower())
            mem_bytes = max((v for n, v in self._read_pdh_array(self._pdh_mem) if prefix in n.lower()), default=0.0)
            temp_c: Optional[int] = None
            fan_pct: Optional[int] = None
            fan_rpms: tuple[int, ...] = ()
            fan_source = "DXGI"
            if self._dxgi_vendor_id == _GPU_VENDOR_AMD:
                temp_c, fan_pct, fan_rpms = self._read_amd_adl_sensors()
                if fan_pct is not None or fan_rpms:
                    fan_source = "AMD ADL"
            elif self._dxgi_vendor_id == _GPU_VENDOR_INTEL:
                temp_c, fan_pct, fan_rpms = self._read_intel_igcl_sensors()
                if fan_pct is not None or fan_rpms:
                    fan_source = "Intel IGCL"
            return GpuStats(
                name=self._dxgi_name,
                utilization_pct=max(0, min(100, int(round(util_sum)))),
                vram_used_gb=max(0.0, mem_bytes / (1024.0**3)),
                vram_total_gb=self._dxgi_total_gb,
                temp_c=temp_c,
                fan_pct=fan_pct,
                fan_rpms=fan_rpms,
                fan_source=fan_source,
            )
        except Exception:
            return None

    def _read_gpu(self) -> Optional[GpuStats]:
        if sys.platform == "darwin":
            try:
                res = subprocess.run(
                    ["ioreg", "-r", "-d", "1", "-w", "0", "-c", "IOAccelerator"],
                    capture_output=True,
                    text=True,
                    timeout=2,
                )
                if res.returncode == 0:
                    return parse_macos_gpu_ioreg(res.stdout, psutil.virtual_memory().total)
            except Exception:
                return None
            return None
        if sys.platform != "win32":
            return None
        with self._gpu_lock:
            gpu = self._read_gpu_nvml()
            if gpu is not None:
                return gpu
            return self._read_gpu_dxgi_pdh()

    def close(self) -> None:
        with self._gpu_lock:
            if self._nvml is not None:
                try:
                    self._nvml.nvmlShutdown()
                except Exception:
                    pass
                self._nvml = None
                self._nvml_handle = None
            if self._adl is not None and self._adl_ctx is not None:
                try:
                    self._adl.ADL2_Main_Control_Destroy.argtypes = [ctypes.c_void_p]
                    self._adl.ADL2_Main_Control_Destroy.restype = ctypes.c_int
                    self._adl.ADL2_Main_Control_Destroy(self._adl_ctx)
                except Exception:
                    pass
                self._adl = None
                self._adl_ctx = None
                self._adl_malloc_cb = None
            if self._igcl is not None and self._igcl_api is not None:
                try:
                    self._igcl.ctlClose.argtypes = [ctypes.c_void_p]
                    self._igcl.ctlClose.restype = ctypes.c_int
                    self._igcl.ctlClose(self._igcl_api)
                except Exception:
                    pass
                self._igcl = None
                self._igcl_api = None
            if self._pdh is not None and self._pdh_query is not None:
                try:
                    self._pdh.PdhCloseQuery(self._pdh_query)
                except Exception:
                    pass
                self._pdh_query = None
                self._pdh_util = None
                self._pdh_mem = None

    def _read_drives(self) -> List[DriveStats]:
        drives: List[DriveStats] = []
        if sys.platform == "darwin":
            for letter, label, mp in _filter_macos_partitions(psutil.disk_partitions(all=False)):
                usage_path = "/System/Volumes/Data" if mp == "/" and os.path.exists("/System/Volumes/Data") else mp
                try:
                    usage = psutil.disk_usage(usage_path)
                except OSError:
                    continue
                if usage.total <= 0:
                    continue
                drives.append(
                    DriveStats(
                        letter=letter,
                        label=label,
                        used_gb=usage.used / (1024.0**3),
                        total_gb=usage.total / (1024.0**3),
                        free_gb=usage.free / (1024.0**3),
                        percent=max(0, min(100, int(round(usage.percent)))),
                        mountpoint=mp,
                    )
                )
            return drives
        seen_letters: set[str] = set()
        for part in psutil.disk_partitions(all=False):
            opts = (part.opts or "").lower()
            if "cdrom" in opts:
                continue
            letter = part.device.rstrip("\\/").upper()
            if not letter or letter in seen_letters:
                continue
            label = _volume_label(part.mountpoint)
            if label.lower() in _CLOUD_MOUNT_LABELS:
                continue
            try:
                usage = psutil.disk_usage(part.mountpoint)
            except OSError:
                continue
            if usage.total <= 0:
                continue
            seen_letters.add(letter)
            drives.append(
                DriveStats(
                    letter=letter,
                    label=label or ("System" if letter.startswith("C") else "Drive"),
                    used_gb=usage.used / (1024.0**3),
                    total_gb=usage.total / (1024.0**3),
                    free_gb=usage.free / (1024.0**3),
                    percent=max(0, min(100, int(round(usage.percent)))),
                )
            )
        return drives

    def _read_cloud_apps(self) -> List[str]:
        found: set[str] = set()
        try:
            for proc in psutil.process_iter(["name"]):
                name = (proc.info.get("name") or "").lower()
                if name in _CLOUD_PROCESSES:
                    found.add(_CLOUD_PROCESSES[name])
        except Exception:
            pass
        return sorted(found)

    def _parse_last_run(self, raw_iso: str) -> tuple[str, Optional[datetime]]:
        if not raw_iso:
            return "Never", None
        try:
            dt = datetime.fromisoformat(str(raw_iso).replace("Z", "+00:00"))
            if dt.year < 2000:
                return "Never", None
            text = dt.strftime("%b %d, %#I:%M %p") if os.name == "nt" else dt.strftime("%b %d, %-I:%M %p")
            return text, dt
        except ValueError:
            return "Unknown", None

    def _build_sync_task(
        self,
        name: str,
        actions_str: str,
        last_run: str,
        last_run_at: Optional[datetime],
        code: Optional[int],
        *,
        is_running: bool = False,
    ) -> SyncTaskInfo:
        tool = _detect_sync_tool(actions_str)
        running = bool(is_running or code == 267009)
        last_ok, status_kind, result_note = classify_sync_result(
            code,
            tool,
            is_running=running,
            has_run=(last_run != "Never"),
        )
        return SyncTaskInfo(
            name=name,
            display_name=friendly_task_name(name),
            last_run=last_run,
            last_ok=last_ok,
            result_code=code,
            last_run_at=last_run_at,
            is_running=running,
            status_kind=status_kind,
            result_note=result_note,
        )

    def _read_sync_tasks_com(self) -> List[SyncTaskInfo]:
        running_cmdlines = _running_sync_cmdlines()
        comtypes.CoInitialize()
        try:
            svc = comtypes.client.CreateObject("Schedule.Service", dynamic=True)
            svc.Connect()
            folder = svc.GetFolder("\\")
            com_tasks = folder.GetTasks(0)
            count = int(com_tasks.Count)
            tasks: List[SyncTaskInfo] = []
            for idx in range(1, count + 1):
                task = com_tasks.Item(idx)
                name = str(task.Name or "")
                if not name or _SYNC_EXCLUDE_RE.search(name):
                    continue
                acts: list[str] = []
                try:
                    actions = task.Definition.Actions
                    for j in range(1, int(actions.Count) + 1):
                        act = actions.Item(j)
                        exe = ""
                        args = ""
                        try:
                            exe = str(act.Path or "")
                        except Exception:
                            pass
                        try:
                            args = str(act.Arguments or "")
                        except Exception:
                            pass
                        combined = f"{exe} {args}".strip()
                        if combined:
                            acts.append(combined)
                except Exception:
                    pass
                actions_str = " ".join(acts)
                if not (_SYNC_TASK_RE.search(name) or _SYNC_TASK_RE.search(actions_str)):
                    continue

                dt: Optional[datetime] = None
                try:
                    lrt = task.LastRunTime
                    if isinstance(lrt, datetime):
                        dt = lrt
                    elif isinstance(lrt, (int, float)) and lrt > 0:
                        dt = datetime(1899, 12, 30) + timedelta(days=float(lrt))
                except Exception:
                    dt = None

                if dt is None or dt.year < 2000:
                    last_run, last_run_at = "Never", None
                else:
                    last_run = dt.strftime("%b %d, %#I:%M %p") if os.name == "nt" else dt.strftime("%b %d, %-I:%M %p")
                    last_run_at = dt

                try:
                    raw_code = task.LastTaskResult
                    code = int(raw_code) if raw_code is not None else None
                except Exception:
                    code = None

                try:
                    is_running = (int(task.State) == 4) or _task_process_running(
                        name, actions_str, running_cmdlines
                    )
                except Exception:
                    is_running = _task_process_running(name, actions_str, running_cmdlines)

                tasks.append(
                    self._build_sync_task(
                        name,
                        actions_str,
                        last_run,
                        last_run_at,
                        code,
                        is_running=is_running,
                    )
                )
            return tasks
        finally:
            comtypes.CoUninitialize()

    def _read_sync_tasks_powershell(self) -> List[SyncTaskInfo]:
        running_cmdlines = _running_sync_cmdlines()
        raw = powershell(
            "$ErrorActionPreference = 'SilentlyContinue'; "
            "[Console]::OutputEncoding = [Text.UTF8Encoding]::new(); "
            "$items = @(Get-ScheduledTask -TaskPath '\\' | ForEach-Object { "
            "$acts = ($_.Actions | ForEach-Object { \"$($_.Execute) $($_.Arguments)\" }) -join ' '; "
            "$info = Get-ScheduledTaskInfo -TaskName $_.TaskName -TaskPath $_.TaskPath; "
            "[pscustomobject]@{ name=$_.TaskName; actions=$acts; state=[string]$_.State; "
            "lastRun=if ($info.LastRunTime) { $info.LastRunTime.ToString('o') } else { '' }; "
            "result=if ($null -ne $info.LastTaskResult) { [int]$info.LastTaskResult } else { $null } } }); "
            "$items | ConvertTo-Json -Compress"
        )
        rows = json.loads(raw or "[]")
        if isinstance(rows, dict):
            rows = [rows]
        tasks: List[SyncTaskInfo] = []
        for row in rows:
            name = str(row.get("name") or "")
            actions = str(row.get("actions") or "")
            if not name or _SYNC_EXCLUDE_RE.search(name):
                continue
            if not (_SYNC_TASK_RE.search(name) or _SYNC_TASK_RE.search(actions)):
                continue
            last_run, last_run_at = self._parse_last_run(str(row.get("lastRun") or ""))
            raw_code = row.get("result")
            code = int(raw_code) if raw_code is not None else None
            is_running = (
                str(row.get("state") or "").strip().lower() == "running"
                or _task_process_running(name, actions, running_cmdlines)
            )
            tasks.append(
                self._build_sync_task(
                    name,
                    actions,
                    last_run,
                    last_run_at,
                    code,
                    is_running=is_running,
                )
            )
        return tasks

    def _read_sync_tasks(self, force: bool = False) -> List[SyncTaskInfo]:
        if sys.platform != "win32":
            return []
        now = time.monotonic()
        ttl = 4.0 if any(t.is_running for t in self._sync_tasks) else 60.0
        if not force and (now - self._last_sync_scan) < ttl:
            return list(self._sync_tasks)
        try:
            if sys.platform == "win32":
                try:
                    tasks = self._read_sync_tasks_com()
                except Exception:
                    tasks = self._read_sync_tasks_powershell()
            else:
                tasks = self._read_sync_tasks_powershell()
            self._sync_tasks = tasks
            self._last_sync_scan = now
        except Exception:
            self._last_sync_scan = now
        return list(self._sync_tasks)

    def snapshot(
        self,
        refresh_tasks: bool = False,
        include_sync: bool = True,
        include_gpu: bool = True,
    ) -> PerformanceSnapshot:
        cpu_pct = max(0, min(100, int(round(psutil.cpu_percent(interval=None)))))
        cores = psutil.cpu_count(logical=False) or psutil.cpu_count(logical=True) or 1
        try:
            freq = psutil.cpu_freq()
        except (FileNotFoundError, OSError, NotImplementedError, RuntimeError):
            freq = None
        freq_ghz = round(freq.current / 1000.0, 1) if freq and freq.current else None
        vm = psutil.virtual_memory()
        if include_gpu:
            gpu = self._read_gpu()
            self._last_gpu = gpu
        else:
            gpu = self._last_gpu
        sync_tasks = self._read_sync_tasks(force=refresh_tasks) if include_sync else list(self._sync_tasks)
        mem_used = (vm.total - vm.available) if sys.platform == "darwin" else vm.used
        power_mode = read_power_mode()
        battery = read_battery_stats()
        cooling = self._cooling.read(
            gpu_fan_pct=gpu.fan_pct if gpu is not None else None,
            gpu_fan_rpms=gpu.fan_rpms if gpu is not None else (),
            gpu_fan_source=getattr(gpu, "fan_source", "NVML") if gpu is not None else "NVML",
        )
        return PerformanceSnapshot(
            cpu_name=self._cpu_name,
            cpu_pct=cpu_pct,
            cpu_cores=cores,
            cpu_freq_ghz=freq_ghz,
            gpu=gpu,
            memory_used_gb=mem_used / (1024.0**3),
            memory_total_gb=vm.total / (1024.0**3),
            memory_pct=max(0, min(100, int(round(vm.percent)))),
            drives=self._read_drives(),
            sync_tasks=sync_tasks,
            cloud_apps=self._read_cloud_apps(),
            power_mode=power_mode,
            cooling=cooling,
            battery=battery,
        )

    def set_aquasuite_export(self, value: str) -> None:
        self._cooling.set_aquasuite_export(value)

    def set_power_mode(self, mode: str) -> bool:
        return _set_system_power_mode(mode)

    def run_sync_task(self, task_name: str) -> bool:
        if sys.platform != "win32":
            return False
        if task_name not in {t.name for t in self._sync_tasks}:
            raise ValueError(f"Unknown sync task: {task_name}")
        res = subprocess.run(
            ["schtasks.exe", "/Run", "/TN", task_name],
            capture_output=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            timeout=15,
        )
        if res.returncode != 0:
            err = res.stderr.decode("utf-8", errors="replace").strip()
            raise OSError(err or f"Could not start {task_name}")
        self._read_sync_tasks(force=True)
        return True
