"""Short, native Windows regression probe for Deskbar's own isolated window.

Run separately from the offscreen suite::

    .venv/Scripts/python.exe tests/native_window_probe.py

All hardware services and status values come from ``preview_ui.make_window``.
The engine is never started, preview mode stays on, and config is never saved.
Only this process's HWND is inspected. This checks Qt's opaque surface and native
window state cleanly.
"""
from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
import time


GWL_STYLE = -16
GWL_EXSTYLE = -20
WS_MINIMIZEBOX = 0x00020000
WS_SYSMENU = 0x00080000
WS_EX_LAYERED = 0x00080000
DEFAULT_OUTPUT = Path(__file__).resolve().parents[1] / "artifacts" / "native-window-probe.json"


def _own_window_api(hwnd):
    """Read only an HWND owned by this diagnostic process."""
    user = ctypes.WinDLL("user32", use_last_error=True)
    user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user.GetWindowThreadProcessId.restype = wintypes.DWORD
    user.IsIconic.argtypes = [wintypes.HWND]
    user.IsIconic.restype = wintypes.BOOL
    get_style = user.GetWindowLongPtrW if ctypes.sizeof(ctypes.c_void_p) == 8 else user.GetWindowLongW
    get_style.argtypes = [wintypes.HWND, ctypes.c_int]
    get_style.restype = ctypes.c_ssize_t
    owner = wintypes.DWORD()
    thread = user.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
    if not thread or owner.value != os.getpid():
        raise AssertionError("The probe may inspect only its own window")
    return user, get_style


def run_probe(output=DEFAULT_OUTPUT):
    """Write a concise diagnostic report and return it, including on failure."""
    report = {
        "status": "failed",
        "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "scope": "isolated HUD; mocked hardware; no config save",
    }
    window = app = None
    try:
        if sys.platform != "win32":
            raise RuntimeError("This probe requires Windows")
        # preview_ui defaults to offscreen. Explicitly select Windows before
        # importing its factory or constructing this probe's QApplication.
        os.environ["QT_QPA_PLATFORM"] = "windows"
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QApplication
        from preview_ui import make_window

        app = QApplication.instance() or QApplication([])
        app.setQuitOnLastWindowClosed(False)
        report["qt_platform"] = app.platformName()
        if app.platformName().lower() != "windows":
            raise RuntimeError("A native Windows QApplication is required; offscreen is not a native test")

        def settle_until(predicate, message, timeout=2):
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                app.processEvents()
                if predicate():
                    return
                QTest.qWait(20)
            raise AssertionError(message)

        window = make_window(app)
        assert window.preview, "Preview safety must remain enabled"
        window.setWindowTitle("Deskbar native regression probe")
        # Avoid inheriting the user's real saved window or lighting settings.
        # The factory creates a fresh config and never starts the RGB engine.
        window.show()
        app.processEvents()
        window._apply_backdrop()
        app.processEvents()
        QTest.qWait(60)
        hwnd = int(window.winId())
        user, get_style = _own_window_api(hwnd)
        style, extended = get_style(hwnd, GWL_STYLE), get_style(hwnd, GWL_EXSTYLE)
        report["native_styles"] = {
            "style": f"0x{style & 0xffffffff:08X}",
            "extended": f"0x{extended & 0xffffffff:08X}",
            "minimize_box": bool(style & WS_MINIMIZEBOX),
            "system_menu": bool(style & WS_SYSMENU),
            "layered": bool(extended & WS_EX_LAYERED),
        }
        assert style & WS_MINIMIZEBOX, "Own HWND is missing WS_MINIMIZEBOX"
        assert style & WS_SYSMENU, "Own HWND is missing WS_SYSMENU"
        assert not (extended & WS_EX_LAYERED), "Opaque Deskbar surface should not use WS_EX_LAYERED"
        backdrop = window._backdrop
        report["backdrop"] = {
            "mode": backdrop.mode,
            "translucent": backdrop.translucent,
            "native_blur": backdrop.enabled,
            "error": backdrop.error,
        }
        assert not backdrop.translucent, "Deskbar expects opaque Windows 11 rendering"

        pixels = window.grab().toImage()
        width, height = pixels.width(), pixels.height()
        center = pixels.pixelColor(width // 2, height // 2)
        report["qt_pixels"] = {
            "size": [width, height],
            "device_pixel_ratio": pixels.devicePixelRatio(),
            "center_rgba": list(center.getRgb()),
        }
        assert center.alpha() == 255, "The opaque window surface must stay fully opaque"

        target_page = 2  # Settings, so restoration also tests preserving navigation.
        window._open_page(target_page)
        app.processEvents()
        QTest.mouseClick(window.btn_minimize, Qt.MouseButton.LeftButton)
        settle_until(lambda: window.isMinimized() and bool(user.IsIconic(hwnd)),
                     "The minimize button did not minimize both the Qt window and native HWND")
        report["minimized"] = {
            "qt": window.isMinimized(),
            "native_iconic": bool(user.IsIconic(hwnd)),
            "still_running": not window._closing,
        }
        assert not window._closing, "Minimize must not shut down the app"
        window._show_hud()
        settle_until(lambda: not window.isMinimized() and not user.IsIconic(hwnd),
                     "Show HUD did not restore both the Qt window and native HWND")
        report["restored"] = {
            "visible": window.isVisible(),
            "same_page": window.stack.currentIndex() == target_page,
            "page": window.stack.currentIndex(),
        }
        assert window.isVisible(), "The restored window must be visible"
        assert window.stack.currentIndex() == target_page, "Restore must preserve the selected function"
        window.config.save.assert_not_called()
        report["status"] = "passed"
    except Exception as exc:
        report["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        if window is not None:
            # preview=True makes shutdown skip config writes and hardware calls.
            window.shutdown()
            window.hide()
            report["config_save_calls"] = window.config.save.call_count
            if window.config.save.call_count:
                report["status"] = "failed"
                report["error"] = "The isolated probe unexpectedly attempted to save config"
            window.deleteLater()
            app.processEvents()
        if app is not None:
            app.quit()
        output = Path(output)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    report = run_probe(args.output)
    print(json.dumps(report, separators=(",", ":")))
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
