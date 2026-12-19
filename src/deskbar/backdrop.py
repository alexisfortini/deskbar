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


def _macos_surface() -> bool:
    if sys.platform != "darwin":
        return False
    if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
        return False
    from PySide6.QtGui import QGuiApplication

    app = QGuiApplication.instance()
    return app is None or app.platformName().lower() == "cocoa"


_MAC_VEV_BY_WIN: dict[int, int] = {}


class _CGPoint(ctypes.Structure):
    _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]


class _CGSize(ctypes.Structure):
    _fields_ = [("width", ctypes.c_double), ("height", ctypes.c_double)]


class _CGRect(ctypes.Structure):
    _fields_ = [("origin", _CGPoint), ("size", _CGSize)]


def _apply_macos_backdrop(hwnd: int, dark: bool = False) -> BackdropResult:
    """Apply native AppKit rounded window shadow, appearance, and NSVisualEffectView vibrancy."""
    mode = "dark" if dark else "light"
    if not _macos_surface():
        return BackdropResult(mode=mode, error="Native window configuration is unavailable on this Qt platform")
    if not hwnd:
        return BackdropResult(mode=mode, error="The app window has not been created")
    try:
        objc = ctypes.CDLL("/usr/lib/libobjc.A.dylib")
        ctypes.CDLL("/System/Library/Frameworks/AppKit.framework/AppKit")
        objc.objc_getClass.argtypes = [ctypes.c_char_p]
        objc.objc_getClass.restype = ctypes.c_void_p
        objc.sel_registerName.argtypes = [ctypes.c_char_p]
        objc.sel_registerName.restype = ctypes.c_void_p

        def _msg(obj, sel_name: bytes, restype=ctypes.c_void_p, argtypes=(), *args):
            fn = ctypes.CFUNCTYPE(restype, ctypes.c_void_p, ctypes.c_void_p, *argtypes)(("objc_msgSend", objc))
            return fn(obj, objc.sel_registerName(sel_name), *args)

        nsview = ctypes.c_void_p(int(hwnd))
        nswin = _msg(nsview, b"window")
        if not nswin:
            return BackdropResult(mode=mode, error="The app window handle is no longer valid")

        _msg(nswin, b"setHasShadow:", None, (ctypes.c_bool,), True)
        _msg(nswin, b"setOpaque:", None, (ctypes.c_bool,), False)
        nscolor_cls = objc.objc_getClass(b"NSColor")
        clear_color = _msg(nscolor_cls, b"clearColor")
        _msg(nswin, b"setBackgroundColor:", None, (ctypes.c_void_p,), clear_color)

        nsapp_cls = objc.objc_getClass(b"NSAppearance")
        nsstr_cls = objc.objc_getClass(b"NSString")
        app_name_bytes = b"NSAppearanceNameDarkAqua" if dark else b"NSAppearanceNameAqua"
        app_name = _msg(nsstr_cls, b"stringWithUTF8String:", ctypes.c_void_p, (ctypes.c_char_p,), app_name_bytes)
        appearance = _msg(nsapp_cls, b"appearanceNamed:", ctypes.c_void_p, (ctypes.c_void_p,), app_name)
        if appearance:
            _msg(nswin, b"setAppearance:", None, (ctypes.c_void_p,), appearance)

        # NSWindowCollectionBehaviorCanJoinAllSpaces (1) | Transient (8)
        _msg(nswin, b"setCollectionBehavior:", None, (ctypes.c_uint64,), 9)

        content_view = _msg(nswin, b"contentView")
        if content_view:
            _msg(content_view, b"setWantsLayer:", None, (ctypes.c_bool,), True)
            layer = _msg(content_view, b"layer")
            if layer:
                _msg(layer, b"setCornerRadius:", None, (ctypes.c_double,), 10.0)
                _msg(layer, b"setMasksToBounds:", None, (ctypes.c_bool,), True)

            super_view = _msg(content_view, b"superview")
            vev_ptr = _MAC_VEV_BY_WIN.get(int(nswin))
            if not vev_ptr and super_view:
                vev_cls = objc.objc_getClass(b"NSVisualEffectView")
                if vev_cls:
                    bounds = _msg(content_view, b"frame", _CGRect)
                    vev_alloc = _msg(vev_cls, b"alloc")
                    vev_ptr = _msg(vev_alloc, b"initWithFrame:", ctypes.c_void_p, (_CGRect,), bounds)
                    if vev_ptr:
                        # NSViewWidthSizable (2) | NSViewHeightSizable (16)
                        _msg(vev_ptr, b"setAutoresizingMask:", None, (ctypes.c_uint64,), 18)
                        _msg(vev_ptr, b"setWantsLayer:", None, (ctypes.c_bool,), True)
                        vev_layer = _msg(vev_ptr, b"layer")
                        if vev_layer:
                            _msg(vev_layer, b"setCornerRadius:", None, (ctypes.c_double,), 10.0)
                            _msg(vev_layer, b"setMasksToBounds:", None, (ctypes.c_bool,), True)
                        # NSWindowBelow (-1)
                        _msg(
                            super_view,
                            b"addSubview:positioned:relativeTo:",
                            None,
                            (ctypes.c_void_p, ctypes.c_long, ctypes.c_void_p),
                            vev_ptr,
                            -1,
                            content_view,
                        )
                        _MAC_VEV_BY_WIN[int(nswin)] = int(vev_ptr)
            if vev_ptr:
                # Material: Popover (6), BlendingMode: BehindWindow (0), State: Active (1)
                _msg(vev_ptr, b"setMaterial:", None, (ctypes.c_long,), 6)
                _msg(vev_ptr, b"setBlendingMode:", None, (ctypes.c_long,), 0)
                _msg(vev_ptr, b"setState:", None, (ctypes.c_long,), 1)
                if appearance:
                    _msg(vev_ptr, b"setAppearance:", None, (ctypes.c_void_p,), appearance)

        _msg(nswin, b"invalidateShadow", None)
        return BackdropResult(enabled=True, mode=mode, error="", translucent=True)
    except Exception as exc:
        return BackdropResult(mode=mode, error=str(exc))


def apply_backdrop(hwnd: int, dark: bool = False) -> BackdropResult:
    """Apply native corner rounding, light/dark frame hints, and macOS vibrancy."""
    if sys.platform == "darwin":
        return _apply_macos_backdrop(hwnd, dark=dark)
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
