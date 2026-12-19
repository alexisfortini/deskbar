"""Local adapter status, sampled traffic, and explicit Windows route preference."""
from __future__ import annotations

import base64
import ctypes
import json
import re
import subprocess
import sys
import time
import threading
import xml.etree.ElementTree as ET
from dataclasses import dataclass

if sys.platform == "win32":
    from ctypes import wintypes
else:
    wintypes = None  # type: ignore[assignment]

import psutil


if sys.platform == "win32":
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


def _parse_macos_ifconfig_active(raw: str) -> set[str]:
    """Return interface names whose `ifconfig` block reports `status: active`."""
    active: set[str] = set()
    cur_dev = ""
    for line in str(raw or "").splitlines():
        if line and not line[0].isspace() and ":" in line:
            cur_dev = line.split(":", 1)[0].strip()
        elif cur_dev and re.search(r"\bstatus:\s*active\b", line, re.IGNORECASE):
            active.add(cur_dev)
    return active


def _parse_macos_service_order(raw: str) -> tuple[list[str], dict[str, str]]:
    """Parse `networksetup -listnetworkserviceorder` into (enabled_order, device->service)."""
    order: list[str] = []
    dev_to_service: dict[str, str] = {}
    cur_service = ""
    for line in str(raw or "").splitlines():
        s = line.strip()
        m_svc = re.match(r"^\(\d+\)\s+(.+)$", s)
        if m_svc:
            cur_service = m_svc.group(1).strip()
            order.append(cur_service)
            continue
        if s.startswith("(*)"):
            cur_service = ""
            continue
        if cur_service:
            m_dev = re.search(r"\bDevice:\s*([^,\s)]+)", s)
            if m_dev:
                dev_to_service[m_dev.group(1).strip()] = cur_service
                cur_service = ""
    return order, dev_to_service


def _parse_macos_ifconfig_speeds(raw: str) -> dict[str, int]:
    """Parse wired link speeds (bps) from `ifconfig` media lines."""
    speeds: dict[str, int] = {}
    cur_dev = ""
    for line in str(raw or "").splitlines():
        if line and not line[0].isspace() and ":" in line:
            cur_dev = line.split(":", 1)[0].strip()
        elif cur_dev and "media:" in line:
            m = re.search(r"(\d+)(g)?base", line, re.IGNORECASE)
            if m:
                num = int(m.group(1))
                mult = 1_000_000_000 if m.group(2) else 1_000_000
                speeds[cur_dev] = num * mult
    return speeds


def _parse_macos_airport_tx_rate(raw: str) -> int:
    """Parse the active Wi-Fi Transmit Rate (bps) from `system_profiler SPAirPortDataType`."""
    in_current = False
    for line in str(raw or "").splitlines():
        s = line.strip()
        if s.startswith("Current Network Information:"):
            in_current = True
            continue
        if in_current:
            m = re.match(r"Transmit Rate:\s*(\d+)", s, re.IGNORECASE)
            if m:
                return int(m.group(1)) * 1_000_000
            if s.startswith("Other Local Wi-Fi Networks:"):
                break
    return 0


def parse_macos_hardware_ports(
    raw: str,
    default_dev: str,
    if_stats: dict,
    active_devs: set[str] | None = None,
    dev_to_service: dict[str, str] | None = None,
    link_speeds: dict[str, int] | None = None,
) -> tuple[list["Adapter"], dict[int, str]]:
    """Parse `networksetup -listallhardwareports` into (adapters, index->service_name)."""
    adapters: list[Adapter] = []
    services: dict[int, str] = {}
    cur_port = ""
    idx = 1
    for line in str(raw or "").splitlines():
        s = line.strip()
        if s.startswith("Hardware Port:"):
            cur_port = s.split(":", 1)[1].strip()
        elif s.startswith("Device:") and cur_port:
            dev = s.split(":", 1)[1].strip()
            low = cur_port.lower()
            if "wi-fi" in low or "airport" in low or "wireless" in low:
                kind = "Wi-Fi"
            elif any(k in low for k in ("ethernet", "lan", "thunderbolt", "usb")):
                kind = "Ethernet"
            else:
                cur_port = ""
                continue
            if dev_to_service is not None:
                service_name = dev_to_service.get(dev)
                if not service_name:
                    cur_port = ""
                    continue
            else:
                service_name = cur_port
            stat = if_stats.get(dev)
            if active_devs is not None:
                connected = dev in active_devs
            else:
                connected = bool(stat.isup) if stat is not None else False
            bps = 0
            if connected and link_speeds and link_speeds.get(dev, 0) > 0:
                bps = int(link_speeds[dev])
            elif stat is not None:
                speed_mbps = getattr(stat, "speed", 0)
                if speed_mbps:
                    bps = int(speed_mbps) * 1_000_000
            adapters.append(
                Adapter(
                    index=idx,
                    name=dev,
                    kind=kind,
                    connected=connected,
                    link_speed=format_link_speed(bps) if bps > 0 else "0 bps",
                    default_route=connected and bool(default_dev) and dev == default_dev,
                )
            )
            services[idx] = service_name
            idx += 1
            cur_port = ""
    return adapters, services


class NetworkManager:
    def __init__(self):
        self.adapters: list[Adapter] = []
        self._macos_service_names: dict[int, str] = {}
        self._macos_original_order: list[str] = []
        self._macos_wifi_speed_bps: int = 0
        self._macos_wifi_speed_at: float = -60.0
        self._last_scan = -60.0
        self._sample_time = time.monotonic()
        self._counters = psutil.net_io_counters(pernic=True, nowrap=True)
        self._scan_lock = threading.Lock()

    def refresh_adapters(self):
        with self._scan_lock:
            self._refresh_adapters()

    def _refresh_adapters_macos(self):
        raw_ports = subprocess.run(
            ["networksetup", "-listallhardwareports"],
            capture_output=True,
            text=True,
            timeout=5,
        ).stdout
        default_dev = ""
        try:
            rt = subprocess.run(["route", "-n", "get", "default"], capture_output=True, text=True, timeout=3)
            m = re.search(r"interface:\s*(\S+)", rt.stdout)
            if m:
                default_dev = m.group(1).strip()
        except Exception:
            pass
        order: list[str] = []
        dev_to_service: dict[str, str] | None = None
        try:
            order_out = subprocess.run(
                ["networksetup", "-listnetworkserviceorder"],
                capture_output=True,
                text=True,
                timeout=3,
            ).stdout
            order, dev_to_service = _parse_macos_service_order(order_out)
        except Exception:
            pass
        active_devs: set[str] | None = None
        link_speeds: dict[str, int] = {}
        try:
            if_out = subprocess.run(["ifconfig"], capture_output=True, text=True, timeout=3).stdout
            active_devs = _parse_macos_ifconfig_active(if_out)
            link_speeds = _parse_macos_ifconfig_speeds(if_out)
        except Exception:
            pass
        stats = psutil.net_if_stats()
        adapters, services = parse_macos_hardware_ports(
            raw_ports,
            default_dev,
            stats,
            active_devs=active_devs,
            dev_to_service=dev_to_service,
            link_speeds=link_speeds,
        )
        wifi_active = [a for a in adapters if a.kind == "Wi-Fi" and a.connected]
        if wifi_active:
            now = time.monotonic()
            if (now - self._macos_wifi_speed_at) >= 60.0:
                try:
                    ap_res = subprocess.run(
                        ["system_profiler", "SPAirPortDataType"],
                        capture_output=True,
                        text=True,
                        timeout=8,
                    )
                    if ap_res.returncode == 0:
                        self._macos_wifi_speed_bps = _parse_macos_airport_tx_rate(ap_res.stdout)
                except Exception:
                    pass
                self._macos_wifi_speed_at = now
            if self._macos_wifi_speed_bps > 0:
                speed_txt = format_link_speed(self._macos_wifi_speed_bps)
                for a in wifi_active:
                    if a.link_speed == "0 bps":
                        a.link_speed = speed_txt
        self.adapters = adapters
        self._macos_service_names = services
        if not self._macos_original_order and order:
            self._macos_original_order = list(order)
        self._last_scan = time.monotonic()

    def _refresh_adapters(self):
        if sys.platform == "darwin":
            try:
                self._refresh_adapters_macos()
            except Exception:
                pass
            return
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
        if sys.platform == "darwin":
            base_order = list(self._macos_original_order) or list(self._macos_service_names.values())
            if not base_order:
                raise OSError("No physical network adapters found")
            if kind == "Automatic":
                target_order = base_order
            else:
                preferred_names = {self._macos_service_names.get(a.index, "") for a in candidates}
                preferred_names.discard("")
                target_order = [n for n in base_order if n in preferred_names] + [
                    n for n in base_order if n not in preferred_names
                ]
            cmd = ["networksetup", "-ordernetworkservices", *target_order]
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
            if res.returncode != 0:
                quoted = " ".join("'" + part.replace("'", "'\\''") + "'" for part in cmd)
                esc = quoted.replace("\\", "\\\\").replace('"', '\\"')
                elev = subprocess.run(
                    ["osascript", "-e", f'do shell script "{esc}" with administrator privileges'],
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
                if elev.returncode != 0:
                    raise OSError(elev.stderr.strip() or res.stderr.strip() or "macOS rejected the network change")
            self._last_scan = -60
            return True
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
