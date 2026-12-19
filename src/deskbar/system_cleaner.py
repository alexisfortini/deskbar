from __future__ import annotations

import base64
import ctypes
import os
import pathlib
import subprocess
import sys
import time
if sys.platform == "win32":
    from ctypes import wintypes
else:
    wintypes = None  # type: ignore[assignment]
from dataclasses import dataclass
from typing import List, Tuple

import psutil

from .network import powershell

RAZER_PROCESS_NAMES = {
    "razerappengine.exe",
    "razer central.exe",
    "razeraxon.exe",
    "razeraxon.player.exe",
    "razercentralservice.exe",
    "razerexperienceservice.exe",
    "razer_elevation_service.exe",
    "razerwdl.exe",
    "rzchromaconnectmanager.exe",
    "rzchromaconnectserver.exe",
    "razer updater.exe",
}

MSI_PROCESS_NAMES = {
    "ledkeeper2.exe",
    "msi.centralserver.exe",
    "msi.terminalserver.exe",
    "msi.true color.exe",
    "msi_case_service.exe",
    "msi_central_service.exe",
    "msi_lan_manager_tool.exe",
    "mystic_light_service.exe",
    "lightkeeperservice.exe",
    "msi.notifyserver.exe",
    "msi.toastserver.exe",
}

MSI_LIGHTING_SERVICES = (
    "LightKeeperService",
    "Mystic_Light_Service",
    "MSI_Center_Service",
    "MSI_Case_Service",
)
RAZER_LIGHTING_SERVICES = (
    "RzActionSvc",
    "RazerExperienceService",
    "Razer Game Manager Service 3",
    "RGS",
    "Razer Chroma SDK Service",
    "Razer Chroma SDK Server",
    "Razer Chroma SDK Diagnostic Service",
    "Razer Elevation Service",
)


@dataclass
class BloatwareStats:
    razer_count: int
    razer_mb: float
    msi_count: int
    msi_mb: float
    total_sys_ram_pct: float
    total_sys_used_gb: float
    total_sys_gb: float
    razer_installed: bool = True
    msi_installed: bool = True


_VENDOR_DIRS = {
    "razer": (r"C:\Program Files\Razer", r"C:\Program Files (x86)\Razer"),
    "msi": (r"C:\Program Files\MSI", r"C:\Program Files (x86)\MSI"),
}


def _safe_rss(proc) -> int:
    info = getattr(proc, "info", None)
    if isinstance(info, dict) and "memory_info" in info:
        mem = info["memory_info"]
        return int(mem.rss) if mem else 0
    try:
        mem = proc.memory_info()
    except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
        return 0
    return int(mem.rss) if mem else 0


class SystemCleaner:
    """Monitors and terminates Razer/MSI bloatware, trims working-set RAM, and cleans temp files."""

    def __init__(self) -> None:
        self._vendor_cache: tuple[bool, bool] | None = None
        self._vendor_cache_at: float = -120.0

    def installed_vendors(self) -> tuple[bool, bool]:
        """Return (razer_installed, msi_installed) on the host PC, cached briefly."""
        if sys.platform != "win32":
            return (False, False)
        now = time.monotonic()
        if self._vendor_cache is not None and (now - self._vendor_cache_at) < 60.0:
            return self._vendor_cache

        def check(dirs: tuple[str, ...], services: tuple[str, ...]) -> bool:
            if any(pathlib.Path(p).exists() for p in dirs):
                return True
            for svc in services:
                try:
                    psutil.win_service_get(svc)
                    return True
                except Exception:
                    continue
            return False

        res = (
            check(_VENDOR_DIRS["razer"], RAZER_LIGHTING_SERVICES),
            check(_VENDOR_DIRS["msi"], MSI_LIGHTING_SERVICES),
        )
        self._vendor_cache = res
        self._vendor_cache_at = now
        return res

    def get_bloatware_stats(self) -> BloatwareStats:
        if sys.platform != "win32":
            vm = psutil.virtual_memory()
            return BloatwareStats(
                razer_count=0,
                razer_mb=0.0,
                msi_count=0,
                msi_mb=0.0,
                total_sys_ram_pct=vm.percent,
                total_sys_used_gb=round(vm.used / (1024**3), 1),
                total_sys_gb=round(vm.total / (1024**3), 1),
                razer_installed=False,
                msi_installed=False,
            )
        razer_count = 0
        razer_bytes = 0
        msi_count = 0
        msi_bytes = 0

        for p in psutil.process_iter(["name"]):
            try:
                name = (p.info.get("name") or "").lower()
                if name in RAZER_PROCESS_NAMES:
                    razer_count += 1
                    razer_bytes += _safe_rss(p)
                elif name in MSI_PROCESS_NAMES:
                    msi_count += 1
                    msi_bytes += _safe_rss(p)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass

        razer_installed, msi_installed = self.installed_vendors()
        vm = psutil.virtual_memory()
        return BloatwareStats(
            razer_count=razer_count,
            razer_mb=round(razer_bytes / (1024 * 1024), 1),
            msi_count=msi_count,
            msi_mb=round(msi_bytes / (1024 * 1024), 1),
            total_sys_ram_pct=vm.percent,
            total_sys_used_gb=round(vm.used / (1024**3), 1),
            total_sys_gb=round(vm.total / (1024**3), 1),
            razer_installed=razer_installed or razer_count > 0,
            msi_installed=msi_installed or msi_count > 0,
        )

    def kill_bloatware(self, include_razer: bool = True, include_msi: bool = True) -> Tuple[int, float]:
        """Terminates matching bloatware processes and returns (killed_count, freed_mb)."""
        if sys.platform != "win32":
            return 0, 0.0
        killed = 0
        freed_bytes = 0
        target_names: set[str] = set()
        if include_razer:
            target_names.update(RAZER_PROCESS_NAMES)
        if include_msi:
            target_names.update(MSI_PROCESS_NAMES)

        for p in psutil.process_iter(["pid", "name"]):
            try:
                name = (p.info.get("name") or "").lower()
                is_target = name in target_names
                if is_target:
                    rss = _safe_rss(p)
                    try:
                        p.kill()
                        p.wait(timeout=2)
                        killed += 1
                        freed_bytes += rss
                    except psutil.AccessDenied:
                        res = subprocess.run(
                            ["taskkill", "/F", "/PID", str(p.info["pid"])],
                            creationflags=subprocess.CREATE_NO_WINDOW,
                            capture_output=True,
                            timeout=5,
                        )
                        if res.returncode == 0:
                            killed += 1
                            freed_bytes += rss
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.TimeoutExpired, subprocess.SubprocessError):
                pass

        return killed, round(freed_bytes / (1024 * 1024), 1)

    def stop_vendor_with_services(self, include_razer: bool = True, include_msi: bool = True) -> Tuple[int, float]:
        """Stop matching processes and request UAC service stop when lighting services stay active."""
        if sys.platform != "win32":
            return 0, 0.0
        killed, freed_mb = self.kill_bloatware(include_razer, include_msi)
        target_services: list[str] = []
        if include_razer:
            target_services.extend(RAZER_LIGHTING_SERVICES)
        if include_msi:
            target_services.extend(MSI_LIGHTING_SERVICES)

        running_services: list[str] = []
        for name in target_services:
            try:
                if psutil.win_service_get(name).status() == "running":
                    running_services.append(name)
            except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
                pass

        if running_services:
            svc_list = ", ".join("'" + s.replace("'", "''") + "'" for s in running_services)
            extra_procs: list[str] = []
            if include_msi:
                extra_procs.extend(["'LEDKeeper2'", "'MSI.CentralServer'", "'MSI.TerminalServer'"])
            if include_razer:
                extra_procs.append("'RazerCentralService'")
            extra = (
                f"Get-Process -Name @({', '.join(extra_procs)}) -ErrorAction SilentlyContinue | "
                "Stop-Process -Force -ErrorAction SilentlyContinue; "
                if extra_procs
                else ""
            )
            script = (
                "$ErrorActionPreference = 'Continue'; "
                f"@({svc_list}) | ForEach-Object {{ Stop-Service -Name $_ -Force -ErrorAction SilentlyContinue }}; "
                + extra
                + "exit 0"
            )
            encoded = base64.b64encode(script.encode("utf-16le")).decode("ascii")
            powershell(
                "$ErrorActionPreference='Stop'; "
                "$p=Start-Process powershell.exe -Verb RunAs -WindowStyle Hidden -Wait -PassThru "
                f"-ArgumentList '-NoProfile -NonInteractive -EncodedCommand {encoded}'; "
                "if ($p.ExitCode -ne 0) { throw 'Could not stop background lighting services.' }",
                timeout=120,
            )
            extra_killed, extra_mb = self.kill_bloatware(include_razer, include_msi)
            killed += extra_killed
            freed_mb = round(freed_mb + extra_mb, 1)
        return killed, freed_mb

    def optimize_ram(self) -> float:
        """Trim this application's working set without evicting other apps' memory."""
        if sys.platform != "win32":
            return 0.0
        process = psutil.Process()
        vm_before = process.memory_info().rss
        kernel32 = ctypes.windll.kernel32
        psapi = ctypes.windll.psapi
        PROCESS_QUERY_INFORMATION = 0x0400
        PROCESS_SET_QUOTA = 0x0100
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        psapi.EmptyWorkingSet.argtypes = [wintypes.HANDLE]
        psapi.EmptyWorkingSet.restype = wintypes.BOOL

        for pid in [os.getpid()]:
            try:
                handle = kernel32.OpenProcess(PROCESS_QUERY_INFORMATION | PROCESS_SET_QUOTA, False, pid)
                if handle:
                    try:
                        psapi.EmptyWorkingSet(handle)
                    finally:
                        kernel32.CloseHandle(handle)
            except Exception:
                pass

        vm_after = process.memory_info().rss
        freed_mb = max(0.0, (vm_before - vm_after) / (1024 * 1024))
        return round(freed_mb, 1)

    def clean_temp_files(self) -> Tuple[int, float]:
        """Deletes stale temporary files in user TEMP directory and returns (files_removed, freed_mb)."""
        temp_value = os.environ.get("TEMP") or os.environ.get("TMPDIR")
        if not temp_value:
            return 0, 0.0
        temp_dir = pathlib.Path(temp_value).resolve()
        if temp_dir == pathlib.Path(temp_dir.anchor) or temp_dir == pathlib.Path.home():
            raise ValueError("Invalid temporary directory")
        removed_count = 0
        freed_bytes = 0

        if not temp_dir.exists():
            return 0, 0.0

        cutoff = time.time() - 7 * 24 * 60 * 60
        # Never follow junctions/symlinks or remove whole directory trees.
        for root, dirs, files in os.walk(temp_dir, followlinks=False):
            dirs[:] = [
                d
                for d in dirs
                if not pathlib.Path(root, d).is_symlink()
                and not getattr(pathlib.Path(root, d), "is_junction", lambda: False)()
            ]
            for filename in files:
                item = pathlib.Path(root, filename)
                try:
                    resolved = item.resolve()
                    if item.is_symlink() or not resolved.is_relative_to(temp_dir):
                        continue
                    info = item.stat()
                    if max(info.st_mtime, info.st_ctime, info.st_atime) >= cutoff:
                        continue
                    item.unlink()
                    removed_count += 1
                    freed_bytes += info.st_size
                except OSError:
                    continue
        return removed_count, round(freed_bytes / (1024 * 1024), 1)

