"""Windows Power Mode overlay switcher & strictly read-only cooling telemetry.

Safety guarantees:
- NEVER writes to any fan controller, PWM header, pump, EC register, or HID device.
- NEVER loads kernel drivers (no WinRing0) and NEVER requests UAC elevation.
- Uses native Win32 powrprof.dll for Power Mode (BIOS keeps 100% cooling authority).
- All cooling readers are strictly passive read-only:
  1. aquasuite Shared Memory / XML Export (LogDataExport)
  2. Aqua Computer USB HID broadcast reports (VID 0x0C70: D5 NEXT, QUADRO, OCTO, High Flow NEXT)
  3. HWiNFO64 Shared Memory (Global\\HWiNFO_SENS_SM2)
  4. LibreHardwareMonitor / OpenHardwareMonitor WMI
  5. NVIDIA NVML GPU fans (passed in from PerformanceMonitor)
"""
from __future__ import annotations

import ctypes
from dataclasses import dataclass
import logging
import os
import pathlib
import re
import struct
import sys
import time
from typing import Iterable, Optional
import uuid
import xml.etree.ElementTree as ET

if sys.platform == "win32":
    from ctypes import wintypes
    import comtypes
    import comtypes.client
else:
    wintypes = None  # type: ignore[assignment]
    comtypes = None  # type: ignore[assignment]

try:
    import hid  # type: ignore[import-not-found]
except Exception:
    hid = None  # type: ignore[assignment]

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Power Mode Constants (Windows 11 Overlay API)
# ---------------------------------------------------------------------------
POWER_MODES: tuple[str, ...] = ("efficiency", "balanced", "performance")
POWER_MODE_LABELS: dict[str, str] = {
    "efficiency": "Quiet",
    "balanced": "Balanced",
    "performance": "Boost",
}

_OVERLAY_GUIDS: dict[str, uuid.UUID] = {
    "efficiency": uuid.UUID("961cc777-2547-4f9d-8174-7d86181b8a7a"),
    "balanced": uuid.UUID("00000000-0000-0000-0000-000000000000"),
    "performance": uuid.UUID("ded574b5-45a0-4f42-8737-46345c09c238"),
}
_GUID_TO_MODE: dict[uuid.UUID, str] = {
    _OVERLAY_GUIDS["efficiency"]: "efficiency",
    _OVERLAY_GUIDS["balanced"]: "balanced",
    _OVERLAY_GUIDS["performance"]: "performance",
    uuid.UUID("381b4222-f694-41f0-9685-ff5bb260df2e"): "balanced",
}
_BALANCED_SCHEME_GUID = uuid.UUID("381b4222-f694-41f0-9685-ff5bb260df2e")
_BASE_SCHEME_TO_MODE: dict[uuid.UUID, str] = {
    uuid.UUID("a1841308-3541-4fab-bc81-f71556f20b4a"): "efficiency",  # Power Saver
    uuid.UUID("381b4222-f694-41f0-9685-ff5bb260df2e"): "balanced",    # Balanced
    uuid.UUID("8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c"): "performance", # High Performance
    uuid.UUID("e9a42b02-0329-4491-98f7-649d5606e6ee"): "performance", # Ultimate Performance
}

# ---------------------------------------------------------------------------
# Data Classes
# ---------------------------------------------------------------------------
_KIND_ORDER = {"coolant": 0, "flow": 1, "pump": 2, "fan": 3, "temp": 4}
_COOLANT_RE = re.compile(r"\b(coolant|water|liquid|loop|radiator\s*in|radiator\s*out|rad\s*in|rad\s*out|inlet|outlet)\b", re.IGNORECASE)
_PUMP_RE = re.compile(r"\b(pump|aio|d5|ddc|laing)\b", re.IGNORECASE)
_FLOW_RE = re.compile(r"\b(flow|l/h|lph|l/m|gpm)\b", re.IGNORECASE)
_GPU_RE = re.compile(r"\b(gpu|geforce|radeon|rtx|gtx|rx\s*\d|graphics|vga)\b", re.IGNORECASE)
_CPU_FAN_RE = re.compile(r"\b(cpu)\b", re.IGNORECASE)


@dataclass(frozen=True)
class CoolingSensor:
    name: str
    kind: str  # "coolant" | "flow" | "pump" | "fan" | "temp"
    value: float
    unit: str  # "°C" | "L/h" | "RPM" | "%"
    source: str
    percent: Optional[int] = None


@dataclass(frozen=True)
class CoolingSnapshot:
    sensors: tuple[CoolingSensor, ...] = ()
    sources: tuple[str, ...] = ()


# ---------------------------------------------------------------------------
# Windows 11 Power Mode API (powrprof.dll — non-admin, BIOS-safe)
# ---------------------------------------------------------------------------
if sys.platform == "win32":
    class _GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", wintypes.DWORD),
            ("Data2", wintypes.WORD),
            ("Data3", wintypes.WORD),
            ("Data4", ctypes.c_ubyte * 8),
        ]

        @classmethod
        def from_uuid(cls, value: uuid.UUID) -> "_GUID":
            return cls.from_buffer_copy(value.bytes_le)

        def to_uuid(self) -> uuid.UUID:
            return uuid.UUID(bytes_le=bytes(self))


    class _MemoryBasicInformation(ctypes.Structure):
        _fields_ = [
            ("BaseAddress", ctypes.c_void_p),
            ("AllocationBase", ctypes.c_void_p),
            ("AllocationProtect", wintypes.DWORD),
            ("RegionSize", ctypes.c_size_t),
            ("State", wintypes.DWORD),
            ("Protect", wintypes.DWORD),
            ("Type", wintypes.DWORD),
        ]


def _classify_power_guids(overlay_guid: Optional[uuid.UUID], base_guid: Optional[uuid.UUID]) -> Optional[str]:
    if overlay_guid is not None and overlay_guid in _GUID_TO_MODE:
        # Balanced overlay only means Balanced when base scheme is Balanced (or unknown).
        mapped = _GUID_TO_MODE[overlay_guid]
        if mapped != "balanced" or base_guid is None or base_guid == _BALANCED_SCHEME_GUID:
            return mapped
    if base_guid is not None and base_guid in _BASE_SCHEME_TO_MODE:
        return _BASE_SCHEME_TO_MODE[base_guid]
    if overlay_guid is not None and overlay_guid in _GUID_TO_MODE:
        return _GUID_TO_MODE[overlay_guid]
    return None


def _load_powrprof():
    powr = ctypes.WinDLL("powrprof.dll")
    kernel32 = ctypes.WinDLL("kernel32.dll")
    powr.PowerGetEffectiveOverlayScheme.argtypes = [ctypes.POINTER(_GUID)]
    powr.PowerGetEffectiveOverlayScheme.restype = wintypes.DWORD
    powr.PowerSetActiveOverlayScheme.argtypes = [ctypes.POINTER(_GUID)]
    powr.PowerSetActiveOverlayScheme.restype = wintypes.DWORD
    powr.PowerGetActiveScheme.argtypes = [wintypes.HKEY, ctypes.POINTER(ctypes.POINTER(_GUID))]
    powr.PowerGetActiveScheme.restype = wintypes.DWORD
    powr.PowerSetActiveScheme.argtypes = [wintypes.HKEY, ctypes.POINTER(_GUID)]
    powr.PowerSetActiveScheme.restype = wintypes.DWORD
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    return powr, kernel32


def read_power_mode() -> Optional[str]:
    """Return active Windows Power Mode ('efficiency' | 'balanced' | 'performance') or None."""
    if sys.platform != "win32":
        return None
    try:
        powr, kernel32 = _load_powrprof()
        overlay_uuid: Optional[uuid.UUID] = None
        base_uuid: Optional[uuid.UUID] = None

        g = _GUID()
        if powr.PowerGetEffectiveOverlayScheme(ctypes.byref(g)) == 0:
            overlay_uuid = g.to_uuid()

        p_base = ctypes.POINTER(_GUID)()
        if powr.PowerGetActiveScheme(None, ctypes.byref(p_base)) == 0 and p_base:
            try:
                base_uuid = p_base.contents.to_uuid()
            finally:
                kernel32.LocalFree(ctypes.cast(p_base, ctypes.c_void_p))

        return _classify_power_guids(overlay_uuid, base_uuid)
    except Exception as exc:
        log.debug("Could not read Windows power mode: %s", exc)
        return None


def set_power_mode(mode: str) -> bool:
    """Set Windows 11 Power Mode overlay ('efficiency' | 'balanced' | 'performance')."""
    if mode not in _OVERLAY_GUIDS:
        raise ValueError(f"Unsupported power mode: {mode!r}")
    if sys.platform != "win32":
        return False
    try:
        powr, kernel32 = _load_powrprof()
        p_base = ctypes.POINTER(_GUID)()
        base_uuid: Optional[uuid.UUID] = None
        if powr.PowerGetActiveScheme(None, ctypes.byref(p_base)) == 0 and p_base:
            try:
                base_uuid = p_base.contents.to_uuid()
            finally:
                kernel32.LocalFree(ctypes.cast(p_base, ctypes.c_void_p))

        if base_uuid is not None and base_uuid != _BALANCED_SCHEME_GUID:
            balanced_guid = _GUID.from_uuid(_BALANCED_SCHEME_GUID)
            powr.PowerSetActiveScheme(None, ctypes.byref(balanced_guid))

        target = _GUID.from_uuid(_OVERLAY_GUIDS[mode])
        rc = int(powr.PowerSetActiveOverlayScheme(ctypes.byref(target)))
        return rc == 0
    except Exception as exc:
        log.warning("Could not set Windows power mode to %s: %s", mode, exc)
        return False


# ---------------------------------------------------------------------------
# Strictly Read-Only Parsers (Aqua Computer HID, aquasuite XML, HWiNFO, WMI)
# ---------------------------------------------------------------------------
AQUACOMPUTER_VID = 0x0C70
AQUACOMPUTER_PIDS: dict[int, str] = {
    0xF00D: "QUADRO",
    0xF00E: "D5 NEXT",
    0xF011: "OCTO",
    0xF012: "High Flow NEXT",
}
_AQC_SENSOR_NA = 0x7FFF
_AQC_FAN_PERCENT_OFFSET = 0x00
_AQC_FAN_SPEED_OFFSET = 0x08

_D5NEXT_COOLANT_TEMP = 0x57
_D5NEXT_FAN_OFFSET = 0x5F
_D5NEXT_PUMP_OFFSET = 0x6C

_QUADRO_SENSOR_START = 0x34
_QUADRO_FLOW_OFFSET = 0x6E
_QUADRO_FAN_OFFSETS = (0x70, 0x7D, 0x8A, 0x97)

_OCTO_SENSOR_START = 0x3D
_OCTO_FAN_OFFSETS = (0x7D, 0x8A, 0x97, 0xA4, 0xB1, 0xBE, 0xCB, 0xD8)

_HIGHFLOWNEXT_FLOW_OFFSET = 0x51
_HIGHFLOWNEXT_COOLANT_OFFSET = 0x55
_HIGHFLOWNEXT_EXT_TEMP_OFFSET = 0x57


def _be_u16(buf: bytes, offset: int) -> Optional[int]:
    if offset < 0 or offset + 2 > len(buf):
        return None
    return struct.unpack_from(">H", buf, offset)[0]


def _be_s16(buf: bytes, offset: int) -> Optional[int]:
    if offset < 0 or offset + 2 > len(buf):
        return None
    return struct.unpack_from(">h", buf, offset)[0]


def _read_aqc_temp(buf: bytes, offset: int) -> Optional[float]:
    raw_u = _be_u16(buf, offset)
    if raw_u is None or raw_u == _AQC_SENSOR_NA:
        return None
    raw_s = _be_s16(buf, offset)
    if raw_s is None:
        return None
    val = raw_s / 100.0
    if not (-20.0 <= val <= 120.0):
        return None
    return round(val, 1)


def _read_aqc_fan_block(buf: bytes, offset: int) -> Optional[tuple[int, Optional[int]]]:
    rpm = _be_u16(buf, offset + _AQC_FAN_SPEED_OFFSET)
    if rpm is None or rpm == _AQC_SENSOR_NA or rpm > 20000:
        return None
    raw_pct = _be_u16(buf, offset + _AQC_FAN_PERCENT_OFFSET)
    pct: Optional[int] = None
    if raw_pct is not None and raw_pct != _AQC_SENSOR_NA:
        p = int(round(raw_pct / 100.0))
        if 0 <= p <= 100:
            pct = p
    return int(rpm), pct


def parse_aquacomputer_hid_report(product_id: int, report: bytes) -> list[CoolingSensor]:
    """Parse a passive Report ID 0x01 frame from supported Aqua Computer USB HID devices."""
    if not report or len(report) < 16 or report[0] != 0x01:
        return []
    dev_name = AQUACOMPUTER_PIDS.get(product_id)
    if not dev_name:
        return []
    source = f"Aqua Computer {dev_name}"
    out: list[CoolingSensor] = []

    if product_id == 0xF00E:  # D5 NEXT
        coolant = _read_aqc_temp(report, _D5NEXT_COOLANT_TEMP)
        if coolant is not None:
            out.append(CoolingSensor("Coolant", "coolant", coolant, "°C", source))
        pump = _read_aqc_fan_block(report, _D5NEXT_PUMP_OFFSET)
        if pump is not None:
            out.append(CoolingSensor("Pump", "pump", float(pump[0]), "RPM", source, percent=pump[1]))
        fan = _read_aqc_fan_block(report, _D5NEXT_FAN_OFFSET)
        if fan is not None and (fan[0] > 0 or (fan[1] or 0) > 0):
            out.append(CoolingSensor("D5 Fan", "fan", float(fan[0]), "RPM", source, percent=fan[1]))

    elif product_id == 0xF00D:  # QUADRO
        for idx in range(4):
            temp = _read_aqc_temp(report, _QUADRO_SENSOR_START + idx * 2)
            if temp is not None:
                label = "Coolant" if idx == 0 else f"Loop Temp {idx + 1}"
                out.append(CoolingSensor(label, "coolant", temp, "°C", source))
        raw_flow = _be_u16(report, _QUADRO_FLOW_OFFSET)
        if raw_flow is not None and raw_flow != _AQC_SENSOR_NA and 0 < raw_flow <= 15000:
            out.append(CoolingSensor("Flow", "flow", round(raw_flow / 10.0, 1), "L/h", source))
        for idx, off in enumerate(_QUADRO_FAN_OFFSETS):
            fan = _read_aqc_fan_block(report, off)
            if fan is not None and (fan[0] > 0 or (fan[1] or 0) > 0):
                out.append(CoolingSensor(f"Fan {idx + 1}", "fan", float(fan[0]), "RPM", source, percent=fan[1]))

    elif product_id == 0xF011:  # OCTO
        for idx in range(4):
            temp = _read_aqc_temp(report, _OCTO_SENSOR_START + idx * 2)
            if temp is not None:
                label = "Coolant" if idx == 0 else f"Loop Temp {idx + 1}"
                out.append(CoolingSensor(label, "coolant", temp, "°C", source))
        for idx, off in enumerate(_OCTO_FAN_OFFSETS):
            fan = _read_aqc_fan_block(report, off)
            if fan is not None and (fan[0] > 0 or (fan[1] or 0) > 0):
                out.append(CoolingSensor(f"Fan {idx + 1}", "fan", float(fan[0]), "RPM", source, percent=fan[1]))

    elif product_id == 0xF012:  # High Flow NEXT
        raw_flow = _be_u16(report, _HIGHFLOWNEXT_FLOW_OFFSET)
        if raw_flow is not None and raw_flow != _AQC_SENSOR_NA and 0 <= raw_flow <= 15000:
            out.append(CoolingSensor("Flow", "flow", round(raw_flow / 10.0, 1), "L/h", source))
        coolant = _read_aqc_temp(report, _HIGHFLOWNEXT_COOLANT_OFFSET)
        if coolant is not None:
            out.append(CoolingSensor("Coolant", "coolant", coolant, "°C", source))
        ext_temp = _read_aqc_temp(report, _HIGHFLOWNEXT_EXT_TEMP_OFFSET)
        if ext_temp is not None:
            out.append(CoolingSensor("Loop Temp 2", "coolant", ext_temp, "°C", source))

    return out


def _parse_locale_float(text: str) -> Optional[float]:
    cleaned = str(text or "").strip().replace("\xa0", "").replace(" ", "")
    if not cleaned:
        return None
    if "," in cleaned and "." in cleaned:
        # Assume the last separator is the decimal marker.
        if cleaned.rfind(",") > cleaned.rfind("."):
            cleaned = cleaned.replace(".", "").replace(",", ".")
        else:
            cleaned = cleaned.replace(",", "")
    elif "," in cleaned:
        cleaned = cleaned.replace(",", ".")
    try:
        val = float(cleaned)
    except ValueError:
        return None
    if val != val or abs(val) == float("inf"):
        return None
    return val


def _classify_cooling_metric(name: str, unit: str, value: float, value_type: str = "", source: str = "") -> Optional[CoolingSensor]:
    n = str(name or "").strip()
    u = str(unit or "").strip()
    ul = u.lower()
    vt = str(value_type or "").strip().lower()
    if not n:
        return None

    # Coolant / Water temperature
    if ("°c" in ul or ul == "c" or vt == "temperature") and _COOLANT_RE.search(n):
        if -20.0 <= value <= 120.0:
            return CoolingSensor(n, "coolant", round(value, 1), "°C", source)
        return None

    # Flow rate
    if "l/h" in ul or "lph" in ul or vt == "flow" or (_FLOW_RE.search(n) and ("l/" in ul or "gpm" in ul)):
        if 0.0 <= value <= 2000.0:
            disp_unit = "GPM" if "gpm" in ul else "L/h"
            return CoolingSensor(n, "flow", round(value, 1), disp_unit, source)
        return None

    # Pump or Fan RPM
    if "rpm" in ul or vt == "speed":
        if 0.0 <= value <= 20000.0:
            kind = "pump" if _PUMP_RE.search(n) else "fan"
            return CoolingSensor(n, kind, float(round(value)), "RPM", source)
        return None

    return None


def parse_aquasuite_xml(xml_text: str, source: str = "aquasuite") -> list[CoolingSensor]:
    """Parse an aquasuite Automatic Data Export XML payload (file or shared memory)."""
    cleaned = str(xml_text or "").replace("\x00", "").strip()
    if not cleaned:
        return []
    start = cleaned.find("<LogDataExport")
    end = cleaned.rfind("</LogDataExport>")
    if start != -1 and end != -1:
        cleaned = cleaned[start : end + len("</LogDataExport>")]
    elif start == -1:
        return []

    try:
        root = ET.fromstring(cleaned)
    except ET.ParseError:
        return []

    out: list[CoolingSensor] = []
    for ds in root.findall(".//LogDataSet"):
        name_el = ds.find("name")
        val_el = ds.find("value")
        unit_el = ds.find("unit")
        type_el = ds.find("valueType")
        if name_el is None or val_el is None:
            continue
        val = _parse_locale_float(val_el.text or "")
        if val is None:
            continue
        sensor = _classify_cooling_metric(
            name_el.text or "",
            (unit_el.text if unit_el is not None else "") or "",
            val,
            (type_el.text if type_el is not None else "") or "",
            source=source,
        )
        if sensor is not None:
            out.append(sensor)
    return out


_HWINFO_MAGIC_VALUES = (b"SiWH", b"HWiS")
_HWINFO_HEADER_FMT = "<4sIIqIIIIII"  # 44 bytes, #pragma pack(1)
_HWINFO_HEADER_SIZE = struct.calcsize(_HWINFO_HEADER_FMT)
_HWINFO_READING_TYPE_TEMP = 1
_HWINFO_READING_TYPE_FAN = 3


def _cstr(raw: bytes) -> str:
    return raw.split(b"\x00", 1)[0].decode("latin-1", errors="ignore").strip()


def parse_hwinfo_sm2(raw: bytes, source: str = "HWiNFO") -> list[CoolingSensor]:
    """Parse HWiNFO64 shared memory v2 bytes (`Global\\HWiNFO_SENS_SM2`)."""
    if not raw or len(raw) < _HWINFO_HEADER_SIZE:
        return []
    (
        magic,
        _ver,
        _ver2,
        _last_update,
        sensor_off,
        sensor_size,
        sensor_count,
        entry_off,
        entry_size,
        entry_count,
    ) = struct.unpack_from(_HWINFO_HEADER_FMT, raw, 0)
    if magic not in _HWINFO_MAGIC_VALUES:
        return []
    if sensor_size < 264 or entry_size < 316:
        return []

    sensors_meta: list[str] = []
    for i in range(min(sensor_count, 512)):
        off = sensor_off + i * sensor_size
        if off + 264 > len(raw):
            break
        orig = _cstr(raw[off + 8 : off + 136])
        user = _cstr(raw[off + 136 : off + 264])
        sensors_meta.append(user or orig)

    out: list[CoolingSensor] = []
    for i in range(min(entry_count, 4096)):
        off = entry_off + i * entry_size
        if off + 316 > len(raw):
            break
        r_type, s_idx, _rid = struct.unpack_from("<III", raw, off)
        name_orig = _cstr(raw[off + 12 : off + 140])
        name_user = _cstr(raw[off + 140 : off + 268])
        unit = _cstr(raw[off + 268 : off + 284])
        val = struct.unpack_from("<d", raw, off + 284)[0]
        if val != val or abs(val) == float("inf"):
            continue
        label = name_user or name_orig
        parent = sensors_meta[s_idx] if s_idx < len(sensors_meta) else ""
        full_label = f"{parent} {label}".strip() if parent and parent.lower() not in label.lower() else label
        ul = unit.lower()

        if r_type == _HWINFO_READING_TYPE_FAN:
            if 0.0 <= val <= 20000.0:
                kind = "pump" if _PUMP_RE.search(full_label) else "fan"
                out.append(CoolingSensor(label, kind, float(round(val)), "RPM", source))
        elif r_type == _HWINFO_READING_TYPE_TEMP and _COOLANT_RE.search(full_label):
            if -20.0 <= val <= 120.0:
                out.append(CoolingSensor(label, "coolant", round(val, 1), "°C", source))
        elif ("l/h" in ul or "lph" in ul or "gpm" in ul) or (_FLOW_RE.search(label) and "l/" in ul):
            if 0.0 <= val <= 2000.0:
                out.append(CoolingSensor(label, "flow", round(val, 1), "GPM" if "gpm" in ul else "L/h", source))

    return out


def classify_wmi_sensor(name: str, sensor_type: str, value: float, identifier: str = "", source: str = "LHM") -> Optional[CoolingSensor]:
    """Classify a LibreHardwareMonitor / OpenHardwareMonitor WMI Sensor row."""
    if value != value or abs(value) == float("inf"):
        return None
    st = str(sensor_type or "").strip().lower()
    lbl = str(name or "").strip()
    ident = str(identifier or "").lower()
    if not lbl:
        return None
    if st == "fan":
        if 0.0 <= value <= 20000.0:
            kind = "pump" if _PUMP_RE.search(f"{lbl} {ident}") else "fan"
            return CoolingSensor(lbl, kind, float(round(value)), "RPM", source)
        return None
    if st == "flow":
        if 0.0 <= value <= 2000.0:
            return CoolingSensor(lbl, "flow", round(value, 1), "L/h", source)
        return None
    if st == "temperature" and _COOLANT_RE.search(f"{lbl} {ident}"):
        if -20.0 <= value <= 120.0:
            return CoolingSensor(lbl, "coolant", round(value, 1), "°C", source)
        return None
    return None


# ---------------------------------------------------------------------------
# Win32 Read-Only Shared Memory Helper
# ---------------------------------------------------------------------------
_FILE_MAP_READ = 0x0004
_SYNCHRONIZE = 0x00100000
_WAIT_OBJECT_0 = 0x00000000


def _read_win32_file_mapping(
    name: str,
    max_bytes: int = 1024 * 1024,
    mutex_name: Optional[str] = None,
) -> Optional[bytes]:
    if sys.platform != "win32" or not name:
        return None
    kernel32 = ctypes.WinDLL("kernel32.dll")
    kernel32.OpenFileMappingW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.OpenFileMappingW.restype = ctypes.c_void_p
    kernel32.MapViewOfFile.argtypes = [ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.c_size_t]
    kernel32.MapViewOfFile.restype = ctypes.c_void_p
    kernel32.UnmapViewOfFile.argtypes = [ctypes.c_void_p]
    kernel32.UnmapViewOfFile.restype = wintypes.BOOL
    kernel32.VirtualQuery.argtypes = [ctypes.c_void_p, ctypes.POINTER(_MemoryBasicInformation), ctypes.c_size_t]
    kernel32.VirtualQuery.restype = ctypes.c_size_t
    kernel32.OpenMutexW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.OpenMutexW.restype = ctypes.c_void_p
    kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.ReleaseMutex.argtypes = [ctypes.c_void_p]
    kernel32.ReleaseMutex.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.restype = wintypes.BOOL

    h_map = kernel32.OpenFileMappingW(_FILE_MAP_READ, False, name)
    if not h_map:
        return None

    h_view = None
    h_mutex = None
    mutex_acquired = False
    try:
        h_view = kernel32.MapViewOfFile(h_map, _FILE_MAP_READ, 0, 0, 0)
        if not h_view:
            return None
        mbi = _MemoryBasicInformation()
        if not kernel32.VirtualQuery(h_view, ctypes.byref(mbi), ctypes.sizeof(mbi)):
            return None
        size = min(int(mbi.RegionSize), int(max_bytes))
        if size <= 0:
            return None
        if mutex_name:
            h_mutex = kernel32.OpenMutexW(_SYNCHRONIZE, False, mutex_name)
            if h_mutex:
                rc = kernel32.WaitForSingleObject(h_mutex, 25)
                if rc != _WAIT_OBJECT_0:
                    return None
                mutex_acquired = True
        return ctypes.string_at(h_view, size)
    except Exception:
        return None
    finally:
        if mutex_acquired and h_mutex:
            kernel32.ReleaseMutex(h_mutex)
        if h_mutex:
            kernel32.CloseHandle(h_mutex)
        if h_view:
            kernel32.UnmapViewOfFile(h_view)
        kernel32.CloseHandle(h_map)


# ---------------------------------------------------------------------------
# Summary Formatting & Unified Cooling Reader
# ---------------------------------------------------------------------------
def _fmt_rpm(rpm: float) -> str:
    return f"{int(round(rpm)):,}"


def format_cooling_summary(cooling: CoolingSnapshot) -> str:
    """Return a concise, single-line cooling readout sized for the Compute card."""
    sensors = cooling.sensors
    if not sensors:
        return ""
    coolant = [s for s in sensors if s.kind == "coolant"]
    flow = [s for s in sensors if s.kind == "flow"]
    pumps = [s for s in sensors if s.kind == "pump"]
    fans = [s for s in sensors if s.kind == "fan"]
    parts: list[str] = []

    if coolant:
        parts.append(f"{coolant[0].value:.1f}°C")
    if flow:
        f_val = flow[0].value
        f_txt = f"{f_val:.0f}" if f_val >= 10.0 else f"{f_val:.1f}"
        parts.append(f"{f_txt} {flow[0].unit}")
    if pumps:
        parts.append(f"Pump {_fmt_rpm(pumps[0].value)}")

    if not parts:
        # Air-cooled / GPU-only summary
        gpu_fans = [s for s in fans if _GPU_RE.search(s.name)]
        cpu_fans = [s for s in fans if _CPU_FAN_RE.search(s.name)]
        other_fans = [s for s in fans if s not in gpu_fans and s not in cpu_fans]
        if cpu_fans and gpu_fans:
            parts.append(f"CPU {_fmt_rpm(cpu_fans[0].value)}")
            parts.append(f"GPU {_fmt_rpm(gpu_fans[0].value)} RPM")
        elif other_fans and gpu_fans:
            parts.append(f"Fan {_fmt_rpm(other_fans[0].value)}")
            parts.append(f"GPU {_fmt_rpm(gpu_fans[0].value)} RPM")
        elif gpu_fans:
            gf = gpu_fans[0]
            if gf.value == 0:
                parts.append("GPU Fan 0 RPM")
            elif gf.percent is not None:
                parts.append(f"GPU Fan {_fmt_rpm(gf.value)} RPM · {gf.percent}%")
            else:
                parts.append(f"GPU Fan {_fmt_rpm(gf.value)} RPM")
        elif fans:
            parts.append(f"{fans[0].name} {_fmt_rpm(fans[0].value)} RPM")
    elif len(parts) < 3 and fans:
        parts.append(f"{_fmt_rpm(fans[0].value)} RPM")

    summary = " · ".join(parts)
    if len(summary) > 38:
        summary = " · ".join(parts[:2])
    return summary


def _dedupe_sensors(sensor_groups: Iterable[tuple[str, list[CoolingSensor]]]) -> tuple[tuple[CoolingSensor, ...], tuple[str, ...]]:
    """Merge sensor groups in priority order while avoiding duplicate GPU/Aqua readings."""
    merged: list[CoolingSensor] = []
    sources: list[str] = []
    seen_keys: set[tuple[str, str]] = set()
    has_non_nvml_gpu_fan = False
    has_aquasuite = False

    for src_tag, items in sensor_groups:
        if not items:
            continue
        if src_tag == "Aqua Computer" and has_aquasuite:
            continue
        added_any = False
        for s in items:
            if src_tag == "NVML" and has_non_nvml_gpu_fan and s.kind == "fan":
                continue
            key = (s.kind, re.sub(r"\s+", " ", s.name.strip().lower()))
            if key in seen_keys:
                continue
            seen_keys.add(key)
            merged.append(s)
            added_any = True
            if s.kind == "fan" and _GPU_RE.search(s.name) and src_tag != "NVML":
                has_non_nvml_gpu_fan = True
        if added_any:
            if src_tag == "aquasuite":
                has_aquasuite = True
            if src_tag not in sources:
                sources.append(src_tag)

    merged.sort(key=lambda s: (_KIND_ORDER.get(s.kind, 9), 1 if (s.kind == "fan" and _GPU_RE.search(s.name)) else 0))
    return tuple(merged), tuple(sources)


_DEFAULT_AQUASUITE_SHM_NAMES = (
    "Local\\LogDataExport",
    "Global\\LogDataExport",
    "LogDataExport",
    "Local\\aquasuite",
    "Global\\aquasuite",
    "aquasuite",
)


class CoolingReader:
    """Zero-driver, strictly read-only cooling telemetry aggregator."""

    def __init__(self, aquasuite_export: str = "") -> None:
        self._aquasuite_export = str(aquasuite_export or "").strip()
        self._aqc_hid_absent_until = -120.0
        self._wmi_absent_until = -120.0
        self._wmi_namespace: Optional[str] = None
        self._aquasuite_shm_name: Optional[str] = None
        self._aquasuite_absent_until = -120.0
        self._hwinfo_absent_until = -120.0

    def _read_aquasuite(self) -> list[CoolingSensor]:
        if sys.platform != "win32":
            return []
        now = time.monotonic()
        target = self._aquasuite_export
        if target:
            p = pathlib.Path(target)
            if target.lower().endswith(".xml") or p.is_file():
                try:
                    text = p.read_text(encoding="utf-8", errors="ignore")
                    return parse_aquasuite_xml(text, source="aquasuite")
                except OSError:
                    return []
            raw = _read_win32_file_mapping(target, max_bytes=512 * 1024)
            if raw:
                return parse_aquasuite_xml(raw.decode("utf-8", errors="ignore"), source="aquasuite")
            return []

        if self._aquasuite_shm_name:
            raw = _read_win32_file_mapping(self._aquasuite_shm_name, max_bytes=512 * 1024)
            if raw:
                sensors = parse_aquasuite_xml(raw.decode("utf-8", errors="ignore"), source="aquasuite")
                if sensors:
                    return sensors
            self._aquasuite_shm_name = None

        if now < self._aquasuite_absent_until:
            return []
        for candidate in _DEFAULT_AQUASUITE_SHM_NAMES:
            raw = _read_win32_file_mapping(candidate, max_bytes=512 * 1024)
            if raw:
                sensors = parse_aquasuite_xml(raw.decode("utf-8", errors="ignore"), source="aquasuite")
                if sensors:
                    self._aquasuite_shm_name = candidate
                    return sensors
        self._aquasuite_absent_until = now + 30.0
        return []

    def _read_aquacomputer_hid(self) -> list[CoolingSensor]:
        """Strictly passive read-only HID broadcast listener for Aqua Computer devices."""
        if sys.platform != "win32" or hid is None:
            return []
        now = time.monotonic()
        if now < self._aqc_hid_absent_until:
            return []
        try:
            devices = [d for d in hid.enumerate(AQUACOMPUTER_VID) if d.get("product_id") in AQUACOMPUTER_PIDS]
        except Exception:
            self._aqc_hid_absent_until = now + 30.0
            return []
        if not devices:
            self._aqc_hid_absent_until = now + 30.0
            return []

        sensors: list[CoolingSensor] = []
        for info in devices:
            pid = int(info.get("product_id", 0))
            path = info.get("path")
            if not path:
                continue
            dev = None
            try:
                dev = hid.device()
                dev.open_path(path)
                dev.set_nonblocking(0)
                data = bytes(dev.read(256, timeout_ms=40) or ())
                if data:
                    sensors.extend(parse_aquacomputer_hid_report(pid, data))
            except Exception:
                continue
            finally:
                if dev is not None:
                    try:
                        dev.close()
                    except Exception:
                        pass
        return sensors

    def _read_hwinfo(self) -> list[CoolingSensor]:
        if sys.platform != "win32":
            return []
        now = time.monotonic()
        if now < self._hwinfo_absent_until:
            return []
        raw = _read_win32_file_mapping(
            "Global\\HWiNFO_SENS_SM2",
            max_bytes=2 * 1024 * 1024,
            mutex_name="Global\\HWiNFO_SM2_MUTEX",
        )
        if not raw:
            self._hwinfo_absent_until = now + 30.0
            return []
        return parse_hwinfo_sm2(raw, source="HWiNFO")

    def _read_wmi_monitors(self) -> list[CoolingSensor]:
        if sys.platform != "win32" or comtypes is None:
            return []
        now = time.monotonic()
        if now < self._wmi_absent_until:
            return []
        namespaces = (self._wmi_namespace,) if self._wmi_namespace else (
            "root\\LibreHardwareMonitor",
            "root\\OpenHardwareMonitor",
        )
        comtypes.CoInitialize()
        try:
            locator = comtypes.client.CreateObject("WbemScripting.SWbemLocator", dynamic=True)
            for ns in namespaces:
                try:
                    svc = locator.ConnectServer(".", ns)
                    rows = svc.ExecQuery(
                        "SELECT Name, SensorType, Value, Identifier FROM Sensor "
                        "WHERE SensorType='Fan' OR SensorType='Flow' OR SensorType='Temperature'"
                    )
                    tag = "LHM" if "Libre" in ns else "OHM"
                    out: list[CoolingSensor] = []
                    for row in rows:
                        val = float(row.Value) if row.Value is not None else float("nan")
                        sensor = classify_wmi_sensor(
                            str(row.Name or ""),
                            str(row.SensorType or ""),
                            val,
                            str(row.Identifier or ""),
                            source=tag,
                        )
                        if sensor is not None:
                            out.append(sensor)
                    self._wmi_namespace = ns
                    return out
                except Exception:
                    continue
            self._wmi_namespace = None
            self._wmi_absent_until = now + 60.0
            return []
        except Exception:
            self._wmi_absent_until = now + 60.0
            return []
        finally:
            comtypes.CoUninitialize()

    def set_aquasuite_export(self, value: str) -> None:
        self._aquasuite_export = str(value or "").strip()
        self._aquasuite_shm_name = None
        self._aquasuite_absent_until = -120.0

    def read(
        self,
        *,
        gpu_fan_pct: Optional[int] = None,
        gpu_fan_rpms: tuple[int, ...] = (),
        gpu_fan_source: str = "NVML",
    ) -> CoolingSnapshot:
        """Aggregate read-only cooling telemetry from all active sources."""
        groups: list[tuple[str, list[CoolingSensor]]] = []
        if sys.platform == "win32":
            aq_xml = self._read_aquasuite()
            if aq_xml:
                groups.append(("aquasuite", aq_xml))
            aq_hid = self._read_aquacomputer_hid()
            if aq_hid:
                groups.append(("Aqua Computer", aq_hid))
            hw = self._read_hwinfo()
            if hw:
                groups.append(("HWiNFO", hw))
            wmi = self._read_wmi_monitors()
            if wmi:
                groups.append((wmi[0].source, wmi))

        src_tag = str(gpu_fan_source or "NVML").strip() or "NVML"
        gpu_sensors: list[CoolingSensor] = []
        if gpu_fan_rpms:
            for idx, rpm in enumerate(gpu_fan_rpms):
                label = "GPU Fan" if len(gpu_fan_rpms) == 1 else f"GPU Fan {idx + 1}"
                pct = gpu_fan_pct if gpu_fan_pct is not None else None
                gpu_sensors.append(CoolingSensor(label, "fan", float(rpm), "RPM", src_tag, percent=pct))
        elif gpu_fan_pct is not None:
            gpu_sensors.append(CoolingSensor("GPU Fan", "fan", float(gpu_fan_pct), "%", src_tag, percent=gpu_fan_pct))
        if gpu_sensors:
            groups.append((src_tag, gpu_sensors))

        merged, sources = _dedupe_sensors(groups)
        return CoolingSnapshot(sensors=merged, sources=sources)
