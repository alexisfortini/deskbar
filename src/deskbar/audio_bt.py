from __future__ import annotations

import ctypes
import functools
import json
import logging
import re
import shutil
import subprocess
import sys
import time
import warnings
from ctypes import POINTER, Structure, byref, c_float, c_int, c_uint, c_void_p, c_wchar_p
from dataclasses import dataclass
from typing import List, Optional

if sys.platform == "win32":
    from ctypes import HRESULT
    from ctypes.wintypes import BOOL, DWORD, LPCWSTR, ULONG
    import comtypes
    from comtypes import COMMETHOD, GUID, IUnknown
    from pycaw.constants import CLSID_MMDeviceEnumerator
    from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume, IMMDeviceEnumerator
else:
    HRESULT = BOOL = DWORD = LPCWSTR = ULONG = None  # type: ignore[assignment]
    comtypes = None  # type: ignore[assignment]
    AudioUtilities = IAudioEndpointVolume = IMMDeviceEnumerator = None  # type: ignore[assignment]

PKEY_DEVICE_DESC = "{A45C254E-DF1C-4EFD-8020-67D146A850E0} 2"
PKEY_DEVICE_ENUMERATOR = "{A45C254E-DF1C-4EFD-8020-67D146A850E0} 24"
PKEY_IFACE_FRIENDLY_NAME = "{B3F8FA53-0004-438E-9003-51A46E139BFC} 6"

_GENERIC_ENDPOINT_DESCS = frozenset({
    "speakers",
    "headphones",
    "headset",
    "digital output",
    "line out",
    "output",
    "nvidia output",
    "amd output",
    "realtek digital output",
})

_BT_NAME_SUFFIX_RE = re.compile(
    r"(?:\s*-\s*Find My)?(?:\s+(?:Hands-Free(?:\s+AG\s+Audio)?|Stereo|Avrcp\s+Transport))+$",
    re.IGNORECASE,
)

def com_thread(method):
    """Balance COM initialization on the thread that owns each short-lived object."""
    @functools.wraps(method)
    def wrapped(*args, **kwargs):
        if sys.platform != "win32":
            return method(*args, **kwargs)
        comtypes.CoInitialize()
        try:
            with warnings.catch_warnings():
                warnings.filterwarnings("ignore", message="COMError attempting to get property", category=UserWarning, module="pycaw.utils")
                return method(*args, **kwargs)
        finally:
            comtypes.CoUninitialize()
    return wrapped


if sys.platform == "win32":
    IID_IDeviceTopology = GUID("{2A07407E-6497-4A18-9787-32F79BD0D98F}")
    IID_IPart = GUID("{AE2DE0E4-5BCA-4F2D-AA46-5D13F8FDB3A9}")
    IID_IKsControl = GUID("{28F54685-06FD-11D2-B27A-00A0C9223196}")
    KSPROPSETID_BtAudio = GUID("{7FA06C40-B8F6-4C7E-8556-E8C33A12E54D}")

    KSPROPERTY_ONESHOT_RECONNECT = 0
    KSPROPERTY_ONESHOT_DISCONNECT = 1
    KSPROPERTY_TYPE_GET = 0x00000001

    CLSID_PolicyConfigClient = GUID("{870AF99C-171D-4F9E-AF0D-E63DF40C2BC9}")
    IID_IPolicyConfig = GUID("{F8679F50-850A-41CF-9C72-430F290290C8}")


    class KSPROPERTY(Structure):
        _fields_ = [
            ("Set", GUID),
            ("Id", ULONG),
            ("Flags", ULONG),
        ]


    class IConnector(IUnknown):
        _iid_ = GUID("{9C2C4058-23F5-41DE-877A-DF3AF236A09E}")
        _methods_ = [
            COMMETHOD([], HRESULT, "GetType", (["out"], POINTER(c_uint), "pType")),
            COMMETHOD([], HRESULT, "GetDataFlow", (["out"], POINTER(c_uint), "pFlow")),
            COMMETHOD([], HRESULT, "ConnectTo", (["in"], POINTER(IUnknown), "pConnectTo")),
            COMMETHOD([], HRESULT, "Disconnect"),
            COMMETHOD([], HRESULT, "IsConnected", (["out"], POINTER(c_uint), "pbConnected")),
            COMMETHOD([], HRESULT, "GetConnectedTo", (["out"], POINTER(POINTER(IUnknown)), "ppConTo")),
        ]


    class IDeviceTopology(IUnknown):
        _iid_ = IID_IDeviceTopology
        _methods_ = [
            COMMETHOD([], HRESULT, "GetConnectorCount", (["out"], POINTER(c_uint), "pCount")),
            COMMETHOD([], HRESULT, "GetConnector", (["in"], c_uint, "nIndex"), (["out"], POINTER(POINTER(IConnector)), "ppConnector")),
            COMMETHOD([], HRESULT, "GetSubunitCount", (["out"], POINTER(c_uint), "pCount")),
            COMMETHOD([], HRESULT, "GetSubunit", (["in"], c_uint, "nIndex"), (["out"], POINTER(POINTER(IUnknown)), "ppSubunit")),
            COMMETHOD([], HRESULT, "GetPartById", (["in"], c_uint, "nId"), (["out"], POINTER(POINTER(IUnknown)), "ppPart")),
            COMMETHOD([], HRESULT, "GetDeviceId", (["out"], POINTER(c_wchar_p), "ppwstrDeviceId")),
        ]


    class IPart(IUnknown):
        _iid_ = IID_IPart
        _methods_ = [
            COMMETHOD([], HRESULT, "GetName", (["out"], POINTER(c_void_p), "ppwstrName")),
            COMMETHOD([], HRESULT, "GetLocalId", (["out"], POINTER(c_uint), "pnId")),
            COMMETHOD([], HRESULT, "GetGlobalId", (["out"], POINTER(c_void_p), "ppwstrGlobalId")),
            COMMETHOD([], HRESULT, "GetPartType", (["out"], POINTER(c_uint), "pPartType")),
            COMMETHOD([], HRESULT, "GetSubType", (["out"], POINTER(GUID), "pSubType")),
            COMMETHOD([], HRESULT, "GetControlInterfaceCount", (["out"], POINTER(c_uint), "pCount")),
            COMMETHOD([], HRESULT, "GetControlInterface", (["in"], c_uint, "nIndex"), (["out"], POINTER(POINTER(IUnknown)), "ppInterfaceDesc")),
            COMMETHOD([], HRESULT, "EnumPartsIncoming", (["out"], POINTER(POINTER(IUnknown)), "ppParts")),
            COMMETHOD([], HRESULT, "EnumPartsOutgoing", (["out"], POINTER(POINTER(IUnknown)), "ppParts")),
            COMMETHOD([], HRESULT, "GetTopologyObject", (["out"], POINTER(POINTER(IDeviceTopology)), "ppTopology")),
        ]


    class IKsControl(IUnknown):
        _iid_ = IID_IKsControl
        _methods_ = [
            COMMETHOD(
                [],
                HRESULT,
                "KsProperty",
                (["in"], POINTER(KSPROPERTY), "Property"),
                (["in"], ULONG, "PropertyLength"),
                (["in"], c_void_p, "PropertyData"),
                (["in"], ULONG, "DataLength"),
                (["out"], POINTER(ULONG), "BytesReturned"),
            ),
        ]


    class IPolicyConfig(IUnknown):
        _iid_ = IID_IPolicyConfig
        _methods_ = [
            COMMETHOD([], HRESULT, "GetMixFormat", (["in"], LPCWSTR, "pszDeviceName"), (["out"], POINTER(c_void_p), "ppFormat")),
            COMMETHOD([], HRESULT, "GetDeviceFormat", (["in"], LPCWSTR, "pszDeviceName"), (["in"], c_int, "bDefault"), (["out"], POINTER(c_void_p), "ppFormat")),
            COMMETHOD([], HRESULT, "ResetDeviceFormat", (["in"], LPCWSTR, "pszDeviceName")),
            COMMETHOD([], HRESULT, "SetDeviceFormat", (["in"], LPCWSTR, "pszDeviceName"), (["in"], c_void_p, "pEndpointFormat"), (["in"], c_void_p, "MixFormat")),
            COMMETHOD([], HRESULT, "GetProcessingPeriod", (["in"], LPCWSTR, "pszDeviceName"), (["in"], c_int, "bDefault"), (["out"], POINTER(c_void_p), "pmftDefaultPeriod"), (["out"], POINTER(c_void_p), "pmftMinimumPeriod")),
            COMMETHOD([], HRESULT, "SetProcessingPeriod", (["in"], LPCWSTR, "pszDeviceName"), (["in"], c_void_p, "pmftPeriod")),
            COMMETHOD([], HRESULT, "GetShareMode", (["in"], LPCWSTR, "pszDeviceName"), (["out"], POINTER(c_void_p), "pMode")),
            COMMETHOD([], HRESULT, "SetShareMode", (["in"], LPCWSTR, "pszDeviceName"), (["in"], c_void_p, "mode")),
            COMMETHOD([], HRESULT, "GetPropertyValue", (["in"], LPCWSTR, "pszDeviceName"), (["in"], c_int, "bFxStore"), (["in"], c_void_p, "key"), (["out"], POINTER(c_void_p), "pv")),
            COMMETHOD([], HRESULT, "SetPropertyValue", (["in"], LPCWSTR, "pszDeviceName"), (["in"], c_int, "bFxStore"), (["in"], c_void_p, "key"), (["in"], c_void_p, "pv")),
            COMMETHOD([], HRESULT, "SetDefaultEndpoint", (["in"], LPCWSTR, "pszDeviceName"), (["in"], c_uint, "role")),
            COMMETHOD([], HRESULT, "SetEndpointVisibility", (["in"], LPCWSTR, "pszDeviceName"), (["in"], c_int, "bVisible")),
        ]


@dataclass
class AudioDeviceItem:
    id: str
    name: str
    short_name: str
    is_connected: bool
    is_default: bool
    is_bluetooth: bool
    category: str  # "bluetooth", "output"
    raw_name: str = ""
    bt_group: str = ""


@dataclass
class AppAudioSession:
    name: str
    process_name: str
    volume: int
    muted: bool
    active: bool = True
    exe_path: str = ""


_FRIENDLY_APP_NAMES = {
    "chrome": "Chrome",
    "msedge": "Edge",
    "firefox": "Firefox",
    "brave": "Brave",
    "opera": "Opera",
    "spotify": "Spotify",
    "discord": "Discord",
    "vlc": "VLC",
    "code": "VS Code",
    "obs64": "OBS Studio",
    "obs32": "OBS Studio",
    "steamwebhelper": "Steam",
    "steam": "Steam",
    "teams": "Teams",
    "ms-teams": "Teams",
    "slack": "Slack",
    "zoom": "Zoom",
}


def friendly_app_name(process_name: str) -> str:
    stem = re.sub(r"\.exe$", "", str(process_name or "").strip(), flags=re.IGNORECASE)
    if not stem:
        return "App"
    key = stem.lower()
    if key in _FRIENDLY_APP_NAMES:
        return _FRIENDLY_APP_NAMES[key]
    cleaned = re.sub(r"[_-]+", " ", stem).strip()
    return cleaned.title() if cleaned.islower() or cleaned.isupper() else cleaned


def is_bluetooth_enumerator(enumerator: Optional[str]) -> bool:
    return (enumerator or "").strip().upper().startswith("BTH")


def is_handsfree_endpoint(friendly_name: str, enumerator: Optional[str] = None) -> bool:
    if (enumerator or "").strip().upper() == "BTHHFENUM":
        return True
    return "hands-free" in (friendly_name or "").lower()


def _extract_parenthetical(text: str) -> str:
    match = re.search(r"\(([^()]+)\)\s*$", text.strip())
    return match.group(1).strip() if match else ""


def bluetooth_group_key(iface_name: str, friendly_name: str) -> str:
    base = (iface_name or "").strip() or _extract_parenthetical(friendly_name) or (friendly_name or "").strip()
    while True:
        trimmed = _BT_NAME_SUFFIX_RE.sub("", base).strip()
        if trimmed == base:
            break
        base = trimmed
    return re.sub(r"\s+", " ", base).strip().lower()


def clean_audio_name(
    friendly_name: str,
    device_desc: str = "",
    iface_name: str = "",
    is_bluetooth: bool = False,
) -> str:
    fname = (friendly_name or "").strip()
    desc = (device_desc or "").strip()
    iface = (iface_name or "").strip()

    if is_bluetooth:
        base = iface or _extract_parenthetical(fname) or fname
        while True:
            trimmed = _BT_NAME_SUFFIX_RE.sub("", base).strip()
            if trimmed == base:
                break
            base = trimmed
        return re.sub(r"\s+", " ", base).strip() or fname

    if desc and desc.lower() not in _GENERIC_ENDPOINT_DESCS:
        return desc

    inferred_desc = desc or fname.split("(")[0].strip()
    inferred_iface = iface or _extract_parenthetical(fname)
    if inferred_iface:
        cleaned_iface = inferred_iface
        for noise in (
            "High Definition Audio Device",
            "High Definition Audio",
            "(R) Audio",
            "Audio Device",
        ):
            cleaned_iface = re.sub(re.escape(noise), "", cleaned_iface, flags=re.IGNORECASE)
        cleaned_iface = re.sub(r"^\s*\d+-\s*", "", cleaned_iface)
        cleaned_iface = re.sub(r"\s+", " ", cleaned_iface).strip(" -()")
        if cleaned_iface and inferred_desc and cleaned_iface.lower() != inferred_desc.lower():
            return f"{inferred_desc} ({cleaned_iface})"
    return inferred_desc or fname


def parse_macos_volume_settings(raw: str) -> tuple[Optional[int], Optional[int], bool]:
    """Parse `osascript -e 'get volume settings'` into (output_vol, input_vol, output_muted)."""
    text = str(raw or "")
    out_m = re.search(r"output\s+volume\s*:\s*(\d+|missing value)", text, re.IGNORECASE)
    in_m = re.search(r"input\s+volume\s*:\s*(\d+|missing value)", text, re.IGNORECASE)
    mute_m = re.search(r"output\s+muted\s*:\s*(true|false|missing value)", text, re.IGNORECASE)
    out_vol = int(out_m.group(1)) if out_m and out_m.group(1).isdigit() else None
    in_vol = int(in_m.group(1)) if in_m and in_m.group(1).isdigit() else None
    muted = bool(mute_m and mute_m.group(1).lower() == "true")
    return out_vol, in_vol, muted


def parse_macos_audio_devices(raw_json: str) -> tuple[List[AudioDeviceItem], List[AudioDeviceItem]]:
    """Parse `system_profiler SPAudioDataType -json` into (outputs, inputs)."""
    outputs: List[AudioDeviceItem] = []
    inputs: List[AudioDeviceItem] = []
    try:
        payload = json.loads(raw_json or "{}")
    except (ValueError, TypeError):
        return outputs, inputs
    groups = payload.get("SPAudioDataType") or []
    for grp in groups:
        for dev in grp.get("_items") or []:
            name = str(dev.get("_name") or "").strip()
            if not name:
                continue
            transport = str(dev.get("coreaudio_device_transport") or "").lower()
            is_bt = "bluetooth" in transport
            out_ch = int(dev.get("coreaudio_device_output") or 0)
            in_ch = int(dev.get("coreaudio_device_input") or 0)
            is_def_out = str(dev.get("coreaudio_default_audio_output_device") or "").lower() == "spaudio_yes"
            is_def_in = str(dev.get("coreaudio_default_audio_input_device") or "").lower() == "spaudio_yes"
            if out_ch > 0:
                outputs.append(
                    AudioDeviceItem(
                        id=f"mac-out:{name}",
                        name=name,
                        short_name=name,
                        is_connected=True,
                        is_default=is_def_out,
                        is_bluetooth=is_bt,
                        category="bluetooth" if is_bt else "output",
                        raw_name=name,
                    )
                )
            if in_ch > 0:
                inputs.append(
                    AudioDeviceItem(
                        id=f"mac-in:{name}",
                        name=name,
                        short_name=name,
                        is_connected=True,
                        is_default=is_def_in,
                        is_bluetooth=is_bt,
                        category="input",
                        raw_name=name,
                    )
                )
    outputs.sort(key=lambda x: (not x.is_default, not x.is_connected, not x.is_bluetooth, x.name.lower()))
    inputs.sort(key=lambda x: (not x.is_default, x.name.lower()))
    return outputs, inputs


_MAC_BT_AUDIO_MINOR_TYPES = ("headphone", "headset", "speaker", "earbud", "audio", "handsfree")
_MAC_BT_AUDIO_NAME_HINTS = ("airpods", "beats", "buds", "sony", "bose", "sennheiser", "jabra", "jbl", "homepod")


def parse_macos_bluetooth_audio(raw_json: str) -> list[tuple[str, str, bool]]:
    """Parse `system_profiler SPBluetoothDataType -json` into (name, mac_addr, is_connected) audio entries."""
    results: list[tuple[str, str, bool]] = []
    seen_addrs: set[str] = set()
    try:
        payload = json.loads(raw_json or "{}")
    except (ValueError, TypeError):
        return results
    for block in payload.get("SPBluetoothDataType") or []:
        for key, connected in (("device_connected", True), ("device_not_connected", False)):
            entries = block.get(key) or []
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                for name, props in entry.items():
                    if not isinstance(props, dict):
                        continue
                    addr = str(props.get("device_address") or "").strip()
                    if not addr or addr.lower() in seen_addrs:
                        continue
                    minor = str(props.get("device_minorType") or "").lower()
                    name_low = str(name or "").lower()
                    is_audio = any(tok in minor for tok in _MAC_BT_AUDIO_MINOR_TYPES) or (
                        not minor and any(tok in name_low for tok in _MAC_BT_AUDIO_NAME_HINTS)
                    )
                    if not is_audio:
                        continue
                    seen_addrs.add(addr.lower())
                    results.append((str(name).strip(), addr, connected))
    return results


def _fourcc(code: str) -> int:
    b = code.encode("ascii")
    return (b[0] << 24) | (b[1] << 16) | (b[2] << 8) | b[3]


class _AudioObjectPropertyAddress(Structure):
    _fields_ = [
        ("mSelector", c_uint),
        ("mScope", c_uint),
        ("mElement", c_uint),
    ]


_MAC_CA = None
_MAC_CA_CF = None


def _mac_coreaudio():
    global _MAC_CA, _MAC_CA_CF
    if _MAC_CA is not None and _MAC_CA_CF is not None:
        return _MAC_CA, _MAC_CA_CF
    ca = ctypes.CDLL("/System/Library/Frameworks/CoreAudio.framework/CoreAudio")
    cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    ca.AudioObjectGetPropertyDataSize.argtypes = [
        c_uint,
        POINTER(_AudioObjectPropertyAddress),
        c_uint,
        c_void_p,
        POINTER(c_uint),
    ]
    ca.AudioObjectGetPropertyDataSize.restype = c_int
    ca.AudioObjectGetPropertyData.argtypes = [
        c_uint,
        POINTER(_AudioObjectPropertyAddress),
        c_uint,
        c_void_p,
        POINTER(c_uint),
        c_void_p,
    ]
    ca.AudioObjectGetPropertyData.restype = c_int
    ca.AudioObjectSetPropertyData.argtypes = [
        c_uint,
        POINTER(_AudioObjectPropertyAddress),
        c_uint,
        c_void_p,
        c_uint,
        c_void_p,
    ]
    ca.AudioObjectSetPropertyData.restype = c_int
    cf.CFStringGetCString.argtypes = [c_void_p, ctypes.c_char_p, ctypes.c_long, c_uint]
    cf.CFStringGetCString.restype = ctypes.c_bool
    cf.CFRelease.argtypes = [c_void_p]
    _MAC_CA, _MAC_CA_CF = ca, cf
    return ca, cf


def _mac_coreaudio_list_device_ids() -> list[tuple[int, str, int, int]]:
    """Return `(device_id, name, out_streams, in_streams)` using CoreAudio directly."""
    ca, cf = _mac_coreaudio()
    k_sys = c_uint(1)
    k_glob = _fourcc("glob")
    k_out = _fourcc("outp")
    k_in = _fourcc("inpt")
    k_devs = _fourcc("dev#")
    k_name = _fourcc("lnam")
    k_stm = _fourcc("stm#")
    addr = _AudioObjectPropertyAddress(k_devs, k_glob, 0)
    sz = c_uint(0)
    if ca.AudioObjectGetPropertyDataSize(k_sys, byref(addr), 0, None, byref(sz)) != 0 or sz.value < 4:
        return []
    count = sz.value // 4
    arr = (c_uint * count)()
    if ca.AudioObjectGetPropertyData(k_sys, byref(addr), 0, None, byref(sz), arr) != 0:
        return []
    results: list[tuple[int, str, int, int]] = []
    for i in range(count):
        dev_id = int(arr[i])
        a_name = _AudioObjectPropertyAddress(k_name, k_glob, 0)
        cfstr = c_void_p(0)
        nsz = c_uint(ctypes.sizeof(c_void_p))
        name = ""
        if ca.AudioObjectGetPropertyData(c_uint(dev_id), byref(a_name), 0, None, byref(nsz), byref(cfstr)) == 0 and cfstr.value:
            buf = ctypes.create_string_buffer(256)
            if cf.CFStringGetCString(cfstr, buf, 256, 0x08000100):
                name = buf.value.decode("utf-8", errors="replace").strip()
            cf.CFRelease(cfstr)
        out_sz = c_uint(0)
        in_sz = c_uint(0)
        ca.AudioObjectGetPropertyDataSize(c_uint(dev_id), byref(_AudioObjectPropertyAddress(k_stm, k_out, 0)), 0, None, byref(out_sz))
        ca.AudioObjectGetPropertyDataSize(c_uint(dev_id), byref(_AudioObjectPropertyAddress(k_stm, k_in, 0)), 0, None, byref(in_sz))
        results.append((dev_id, name, out_sz.value // 4, in_sz.value // 4))
    return results


def _mac_coreaudio_set_default(name: str, is_input: bool = False) -> bool:
    """Switch the default macOS audio output or input device via CoreAudio directly."""
    target = str(name or "").strip()
    if not target:
        return False
    try:
        devices = _mac_coreaudio_list_device_ids()
    except Exception:
        return False
    candidates = [d for d in devices if (d[3] > 0 if is_input else d[2] > 0)]
    match = next((d for d in candidates if d[1] == target), None)
    if match is None:
        match = next((d for d in candidates if d[1].lower() == target.lower()), None)
    if match is None:
        return False
    try:
        ca, _ = _mac_coreaudio()
        k_sys = c_uint(1)
        k_glob = _fourcc("glob")
        dev_id = c_uint(match[0])
        sel = _fourcc("dIn ") if is_input else _fourcc("dOut")
        addr = _AudioObjectPropertyAddress(sel, k_glob, 0)
        rc = ca.AudioObjectSetPropertyData(k_sys, byref(addr), 0, None, ctypes.sizeof(dev_id), byref(dev_id))
        if rc != 0:
            return False
        if not is_input:
            # Best-effort match system alert output device too.
            sys_addr = _AudioObjectPropertyAddress(_fourcc("sOut"), k_glob, 0)
            ca.AudioObjectSetPropertyData(k_sys, byref(sys_addr), 0, None, ctypes.sizeof(dev_id), byref(dev_id))
        return True
    except Exception:
        return False


class AudioBluetoothManager:
    """Manages instant Bluetooth audio Connect/Disconnect, Default Output switching, and Master Volume."""

    _mac_audio_cache: Optional[tuple[List[AudioDeviceItem], List[AudioDeviceItem]]] = None
    _mac_audio_cache_at: float = -60.0
    _mac_prev_input_vol: int = 100

    def __init__(self) -> None:
        self._mac_bt_addresses: dict[str, str] = {}

    def _macos_volume_settings(self) -> tuple[Optional[int], Optional[int], bool]:
        try:
            res = subprocess.run(
                ["osascript", "-e", "get volume settings"],
                capture_output=True,
                text=True,
                timeout=3,
            )
            if res.returncode != 0:
                return None, None, False
            return parse_macos_volume_settings(res.stdout)
        except Exception:
            return None, None, False

    def _macos_devices(self, force: bool = False) -> tuple[List[AudioDeviceItem], List[AudioDeviceItem]]:
        now = time.monotonic()
        if not force and self._mac_audio_cache is not None and (now - self._mac_audio_cache_at) < 15.0:
            return self._mac_audio_cache
        try:
            res = subprocess.run(
                ["system_profiler", "SPAudioDataType", "-json"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            outs, ins = parse_macos_audio_devices(res.stdout) if res.returncode == 0 else ([], [])
        except Exception:
            outs, ins = [], []
        try:
            bt_res = subprocess.run(
                ["system_profiler", "SPBluetoothDataType", "-json"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            if bt_res.returncode == 0:
                bt_items = parse_macos_bluetooth_audio(bt_res.stdout)
                addr_map = dict(getattr(self, "_mac_bt_addresses", {}))
                existing_names = {d.name.lower() for d in outs}
                for name, addr, is_conn in bt_items:
                    addr_map[name.lower()] = addr
                    if not is_conn and name.lower() not in existing_names:
                        outs.append(
                            AudioDeviceItem(
                                id=f"mac-bt:{addr}",
                                name=name,
                                short_name=name,
                                is_connected=False,
                                is_default=False,
                                is_bluetooth=True,
                                category="bluetooth",
                                raw_name=name,
                                bt_group=addr.lower(),
                            )
                        )
                        existing_names.add(name.lower())
                self._mac_bt_addresses = addr_map
                outs.sort(key=lambda x: (not x.is_default, not x.is_connected, not x.is_bluetooth, x.name.lower()))
        except Exception:
            pass
        parsed = (outs, ins)
        self._mac_audio_cache = parsed
        self._mac_audio_cache_at = now
        return parsed

    @com_thread
    def get_default_output_id(self) -> Optional[str]:
        if sys.platform == "darwin":
            outs, _ = self._macos_devices()
            d = next((x for x in outs if x.is_default), None)
            return d.id if d else None
        try:
            enum = comtypes.CoCreateInstance(CLSID_MMDeviceEnumerator, IMMDeviceEnumerator, comtypes.CLSCTX_INPROC_SERVER)
            default_dev = enum.GetDefaultAudioEndpoint(0, 0)  # eRender, eConsole
            return default_dev.GetId()
        except Exception:
            return None

    @com_thread
    def list_audio_devices(self) -> List[AudioDeviceItem]:
        if sys.platform == "darwin":
            outs, _ = self._macos_devices()
            return list(outs)
        items: List[AudioDeviceItem] = []
        try:
            default_id = self.get_default_output_id()
            bt_by_group: dict[str, AudioDeviceItem] = {}

            for dev in AudioUtilities.GetAllDevices(data_flow=0):
                fname = dev.FriendlyName or ""
                if not fname or not dev.id.startswith("{0.0.0."):
                    # Only include playback (eRender = {0.0.0.00000000}) endpoints
                    continue
                state_str = str(dev.state)
                is_active = "Active" in state_str
                is_unplugged = "Unplugged" in state_str
                if not is_active and not is_unplugged:
                    continue

                props = getattr(dev, "properties", None) or {}
                enum_name = props.get(PKEY_DEVICE_ENUMERATOR)
                desc = props.get(PKEY_DEVICE_DESC) or ""
                iface = props.get(PKEY_IFACE_FRIENDLY_NAME) or ""

                is_bt = is_bluetooth_enumerator(enum_name)
                if is_bt:
                    if is_handsfree_endpoint(fname, enum_name):
                        continue
                    group = bluetooth_group_key(iface, fname)
                    display_name = clean_audio_name(fname, desc, iface, is_bluetooth=True)
                    item = AudioDeviceItem(
                        id=dev.id,
                        name=display_name,
                        short_name=display_name,
                        is_connected=is_active,
                        is_default=(dev.id == default_id),
                        is_bluetooth=True,
                        category="bluetooth",
                        raw_name=fname,
                        bt_group=group,
                    )
                    existing = bt_by_group.get(group)
                    if existing is None or (item.is_connected and not existing.is_connected) or (item.is_default and not existing.is_default):
                        bt_by_group[group] = item
                elif is_active:
                    display_name = clean_audio_name(fname, desc, iface, is_bluetooth=False)
                    items.append(
                        AudioDeviceItem(
                            id=dev.id,
                            name=display_name,
                            short_name=display_name,
                            is_connected=True,
                            is_default=(dev.id == default_id),
                            is_bluetooth=False,
                            category="output",
                            raw_name=fname,
                            bt_group="",
                        )
                    )

            items.extend(bt_by_group.values())
        except Exception:
            pass

        items.sort(key=lambda x: (not x.is_default, not x.is_connected, not x.is_bluetooth, x.name.lower()))
        return items

    @com_thread
    def set_default_endpoint(self, device_id: str) -> bool:
        if sys.platform == "darwin":
            is_input = device_id.startswith("mac-in:")
            name = device_id.split(":", 1)[1] if ":" in device_id else device_id
            if _mac_coreaudio_set_default(name, is_input=is_input):
                self._mac_audio_cache_at = -60.0
                return True
            if not shutil.which("SwitchAudioSource"):
                return False
            cmd = ["SwitchAudioSource", "-t", "input" if is_input else "output", "-s", name]
            try:
                res = subprocess.run(cmd, capture_output=True, timeout=5)
                if res.returncode == 0:
                    self._mac_audio_cache_at = -60.0
                    return True
            except Exception:
                pass
            return False
        try:
            policy = comtypes.CoCreateInstance(CLSID_PolicyConfigClient, IPolicyConfig, comtypes.CLSCTX_ALL)
            for role in (0, 1, 2):  # eConsole, eMultimedia, eCommunications
                policy.SetDefaultEndpoint(device_id, role)
            return True
        except Exception:
            return False

    @com_thread
    def toggle_bluetooth_device(self, device_id: str, connect: bool) -> bool:
        """
        Triggers native Windows CoreAudio KSPROPERTY_ONESHOT_RECONNECT / DISCONNECT
        on all matching Bluetooth endpoints (A2DP + HFP) and sets as default output when connecting.
        """
        if sys.platform == "darwin":
            if not shutil.which("blueutil"):
                return False
            addr = ""
            target_name = ""
            if device_id.startswith("mac-bt:"):
                addr = device_id.split(":", 1)[1].strip()
            else:
                target_name = device_id.split(":", 1)[1].strip() if ":" in device_id else device_id.strip()
                addr_map = getattr(self, "_mac_bt_addresses", {})
                addr = addr_map.get(target_name.lower(), "")
                if not addr:
                    self._macos_devices(force=True)
                    addr = getattr(self, "_mac_bt_addresses", {}).get(target_name.lower(), "")
            if not addr:
                return False
            try:
                res = subprocess.run(
                    ["blueutil", "--connect" if connect else "--disconnect", addr],
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
            except Exception:
                return False
            if res.returncode != 0:
                return False
            self._mac_audio_cache_at = -60.0
            if connect:
                if not target_name:
                    target_name = next((k for k, v in getattr(self, "_mac_bt_addresses", {}).items() if v.lower() == addr.lower()), "")
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline:
                    outs, _ = self._macos_devices(force=True)
                    matched = next(
                        (d for d in outs if d.is_connected and d.is_bluetooth and (not target_name or d.name.lower() == target_name.lower())),
                        None,
                    )
                    if matched is not None:
                        self.set_default_endpoint(matched.id)
                        return True
                    time.sleep(0.4)
            return True
        if sys.platform != "win32":
            return False
        try:
            enum = comtypes.CoCreateInstance(CLSID_MMDeviceEnumerator, IMMDeviceEnumerator, comtypes.CLSCTX_INPROC_SERVER)
            prop_id = KSPROPERTY_ONESHOT_RECONNECT if connect else KSPROPERTY_ONESHOT_DISCONNECT
            prop = KSPROPERTY(Set=KSPROPSETID_BtAudio, Id=prop_id, Flags=KSPROPERTY_TYPE_GET)

            all_devices = list(AudioUtilities.GetAllDevices())
            target_group = ""
            for dev in all_devices:
                if dev.id == device_id:
                    props = getattr(dev, "properties", None) or {}
                    target_group = bluetooth_group_key(
                        props.get(PKEY_IFACE_FRIENDLY_NAME) or "",
                        dev.FriendlyName or "",
                    )
                    break

            matched_render_id: Optional[str] = None
            success = False

            for dev in all_devices:
                fname = dev.FriendlyName or ""
                props = getattr(dev, "properties", None) or {}
                enum_name = props.get(PKEY_DEVICE_ENUMERATOR)
                iface = props.get(PKEY_IFACE_FRIENDLY_NAME) or ""

                match = dev.id == device_id
                if not match and target_group and is_bluetooth_enumerator(enum_name):
                    match = bluetooth_group_key(iface, fname) == target_group
                if not match:
                    continue

                if dev.id.startswith("{0.0.0.") and not is_handsfree_endpoint(fname, enum_name):
                    matched_render_id = dev.id

                try:
                    topo = dev._dev.Activate(IID_IDeviceTopology, comtypes.CLSCTX_ALL, None).QueryInterface(IDeviceTopology)
                    conn_to = topo.GetConnector(0).GetConnectedTo()
                    filter_topo = conn_to.QueryInterface(IPart).GetTopologyObject()
                    filter_id = filter_topo.GetDeviceId()
                    filter_dev = enum.GetDevice(filter_id)
                    ks_unk = filter_dev.Activate(IID_IKsControl, comtypes.CLSCTX_ALL, None)
                    ks = ks_unk.QueryInterface(IKsControl)
                    ks.KsProperty(byref(prop), ctypes.sizeof(prop), None, 0)
                    success = True
                except Exception:
                    pass

            if not success:
                return False

            # Reconnection is asynchronous. Routing before the endpoint is active
            # often fails even when the Bluetooth request was accepted.
            deadline = time.monotonic() + 8.0
            while matched_render_id and time.monotonic() < deadline:
                matches = [
                    d for d in self.list_audio_devices()
                    if d.id == matched_render_id or (target_group and d.bt_group == target_group)
                ]
                active = next((d for d in matches if d.is_connected), None)
                if connect and active:
                    return self.set_default_endpoint(active.id)
                if not connect and matches and active is None:
                    return True
                time.sleep(0.25)
            return False
        except Exception:
            return False

    @com_thread
    def get_master_volume(self) -> tuple[Optional[int], bool]:
        """Returns (volume_0_to_100, is_muted)."""
        if sys.platform == "darwin":
            out_vol, _, muted = self._macos_volume_settings()
            return out_vol, muted
        try:
            speakers = AudioUtilities.GetSpeakers()
            volume = speakers.EndpointVolume
            scalar = volume.GetMasterVolumeLevelScalar()
            muted = bool(volume.GetMute())
            return int(round(scalar * 100)), muted
        except Exception:
            return None, False

    @com_thread
    def set_master_volume(self, level_0_to_100: int) -> bool:
        if sys.platform == "darwin":
            val = max(0, min(100, int(level_0_to_100)))
            try:
                res = subprocess.run(
                    ["osascript", "-e", f"set volume output volume {val}"],
                    capture_output=True,
                    timeout=3,
                )
                return res.returncode == 0
            except Exception:
                return False
        try:
            speakers = AudioUtilities.GetSpeakers()
            volume = speakers.EndpointVolume
            scalar = max(0.0, min(1.0, level_0_to_100 / 100.0))
            volume.SetMasterVolumeLevelScalar(scalar, None)
            return True
        except Exception:
            logging.getLogger(__name__).exception("Could not change master volume")
            return False

    @com_thread
    def toggle_mute(self) -> Optional[bool]:
        if sys.platform == "darwin":
            _, _, muted = self._macos_volume_settings()
            new_mute = not muted
            flag = "with" if new_mute else "without"
            try:
                res = subprocess.run(
                    ["osascript", "-e", f"set volume {flag} output muted"],
                    capture_output=True,
                    timeout=3,
                )
                return new_mute if res.returncode == 0 else None
            except Exception:
                return None
        try:
            speakers = AudioUtilities.GetSpeakers()
            volume = speakers.EndpointVolume
            new_mute = not bool(volume.GetMute())
            volume.SetMute(1 if new_mute else 0, None)
            return new_mute
        except Exception:
            return None

    @com_thread
    def get_default_input_id(self) -> Optional[str]:
        if sys.platform == "darwin":
            _, ins = self._macos_devices()
            d = next((x for x in ins if x.is_default), None)
            return d.id if d else None
        try:
            enum = comtypes.CoCreateInstance(CLSID_MMDeviceEnumerator, IMMDeviceEnumerator, comtypes.CLSCTX_INPROC_SERVER)
            default_dev = enum.GetDefaultAudioEndpoint(1, 0)  # eCapture, eConsole
            return default_dev.GetId()
        except Exception:
            return None

    @com_thread
    def list_input_devices(self) -> List[AudioDeviceItem]:
        if sys.platform == "darwin":
            _, ins = self._macos_devices()
            return list(ins)
        items: List[AudioDeviceItem] = []
        try:
            default_id = self.get_default_input_id()
            for dev in AudioUtilities.GetAllDevices(data_flow=1):
                fname = dev.FriendlyName or ""
                if not fname or not dev.id.startswith("{0.0.1."):
                    continue
                if "Active" not in str(dev.state):
                    continue
                props = getattr(dev, "properties", None) or {}
                enum_name = props.get(PKEY_DEVICE_ENUMERATOR)
                desc = props.get(PKEY_DEVICE_DESC) or ""
                iface = props.get(PKEY_IFACE_FRIENDLY_NAME) or ""
                is_bt = is_bluetooth_enumerator(enum_name)
                display_name = clean_audio_name(fname, desc, iface, is_bluetooth=is_bt)
                items.append(
                    AudioDeviceItem(
                        id=dev.id,
                        name=display_name,
                        short_name=display_name,
                        is_connected=True,
                        is_default=(dev.id == default_id),
                        is_bluetooth=is_bt,
                        category="input",
                        raw_name=fname,
                        bt_group="",
                    )
                )
        except Exception:
            pass
        items.sort(key=lambda x: (not x.is_default, x.name.lower()))
        return items

    @com_thread
    def get_mic_mute(self) -> Optional[bool]:
        if sys.platform == "darwin":
            _, in_vol, _ = self._macos_volume_settings()
            if in_vol is None:
                return None
            if in_vol > 0:
                self._mac_prev_input_vol = in_vol
            return in_vol == 0
        try:
            enum = comtypes.CoCreateInstance(CLSID_MMDeviceEnumerator, IMMDeviceEnumerator, comtypes.CLSCTX_INPROC_SERVER)
            mic = enum.GetDefaultAudioEndpoint(1, 0)  # eCapture, eConsole
            iface = mic.Activate(IAudioEndpointVolume._iid_, comtypes.CLSCTX_ALL, None)
            vol = ctypes.cast(iface, ctypes.POINTER(IAudioEndpointVolume))
            return bool(vol.GetMute())
        except Exception:
            return None

    @com_thread
    def toggle_mic_mute(self) -> Optional[bool]:
        if sys.platform == "darwin":
            _, in_vol, _ = self._macos_volume_settings()
            if in_vol is None:
                return None
            if in_vol > 0:
                self._mac_prev_input_vol = in_vol
                target, new_muted = 0, True
            else:
                target, new_muted = max(1, min(100, int(self._mac_prev_input_vol or 100))), False
            try:
                res = subprocess.run(
                    ["osascript", "-e", f"set volume input volume {target}"],
                    capture_output=True,
                    timeout=3,
                )
                return new_muted if res.returncode == 0 else None
            except Exception:
                return None
        try:
            enum = comtypes.CoCreateInstance(CLSID_MMDeviceEnumerator, IMMDeviceEnumerator, comtypes.CLSCTX_INPROC_SERVER)
            mic = enum.GetDefaultAudioEndpoint(1, 0)  # eCapture, eConsole
            iface = mic.Activate(IAudioEndpointVolume._iid_, comtypes.CLSCTX_ALL, None)
            vol = ctypes.cast(iface, ctypes.POINTER(IAudioEndpointVolume))
            new_mute = not bool(vol.GetMute())
            vol.SetMute(1 if new_mute else 0, None)
            return new_mute
        except Exception:
            return None

    @com_thread
    def list_app_sessions(self) -> List[AppAudioSession]:
        if sys.platform != "win32":
            return []
        grouped: dict[str, dict] = {}
        try:
            for session in AudioUtilities.GetAllSessions():
                proc = getattr(session, "Process", None)
                simple = getattr(session, "SimpleAudioVolume", None)
                if proc is None or simple is None:
                    continue
                try:
                    raw_name = proc.name()
                except Exception:
                    continue
                key = str(raw_name or "").strip().lower()
                if not key:
                    continue
                try:
                    exe_path = str(proc.exe() or "")
                except Exception:
                    exe_path = ""
                try:
                    vol_pct = max(0, min(100, int(round(simple.GetMasterVolume() * 100.0))))
                    muted = bool(simple.GetMute())
                    active = int(getattr(session, "State", 0) or 0) == 1
                except Exception:
                    continue
                entry = grouped.get(key)
                if entry is None:
                    grouped[key] = {
                        "process_name": key,
                        "name": friendly_app_name(raw_name),
                        "vols": [vol_pct],
                        "muted": [muted],
                        "active": active,
                        "exe_path": exe_path,
                    }
                else:
                    entry["vols"].append(vol_pct)
                    entry["muted"].append(muted)
                    entry["active"] = entry["active"] or active
                    if not entry["exe_path"] and exe_path:
                        entry["exe_path"] = exe_path
        except Exception:
            return []

        items = [
            AppAudioSession(
                name=e["name"],
                process_name=e["process_name"],
                volume=int(round(sum(e["vols"]) / len(e["vols"]))),
                muted=all(e["muted"]),
                active=bool(e["active"]),
                exe_path=e["exe_path"],
            )
            for e in grouped.values()
        ]
        items.sort(key=lambda s: (not s.active, s.name.lower()))
        return items[:6]

    @com_thread
    def set_app_volume(self, process_name: str, level_0_to_100: int) -> bool:
        if sys.platform != "win32":
            return False
        target = str(process_name or "").strip().lower()
        if not target:
            return False
        scalar = max(0.0, min(1.0, float(level_0_to_100) / 100.0))
        updated = False
        try:
            for session in AudioUtilities.GetAllSessions():
                proc = getattr(session, "Process", None)
                simple = getattr(session, "SimpleAudioVolume", None)
                if proc is None or simple is None:
                    continue
                try:
                    if (proc.name() or "").strip().lower() == target:
                        simple.SetMasterVolume(scalar, None)
                        updated = True
                except Exception:
                    continue
        except Exception:
            return False
        return updated

    @com_thread
    def toggle_app_mute(self, process_name: str) -> Optional[bool]:
        if sys.platform != "win32":
            return None
        target = str(process_name or "").strip().lower()
        if not target:
            return None
        matches = []
        try:
            for session in AudioUtilities.GetAllSessions():
                proc = getattr(session, "Process", None)
                simple = getattr(session, "SimpleAudioVolume", None)
                if proc is None or simple is None:
                    continue
                try:
                    if (proc.name() or "").strip().lower() == target:
                        matches.append(simple)
                except Exception:
                    continue
            if not matches:
                return None
            new_mute = not all(bool(s.GetMute()) for s in matches)
            for simple in matches:
                simple.SetMute(1 if new_mute else 0, None)
            return new_mute
        except Exception:
            return None
