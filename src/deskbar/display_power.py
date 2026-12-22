from __future__ import annotations

import ctypes
import json
import re
import shutil
import subprocess
import sys
import threading
import time
import warnings
from dataclasses import dataclass
from typing import Optional

if sys.platform == "win32":
    from ctypes import wintypes
    import winreg
    import comtypes
else:
    wintypes = None  # type: ignore[assignment]
    winreg = None  # type: ignore[assignment]
    comtypes = None  # type: ignore[assignment]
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


@dataclass(frozen=True)
class DisplayScaleInfo:
    id: str
    gdi_device: str
    name: str
    adapter_low: int
    adapter_high: int
    source_id: int
    scale_percent: int
    recommended_scale: int
    supported_scales: tuple[int, ...]
    is_primary: bool = False


@dataclass
class MonitorInfo:
    id: str
    name: str
    brightness: int
    method: str
    display_index: int
    inputs: tuple[MonitorInput, ...] = ()
    current_input: Optional[int] = None
    scale_percent: Optional[int] = None
    supported_scales: tuple[int, ...] = ()
    recommended_scale: Optional[int] = None
    gdi_device: str = ""
    scale_id: str = ""
    is_primary: bool = False
    brightness_supported: bool = True
    refresh_hz: Optional[int] = None
    supported_refresh_rates: tuple[int, ...] = ()


def normalize_refresh_rates(rates, current_hz: Optional[int] = None) -> tuple[int, ...]:
    """Filter unique display refresh rates (>=24 Hz) and drop NTSC hz-1 duplicates."""
    raw = {int(r) for r in rates if r is not None and int(r) >= 24}
    if not raw:
        return ()
    cur = int(current_hz) if current_hz is not None else None
    cleaned = [
        hz for hz in sorted(raw)
        if not ((hz + 1) in raw and hz != cur)
    ]
    return tuple(cleaned)


if sys.platform == "win32":
    _ENUM_CURRENT_SETTINGS = 0xFFFFFFFF
    _DM_DISPLAYFREQUENCY = 0x00400000
    _CDS_UPDATEREGISTRY = 0x00000001

    class _DevModeW(ctypes.Structure):
        _fields_ = [
            ("dmDeviceName", wintypes.WCHAR * 32),
            ("dmSpecVersion", wintypes.WORD),
            ("dmDriverVersion", wintypes.WORD),
            ("dmSize", wintypes.WORD),
            ("dmDriverExtra", wintypes.WORD),
            ("dmFields", wintypes.DWORD),
            ("dmPositionX", wintypes.LONG),
            ("dmPositionY", wintypes.LONG),
            ("dmDisplayOrientation", wintypes.DWORD),
            ("dmDisplayFixedOutput", wintypes.DWORD),
            ("dmColor", ctypes.c_short),
            ("dmDuplex", ctypes.c_short),
            ("dmYResolution", ctypes.c_short),
            ("dmTTOption", ctypes.c_short),
            ("dmCollate", ctypes.c_short),
            ("dmFormName", wintypes.WCHAR * 32),
            ("dmLogPixels", wintypes.WORD),
            ("dmBitsPerPel", wintypes.DWORD),
            ("dmPelsWidth", wintypes.DWORD),
            ("dmPelsHeight", wintypes.DWORD),
            ("dmDisplayFlags", wintypes.DWORD),
            ("dmDisplayFrequency", wintypes.DWORD),
            ("dmICMMethod", wintypes.DWORD),
            ("dmICMIntent", wintypes.DWORD),
            ("dmMediaType", wintypes.DWORD),
            ("dmDitherType", wintypes.DWORD),
            ("dmReserved1", wintypes.DWORD),
            ("dmReserved2", wintypes.DWORD),
            ("dmPanningWidth", wintypes.DWORD),
            ("dmPanningHeight", wintypes.DWORD),
        ]

    def _probe_win32_refresh_rates(gdi_device: str) -> tuple[Optional[int], tuple[int, ...]]:
        if not gdi_device:
            return None, ()
        try:
            u32 = ctypes.WinDLL("user32.dll")
            u32.EnumDisplaySettingsExW.argtypes = [
                wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(_DevModeW), wintypes.DWORD
            ]
            u32.EnumDisplaySettingsExW.restype = wintypes.BOOL
            cur = _DevModeW(dmSize=ctypes.sizeof(_DevModeW))
            if not u32.EnumDisplaySettingsExW(gdi_device, _ENUM_CURRENT_SETTINGS, ctypes.byref(cur), 0):
                return None, ()
            cur_hz = int(cur.dmDisplayFrequency) if cur.dmDisplayFrequency >= 24 else None
            rates: set[int] = set()
            if cur_hz is not None:
                rates.add(cur_hz)
            idx = 0
            while idx < 512:
                m = _DevModeW(dmSize=ctypes.sizeof(_DevModeW))
                if not u32.EnumDisplaySettingsExW(gdi_device, idx, ctypes.byref(m), 0):
                    break
                if (m.dmPelsWidth, m.dmPelsHeight, m.dmBitsPerPel) == (
                    cur.dmPelsWidth, cur.dmPelsHeight, cur.dmBitsPerPel
                ) and m.dmDisplayFrequency >= 24:
                    rates.add(int(m.dmDisplayFrequency))
                idx += 1
            return cur_hz, normalize_refresh_rates(rates, current_hz=cur_hz)
        except Exception:
            return None, ()

    def _set_win32_refresh_rate(gdi_device: str, hz: int) -> bool:
        if not gdi_device or hz < 24:
            return False
        u32 = ctypes.WinDLL("user32.dll")
        u32.EnumDisplaySettingsExW.argtypes = [
            wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(_DevModeW), wintypes.DWORD
        ]
        u32.EnumDisplaySettingsExW.restype = wintypes.BOOL
        u32.ChangeDisplaySettingsExW.argtypes = [
            wintypes.LPCWSTR, ctypes.POINTER(_DevModeW), wintypes.HWND, wintypes.DWORD, ctypes.c_void_p
        ]
        u32.ChangeDisplaySettingsExW.restype = ctypes.c_long
        cur = _DevModeW(dmSize=ctypes.sizeof(_DevModeW))
        if not u32.EnumDisplaySettingsExW(gdi_device, _ENUM_CURRENT_SETTINGS, ctypes.byref(cur), 0):
            return False
        best: Optional[_DevModeW] = None
        idx = 0
        while idx < 512:
            m = _DevModeW(dmSize=ctypes.sizeof(_DevModeW))
            if not u32.EnumDisplaySettingsExW(gdi_device, idx, ctypes.byref(m), 0):
                break
            if (m.dmPelsWidth, m.dmPelsHeight, m.dmBitsPerPel) == (
                cur.dmPelsWidth, cur.dmPelsHeight, cur.dmBitsPerPel
            ):
                freq = int(m.dmDisplayFrequency)
                if freq == hz:
                    best = m
                    break
                if freq == hz - 1 and best is None:
                    best = m
            idx += 1
        target_mode = best if best is not None else cur
        if best is None:
            target_mode.dmDisplayFrequency = int(hz)
        target_mode.dmSize = ctypes.sizeof(_DevModeW)
        target_mode.dmFields |= _DM_DISPLAYFREQUENCY
        rc = int(u32.ChangeDisplaySettingsExW(gdi_device, ctypes.byref(target_mode), None, _CDS_UPDATEREGISTRY, None))
        return rc == 0


def build_macos_refresh_options(
    usable_modes: list[tuple[int, int, int, int, float, int]],
    current_tuple: tuple[int, int, int, int, float, int],
) -> tuple[Optional[int], tuple[int, ...], dict[int, tuple[int, int, int, int, float]]]:
    """Extract supported integer refresh rates for the current macOS logical/pixel resolution."""
    cw, ch, cpw, cph, chz, _ = current_tuple
    cur_hz = int(round(chz)) if chz >= 24.0 else None
    spec_map: dict[int, tuple[int, int, int, int, float]] = {}
    for w, h, pw, ph, hz, _flags in usable_modes:
        if (w, h, pw, ph) != (cw, ch, cpw, cph) or hz < 24.0:
            continue
        r_hz = int(round(hz))
        if r_hz not in spec_map or abs(hz - r_hz) < abs(spec_map[r_hz][4] - r_hz):
            spec_map[r_hz] = (w, h, pw, ph, hz)
    supported = normalize_refresh_rates(spec_map.keys(), current_hz=cur_hz)
    return cur_hz, supported, spec_map


QDC_ONLY_ACTIVE_PATHS = 0x00000002
ERROR_INSUFFICIENT_BUFFER = 122
DISPLAYCONFIG_MODE_INFO_TYPE_SOURCE = 1
DISPLAYCONFIG_DEVICE_INFO_GET_SOURCE_NAME = 1
DISPLAYCONFIG_DEVICE_INFO_GET_TARGET_NAME = 2
DISPLAYCONFIG_DEVICE_INFO_GET_DPI_SCALE = -3
DISPLAYCONFIG_DEVICE_INFO_SET_DPI_SCALE = -4
DISPLAY_SCALE_VALUES: tuple[int, ...] = (100, 125, 150, 175, 200, 225, 250, 300, 350, 400, 450, 500)


def resolve_dpi_scale_range(min_rel: int, cur_rel: int, max_rel: int) -> tuple[int, int, tuple[int, ...]]:
    """Translate Windows CCD relative DPI scale offsets into (current%, recommended%, supported%)."""
    max_table = len(DISPLAY_SCALE_VALUES) - 1
    rec_idx = max(0, min(max_table, -int(min_rel)))
    min_idx = max(0, min(rec_idx, rec_idx + int(min_rel)))
    max_idx = max(min_idx, min(max_table, rec_idx + int(max_rel)))
    cur_idx = max(min_idx, min(max_idx, rec_idx + int(cur_rel)))
    return (
        DISPLAY_SCALE_VALUES[cur_idx],
        DISPLAY_SCALE_VALUES[rec_idx],
        DISPLAY_SCALE_VALUES[min_idx : max_idx + 1],
    )


def compute_dpi_scale_relative(target_percent: int, min_rel: int, max_rel: int) -> int:
    """Compute the signed Windows CCD scaleRel offset for a target percentage."""
    pct = int(target_percent)
    if pct not in DISPLAY_SCALE_VALUES:
        raise ValueError(f"Unsupported display scale: {pct}%")
    _, _, supported = resolve_dpi_scale_range(min_rel, 0, max_rel)
    if pct not in supported:
        raise ValueError(f"Display does not support {pct}% scaling")
    rec_idx = max(0, min(len(DISPLAY_SCALE_VALUES) - 1, -int(min_rel)))
    target_idx = DISPLAY_SCALE_VALUES.index(pct)
    return int(target_idx - rec_idx)


if sys.platform == "win32":
    class _LUID(ctypes.Structure):
        _fields_ = [("LowPart", wintypes.DWORD), ("HighPart", wintypes.LONG)]


    class _POINTL(ctypes.Structure):
        _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


    class _DISPLAYCONFIG_RATIONAL(ctypes.Structure):
        _fields_ = [("Numerator", ctypes.c_uint32), ("Denominator", ctypes.c_uint32)]


    class _DISPLAYCONFIG_PATH_SOURCE_INFO(ctypes.Structure):
        _fields_ = [
            ("adapterId", _LUID),
            ("id", ctypes.c_uint32),
            ("modeInfoIdx", ctypes.c_uint32),
            ("statusFlags", ctypes.c_uint32),
        ]


    class _DISPLAYCONFIG_PATH_TARGET_INFO(ctypes.Structure):
        _fields_ = [
            ("adapterId", _LUID),
            ("id", ctypes.c_uint32),
            ("modeInfoIdx", ctypes.c_uint32),
            ("outputTechnology", ctypes.c_uint32),
            ("rotation", ctypes.c_uint32),
            ("scaling", ctypes.c_uint32),
            ("refreshRate", _DISPLAYCONFIG_RATIONAL),
            ("scanLineOrdering", ctypes.c_uint32),
            ("targetAvailable", wintypes.BOOL),
            ("statusFlags", ctypes.c_uint32),
        ]


    class _DISPLAYCONFIG_PATH_INFO(ctypes.Structure):
        _fields_ = [
            ("sourceInfo", _DISPLAYCONFIG_PATH_SOURCE_INFO),
            ("targetInfo", _DISPLAYCONFIG_PATH_TARGET_INFO),
            ("flags", ctypes.c_uint32),
        ]


    class _DISPLAYCONFIG_SOURCE_MODE(ctypes.Structure):
        _fields_ = [
            ("width", ctypes.c_uint32),
            ("height", ctypes.c_uint32),
            ("pixelFormat", ctypes.c_uint32),
            ("position", _POINTL),
        ]


    class _DISPLAYCONFIG_MODE_INFO_UNION(ctypes.Union):
        _fields_ = [
            ("sourceMode", _DISPLAYCONFIG_SOURCE_MODE),
            ("padding", ctypes.c_byte * 48),
        ]


    class _DISPLAYCONFIG_MODE_INFO(ctypes.Structure):
        _fields_ = [
            ("infoType", ctypes.c_uint32),
            ("id", ctypes.c_uint32),
            ("adapterId", _LUID),
            ("u", _DISPLAYCONFIG_MODE_INFO_UNION),
        ]


    class _DISPLAYCONFIG_DEVICE_INFO_HEADER(ctypes.Structure):
        _fields_ = [
            ("type", ctypes.c_int32),
            ("size", ctypes.c_uint32),
            ("adapterId", _LUID),
            ("id", ctypes.c_uint32),
        ]


    class _DISPLAYCONFIG_SOURCE_DEVICE_NAME(ctypes.Structure):
        _fields_ = [
            ("header", _DISPLAYCONFIG_DEVICE_INFO_HEADER),
            ("viewGdiDeviceName", ctypes.c_wchar * 32),
        ]


    class _DISPLAYCONFIG_TARGET_DEVICE_NAME(ctypes.Structure):
        _fields_ = [
            ("header", _DISPLAYCONFIG_DEVICE_INFO_HEADER),
            ("flags", ctypes.c_uint32),
            ("outputTechnology", ctypes.c_uint32),
            ("edidManufactureId", ctypes.c_uint16),
            ("edidProductCodeId", ctypes.c_uint16),
            ("connectorInstance", ctypes.c_uint32),
            ("monitorFriendlyDeviceName", ctypes.c_wchar * 64),
            ("monitorDevicePath", ctypes.c_wchar * 128),
        ]


    class _DISPLAYCONFIG_GET_DPI_SCALE(ctypes.Structure):
        _fields_ = [
            ("header", _DISPLAYCONFIG_DEVICE_INFO_HEADER),
            ("minScaleRel", ctypes.c_int32),
            ("curScaleRel", ctypes.c_int32),
            ("maxScaleRel", ctypes.c_int32),
        ]


    class _DISPLAYCONFIG_SET_DPI_SCALE(ctypes.Structure):
        _fields_ = [
            ("header", _DISPLAYCONFIG_DEVICE_INFO_HEADER),
            ("scaleRel", ctypes.c_int32),
        ]


def _ccd_user32():
    user32 = ctypes.windll.user32
    if not getattr(user32, "_deskbar_ccd_configured", False):
        user32.GetDisplayConfigBufferSizes.argtypes = [
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_uint32),
            ctypes.POINTER(ctypes.c_uint32),
        ]
        user32.GetDisplayConfigBufferSizes.restype = ctypes.c_long
        user32.QueryDisplayConfig.argtypes = [
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_uint32),
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_uint32),
            ctypes.c_void_p,
            ctypes.c_void_p,
        ]
        user32.QueryDisplayConfig.restype = ctypes.c_long
        user32.DisplayConfigGetDeviceInfo.argtypes = [ctypes.c_void_p]
        user32.DisplayConfigGetDeviceInfo.restype = ctypes.c_long
        user32.DisplayConfigSetDeviceInfo.argtypes = [ctypes.c_void_p]
        user32.DisplayConfigSetDeviceInfo.restype = ctypes.c_long
        user32._deskbar_ccd_configured = True
    return user32


def _native_ccd_probe() -> list[DisplayScaleInfo]:
    """Query active Windows displays and their native DPI scaling options via CCD."""
    if sys.platform != "win32":
        return []
    try:
        user32 = _ccd_user32()
        paths = None
        modes = None
        num_paths = ctypes.c_uint32(0)
        num_modes = ctypes.c_uint32(0)
        for _ in range(3):
            rc = user32.GetDisplayConfigBufferSizes(
                QDC_ONLY_ACTIVE_PATHS,
                ctypes.byref(num_paths),
                ctypes.byref(num_modes),
            )
            if rc != 0 or num_paths.value == 0:
                return []
            paths = (_DISPLAYCONFIG_PATH_INFO * num_paths.value)()
            modes = (_DISPLAYCONFIG_MODE_INFO * max(1, num_modes.value))()
            rc = user32.QueryDisplayConfig(
                QDC_ONLY_ACTIVE_PATHS,
                ctypes.byref(num_paths),
                paths,
                ctypes.byref(num_modes),
                modes,
                None,
            )
            if rc == 0:
                break
            if rc != ERROR_INSUFFICIENT_BUFFER:
                return []
        else:
            return []

        results: list[DisplayScaleInfo] = []
        seen_sources: set[tuple[int, int, int]] = set()
        name_counts: dict[str, int] = {}
        for i in range(num_paths.value):
            p = paths[i]
            src_key = (int(p.sourceInfo.adapterId.LowPart), int(p.sourceInfo.adapterId.HighPart), int(p.sourceInfo.id))
            if src_key in seen_sources:
                continue
            seen_sources.add(src_key)

            dpi = _DISPLAYCONFIG_GET_DPI_SCALE()
            dpi.header.type = DISPLAYCONFIG_DEVICE_INFO_GET_DPI_SCALE
            dpi.header.size = ctypes.sizeof(dpi)
            dpi.header.adapterId = p.sourceInfo.adapterId
            dpi.header.id = p.sourceInfo.id
            if user32.DisplayConfigGetDeviceInfo(ctypes.byref(dpi)) != 0:
                continue
            cur_scale, rec_scale, supported = resolve_dpi_scale_range(
                dpi.minScaleRel, dpi.curScaleRel, dpi.maxScaleRel
            )

            src_name = _DISPLAYCONFIG_SOURCE_DEVICE_NAME()
            src_name.header.type = DISPLAYCONFIG_DEVICE_INFO_GET_SOURCE_NAME
            src_name.header.size = ctypes.sizeof(src_name)
            src_name.header.adapterId = p.sourceInfo.adapterId
            src_name.header.id = p.sourceInfo.id
            gdi_device = ""
            if user32.DisplayConfigGetDeviceInfo(ctypes.byref(src_name)) == 0:
                gdi_device = src_name.viewGdiDeviceName.strip()

            tgt_name = _DISPLAYCONFIG_TARGET_DEVICE_NAME()
            tgt_name.header.type = DISPLAYCONFIG_DEVICE_INFO_GET_TARGET_NAME
            tgt_name.header.size = ctypes.sizeof(tgt_name)
            tgt_name.header.adapterId = p.targetInfo.adapterId
            tgt_name.header.id = p.targetInfo.id
            friendly = ""
            if user32.DisplayConfigGetDeviceInfo(ctypes.byref(tgt_name)) == 0:
                friendly = tgt_name.monitorFriendlyDeviceName.strip()

            is_primary = False
            mode_idx = int(p.sourceInfo.modeInfoIdx)
            if 0 <= mode_idx < num_modes.value:
                m = modes[mode_idx]
                if m.infoType == DISPLAYCONFIG_MODE_INFO_TYPE_SOURCE:
                    is_primary = m.u.sourceMode.position.x == 0 and m.u.sourceMode.position.y == 0

            base_name = friendly or gdi_device.replace("\\\\.\\", "") or f"Display {len(results) + 1}"
            cnt = name_counts.get(base_name, 0) + 1
            name_counts[base_name] = cnt
            display_name = base_name if cnt == 1 else f"{base_name} ({cnt})"

            results.append(
                DisplayScaleInfo(
                    id=f"ccd:{src_key[0]}:{src_key[1]}:{src_key[2]}",
                    gdi_device=gdi_device,
                    name=display_name,
                    adapter_low=src_key[0],
                    adapter_high=src_key[1],
                    source_id=src_key[2],
                    scale_percent=cur_scale,
                    recommended_scale=rec_scale,
                    supported_scales=supported,
                    is_primary=is_primary,
                )
            )
        results.sort(key=lambda d: (0 if d.is_primary else 1, d.gdi_device.lower(), d.source_id))
        return results
    except Exception:
        return []


def _native_ccd_set_scale(adapter_low: int, adapter_high: int, source_id: int, scale_percent: int) -> bool:
    """Apply a native Windows DisplayConfig DPI scale percentage immediately."""
    if sys.platform != "win32":
        return False
    user32 = _ccd_user32()
    luid = _LUID(LowPart=int(adapter_low), HighPart=int(adapter_high))

    dpi = _DISPLAYCONFIG_GET_DPI_SCALE()
    dpi.header.type = DISPLAYCONFIG_DEVICE_INFO_GET_DPI_SCALE
    dpi.header.size = ctypes.sizeof(dpi)
    dpi.header.adapterId = luid
    dpi.header.id = int(source_id)
    rc = user32.DisplayConfigGetDeviceInfo(ctypes.byref(dpi))
    if rc != 0:
        return False

    scale_rel = compute_dpi_scale_relative(scale_percent, dpi.minScaleRel, dpi.maxScaleRel)

    pkt = _DISPLAYCONFIG_SET_DPI_SCALE()
    pkt.header.type = DISPLAYCONFIG_DEVICE_INFO_SET_DPI_SCALE
    pkt.header.size = ctypes.sizeof(pkt)
    pkt.header.adapterId = luid
    pkt.header.id = int(source_id)
    pkt.scaleRel = scale_rel
    return user32.DisplayConfigSetDeviceInfo(ctypes.byref(pkt)) == 0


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


if sys.platform == "win32":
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
        gdi_device = ""
        if user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
            gdi_device = mi.szDevice.strip()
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
                handled = callback(dxva2, phys_index, handle, dev_name or desc, gdi_device)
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

    def _probe_one(dxva2, phys_index: int, handle, raw_name: str, gdi_device: str = "") -> bool:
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
                gdi_device=gdi_device,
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

    def _set_one(dxva2, phys_index: int, handle, _raw_name: str, _gdi_device: str = "") -> bool:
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

    def _set_one(dxva2, phys_index: int, handle, _raw_name: str, _gdi_device: str = "") -> bool:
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


_MAC_CG = None
_MAC_CF = None
_MAC_DS = None
_MAC_DS_TRIED = False
_MAC_DISPLAY_NAMES_CACHE: dict[int, str] = {}
_MAC_DISPLAY_NAMES_AT: float = -60.0
_K_DISPLAY_MODE_DEFAULT_FLAG = 0x02000000


def _mac_cg():
    global _MAC_CG
    if _MAC_CG is not None:
        return _MAC_CG
    cg = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
    cg.CGMainDisplayID.restype = ctypes.c_uint32
    cg.CGGetActiveDisplayList.argtypes = [ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_uint32)]
    cg.CGGetActiveDisplayList.restype = ctypes.c_int32
    cg.CGDisplayIsBuiltin.argtypes = [ctypes.c_uint32]
    cg.CGDisplayIsBuiltin.restype = ctypes.c_bool
    cg.CGDisplayCopyDisplayMode.argtypes = [ctypes.c_uint32]
    cg.CGDisplayCopyDisplayMode.restype = ctypes.c_void_p
    cg.CGDisplayCopyAllDisplayModes.argtypes = [ctypes.c_uint32, ctypes.c_void_p]
    cg.CGDisplayCopyAllDisplayModes.restype = ctypes.c_void_p
    cg.CGDisplaySetDisplayMode.argtypes = [ctypes.c_uint32, ctypes.c_void_p, ctypes.c_void_p]
    cg.CGDisplaySetDisplayMode.restype = ctypes.c_int32
    cg.CGDisplayModeGetWidth.argtypes = [ctypes.c_void_p]
    cg.CGDisplayModeGetWidth.restype = ctypes.c_size_t
    cg.CGDisplayModeGetHeight.argtypes = [ctypes.c_void_p]
    cg.CGDisplayModeGetHeight.restype = ctypes.c_size_t
    cg.CGDisplayModeGetPixelWidth.argtypes = [ctypes.c_void_p]
    cg.CGDisplayModeGetPixelWidth.restype = ctypes.c_size_t
    cg.CGDisplayModeGetPixelHeight.argtypes = [ctypes.c_void_p]
    cg.CGDisplayModeGetPixelHeight.restype = ctypes.c_size_t
    cg.CGDisplayModeGetRefreshRate.argtypes = [ctypes.c_void_p]
    cg.CGDisplayModeGetRefreshRate.restype = ctypes.c_double
    cg.CGDisplayModeGetIOFlags.argtypes = [ctypes.c_void_p]
    cg.CGDisplayModeGetIOFlags.restype = ctypes.c_uint32
    cg.CGDisplayModeIsUsableForDesktopGUI.argtypes = [ctypes.c_void_p]
    cg.CGDisplayModeIsUsableForDesktopGUI.restype = ctypes.c_bool
    _MAC_CG = cg
    return cg


def _mac_cf():
    global _MAC_CF
    if _MAC_CF is not None:
        return _MAC_CF
    cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    cf.CFDictionaryCreate.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.c_long,
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    cf.CFDictionaryCreate.restype = ctypes.c_void_p
    cf.CFArrayGetCount.argtypes = [ctypes.c_void_p]
    cf.CFArrayGetCount.restype = ctypes.c_long
    cf.CFArrayGetValueAtIndex.argtypes = [ctypes.c_void_p, ctypes.c_long]
    cf.CFArrayGetValueAtIndex.restype = ctypes.c_void_p
    cf.CFRelease.argtypes = [ctypes.c_void_p]
    _MAC_CF = cf
    return cf


def _mac_ds():
    global _MAC_DS, _MAC_DS_TRIED
    if _MAC_DS_TRIED:
        return _MAC_DS
    _MAC_DS_TRIED = True
    try:
        ds = ctypes.CDLL("/System/Library/PrivateFrameworks/DisplayServices.framework/DisplayServices")
        ds.DisplayServicesCanChangeBrightness.argtypes = [ctypes.c_uint32]
        ds.DisplayServicesCanChangeBrightness.restype = ctypes.c_bool
        ds.DisplayServicesGetBrightness.argtypes = [ctypes.c_uint32, ctypes.POINTER(ctypes.c_float)]
        ds.DisplayServicesGetBrightness.restype = ctypes.c_int32
        ds.DisplayServicesSetBrightness.argtypes = [ctypes.c_uint32, ctypes.c_float]
        ds.DisplayServicesSetBrightness.restype = ctypes.c_int32
        _MAC_DS = ds
    except Exception:
        _MAC_DS = None
    return _MAC_DS


def _macos_display_names() -> dict[int, str]:
    global _MAC_DISPLAY_NAMES_CACHE, _MAC_DISPLAY_NAMES_AT
    now = time.monotonic()
    if _MAC_DISPLAY_NAMES_CACHE and (now - _MAC_DISPLAY_NAMES_AT) < 30.0:
        return dict(_MAC_DISPLAY_NAMES_CACHE)
    names: dict[int, str] = {}
    try:
        res = subprocess.run(
            ["system_profiler", "SPDisplaysDataType", "-json"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if res.returncode == 0:
            payload = json.loads(res.stdout or "{}")
            for gpu in payload.get("SPDisplaysDataType") or []:
                for drv in gpu.get("spdisplays_ndrvs") or []:
                    raw_id = drv.get("_spdisplays_displayID")
                    raw_name = str(drv.get("_name") or "").strip()
                    if raw_id is None:
                        continue
                    try:
                        cg_id = int(str(raw_id), 0)
                    except ValueError:
                        continue
                    if raw_name.lower() == "color lcd":
                        raw_name = "Built-in Display"
                    names[cg_id] = raw_name or f"Display {cg_id}"
    except Exception:
        pass
    if names:
        _MAC_DISPLAY_NAMES_CACHE = names
        _MAC_DISPLAY_NAMES_AT = now
    return dict(names)


def build_macos_scale_options(
    modes: list[tuple[int, int, int, int, float, int]],
    cur_mode: tuple[int, int, int, int, float, int],
    default_mode: Optional[tuple[int, int, int, int, float, int]] = None,
) -> tuple[Optional[int], Optional[int], tuple[int, ...], dict[int, tuple[int, int, int, int, float]]]:
    """Translate CoreGraphics display modes `(w, h, pw, ph, hz, flags)` into Deskbar scale choices."""
    if not modes or cur_mode[0] <= 0 or cur_mode[1] <= 0:
        return None, None, (), {}
    ref = default_mode if (default_mode and default_mode[0] > 0 and default_mode[1] > 0) else cur_mode
    ref_aspect = ref[0] / float(ref[1])
    native_pw = int(ref[2]) if ref[2] > 0 else max((m[2] for m in modes if m[2] > 0), default=cur_mode[2])
    if native_pw <= 0:
        return None, None, (), {}

    matching = [m for m in modes if m[0] > 0 and m[1] > 0 and abs((m[0] / float(m[1])) - ref_aspect) / ref_aspect <= 0.02]
    if not matching:
        matching = list(modes)
    hidpi = [m for m in matching if m[2] > m[0]]
    pool = hidpi if len(hidpi) >= 2 else matching
    cur_hz = float(cur_mode[4] or 0.0)

    by_logical: dict[tuple[int, int], tuple[int, int, int, int, float, int]] = {}
    for m in pool:
        key = (int(m[0]), int(m[1]))
        prev = by_logical.get(key)
        if prev is None:
            by_logical[key] = m
        else:
            m_def = bool(m[5] & _K_DISPLAY_MODE_DEFAULT_FLAG)
            p_def = bool(prev[5] & _K_DISPLAY_MODE_DEFAULT_FLAG)
            if m_def and not p_def:
                by_logical[key] = m
            elif m_def == p_def:
                if cur_hz > 0:
                    if abs(float(m[4] or 0.0) - cur_hz) < abs(float(prev[4] or 0.0) - cur_hz):
                        by_logical[key] = m
                elif float(m[4] or 0.0) > float(prev[4] or 0.0):
                    by_logical[key] = m

    def _to_pct(width: int) -> int:
        return max(50, min(500, int(round((native_pw * 100.0 / float(width)) / 5.0) * 5)))

    pct_to_spec: dict[int, tuple[int, int, int, int, float]] = {}
    pct_is_def: dict[int, bool] = {}
    for m in by_logical.values():
        pct = _to_pct(int(m[0]))
        is_def = bool(m[5] & _K_DISPLAY_MODE_DEFAULT_FLAG)
        if pct not in pct_to_spec or (is_def and not pct_is_def.get(pct, False)):
            pct_to_spec[pct] = (int(m[0]), int(m[1]), int(m[2]), int(m[3]), float(m[4] or 0.0))
            pct_is_def[pct] = is_def

    supported = tuple(sorted(pct_to_spec.keys()))
    cur_pct = _to_pct(int(cur_mode[0]))
    if cur_pct not in pct_to_spec and supported:
        cur_pct = min(supported, key=lambda p: abs(p - cur_pct))
    rec_pct = next((p for p in supported if pct_is_def.get(p, False)), None)
    if rec_pct is None and default_mode is not None and default_mode[0] > 0:
        cand = _to_pct(int(default_mode[0]))
        if cand in pct_to_spec:
            rec_pct = cand
    if rec_pct is None:
        rec_pct = cur_pct
    return cur_pct, rec_pct, supported, pct_to_spec


def _macos_mode_tuple(cg, mode_ref) -> tuple[int, int, int, int, float, int]:
    return (
        int(cg.CGDisplayModeGetWidth(mode_ref)),
        int(cg.CGDisplayModeGetHeight(mode_ref)),
        int(cg.CGDisplayModeGetPixelWidth(mode_ref)),
        int(cg.CGDisplayModeGetPixelHeight(mode_ref)),
        float(cg.CGDisplayModeGetRefreshRate(mode_ref)),
        int(cg.CGDisplayModeGetIOFlags(mode_ref)),
    )


def _macos_mode_opts(cg, cf):
    k_bool_true = ctypes.c_void_p.in_dll(cf, "kCFBooleanTrue")
    k_dup = ctypes.c_void_p.in_dll(cg, "kCGDisplayShowDuplicateLowResolutionModes")
    k_key_cb = ctypes.addressof(ctypes.c_char.in_dll(cf, "kCFTypeDictionaryKeyCallBacks"))
    k_val_cb = ctypes.addressof(ctypes.c_char.in_dll(cf, "kCFTypeDictionaryValueCallBacks"))
    return cf.CFDictionaryCreate(None, (ctypes.c_void_p * 1)(k_dup), (ctypes.c_void_p * 1)(k_bool_true), 1, k_key_cb, k_val_cb)


def _macos_query_scales(
    cg_id: int,
) -> tuple[Optional[int], Optional[int], tuple[int, ...], dict[int, tuple[int, int, int, int, float]]]:
    cg = _mac_cg()
    cf = _mac_cf()
    cur_ref = cg.CGDisplayCopyDisplayMode(ctypes.c_uint32(cg_id))
    if not cur_ref:
        return None, None, (), {}
    opts = None
    modes_ref = None
    try:
        cur_tuple = _macos_mode_tuple(cg, cur_ref)
        opts = _macos_mode_opts(cg, cf)
        modes_ref = cg.CGDisplayCopyAllDisplayModes(ctypes.c_uint32(cg_id), opts)
        if not modes_ref:
            return None, None, (), {}
        count = int(cf.CFArrayGetCount(modes_ref))
        usable_modes: list[tuple[int, int, int, int, float, int]] = []
        default_tuple: Optional[tuple[int, int, int, int, float, int]] = None
        for i in range(count):
            m = cf.CFArrayGetValueAtIndex(modes_ref, i)
            if not m or not cg.CGDisplayModeIsUsableForDesktopGUI(m):
                continue
            tup = _macos_mode_tuple(cg, m)
            usable_modes.append(tup)
            if (tup[5] & _K_DISPLAY_MODE_DEFAULT_FLAG) and default_tuple is None:
                default_tuple = tup
        return build_macos_scale_options(usable_modes, cur_tuple, default_tuple)
    finally:
        if modes_ref:
            cf.CFRelease(modes_ref)
        if opts:
            cf.CFRelease(opts)
        cf.CFRelease(cur_ref)


def _macos_query_refresh_rates(cg_id: int) -> tuple[Optional[int], tuple[int, ...], dict[int, tuple[int, int, int, int, float]]]:
    cg = _mac_cg()
    cf = _mac_cf()
    cur_ref = cg.CGDisplayCopyDisplayMode(ctypes.c_uint32(cg_id))
    if not cur_ref:
        return None, (), {}
    opts = None
    modes_ref = None
    try:
        cur_tuple = _macos_mode_tuple(cg, cur_ref)
        opts = _macos_mode_opts(cg, cf)
        modes_ref = cg.CGDisplayCopyAllDisplayModes(ctypes.c_uint32(cg_id), opts)
        if not modes_ref:
            return None, (), {}
        count = int(cf.CFArrayGetCount(modes_ref))
        usable: list[tuple[int, int, int, int, float, int]] = []
        for i in range(count):
            m = cf.CFArrayGetValueAtIndex(modes_ref, i)
            if not m or not cg.CGDisplayModeIsUsableForDesktopGUI(m):
                continue
            usable.append(_macos_mode_tuple(cg, m))
        return build_macos_refresh_options(usable, cur_tuple)
    finally:
        if modes_ref:
            cf.CFRelease(modes_ref)
        if opts:
            cf.CFRelease(opts)
        cf.CFRelease(cur_ref)


def _macos_set_display_scale(cg_id: int, spec: tuple[int, int, int, int, float]) -> bool:
    cg = _mac_cg()
    cf = _mac_cf()
    opts = None
    modes_ref = None
    try:
        opts = _macos_mode_opts(cg, cf)
        modes_ref = cg.CGDisplayCopyAllDisplayModes(ctypes.c_uint32(cg_id), opts)
        if not modes_ref:
            return False
        tw, th, tpw, tph, thz = spec
        best_ref = None
        best_diff = float("inf")
        count = int(cf.CFArrayGetCount(modes_ref))
        for i in range(count):
            m = cf.CFArrayGetValueAtIndex(modes_ref, i)
            if not m or not cg.CGDisplayModeIsUsableForDesktopGUI(m):
                continue
            w, h, pw, ph, hz, _ = _macos_mode_tuple(cg, m)
            if (w, h, pw, ph) == (tw, th, tpw, tph):
                diff = abs(hz - thz)
                if diff < best_diff:
                    best_diff = diff
                    best_ref = m
        if not best_ref:
            return False
        rc = cg.CGDisplaySetDisplayMode(ctypes.c_uint32(cg_id), best_ref, None)
        return rc == 0
    finally:
        if modes_ref:
            cf.CFRelease(modes_ref)
        if opts:
            cf.CFRelease(opts)


def _macos_m1ddc_list() -> list[tuple[int, str]]:
    if not shutil.which("m1ddc"):
        return []
    try:
        res = subprocess.run(["m1ddc", "display", "list"], capture_output=True, text=True, timeout=4)
        if res.returncode != 0:
            return []
        found: list[tuple[int, str]] = []
        for line in res.stdout.splitlines():
            m = re.match(r"^\s*\[(\d+)\]\s+(.+?)\s*$", line)
            if m:
                found.append((int(m.group(1)), m.group(2).strip()))
        return found
    except Exception:
        return []


def _macos_m1ddc_get_luminance(m1_idx: int) -> Optional[int]:
    if not shutil.which("m1ddc"):
        return None
    try:
        res = subprocess.run(["m1ddc", "display", str(m1_idx), "get", "luminance"], capture_output=True, text=True, timeout=4)
        if res.returncode != 0:
            return None
        val = res.stdout.strip()
        return max(0, min(100, int(val))) if val.isdigit() else None
    except Exception:
        return None


def _macos_m1ddc_set_luminance(m1_idx: int, value: int) -> bool:
    if not shutil.which("m1ddc"):
        return False
    val = max(0, min(100, int(value)))
    try:
        res = subprocess.run(["m1ddc", "display", str(m1_idx), "set", "luminance", str(val)], capture_output=True, timeout=4)
        return res.returncode == 0
    except Exception:
        return False


def _macos_m1ddc_set_input(m1_idx: int, input_code: int) -> bool:
    if not shutil.which("m1ddc"):
        return False
    code = int(input_code) & 0xFF
    try:
        res = subprocess.run(["m1ddc", "display", str(m1_idx), "set", "input", str(code)], capture_output=True, timeout=4)
        return res.returncode == 0
    except Exception:
        return False


class DisplayPowerManager:
    """Controls Display On/Off, DDC/CI Brightness, Sleep Timers, Caffeine Mode, and Windows Dark Mode."""

    def __init__(self) -> None:
        self._target_brightness: Optional[int] = None
        self._brightness_cached: int = 50
        self._brightness_lock = threading.Lock()
        self._worker_running = False
        self._methods: list[str] = []
        self._monitors: list[MonitorInfo] = []
        self._display_scales: list[DisplayScaleInfo] = []
        self._macos_scale_specs: dict[tuple[int, int], tuple[int, int, int, int, float]] = {}
        self._macos_refresh_specs: dict[tuple[int, int], tuple[int, int, int, int, float]] = {}
        self._macos_m1ddc_map: dict[int, int] = {}
        self._monitor_count: int = 0
        self._caffeinate_proc: Optional[subprocess.Popen] = None
        self.caffeine_active = False
        self.brightness_available = False
        self.last_error = ""

        # Probe initial brightness in background
        if sys.platform == "win32":
            threading.Thread(target=self._init_brightness, daemon=True).start()
        elif sys.platform == "darwin":
            threading.Thread(target=self._init_macos_displays, daemon=True).start()

    def _init_macos_displays(self) -> None:
        try:
            self._probe_macos_monitors()
        except Exception as exc:
            self.last_error = f"Monitor brightness is unavailable: {exc}"

    def _probe_macos_monitors(self) -> list[MonitorInfo]:
        cg = _mac_cg()
        ds = _mac_ds()
        main_id = int(cg.CGMainDisplayID())
        ids = (ctypes.c_uint32 * 16)()
        cnt = ctypes.c_uint32(0)
        rc = cg.CGGetActiveDisplayList(16, ids, ctypes.byref(cnt))
        if rc != 0 or cnt.value == 0:
            return []
        names = _macos_display_names()
        m1_displays = _macos_m1ddc_list()
        m1_by_name = {n.lower(): idx for idx, n in m1_displays}
        monitors_out: list[MonitorInfo] = []
        scale_specs: dict[tuple[int, int], tuple[int, int, int, int, float]] = {}
        refresh_specs: dict[tuple[int, int], tuple[int, int, int, int, float]] = {}
        m1_map: dict[int, int] = {}
        readings: list[int] = []
        ext_cursor = 0
        for i in range(cnt.value):
            cg_id = int(ids[i])
            is_builtin = bool(cg.CGDisplayIsBuiltin(ctypes.c_uint32(cg_id)))
            is_primary = cg_id == main_id
            raw_name = names.get(cg_id) or ("Built-in Display" if is_builtin else f"Display {i + 1}")
            brightness_pct = 0
            brightness_ok = False
            method = "macos-cg"
            if ds is not None:
                try:
                    if ds.DisplayServicesCanChangeBrightness(ctypes.c_uint32(cg_id)):
                        lvl = ctypes.c_float(0.0)
                        if ds.DisplayServicesGetBrightness(ctypes.c_uint32(cg_id), ctypes.byref(lvl)) == 0:
                            brightness_pct = max(0, min(100, int(round(float(lvl.value) * 100.0))))
                            brightness_ok = True
                            method = "macos-ds"
                except Exception:
                    pass
            if not brightness_ok and not is_builtin and m1_displays:
                m1_idx = m1_by_name.get(raw_name.lower())
                if m1_idx is None and ext_cursor < len(m1_displays):
                    m1_idx = m1_displays[ext_cursor][0]
                ext_cursor += 1
                if m1_idx is not None:
                    val = _macos_m1ddc_get_luminance(m1_idx)
                    if val is not None:
                        brightness_pct = val
                        brightness_ok = True
                        method = "m1ddc"
                        m1_map[cg_id] = m1_idx
            try:
                cur_pct, rec_pct, supported, spec_map = _macos_query_scales(cg_id)
            except Exception:
                cur_pct, rec_pct, supported, spec_map = None, None, (), {}
            for pct, spec in spec_map.items():
                scale_specs[(cg_id, pct)] = spec
            try:
                cur_hz, supported_hz, hz_spec_map = _macos_query_refresh_rates(cg_id)
            except Exception:
                cur_hz, supported_hz, hz_spec_map = None, (), {}
            for r_hz, spec in hz_spec_map.items():
                refresh_specs[(cg_id, r_hz)] = spec
            if brightness_ok:
                readings.append(brightness_pct)
            monitors_out.append(
                MonitorInfo(
                    id=f"macos-cg:{cg_id}",
                    name=raw_name,
                    brightness=brightness_pct,
                    method=method,
                    display_index=cg_id,
                    scale_percent=cur_pct,
                    supported_scales=supported,
                    recommended_scale=rec_pct,
                    scale_id=f"macos-cg:{cg_id}",
                    is_primary=is_primary,
                    brightness_supported=brightness_ok,
                    refresh_hz=cur_hz,
                    supported_refresh_rates=supported_hz,
                )
            )
        monitors_out.sort(key=lambda m: (0 if m.is_primary else 1, m.name.lower()))
        with self._brightness_lock:
            self._monitors = monitors_out
            self._macos_scale_specs = scale_specs
            self._macos_refresh_specs = refresh_specs
            self._macos_m1ddc_map = m1_map
            self._monitor_count = len(monitors_out)
            if readings:
                self._brightness_cached = max(0, min(100, int(round(sum(readings) / len(readings)))))
                self.brightness_available = True
                self._methods = sorted({m.method for m in monitors_out if m.brightness_supported})
            else:
                self.brightness_available = False
                self._methods = []
        return list(monitors_out)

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

    def list_display_scales(self) -> list[DisplayScaleInfo]:
        scales = _native_ccd_probe()
        with self._brightness_lock:
            self._display_scales = list(scales)
        return list(scales)

    @staticmethod
    def _merge_monitor_scales(
        monitors: list[MonitorInfo],
        scales: list[DisplayScaleInfo],
    ) -> list[MonitorInfo]:
        merged = [MonitorInfo(**vars(m)) for m in monitors]
        if not scales:
            return merged
        if not merged:
            return [
                MonitorInfo(
                    id=sc.id,
                    name=sc.name,
                    brightness=0,
                    method="ccd",
                    display_index=idx,
                    scale_percent=sc.scale_percent,
                    supported_scales=sc.supported_scales,
                    recommended_scale=sc.recommended_scale,
                    gdi_device=sc.gdi_device,
                    scale_id=sc.id,
                    is_primary=sc.is_primary,
                    brightness_supported=False,
                )
                for idx, sc in enumerate(scales)
            ]

        used_scale_ids: set[str] = set()
        by_gdi = {sc.gdi_device.lower(): sc for sc in scales if sc.gdi_device}
        by_name = {sc.name.lower(): sc for sc in scales if sc.name}

        def _attach(mon: MonitorInfo, sc: DisplayScaleInfo) -> None:
            mon.scale_percent = sc.scale_percent
            mon.supported_scales = sc.supported_scales
            mon.recommended_scale = sc.recommended_scale
            if not mon.gdi_device:
                mon.gdi_device = sc.gdi_device
            mon.scale_id = sc.id
            mon.is_primary = sc.is_primary
            if sc.name and (not mon.name or mon.name.lower().startswith("generic ") or mon.name.lower().startswith("display ")):
                mon.name = sc.name
            used_scale_ids.add(sc.id)

        # Pass 1: exact GDI device match (e.g. \\.\DISPLAY1)
        for mon in merged:
            if mon.gdi_device:
                sc = by_gdi.get(mon.gdi_device.lower())
                if sc is not None and sc.id not in used_scale_ids:
                    _attach(mon, sc)

        # Pass 2: friendly name match
        for mon in merged:
            if mon.scale_id:
                continue
            sc = by_name.get(mon.name.lower())
            if sc is not None and sc.id not in used_scale_ids:
                _attach(mon, sc)

        # Pass 3: positional fallback for monitors without GDI match
        remaining = [sc for sc in scales if sc.id not in used_scale_ids]
        rem_iter = iter(remaining)
        for mon in merged:
            if mon.scale_id:
                continue
            sc = next(rem_iter, None)
            if sc is not None:
                _attach(mon, sc)

        # If every brightness monitor had an explicit GDI device (real DXVA2 probe),
        # append any remaining active CCD displays whose DDC/CI brightness is off.
        if all(bool(m.gdi_device) for m in monitors):
            for idx, sc in enumerate(scales):
                if sc.id in used_scale_ids:
                    continue
                merged.append(
                    MonitorInfo(
                        id=sc.id,
                        name=sc.name,
                        brightness=0,
                        method="ccd",
                        display_index=len(merged) + idx,
                        scale_percent=sc.scale_percent,
                        supported_scales=sc.supported_scales,
                        recommended_scale=sc.recommended_scale,
                        gdi_device=sc.gdi_device,
                        scale_id=sc.id,
                        is_primary=sc.is_primary,
                        brightness_supported=False,
                    )
                )
        return merged

    def list_monitors(self) -> list[MonitorInfo]:
        if sys.platform == "darwin":
            try:
                return self._probe_macos_monitors()
            except Exception:
                return []
        if sys.platform != "win32":
            return []
        scales = _native_ccd_probe()
        with self._brightness_lock:
            self._display_scales = list(scales)
            base = [MonitorInfo(**vars(m)) for m in self._monitors]
        merged = self._merge_monitor_scales(base, scales)
        for mon in merged:
            if mon.gdi_device:
                cur_hz, supported_hz = _probe_win32_refresh_rates(mon.gdi_device)
                mon.refresh_hz = cur_hz
                mon.supported_refresh_rates = supported_hz
        return merged

    def set_monitor_refresh_rate(self, monitor_id: Optional[str], refresh_hz: int) -> bool:
        if sys.platform == "darwin":
            try:
                hz = int(refresh_hz)
                with self._brightness_lock:
                    monitors = list(self._monitors)
                    specs = dict(self._macos_refresh_specs)
                if not monitors:
                    monitors = self._probe_macos_monitors()
                    with self._brightness_lock:
                        specs = dict(self._macos_refresh_specs)
                target = (
                    next((m for m in monitors if m.is_primary), monitors[0])
                    if (not monitor_id and monitors)
                    else next((m for m in monitors if m.id == monitor_id or m.scale_id == monitor_id), None)
                )
                if target is None:
                    raise OSError(f"Display {monitor_id!r} not found")
                spec = specs.get((target.display_index, hz))
                if spec is None:
                    raise OSError(f"Refresh rate {hz} Hz is unavailable for {target.name}")
                if not _macos_set_display_scale(target.display_index, spec):
                    raise OSError(f"macOS rejected {hz} Hz for {target.name}")
                with self._brightness_lock:
                    for m in self._monitors:
                        if m.id == target.id:
                            m.refresh_hz = hz
                self.last_error = ""
                return True
            except Exception as exc:
                self.last_error = f"Refresh rate change failed: {exc}"
                return False
        if sys.platform != "win32":
            return False
        try:
            hz = int(refresh_hz)
            scales = _native_ccd_probe()
            with self._brightness_lock:
                if scales:
                    self._display_scales = list(scales)
                else:
                    scales = list(self._display_scales)
                monitors = list(self._monitors)
            merged = self._merge_monitor_scales(monitors, scales)
            target = (
                next((m for m in merged if m.is_primary), merged[0])
                if (not monitor_id and merged)
                else next((m for m in merged if m.id == monitor_id or m.scale_id == monitor_id), None)
            )
            if target is None or not target.gdi_device:
                raise OSError(f"Display {monitor_id!r} not found")
            if not _set_win32_refresh_rate(target.gdi_device, hz):
                raise OSError(f"Windows rejected {hz} Hz for {target.name}")
            with self._brightness_lock:
                for m in self._monitors:
                    if m.id == target.id or (m.gdi_device and m.gdi_device.lower() == target.gdi_device.lower()):
                        m.refresh_hz = hz
            self.last_error = ""
            return True
        except Exception as exc:
            self.last_error = f"Refresh rate change failed: {exc}"
            return False

    def set_monitor_scale(self, monitor_id: Optional[str], scale_percent: int) -> bool:
        if sys.platform == "darwin":
            try:
                pct = int(scale_percent)
                with self._brightness_lock:
                    monitors = list(self._monitors)
                    specs = dict(self._macos_scale_specs)
                if not monitors:
                    monitors = self._probe_macos_monitors()
                    with self._brightness_lock:
                        specs = dict(self._macos_scale_specs)
                if not monitors:
                    raise OSError("No active macOS displays found for scaling")
                target = (
                    next((m for m in monitors if m.is_primary), monitors[0])
                    if not monitor_id
                    else next((m for m in monitors if m.id == monitor_id or m.scale_id == monitor_id), None)
                )
                if target is None:
                    raise OSError(f"Display {monitor_id!r} not found")
                if target.supported_scales and pct not in target.supported_scales:
                    raise ValueError(f"{target.name} does not support {pct}% scaling")
                spec = specs.get((target.display_index, pct))
                if spec is None:
                    raise OSError(f"Display mode for {pct}% is unavailable")
                if not _macos_set_display_scale(target.display_index, spec):
                    raise OSError(f"macOS rejected {pct}% scaling for {target.name}")
                with self._brightness_lock:
                    for m in self._monitors:
                        if m.id == target.id:
                            m.scale_percent = pct
                self.last_error = ""
                return True
            except Exception as exc:
                self.last_error = f"Display scaling failed: {exc}"
                return False
        try:
            pct = int(scale_percent)
            scales = _native_ccd_probe()
            with self._brightness_lock:
                if scales:
                    self._display_scales = list(scales)
                else:
                    scales = list(self._display_scales)
                monitors = list(self._monitors)
            if not scales:
                raise OSError("No active Windows displays found for scaling")

            target: Optional[DisplayScaleInfo] = None
            if not monitor_id:
                target = next((s for s in scales if s.is_primary), scales[0])
            else:
                mid_low = str(monitor_id).lower()
                target = next(
                    (s for s in scales if s.id.lower() == mid_low or (s.gdi_device and s.gdi_device.lower() == mid_low)),
                    None,
                )
                if target is None:
                    merged = self._merge_monitor_scales(monitors, scales)
                    mon = next((m for m in merged if m.id == monitor_id), None)
                    if mon is not None and mon.scale_id:
                        target = next((s for s in scales if s.id == mon.scale_id), None)
                    elif len(scales) == 1:
                        target = scales[0]
            if target is None:
                raise OSError(f"Display {monitor_id!r} not found")

            if target.supported_scales and pct not in target.supported_scales:
                raise ValueError(f"{target.name} does not support {pct}% scaling")

            if not _native_ccd_set_scale(target.adapter_low, target.adapter_high, target.source_id, pct):
                raise OSError(f"Windows rejected {pct}% scaling for {target.name}")

            with self._brightness_lock:
                self._display_scales = [
                    DisplayScaleInfo(
                        id=s.id,
                        gdi_device=s.gdi_device,
                        name=s.name,
                        adapter_low=s.adapter_low,
                        adapter_high=s.adapter_high,
                        source_id=s.source_id,
                        scale_percent=pct if s.id == target.id else s.scale_percent,
                        recommended_scale=s.recommended_scale,
                        supported_scales=s.supported_scales,
                        is_primary=s.is_primary,
                    )
                    for s in scales
                ]
                for m in self._monitors:
                    if m.id == monitor_id or m.scale_id == target.id or (m.gdi_device and target.gdi_device and m.gdi_device.lower() == target.gdi_device.lower()):
                        m.scale_percent = pct
            self.last_error = ""
            return True
        except Exception as exc:
            self.last_error = f"Display scaling failed: {exc}"
            return False

    def set_monitor_brightness(self, monitor_id: str, value: int) -> bool:
        if sys.platform == "darwin":
            try:
                val = max(0, min(100, int(value)))
                with self._brightness_lock:
                    target = next((m for m in self._monitors if m.id == monitor_id), None)
                    m1_map = dict(self._macos_m1ddc_map)
                if target is None:
                    self._probe_macos_monitors()
                    with self._brightness_lock:
                        target = next((m for m in self._monitors if m.id == monitor_id), None)
                        m1_map = dict(self._macos_m1ddc_map)
                if target is None or not target.brightness_supported:
                    return False
                ok = False
                if target.method == "macos-ds":
                    ds = _mac_ds()
                    if ds is not None:
                        ok = ds.DisplayServicesSetBrightness(ctypes.c_uint32(target.display_index), ctypes.c_float(val / 100.0)) == 0
                elif target.method == "m1ddc":
                    m1_idx = m1_map.get(target.display_index)
                    if m1_idx is not None:
                        ok = _macos_m1ddc_set_luminance(m1_idx, val)
                if not ok:
                    raise OSError("Monitor did not accept brightness")
                with self._brightness_lock:
                    for m in self._monitors:
                        if m.id == target.id:
                            m.brightness = val
                    supported = [m.brightness for m in self._monitors if m.brightness_supported]
                    if supported:
                        self._brightness_cached = max(0, min(100, int(round(sum(supported) / len(supported)))))
                self.brightness_available = True
                self.last_error = ""
                return True
            except Exception as exc:
                self.last_error = f"Monitor did not accept brightness: {exc}"
                return False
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
        if sys.platform == "darwin":
            try:
                code = int(input_code) & 0xFF
                with self._brightness_lock:
                    target = next((m for m in self._monitors if m.id == monitor_id), None)
                    m1_idx = self._macos_m1ddc_map.get(target.display_index) if target else None
                if m1_idx is None:
                    raise OSError("External DDC/CI display control is unavailable (install m1ddc)")
                if not _macos_m1ddc_set_input(m1_idx, code):
                    raise OSError("Monitor did not accept input change")
                with self._brightness_lock:
                    for m in self._monitors:
                        if m.id == monitor_id:
                            m.current_input = code
                self.last_error = ""
                return True
            except Exception as exc:
                self.last_error = f"Monitor did not accept input change: {exc}"
                return False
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
        if sys.platform == "darwin":
            try:
                val = max(0, min(100, int(value)))
                with self._brightness_lock:
                    mons = list(self._monitors)
                    m1_map = dict(self._macos_m1ddc_map)
                if not mons:
                    mons = self._probe_macos_monitors()
                    with self._brightness_lock:
                        m1_map = dict(self._macos_m1ddc_map)
                applied = False
                for m in mons:
                    if not m.brightness_supported:
                        continue
                    if m.method == "macos-ds":
                        ds = _mac_ds()
                        if ds is not None and ds.DisplayServicesSetBrightness(ctypes.c_uint32(m.display_index), ctypes.c_float(val / 100.0)) == 0:
                            applied = True
                    elif m.method == "m1ddc":
                        m1_idx = m1_map.get(m.display_index)
                        if m1_idx is not None and _macos_m1ddc_set_luminance(m1_idx, val):
                            applied = True
                if not applied:
                    raise OSError("Monitor did not accept brightness")
                self._brightness_cached = val
                with self._brightness_lock:
                    for m in self._monitors:
                        if m.brightness_supported:
                            m.brightness = val
                self.brightness_available = True
                self.last_error = ""
                return True
            except Exception as exc:
                self.last_error = f"Monitor did not accept brightness: {exc}"
                return False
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
        if sys.platform == "darwin":
            try:
                res = subprocess.run(["pmset", "displaysleepnow"], capture_output=True, timeout=5)
                return res.returncode == 0
            except (OSError, subprocess.SubprocessError):
                return False
        send = ctypes.windll.user32.SendMessageTimeoutW
        send.argtypes = [wintypes.HWND, wintypes.UINT, ctypes.c_size_t, ctypes.c_ssize_t, wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t)]
        send.restype = ctypes.c_ssize_t
        result = ctypes.c_size_t()
        return bool(send(HWND_BROADCAST, WM_SYSCOMMAND, SC_MONITORPOWER, 2, SMTO_ABORTIFHUNG, 1000, ctypes.byref(result)))

    def sleep_pc(self) -> bool:
        """Puts the PC into sleep state."""

        time.sleep(0.4)
        if sys.platform == "darwin":
            try:
                res = subprocess.run(["pmset", "sleepnow"], capture_output=True, timeout=5)
                return res.returncode == 0
            except (OSError, subprocess.SubprocessError):
                return False
        return bool(ctypes.windll.powrprof.SetSuspendState(0, 0, 0))

    def set_caffeine(self, enabled: bool) -> bool:
        """Prevents the OS from sleeping or turning off the display while active."""
        if sys.platform == "darwin":
            try:
                if enabled:
                    proc = self._caffeinate_proc
                    if proc is None or proc.poll() is not None:
                        self._caffeinate_proc = subprocess.Popen(["caffeinate", "-di"])
                    self.caffeine_active = True
                    return True
                proc = self._caffeinate_proc
                self._caffeinate_proc = None
                if proc is not None and proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                self.caffeine_active = False
                return True
            except (OSError, subprocess.SubprocessError) as exc:
                self.last_error = f"Could not toggle caffeinate: {exc}"
                return False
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
        if sys.platform != "win32":
            return False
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
        if sys.platform == "darwin":
            try:
                res = subprocess.run(
                    ["defaults", "read", "-g", "AppleInterfaceStyle"],
                    capture_output=True,
                    text=True,
                    timeout=2,
                )
                return res.returncode == 0 and res.stdout.strip().lower() == "dark"
            except Exception:
                return True
        try:
            key_path = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_READ) as key:
                val, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
                return int(val) == 0
        except Exception:
            return True

    def set_dark_mode(self, dark: bool) -> bool:
        if sys.platform == "darwin":
            val = "true" if dark else "false"
            try:
                res = subprocess.run(
                    [
                        "osascript",
                        "-e",
                        f'tell application "System Events" to tell appearance preferences to set dark mode to {val}',
                    ],
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                if res.returncode != 0:
                    self.last_error = (res.stderr or res.stdout or "").strip() or "macOS rejected the appearance change"
                    return False
                self.last_error = ""
                return True
            except Exception as exc:
                self.last_error = f"Could not change macOS appearance: {exc}"
                return False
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
