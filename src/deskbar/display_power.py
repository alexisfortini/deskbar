from __future__ import annotations

import ctypes
from ctypes import wintypes
import re
import subprocess
import sys
import threading
import time
import warnings
import winreg
from dataclasses import dataclass
from typing import Optional

import comtypes
import psutil

sbc = None


def _brightness_api():
    # WMI imports can fail in restricted Windows sessions. Load inside the
    # guarded worker so unsupported brightness never prevents app startup.
    global sbc
    if sbc is None:
        import screen_brightness_control
        sbc = screen_brightness_control
    return sbc

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001
ES_DISPLAY_REQUIRED = 0x00000002

HWND_BROADCAST = 0xFFFF
WM_SYSCOMMAND = 0x0112
SC_MONITORPOWER = 0xF170
WM_SETTINGCHANGE = 0x001A
SMTO_ABORTIFHUNG = 0x0002


@dataclass(frozen=True)
class MonitorInput:
    code: int
    name: str
    short_name: str


@dataclass
class MonitorInfo:
    id: str
    name: str
    brightness: int
    method: str
    display_index: int
    inputs: tuple[MonitorInput, ...] = ()
    current_input: Optional[int] = None


_VCP_CAPS_CACHE: dict[tuple[int, str], tuple[MonitorInput, ...]] = {}
_USBC_CODES = (0x19, 0x1A, 0x1B, 0x1C)


def _extract_vcp_section(caps_str: str) -> str:
    m = re.search(r"\bvcp\s*\(", caps_str, re.IGNORECASE)
    if not m:
        return caps_str
    depth = 1
    i = m.end()
    n = len(caps_str)
    while i < n and depth > 0:
        ch = caps_str[i]
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return caps_str[m.end() : i]
        i += 1
    return caps_str[m.end() :]


def parse_vcp_inputs(caps_str: str) -> tuple[MonitorInput, ...]:
    """Parse MCCS VCP 0x60 input sources from a monitor's DDC/CI capability string."""
    if not caps_str:
        return ()
    vcp_body = _extract_vcp_section(str(caps_str))
    match = re.search(r"(?:^|[\s(])60\s*\(([^)]+)\)", vcp_body, re.IGNORECASE)
    if not match:
        return ()

    codes: list[int] = []
    seen: set[int] = set()
    for tok in match.group(1).split():
        try:
            code = int(tok, 16)
        except ValueError:
            continue
        if code not in seen:
            seen.add(code)
            codes.append(code)
    if not codes:
        return ()

    has_vga2 = 0x02 in seen
    has_dvi2 = 0x04 in seen
    has_dp2 = 0x10 in seen
    has_hdmi2 = 0x12 in seen
    usbc_list = [c for c in codes if c in _USBC_CODES or (c == 0x13 and not has_hdmi2)]
    multi_usbc = len(usbc_list) > 1
    usbc_idx = 0

    parsed: list[MonitorInput] = []
    for code in codes:
        if code == 0x01:
            lbl = "VGA 1" if has_vga2 else "VGA"
            short = lbl
        elif code == 0x02:
            lbl, short = "VGA 2", "VGA 2"
        elif code == 0x03:
            lbl = "DVI 1" if has_dvi2 else "DVI"
            short = lbl
        elif code == 0x04:
            lbl, short = "DVI 2", "DVI 2"
        elif code == 0x0F:
            lbl = "DisplayPort 1" if has_dp2 else "DisplayPort"
            short = "DP 1" if has_dp2 else "DP"
        elif code == 0x10:
            lbl, short = "DisplayPort 2", "DP 2"
        elif code == 0x11:
            lbl = "HDMI 1" if has_hdmi2 else "HDMI"
            short = lbl
        elif code == 0x12:
            lbl, short = "HDMI 2", "HDMI 2"
        elif code == 0x13 and has_hdmi2:
            lbl, short = "HDMI 3", "HDMI 3"
        elif code in _USBC_CODES or (code == 0x13 and not has_hdmi2):
            usbc_idx += 1
            lbl = f"USB-C {usbc_idx}" if multi_usbc else "USB-C"
            short = lbl
        else:
            lbl = f"Input 0x{code:02X}"
            short = f"In {code:02X}"
        parsed.append(MonitorInput(code=code, name=lbl, short_name=short))
    return tuple(parsed)


class _PHYSICAL_MONITOR(ctypes.Structure):
    _fields_ = [("hPhysicalMonitor", wintypes.HANDLE), ("szPhysicalMonitorDescription", ctypes.c_wchar * 128)]


class _MONITORINFOEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
        ("szDevice", ctypes.c_wchar * 32),
    ]


class _DISPLAY_DEVICEW(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("DeviceName", ctypes.c_wchar * 32),
        ("DeviceString", ctypes.c_wchar * 128),
        ("StateFlags", wintypes.DWORD),
        ("DeviceID", ctypes.c_wchar * 128),
        ("DeviceKey", ctypes.c_wchar * 128),
    ]


def _with_dxva2_monitors(callback) -> None:
    if sys.platform != "win32":
        return
    user32 = ctypes.windll.user32
    dxva2 = ctypes.windll.dxva2
    hmonitors: list[int] = []
    enum_proc_t = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)

    def _collect(hmon, _hdc, _lprect, _lparam):
        hmonitors.append(hmon)
        return True

    user32.EnumDisplayMonitors(None, None, enum_proc_t(_collect), 0)
    phys_index = 0
    for hmon in hmonitors:
        mi = _MONITORINFOEXW()
        mi.cbSize = ctypes.sizeof(mi)
        dev_name = ""
        if user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
            dd = _DISPLAY_DEVICEW()
            dd.cb = ctypes.sizeof(dd)
            if user32.EnumDisplayDevicesW(mi.szDevice, 0, ctypes.byref(dd), 0):
                dev_name = dd.DeviceString.strip()
        cnt = wintypes.DWORD()
        if not dxva2.GetNumberOfPhysicalMonitorsFromHMONITOR(hmon, ctypes.byref(cnt)) or cnt.value <= 0:
            continue
        arr = (_PHYSICAL_MONITOR * cnt.value)()
        if not dxva2.GetPhysicalMonitorsFromHMONITOR(hmon, cnt.value, arr):
            continue
        try:
            for i in range(cnt.value):
                handle = arr[i].hPhysicalMonitor
                desc = arr[i].szPhysicalMonitorDescription.strip()
                handled = callback(dxva2, phys_index, handle, dev_name or desc)
                if handled:
                    phys_index += 1
        finally:
            dxva2.DestroyPhysicalMonitors(cnt.value, arr)


def _configure_dxva2_vcp(dxva2) -> None:
    if getattr(dxva2, "_deskbar_vcp_configured", False):
        return
    dxva2.GetVCPFeatureAndVCPFeatureReply.argtypes = [
        wintypes.HANDLE,
        ctypes.c_ubyte,
        ctypes.POINTER(ctypes.c_int),
        ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(wintypes.DWORD),
    ]
    dxva2.GetVCPFeatureAndVCPFeatureReply.restype = wintypes.BOOL
    dxva2.SetVCPFeature.argtypes = [wintypes.HANDLE, ctypes.c_ubyte, wintypes.DWORD]
    dxva2.SetVCPFeature.restype = wintypes.BOOL
    dxva2.GetCapabilitiesStringLength.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    dxva2.GetCapabilitiesStringLength.restype = wintypes.BOOL
    dxva2.CapabilitiesRequestAndCapabilitiesReply.argtypes = [wintypes.HANDLE, ctypes.c_char_p, wintypes.DWORD]
    dxva2.CapabilitiesRequestAndCapabilitiesReply.restype = wintypes.BOOL
    dxva2._deskbar_vcp_configured = True


def _native_dxva2_read_inputs(
    dxva2,
    phys_index: int,
    handle,
    raw_name: str,
) -> tuple[tuple[MonitorInput, ...], Optional[int]]:
    try:
        _configure_dxva2_vcp(dxva2)
        cache_key = (int(phys_index), raw_name.strip())
        inputs = _VCP_CAPS_CACHE.get(cache_key)
        if inputs is None:
            inputs = ()
            cap_len = wintypes.DWORD()
            if dxva2.GetCapabilitiesStringLength(handle, ctypes.byref(cap_len)) and 0 < cap_len.value <= 16384:
                buf = ctypes.create_string_buffer(cap_len.value)
                if dxva2.CapabilitiesRequestAndCapabilitiesReply(handle, buf, cap_len.value):
                    inputs = parse_vcp_inputs(buf.value.decode("ascii", errors="replace"))
            _VCP_CAPS_CACHE[cache_key] = inputs

        current_input: Optional[int] = None
        if inputs:
            vcp_type = ctypes.c_int()
            cur = wintypes.DWORD()
            mx = wintypes.DWORD()
            if dxva2.GetVCPFeatureAndVCPFeatureReply(handle, 0x60, ctypes.byref(vcp_type), ctypes.byref(cur), ctypes.byref(mx)):
                current_input = int(cur.value & 0xFF)
        return inputs, current_input
    except Exception:
        return (), None


def _native_dxva2_probe() -> list[MonitorInfo]:
    monitors_out: list[MonitorInfo] = []
    name_counts: dict[str, int] = {}

    def _probe_one(dxva2, phys_index: int, handle, raw_name: str) -> bool:
        lo, cur, hi = wintypes.DWORD(), wintypes.DWORD(), wintypes.DWORD()
        if not dxva2.GetMonitorBrightness(handle, ctypes.byref(lo), ctypes.byref(cur), ctypes.byref(hi)):
            return False
        if hi.value <= lo.value:
            return False
        pct = max(0, min(100, int(round((cur.value - lo.value) * 100.0 / (hi.value - lo.value)))))
        inputs, current_input = _native_dxva2_read_inputs(dxva2, phys_index, handle, raw_name)
        base = raw_name.strip() or f"Display {phys_index + 1}"
        count = name_counts.get(base, 0) + 1
        name_counts[base] = count
        display_name = base if count == 1 else f"{base} ({count})"
        monitors_out.append(
            MonitorInfo(
                id=f"dxva2:{phys_index}",
                name=display_name,
                brightness=pct,
                method="dxva2",
                display_index=phys_index,
                inputs=inputs,
                current_input=current_input,
            )
        )
        return True

    try:
        _with_dxva2_monitors(_probe_one)
    except Exception:
        return []
    return monitors_out


def _native_dxva2_set_input(input_code: int, target_index: Optional[int] = None) -> bool:
    code = int(input_code) & 0xFF
    applied = [False]

    def _set_one(dxva2, phys_index: int, handle, _raw_name: str) -> bool:
        lo, cur, hi = wintypes.DWORD(), wintypes.DWORD(), wintypes.DWORD()
        if not dxva2.GetMonitorBrightness(handle, ctypes.byref(lo), ctypes.byref(cur), ctypes.byref(hi)) or hi.value <= lo.value:
            return False
        if target_index is None or phys_index == target_index:
            _configure_dxva2_vcp(dxva2)
            if dxva2.SetVCPFeature(handle, ctypes.c_ubyte(0x60), wintypes.DWORD(code)):
                applied[0] = True
        return True

    try:
        _with_dxva2_monitors(_set_one)
    except Exception:
        return False
    return applied[0]


def _native_dxva2_set(value: int, target_index: Optional[int] = None) -> bool:
    val = max(0, min(100, int(value)))
    applied = [False]

    def _set_one(dxva2, phys_index: int, handle, _raw_name: str) -> bool:
        lo, cur, hi = wintypes.DWORD(), wintypes.DWORD(), wintypes.DWORD()
        if not dxva2.GetMonitorBrightness(handle, ctypes.byref(lo), ctypes.byref(cur), ctypes.byref(hi)) or hi.value <= lo.value:
            return False
        if target_index is None or phys_index == target_index:
            raw_target = lo.value + int(round((hi.value - lo.value) * (val / 100.0)))
            if dxva2.SetMonitorBrightness(handle, wintypes.DWORD(raw_target)):
                applied[0] = True
        return True

    try:
        _with_dxva2_monitors(_set_one)
    except Exception:
        return False
    return applied[0]


class DisplayPowerManager:
    """Controls Display On/Off, DDC/CI Brightness, Sleep Timers, Caffeine Mode, and Windows Dark Mode."""

    def __init__(self) -> None:
        self._target_brightness: Optional[int] = None
        self._brightness_cached: int = 50
        self._brightness_lock = threading.Lock()
        self._worker_running = False
        self._methods: list[str] = []
        self._monitors: list[MonitorInfo] = []
        self._monitor_count: int = 0
        self.caffeine_active = False
        self.brightness_available = False
        self.last_error = ""

        # Probe initial brightness in background
        threading.Thread(target=self._init_brightness, daemon=True).start()

    def _probe_methods(self) -> list[str]:
        if sys.platform == "win32":
            try:
                has_battery = psutil.sensors_battery() is not None
            except Exception:
                has_battery = False
            if not has_battery:
                dxva2_mons = _native_dxva2_probe()
                if dxva2_mons:
                    self._methods = ["dxva2"]
                    self._monitor_count = len(dxva2_mons)
                    self._brightness_cached = max(
                        0,
                        min(100, int(round(sum(m.brightness for m in dxva2_mons) / len(dxva2_mons)))),
                    )
                    with self._brightness_lock:
                        self._monitors = dxva2_mons
                    self.brightness_available = True
                    self.last_error = ""
                    return ["dxva2"]

        api = _brightness_api()
        working: list[str] = []
        readings: list[int] = []
        monitors_out: list[MonitorInfo] = []
        name_counts: dict[str, int] = {}
        total_monitors = 0
        with warnings.catch_warnings():
            warnings.filterwarnings("ignore", category=SyntaxWarning)
            for method in ("vcp", "wmi"):
                try:
                    monitors = api.list_monitors_info(method=method) or []
                    if not monitors:
                        continue
                    vals = api.get_brightness(method=method) or []
                    valid_vals = [int(v) for v in vals if isinstance(v, (int, float))]
                    if valid_vals:
                        working.append(method)
                        readings.extend(valid_vals)
                        avg_val = max(0, min(100, int(round(sum(valid_vals) / len(valid_vals)))))
                        total_monitors += len(monitors)
                        for idx, info in enumerate(monitors):
                            raw_name = ""
                            if isinstance(info, dict):
                                raw_name = str(info.get("name") or info.get("model") or "").strip()
                            if not raw_name or raw_name.lower() == "unknown":
                                raw_name = "Built-in Display" if method == "wmi" else f"Display {len(monitors_out) + 1}"
                            count = name_counts.get(raw_name, 0) + 1
                            name_counts[raw_name] = count
                            display_name = raw_name if count == 1 else f"{raw_name} ({count})"
                            val = valid_vals[idx] if idx < len(valid_vals) else avg_val
                            val = max(0, min(100, int(val)))
                            disp_idx = int(info.get("index", idx)) if isinstance(info, dict) else idx
                            monitors_out.append(
                                MonitorInfo(
                                    id=f"{method}:{disp_idx}",
                                    name=display_name,
                                    brightness=val,
                                    method=method,
                                    display_index=disp_idx,
                                )
                            )
                except Exception:
                    continue
        if working and readings:
            self._methods = working
            self._monitor_count = total_monitors or len(readings)
            self._brightness_cached = max(0, min(100, int(round(sum(readings) / len(readings)))))
            with self._brightness_lock:
                self._monitors = monitors_out
            self.brightness_available = True
            self.last_error = ""
        else:
            self._methods = []
            self._monitor_count = 0
            with self._brightness_lock:
                self._monitors = []
            self.brightness_available = False
        return list(self._methods)

    def _init_brightness(self) -> None:
        comtypes.CoInitialize()
        try:
            methods = self._probe_methods()
            if not methods:
                self.last_error = "Monitor brightness is unavailable (DDC/CI off)"
        except Exception as exc:
            self.last_error = f"Monitor brightness is unavailable: {exc}"
        finally:
            comtypes.CoUninitialize()

    def get_brightness(self) -> int:
        return self._brightness_cached

    def list_monitors(self) -> list[MonitorInfo]:
        with self._brightness_lock:
            return [MonitorInfo(**vars(m)) for m in self._monitors]

    def set_monitor_brightness(self, monitor_id: str, value: int) -> bool:
        comtypes.CoInitialize()
        try:
            val = max(0, min(100, int(value)))
            with self._brightness_lock:
                target = next((m for m in self._monitors if m.id == monitor_id), None)
                if target is None:
                    return False
                mon_method = target.method
                mon_index = target.display_index
                mon_name = target.name
            if mon_method == "dxva2":
                if not _native_dxva2_set(val, target_index=mon_index):
                    raise OSError("Monitor did not accept brightness")
            else:
                api = _brightness_api()
                with warnings.catch_warnings():
                    warnings.filterwarnings("ignore", category=SyntaxWarning)
                    try:
                        api.set_brightness(val, display=mon_index, method=mon_method)
                    except Exception:
                        api.set_brightness(val, display=mon_name, method=mon_method)
            with self._brightness_lock:
                for m in self._monitors:
                    if m.id == monitor_id:
                        m.brightness = val
                if self._monitors:
                    self._brightness_cached = max(
                        0,
                        min(100, int(round(sum(m.brightness for m in self._monitors) / len(self._monitors)))),
                    )
            self.brightness_available = True
            self.last_error = ""
            return True
        except Exception as exc:
            self.last_error = f"Monitor did not accept brightness: {exc}"
            return False
        finally:
            comtypes.CoUninitialize()

    def set_monitor_input(self, monitor_id: str, input_code: int) -> bool:
        comtypes.CoInitialize()
        try:
            code = int(input_code) & 0xFF
            with self._brightness_lock:
                target = next((m for m in self._monitors if m.id == monitor_id), None)
                if target is None and len(self._monitors) == 1:
                    target = self._monitors[0]
                target_idx = target.display_index if target is not None else None
                target_id = target.id if target is not None else monitor_id
            if not _native_dxva2_set_input(code, target_index=target_idx):
                raise OSError("Monitor did not accept input change")
            with self._brightness_lock:
                for m in self._monitors:
                    if m.id == target_id:
                        m.current_input = code
            self.last_error = ""
            return True
        except Exception as exc:
            self.last_error = f"Monitor did not accept input change: {exc}"
            return False
        finally:
            comtypes.CoUninitialize()

    def set_brightness(self, value: int) -> bool:
        comtypes.CoInitialize()
        try:
            value = max(0, min(100, int(value)))
            methods = list(self._methods) or self._probe_methods()
            applied = False
            last_exc: Optional[Exception] = None
            if methods == ["dxva2"]:
                applied = _native_dxva2_set(value)
                if not applied:
                    last_exc = OSError("Monitor did not accept brightness")
            else:
                api = _brightness_api()
                with warnings.catch_warnings():
                    warnings.filterwarnings("ignore", category=SyntaxWarning)
                    if methods:
                        for method in methods:
                            try:
                                api.set_brightness(value, method=method)
                                applied = True
                            except Exception as exc:
                                last_exc = exc
                    else:
                        api.set_brightness(value)
                        applied = True
            if not applied:
                raise last_exc or OSError("Monitor did not accept brightness")
            self._brightness_cached = value
            with self._brightness_lock:
                for m in self._monitors:
                    m.brightness = value
            self.brightness_available = True
            self.last_error = ""
            return True
        except Exception as exc:
            self.last_error = f"Monitor did not accept brightness: {exc}"
            return False
        finally:
            comtypes.CoUninitialize()

    def set_monitor_input(self, monitor_id: str, input_code: int) -> bool:
        comtypes.CoInitialize()
        try:
            code = int(input_code) & 0xFF
            with self._brightness_lock:
                target = next((m for m in self._monitors if m.id == monitor_id), None)
                if target is None and len(self._monitors) == 1:
                    target = self._monitors[0]
                target_idx = target.display_index if target is not None else None
                target_id = target.id if target is not None else monitor_id
            if not _native_dxva2_set_input(code, target_index=target_idx):
                raise OSError("Monitor did not accept input change")
            with self._brightness_lock:
                for m in self._monitors:
                    if m.id == target_id:
                        m.current_input = code
            self.last_error = ""
            return True
        except Exception as exc:
            self.last_error = f"Monitor did not accept input change: {exc}"
            return False
        finally:
            comtypes.CoUninitialize()

    def set_brightness_async(self, value: int) -> None:
        val = max(0, min(100, int(value)))
        with self._brightness_lock:
            self._target_brightness = val
            if not self._worker_running:
                self._worker_running = True
                threading.Thread(target=self._brightness_worker, daemon=True).start()

    def _brightness_worker(self) -> None:
        while True:
            with self._brightness_lock:
                target = self._target_brightness
                self._target_brightness = None
                if target is None:
                    self._worker_running = False
                    return
            self.set_brightness(target)
            time.sleep(0.05)

    def turn_off_displays(self) -> bool:
        """Turns off all displays after a 650ms grace period so mouse release doesn't wake them."""

        time.sleep(0.65)
        send = ctypes.windll.user32.SendMessageTimeoutW
        send.argtypes = [wintypes.HWND, wintypes.UINT, ctypes.c_size_t, ctypes.c_ssize_t, wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t)]
        send.restype = ctypes.c_ssize_t
        result = ctypes.c_size_t()
        return bool(send(HWND_BROADCAST, WM_SYSCOMMAND, SC_MONITORPOWER, 2, SMTO_ABORTIFHUNG, 1000, ctypes.byref(result)))

    def sleep_pc(self) -> bool:
        """Puts the PC into sleep state."""

        time.sleep(0.4)
        return bool(ctypes.windll.powrprof.SetSuspendState(0, 0, 0))

    def set_caffeine(self, enabled: bool) -> bool:
        """Prevents Windows from sleeping or turning off the display while active."""
        flags = ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED if enabled else ES_CONTINUOUS
        set_state = ctypes.windll.kernel32.SetThreadExecutionState
        set_state.argtypes = [wintypes.DWORD]
        set_state.restype = wintypes.DWORD
        success = bool(set_state(flags))
        if success:
            self.caffeine_active = enabled
        return success

    def set_sleep_timeout_minutes(self, minutes: int) -> bool:
        """Sets AC display and system sleep timeouts via powercfg (0 = Never)."""
        disp_min = 0 if minutes <= 0 else max(5, minutes // 2)
        sys_min = max(0, minutes)

        try:
            for setting, value in (("monitor-timeout-ac", disp_min), ("standby-timeout-ac", sys_min)):
                subprocess.run(["powercfg", "/change", setting, str(value)], creationflags=subprocess.CREATE_NO_WINDOW, check=True, capture_output=True, timeout=10)
            return True
        except (OSError, subprocess.SubprocessError) as exc:
            self.last_error = f"Windows did not apply all power settings: {exc}"
            return False

    def is_dark_mode(self) -> bool:
        try:
            key_path = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_READ) as key:
                val, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
                return int(val) == 0
        except Exception:
            return True

    def set_dark_mode(self, dark: bool) -> bool:
        try:
            light_val = 0 if dark else 1
            key_path = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_SET_VALUE) as key:
                winreg.SetValueEx(key, "AppsUseLightTheme", 0, winreg.REG_DWORD, light_val)
                winreg.SetValueEx(key, "SystemUsesLightTheme", 0, winreg.REG_DWORD, light_val)

            result = ctypes.c_size_t()
            send = ctypes.windll.user32.SendMessageTimeoutW
            send.argtypes = [wintypes.HWND, wintypes.UINT, ctypes.c_size_t, ctypes.c_ssize_t, wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t)]
            send.restype = ctypes.c_ssize_t
            theme_name = ctypes.create_unicode_buffer("ImmersiveColorSet")
            send(
                HWND_BROADCAST,
                WM_SETTINGCHANGE,
                0,
                ctypes.cast(theme_name, ctypes.c_void_p).value,
                SMTO_ABORTIFHUNG,
                1000,
                ctypes.byref(result),
            )
            return True
        except Exception:
            return False
