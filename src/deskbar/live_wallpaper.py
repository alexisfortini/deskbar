"""Cross-platform slowly animated desktop wallpaper controller.

Renders Deskbar's 6 GLSL shader presets via a shared OpenGL 3.3 context
into borderless, click-through desktop canvases behind desktop icons:
  - Windows 11 24H2+ raised desktop (child of Progman below SHELLDLL_DefView)
  - Legacy Windows 10/11 WorkerW sibling behind desktop icons
  - macOS AppKit desktop-level NSWindow (CGWindowLevelForKey(18) - 1)

Pauses frame rendering when occluded by fullscreen/maximized windows,
when the session is locked/asleep, or when laptop battery drops to <= 20%.
"""
from __future__ import annotations

import ctypes
import logging
import os
import sys
import time
from typing import Callable, Tuple

if sys.platform == "win32":
    from ctypes import wintypes
else:
    wintypes = None  # type: ignore[assignment]

from PySide6.QtCore import QObject, QRectF, Qt, QTimer
from PySide6.QtGui import QGuiApplication, QImage, QPainter
from PySide6.QtWidgets import QWidget

from .rgb_engine import ECLIPSE_ROTATIONS_PER_SECOND, wallpaper_hue
from .wallpaper_shaders import (
    WALLPAPER_PRESETS,
    WALLPAPER_PRESET_INDEX,
    ShaderWallpaperRenderer,
    normalize_wallpaper_style,
)

log = logging.getLogger(__name__)

# Win32 window style & message constants
_GWL_STYLE = -16
_GWL_EXSTYLE = -20
_WS_CHILD = 0x40000000
_WS_POPUP = 0x80000000
_WS_CAPTION = 0x00C00000
_WS_THICKFRAME = 0x00040000
_WS_EX_LAYERED = 0x00080000
_WS_EX_TRANSPARENT = 0x00000020
_WS_EX_TOOLWINDOW = 0x00000080
_WS_EX_NOACTIVATE = 0x08000000
_LWA_ALPHA = 0x00000002
_SWP_NOSIZE = 0x0001
_SWP_NOMOVE = 0x0002
_SWP_NOZORDER = 0x0004
_SWP_NOACTIVATE = 0x0010
_SWP_SHOWWINDOW = 0x0040
_SWP_FRAMECHANGED = 0x0020
_SMTO_NORMAL = 0x0000
_RDW_INVALIDATE = 0x0001
_RDW_ERASE = 0x0004
_RDW_ALLCHILDREN = 0x0080
_RDW_UPDATENOW = 0x0100
_GW_HWNDPREV = 3

_SHELL_CLASSES = frozenset({
    "Progman",
    "WorkerW",
    "Shell_TrayWnd",
    "Shell_SecondaryTrayWnd",
    "NotifyIconOverflowWindow",
    "Windows.UI.Core.CoreWindow",
})

# macOS CoreGraphics / AppKit constants
_KCG_DESKTOP_ICON_WINDOW_LEVEL_KEY = 18
# CanJoinAllSpaces (1) | Stationary (16) | IgnoresCycle (64)
_MAC_DESKTOP_COLLECTION_BEHAVIOR = 1 | 16 | 64


def compute_live_render_policy(on_battery: bool, battery_pct: int | None) -> tuple[bool, int, int]:
    """Return (should_animate, interval_ms, max_render_width) for the current power state."""
    if on_battery:
        if battery_pct is not None and battery_pct <= 20:
            return (False, 500, 1920)
        return (True, 67, 1920)  # ~15 fps, crisp 1920px wide on battery
    return (True, 33, 3840)  # ~30 fps, exact 1:1 native physical resolution up to 4K on AC power


def _battery_state() -> tuple[bool, int | None]:
    try:
        import psutil

        batt = psutil.sensors_battery()
        if batt is None:
            return (False, None)
        return (not bool(batt.power_plugged), int(round(batt.percent)) if batt.percent is not None else None)
    except Exception:
        return (False, None)


def rect_is_occluded_by(
    mon_rect: tuple[int, int, int, int],
    fg_rect: tuple[int, int, int, int],
    *,
    is_zoomed: bool = False,
) -> bool:
    """Return True when fg_rect covers >= 92% of mon_rect or is maximized on it."""
    ml, mt, mr, mb = mon_rect
    fl, ft, fr, fb = fg_rect
    mw, mh = max(0, mr - ml), max(0, mb - mt)
    if mw <= 0 or mh <= 0:
        return False
    il, it = max(ml, fl), max(mt, ft)
    ir, ib = min(mr, fr), min(mb, fb)
    iw, ih = max(0, ir - il), max(0, ib - it)
    if iw <= 0 or ih <= 0:
        return False
    if is_zoomed:
        return True
    return (iw * ih) >= (mw * mh * 0.92)


def _render_size_for_aspect(width: int, height: int, max_width: int) -> tuple[int, int]:
    w = max(1, int(width))
    h = max(1, int(height))
    target_w = min(max_width, w)
    target_h = max(180, int(round(target_w * (h / float(w)))))
    return (max(320, target_w), target_h)


def _screen_pixel_rect(screen) -> tuple[int, int, int, int]:
    """Convert a Qt screen's logical dimensions to its backing pixel dimensions."""
    g = screen.geometry()
    dpr = screen.devicePixelRatio()
    x, y = round(g.x() * dpr), round(g.y() * dpr)
    return (x, y, x + round(g.width() * dpr), y + round(g.height() * dpr))


# ---------------------------------------------------------------------------
# Windows 10 / 11 (legacy WorkerW & 24H2+ Raised Desktop) helpers
# ---------------------------------------------------------------------------

def _win_user32():
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    user32.FindWindowW.restype = wintypes.HWND
    user32.FindWindowExW.argtypes = [wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR]
    user32.FindWindowExW.restype = wintypes.HWND
    user32.SendMessageTimeoutW.argtypes = [
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
        wintypes.UINT,
        wintypes.UINT,
        ctypes.POINTER(ctypes.c_size_t),
    ]
    user32.SendMessageTimeoutW.restype = wintypes.LPARAM
    user32.SetParent.argtypes = [wintypes.HWND, wintypes.HWND]
    user32.SetParent.restype = wintypes.HWND
    user32.SetWindowPos.argtypes = [
        wintypes.HWND,
        wintypes.HWND,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
    ]
    user32.SetWindowPos.restype = wintypes.BOOL
    user32.SetLayeredWindowAttributes.argtypes = [
        wintypes.HWND,
        wintypes.COLORREF,
        wintypes.BYTE,
        wintypes.DWORD,
    ]
    user32.SetLayeredWindowAttributes.restype = wintypes.BOOL
    user32.RedrawWindow.argtypes = [wintypes.HWND, ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT]
    user32.RedrawWindow.restype = wintypes.BOOL
    user32.GetForegroundWindow.argtypes = []
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.IsWindow.argtypes = [wintypes.HWND]
    user32.IsWindow.restype = wintypes.BOOL
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.IsIconic.restype = wintypes.BOOL
    user32.IsZoomed.argtypes = [wintypes.HWND]
    user32.IsZoomed.restype = wintypes.BOOL
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.GetWindowRect.restype = wintypes.BOOL
    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetClassNameW.restype = ctypes.c_int
    user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
    user32.GetWindow.restype = wintypes.HWND
    user32.MapWindowPoints.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.POINTER(wintypes.POINT), wintypes.UINT]
    user32.MapWindowPoints.restype = ctypes.c_int
    if ctypes.sizeof(ctypes.c_void_p) == 8:
        user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
        user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
        user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
    else:
        user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.GetWindowLongW.restype = ctypes.c_long
        user32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
        user32.SetWindowLongW.restype = ctypes.c_long
    return user32


def _get_win_long(user32, hwnd: int, index: int) -> int:
    if hasattr(user32, "GetWindowLongPtrW"):
        return int(user32.GetWindowLongPtrW(hwnd, index))
    return int(user32.GetWindowLongW(hwnd, index))


def _set_win_long(user32, hwnd: int, index: int, value: int) -> int:
    if hasattr(user32, "SetWindowLongPtrW"):
        return int(user32.SetWindowLongPtrW(hwnd, index, value))
    return int(user32.SetWindowLongW(hwnd, index, value))


def find_windows_desktop_host() -> tuple[int, int, str]:
    """Locate the desktop host window for embedding a live wallpaper behind icons.

    Returns (parent_hwnd, insert_after_hwnd, mode) where mode is one of:
      - "raised_24h2": Windows 11 24H2+ Progman with child SHELLDLL_DefView & WorkerW
      - "legacy_workerw": sibling WorkerW behind the WorkerW owning SHELLDLL_DefView
      - "progman_fallback": Progman directly behind SHELLDLL_DefView
      - "none": desktop host not found
    """
    if sys.platform != "win32":
        return (0, 0, "none")
    user32 = _win_user32()
    progman = int(user32.FindWindowW("Progman", None) or 0)
    if not progman:
        return (0, 0, "none")

    result = ctypes.c_size_t(0)
    user32.SendMessageTimeoutW(progman, 0x052C, 0xD, 0x1, _SMTO_NORMAL, 1000, ctypes.byref(result))

    # 1. Check Windows 11 24H2+ raised desktop layout first
    defview = int(user32.FindWindowExW(progman, 0, "SHELLDLL_DefView", None) or 0)
    child_worker = int(user32.FindWindowExW(progman, 0, "WorkerW", None) or 0)
    if defview and child_worker:
        return (progman, defview, "raised_24h2")

    # 2. Legacy layout: trigger split if needed, then find sibling WorkerW behind DefView's WorkerW
    worker_with_defview: list[int] = []
    enum_proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _scan(hwnd, _lp):
        dv = user32.FindWindowExW(hwnd, 0, "SHELLDLL_DefView", None)
        if dv:
            worker_with_defview.append(int(hwnd))
            return False
        return True

    user32.EnumWindows(enum_proc_type(_scan), 0)
    if not worker_with_defview:
        user32.SendMessageTimeoutW(progman, 0x052C, 0, 0, _SMTO_NORMAL, 1000, ctypes.byref(result))
        user32.EnumWindows(enum_proc_type(_scan), 0)

    if worker_with_defview:
        owner = worker_with_defview[0]
        sibling = int(user32.FindWindowExW(0, owner, "WorkerW", None) or 0)
        if sibling and sibling != progman:
            return (sibling, 0, "legacy_workerw")

    if defview:
        return (progman, defview, "progman_fallback")
    return (0, 0, "none")


def enumerate_windows_monitors() -> list[tuple[int, int, int, int]]:
    """Return physical pixel monitor rectangles (left, top, right, bottom)."""
    if sys.platform != "win32":
        return []
    user32 = _win_user32()

    class _MONITORINFO(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("rcMonitor", wintypes.RECT),
            ("rcWork", wintypes.RECT),
            ("dwFlags", wintypes.DWORD),
        ]

    rects: list[tuple[int, int, int, int]] = []
    cb_type = ctypes.WINFUNCTYPE(
        wintypes.BOOL,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.POINTER(wintypes.RECT),
        wintypes.LPARAM,
    )
    user32.GetMonitorInfoW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_MONITORINFO)]
    user32.GetMonitorInfoW.restype = wintypes.BOOL
    user32.EnumDisplayMonitors.argtypes = [ctypes.c_void_p, ctypes.c_void_p, cb_type, wintypes.LPARAM]
    user32.EnumDisplayMonitors.restype = wintypes.BOOL

    def _cb(hmon, _hdc, _lprect, _lp):
        info = _MONITORINFO()
        info.cbSize = ctypes.sizeof(_MONITORINFO)
        if user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
            r = info.rcMonitor
            rects.append((int(r.left), int(r.top), int(r.right), int(r.bottom)))
        return True

    user32.EnumDisplayMonitors(None, None, cb_type(_cb), 0)
    return rects


def _embed_windows_canvas(
    hwnd: int,
    parent_hwnd: int,
    insert_after_hwnd: int,
    mode: str,
    mon_rect: tuple[int, int, int, int],
) -> bool:
    if sys.platform != "win32" or not hwnd or not parent_hwnd:
        return False
    user32 = _win_user32()
    style = _get_win_long(user32, hwnd, _GWL_STYLE)
    style = (style & ~(_WS_POPUP | _WS_CAPTION | _WS_THICKFRAME)) | _WS_CHILD
    _set_win_long(user32, hwnd, _GWL_STYLE, style)

    ex_style = _get_win_long(user32, hwnd, _GWL_EXSTYLE)
    ex_style |= _WS_EX_NOACTIVATE | _WS_EX_TOOLWINDOW | _WS_EX_TRANSPARENT
    if mode in ("raised_24h2", "progman_fallback"):
        ex_style |= _WS_EX_LAYERED
    _set_win_long(user32, hwnd, _GWL_EXSTYLE, ex_style)

    if mode in ("raised_24h2", "progman_fallback"):
        user32.SetLayeredWindowAttributes(hwnd, 0, 255, _LWA_ALPHA)

    user32.SetParent(hwnd, parent_hwnd)

    ml, mt, mr, mb = mon_rect
    pts = (wintypes.POINT * 2)(wintypes.POINT(ml, mt), wintypes.POINT(mr, mb))
    user32.MapWindowPoints(0, parent_hwnd, pts, 2)
    x = int(pts[0].x)
    y = int(pts[0].y)
    w = max(1, int(pts[1].x - pts[0].x))
    h = max(1, int(pts[1].y - pts[0].y))

    flags = _SWP_NOACTIVATE | _SWP_SHOWWINDOW | _SWP_FRAMECHANGED
    z_after = insert_after_hwnd if insert_after_hwnd else 0
    if not z_after:
        flags |= _SWP_NOZORDER
    ok = user32.SetWindowPos(hwnd, z_after, x, y, w, h, flags)
    return bool(ok)


def _ensure_windows_z_order(hwnd: int, insert_after_hwnd: int) -> None:
    """Keep the embedded wallpaper canvas strictly below SHELLDLL_DefView."""
    if sys.platform != "win32" or not hwnd or not insert_after_hwnd:
        return
    try:
        user32 = _win_user32()
        if not user32.IsWindow(hwnd) or not user32.IsWindow(insert_after_hwnd):
            return
        prev = int(user32.GetWindow(hwnd, _GW_HWNDPREV) or 0)
        if prev != insert_after_hwnd:
            user32.SetWindowPos(
                hwnd,
                insert_after_hwnd,
                0,
                0,
                0,
                0,
                _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOACTIVATE,
            )
    except Exception:
        pass


def _detach_windows_canvas(hwnd: int, parent_hwnd: int) -> None:
    if sys.platform != "win32":
        return
    try:
        user32 = _win_user32()
        if hwnd and user32.IsWindow(hwnd):
            user32.SetParent(hwnd, 0)
        if parent_hwnd and user32.IsWindow(parent_hwnd):
            user32.RedrawWindow(
                parent_hwnd,
                None,
                None,
                _RDW_INVALIDATE | _RDW_ERASE | _RDW_ALLCHILDREN | _RDW_UPDATENOW,
            )
    except Exception:
        pass


def is_windows_monitor_occluded(mon_rect: tuple[int, int, int, int], own_hwnds: set[int]) -> bool:
    """Return True if a non-shell maximized/fullscreen foreground window covers mon_rect."""
    if sys.platform != "win32":
        return False
    try:
        user32 = _win_user32()
        fg = int(user32.GetForegroundWindow() or 0)
        if not fg or fg in own_hwnds:
            return False
        if not user32.IsWindow(fg) or not user32.IsWindowVisible(fg) or user32.IsIconic(fg):
            return False
        buf = ctypes.create_unicode_buffer(128)
        user32.GetClassNameW(fg, buf, 128)
        if buf.value in _SHELL_CLASSES:
            return False
        r = wintypes.RECT()
        if not user32.GetWindowRect(fg, ctypes.byref(r)):
            return False
        fg_rect = (int(r.left), int(r.top), int(r.right), int(r.bottom))
        return rect_is_occluded_by(mon_rect, fg_rect, is_zoomed=bool(user32.IsZoomed(fg)))
    except Exception:
        return False


# ---------------------------------------------------------------------------
# macOS desktop-level NSWindow helpers (strictly guarded on darwin)
# ---------------------------------------------------------------------------

def _attach_macos_canvas(hwnd: int) -> bool:
    """Pin an NSView's backing NSWindow directly behind Finder desktop icons."""
    if sys.platform != "darwin" or not hwnd:
        return False
    try:
        objc = ctypes.CDLL("/usr/lib/libobjc.A.dylib")
        ctypes.CDLL("/System/Library/Frameworks/AppKit.framework/AppKit")
        cg = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
        objc.objc_getClass.argtypes = [ctypes.c_char_p]
        objc.objc_getClass.restype = ctypes.c_void_p
        objc.sel_registerName.argtypes = [ctypes.c_char_p]
        objc.sel_registerName.restype = ctypes.c_void_p
        cg.CGWindowLevelForKey.argtypes = [ctypes.c_int32]
        cg.CGWindowLevelForKey.restype = ctypes.c_int32

        def _msg(obj, sel_name: bytes, restype=ctypes.c_void_p, argtypes=(), *args):
            fn = ctypes.CFUNCTYPE(restype, ctypes.c_void_p, ctypes.c_void_p, *argtypes)(("objc_msgSend", objc))
            return fn(obj, objc.sel_registerName(sel_name), *args)

        nsview = ctypes.c_void_p(int(hwnd))
        nswin = _msg(nsview, b"window")
        if not nswin:
            return False

        icon_level = int(cg.CGWindowLevelForKey(_KCG_DESKTOP_ICON_WINDOW_LEVEL_KEY))
        _msg(nswin, b"setLevel:", None, (ctypes.c_long,), icon_level - 1)
        _msg(nswin, b"setCollectionBehavior:", None, (ctypes.c_uint64,), _MAC_DESKTOP_COLLECTION_BEHAVIOR)
        _msg(nswin, b"setIgnoresMouseEvents:", None, (ctypes.c_bool,), True)
        _msg(nswin, b"setHasShadow:", None, (ctypes.c_bool,), False)
        _msg(nswin, b"setOpaque:", None, (ctypes.c_bool,), True)
        _msg(nswin, b"setHidesOnDeactivate:", None, (ctypes.c_bool,), False)
        _msg(nswin, b"orderBack:", None, (ctypes.c_void_p,), None)
        return True
    except Exception as exc:
        log.warning("macOS live wallpaper attach failed: %s", exc)
        return False


def is_macos_screen_locked() -> bool:
    """Best-effort check for macOS screen lock via CGSessionCopyCurrentDictionary."""
    if sys.platform != "darwin":
        return False
    try:
        cg = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
        cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        cg.CGSessionCopyCurrentDictionary.argtypes = []
        cg.CGSessionCopyCurrentDictionary.restype = ctypes.c_void_p
        cf.CFStringCreateWithCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32]
        cf.CFStringCreateWithCString.restype = ctypes.c_void_p
        cf.CFDictionaryGetValue.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        cf.CFDictionaryGetValue.restype = ctypes.c_void_p
        cf.CFBooleanGetValue.argtypes = [ctypes.c_void_p]
        cf.CFBooleanGetValue.restype = ctypes.c_bool
        cf.CFRelease.argtypes = [ctypes.c_void_p]
        cf.CFRelease.restype = None

        sess = cg.CGSessionCopyCurrentDictionary()
        if not sess:
            return False
        key = cf.CFStringCreateWithCString(None, b"CGSSessionScreenIsLocked", 0x08000100)
        locked = False
        try:
            if key:
                val = cf.CFDictionaryGetValue(sess, key)
                if val:
                    locked = bool(cf.CFBooleanGetValue(val))
        finally:
            if key:
                cf.CFRelease(key)
            cf.CFRelease(sess)
        return locked
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Lightweight borderless click-through canvas widget
# ---------------------------------------------------------------------------

def _draw_frame(painter: QPainter, frame: QImage, width: int, height: int) -> None:
    """Fill a physical monitor with the shared frame, preserving its aspect ratio."""
    # Qt always applies the device scale, even after resetTransform(). Avoid
    # rounding a 2560px monitor at 150% to 1707 logical pixels and resampling.
    dpr = painter.device().devicePixelRatioF()
    target = QRectF(0, 0, width / dpr, height / dpr)
    # Shader output is opaque. Copy it without reading the destination.
    painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
    fw, fh = frame.width(), frame.height()
    if (fw, fh) == (width, height):
        painter.drawImage(target, frame)
        return

    # Center-crop the same render for screens of a different shape. Only
    # filter when scaling is necessary (e.g. when running on battery).
    scale = min(fw / width, fh / height)
    sw, sh = width * scale, height * scale
    source = QRectF((fw - sw) / 2, (fh - sh) / 2, sw, sh)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, scale != 1.0)
    painter.drawImage(target, frame, source)


class _DesktopCanvas(QWidget):
    """Opaque desktop host for a direct GL surface or a shared raster frame."""

    def __init__(self, monitor_rect: tuple[int, int, int, int], parent=None) -> None:
        super().__init__(parent)
        self.monitor_rect = monitor_rect
        self._frame: QImage | None = None
        self._gl_window = None
        self._gl_failed = False
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)

    def _release_gl_window(self) -> None:
        if self._gl_window is not None:
            self._gl_window.hide()
            self._gl_window.destroy()
            self._gl_window.deleteLater()
            self._gl_window = None

    def present_direct(self, renderer, preset, width, height, **options) -> bool:
        """Use a native child so the desktop host can keep its layered Windows style."""
        if sys.platform != "win32" or self._gl_failed:
            return False
        try:
            if self._gl_window is None:
                from PySide6.QtGui import QSurface, QWindow

                parent = self.windowHandle()
                if parent is None:
                    return False
                self._gl_window = window = QWindow(parent)
                window.setFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowDoesNotAcceptFocus)
                window.setSurfaceType(QSurface.SurfaceType.OpenGLSurface)
                fmt = renderer.surface_format()
                # The frame timer controls pacing. Waiting for vertical sync
                # here would stall all GUI events for up to a refresh cycle.
                fmt.setSwapInterval(0)
                window.setFormat(fmt)
                window.setGeometry(self.rect())
                window.create()
                hwnd = int(window.winId())
                user32 = _win_user32()
                style = _get_win_long(user32, hwnd, _GWL_EXSTYLE)
                _set_win_long(user32, hwnd, _GWL_EXSTYLE, style | _WS_EX_TRANSPARENT | _WS_EX_NOACTIVATE)
                # Set the exact physical size even when Qt rounds fractional logical pixels.
                if not user32.SetWindowPos(hwnd, 0, 0, 0, width, height, _SWP_NOACTIVATE | _SWP_NOZORDER):
                    raise ctypes.WinError(ctypes.get_last_error())
                window.show()
            if renderer.render_window(self._gl_window, preset, width, height, **options):
                self._frame = None
                return True
            log.warning("Direct wallpaper presentation unavailable, using image frames")
        except Exception as exc:
            log.warning("Could not create direct wallpaper surface: %s", exc)
        self._gl_failed = True
        self._release_gl_window()
        return False

    def set_frame(self, image: QImage) -> None:
        self._release_gl_window()
        self._frame = image
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        if self._frame is not None and not self._frame.isNull():
            left, top, right, bottom = self.monitor_rect
            _draw_frame(p, self._frame, right - left, bottom - top)
        else:
            p.fillRect(self.rect(), Qt.GlobalColor.black)
        p.end()


# ---------------------------------------------------------------------------
# Main controller
# ---------------------------------------------------------------------------

class LiveWallpaperController(QObject):
    """Coordinates offscreen GPU shader rendering, desktop embedding, and power policy."""

    def __init__(
        self, parent=None, *, preview: bool = False,
        lighting_clock: Callable[[], float | None] | None = None,
    ) -> None:
        super().__init__(parent)
        self.preview = bool(preview)
        self._renderer = ShaderWallpaperRenderer()
        self._running = False
        self._system_paused = False
        self._occluded_paused = False
        self._battery_paused = False
        self._preset = "aurora"
        self._preset_from = "aurora"
        self._mix = 1.0
        self._mix_start = 0.0
        self._mix_duration = 0.8
        self._light_target = 0.0
        self._light_current = 0.0
        self._light_from = 0.0
        self._light_start = 0.0
        self._light_duration = 0.5
        self._tint_rgb: Tuple[int, int, int] | None = None
        self._tint_mix = 0.0
        self._own_hwnds: set[int] = set()
        self._parent_hwnd = 0
        self._insert_after_hwnd = 0
        self._embed_mode = "none"
        self._canvases: list[_DesktopCanvas] = []
        self._render_size: tuple[int, int] = (2560, 1440)
        self._direct_allowed = False
        self._max_render_width = 3840
        self._lighting_clock = lighting_clock
        self._hues: dict[str, float] = {}
        self._eclipse_phase: float | None = None
        self._elapsed = 0.0
        self._last_tick: float | None = None
        self._frame_period = 1.0 / 30
        self._deadline = 0.0
        self._screens_hooked = False

        self._frame_timer = QTimer(self)
        self._frame_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._frame_timer.setSingleShot(True)
        self._frame_timer.timeout.connect(self._on_frame)

        self._guard_timer = QTimer(self)
        self._guard_timer.setInterval(500)
        self._guard_timer.timeout.connect(self._tick_guard)

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def preset(self) -> str:
        return self._preset

    @property
    def embed_mode(self) -> str:
        return self._embed_mode

    @property
    def is_paused(self) -> bool:
        return self._system_paused or self._occluded_paused or self._battery_paused

    def _is_headless(self) -> bool:
        if self.preview:
            return True
        if os.environ.get("QT_QPA_PLATFORM", "").lower() == "offscreen":
            return True
        app = QGuiApplication.instance()
        return app is None or app.platformName().lower() == "offscreen"

    def render_static_4k(
        self,
        preset: str,
        *,
        light_mode: bool = False,
        tint_rgb: Tuple[int, int, int] | None = None,
    ) -> QImage | None:
        """Render a 3840x2160 still frame on the GPU, or None if unavailable."""
        if self._is_headless():
            return None
        try:
            slug = normalize_wallpaper_style(preset)
        except ValueError:
            return None
        tint_mix = 0.55 if (tint_rgb is not None and len(tint_rgb) == 3) else 0.0
        return self._renderer.render_qimage(
            slug,
            3840,
            2160,
            time_sec=None,
            light_mode=1.0 if light_mode else 0.0,
            tint_rgb=tint_rgb,
            tint_mix=tint_mix,
        )

    def start(
        self,
        preset: str,
        *,
        light_mode: bool = False,
        tint_rgb: Tuple[int, int, int] | None = None,
        own_hwnds: set[int] | None = None,
    ) -> bool:
        slug = normalize_wallpaper_style(preset)
        self._preset = slug
        self._preset_from = slug
        self._mix = 1.0
        self._light_target = 1.0 if light_mode else 0.0
        self._light_current = self._light_target
        self._light_from = self._light_target
        self._tint_rgb = tuple(int(c) for c in tint_rgb) if tint_rgb and len(tint_rgb) == 3 else None  # type: ignore[assignment]
        self._tint_mix = 0.55 if self._tint_rgb is not None else 0.0
        self._own_hwnds = set(own_hwnds or ())

        if self._is_headless():
            self._running = True
            self._embed_mode = "headless"
            return True

        if not self._renderer.ensure_initialized():
            self._running = False
            return False

        if not self._running:
            self._elapsed = 0.0
            self._last_tick = None
            self._hues.clear()
            self._eclipse_phase = None

        self._destroy_canvases()
        if not self._create_canvases():
            self._running = False
            return False

        self._running = True
        self._system_paused = False
        self._hook_screen_signals(True)
        self._apply_power_policy()
        self._tick_frame(force=True)
        self._guard_timer.start()
        return True

    def stop(self) -> None:
        self._frame_timer.stop()
        self._guard_timer.stop()
        self._hook_screen_signals(False)
        self._destroy_canvases()
        self._running = False
        self._embed_mode = "none"
        self._occluded_paused = False
        self._battery_paused = False

    def set_preset(self, preset: str, *, animate: bool = True) -> None:
        slug = normalize_wallpaper_style(preset)
        if slug == self._preset and self._mix >= 0.999:
            return
        self._preset_from = self._preset
        self._preset = slug
        if animate and self._running and not self.is_paused and not self._is_headless():
            self._mix = 0.0
            self._mix_start = self._elapsed
            self._mix_duration = 0.8
        else:
            self._mix = 1.0
        if self._running and not self._is_headless():
            self._tick_frame(force=True)

    def set_light_mode(self, light_mode: bool, *, animate: bool = True) -> None:
        target = 1.0 if light_mode else 0.0
        if abs(target - self._light_target) < 1e-4:
            return
        self._light_from = self._light_current
        self._light_target = target
        if animate and self._running and not self.is_paused and not self._is_headless():
            self._light_start = self._elapsed
            self._light_duration = 0.5
        else:
            self._light_current = target
        if self._running and not self._is_headless():
            self._tick_frame(force=True)

    def set_tint(self, tint_rgb: Tuple[int, int, int] | None) -> None:
        new_tint = tuple(int(c) for c in tint_rgb) if tint_rgb and len(tint_rgb) == 3 else None
        if new_tint == self._tint_rgb:
            return
        self._tint_rgb = new_tint  # type: ignore[assignment]
        self._tint_mix = 0.55 if new_tint is not None else 0.0
        if self._running and not self._is_headless():
            self._tick_frame(force=True)

    def set_system_paused(self, paused: bool) -> None:
        self._system_paused = bool(paused)
        self._sync_frame_timer()

    def reattach(self) -> None:
        if not self._running or self._is_headless():
            return
        self._destroy_canvases()
        if self._create_canvases():
            self._apply_power_policy()
            self._tick_frame(force=True)
            self._sync_frame_timer()

    def cleanup(self) -> None:
        self.stop()
        self._renderer.cleanup()

    def _hook_screen_signals(self, attach: bool) -> None:
        app = QGuiApplication.instance()
        if app is None or self._screens_hooked == attach:
            return
        try:
            if attach:
                app.screenAdded.connect(self._on_screens_changed)
                app.screenRemoved.connect(self._on_screens_changed)
                self._screens_hooked = True
            else:
                app.screenAdded.disconnect(self._on_screens_changed)
                app.screenRemoved.disconnect(self._on_screens_changed)
                self._screens_hooked = False
        except (RuntimeError, TypeError):
            self._screens_hooked = False

    def _on_screens_changed(self, _screen=None) -> None:
        if self._running and not self._is_headless():
            QTimer.singleShot(350, self.reattach)

    def _update_render_size(self) -> None:
        if self._canvases:
            rects = (canvas.monitor_rect for canvas in self._canvases)
            sizes = ((right - left, bottom - top) for left, top, right, bottom in rects)
            width, height = max(sizes, key=lambda size: size[0] * size[1])
            self._render_size = _render_size_for_aspect(width, height, self._max_render_width)

    def _create_canvases(self) -> bool:
        if sys.platform == "win32":
            parent_hwnd, insert_after, mode = find_windows_desktop_host()
            if not parent_hwnd:
                log.warning("Windows desktop host (Progman/WorkerW) not found")
                return False
            self._parent_hwnd = parent_hwnd
            self._insert_after_hwnd = insert_after
            self._embed_mode = mode
            rects = enumerate_windows_monitors()
            if not rects:
                scr = QGuiApplication.primaryScreen()
                if scr is not None:
                    rects = [_screen_pixel_rect(scr)]
            if not rects:
                return False
            for rect in rects:
                canvas = _DesktopCanvas(rect)
                # Realize & show off-screen BEFORE SetParent/SetWindowPos so Qt never raises it above SHELLDLL_DefView.
                canvas.setGeometry(-32000, -32000, 1, 1)
                canvas.show()
                hwnd = int(canvas.winId())
                self._own_hwnds.add(hwnd)
                if not _embed_windows_canvas(hwnd, parent_hwnd, insert_after, mode, rect):
                    self._own_hwnds.discard(hwnd)
                    canvas.close()
                    canvas.deleteLater()
                    continue
                _ensure_windows_z_order(hwnd, insert_after)
                self._canvases.append(canvas)
            self._update_render_size()
            return bool(self._canvases)

        if sys.platform == "darwin":
            self._embed_mode = "macos_desktop"
            screens = QGuiApplication.screens()
            if not screens:
                return False
            for scr in screens:
                canvas = _DesktopCanvas(_screen_pixel_rect(scr))
                canvas.setGeometry(scr.geometry())
                canvas.show()
                hwnd = int(canvas.winId())
                self._own_hwnds.add(hwnd)
                if not _attach_macos_canvas(hwnd):
                    canvas.close()
                    canvas.deleteLater()
                    continue
                self._canvases.append(canvas)
            self._update_render_size()
            return bool(self._canvases)

        return False

    def _destroy_canvases(self) -> None:
        canvases = self._canvases
        self._canvases = []
        parent_hwnd = self._parent_hwnd
        self._parent_hwnd = 0
        self._insert_after_hwnd = 0
        for canvas in canvases:
            try:
                hwnd = int(canvas.winId())
                self._own_hwnds.discard(hwnd)
                if sys.platform == "win32":
                    canvas._release_gl_window()
                    _detach_windows_canvas(hwnd, parent_hwnd)
                canvas.hide()
                canvas.close()
                canvas.deleteLater()
            except Exception:
                pass

    def _apply_power_policy(self) -> None:
        on_battery, pct = _battery_state()
        should_anim, interval_ms, max_w = compute_live_render_policy(on_battery, pct)
        self._battery_paused = not should_anim
        if max_w != self._max_render_width:
            self._max_render_width = max_w
            self._update_render_size()
        self._direct_allowed = False
        if sys.platform == "win32" and not on_battery and len(self._canvases) == 1:
            left, top, right, bottom = self._canvases[0].monitor_rect
            self._direct_allowed = self._render_size == (right - left, bottom - top)
        # Represent 30/15 Hz exactly. A repeating integer 33 ms timer
        # drifts across display refresh boundaries even without stalls.
        period = 1.0 / round(1000 / interval_ms)
        if period != self._frame_period:
            self._frame_period = period
            self._frame_timer.stop()
        self._sync_frame_timer()

    def _sync_frame_timer(self) -> None:
        if not self._running or self._is_headless() or self.is_paused:
            self._frame_timer.stop()
            self._last_tick = None
        elif not self._frame_timer.isActive():
            # On older Windows Python versions monotonic() advances in
            # ~16 ms increments. Use the same high-resolution clock as RGB.
            self._last_tick = time.perf_counter()
            self._deadline = self._last_tick + self._frame_period
            self._frame_timer.start(round(self._frame_period * 1000))

    def _on_frame(self) -> None:
        self._tick_frame()
        if not self._running or self.is_paused:
            return
        now = time.perf_counter()
        self._deadline += self._frame_period
        # Maintain cadence across small delays, never queue catch-up frames.
        if self._deadline <= now:
            self._deadline = now + self._frame_period
        self._frame_timer.start(max(1, round((self._deadline - now) * 1000)))

    def _tick_guard(self) -> None:
        if not self._running or self._is_headless():
            return
        self._apply_power_policy()
        if sys.platform == "win32":
            if self._insert_after_hwnd:
                for c in self._canvases:
                    _ensure_windows_z_order(int(c.winId()), self._insert_after_hwnd)
            if self._canvases:
                all_occluded = all(
                    is_windows_monitor_occluded(c.monitor_rect, self._own_hwnds)
                    for c in self._canvases
                )
            else:
                all_occluded = True
            self._occluded_paused = all_occluded
        elif sys.platform == "darwin":
            self._occluded_paused = is_macos_screen_locked()
        self._sync_frame_timer()

    @staticmethod
    def _follow_phase(previous: float | None, target: float, step: float) -> float:
        # After unlocking or enabling Sync, rejoin the lighting clock along
        # the shortest arc. Wrapping past one turn should be seamless.
        if previous is None:
            return target
        delta = (target - previous + 0.5) % 1.0 - 0.5
        limit = 0.16 * step
        return (previous + max(-limit, min(limit, delta))) % 1.0

    def _frame_hue(self, slug: str, seconds: float, step: float) -> float:
        effect = WALLPAPER_PRESETS[WALLPAPER_PRESET_INDEX[slug]][2]
        hue = self._follow_phase(self._hues.get(slug), wallpaper_hue(effect, seconds), step)
        self._hues[slug] = hue
        return hue

    def _tick_frame(self, force: bool = False) -> None:
        if not self._running or self._is_headless() or not self._canvases:
            return
        if not force and self.is_paused:
            return
        now = time.perf_counter()
        step = 0.0 if self._last_tick is None else min(now - self._last_tick, 1.5 * self._frame_period)
        self._last_tick = None if self.is_paused else now
        self._elapsed += step
        if self._mix < 1.0:
            self._mix = min(1.0, (self._elapsed - self._mix_start) / self._mix_duration)
        if abs(self._light_current - self._light_target) > 1e-4:
            frac = min(1.0, (self._elapsed - self._light_start) / self._light_duration)
            self._light_current = self._light_from + (self._light_target - self._light_from) * frac
        seconds = self._lighting_clock() if self._lighting_clock else None
        if seconds is None:
            seconds = self._elapsed
        hue = self._frame_hue(self._preset, seconds, step)
        if self._mix < 1.0 and self._preset_from != self._preset:
            old_hue = self._frame_hue(self._preset_from, seconds, step)
        else:
            old_hue = hue
            if self._preset_from != self._preset:
                self._hues.pop(self._preset_from, None)
                self._preset_from = self._preset
        if "eclipse" in (self._preset, self._preset_from):
            target = (seconds * ECLIPSE_ROTATIONS_PER_SECOND) % 1.0
            self._eclipse_phase = self._follow_phase(self._eclipse_phase, target, step)
        else:
            self._eclipse_phase = None
        w, h = self._render_size
        options = dict(
            time_sec=self._elapsed,
            hues=(old_hue, hue),
            eclipse_phase=self._eclipse_phase,
            light_mode=self._light_current,
            preset_from=self._preset_from,
            mix=self._mix,
            tint_rgb=self._tint_rgb,
            tint_mix=self._tint_mix,
        )
        if self._direct_allowed and isinstance(self._canvases[0], _DesktopCanvas):
            if self._canvases[0].present_direct(self._renderer, self._preset, w, h, **options):
                return
        img = self._renderer.render_qimage(self._preset, w, h, **options)
        if img is None or img.isNull():
            return
        for canvas in self._canvases:
            canvas.set_frame(img)
