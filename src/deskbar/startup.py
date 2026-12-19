"""Windows login startup and pre-login keyboard backlight helpers."""
from __future__ import annotations

import base64
import logging
import plistlib
import subprocess
import sys
import time
if sys.platform == "win32":
    import winreg
else:
    winreg = None  # type: ignore[assignment]
from pathlib import Path

try:
    import hid
except Exception:
    hid = None  # type: ignore[assignment]

from .lamparray import LampArray
from .network import powershell
from .razer import RazerKeyboard, packet

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = "Deskbar"
LEGACY_VALUE_NAME = "DesktopControlCenter"
BOOT_TASK_NAME = "DeskbarBootLight"
LEGACY_BOOT_TASK_NAME = "DesktopControlCenterBootLight"
TASK_TREE_KEY = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Schedule\TaskCache\Tree"


def resolve_pythonw(executable: str | Path | None = None) -> Path:
    """Return pythonw.exe sibling when available so startup runs without a console."""
    path = Path(executable or sys.executable)
    if path.name.lower() == "python.exe":
        candidate = path.with_name("pythonw.exe")
        if candidate.exists():
            return candidate
    return path


def startup_command(executable: str | Path | None = None) -> str:
    if executable is None:
        if getattr(sys, "frozen", False):
            return f'"{Path(sys.executable).resolve()}" --startup'
        launcher = Path(__file__).resolve().parents[2] / "Deskbar.exe"
        if launcher.exists():
            return f'"{launcher}" --startup'
    return f'"{resolve_pythonw(executable)}" -B -m deskbar --startup'


def boot_light_command(executable: str | Path | None = None) -> str:
    if executable is None and getattr(sys, "frozen", False):
        return f'"{Path(sys.executable).resolve()}" --boot-light'
    return f'"{resolve_pythonw(executable)}" -B -m deskbar --boot-light'


def _macos_launch_agent_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / "com.deskbar.app.plist"


def _ps_quote(value: str) -> str:
    return value.replace("'", "''")


def apply_boot_lighting(timeout: float = 15.0, interval: float = 0.5) -> bool:
    """Light compatible USB keyboards (and peripherals) before Windows sign-in."""
    if hid is None:
        return False
    deadline = time.monotonic() + max(0.0, timeout)
    log = logging.getLogger(__name__)
    while True:
        kb_info = next(
            (d for d in hid.enumerate(0x1532, 0x02B9) if d.get("interface_number") == 3),
            None,
        )
        if kb_info is not None:
            dev = hid.device()
            try:
                dev.open_path(kb_info["path"])
                kb = RazerKeyboard(dev)
                try:
                    resp = kb.command(0x0F, 0x84, 3, [0, 5])
                    if len(resp) > 11 and resp[11] < 127:
                        kb.command(0x0F, 0x04, 3, [0, 5, 200])
                except OSError:
                    pass
                try:
                    kb.release()
                except OSError:
                    kb.send([[(255, 255, 255)] * kb.columns] * kb.rows)
            except Exception as exc:
                log.debug("Boot lighting attempt failed: %s", exc)
            else:
                mouse_info = next(
                    (d for d in hid.enumerate(0x1532, 0x00CD) if d.get("interface_number") == 0),
                    None,
                )
                if mouse_info is not None:
                    mdev = hid.device()
                    try:
                        mdev.open_path(mouse_info["path"])
                        mdev.send_feature_report(packet(0x0F, 0x02, 6, [0, 0, 3]))
                    except Exception:
                        pass
                    finally:
                        try:
                            mdev.close()
                        except Exception:
                            pass
                return True
            finally:
                try:
                    dev.close()
                except Exception:
                    pass

        for info in hid.enumerate(0, 0):
            if info.get("usage_page") != 0x59 or info.get("usage") != 1:
                continue
            vid, pid = info.get("vendor_id"), info.get("product_id")
            if (vid, pid) in {(0x1532, 0x02B9), (0x1532, 0x00CD)}:
                continue
            dev = hid.device()
            try:
                dev.open_path(info["path"])
                lamp = LampArray(dev, 1)
                lamp.send([(255, 255, 255)] * lamp.count)
                return True
            except Exception as exc:
                log.debug("LampArray boot lighting attempt failed: %s", exc)
            finally:
                try:
                    dev.close()
                except Exception:
                    pass

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(interval, remaining))


class StartupManager:
    """Manage user-login tray startup and SYSTEM pre-login keyboard lighting."""

    def is_startup_enabled(self) -> bool:
        if sys.platform == "darwin":
            plist_path = _macos_launch_agent_path()
            if not plist_path.is_file():
                return False
            try:
                with plist_path.open("rb") as fh:
                    data = plistlib.load(fh)
                args = data.get("ProgramArguments")
                return isinstance(args, list) and any("deskbar" in str(a).lower() for a in args)
            except Exception:
                return False
        if sys.platform != "win32":
            return False
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_QUERY_VALUE) as key:
                value, _ = winreg.QueryValueEx(key, VALUE_NAME)
            if not isinstance(value, str):
                return False
            lowered = value.lower()
            return "-m deskbar" in lowered or "deskbar.exe" in lowered
        except FileNotFoundError:
            return False
        except OSError:
            return False

    def set_startup_enabled(self, enabled: bool) -> bool:
        if sys.platform == "darwin":
            plist_path = _macos_launch_agent_path()
            if enabled:
                plist_path.parent.mkdir(parents=True, exist_ok=True)
                exe = Path(sys.executable)
                # Preserve venv python symlink so LaunchAgent runs inside the venv.
                exe_path = str(exe.parent.resolve() / exe.name)
                prog_args = (
                    [exe_path, "--startup"]
                    if getattr(sys, "frozen", False)
                    else [exe_path, "-B", "-m", "deskbar", "--startup"]
                )
                payload = {
                    "Label": "com.deskbar.app",
                    "ProgramArguments": prog_args,
                    "RunAtLoad": True,
                }
                with plist_path.open("wb") as fh:
                    plistlib.dump(payload, fh)
            else:
                try:
                    plist_path.unlink()
                except FileNotFoundError:
                    pass
            if self.is_startup_enabled() != enabled:
                raise OSError("macOS did not confirm the LaunchAgent startup setting")
            return True
        if sys.platform != "win32":
            return False
        with winreg.CreateKeyEx(
            winreg.HKEY_CURRENT_USER,
            RUN_KEY,
            0,
            winreg.KEY_SET_VALUE | winreg.KEY_QUERY_VALUE,
        ) as key:
            for legacy in (LEGACY_VALUE_NAME,):
                try:
                    winreg.DeleteValue(key, legacy)
                except FileNotFoundError:
                    pass
            if enabled:
                winreg.SetValueEx(key, VALUE_NAME, 0, winreg.REG_SZ, startup_command())
            else:
                try:
                    winreg.DeleteValue(key, VALUE_NAME)
                except FileNotFoundError:
                    pass
        if self.is_startup_enabled() != enabled:
            raise OSError("Windows did not confirm the startup setting")
        return True

    def is_boot_light_enabled(self) -> bool:
        if sys.platform != "win32":
            return False
        try:
            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                f"{TASK_TREE_KEY}\\{BOOT_TASK_NAME}",
                0,
                winreg.KEY_QUERY_VALUE,
            ):
                return True
        except PermissionError:
            return True
        except FileNotFoundError:
            return False
        except OSError:
            pass
        try:
            res = subprocess.run(
                ["schtasks.exe", "/Query", "/TN", BOOT_TASK_NAME],
                capture_output=True,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                timeout=10,
            )
            if res.returncode == 0:
                return True
            stderr = res.stderr.decode("utf-8", errors="replace").lower()
            return "access is denied" in stderr
        except (OSError, subprocess.SubprocessError):
            return False

    def boot_task_powershell_script(self, enabled: bool, executable: str | Path | None = None) -> str:
        task = _ps_quote(BOOT_TASK_NAME)
        legacy = _ps_quote(LEGACY_BOOT_TASK_NAME)
        cleanup = f"Unregister-ScheduledTask -TaskName '{legacy}' -Confirm:$false -ErrorAction SilentlyContinue"
        if not enabled:
            return f"{cleanup}; Unregister-ScheduledTask -TaskName '{task}' -Confirm:$false -ErrorAction SilentlyContinue"
        if executable is None and getattr(sys, "frozen", False):
            exe = _ps_quote(str(Path(sys.executable).resolve()))
            arg = "--boot-light"
        else:
            exe = _ps_quote(str(resolve_pythonw(executable)))
            arg = "-B -m deskbar --boot-light"
        return (
            "$ErrorActionPreference = 'Stop'; "
            f"{cleanup}; "
            f"$action = New-ScheduledTaskAction -Execute '{exe}' -Argument '{arg}'; "
            "$trigger = New-ScheduledTaskTrigger -AtStartup; "
            "$principal = New-ScheduledTaskPrincipal -UserId 'NT AUTHORITY\\SYSTEM' -LogonType ServiceAccount -RunLevel Highest; "
            "$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries "
            "-ExecutionTimeLimit (New-TimeSpan -Minutes 2) -StartWhenAvailable; "
            f"Register-ScheduledTask -TaskName '{task}' -Action $action -Trigger $trigger "
            "-Principal $principal -Settings $settings -Force | Out-Null"
        )

    def set_boot_light_enabled(self, enabled: bool) -> bool:
        if sys.platform != "win32":
            return False
        script = self.boot_task_powershell_script(enabled)
        encoded = base64.b64encode(script.encode("utf-16le")).decode("ascii")
        powershell(
            "$ErrorActionPreference='Stop'; "
            "$p=Start-Process powershell.exe -Verb RunAs -WindowStyle Hidden -Wait -PassThru "
            f"-ArgumentList '-NoProfile -NonInteractive -EncodedCommand {encoded}'; "
            "if ($p.ExitCode -ne 0) { throw 'Windows did not apply the sign-in screen lighting task.' }",
            timeout=120,
        )
        if self.is_boot_light_enabled() != enabled:
            raise OSError("Windows did not confirm the sign-in screen lighting task")
        return True
