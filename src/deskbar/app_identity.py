"""Native Windows app icon, Taskbar AppUserModelID, and Start Menu shortcut helpers."""
from __future__ import annotations

import base64
import ctypes
import sys
if sys.platform == "win32":
    from ctypes import wintypes
else:
    wintypes = None  # type: ignore[assignment]
import logging
import os
from pathlib import Path
import subprocess

APP_USER_MODEL_ID = "Deskbar.App"
APP_DISPLAY_NAME = "Deskbar"
_ICON_SIZES = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]


def repo_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


def launcher_exe_path() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve()
    return repo_root() / "Deskbar.exe"


def icon_path() -> Path:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        candidate = Path(sys._MEIPASS) / "assets" / "deskbar.ico"
        if candidate.exists():
            return candidate
    return repo_root() / "assets" / "deskbar.ico"


def generate_app_icon(output: Path | None = None) -> Path:
    """Render a frameless multi-resolution .ico for the Deskbar app and tray icon."""
    from PIL import Image, ImageDraw

    target = Path(output) if output is not None else icon_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    size = 1024
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Top slider bar, active electric-blue fill, and crisp white knob.
    draw.rounded_rectangle((64, 289, 960, 429), radius=70, fill=(148, 163, 184, 130))
    draw.rounded_rectangle((64, 289, 604, 429), radius=70, fill=(59, 130, 246, 255))
    draw.ellipse(
        (482, 237, 726, 481),
        fill=(255, 255, 255, 255),
        outline=(15, 23, 42, 40),
        width=8,
    )

    # Bottom secondary control bar.
    draw.rounded_rectangle((64, 630, 960, 770), radius=70, fill=(148, 163, 184, 115))
    draw.rounded_rectangle(
        (64, 630, 760, 770),
        radius=70,
        fill=(226, 232, 240, 255),
        outline=(15, 23, 42, 32),
        width=6,
    )

    bitmaps = [img.resize(dims, Image.Resampling.LANCZOS) for dims in _ICON_SIZES]
    bitmaps[-1].save(target, format="ICO", append_images=bitmaps[:-1])
    return target


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_uint32),
        ("Data2", ctypes.c_uint16),
        ("Data3", ctypes.c_uint16),
        ("Data4", ctypes.c_uint8 * 8),
    ]


class _PROPERTYKEY(ctypes.Structure):
    _fields_ = [
        ("fmtid", _GUID),
        ("pid", ctypes.c_uint32),
    ]


class _PROPVARIANT(ctypes.Structure):
    _fields_ = [
        ("vt", ctypes.c_uint16),
        ("wReserved1", ctypes.c_uint16),
        ("wReserved2", ctypes.c_uint16),
        ("wReserved3", ctypes.c_uint16),
        ("pwszVal", ctypes.c_wchar_p),
        ("pad", ctypes.c_uint64),
    ]


_IID_IPROPERTYSTORE = _GUID(0x886D8EEB, 0x8CF2, 0x4446, (ctypes.c_uint8 * 8)(0x8D, 0x02, 0xCD, 0xBA, 0x1D, 0xBD, 0xCF, 0x99))
_PKEY_APPUSERMODEL_GUID = _GUID(0x9F4C2855, 0x9F79, 0x4B39, (ctypes.c_uint8 * 8)(0xA8, 0xD0, 0xE1, 0xD4, 0x2D, 0xE1, 0xD5, 0xF3))
_VT_LPWSTR = 31


def _set_property_store_strings(store_ptr: ctypes.c_void_p, values: dict[int, str]) -> bool:
    if not store_ptr:
        return False
    vtable = ctypes.cast(ctypes.cast(store_ptr, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.POINTER(ctypes.c_void_p))
    release_fn = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vtable[2])
    set_value_fn = ctypes.WINFUNCTYPE(
        ctypes.c_long,
        ctypes.c_void_p,
        ctypes.POINTER(_PROPERTYKEY),
        ctypes.POINTER(_PROPVARIANT),
    )(vtable[6])
    commit_fn = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p)(vtable[7])

    ok = True
    try:
        for pid, text in values.items():
            key = _PROPERTYKEY(_PKEY_APPUSERMODEL_GUID, pid)
            var = _PROPVARIANT(vt=_VT_LPWSTR, pwszVal=text)
            if set_value_fn(store_ptr, ctypes.byref(key), ctypes.byref(var)) < 0:
                ok = False
        if commit_fn(store_ptr) < 0:
            ok = False
    finally:
        release_fn(store_ptr)
    return ok


def set_process_app_id(app_id: str = APP_USER_MODEL_ID) -> bool:
    if sys.platform != "win32" or os.environ.get("QT_QPA_PLATFORM") == "offscreen":
        return False
    try:
        fn = ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID
        fn.argtypes = [ctypes.c_wchar_p]
        fn.restype = ctypes.c_long
        return fn(app_id) == 0
    except Exception:
        return False


def apply_window_app_identity(
    hwnd: int,
    *,
    app_id: str = APP_USER_MODEL_ID,
    relaunch_command: str | None = None,
    display_name: str = APP_DISPLAY_NAME,
    icon_resource: str | None = None,
) -> bool:
    if sys.platform != "win32" or not hwnd or os.environ.get("QT_QPA_PLATFORM") == "offscreen":
        return False
    exe = launcher_exe_path()
    if relaunch_command is None and exe.exists():
        relaunch_command = f'"{exe}"'
    if icon_resource is None:
        if exe.exists():
            icon_resource = f"{exe},0"
        elif icon_path().exists():
            icon_resource = str(icon_path())
    values: dict[int, str] = {5: app_id, 4: display_name}
    if relaunch_command:
        values[2] = relaunch_command
    if icon_resource:
        values[3] = icon_resource
    try:
        fn = ctypes.windll.shell32.SHGetPropertyStoreForWindow
        fn.argtypes = [wintypes.HWND, ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p)]
        fn.restype = ctypes.c_long
        store_ptr = ctypes.c_void_p()
        if fn(wintypes.HWND(hwnd), ctypes.byref(_IID_IPROPERTYSTORE), ctypes.byref(store_ptr)) < 0:
            return False
        return _set_property_store_strings(store_ptr, values)
    except Exception as exc:
        logging.getLogger(__name__).debug("Window AppUserModelID setup skipped: %s", exc)
        return False


def _ps_quote(value: str) -> str:
    return value.replace("'", "''")


def install_start_menu_shortcut(
    target_exe: Path | None = None,
    shortcut_path: Path | None = None,
) -> Path:
    exe = Path(target_exe) if target_exe is not None else launcher_exe_path()
    lnk = (
        Path(shortcut_path)
        if shortcut_path is not None
        else Path(os.environ["APPDATA"]) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Deskbar.lnk"
    )
    lnk.parent.mkdir(parents=True, exist_ok=True)
    script = (
        "$ErrorActionPreference = 'Stop'; "
        "$ws = New-Object -ComObject WScript.Shell; "
        f"$sc = $ws.CreateShortcut('{_ps_quote(str(lnk))}'); "
        f"$sc.TargetPath = '{_ps_quote(str(exe))}'; "
        f"$sc.WorkingDirectory = '{_ps_quote(str(exe.parent))}'; "
        f"$sc.IconLocation = '{_ps_quote(str(exe))},0'; "
        "$sc.Description = 'Deskbar'; "
        "$sc.Save()"
    )
    encoded = base64.b64encode(script.encode("utf-16le")).decode("ascii")
    res = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
        capture_output=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        timeout=15,
    )
    if res.returncode != 0 or not lnk.exists():
        err = res.stderr.decode("utf-8", errors="replace").strip()
        raise OSError(err or "Could not create Start Menu shortcut")

    ole32 = ctypes.windll.ole32
    ole32.CoInitialize.argtypes = [ctypes.c_void_p]
    ole32.CoInitialize.restype = ctypes.c_long
    ole32.CoUninitialize.argtypes = []
    co_hr = ole32.CoInitialize(None)
    try:
        fn = ctypes.windll.shell32.SHGetPropertyStoreFromParsingName
        fn.argtypes = [ctypes.c_wchar_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p)]
        fn.restype = ctypes.c_long
        store_ptr = ctypes.c_void_p()
        hr = fn(str(lnk), None, 2, ctypes.byref(_IID_IPROPERTYSTORE), ctypes.byref(store_ptr))
        if hr < 0 or not _set_property_store_strings(store_ptr, {5: APP_USER_MODEL_ID}):
            raise OSError(f"Could not set AppUserModelID on shortcut (HRESULT {hr:#x})")
    finally:
        if co_hr in (0, 1):
            ole32.CoUninitialize()
    return lnk
