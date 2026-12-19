"""Native macOS global hotkey registration via Carbon RegisterEventHotKey."""
from __future__ import annotations

import ctypes
import logging
import sys
from typing import Callable, Optional

_CMD_KEY = 0x0100
_SHIFT_KEY = 0x0200
_OPTION_KEY = 0x0800
_CONTROL_KEY = 0x1000

_K_EVENT_CLASS_KEYBOARD = 0x6B657962  # 'keyb'
_K_EVENT_HOT_KEY_PRESSED = 5
_HOTKEY_SIGNATURE = 0x44424152  # 'DBAR'
_HOTKEY_ID = 1

_MAC_KEYCODES: dict[str, int] = {
    "A": 0x00,
    "S": 0x01,
    "D": 0x02,
    "F": 0x03,
    "H": 0x04,
    "G": 0x05,
    "Z": 0x06,
    "X": 0x07,
    "C": 0x08,
    "V": 0x09,
    "B": 0x0B,
    "Q": 0x0C,
    "W": 0x0D,
    "E": 0x0E,
    "R": 0x0F,
    "Y": 0x10,
    "T": 0x11,
    "1": 0x12,
    "2": 0x13,
    "3": 0x14,
    "4": 0x15,
    "6": 0x16,
    "5": 0x17,
    "9": 0x19,
    "7": 0x1A,
    "8": 0x1C,
    "0": 0x1D,
    "O": 0x1F,
    "U": 0x20,
    "I": 0x22,
    "P": 0x23,
    "RETURN": 0x24,
    "ENTER": 0x24,
    "L": 0x25,
    "J": 0x26,
    "K": 0x28,
    "N": 0x2D,
    "M": 0x2E,
    "TAB": 0x30,
    "SPACE": 0x31,
    "F5": 0x60,
    "F6": 0x61,
    "F7": 0x62,
    "F3": 0x63,
    "F8": 0x64,
    "F9": 0x65,
    "F11": 0x67,
    "F10": 0x6D,
    "F12": 0x6F,
    "F4": 0x76,
    "F2": 0x78,
    "F1": 0x7A,
}


def parse_macos_hotkey(spec: str) -> Optional[tuple[int, int]]:
    """Parse a shortcut string like 'Ctrl+Shift+Space' into Carbon (modifiers, keycode)."""
    parts = [part.strip().upper() for part in str(spec or "").split("+") if part.strip()]
    if len(parts) < 2:
        return None
    mods = 0
    for part in parts[:-1]:
        if part in ("CTRL", "CONTROL"):
            mods |= _CONTROL_KEY
        elif part == "SHIFT":
            mods |= _SHIFT_KEY
        elif part in ("ALT", "OPTION", "OPT"):
            mods |= _OPTION_KEY
        elif part in ("CMD", "COMMAND", "WIN", "SUPER", "META"):
            mods |= _CMD_KEY
        else:
            return None
    keycode = _MAC_KEYCODES.get(parts[-1])
    if keycode is None or mods == 0:
        return None
    return mods, keycode


class _EventTypeSpec(ctypes.Structure):
    _fields_ = [("eventClass", ctypes.c_uint32), ("eventKind", ctypes.c_uint32)]


class _EventHotKeyID(ctypes.Structure):
    _fields_ = [("signature", ctypes.c_uint32), ("id", ctypes.c_uint32)]


_HANDLER_PROTO = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)


class MacOSGlobalHotkey:
    """Registers a single global shortcut via macOS Carbon without Accessibility permissions."""

    def __init__(self) -> None:
        self._carbon = None
        self._hotkey_ref = ctypes.c_void_p(None)
        self._handler_ref = ctypes.c_void_p(None)
        self._c_handler = None
        self._callback: Optional[Callable[[], None]] = None
        self.registered = False

    def _load_carbon(self):
        if self._carbon is not None:
            return self._carbon
        carbon = ctypes.CDLL("/System/Library/Frameworks/Carbon.framework/Carbon")
        carbon.GetApplicationEventTarget.restype = ctypes.c_void_p
        carbon.InstallEventHandler.argtypes = [
            ctypes.c_void_p,
            _HANDLER_PROTO,
            ctypes.c_uint32,
            ctypes.POINTER(_EventTypeSpec),
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        carbon.InstallEventHandler.restype = ctypes.c_int32
        carbon.RemoveEventHandler.argtypes = [ctypes.c_void_p]
        carbon.RemoveEventHandler.restype = ctypes.c_int32
        carbon.RegisterEventHotKey.argtypes = [
            ctypes.c_uint32,
            ctypes.c_uint32,
            _EventHotKeyID,
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        carbon.RegisterEventHotKey.restype = ctypes.c_int32
        carbon.UnregisterEventHotKey.argtypes = [ctypes.c_void_p]
        carbon.UnregisterEventHotKey.restype = ctypes.c_int32
        self._carbon = carbon
        return carbon

    def register(self, spec: str, callback: Callable[[], None]) -> bool:
        if sys.platform != "darwin":
            return False
        parsed = parse_macos_hotkey(spec)
        if parsed is None:
            return False
        self.unregister()
        mods, keycode = parsed
        try:
            carbon = self._load_carbon()
            target = carbon.GetApplicationEventTarget()
            if not target:
                return False
            self._callback = callback

            def _on_event(_next_handler, _event, _user_data):
                cb = self._callback
                if cb is not None:
                    try:
                        cb()
                    except Exception:
                        logging.getLogger(__name__).exception("macOS hotkey callback failed")
                return 0

            self._c_handler = _HANDLER_PROTO(_on_event)
            evt_type = _EventTypeSpec(_K_EVENT_CLASS_KEYBOARD, _K_EVENT_HOT_KEY_PRESSED)
            handler_ref = ctypes.c_void_p(None)
            if carbon.InstallEventHandler(target, self._c_handler, 1, ctypes.byref(evt_type), None, ctypes.byref(handler_ref)) != 0:
                self._c_handler = None
                return False
            self._handler_ref = handler_ref
            hk_id = _EventHotKeyID(_HOTKEY_SIGNATURE, _HOTKEY_ID)
            hotkey_ref = ctypes.c_void_p(None)
            rc = carbon.RegisterEventHotKey(keycode, mods, hk_id, target, 0, ctypes.byref(hotkey_ref))
            if rc != 0:
                carbon.RemoveEventHandler(self._handler_ref)
                self._handler_ref = ctypes.c_void_p(None)
                self._c_handler = None
                return False
            self._hotkey_ref = hotkey_ref
            self.registered = True
            return True
        except Exception:
            logging.getLogger(__name__).exception("Could not register macOS hotkey %s", spec)
            self.unregister()
            return False

    def unregister(self) -> None:
        if self._carbon is not None:
            if self._hotkey_ref.value:
                try:
                    self._carbon.UnregisterEventHotKey(self._hotkey_ref)
                except Exception:
                    pass
                self._hotkey_ref = ctypes.c_void_p(None)
            if self._handler_ref.value:
                try:
                    self._carbon.RemoveEventHandler(self._handler_ref)
                except Exception:
                    pass
                self._handler_ref = ctypes.c_void_p(None)
        self._c_handler = None
        self._callback = None
        self.registered = False
