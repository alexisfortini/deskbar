"""Adaptive monochrome light/dark design tokens, curated accents, and Qt stylesheet."""
from __future__ import annotations

import ctypes
import sys
if sys.platform == "win32":
    from ctypes import wintypes
else:
    wintypes = None  # type: ignore[assignment]
import os

ACCENT_PRESETS: dict[str, dict[str, dict[str, str]]] = {
    "blue": {
        "dark": {
            "accent": "#0A84FF",
            "accent_hover": "#409CFF",
            "accent_soft": "rgba(10, 132, 255, 0.14)",
            "accent_border": "rgba(10, 132, 255, 0.50)",
            "thumb_on": "#FFFFFF",
            "swatch": "#0A84FF",
        },
        "light": {
            "accent": "#0070F3",
            "accent_hover": "#005BD1",
            "accent_soft": "rgba(0, 112, 243, 0.10)",
            "accent_border": "rgba(0, 112, 243, 0.45)",
            "thumb_on": "#FFFFFF",
            "swatch": "#0070F3",
        },
    },
    "indigo": {
        "dark": {
            "accent": "#5E6AD2",
            "accent_hover": "#7B85E0",
            "accent_soft": "rgba(94, 106, 210, 0.16)",
            "accent_border": "rgba(94, 106, 210, 0.52)",
            "thumb_on": "#FFFFFF",
            "swatch": "#5E6AD2",
        },
        "light": {
            "accent": "#4F46E5",
            "accent_hover": "#4338CA",
            "accent_soft": "rgba(79, 70, 229, 0.10)",
            "accent_border": "rgba(79, 70, 229, 0.45)",
            "thumb_on": "#FFFFFF",
            "swatch": "#4F46E5",
        },
    },
    "emerald": {
        "dark": {
            "accent": "#10B981",
            "accent_hover": "#34D399",
            "accent_soft": "rgba(16, 185, 129, 0.15)",
            "accent_border": "rgba(16, 185, 129, 0.50)",
            "thumb_on": "#07080A",
            "swatch": "#10B981",
        },
        "light": {
            "accent": "#059669",
            "accent_hover": "#047857",
            "accent_soft": "rgba(5, 150, 105, 0.10)",
            "accent_border": "rgba(5, 150, 105, 0.45)",
            "thumb_on": "#FFFFFF",
            "swatch": "#059669",
        },
    },
    "mono": {
        "dark": {
            "accent": "#F4F5F7",
            "accent_hover": "#FFFFFF",
            "accent_soft": "rgba(244, 245, 247, 0.11)",
            "accent_border": "rgba(244, 245, 247, 0.42)",
            "thumb_on": "#07080A",
            "swatch": "#E5E7EB",
        },
        "light": {
            "accent": "#111827",
            "accent_hover": "#374151",
            "accent_soft": "rgba(17, 24, 39, 0.08)",
            "accent_border": "rgba(17, 24, 39, 0.35)",
            "thumb_on": "#FFFFFF",
            "swatch": "#1F2937",
        },
    },
}

LIGHT_TOKENS = {
    "bg": "#EBEEF3",
    "card": "#FFFFFF",
    "card_border": "rgba(17, 24, 39, 0.065)",
    "card_border_top": "rgba(255, 255, 255, 0.92)",
    "subtle": "#E8ECF2",
    "hover": "#DFE4EC",
    "pressed": "#D3DAE6",
    "elevated": "#FFFFFF",
    "bento": "#F5F7FA",
    "pill_bg": "rgba(17, 24, 39, 0.042)",
    "pill_border": "transparent",
    "pill_hover_border": "rgba(17, 24, 39, 0.11)",
    "trough": "rgba(17, 24, 39, 0.048)",
    "border": "rgba(17, 24, 39, 0.09)",
    "border_top": "rgba(255, 255, 255, 0.90)",
    "border_hairline": "rgba(17, 24, 39, 0.065)",
    "border_elevated": "rgba(17, 24, 39, 0.15)",
    "scrim": "rgba(17, 24, 39, 0.22)",
    "toast_bg": "#FFFFFF",
    "toast_border": "rgba(17, 24, 39, 0.14)",
    "text": "#111827",
    "muted": "#4B5563",
    "groove": "#DDE3EC",
    "slider_fill": "#FFFFFF",
    "handle_border": "#9CA3AF",
    "handle_fill": "#FFFFFF",
    "meter_fill": "#374151",
    "sparkline": "#64748B",
    "track_off": "#CBD5E1",
    "segment_active": "#FFFFFF",
    "ok": "#16A34A",
    "warn": "#D97706",
    "error": "#DC2626",
    "error_soft": "rgba(220, 38, 38, 0.08)",
    "error_border": "rgba(220, 38, 38, 0.28)",
    "scroll": "rgba(100, 116, 139, 0.35)",
    "scroll_hover": "rgba(100, 116, 139, 0.60)",
}

DARK_TOKENS = {
    "bg": "#0B0D12",
    "card": "#13161E",
    "card_border": "rgba(255, 255, 255, 0.048)",
    "card_border_top": "rgba(255, 255, 255, 0.085)",
    "subtle": "#181C26",
    "hover": "#202532",
    "pressed": "#282E3D",
    "elevated": "#191D28",
    "bento": "#181C26",
    "pill_bg": "rgba(255, 255, 255, 0.048)",
    "pill_border": "transparent",
    "pill_hover_border": "rgba(255, 255, 255, 0.11)",
    "trough": "rgba(255, 255, 255, 0.032)",
    "border": "rgba(255, 255, 255, 0.08)",
    "border_top": "rgba(255, 255, 255, 0.13)",
    "border_hairline": "rgba(255, 255, 255, 0.055)",
    "border_elevated": "rgba(255, 255, 255, 0.15)",
    "scrim": "rgba(0, 0, 0, 0.44)",
    "toast_bg": "#191D28",
    "toast_border": "rgba(255, 255, 255, 0.14)",
    "text": "#F4F5F7",
    "muted": "#9CA3AF",
    "groove": "#1E222D",
    "slider_fill": "#EAECEF",
    "handle_border": "#D1D5DB",
    "handle_fill": "#FFFFFF",
    "meter_fill": "#CBD5E1",
    "sparkline": "#94A3B8",
    "track_off": "#262933",
    "segment_active": "#2B3245",
    "ok": "#22C55E",
    "warn": "#F59E0B",
    "error": "#F87171",
    "error_soft": "rgba(239, 68, 68, 0.12)",
    "error_border": "rgba(248, 113, 113, 0.32)",
    "scroll": "rgba(148, 163, 184, 0.28)",
    "scroll_hover": "rgba(148, 163, 184, 0.50)",
}


def tokens(dark: bool = False, accent: str = "blue", high_contrast: bool = False) -> dict[str, str]:
    base = dict(DARK_TOKENS if dark else LIGHT_TOKENS)
    key = accent if accent in ACCENT_PRESETS else "blue"
    mode_key = "dark" if dark else "light"
    base.update(ACCENT_PRESETS[key][mode_key])
    if high_contrast:
        if dark:
            base.update(
                {
                    "bg": "#000000",
                    "card": "#0B0B0B",
                    "bento": "#111111",
                    "pill_bg": "#111111",
                    "subtle": "#111111",
                    "hover": "#1F1F1F",
                    "pressed": "#2A2A2A",
                    "elevated": "#0A0A0A",
                    "toast_bg": "#0A0A0A",
                    "border": "#FFFFFF",
                    "card_border": "#FFFFFF",
                    "card_border_top": "#FFFFFF",
                    "pill_border": "#FFFFFF",
                    "pill_hover_border": "#FFFFFF",
                    "trough": "#111111",
                    "border_top": "#FFFFFF",
                    "border_hairline": "#FFFFFF",
                    "border_elevated": "#FFFFFF",
                    "toast_border": "#FFFFFF",
                    "muted": "#E5E7EB",
                }
            )
        else:
            base.update(
                {
                    "bg": "#FFFFFF",
                    "card": "#FFFFFF",
                    "bento": "#F3F4F6",
                    "pill_bg": "#F3F4F6",
                    "subtle": "#F3F4F6",
                    "hover": "#E5E7EB",
                    "pressed": "#D1D5DB",
                    "elevated": "#FFFFFF",
                    "toast_bg": "#FFFFFF",
                    "border": "#000000",
                    "card_border": "#000000",
                    "card_border_top": "#000000",
                    "pill_border": "#000000",
                    "pill_hover_border": "#000000",
                    "trough": "#F3F4F6",
                    "border_top": "#000000",
                    "border_hairline": "#000000",
                    "border_elevated": "#000000",
                    "toast_border": "#000000",
                    "muted": "#111827",
                }
            )
    return base


def is_windows_dark() -> bool:
    """Return True when the OS is configured for Dark mode (Windows or macOS)."""
    if sys.platform == "darwin":
        try:
            import subprocess

            res = subprocess.run(
                ["defaults", "read", "-g", "AppleInterfaceStyle"],
                capture_output=True,
                text=True,
                timeout=2,
            )
            return res.returncode == 0 and res.stdout.strip().lower() == "dark"
        except Exception:
            return True
    if sys.platform != "win32":
        return True
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
        ) as key:
            value, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
        return int(value) == 0
    except OSError:
        return True


def is_high_contrast() -> bool:
    """Return True when Windows High Contrast mode is active."""
    if sys.platform != "win32" or os.environ.get("QT_QPA_PLATFORM") == "offscreen":
        return False
    try:
        class _HIGHCONTRASTW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.UINT),
                ("dwFlags", wintypes.DWORD),
                ("lpszDefaultScheme", ctypes.c_wchar_p),
            ]

        hc = _HIGHCONTRASTW()
        hc.cbSize = ctypes.sizeof(_HIGHCONTRASTW)
        ok = ctypes.windll.user32.SystemParametersInfoW(0x0042, hc.cbSize, ctypes.byref(hc), 0)
        return bool(ok and (hc.dwFlags & 0x0001))
    except Exception:
        return False


def animations_enabled() -> bool:
    """Return True when running interactively and OS UI animations are enabled."""
    if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
        return False
    if sys.platform == "darwin":
        try:
            import subprocess

            res = subprocess.run(
                ["defaults", "read", "com.apple.universalaccess", "reduceMotion"],
                capture_output=True,
                text=True,
                timeout=2,
            )
            return not (res.returncode == 0 and res.stdout.strip() == "1")
        except Exception:
            return True
    if sys.platform != "win32":
        return False
    try:
        enabled = wintypes.BOOL(1)
        ok = ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(enabled), 0)
        return bool(enabled.value) if ok else True
    except Exception:
        return True


def apply_tabular_figures(widget) -> None:
    """Enable OpenType tabular numerals on a widget so numeric updates never jitter."""
    try:
        from PySide6.QtGui import QFont

        font = widget.font()
        if hasattr(font, "setFeature") and hasattr(QFont, "Tag"):
            font.setFeature(QFont.Tag("tnum"), 1)
            widget.setFont(font)
    except Exception:
        pass


def stylesheet(dark: bool = False, accent: str = "blue", high_contrast: bool = False) -> str:
    t = tokens(dark, accent, high_contrast=high_contrast)
    if sys.platform == "darwin":
        body_font = "'.AppleSystemUIFont', 'Helvetica Neue'"
        display_font = "'.AppleSystemUIFont', 'Helvetica Neue'"
        root_bg = (
            ("rgba(11, 13, 18, 0.78)" if dark else "rgba(235, 238, 243, 0.80)")
            if not high_contrast
            else t["bg"]
        )
    else:
        body_font = "'Segoe UI Variable Text', 'Segoe UI'"
        display_font = "'Segoe UI Variable Display', 'Segoe UI Variable Text', 'Segoe UI'"
        root_bg = t["bg"]
    return f"""
        QWidget {{
            font-family: {body_font};
            font-size: 13px;
            color: {t['text']};
        }}
        QWidget#RootContainer {{
            background: {root_bg};
            border: 1px solid {t['border']};
            border-top: 1px solid {t['border_top']};
            border-radius: 10px;
        }}
        QStackedWidget, QScrollArea, QWidget#Page, QWidget#ScrollContent {{
            background: transparent;
            border: none;
        }}
        QLabel {{
            background: transparent;
            border: none;
        }}
        QLabel[role="section"] {{
            font-family: {display_font};
            font-size: 14px;
            font-weight: 600;
            letter-spacing: -0.2px;
            color: {t['text']};
        }}
        QLabel[role="rowTitle"] {{
            font-size: 13px;
            font-weight: 500;
            letter-spacing: 0px;
            color: {t['text']};
        }}
        QLabel[role="muted"] {{
            font-size: 12px;
            letter-spacing: 0.1px;
            color: {t['muted']};
        }}
        QLabel[role="warnText"] {{
            font-size: 12px;
            letter-spacing: 0.1px;
            color: {t['warn']};
        }}
        QLabel[role="value"] {{
            font-size: 12px;
            font-weight: 500;
            letter-spacing: 0.15px;
            color: {t['muted']};
        }}
        QLabel[role="metricLabel"] {{
            font-size: 11px;
            font-weight: 600;
            letter-spacing: 0.35px;
            color: {t['muted']};
        }}
        QLabel[role="metricHero"] {{
            font-family: {display_font};
            font-size: 17px;
            font-weight: 600;
            letter-spacing: -0.4px;
            color: {t['text']};
        }}
        QLabel[role="metricSub"] {{
            font-size: 11px;
            font-weight: 500;
            letter-spacing: 0.1px;
            color: {t['muted']};
        }}
        QLabel[role="settingDesc"] {{
            font-size: 11px;
            letter-spacing: 0.1px;
            color: {t['muted']};
        }}
        QLabel[role="kbdCap"] {{
            font-size: 10px;
            font-weight: 600;
            color: {t['muted']};
            background: {t['subtle']};
            border: 1px solid {t['border']};
            border-radius: 4px;
            padding: 0px 4px;
        }}
        QLabel#ErrorBar {{
            background: {t['error_soft']};
            border: 1px solid {t['error_border']};
            border-radius: 8px;
            padding: 8px 12px;
            font-size: 12px;
            color: {t['error']};
        }}
        QFrame#ToastBar, QFrame#OnboardingBar {{
            background: {t['elevated']};
            border: 1px solid {t['border_elevated']};
            border-radius: 10px;
        }}
        QFrame[role="card"] {{
            background: {t['card']};
            border: 1px solid {t['card_border']};
            border-top: 1px solid {t['card_border_top']};
            border-radius: 12px;
        }}
        QFrame[role="bentoTile"] {{
            background: {t['bento']};
            border: 1px solid {t['card_border']};
            border-radius: 9px;
        }}
        QFrame[role="pillGroup"] {{
            background: {t['pill_bg']};
            border: 1px solid {t['pill_border']};
            border-radius: 7px;
        }}
        QFrame[role="pillGroup"]:hover {{
            border-color: {t['pill_hover_border']};
        }}
        QFrame[role="settingRow"] {{
            background: transparent;
            border: none;
        }}
        QFrame[role="settingRowDivided"] {{
            background: transparent;
            border: none;
            border-bottom: 1px solid {t['border_hairline']};
        }}
        QFrame[role="divider"] {{
            background: {t['border']};
            border: none;
            min-height: 1px;
            max-height: 1px;
        }}
        QFrame[role="headerDivider"] {{
            background: {t['border']};
            border: none;
            min-height: 1px;
            max-height: 1px;
        }}
        QFrame[role="vdivider"] {{
            background: {t['border']};
            border: none;
            min-width: 1px;
            max-width: 1px;
        }}
        QFrame[role="headerVDivider"] {{
            background: {t['border_elevated']};
            border: none;
            min-width: 1px;
            max-width: 1px;
        }}
        QFrame#CommandPalette {{
            background: {t['elevated']};
            border: 1px solid {t['border_elevated']};
            border-radius: 12px;
        }}
        QLineEdit#CommandInput {{
            background: transparent;
            border: none;
            border-bottom: 1px solid {t['border']};
            padding: 8px 10px;
            font-size: 13px;
            color: {t['text']};
        }}
        QPushButton {{
            background: {t['subtle']};
            border: 1px solid {t['border']};
            border-radius: 7px;
            padding: 5px 10px;
            font-size: 12px;
            font-weight: 500;
            color: {t['text']};
        }}
        QPushButton:hover {{
            background: {t['hover']};
        }}
        QPushButton:pressed {{
            background: {t['pressed']};
            border-color: {t['border_elevated']};
        }}
        QPushButton:checked {{
            background: {t['accent_soft']};
            border-color: {t['accent_border']};
            color: {t['accent']};
        }}
        QPushButton:disabled {{
            color: {t['muted']};
            background: {t['subtle']};
            border-color: transparent;
        }}
        QPushButton:focus, QComboBox:focus {{
            border-color: {t['accent']};
        }}
        QPushButton[role="tab"] {{
            background: transparent;
            border: none;
            border-radius: 7px;
            padding: 2px 9px;
            font-size: 12px;
            font-weight: 600;
            letter-spacing: -0.1px;
            color: {t['muted']};
        }}
        QPushButton[role="tab"]:hover {{
            background: transparent;
            color: {t['text']};
        }}
        QPushButton[role="tab"]:pressed {{
            background: transparent;
            color: {t['text']};
        }}
        QPushButton[role="tab"]:checked {{
            background: transparent;
            border: none;
            color: {t['text']};
            font-weight: 600;
        }}
        QPushButton[role="pillSegment"] {{
            background: {t['pill_bg']};
            border: 1px solid {t['pill_border']};
            border-radius: 6px;
            padding: 1px 7px;
            font-size: 11px;
            font-weight: 600;
            color: {t['muted']};
        }}
        QPushButton[role="pillSegment"]:hover {{
            background: {t['hover']};
            border-color: {t['pill_hover_border']};
            color: {t['text']};
        }}
        QPushButton[role="pillSegment"]:checked {{
            background: {t['accent_soft']};
            border-color: {t['accent_border']};
            color: {t['accent']};
            font-weight: 600;
        }}
        QPushButton[role="driveRow"] {{
            background: transparent;
            border: none;
            border-radius: 7px;
            padding: 2px 0px;
            text-align: left;
        }}
        QPushButton[role="driveRow"]:hover {{
            background: {t['subtle']};
        }}
        QPushButton[role="driveRow"]:pressed {{
            background: {t['pressed']};
        }}
        QPushButton[role="cmdRow"] {{
            background: transparent;
            border: none;
            border-radius: 6px;
            padding: 0px;
            text-align: left;
            font-size: 12px;
            font-weight: 500;
            color: {t['text']};
        }}
        QPushButton[role="cmdRow"]:hover,
        QPushButton[role="cmdRow"]:checked {{
            background: {t['accent_soft']};
            color: {t['text']};
        }}
        QPushButton[role="cmdRow"]:pressed {{
            background: {t['pressed']};
        }}
        QLabel[role="cmdCategory"] {{
            font-size: 10px;
            font-weight: 600;
            color: {t['muted']};
            background: {t['subtle']};
            border: 1px solid {t['border_hairline']};
            border-radius: 4px;
            padding: 1px 5px;
        }}
        QLabel[role="cmdAction"] {{
            font-size: 12px;
            font-weight: 500;
            color: {t['text']};
            background: transparent;
        }}
        QLabel[role="cmdShortcut"] {{
            font-size: 10px;
            font-weight: 500;
            color: {t['muted']};
            background: transparent;
        }}
        QLabel[role="cmdFooter"] {{
            font-size: 10px;
            color: {t['muted']};
            border-top: 1px solid {t['border_hairline']};
            padding: 4px 6px 1px 6px;
            background: transparent;
        }}
        QPushButton[role="hotkeyPill"] {{
            background: {t['pill_bg']};
            border: 1px solid {t['pill_border']};
            border-radius: 6px;
            padding: 3px 9px;
            font-size: 11px;
            font-weight: 500;
            letter-spacing: 0.05px;
            color: {t['muted']};
        }}
        QPushButton[role="hotkeyPill"]:hover {{
            background: {t['hover']};
            border-color: {t['pill_hover_border']};
            color: {t['text']};
        }}
        QPushButton[role="hotkeyPill"]:pressed {{
            background: {t['pressed']};
        }}
        QPushButton[role="hotkeyPill"]:checked {{
            background: {t['accent_soft']};
            border-color: {t['accent_border']};
            color: {t['accent']};
        }}
        QPushButton[role="netSegment"] {{
            background: transparent;
            border: none;
            border-radius: 6px;
            padding: 4px 8px;
            font-size: 12px;
            font-weight: 600;
            color: {t['muted']};
        }}
        QPushButton[role="netSegment"]:hover {{
            color: {t['text']};
        }}
        QPushButton[role="netSegment"]:pressed {{
            color: {t['text']};
        }}
        QPushButton[role="netSegment"]:checked {{
            background: transparent;
            border: none;
            color: {t['text']};
            font-weight: 600;
        }}
        QPushButton[role="netSegment"]:disabled {{
            background: transparent;
            color: {t['muted']};
        }}
        QPushButton[role="miniSegment"] {{
            background: transparent;
            border: none;
            border-radius: 5px;
            padding: 0px 7px;
            font-size: 11px;
            font-weight: 600;
            color: {t['muted']};
        }}
        QPushButton[role="miniSegment"]:hover {{
            color: {t['text']};
        }}
        QPushButton[role="miniSegment"]:pressed {{
            color: {t['text']};
        }}
        QPushButton[role="miniSegment"]:checked {{
            background: transparent;
            border: none;
            color: {t['text']};
            font-weight: 600;
        }}
        QPushButton[role="miniSegment"]:disabled {{
            background: transparent;
            color: {t['muted']};
        }}
        QPushButton[role="subtle"] {{
            background: {t['pill_bg']};
            border: 1px solid {t['pill_border']};
            border-radius: 7px;
            padding: 4px 10px;
            font-size: 12px;
            font-weight: 500;
            color: {t['muted']};
        }}
        QPushButton[role="subtle"]:hover {{
            background: {t['hover']};
            border-color: {t['pill_hover_border']};
            color: {t['text']};
        }}
        QPushButton[role="subtle"]:pressed {{
            background: {t['pressed']};
            border-color: {t['pill_hover_border']};
            color: {t['text']};
        }}
        QPushButton[role="subtle"]:disabled {{
            background: {t['subtle']};
            color: {t['muted']};
        }}
        QPushButton[role="chipToggle"] {{
            background: {t['pill_bg']};
            border: 1px solid {t['pill_border']};
            border-radius: 6px;
            padding: 0px 8px;
            font-size: 11px;
            font-weight: 500;
            color: {t['muted']};
        }}
        QPushButton[role="chipToggle"]:hover {{
            background: {t['hover']};
            border-color: {t['pill_hover_border']};
            color: {t['text']};
        }}
        QPushButton[role="chipToggle"]:checked {{
            background: {t['accent_soft']};
            border: 1px solid {t['accent_border']};
            color: {t['accent']};
            font-weight: 600;
        }}
        QPushButton[role="syncRunning"], QPushButton[role="syncRunning"]:disabled {{
            background: {t['accent_soft']};
            border: 1px solid {t['accent_border']};
            border-radius: 7px;
            padding: 4px 8px;
            font-size: 12px;
            font-weight: 600;
            color: {t['accent']};
        }}
        QPushButton[role="ghost"], QPushButton[role="dangerGhost"] {{
            background: transparent;
            border: 1px solid transparent;
            border-radius: 6px;
            padding: 3px 8px;
            font-size: 12px;
            font-weight: 500;
            color: {t['muted']};
        }}
        QPushButton[role="ghost"]:hover, QPushButton[role="dangerGhost"]:hover {{
            background: {t['subtle']};
            color: {t['text']};
        }}
        QPushButton[role="ghost"]:pressed, QPushButton[role="dangerGhost"]:pressed {{
            background: {t['pressed']};
            color: {t['text']};
        }}
        QPushButton[role="ghost"]:checked {{
            background: {t['accent_soft']};
            border-color: {t['accent_border']};
            color: {t['accent']};
        }}
        QPushButton[role="dangerGhost"]:checked {{
            background: {t['error_soft']};
            border-color: {t['error_border']};
            color: {t['error']};
        }}
        QPushButton[role="ghost"]:disabled, QPushButton[role="dangerGhost"]:disabled {{
            color: {t['muted']};
            background: transparent;
        }}
        QPushButton[role="cardAction"] {{
            background: transparent;
            border: 1px solid transparent;
            border-radius: 6px;
            padding: 1px 3px 1px 5px;
            font-size: 12px;
            font-weight: 500;
            color: {t['muted']};
        }}
        QPushButton[role="cardAction"]:hover {{
            background: {t['subtle']};
            color: {t['text']};
        }}
        QPushButton[role="cardAction"]:pressed {{
            background: {t['pressed']};
            color: {t['text']};
        }}
        QPushButton[role="cardAction"]:disabled {{
            color: {t['muted']};
            background: transparent;
        }}
        QPushButton[role="iconGhost"], QPushButton[role="dangerIconGhost"] {{
            background: transparent;
            border: 1px solid transparent;
            border-radius: 6px;
            padding: 0px;
            color: {t['muted']};
        }}
        QPushButton[role="iconGhost"]:hover, QPushButton[role="dangerIconGhost"]:hover {{
            background: {t['subtle']};
            color: {t['text']};
        }}
        QPushButton[role="iconGhost"]:pressed, QPushButton[role="dangerIconGhost"]:pressed {{
            background: {t['pressed']};
            color: {t['text']};
        }}
        QPushButton[role="iconGhost"]:checked {{
            background: {t['accent_soft']};
            border-color: {t['accent_border']};
            color: {t['accent']};
        }}
        QPushButton[role="dangerIconGhost"]:checked {{
            background: {t['error_soft']};
            border-color: {t['error_border']};
            color: {t['error']};
        }}
        QPushButton[role="iconGhost"]:disabled, QPushButton[role="dangerIconGhost"]:disabled {{
            color: {t['muted']};
            background: transparent;
        }}
        QPushButton[role="pillAction"], QPushButton[role="dangerPillAction"] {{
            background: transparent;
            border: none;
            border-radius: 5px;
            padding: 2px 5px 2px 6px;
            font-size: 12px;
            font-weight: 500;
            color: {t['muted']};
        }}
        QPushButton[role="dangerPillAction"] {{
            padding: 2px 5px;
        }}
        QPushButton[role="pillAction"]:hover, QPushButton[role="dangerPillAction"]:hover {{
            background: {t['hover']};
            color: {t['text']};
        }}
        QPushButton[role="pillAction"]:pressed, QPushButton[role="dangerPillAction"]:pressed {{
            background: {t['pressed']};
            color: {t['text']};
        }}
        QPushButton[role="pillAction"]:checked {{
            background: {t['accent_soft']};
            color: {t['accent']};
        }}
        QPushButton[role="dangerPillAction"]:checked {{
            background: {t['error_soft']};
            color: {t['error']};
        }}
        QPushButton[role="pillChevron"] {{
            background: transparent;
            border: none;
            border-radius: 5px;
            padding: 0px;
            color: {t['muted']};
        }}
        QPushButton[role="pillChevron"]:hover {{
            background: {t['hover']};
            color: {t['text']};
        }}
        QPushButton[role="pillChevron"]:pressed {{
            background: {t['pressed']};
            color: {t['text']};
        }}
        QPushButton[role="backGhost"] {{
            background: transparent;
            border: none;
            border-radius: 6px;
            padding: 2px 6px 2px 2px;
            font-size: 12px;
            font-weight: 500;
            color: {t['muted']};
        }}
        QPushButton[role="backGhost"]:hover {{
            background: {t['subtle']};
            color: {t['text']};
        }}
        QPushButton[role="backGhost"]:pressed {{
            background: {t['pressed']};
            color: {t['text']};
        }}
        QPushButton[role="valueBtn"] {{
            background: transparent;
            border: 1px solid transparent;
            border-radius: 5px;
            padding: 2px 6px;
            font-size: 12px;
            font-weight: 500;
            letter-spacing: 0.15px;
            color: {t['muted']};
        }}
        QPushButton[role="valueBtn"]:hover {{
            background: {t['subtle']};
            color: {t['text']};
        }}
        QPushButton[role="valueBtn"]:pressed {{
            background: {t['pressed']};
            color: {t['text']};
        }}
        QPushButton[role="valueBtn"]:disabled {{
            background: transparent;
            border-color: transparent;
            color: {t['muted']};
        }}
        QPushButton[role="valuePill"] {{
            background: {t['pill_bg']};
            border: 1px solid {t['pill_border']};
            border-radius: 6px;
            padding: 1px 6px;
            font-size: 11px;
            font-weight: 600;
            color: {t['muted']};
        }}
        QPushButton[role="valuePill"]:hover {{
            background: {t['hover']};
            border-color: {t['pill_hover_border']};
            color: {t['text']};
        }}
        QPushButton[role="valuePill"]:pressed {{
            background: {t['pressed']};
        }}
        QPushButton[role="footerLink"] {{
            background: transparent;
            border: 1px solid transparent;
            border-radius: 5px;
            padding: 1px 4px;
            font-size: 12px;
            font-weight: 400;
            color: {t['muted']};
        }}
        QPushButton[role="footerLink"]:hover {{
            background: {t['subtle']};
            color: {t['text']};
        }}
        QPushButton[role="footerLink"]:pressed {{
            background: {t['pressed']};
            color: {t['text']};
        }}
        QPushButton[role="footerLink"]:disabled {{
            color: {t['muted']};
            background: transparent;
        }}
        QPushButton[role="footerLink"][updateAvailable="true"] {{
            color: {t['accent']};
            font-weight: 600;
        }}
        QPushButton[role="cmdHintBtn"] {{
            background: transparent;
            border: 1px solid transparent;
            border-radius: 5px;
            padding: 0px;
        }}
        QPushButton[role="cmdHintBtn"]:hover {{
            background: {t['subtle']};
        }}
        QPushButton[role="cmdHintBtn"]:pressed {{
            background: {t['pressed']};
        }}
        QPushButton[role="toastUndo"] {{
            background: transparent;
            border: none;
            border-radius: 5px;
            padding: 2px 7px;
            font-size: 12px;
            font-weight: 600;
            color: {t['accent']};
        }}
        QPushButton[role="toastUndo"]:hover {{
            background: {t['accent_soft']};
        }}
        QPushButton[role="toastUndo"]:pressed {{
            background: {t['pressed']};
        }}
        QPushButton[role="preset"] {{
            background: {t['subtle']};
            border: 1px solid transparent;
            border-radius: 8px;
            padding: 0;
            text-align: left;
            color: {t['text']};
        }}
        QPushButton[role="preset"]:hover {{
            background: {t['hover']};
        }}
        QPushButton[role="preset"]:pressed {{
            background: {t['pressed']};
        }}
        QPushButton[role="preset"]:checked {{
            background: {t['accent_soft']};
            border: 1px solid {t['accent']};
            color: {t['text']};
        }}
        QPushButton[role="preset"]:checked:pressed {{
            background: {t['accent_soft']};
            border: 1px solid {t['accent_hover']};
        }}
        QPushButton[role="windowControl"] {{
            background: transparent;
            border: 1px solid transparent;
            border-radius: 6px;
            padding: 0;
            font-size: 15px;
            color: {t['muted']};
        }}
        QPushButton[role="windowControl"]:hover {{
            background: {t['subtle']};
            color: {t['text']};
        }}
        QPushButton[role="windowControl"]:pressed {{
            background: {t['pressed']};
            color: {t['text']};
        }}
        QComboBox {{
            background: {t['subtle']};
            border: 1px solid {t['card_border']};
            border-radius: 7px;
            padding: 3px 24px 3px 9px;
            min-height: 18px;
            font-size: 12px;
            color: {t['text']};
        }}
        QComboBox:hover {{
            background: {t['hover']};
            border-color: {t['border_elevated']};
        }}
        QComboBox:on {{
            background: {t['pressed']};
        }}
        QComboBox::drop-down {{
            border: none;
            width: 0px;
        }}
        QComboBox::down-arrow {{
            image: none;
        }}
        QComboBox QAbstractItemView {{
            background: {t['elevated']};
            color: {t['text']};
            border: 1px solid {t['border_elevated']};
            border-radius: 7px;
            outline: 0;
            selection-background-color: {t['accent_soft']};
            selection-color: {t['text']};
            padding: 4px;
        }}
        QComboBox QAbstractItemView::item {{
            min-height: 26px;
            padding: 2px 8px;
        }}
        QSlider {{
            border: none;
        }}
        QSlider::groove:horizontal {{
            height: 4px;
            background: {t['groove']};
            border-radius: 2px;
        }}
        QSlider::sub-page:horizontal {{
            background: {t['slider_fill']};
            border-radius: 2px;
        }}
        QSlider::handle:horizontal {{
            background: {t['handle_fill']};
            border: 1.5px solid {t['handle_border']};
            width: 12px;
            height: 12px;
            margin: -5px 0;
            border-radius: 7px;
        }}
        QSlider::handle:horizontal:hover {{
            border-color: {t['text']};
        }}
        QSlider::handle:horizontal:pressed {{
            background: {t['handle_fill']};
            border: 2px solid {t['accent']};
        }}
        QSlider::sub-page:horizontal:disabled {{
            background: {t['muted']};
        }}
        QSlider::handle:horizontal:disabled {{
            border-color: {t['muted']};
        }}
        QProgressBar {{
            background: {t['groove']};
            border: none;
            border-radius: 3px;
            min-height: 5px;
            max-height: 5px;
        }}
        QProgressBar::chunk {{
            background: {t['meter_fill']};
            border-radius: 3px;
        }}
        QProgressBar[role="warn"]::chunk {{
            background: {t['warn']};
        }}
        QScrollBar:vertical {{
            background: transparent;
            width: 6px;
            margin: 2px 0;
        }}
        QScrollBar::handle:vertical {{
            background: {t['scroll']};
            border-radius: 3px;
            min-height: 24px;
        }}
        QScrollBar::handle:vertical:hover {{
            background: {t['scroll_hover']};
        }}
        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
        QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
            height: 0;
            background: transparent;
        }}
        QMenu {{
            background: {t['elevated']};
            color: {t['text']};
            border: 1px solid {t['border_elevated']};
            border-radius: 8px;
            padding: 4px;
        }}
        QMenu::item {{
            padding: 6px 16px;
            border-radius: 5px;
        }}
        QMenu::item:selected {{
            background: {t['accent_soft']};
        }}
        QToolTip {{
            background: {t['elevated']};
            color: {t['text']};
            border: 1px solid {t['border_elevated']};
            border-radius: 6px;
            padding: 5px 8px;
            font-size: 12px;
        }}
        QMessageBox, QDialog, QFileDialog {{
            background: {t['bg']};
            color: {t['text']};
        }}
    """
