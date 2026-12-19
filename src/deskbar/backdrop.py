"""Native Windows 11 rounded corners and immersive light/dark frame attributes.

Deskbar uses an opaque Qt surface so ClearType text stays sharp without
translucent layered-window blur artifacts.
"""
from __future__ import annotations

import ctypes
import sys
if sys.platform == "win32":
    from ctypes import wintypes
else:
    wintypes = None  # type: ignore[assignment]
from dataclasses import dataclass
import os

DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWA_SYSTEMBACKDROP_TYPE = 38
DWMWCP_ROUND = 2
DWMSBT_NONE = 1


@dataclass(frozen=True)
class BackdropResult:
    enabled: bool = False
    mode: str = "light"
    error: str = ""
    translucent: bool = False


def _windows_surface() -> bool:
    if sys.platform != "win32":
        return False
    from PySide6.QtGui import QGuiApplication
    app = QGuiApplication.instance()
    return app is None or app.platformName().lower() == "windows"


def _build_number() -> int:
    return sys.getwindowsversion().build


def _load_apis():
    user = ctypes.WinDLL("user32", use_last_error=True)
    dwm = ctypes.WinDLL("dwmapi", use_last_error=True)
    user.IsWindow.argtypes = [wintypes.HWND]
    user.IsWindow.restype = wintypes.BOOL
    user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user.GetWindowThreadProcessId.restype = wintypes.DWORD
    dwm.DwmSetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
    dwm.DwmSetWindowAttribute.restype = ctypes.c_int32
    return user, dwm


def _checked_hresult(result: int, operation: str) -> None:
    if ctypes.c_int32(result).value < 0:
        raise OSError(f"{operation} failed (0x{result & 0xffffffff:08X})")


def apply_backdrop(hwnd: int, dark: bool = False) -> BackdropResult:
    """Apply native Windows 11 corner rounding and light/dark title-frame hints."""
    mode = "dark" if dark else "light"
    if not _windows_surface():
        return BackdropResult(mode=mode, error="Native window configuration is unavailable on this Qt platform")
    if not hwnd:
        return BackdropResult(mode=mode, error="The app window has not been created")
    try:
        hwnd = int(hwnd)
        user, dwm = _load_apis()
        owner = wintypes.DWORD()
        if not user.IsWindow(hwnd):
            return BackdropResult(mode=mode, error="The app window handle is no longer valid")
        user.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value != os.getpid():
            return BackdropResult(mode=mode, error="Backdrop can only be applied to this process's windows")

        build = _build_number()
        errors: list[str] = []
        attrs: list[tuple[int, int]] = []
        if build >= 22000:
            attrs.append((DWMWA_USE_IMMERSIVE_DARK_MODE, 1 if dark else 0))
            attrs.append((DWMWA_WINDOW_CORNER_PREFERENCE, DWMWCP_ROUND))
        if build >= 22621:
            attrs.append((DWMWA_SYSTEMBACKDROP_TYPE, DWMSBT_NONE))

        for attribute, value in attrs:
            data = ctypes.c_int32(value)
            try:
                _checked_hresult(
                    dwm.DwmSetWindowAttribute(hwnd, attribute, ctypes.byref(data), ctypes.sizeof(data)),
                    f"DWM attribute {attribute}",
                )
            except (OSError, AttributeError) as exc:
                errors.append(str(exc))

        return BackdropResult(mode=mode, error="; ".join(errors))
    except (OSError, AttributeError, ValueError) as exc:
        return BackdropResult(mode=mode, error=str(exc))
