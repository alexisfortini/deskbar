"""Local adapter status, sampled traffic, and explicit Windows route preference."""
from __future__ import annotations

import base64
import ctypes
from ctypes import wintypes
import json
import subprocess
import sys
import time
import threading
import xml.etree.ElementTree as ET
from dataclasses import dataclass

import psutil


class _NetGUID(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_uint32),
        ("Data2", ctypes.c_uint16),
        ("Data3", ctypes.c_uint16),
        ("Data4", ctypes.c_uint8 * 8),
    ]


class _MIB_IF_ROW2(ctypes.Structure):
    _fields_ = [
        ("InterfaceLuid", ctypes.c_uint64),
        ("InterfaceIndex", wintypes.ULONG),
        ("InterfaceGuid", _NetGUID),
        ("Alias", ctypes.c_wchar * 257),
        ("Description", ctypes.c_wchar * 257),
        ("PhysicalAddressLength", wintypes.ULONG),
        ("PhysicalAddress", ctypes.c_uint8 * 32),
        ("PermanentPhysicalAddress", ctypes.c_uint8 * 32),
        ("Mtu", wintypes.ULONG),
        ("Type", wintypes.ULONG),
        ("TunnelType", ctypes.c_int),
        ("MediaType", ctypes.c_int),
        ("PhysicalMediumType", ctypes.c_int),
        ("AccessType", ctypes.c_int),
        ("DirectionType", ctypes.c_int),
        ("InterfaceAndOperStatusFlags", ctypes.c_uint8),
        ("OperStatus", ctypes.c_int),
        ("AdminStatus", ctypes.c_int),
        ("MediaConnectState", ctypes.c_int),
        ("NetworkGuid", _NetGUID),
        ("ConnectionType", ctypes.c_int),
        ("TransmitLinkSpeed", ctypes.c_uint64),
        ("ReceiveLinkSpeed", ctypes.c_uint64),
        ("InOctets", ctypes.c_uint64),
        ("InUcastPkts", ctypes.c_uint64),
        ("InNUcastPkts", ctypes.c_uint64),
        ("InDiscards", ctypes.c_uint64),
        ("InErrors", ctypes.c_uint64),
        ("InUnknownProtos", ctypes.c_uint64),
        ("InUcastOctets", ctypes.c_uint64),
        ("InMulticastOctets", ctypes.c_uint64),
        ("InBroadcastOctets", ctypes.c_uint64),
        ("OutOctets", ctypes.c_uint64),
        ("OutUcastPkts", ctypes.c_uint64),
        ("OutNUcastPkts", ctypes.c_uint64),
        ("OutDiscards", ctypes.c_uint64),
        ("OutErrors", ctypes.c_uint64),
        ("OutUcastOctets", ctypes.c_uint64),
        ("OutMulticastOctets", ctypes.c_uint64),
        ("OutBroadcastOctets", ctypes.c_uint64),
        ("OutQLen", ctypes.c_uint64),
    ]


class _MIB_IF_TABLE2(ctypes.Structure):
    _fields_ = [("NumEntries", wintypes.ULONG), ("Table", _MIB_IF_ROW2 * 1)]


def format_link_speed(bits_per_second: int) -> str:
    bps = max(0, int(bits_per_second or 0))
    if bps <= 0:
        return "0 bps"
    if bps >= 1_000_000_000:
        gbps = bps / 1_000_000_000.0
        rounded = round(gbps, 1)
        return f"{int(rounded)} Gbps" if rounded == int(rounded) else f"{rounded:.1f} Gbps"
    if bps >= 1_000_000:
        return f"{round(bps / 1_000_000.0)} Mbps"
    return f"{round(bps / 1_000.0)} Kbps"


def _native_list_adapters() -> list["Adapter"]:
    if sys.platform != "win32":
        raise OSError("Native Win32 network enumeration is only available on Windows")
    iphlpapi = ctypes.WinDLL("iphlpapi", use_last_error=True)
    iphlpapi.GetBestInterface.argtypes = [ctypes.c_uint32, ctypes.POINTER(wintypes.DWORD)]
    iphlpapi.GetBestInterface.restype = wintypes.DWORD
    iphlpapi.GetIfTable2.argtypes = [ctypes.POINTER(ctypes.POINTER(_MIB_IF_TABLE2))]
    iphlpapi.GetIfTable2.restype = wintypes.DWORD
    iphlpapi.FreeMibTable.argtypes = [ctypes.c_void_p]
    iphlpapi.FreeMibTable.restype = None

    best_idx = wintypes.DWORD()
    rc = iphlpapi.GetBestInterface(ctypes.c_uint32(0x08080808), ctypes.byref(best_idx))
    best = int(best_idx.value) if rc == 0 else -1

    table_ptr = ctypes.POINTER(_MIB_IF_TABLE2)()
    err = iphlpapi.GetIfTable2(ctypes.byref(table_ptr))
    if err != 0 or not table_ptr:
        raise OSError(f"GetIfTable2 failed ({err})")
    adapters: list[Adapter] = []
    try:
        count = int(table_ptr.contents.NumEntries)
        if count <= 0:
            return []
        rows = ctypes.cast(
            ctypes.addressof(table_ptr.contents.Table),
            ctypes.POINTER(_MIB_IF_ROW2 * count),
        ).contents
        for row in rows:
            hw = bool(row.InterfaceAndOperStatusFlags & 0x01)
            filt = bool(row.InterfaceAndOperStatusFlags & 0x02)
            if not hw or filt or row.OperStatus == 6:
                continue
            if row.PhysicalMediumType not in (1, 9, 14):
                continue
            desc_low = (row.Description or "").lower()
            if "wi-fi direct" in desc_low or "virtual" in desc_low:
                continue
            kind = "Wi-Fi" if row.PhysicalMediumType in (1, 9) else "Ethernet"
            connected = row.OperStatus == 1
            speed_bps = max(int(row.ReceiveLinkSpeed), int(row.TransmitLinkSpeed))
            adapters.append(
                Adapter(
                    index=int(row.InterfaceIndex),
                    name=row.Alias,
                    kind=kind,
                    connected=connected,
                    link_speed=format_link_speed(speed_bps),
                    default_route=connected and (int(row.InterfaceIndex) == best),
                )
            )
    finally:
        iphlpapi.FreeMibTable(table_ptr)
    return adapters


def powershell(script: str, timeout: int = 15) -> str:
    script = "$ProgressPreference='SilentlyContinue'; " + script
    encoded = base64.b64encode(script.encode("utf-16le")).decode("ascii")
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
        capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW, timeout=timeout,
    )
    if result.returncode:
        message = result.stderr.decode("utf-8", errors="replace").strip()
        if message.startswith("#< CLIXML"):
            try:
                root = ET.fromstring(message[message.index("<Objs"):])
                message = " ".join(node.text or "" for node in root if node.attrib.get("S") == "Error")
                message = message.replace("_x000D__x000A_", " ")
            except ET.ParseError:
                message = "Windows could not read or change network settings"
        raise OSError(message or "Windows rejected the network change")
    return result.stdout.decode("utf-8-sig", errors="replace").strip()


def format_rate(bytes_per_second: float) -> str:
    bits = max(0, bytes_per_second) * 8
    if bits >= 1_000_000_000:
        return f"{bits / 1_000_000_000:.1f} Gbps"
    if bits >= 1_000_000:
        return f"{bits / 1_000_000:.1f} Mbps"
    return f"{bits / 1_000:.0f} Kbps"


@dataclass
class Adapter:
    index: int
    name: str
    kind: str
    connected: bool
    link_speed: str
    default_route: bool = False


class NetworkManager:
    def __init__(self):
        self.adapters: list[Adapter] = []
        self._last_scan = -60.0
        self._sample_time = time.monotonic()
        self._counters = psutil.net_io_counters(pernic=True, nowrap=True)
        self._scan_lock = threading.Lock()

    def refresh_adapters(self):
        with self._scan_lock:
            self._refresh_adapters()

    def _refresh_adapters(self):
        try:
            self.adapters = _native_list_adapters()
            self._last_scan = time.monotonic()
            return
        except OSError:
            pass

        raw = powershell("""$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new()
$routes = @(Get-NetRoute -DestinationPrefix '0.0.0.0/0' -ErrorAction SilentlyContinue | Sort-Object @{Expression={$_.RouteMetric + $_.InterfaceMetric}})
$best = if ($routes.Count) { $routes[0].InterfaceIndex } else { -1 }
@(Get-NetAdapter -Physical | ForEach-Object {
    [pscustomobject]@{index=$_.ifIndex; name=$_.Name; medium=[int]$_.NdisPhysicalMedium;
        connected=($_.Status -eq 'Up'); speed=$_.LinkSpeed; active=($_.ifIndex -eq $best)}
}) | ConvertTo-Json -Compress
""")
        rows = json.loads(raw or "[]")
        if isinstance(rows, dict):
            rows = [rows]
        self.adapters = [Adapter(int(r["index"]), r["name"],
                                 "Wi-Fi" if r["medium"] in (1, 9) else "Ethernet",
                                 bool(r["connected"]), r["speed"], bool(r["active"])) for r in rows]
        self._last_scan = time.monotonic()

    def snapshot(self):
        if time.monotonic() - self._last_scan >= 15:
            self.refresh_adapters()
        now = time.monotonic()
        current = psutil.net_io_counters(pernic=True, nowrap=True)
        duration = max(0.001, now - self._sample_time)
        rates = {}
        adapters = list(self.adapters)
        for adapter in adapters:
            before, after = self._counters.get(adapter.name), current.get(adapter.name)
            if before and after:
                rates[adapter.index] = (format_rate((after.bytes_recv - before.bytes_recv) / duration),
                                        format_rate((after.bytes_sent - before.bytes_sent) / duration))
            else:
                rates[adapter.index] = ("0 Kbps", "0 Kbps")
        self._counters, self._sample_time = current, now
        return adapters, rates

    def prefer(self, kind: str) -> bool:
        """Elevate only an explicit user selection; keep both adapters enabled.

        Apply IPv4/IPv6 metrics to physical Wi-Fi/Ethernet adapters and roll back
        the complete change if any interface fails. Windows presents its UAC UI.
        """
        if kind not in ("Wi-Fi", "Ethernet", "Automatic"):
            raise ValueError("Unknown network preference")
        self.refresh_adapters()
        candidates = [a for a in self.adapters if a.kind == kind and a.connected]
        if kind != "Automatic" and not candidates:
            raise OSError(f"Connect {kind} first, then select it")
        indexes = ",".join(str(int(a.index)) for a in self.adapters)
        preferred = ",".join(str(int(a.index)) for a in candidates)
        if not indexes:
            raise OSError("No physical network adapters found")
        script = f"""
$ErrorActionPreference = 'Stop'
$saved = @(Get-NetIPInterface -InterfaceIndex @({indexes}) | Select-Object InterfaceIndex,AddressFamily,AutomaticMetric,InterfaceMetric)
try {{
    foreach ($entry in $saved) {{
        if ('{kind}' -eq 'Automatic') {{
            Set-NetIPInterface -InterfaceIndex $entry.InterfaceIndex -AddressFamily $entry.AddressFamily -AutomaticMetric Enabled
        }} else {{
            $metric = if (@({preferred}) -contains $entry.InterfaceIndex) {{ 5 }} else {{ 500 }}
            Set-NetIPInterface -InterfaceIndex $entry.InterfaceIndex -AddressFamily $entry.AddressFamily -AutomaticMetric Disabled -InterfaceMetric $metric
        }}
    }}
    exit 0
}} catch {{
    foreach ($entry in $saved) {{
        Set-NetIPInterface -InterfaceIndex $entry.InterfaceIndex -AddressFamily $entry.AddressFamily -InterfaceMetric $entry.InterfaceMetric -AutomaticMetric $entry.AutomaticMetric -ErrorAction Continue
    }}
    exit 1
}}
"""
        encoded = base64.b64encode(script.encode("utf-16le")).decode("ascii")
        powershell(f"$ErrorActionPreference='Stop'; $p=Start-Process powershell.exe -Verb RunAs -WindowStyle Hidden -Wait -PassThru -ArgumentList '-NoProfile -NonInteractive -EncodedCommand {encoded}'; if ($p.ExitCode -ne 0) {{ throw 'Network preference was not applied; previous settings were restored where possible.' }}", timeout=120)
        self._last_scan = -60
        return True
