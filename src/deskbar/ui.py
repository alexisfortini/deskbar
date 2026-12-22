"""Compact cross-platform Deskbar flyout following docs/DESIGN.md."""
from __future__ import annotations

from copy import deepcopy
import ctypes
import gc
import html
import logging
import os
import pathlib
import subprocess
import sys
import time
if sys.platform == "win32":
    from ctypes import wintypes
else:
    wintypes = None  # type: ignore[assignment]

from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
    QFileInfo,
    QObject,
    QParallelAnimationGroup,
    QPoint,
    QPropertyAnimation,
    QRect,
    QRectF,
    QRunnable,
    QSize,
    QThreadPool,
    Qt,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import (
    QAction,
    QColor,
    QCursor,
    QDesktopServices,
    QFont,
    QFontMetrics,
    QGuiApplication,
    QIcon,
    QKeySequence,
    QPainter,
    QPen,
    QPixmap,
    QShortcut,
)
from PySide6.QtWidgets import (
    QApplication,
    QColorDialog,
    QComboBox,
    QDialog,
    QFileDialog,
    QFileIconProvider,
    QFrame,
    QGraphicsDropShadowEffect,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QStackedWidget,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from . import __version__
from .app_identity import apply_window_app_identity, icon_path
from .backdrop import apply_backdrop
from .config import RGBProfile
from .cooling import POWER_MODE_LABELS, POWER_MODES, format_cooling_summary
from .live_wallpaper import LiveWallpaperController
from .network import NetworkManager
from .performance import (
    PerformanceMonitor,
    format_battery_badge,
    format_bytes_gb,
    format_relative_time,
)
from .presets import PRESETS, PRESET_DESCRIPTIONS, matches_preset
from .startup import StartupManager
from .wallpaper_shaders import (
    WALLPAPER_PRESETS,
    WALLPAPER_PRESET_LABELS,
    effect_to_wallpaper_preset,
    normalize_wallpaper_style,
)
from .theme import (
    ACCENT_PRESETS,
    animations_enabled,
    apply_tabular_figures,
    is_high_contrast,
    is_windows_dark,
    stylesheet,
    tokens,
)
from .updater import UpdateCheckResult, check_for_update, download_and_verify_installer
from .widgets import (
    AccentPicker,
    CleanComboBox,
    ClickSlider,
    HotkeyButton,
    PresetSwatch,
    PresetTile,
    ScrollEdgeFade,
    SegmentedControl,
    SmoothProgressBar,
    Sparkline,
    SpringValue,
    TabBar,
    ToggleSwitch,
    TransitionOverlay,
    WallpaperTile,
    vector_icon,
)

_HOTKEY_ID = 0x4442
_WHITE_TEMPS = (
    ("Candlelight · 2700K", (255, 180, 107)),
    ("Warm White · 3500K", (255, 214, 165)),
    ("Neutral · 4500K", (255, 238, 220)),
    ("Daylight · 5500K", (245, 248, 255)),
    ("Cool White · 6500K", (215, 234, 255)),
)
_WM_HOTKEY = 0x0312
_WM_DEVICECHANGE = 0x0219
_DBT_DEVNODES_CHANGED = 0x0007
_WM_POWERBROADCAST = 0x0218
_PBT_APMSUSPEND = 0x0004
_PBT_APMRESUMESUSPEND = 0x0007
_PBT_APMRESUMEAUTOMATIC = 0x0012
_WM_WTSSESSION_CHANGE = 0x02B1
_WTS_SESSION_LOCK = 0x7
_WTS_SESSION_UNLOCK = 0x8

_MOD_ALT = 0x0001
_MOD_CONTROL = 0x0002
_MOD_SHIFT = 0x0004
_MOD_WIN = 0x0008
_MOD_NOREPEAT = 0x4000

_VK_MAP: dict[str, int] = {
    "SPACE": 0x20,
    "TAB": 0x09,
    "RETURN": 0x0D,
    "ENTER": 0x0D,
    **{chr(code): code for code in range(ord("A"), ord("Z") + 1)},
    **{chr(code): code for code in range(ord("0"), ord("9") + 1)},
    **{f"F{n}": 0x6F + n for n in range(1, 13)},
}


def parse_hotkey(spec: str) -> tuple[int, int] | None:
    """Parse a shortcut like 'Ctrl+Shift+Space' into Win32 (modifiers, vk)."""
    parts = [part.strip().upper() for part in str(spec or "").split("+") if part.strip()]
    if len(parts) < 2:
        return None
    mods = _MOD_NOREPEAT
    for part in parts[:-1]:
        if part in ("CTRL", "CONTROL"):
            mods |= _MOD_CONTROL
        elif part == "SHIFT":
            mods |= _MOD_SHIFT
        elif part in ("ALT", "OPTION", "OPT"):
            mods |= _MOD_ALT
        elif part in ("WIN", "SUPER", "META", "CMD", "COMMAND"):
            mods |= _MOD_WIN
        else:
            return None
    vk = _VK_MAP.get(parts[-1])
    if vk is None or mods == _MOD_NOREPEAT:
        return None
    return mods, vk


def format_countdown(remaining_seconds: float) -> str:
    mins = max(1, int((remaining_seconds + 59) // 60))
    if mins >= 60:
        h, m = divmod(mins, 60)
        return f"{h}h {m}m" if m else f"{h}h"
    return f"{mins}m"


def create_tray_icon(awake: bool = False, accent: str = "#0A84FF", *, template: bool = False) -> QIcon:
    if template and sys.platform == "darwin":
        pix = QPixmap(44, 44)
        pix.fill(Qt.GlobalColor.transparent)
        p = QPainter(pix)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        ink = QColor(0, 0, 0, 255)
        faint = QColor(0, 0, 0, 120)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(faint)
        p.drawRoundedRect(QRectF(4, 11, 36, 6), 3.0, 3.0)
        p.setBrush(ink)
        p.drawRoundedRect(QRectF(4, 11, 20, 6), 3.0, 3.0)
        p.drawEllipse(QRectF(20.0, 8.5, 11.0, 11.0))
        p.setBrush(faint)
        p.drawRoundedRect(QRectF(4, 27, 36, 6), 3.0, 3.0)
        p.setBrush(ink)
        p.drawRoundedRect(QRectF(4, 27, 27, 6), 3.0, 3.0)
        p.drawEllipse(QRectF(27.0, 24.5, 11.0, 11.0))
        if awake:
            p.drawEllipse(QRectF(34.0, 4.0, 7.5, 7.5))
        p.end()
        icon = QIcon(pix)
        icon.setIsMask(True)
        return icon
    ico = icon_path()
    base_pix: QPixmap | None = None
    if ico.exists():
        icon = QIcon(str(ico))
        if not icon.isNull():
            if not awake:
                return icon
            base_pix = icon.pixmap(64, 64)

    if base_pix is None or base_pix.isNull():
        pix = QPixmap(64, 64)
        pix.fill(Qt.GlobalColor.transparent)
        p = QPainter(pix)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(148, 163, 184, 130))
        p.drawRoundedRect(QRectF(4, 18, 56, 9), 4.5, 4.5)
        p.setBrush(QColor(59, 130, 246, 255))
        p.drawRoundedRect(QRectF(4, 18, 34, 9), 4.5, 4.5)
        p.setPen(QPen(QColor(15, 23, 42, 40), 0.75))
        p.setBrush(QColor(255, 255, 255, 255))
        p.drawEllipse(QRectF(30.4, 14.9, 15.2, 15.2))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(148, 163, 184, 115))
        p.drawRoundedRect(QRectF(4, 39, 56, 9), 4.5, 4.5)
        p.setPen(QPen(QColor(15, 23, 42, 32), 0.75))
        p.setBrush(QColor(226, 232, 240, 255))
        p.drawRoundedRect(QRectF(4, 39, 43.5, 9), 4.5, 4.5)
        p.end()
        base_pix = pix

    if not awake:
        return QIcon(base_pix)

    annotated = QPixmap(base_pix)
    p = QPainter(annotated)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    w, h = annotated.width(), annotated.height()
    dot = max(14.0, w * 0.30)
    x = w - dot - 1.0
    y = h - dot - 1.0
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#07080A"))
    p.drawEllipse(QRectF(x - 2.0, y - 2.0, dot + 4.0, dot + 4.0))
    p.setBrush(QColor(accent))
    p.drawEllipse(QRectF(x, y, dot, dot))
    p.end()
    return QIcon(annotated)


class JobSignals(QObject):
    done = Signal(str, object, object)


class Job(QRunnable):
    def __init__(self, key, work, signals):
        super().__init__()
        self.key, self.work, self.signals = key, work, signals

    def run(self):
        result, error = None, None
        try:
            result = self.work()
        except Exception as exc:
            error = exc
            logging.getLogger(__name__).exception("Action failed: %s", self.key)
        self.signals.done.emit(self.key, result, error)


def label(text, role="", wrap=False):
    item = QLabel(text)
    item.setTextFormat(Qt.TextFormat.PlainText)
    if role:
        item.setProperty("role", role)
        if role == "value":
            apply_tabular_figures(item)
    item.setWordWrap(wrap)
    return item


def divider():
    line = QFrame()
    line.setProperty("role", "divider")
    line.setFrameShape(QFrame.Shape.HLine)
    line.setFixedHeight(1)
    return line


def _clear_layout(layout):
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget is not None:
            widget.hide()
            widget.setParent(None)
            widget.deleteLater()
        elif item.layout() is not None:
            _clear_layout(item.layout())


class DeskbarWindow(QMainWindow):
    """Single compact Deskbar flyout with Controls, Performance, and Settings tabs."""

    PAGE_NAMES = ("Controls", "Performance", "Settings")
    COMPACT_SIZE = (396, 512)
    COMPACT_NO_LIGHTING_HEIGHT = 362

    def __init__(
        self,
        config,
        rgb_engine,
        audio_mgr,
        display_mgr,
        cleaner,
        wallpaper_mgr,
        *,
        network_mgr=None,
        startup_mgr=None,
        perf_mgr=None,
        preview=False,
    ):
        super().__init__()
        self.config, self.rgb_engine = config, rgb_engine
        self.audio_mgr, self.display_mgr = audio_mgr, display_mgr
        self.cleaner, self.wallpaper_mgr = cleaner, wallpaper_mgr
        self.network_mgr = network_mgr or NetworkManager()
        self.startup_mgr = startup_mgr or StartupManager()
        self.perf_mgr = perf_mgr or PerformanceMonitor(
            aquasuite_export=getattr(config, "aquasuite_export", "")
        )
        self.preview = preview
        self.live_wallpaper = LiveWallpaperController(
            self, preview=preview, lighting_clock=self._wallpaper_lighting_time,
        )
        self._backdrop = None
        self._backdrop_pending = False
        self._identity_hwnd = None
        self._native_hooks_hwnd: int | None = None
        self._mac_hotkey = None
        self._hotkey_registered = False
        self._wts_registered = False
        self._dark = None
        self._high_contrast = False if preview else is_high_contrast()
        self._accent = config.accent_color if getattr(config, "accent_color", "blue") in ACCENT_PRESETS else "blue"
        self._network_pref = getattr(config, "network_preference", "Automatic")
        self._notifications = []
        self._drag_offset = None
        self._closing = False
        self._in_modal = False
        self._hiding_to_tray = False
        self._suppress_auto_minimize = False
        self._was_minimized = False
        self._auto_hidden_at = 0.0
        self._last_muted = False
        self._last_mic_muted: bool | None = None
        self._last_volume: int | None = None
        self._active_output_index = -1
        self._mixer_expanded = False
        self._app_sessions = []
        self._app_mixer_rows = []
        self._awake_until: float | None = None
        self._entrance_anim: QParallelAnimationGroup | None = None
        self._exit_anim: QParallelAnimationGroup | None = None
        self._resting_pos: QPoint | None = None
        self._cmd_matches: list[tuple[str, object]] = []
        self._cmd_buttons: list[QPushButton] = []
        self._cmd_selected_index = 0
        self._jobs = {}
        self._queued = {}
        self._debounces = {}
        self._debounce_callbacks = {}
        self._throttle_timers = {}
        self._throttle_callbacks = {}
        self._throttle_last_sent = {}
        self._scroll_areas = []
        self._toast_undo_cb = None
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(4)
        self._signals = JobSignals(self)
        self._signals.done.connect(self._finished)
        self._audio_devices = []
        self._input_devices = []
        self._monitors = []
        self._monitor_rows = []
        self._network_adapters = []
        self._drive_rows = []
        self._drive_placeholder_shown = False
        self._sync_task_buttons = {}
        self._running_sync_task: str | None = None
        self._last_perf_snapshot = None
        self._last_gpu_temp: int | None = None
        self._power_mode: str | None = None
        self._cooling_liquid_rows = []
        self._cooling_fan_rows = []
        self._last_cooling_signature = None
        self._initial_poll_done = False
        self._pending_page_refresh = False
        self._gpu_probed = False
        self._last_sync_signature = None
        self._pending_update_url = ""
        self._pending_update: UpdateCheckResult | None = None
        self._icon_provider = QFileIconProvider()
        self._app_icon_cache: dict[tuple[str, str], QPixmap] = {}

        self.setWindowTitle("Deskbar")
        self.setWindowIcon(create_tray_icon())
        self.setWindowFlags(self._window_flags(config.window_pinned))
        if sys.platform == "darwin" and not preview and os.environ.get("QT_QPA_PLATFORM") != "offscreen":
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setFixedSize(*self.COMPACT_SIZE)
        self._build_ui()

        initial_dark = bool(self.display_mgr.is_dark_mode()) if hasattr(self.display_mgr, "is_dark_mode") else is_windows_dark()
        self._apply_theme(initial_dark, self._accent)
        if sys.platform == "darwin" and not preview:
            try:
                QGuiApplication.styleHints().colorSchemeChanged.connect(self._on_macos_color_scheme_changed)
            except Exception:
                pass
        self._setup_tray()

        QShortcut(QKeySequence("Escape"), self, activated=self._escape)
        QShortcut(QKeySequence("Ctrl+1"), self, activated=lambda: self._open_page(0))
        QShortcut(QKeySequence("Ctrl+2"), self, activated=lambda: self._open_page(1))
        QShortcut(QKeySequence("Ctrl+3"), self, activated=lambda: self._open_page(2))
        QShortcut(QKeySequence("Ctrl+K"), self, activated=self._open_command_palette)

        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(350)
        self._save_timer.timeout.connect(self._save_config)

        self._anim_timer = QTimer(self)
        self._anim_timer.setInterval(100)
        self._anim_timer.timeout.connect(self._animate)

        self._status_timer = QTimer(self)
        self._status_timer.setInterval(3000)
        self._status_timer.timeout.connect(self._poll)

        self._network_timer = QTimer(self)
        self._network_timer.setInterval(1500)
        self._network_timer.timeout.connect(self._poll_network)

        self._perf_timer = QTimer(self)
        self._perf_timer.setInterval(2000)
        self._perf_timer.timeout.connect(self._poll_performance)

        self._awake_timer = QTimer(self)
        self._awake_timer.setInterval(15000)
        self._awake_timer.timeout.connect(self._check_awake_expiry)

        self._auto_minimize_timer = QTimer(self)
        self._auto_minimize_timer.setSingleShot(True)
        self._auto_minimize_timer.setInterval(140)
        self._auto_minimize_timer.timeout.connect(self._auto_minimize_if_inactive)

        self._version_reset_timer = QTimer(self)
        self._version_reset_timer.setSingleShot(True)
        self._version_reset_timer.setInterval(3500)
        self._version_reset_timer.timeout.connect(self._reset_version_button)

        self._idle_trim_timer = QTimer(self)
        self._idle_trim_timer.setSingleShot(True)
        self._idle_trim_timer.setInterval(8000)
        self._idle_trim_timer.timeout.connect(self._trim_idle_memory)

        if config.caffeine_enabled and not preview:
            self.display_mgr.set_caffeine(True)
        if config.last_error:
            self._notice(config.last_error, True)
        self._sync_awake_state()
        self._sync_wallpaper_ui()
        QTimer.singleShot(0, self._poll)
        if not preview:
            QTimer.singleShot(0, self._ensure_startup_hooks)
            QTimer.singleShot(200, self._warm_background_tabs)
            if getattr(config, "wallpaper_live", False):
                QTimer.singleShot(250, self._restore_live_wallpaper)
            self._sync_timers()

    def _window_flags(self, pinned: bool):
        return (
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Window
            | Qt.WindowType.WindowMinimizeButtonHint
            | Qt.WindowType.WindowSystemMenuHint
            | (Qt.WindowType.WindowStaysOnTopHint if pinned else Qt.WindowType.Widget)
        )

    def _button(self, text, callback=None, *, checkable=False, role="", tip=""):
        b = QPushButton(text)
        if role:
            b.setProperty("role", role)
        b.setCheckable(checkable)
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        b.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        b.setMinimumHeight(28)
        if callback:
            b.clicked.connect(callback)
        if tip:
            b.setToolTip(tip)
        b.setAccessibleName(tip or text)
        return b

    def _row_height(self, base_px: int, extra_px: int = 16) -> int:
        """Compute dynamic row height so high Windows text scaling never clips rows."""
        return max(base_px, self.fontMetrics().height() + extra_px)

    def _scroll_page(self, *, margins=(16, 10, 16, 10), spacing=9):
        page = QWidget()
        page.setObjectName("ScrollContent")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(*margins)
        layout.setSpacing(spacing)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(page)
        scroll.verticalScrollBar().valueChanged.connect(self._update_scroll_chrome)
        self._scroll_areas.append(scroll)
        self.stack.addWidget(scroll)
        return layout

    def _update_scroll_chrome(self):
        if not hasattr(self, "_scroll_fade") or not hasattr(self, "stack"):
            return
        scroll = self.stack.currentWidget()
        scrolled = isinstance(scroll, QScrollArea) and scroll.verticalScrollBar().value() > 0
        if scrolled:
            self._scroll_fade.setGeometry(0, 0, self.stack.width(), 10)
            self._scroll_fade.show()
            self._scroll_fade.raise_()
        else:
            self._scroll_fade.hide()

    def _build_ui(self):
        self.root = QWidget()
        self.root.setObjectName("RootContainer")
        self.setCentralWidget(self.root)
        root_layout = QVBoxLayout(self.root)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        self.window_bar = QWidget()
        self.window_bar.setObjectName("Page")
        self.window_bar.setFixedHeight(44)
        bar = QHBoxLayout(self.window_bar)
        bar.setContentsMargins(12, 0, 8, 0)
        bar.setSpacing(8)

        _is_mac = sys.platform == "darwin"
        _mod_prefix = "⌘" if _is_mac else "Ctrl+"
        self.btn_tab_controls = self._button("Controls", lambda: self._open_page(0), checkable=True, role="tab", tip=f"Controls · {_mod_prefix}1")
        self.btn_tab_controls.setFixedHeight(24)
        self.btn_tab_controls.setChecked(True)
        self.btn_tab_performance = self._button("Performance", lambda: self._open_page(1), checkable=True, role="tab", tip=f"Performance · {_mod_prefix}2")
        self.btn_tab_performance.setFixedHeight(24)
        self.btn_tab_settings = self._button("Settings", lambda: self._open_page(2), checkable=True, role="tab", tip=f"Settings · {_mod_prefix}3")
        self.btn_tab_settings.setFixedHeight(24)
        self._tab_buttons = (self.btn_tab_controls, self.btn_tab_performance, self.btn_tab_settings)
        self.tab_bar = TabBar(self._tab_buttons, self.window_bar, accent=self._accent)
        bar.addWidget(self.tab_bar)
        bar.addStretch()

        ctrl_box = QHBoxLayout()
        ctrl_box.setSpacing(2)
        self.btn_header_cmd = self._button("", self._open_command_palette, role="windowControl", tip=f"Commands ({_mod_prefix}K)")
        self.btn_header_cmd.setFixedSize(24, 24)
        self.btn_header_cmd.setIconSize(QSize(13, 13))
        self.btn_header_cmd.setAccessibleName("Quick command bar")
        ctrl_box.addWidget(self.btn_header_cmd)

        self.btn_theme_toggle = self._button("", self._toggle_windows_theme, role="windowControl", tip=f"Switch {'macOS' if _is_mac else 'Windows'} Light / Dark mode")
        self.btn_theme_toggle.setFixedSize(24, 24)
        self.btn_theme_toggle.setIconSize(QSize(13, 13))
        self.btn_theme_toggle.setAccessibleName("Toggle Windows Light or Dark mode")
        ctrl_box.addWidget(self.btn_theme_toggle)

        ctrl_box.addSpacing(3)
        header_split = QFrame()
        header_split.setProperty("role", "headerVDivider")
        header_split.setFrameShape(QFrame.Shape.VLine)
        header_split.setFixedHeight(14)
        ctrl_box.addWidget(header_split)
        ctrl_box.addSpacing(3)

        self.btn_minimize = self._button("", self.showMinimized, role="windowControl", tip="Minimize to taskbar")
        self.btn_minimize.setFixedSize(24, 24)
        self.btn_minimize.setIconSize(QSize(12, 12))
        self.btn_minimize.setAccessibleName("Minimize")
        ctrl_box.addWidget(self.btn_minimize)

        self.btn_close = self._button("", self.close, role="windowControl", tip="Close to tray")
        self.btn_close.setFixedSize(24, 24)
        self.btn_close.setIconSize(QSize(12, 12))
        self.btn_close.setAccessibleName("Close to tray")
        ctrl_box.addWidget(self.btn_close)
        bar.addLayout(ctrl_box)

        root_layout.addWidget(self.window_bar)
        self.header_divider = divider()
        self.header_divider.setProperty("role", "headerDivider")
        root_layout.addWidget(self.header_divider)

        self.stack = QStackedWidget()
        self._build_controls()
        self._build_performance()
        self._build_settings()
        self._scroll_fade = ScrollEdgeFade(self.stack)
        root_layout.addWidget(self.stack, 1)

        self._page_transition = TransitionOverlay(self.root)
        self._page_transition.finished.connect(self._on_page_transition_finished)
        self._controls_transition = TransitionOverlay(self.root)
        self._build_command_palette()
        self._build_toast_bar()
        self._build_onboarding_bar()
        self._theme_transition = TransitionOverlay(self.root)

        self.lbl_error = label("", "error", True)
        self.lbl_error.setParent(self.root)
        self.lbl_error.setObjectName("ErrorBar")
        self.lbl_error.hide()
        self.lbl_footer = self.lbl_error
        self._notice_timer = QTimer(self)
        self._notice_timer.setSingleShot(True)
        self._notice_timer.timeout.connect(self.lbl_error.hide)

        self._sync_lighting()

    def _card(self, margins=(12, 8, 12, 10), spacing=6) -> tuple[QFrame, QVBoxLayout]:
        card = QFrame()
        card.setProperty("role", "card")
        clay = QVBoxLayout(card)
        clay.setContentsMargins(*margins)
        clay.setSpacing(spacing)
        return card, clay

    def _build_controls(self):
        host_lay = self._scroll_page(margins=(0, 0, 0, 0), spacing=0)
        self.controls_stack = QStackedWidget()
        host_lay.addWidget(self.controls_stack)

        self.controls_main_page = QWidget()
        self.controls_main_page.setObjectName("Page")
        lay = QVBoxLayout(self.controls_main_page)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(10)

        # 1. Display card
        disp_card, disp_lay = self._card()
        disp_head = QHBoxLayout()
        disp_head.setSpacing(5)
        disp_head.addWidget(label("Display", "section"))

        self.btn_display_input = self._button(
            "Input",
            self._open_display_input_menu,
            role="pillSegment",
            tip="Switch monitor input (HDMI, DisplayPort, USB-C)",
        )
        self.btn_display_input.setFixedHeight(24)
        self.btn_display_input.setIconSize(QSize(10, 10))
        self.btn_display_input.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        self.btn_display_input.setAccessibleName("Switch monitor input")
        self.btn_display_input.hide()
        disp_head.addWidget(self.btn_display_input)
        disp_head.addStretch()

        awake_group = QFrame()
        awake_group.setProperty("role", "pillGroup")
        awake_group.setFixedHeight(24)
        awake_group_lay = QHBoxLayout(awake_group)
        awake_group_lay.setContentsMargins(1, 1, 1, 1)
        awake_group_lay.setSpacing(1)
        self.btn_awake = self._button(
            "Awake",
            self._toggle_awake,
            checkable=True,
            role="pillAction",
            tip="Keep display and PC awake (right-click or ▾ for timer)",
        )
        self.btn_awake.setMinimumHeight(20)
        self.btn_awake.setIconSize(QSize(11, 11))
        self.btn_awake.setAccessibleName("Keep awake")
        self.btn_awake.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.btn_awake.customContextMenuRequested.connect(self._awake_menu)
        awake_group_lay.addWidget(self.btn_awake)

        awake_split = QFrame()
        awake_split.setProperty("role", "vdivider")
        awake_split.setFrameShape(QFrame.Shape.VLine)
        awake_split.setFixedHeight(11)
        awake_group_lay.addWidget(awake_split)

        self.btn_awake_menu = self._button(
            "",
            lambda: self._awake_menu(QPoint(0, self.btn_awake.height())),
            role="pillChevron",
            tip="Keep awake timer options",
        )
        self.btn_awake_menu.setFixedSize(17, 20)
        self.btn_awake_menu.setIconSize(QSize(9, 9))
        self.btn_awake_menu.setAccessibleName("Keep awake timer options")
        awake_group_lay.addWidget(self.btn_awake_menu)
        disp_head.addWidget(awake_group)

        self.btn_sleep_screens = self._button(
            "Sleep",
            lambda: self._run("display-off", self.display_mgr.turn_off_displays),
            role="pillSegment",
            tip="Turn off connected monitors",
        )
        self.btn_sleep_screens.setFixedHeight(24)
        self.btn_sleep_screens.setIconSize(QSize(11, 11))
        self.btn_sleep_screens.setAccessibleName("Sleep screens")
        disp_head.addWidget(self.btn_sleep_screens)
        disp_lay.addLayout(disp_head)

        disp_slider_row = QHBoxLayout()
        disp_slider_row.setContentsMargins(0, 0, 0, 0)
        disp_slider_row.setSpacing(6)
        self.slider_brightness = ClickSlider(Qt.Orientation.Horizontal, icon_name="brightness", dark=True, accent=self._accent)
        self.slider_brightness.setRange(0, 100)
        self.slider_brightness.setValue(self.display_mgr.get_brightness())
        self.slider_brightness.setAccessibleName("Brightness")
        self.slider_brightness.valueChanged.connect(self._on_brightness_slider)
        disp_slider_row.addWidget(self.slider_brightness, 1)

        self.brightness_label = self._button(
            "—",
            lambda: self._set_controls_subview("displays"),
            role="valueBtn",
            tip="Adjust individual monitors",
        )
        apply_tabular_figures(self.brightness_label)
        self.brightness_label.setFixedHeight(22)
        self.brightness_label.setEnabled(False)
        disp_slider_row.addWidget(self.brightness_label)

        self.btn_display_scale = self._button(
            "100%",
            self._open_display_scale_menu,
            role="pillSegment",
            tip="Change Windows display scaling",
        )
        apply_tabular_figures(self.btn_display_scale)
        self.btn_display_scale.setFixedHeight(22)
        self.btn_display_scale.setIconSize(QSize(10, 10))
        self.btn_display_scale.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        self.btn_display_scale.setAccessibleName("Display scaling")
        self.btn_display_scale.hide()
        disp_slider_row.addWidget(self.btn_display_scale)
        disp_lay.addLayout(disp_slider_row)

        self.brightness_hint = label("Monitor brightness unavailable (DDC/CI off).", "muted", True)
        self.brightness_hint.hide()
        disp_lay.addWidget(self.brightness_hint)
        lay.addWidget(disp_card)

        # 2. Unified Audio, Mic Mute & App Mixer Entry card
        audio_card, audio_lay = self._card()
        audio_head = QHBoxLayout()
        audio_head.setSpacing(6)
        audio_head.addWidget(label("Audio", "section"))
        audio_head.addStretch()

        self.mic_group = QFrame()
        self.mic_group.setProperty("role", "pillGroup")
        self.mic_group.setFixedHeight(24)
        mic_group_lay = QHBoxLayout(self.mic_group)
        mic_group_lay.setContentsMargins(1, 1, 1, 1)
        mic_group_lay.setSpacing(1)
        self.btn_mic_mute = self._button("", lambda checked=False: self._toggle_mic_mute(checked), checkable=True, role="dangerPillAction", tip="Mute microphone")
        self.btn_mic_mute.setFixedSize(24, 20)
        self.btn_mic_mute.setIconSize(QSize(12, 12))
        self.btn_mic_mute.setAccessibleName("Mute microphone")
        self.btn_mic_mute.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.btn_mic_mute.customContextMenuRequested.connect(self._mic_menu)
        self.btn_mic_mute.hide()
        mic_group_lay.addWidget(self.btn_mic_mute)

        self.mic_split_divider = QFrame()
        self.mic_split_divider.setProperty("role", "vdivider")
        self.mic_split_divider.setFrameShape(QFrame.Shape.VLine)
        self.mic_split_divider.setFixedHeight(11)
        self.mic_split_divider.hide()
        mic_group_lay.addWidget(self.mic_split_divider)

        self.btn_mic_menu = self._button(
            "",
            lambda: self._mic_menu(QPoint(0, self.btn_mic_mute.height())),
            role="pillChevron",
            tip="Switch microphone input",
        )
        self.btn_mic_menu.setFixedSize(16, 20)
        self.btn_mic_menu.setIconSize(QSize(9, 9))
        self.btn_mic_menu.setAccessibleName("Switch microphone input")
        self.btn_mic_menu.hide()
        mic_group_lay.addWidget(self.btn_mic_menu)
        self.mic_group.hide()
        audio_head.addWidget(self.mic_group)

        self.audio_input_divider = QFrame()
        self.audio_input_divider.setProperty("role", "vdivider")
        self.audio_input_divider.setFrameShape(QFrame.Shape.VLine)
        self.audio_input_divider.setFixedHeight(14)
        self.audio_input_divider.hide()
        audio_head.addWidget(self.audio_input_divider)

        self.btn_app_mixer = self._button("Apps", lambda: self._set_app_mixer_open(True), role="pillSegment", tip="Per-app volume mixer")
        self.btn_app_mixer.setFixedHeight(24)
        self.btn_app_mixer.setIconSize(QSize(10, 10))
        self.btn_app_mixer.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        self.btn_app_mixer.setAccessibleName("App volume mixer")
        self.btn_app_mixer.hide()
        audio_head.addWidget(self.btn_app_mixer)

        self.volume_label = label("—", "value")
        audio_head.addWidget(self.volume_label)

        self.btn_mute = self._button("", lambda checked=False: self._mute(checked), checkable=True, role="iconGhost", tip="Toggle mute")
        self.btn_mute.setFixedSize(20, 22)
        self.btn_mute.setIconSize(QSize(13, 13))
        self.btn_mute.setAccessibleName("Mute")
        audio_head.addWidget(self.btn_mute)
        audio_lay.addLayout(audio_head)

        output_row = QHBoxLayout()
        output_row.setContentsMargins(0, 0, 0, 0)
        output_row.setSpacing(6)
        self.combo_output = CleanComboBox()
        self.combo_output.setAccessibleName("Audio output")
        self.combo_output.setIconSize(QSize(13, 13))
        self.combo_output.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_output.setMinimumContentsLength(12)
        self.combo_output.activated.connect(self._route_audio)
        output_row.addWidget(self.combo_output, 1)

        self.btn_bt_disconnect = self._button(
            "Disconnect",
            self._disconnect_active_bluetooth,
            role="subtle",
            tip="Disconnect active Bluetooth audio device",
        )
        self.btn_bt_disconnect.setFixedWidth(84)
        self.btn_bt_disconnect.hide()
        output_row.addWidget(self.btn_bt_disconnect)
        audio_lay.addLayout(output_row)

        self.slider_volume = ClickSlider(
            Qt.Orientation.Horizontal,
            icon_name="volume_high",
            dark=True,
            accent=self._accent,
            clickable_icon=True,
        )
        self.slider_volume.setRange(0, 100)
        self.slider_volume.setValue(0)
        self.slider_volume.setAccessibleName("Volume")
        self.slider_volume.valueChanged.connect(self._on_volume_slider)
        self.slider_volume.icon_clicked.connect(lambda: self._mute())
        audio_lay.addWidget(self.slider_volume)
        lay.addWidget(audio_card)

        # 3. Lighting card
        self.lighting_section, light_lay = self._card(margins=(12, 8, 12, 8), spacing=6)

        light_head = QHBoxLayout()
        light_head.setSpacing(8)
        light_head.addWidget(label("Lighting", "section"))
        light_head.addStretch()
        self.btn_custom_color = self._button(
            "",
            lambda: self._lighting_color_menu(self.btn_custom_color, QPoint(0, self.btn_custom_color.height())),
            role="iconGhost",
            tip="White temperatures & custom color",
        )
        self.btn_custom_color.setFixedSize(22, 22)
        self.btn_custom_color.setIconSize(QSize(13, 13))
        self.btn_custom_color.setAccessibleName("Custom color and white temperatures")
        light_head.addWidget(self.btn_custom_color)
        self.detail_rgb_toggle = ToggleSwitch(accent=self._accent)
        self.detail_rgb_toggle.setAccessibleName("Lighting enabled")
        self.detail_rgb_toggle.setToolTip("Turn lighting sync on or off")
        self.detail_rgb_toggle.clicked.connect(self._toggle_rgb)
        light_head.addWidget(self.detail_rgb_toggle)
        light_lay.addLayout(light_head)

        grid = QGridLayout()
        grid.setSpacing(6)
        self.preset_buttons = []
        self.preset_swatches = []
        for i, preset in enumerate(PRESETS):
            desc = PRESET_DESCRIPTIONS.get(preset.effect)
            if preset.effect == "static_gradient":
                tip = f"Apply {preset.name} (right-click for custom color / warmth)"
            elif desc:
                tip = f"{preset.name} — {desc} (right-click for solid color)"
            else:
                tip = f"Apply {preset.name}"
            button = PresetTile(tip=tip, dark=True, accent=self._accent)
            button.clicked.connect(lambda checked=False, n=i: self._preset(n))
            button.setFixedHeight(32)
            button.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            button.customContextMenuRequested.connect(lambda pos, b=button: self._lighting_color_menu(b, pos))
            inner = QHBoxLayout(button)
            inner.setContentsMargins(8, 0, 8, 0)
            inner.setSpacing(6)
            swatch = PresetSwatch(preset.colors, preset.effect)
            self.preset_swatches.append(swatch)
            inner.addWidget(swatch)
            name = label(preset.name)
            name.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            inner.addWidget(name, 1)
            self.preset_buttons.append(button)
            grid.addWidget(button, i // 3, i % 3)
        light_lay.addLayout(grid)

        rgb_bright_row = QHBoxLayout()
        rgb_bright_row.setContentsMargins(0, 0, 0, 0)
        rgb_bright_row.setSpacing(8)
        self.slider_rgb_brightness = ClickSlider(
            Qt.Orientation.Horizontal,
            icon_name="brightness",
            dark=True,
            accent=self._accent,
            compact=False,
        )
        self.slider_rgb_brightness.setObjectName("LightingSlider")
        self.slider_rgb_brightness.setRange(5, 100)
        self.slider_rgb_brightness.setValue(max(5, int(self.rgb_engine.active_profile.brightness)))
        self.slider_rgb_brightness.setAccessibleName("Lighting brightness")
        self.slider_rgb_brightness.setToolTip("Adjust lighting brightness")
        self.slider_rgb_brightness.valueChanged.connect(self._rgb_brightness)
        rgb_bright_row.addWidget(self.slider_rgb_brightness, 1)
        self.rgb_brightness_label = label(f"{self.slider_rgb_brightness.value()}%", "value")
        self.rgb_brightness_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.rgb_brightness_label.setFixedWidth(34)
        rgb_bright_row.addWidget(self.rgb_brightness_label)
        light_lay.addLayout(rgb_bright_row)

        light_status_row = QHBoxLayout()
        light_status_row.setContentsMargins(0, 0, 0, 0)
        light_status_row.setSpacing(8)
        self.lighting_status = label("Checking lights…", "muted", True)
        self.lighting_status.setTextFormat(Qt.TextFormat.RichText)
        light_status_row.addWidget(self.lighting_status, 1)
        self.btn_take_over = self._button(
            "Take over",
            self._take_over_lighting,
            role="cardAction",
            tip="Stop conflicting vendor lighting software",
        )
        self.btn_take_over.setMinimumHeight(20)
        self.btn_take_over.hide()
        light_status_row.addWidget(self.btn_take_over)
        light_lay.addLayout(light_status_row)
        lay.addWidget(self.lighting_section)

        # 4. Network card
        net_card, net_lay = self._card()
        net_head = QHBoxLayout()
        net_head.setSpacing(8)
        net_head.addWidget(label("Network", "section"))
        net_head.addStretch()
        self.network_rate_label = label("↓ — · ↑ —", "value")
        apply_tabular_figures(self.network_rate_label)
        net_head.addWidget(self.network_rate_label)
        self.traffic_chart = Sparkline()
        self.traffic_chart.setFixedSize(48, 16)
        net_head.addWidget(self.traffic_chart)
        net_lay.addLayout(net_head)

        self.network_buttons = []
        for display_text, kind in (("Auto", "Automatic"), ("Ethernet", "Ethernet"), ("Wi-Fi", "Wi-Fi")):
            button = self._button(
                display_text,
                lambda checked=False, k=kind: self._prefer_network(k),
                checkable=True,
                role="netSegment",
                tip=f"Prefer {kind}. Windows may request administrator approval.",
            )
            button.setMinimumHeight(24)
            button.setProperty("networkKind", kind)
            self.network_buttons.append(button)
        self.net_segmented = SegmentedControl(self.network_buttons, accent=self._accent)
        net_lay.addWidget(self.net_segmented)
        lay.addWidget(net_card)
        lay.addStretch()

        # In-window Per-App Volume Mixer sub-view (no window expansion, zero scrollbar)
        self.app_mixer_page = QWidget()
        self.app_mixer_page.setObjectName("Page")
        mixer_page_lay = QVBoxLayout(self.app_mixer_page)
        mixer_page_lay.setContentsMargins(12, 10, 12, 10)
        mixer_page_lay.setSpacing(10)

        mixer_head = QHBoxLayout()
        mixer_head.setSpacing(8)
        self.btn_mixer_back = self._button("App volume", lambda: self._set_app_mixer_open(False), role="backGhost", tip="Back to Controls")
        self.btn_mixer_back.setMinimumHeight(24)
        self.btn_mixer_back.setIconSize(QSize(12, 12))
        self.btn_mixer_back.setAccessibleName("Back to Controls")
        mixer_head.addWidget(self.btn_mixer_back)
        mixer_head.addStretch()
        self.mixer_output_label = label("", "muted")
        mixer_head.addWidget(self.mixer_output_label)
        mixer_page_lay.addLayout(mixer_head)

        master_card, master_lay = self._card(margins=(12, 8, 12, 10), spacing=6)
        master_head = QHBoxLayout()
        master_head.setSpacing(6)
        master_head.addWidget(label("Master", "rowTitle"))
        master_head.addStretch()
        self.mixer_master_value = label("—", "value")
        master_head.addWidget(self.mixer_master_value)
        self.btn_mixer_master_mute = self._button("", lambda checked=False: self._mute(checked), checkable=True, role="iconGhost", tip="Toggle mute")
        self.btn_mixer_master_mute.setFixedSize(20, 22)
        self.btn_mixer_master_mute.setIconSize(QSize(13, 13))
        self.btn_mixer_master_mute.setAccessibleName("Mute master volume")
        master_head.addWidget(self.btn_mixer_master_mute)
        master_lay.addLayout(master_head)
        self.slider_mixer_master = ClickSlider(
            Qt.Orientation.Horizontal,
            icon_name="volume_high",
            dark=True,
            accent=self._accent,
            compact=False,
            clickable_icon=True,
        )
        self.slider_mixer_master.setRange(0, 100)
        self.slider_mixer_master.setValue(0)
        self.slider_mixer_master.setAccessibleName("Master volume")
        self.slider_mixer_master.valueChanged.connect(self._on_mixer_master_slider)
        self.slider_mixer_master.icon_clicked.connect(lambda: self._mute())
        master_lay.addWidget(self.slider_mixer_master)
        mixer_page_lay.addWidget(master_card)

        self.app_mixer_container, apps_card_lay = self._card(margins=(12, 8, 12, 10), spacing=0)
        self.app_mixer_layout = QVBoxLayout()
        self.app_mixer_layout.setContentsMargins(0, 0, 0, 0)
        self.app_mixer_layout.setSpacing(6)
        apps_card_lay.addLayout(self.app_mixer_layout)
        mixer_page_lay.addWidget(self.app_mixer_container)

        self.app_mixer_empty = label("No apps playing audio", "muted")
        self.app_mixer_empty.hide()
        mixer_page_lay.addWidget(self.app_mixer_empty)
        mixer_page_lay.addStretch()

        # In-window Per-Monitor Brightness sub-view (zero resize, zero scrollbar)
        self.displays_page = QWidget()
        self.displays_page.setObjectName("Page")
        disp_sub_lay = QVBoxLayout(self.displays_page)
        disp_sub_lay.setContentsMargins(12, 10, 12, 10)
        disp_sub_lay.setSpacing(10)

        disp_sub_head = QHBoxLayout()
        disp_sub_head.setSpacing(8)
        self.btn_displays_back = self._button("Displays", lambda: self._set_controls_subview("main"), role="backGhost", tip="Back to Controls")
        self.btn_displays_back.setMinimumHeight(24)
        self.btn_displays_back.setIconSize(QSize(12, 12))
        self.btn_displays_back.setAccessibleName("Back to Controls")
        disp_sub_head.addWidget(self.btn_displays_back)
        disp_sub_head.addStretch()
        self.displays_count_label = label("", "muted")
        disp_sub_head.addWidget(self.displays_count_label)
        disp_sub_lay.addLayout(disp_sub_head)

        all_disp_card, all_disp_lay = self._card(margins=(12, 8, 12, 10), spacing=6)
        all_disp_head = QHBoxLayout()
        all_disp_head.setSpacing(6)
        all_disp_head.addWidget(label("All displays", "rowTitle"))
        all_disp_head.addStretch()
        self.displays_master_value = label("—", "value")
        all_disp_head.addWidget(self.displays_master_value)
        all_disp_lay.addLayout(all_disp_head)
        self.slider_displays_master = ClickSlider(Qt.Orientation.Horizontal, icon_name="brightness", dark=True, accent=self._accent, compact=False)
        self.slider_displays_master.setRange(0, 100)
        self.slider_displays_master.setValue(self.display_mgr.get_brightness())
        self.slider_displays_master.setAccessibleName("All displays brightness")
        self.slider_displays_master.valueChanged.connect(self._on_displays_master_slider)
        all_disp_lay.addWidget(self.slider_displays_master)
        disp_sub_lay.addWidget(all_disp_card)

        self.monitors_container, mons_card_lay = self._card(margins=(12, 8, 12, 10), spacing=0)
        self.monitors_layout = QVBoxLayout()
        self.monitors_layout.setContentsMargins(0, 0, 0, 0)
        self.monitors_layout.setSpacing(7)
        mons_card_lay.addLayout(self.monitors_layout)
        disp_sub_lay.addWidget(self.monitors_container)
        disp_sub_lay.addStretch()

        self.controls_stack.addWidget(self.controls_main_page)
        self.controls_stack.addWidget(self.app_mixer_page)
        self.controls_stack.addWidget(self.displays_page)
        self.controls_main_page.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        self.app_mixer_page.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Ignored)
        self.displays_page.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Ignored)

    def _build_performance(self):
        host_lay = self._scroll_page(margins=(0, 0, 0, 0), spacing=0)
        self.perf_stack = QStackedWidget()
        host_lay.addWidget(self.perf_stack)

        self.perf_main_page = QWidget()
        self.perf_main_page.setObjectName("Page")
        lay = QVBoxLayout(self.perf_main_page)
        lay.setContentsMargins(12, 8, 12, 8)
        lay.setSpacing(7)

        # Compute card (Power Mode header + CPU/GPU bento mini-cards + Memory + optional Cooling strip)
        compute_card, compute_lay = self._card(margins=(12, 6, 12, 6), spacing=4)
        compute_head = QHBoxLayout()
        compute_head.setSpacing(6)
        compute_head.addWidget(label("Compute", "section"))
        self.battery_label = label("", "muted")
        apply_tabular_figures(self.battery_label)
        self.battery_label.hide()
        compute_head.addWidget(self.battery_label)
        compute_head.addStretch()

        self.power_mode_buttons: list[QPushButton] = []
        _pm_tips = {
            "efficiency": "Quiet — Best power efficiency (BIOS keeps full fan/pump control)",
            "balanced": "Balanced — Adaptive Windows power mode (BIOS keeps full fan/pump control)",
            "performance": "Boost — Best performance (BIOS keeps full fan/pump control)",
        }
        for mode in POWER_MODES:
            btn = QPushButton(POWER_MODE_LABELS[mode])
            btn.setCheckable(True)
            btn.setProperty("role", "miniSegment")
            btn.setProperty("powerMode", mode)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setFocusPolicy(Qt.FocusPolicy.TabFocus)
            btn.setToolTip(_pm_tips[mode])
            btn.setFixedHeight(18)
            btn.clicked.connect(lambda checked=False, m=mode: self._set_power_mode(m))
            self.power_mode_buttons.append(btn)
        self.power_mode_seg = SegmentedControl(self.power_mode_buttons, accent=self._accent)
        self.power_mode_seg.setFixedHeight(22)
        if sys.platform != "win32":
            self.power_mode_seg.hide()
        compute_head.addWidget(self.power_mode_seg)
        compute_lay.addLayout(compute_head)

        bento_row = QHBoxLayout()
        bento_row.setContentsMargins(0, 0, 0, 0)
        bento_row.setSpacing(8)

        cpu_tile = QFrame()
        cpu_tile.setProperty("role", "bentoTile")
        cpu_box_lay = QVBoxLayout(cpu_tile)
        cpu_box_lay.setContentsMargins(10, 5, 10, 5)
        cpu_box_lay.setSpacing(2)
        cpu_head = QHBoxLayout()
        cpu_head.setSpacing(6)
        self.cpu_title = label("CPU", "metricLabel")
        cpu_head.addWidget(self.cpu_title)
        cpu_head.addStretch()
        self.cpu_sub_value = label("", "metricSub")
        apply_tabular_figures(self.cpu_sub_value)
        cpu_head.addWidget(self.cpu_sub_value)
        cpu_box_lay.addLayout(cpu_head)
        cpu_body = QHBoxLayout()
        cpu_body.setSpacing(8)
        self.cpu_value = label("—", "metricHero")
        apply_tabular_figures(self.cpu_value)
        cpu_body.addWidget(self.cpu_value, 0, Qt.AlignmentFlag.AlignBottom)
        self.cpu_sparkline = Sparkline(max_samples=32, fixed_range=(0.0, 100.0))
        self.cpu_sparkline.setFixedHeight(22)
        cpu_body.addWidget(self.cpu_sparkline, 1)
        cpu_box_lay.addLayout(cpu_body)
        bento_row.addWidget(cpu_tile, 1)

        self.gpu_widget = QFrame()
        self.gpu_widget.setProperty("role", "bentoTile")
        gpu_lay = QVBoxLayout(self.gpu_widget)
        gpu_lay.setContentsMargins(10, 5, 10, 5)
        gpu_lay.setSpacing(2)
        gpu_head = QHBoxLayout()
        gpu_head.setSpacing(6)
        self.gpu_title = label("GPU", "metricLabel")
        gpu_head.addWidget(self.gpu_title)
        gpu_head.addStretch()
        self.gpu_sub_value = label("", "metricSub")
        apply_tabular_figures(self.gpu_sub_value)
        gpu_head.addWidget(self.gpu_sub_value)
        gpu_lay.addLayout(gpu_head)
        gpu_body = QHBoxLayout()
        gpu_body.setSpacing(8)
        self.gpu_value = label("—", "metricHero")
        apply_tabular_figures(self.gpu_value)
        gpu_body.addWidget(self.gpu_value, 0, Qt.AlignmentFlag.AlignBottom)
        self.gpu_sparkline = Sparkline(max_samples=32, fixed_range=(0.0, 100.0))
        self.gpu_sparkline.setFixedHeight(22)
        gpu_body.addWidget(self.gpu_sparkline, 1)
        gpu_lay.addLayout(gpu_body)
        bento_row.addWidget(self.gpu_widget, 1)
        compute_lay.addLayout(bento_row)

        mem_box_lay = QVBoxLayout()
        mem_box_lay.setContentsMargins(0, 0, 0, 0)
        mem_box_lay.setSpacing(3)
        mem_head = QHBoxLayout()
        mem_head.setSpacing(8)
        mem_head.addWidget(label("Memory", "rowTitle"))
        mem_head.addStretch()
        self.memory_value = label("—", "value")
        mem_head.addWidget(self.memory_value)
        mem_box_lay.addLayout(mem_head)
        self.memory_bar = SmoothProgressBar(dark=True, accent=self._accent, semantic_mode="load")
        self.memory_bar.setRange(0, 100)
        self.memory_bar.setTextVisible(False)
        mem_box_lay.addWidget(self.memory_bar)
        compute_lay.addLayout(mem_box_lay)

        # Minimal read-only Cooling strip (auto-hidden when no cooling sensors exist)
        self.cooling_divider = QFrame()
        self.cooling_divider.setProperty("role", "divider")
        self.cooling_divider.hide()
        compute_lay.addWidget(self.cooling_divider)

        self.cooling_row = QPushButton("")
        self.cooling_row.setProperty("role", "driveRow")
        self.cooling_row.setCursor(Qt.CursorShape.PointingHandCursor)
        self.cooling_row.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.cooling_row.setFlat(True)
        self.cooling_row.setFixedHeight(self._row_height(20))
        self.cooling_row.setAccessibleName("Cooling sensors (read-only)")
        self.cooling_row.clicked.connect(lambda: self._set_perf_subview("cooling"))
        cool_lay = QHBoxLayout(self.cooling_row)
        cool_lay.setContentsMargins(0, 0, 0, 0)
        cool_lay.setSpacing(6)
        cool_title = label("Cooling", "rowTitle")
        cool_title.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        cool_lay.addWidget(cool_title)
        cool_lay.addStretch()
        self.cooling_summary_label = label("", "value")
        self.cooling_summary_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        cool_lay.addWidget(self.cooling_summary_label)
        self.cooling_row.hide()
        compute_lay.addWidget(self.cooling_row)

        lay.addWidget(compute_card)

        # Storage card
        storage_card, storage_lay = self._card(margins=(12, 6, 12, 6), spacing=3)
        storage_lay.addWidget(label("Storage", "section"))
        self.drives_container = QWidget()
        self.drives_container.setObjectName("Page")
        self.drives_layout = QVBoxLayout(self.drives_container)
        self.drives_layout.setContentsMargins(0, 0, 0, 0)
        self.drives_layout.setSpacing(2)
        self._drive_placeholder_shown = True
        for i in range(2):
            ph = QWidget()
            ph.setObjectName("Page")
            ph.setFixedHeight(self._row_height(26))
            pv = QVBoxLayout(ph)
            pv.setContentsMargins(0, 1, 0, 1)
            pv.setSpacing(2)
            pv.addWidget(label("Loading drives…" if i == 0 else " ", "muted"))
            bar = SmoothProgressBar(dark=True, accent=self._accent, semantic_mode="storage")
            bar.setRange(0, 100)
            bar.setValue(0)
            bar.setTextVisible(False)
            pv.addWidget(bar)
            self.drives_layout.addWidget(ph)
        storage_lay.addWidget(self.drives_container)
        lay.addWidget(storage_card)

        # Sync card
        self.sync_section, sync_lay = self._card(margins=(12, 6, 12, 6), spacing=3)
        self.sync_section.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.sync_section.customContextMenuRequested.connect(self._sync_section_menu)
        sync_lay.addWidget(label("Sync", "section"))
        self.sync_tasks_layout = QVBoxLayout()
        self.sync_tasks_layout.setSpacing(3)
        sync_lay.addLayout(self.sync_tasks_layout)
        self.cloud_sync_label = label("", "muted", True)
        self.cloud_sync_label.hide()
        sync_lay.addWidget(self.cloud_sync_label)
        self.sync_section.hide()
        lay.addWidget(self.sync_section)

        lay.addStretch()

        # In-window Read-Only Cooling sub-view (liquid loop + fans, zero hardware writes)
        self.perf_cooling_page = QWidget()
        self.perf_cooling_page.setObjectName("Page")
        cool_sub_lay = QVBoxLayout(self.perf_cooling_page)
        cool_sub_lay.setContentsMargins(12, 8, 12, 8)
        cool_sub_lay.setSpacing(8)

        cool_sub_head = QHBoxLayout()
        cool_sub_head.setSpacing(8)
        self.btn_cooling_back = self._button(
            "Cooling",
            lambda: self._set_perf_subview("main"),
            role="backGhost",
            tip="Back to Performance",
        )
        self.btn_cooling_back.setMinimumHeight(24)
        self.btn_cooling_back.setIconSize(QSize(12, 12))
        self.btn_cooling_back.setAccessibleName("Back to Performance")
        cool_sub_head.addWidget(self.btn_cooling_back)
        cool_sub_head.addStretch()
        cool_sub_head.addWidget(label("Read-only", "muted"))
        cool_sub_lay.addLayout(cool_sub_head)

        self.cooling_liquid_card, liquid_lay = self._card(margins=(12, 8, 12, 9), spacing=5)
        liquid_lay.addWidget(label("Liquid Loop", "section"))
        self.cooling_liquid_layout = QVBoxLayout()
        self.cooling_liquid_layout.setContentsMargins(0, 0, 0, 0)
        self.cooling_liquid_layout.setSpacing(4)
        liquid_lay.addLayout(self.cooling_liquid_layout)
        self.cooling_liquid_card.hide()
        cool_sub_lay.addWidget(self.cooling_liquid_card)

        self.cooling_fans_card, fans_lay = self._card(margins=(12, 8, 12, 9), spacing=5)
        fans_lay.addWidget(label("Fans", "section"))
        self.cooling_fans_layout = QVBoxLayout()
        self.cooling_fans_layout.setContentsMargins(0, 0, 0, 0)
        self.cooling_fans_layout.setSpacing(4)
        fans_lay.addLayout(self.cooling_fans_layout)
        self.cooling_fans_card.hide()
        cool_sub_lay.addWidget(self.cooling_fans_card)

        cool_footer = QHBoxLayout()
        cool_footer.setContentsMargins(0, 0, 0, 0)
        cool_footer.setSpacing(6)
        self.cooling_sources_label = label("", "muted", True)
        cool_footer.addWidget(self.cooling_sources_label, 1)
        self.btn_link_aquasuite = self._button(
            "Link aquasuite…",
            self._open_aquasuite_dialog,
            role="footerLink",
            tip="Point Deskbar at a custom aquasuite Shared Memory export name or XML file (read-only)",
        )
        self.btn_link_aquasuite.setFixedHeight(20)
        if sys.platform != "win32":
            self.btn_link_aquasuite.hide()
        cool_footer.addWidget(self.btn_link_aquasuite)
        cool_sub_lay.addLayout(cool_footer)
        cool_sub_lay.addStretch()

        self.perf_stack.addWidget(self.perf_main_page)
        self.perf_stack.addWidget(self.perf_cooling_page)
        self.perf_cooling_page.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Ignored)

    def _build_settings(self):
        lay = self._scroll_page(margins=(12, 7, 12, 7), spacing=6)

        # General card
        gen_card, gen_lay = self._card(margins=(12, 6, 12, 6), spacing=0)
        gen_lay.addWidget(label("General", "section"))

        is_mac = sys.platform == "darwin"
        startup_title = "Start with macOS" if is_mac else "Start with Windows"
        startup_tip = "Start Deskbar in the menu bar when you sign in to macOS" if is_mac else "Start Deskbar in the tray when you sign in to Windows"
        self.btn_startup = ToggleSwitch(accent=self._accent)
        self.btn_startup.setAccessibleName(startup_title)
        self.btn_startup.setToolTip(startup_tip)
        self.btn_startup.clicked.connect(self._toggle_startup)
        gen_lay.addWidget(self._setting_row(startup_title, "Open quietly at sign-in" if is_mac else "Open quietly in the tray at sign-in", self.btn_startup, divider=True))

        self.btn_boot_light = ToggleSwitch(accent=self._accent)
        self.btn_boot_light.setAccessibleName("Sign-in screen light")
        self.btn_boot_light.setToolTip("Light the keyboard on the Windows sign-in screen. Windows may request administrator approval.")
        self.btn_boot_light.clicked.connect(self._toggle_boot_light)
        self.boot_light_row = self._setting_row("Sign-in screen light", "Light keyboard before signing in", self.btn_boot_light, divider=True)
        if is_mac:
            self.boot_light_row.hide()
        gen_lay.addWidget(self.boot_light_row)

        self.btn_pin = ToggleSwitch(accent=self._accent)
        self.btn_pin.setChecked(bool(self.config.window_pinned))
        self.btn_pin.setAccessibleName("Keep window on top")
        self.btn_pin.setToolTip("Keep Deskbar open when clicking outside")
        self.btn_pin.clicked.connect(self._toggle_pin)
        gen_lay.addWidget(self._setting_row("Keep window on top", "Stay open when clicking outside", self.btn_pin, divider=not is_mac))

        shortcut_ctrl = QWidget()
        shortcut_ctrl.setObjectName("Page")
        sc_lay = QHBoxLayout(shortcut_ctrl)
        sc_lay.setContentsMargins(0, 0, 0, 0)
        sc_lay.setSpacing(8)
        self.btn_hotkey_record = HotkeyButton(self.config.hotkey)
        self.btn_hotkey_record.setToolTip("Click to record a custom shortcut")
        self.btn_hotkey_record.hotkey_changed.connect(self._change_hotkey)
        sc_lay.addWidget(self.btn_hotkey_record)
        self.btn_hotkey = ToggleSwitch(accent=self._accent)
        self.btn_hotkey.setChecked(bool(self.config.hotkey_enabled))
        self.btn_hotkey.setAccessibleName("Global shortcut")
        self.btn_hotkey.setToolTip(f"Toggle Deskbar from anywhere with {self.config.hotkey}")
        self.btn_hotkey.clicked.connect(self._toggle_hotkey)
        sc_lay.addWidget(self.btn_hotkey)
        self.hotkey_subtitle = label("Show or hide from anywhere", "settingDesc")
        self.hotkey_row = self._setting_row("Global shortcut", self.hotkey_subtitle, shortcut_ctrl, divider=True)
        if sys.platform not in ("win32", "darwin"):
            self.hotkey_row.hide()
        gen_lay.addWidget(self.hotkey_row)

        accent_row = QHBoxLayout()
        accent_row.setContentsMargins(0, 2, 0, 0)
        accent_row.setSpacing(12)
        accent_row.addWidget(label("Accent", "rowTitle"))
        accent_row.addStretch()
        self.accent_picker = AccentPicker(self._accent)
        self.accent_picker.accent_selected.connect(self._set_accent)
        accent_row.addWidget(self.accent_picker)
        gen_lay.addLayout(accent_row)
        lay.addWidget(gen_card)

        # Wallpaper card (2x3 shader presets + Live toggle + Sync with Lighting)
        wall_card, wall_lay = self._card(margins=(12, 6, 12, 7), spacing=5)
        wall_head = QHBoxLayout()
        wall_head.setSpacing(5)
        wall_head.addWidget(label("Wallpaper", "section"))
        wall_head.addStretch()
        self.btn_wallpaper_sync = self._button(
            "Sync",
            self._toggle_wallpaper_sync,
            checkable=True,
            role="chipToggle",
            tip="Keep wallpaper and lighting presets synced together",
        )
        self.btn_wallpaper_sync.setFixedHeight(20)
        self.btn_wallpaper_sync.setChecked(bool(getattr(self.config, "wallpaper_sync_lighting", True)))
        wall_head.addWidget(self.btn_wallpaper_sync)

        live_lbl = label("Live", "settingDesc")
        wall_head.addWidget(live_lbl)
        self.btn_wallpaper_live = ToggleSwitch(accent=self._accent)
        self.btn_wallpaper_live.setChecked(bool(getattr(self.config, "wallpaper_live", False)))
        self.btn_wallpaper_live.setAccessibleName("Live wallpaper")
        self.btn_wallpaper_live.setToolTip("Animate wallpaper slowly behind desktop icons (auto-pauses when covered)")
        self.btn_wallpaper_live.clicked.connect(self._toggle_wallpaper_live)
        wall_head.addWidget(self.btn_wallpaper_live)

        wall_split = QFrame()
        wall_split.setProperty("role", "vdivider")
        wall_split.setFrameShape(QFrame.Shape.VLine)
        wall_split.setFixedHeight(12)
        wall_head.addWidget(wall_split)

        self.btn_custom_wallpaper = self._button("Image…", self._custom_wallpaper, role="cardAction", tip="Set a custom static wallpaper image")
        self.btn_custom_wallpaper.setFixedHeight(20)
        wall_head.addWidget(self.btn_custom_wallpaper)
        wall_lay.addLayout(wall_head)

        wall_grid = QGridLayout()
        wall_grid.setContentsMargins(0, 0, 0, 0)
        wall_grid.setHorizontalSpacing(5)
        wall_grid.setVerticalSpacing(4)
        self.wallpaper_buttons = []
        for idx, (slug, title, _eff) in enumerate(WALLPAPER_PRESETS):
            w_btn = WallpaperTile(title, slug, dark=True, accent=self._accent)
            w_btn.setFixedHeight(30)
            w_btn.clicked.connect(lambda checked=False, s=slug: self._wallpaper(s))
            self.wallpaper_buttons.append(w_btn)
            wall_grid.addWidget(w_btn, idx // 3, idx % 3)
            wall_grid.setColumnStretch(idx % 3, 1)
        wall_lay.addLayout(wall_grid)
        lay.addWidget(wall_card)

        # Lighting apps card
        self.lighting_apps_section, app_lay = self._card(margins=(12, 6, 12, 6), spacing=0)
        app_head = QHBoxLayout()
        app_head.setSpacing(8)
        app_head.addWidget(label("Lighting apps", "section"))
        app_head.addStretch()
        self.btn_test_colors = self._button("Test colors", self._check_colors, role="cardAction", tip="Check solid Red/Green/Blue across all devices")
        self.btn_test_colors.setFixedHeight(20)
        app_head.addWidget(self.btn_test_colors)
        app_lay.addLayout(app_head)

        self.razer_status = label("Not running", "settingDesc")
        self.btn_stop_razer = self._button("Stop", lambda: self._stop_vendor(True, False), role="subtle", tip="Stop Razer utilities and services")
        self.btn_stop_razer.setFixedWidth(58)
        self.btn_stop_razer.setMinimumHeight(22)
        self.razer_row = self._setting_row("Razer", self.razer_status, self.btn_stop_razer, divider=True)
        app_lay.addWidget(self.razer_row)

        self.msi_status = label("Not running", "settingDesc")
        self.btn_stop_msi = self._button("Stop", lambda: self._stop_vendor(False, True), role="subtle", tip="Stop MSI Mystic Light only (keeps MSI Center cooling intact)")
        self.btn_stop_msi.setFixedWidth(58)
        self.btn_stop_msi.setMinimumHeight(22)
        self.msi_row = self._setting_row("MSI", self.msi_status, self.btn_stop_msi, divider=False)
        app_lay.addWidget(self.msi_row)
        self.rgb_setup_hint = label(
            "Supports MSI, Razer, Windows Dynamic Lighting & OpenRGB (127.0.0.1:6742).",
            "muted",
            True,
        )
        self.rgb_setup_hint.hide()
        app_lay.addWidget(self.rgb_setup_hint)
        lay.addWidget(self.lighting_apps_section)

        lay.addStretch()
        footer_row = QHBoxLayout()
        footer_row.setContentsMargins(0, 0, 0, 0)
        footer_row.setSpacing(6)
        self.btn_version = self._button(
            f"Deskbar {__version__}",
            self._check_updates,
            role="footerLink",
            tip="Click to check for updates",
        )
        self.btn_version.setFixedHeight(20)
        footer_row.addWidget(self.btn_version)
        footer_row.addStretch()
        self.btn_open_logs = self._button(
            "Logs",
            self._open_logs_folder,
            role="footerLink",
            tip="Open Deskbar logs folder",
        )
        self.btn_open_logs.setFixedHeight(20)
        footer_row.addWidget(self.btn_open_logs)

        self.hidden_sync_row = QWidget()
        self.hidden_sync_row.setObjectName("Page")
        hs_lay = QHBoxLayout(self.hidden_sync_row)
        hs_lay.setContentsMargins(0, 0, 0, 0)
        hs_lay.setSpacing(4)
        self.btn_restore_hidden_sync = self._button(
            "Restore sync",
            self._restore_hidden_sync_tasks,
            role="footerLink",
            tip="Show all hidden sync tasks on the Performance tab",
        )
        self.btn_restore_hidden_sync.setFixedHeight(20)
        hs_lay.addWidget(self.btn_restore_hidden_sync)
        footer_row.addWidget(self.hidden_sync_row)
        self._sync_hidden_sync_row()

        cmd_key = "⌘K" if sys.platform == "darwin" else "Ctrl+K"
        self.btn_cmd_hint = self._button("", self._open_command_palette, role="cmdHintBtn", tip=f"Open command palette ({cmd_key})")
        self.btn_cmd_hint.setFixedHeight(20)
        cmd_hint_lay = QHBoxLayout(self.btn_cmd_hint)
        cmd_hint_lay.setContentsMargins(4, 0, 2, 0)
        cmd_hint_lay.setSpacing(5)
        cmd_txt_lbl = label("Commands", "settingDesc")
        cmd_txt_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        cmd_key_lbl = label(cmd_key, "kbdCap")
        cmd_key_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        cmd_hint_lay.addWidget(cmd_txt_lbl)
        cmd_hint_lay.addWidget(cmd_key_lbl)
        cmd_f = QFont(self.font())
        cmd_f.setPixelSize(11)
        kbd_f = QFont(self.font())
        kbd_f.setPixelSize(10)
        kbd_f.setWeight(QFont.Weight.DemiBold)
        cmd_w = QFontMetrics(cmd_f).horizontalAdvance("Commands")
        kbd_w = QFontMetrics(kbd_f).horizontalAdvance(cmd_key) + 12
        total_cmd_w = 4 + cmd_w + 5 + kbd_w + 10
        self.btn_cmd_hint.setMinimumWidth(total_cmd_w)
        self.btn_cmd_hint.setFixedWidth(total_cmd_w)
        footer_row.addWidget(self.btn_cmd_hint)
        lay.addLayout(footer_row)

    def _build_command_palette(self):
        self.cmd_scrim = QWidget(self.root)
        self.cmd_scrim.setObjectName("CommandScrim")
        self.cmd_scrim.installEventFilter(self)
        self.cmd_scrim.hide()

        self.cmd_overlay = QFrame(self.root)
        self.cmd_overlay.setObjectName("CommandPalette")
        shadow = QGraphicsDropShadowEffect(self.cmd_overlay)
        shadow.setBlurRadius(28)
        shadow.setOffset(0, 8)
        shadow.setColor(QColor(0, 0, 0, 150))
        self._cmd_shadow = shadow
        self.cmd_overlay.setGraphicsEffect(shadow)
        self.cmd_overlay.hide()
        self._cmd_slide_spring = SpringValue(48.0, response=0.20, parent=self, epsilon=0.5)
        self._cmd_slide_spring.value_changed.connect(lambda y: self.cmd_overlay.move(16, int(round(y))))

        cl = QVBoxLayout(self.cmd_overlay)
        cl.setContentsMargins(6, 4, 6, 6)
        cl.setSpacing(2)

        self.cmd_input = QLineEdit()
        self.cmd_input.setObjectName("CommandInput")
        self.cmd_input.setPlaceholderText("Type a command…")
        self.cmd_input.setAccessibleName("Quick command bar")
        self.cmd_input.textChanged.connect(self._update_command_results)
        self.cmd_input.installEventFilter(self)
        cl.addWidget(self.cmd_input)

        self.cmd_list_layout = QVBoxLayout()
        self.cmd_list_layout.setContentsMargins(0, 2, 0, 0)
        self.cmd_list_layout.setSpacing(2)
        cl.addLayout(self.cmd_list_layout)

        self.cmd_footer = label("↑↓ Navigate · ↵ Run · Esc Close", "cmdFooter")
        self.cmd_footer.setAlignment(Qt.AlignmentFlag.AlignCenter)
        cl.addWidget(self.cmd_footer)

    def _build_toast_bar(self):
        self.toast_bar = QFrame(self.root)
        self.toast_bar.setObjectName("ToastBar")
        shadow = QGraphicsDropShadowEffect(self.toast_bar)
        shadow.setBlurRadius(18)
        shadow.setOffset(0, 4)
        shadow.setColor(QColor(0, 0, 0, 120))
        self._toast_shadow = shadow
        self.toast_bar.setGraphicsEffect(shadow)
        self.toast_bar.hide()

        tl = QHBoxLayout(self.toast_bar)
        tl.setContentsMargins(10, 6, 8, 6)
        tl.setSpacing(8)
        self.toast_dot = QFrame()
        self.toast_dot.setFixedSize(7, 7)
        tl.addWidget(self.toast_dot)
        self.toast_label = label("", "rowTitle")
        tl.addWidget(self.toast_label, 1)
        self.btn_toast_undo = self._button("Undo", self._trigger_toast_undo, role="toastUndo", tip="Undo change")
        self.btn_toast_undo.setMinimumHeight(20)
        self.btn_toast_undo.hide()
        tl.addWidget(self.btn_toast_undo)

        self._toast_timer = QTimer(self)
        self._toast_timer.setSingleShot(True)
        self._toast_timer.timeout.connect(self.toast_bar.hide)

    def _position_toast(self):
        if not hasattr(self, "toast_bar"):
            return
        self.toast_bar.setMaximumWidth(max(180, self.root.width() - 24))
        self.toast_bar.adjustSize()
        w = min(max(160, self.toast_bar.sizeHint().width()), max(180, self.root.width() - 24))
        h = max(30, self.toast_bar.sizeHint().height())
        self.toast_bar.resize(w, h)
        self.toast_bar.move((self.root.width() - w) // 2, max(8, self.root.height() - h - 12))

    def _toast(self, message: str, *, kind: str = "success", undo_cb=None, undo_label: str = "Undo", duration_ms: int = 3200):
        if self._closing or not hasattr(self, "toast_bar"):
            return
        t = tokens(bool(self._dark), self._accent, high_contrast=self._high_contrast)
        dot_color = {"success": t["ok"], "warn": t["warn"], "error": t["error"]}.get(kind, t["accent"])
        self.toast_dot.setStyleSheet(f"background: {dot_color}; border: none; border-radius: 3px;")
        self.toast_label.setText(message if len(message) <= 64 else message[:61] + "…")
        self.toast_label.setToolTip(message)
        self._toast_undo_cb = undo_cb
        if undo_cb is not None:
            self.btn_toast_undo.setText(undo_label)
            self.btn_toast_undo.show()
        else:
            self.btn_toast_undo.hide()
        if hasattr(self, "lbl_error") and self.lbl_error.isVisible():
            self.lbl_error.hide()
        if hasattr(self, "onboarding_bar") and self.onboarding_bar.isVisible():
            self.onboarding_bar.hide()
        self._position_toast()
        self.toast_bar.show()
        self.toast_bar.raise_()
        self._toast_timer.start(4200 if undo_cb is not None else max(1500, int(duration_ms)))

    def _build_onboarding_bar(self):
        self.onboarding_bar = QFrame(self.root)
        self.onboarding_bar.setObjectName("OnboardingBar")
        shadow = QGraphicsDropShadowEffect(self.onboarding_bar)
        shadow.setBlurRadius(18)
        shadow.setOffset(0, 4)
        shadow.setColor(QColor(0, 0, 0, 120))
        self._onboarding_shadow = shadow
        self.onboarding_bar.setGraphicsEffect(shadow)
        self.onboarding_bar.hide()

        ol = QHBoxLayout(self.onboarding_bar)
        ol.setContentsMargins(12, 7, 10, 7)
        ol.setSpacing(7)
        self.onboarding_icon = QLabel()
        self.onboarding_icon.setFixedSize(13, 13)
        ol.addWidget(self.onboarding_icon)
        if sys.platform == "darwin":
            if getattr(self.config, "hotkey_enabled", False):
                hotkey_txt = str(getattr(self.config, "hotkey", "Ctrl+Shift+Space") or "Ctrl+Shift+Space")
                self.onboarding_label = label(f"Press {hotkey_txt} or click the menu bar icon", "rowTitle")
            else:
                self.onboarding_label = label("Click the Deskbar icon in the menu bar anytime", "rowTitle")
        else:
            hotkey_txt = str(getattr(self.config, "hotkey", "Ctrl+Shift+Space") or "Ctrl+Shift+Space")
            self.onboarding_label = label(f"Press {hotkey_txt} anytime to open Deskbar", "rowTitle")
        ol.addWidget(self.onboarding_label, 1)
        self.btn_onboarding_dismiss = self._button("Got it", self._dismiss_onboarding, role="toastUndo", tip="Dismiss tip")
        self.btn_onboarding_dismiss.setMinimumHeight(20)
        ol.addWidget(self.btn_onboarding_dismiss)

    def _position_onboarding(self):
        if not hasattr(self, "onboarding_bar"):
            return
        self.onboarding_bar.setMaximumWidth(max(200, self.root.width() - 24))
        self.onboarding_bar.adjustSize()
        w = min(max(220, self.onboarding_bar.sizeHint().width()), max(220, self.root.width() - 24))
        h = max(30, self.onboarding_bar.sizeHint().height())
        self.onboarding_bar.resize(w, h)
        self.onboarding_bar.move((self.root.width() - w) // 2, max(8, self.root.height() - h - 10))

    def _show_onboarding(self):
        if self._closing or self.preview or getattr(self.config, "onboarding_dismissed", True):
            return
        if (hasattr(self, "toast_bar") and self.toast_bar.isVisible()) or (hasattr(self, "lbl_error") and self.lbl_error.isVisible()):
            return
        if sys.platform == "darwin":
            if getattr(self.config, "hotkey_enabled", False):
                hotkey_txt = str(getattr(self.config, "hotkey", "Ctrl+Shift+Space") or "Ctrl+Shift+Space")
                self.onboarding_label.setText(f"Press {hotkey_txt} or click the menu bar icon")
            else:
                self.onboarding_label.setText("Click the Deskbar icon in the menu bar anytime")
        else:
            hotkey_txt = str(getattr(self.config, "hotkey", "Ctrl+Shift+Space") or "Ctrl+Shift+Space")
            self.onboarding_label.setText(f"Press {hotkey_txt} anytime to open Deskbar")
        self._position_onboarding()
        self.onboarding_bar.show()
        self.onboarding_bar.raise_()

    def _dismiss_onboarding(self, *, save: bool = True):
        if hasattr(self, "onboarding_bar"):
            self.onboarding_bar.hide()
        if not getattr(self.config, "onboarding_dismissed", True):
            self.config.onboarding_dismissed = True
            if save and not self.preview:
                self._save_timer.start()

    def _trigger_toast_undo(self):
        cb = self._toast_undo_cb
        self._toast_undo_cb = None
        if hasattr(self, "toast_bar"):
            self._toast_timer.stop()
            self.toast_bar.hide()
        if cb is not None:
            cb()

    def _position_command_palette(self, *, update_y: bool = True):
        if not hasattr(self, "cmd_overlay"):
            return
        if hasattr(self, "cmd_scrim"):
            self.cmd_scrim.setGeometry(self.root.rect())
        w = max(240, self.root.width() - 32)
        self.cmd_overlay.setFixedWidth(w)
        if hasattr(self, "cmd_list_layout"):
            self.cmd_list_layout.invalidate()
            self.cmd_list_layout.activate()
        lay = self.cmd_overlay.layout()
        if lay is not None:
            lay.invalidate()
            lay.activate()
            m = lay.contentsMargins()
            rows = max(1, len(getattr(self, "_cmd_buttons", ())))
            row_h = sum(max(26, b.minimumHeight()) for b in getattr(self, "_cmd_buttons", ())) if getattr(self, "_cmd_buttons", ()) else 26
            row_gaps = max(0, rows - 1) * (self.cmd_list_layout.spacing() if hasattr(self, "cmd_list_layout") else 2)
            input_h = max(32, self.cmd_input.sizeHint().height()) if hasattr(self, "cmd_input") else 32
            footer_h = max(18, self.cmd_footer.sizeHint().height()) if hasattr(self, "cmd_footer") else 0
            list_top = self.cmd_list_layout.contentsMargins().top() if hasattr(self, "cmd_list_layout") else 2
            explicit_h = m.top() + m.bottom() + input_h + lay.spacing() + list_top + row_h + row_gaps + (lay.spacing() + footer_h if footer_h else 0) + 2
            h = max(explicit_h, lay.sizeHint().height(), lay.minimumSize().height())
        else:
            h = self.cmd_overlay.sizeHint().height()
        self.cmd_overlay.setFixedHeight(h)
        if update_y and not self._cmd_slide_spring.is_running():
            self.cmd_overlay.move(16, 48)

    def _command_items(self) -> list[tuple[str, object]]:
        items: list[tuple[str, object]] = []
        for idx, preset in enumerate(PRESETS):
            items.append((f"Lighting · {preset.name}", lambda i=idx: self._preset(i)))
        for temp_name, temp_rgb in _WHITE_TEMPS:
            items.append((f"Lighting · {temp_name}", lambda c=temp_rgb, n=temp_name: self._apply_custom_static_color(c, n)))
        items.append(("Lighting · Custom color…", self._pick_custom_color))
        items.append(("Lighting · Pause or resume", lambda: self._toggle_rgb(not self.rgb_engine.rgb_enabled)))
        items.append(("Audio · Toggle Mute", self._mute))
        if not self.btn_mic_mute.isHidden():
            items.append(("Audio · Toggle Mic Mute", self._toggle_mic_mute))
        for dev in self._input_devices:
            if not dev.is_default:
                items.append((f"Mic · Switch to {dev.name}", lambda d=dev.id: self._select_input_device(d)))
        for dev in self._audio_devices:
            if dev.is_connected:
                items.append((f"Audio · Switch to {dev.name}", lambda d=dev.id: self._select_audio_action(f"route:{d}")))
            elif dev.is_bluetooth:
                items.append((f"Bluetooth · Connect {dev.name}", lambda d=dev.id: self._select_audio_action(f"bt-connect:{d}")))
        items.append(("Display · Sleep screens", lambda: self._run("display-off", self.display_mgr.turn_off_displays)))
        input_mons = [m for m in self._monitors if len(getattr(m, "inputs", ())) >= 2]
        multi_input_mons = len(input_mons) >= 2
        for mon in input_mons:
            for inp in mon.inputs:
                prefix = f"Display · {mon.name}" if multi_input_mons else "Display"
                items.append((
                    f"{prefix} · Switch input to {inp.name}",
                    lambda mid=mon.id, code=inp.code, iname=inp.name: self._switch_monitor_input(mid, code, iname),
                ))
        scale_mons = [m for m in self._monitors if len(getattr(m, "supported_scales", ())) >= 2]
        multi_scale_mons = len(scale_mons) >= 2
        for mon in scale_mons:
            rec = getattr(mon, "recommended_scale", None)
            prefix = f"Display · {mon.name}" if multi_scale_mons else "Display"
            for pct in mon.supported_scales:
                suffix = " (Recommended)" if rec == pct else ""
                items.append((
                    f"{prefix} · Scale {pct}%{suffix}",
                    lambda mid=mon.id, p=pct, mname=mon.name: self._switch_monitor_scale(mid, p, mname),
                ))
        hz_mons = [m for m in self._monitors if len(getattr(m, "supported_refresh_rates", ())) >= 2]
        multi_hz_mons = len(hz_mons) >= 2
        for mon in hz_mons:
            prefix = f"Display · {mon.name}" if multi_hz_mons else "Display"
            for hz in mon.supported_refresh_rates:
                items.append((
                    f"{prefix} · Refresh {hz} Hz",
                    lambda mid=mon.id, r=hz, mname=mon.name: self._switch_monitor_refresh_rate(mid, r, mname),
                ))
        items.append(("Display · Keep Awake (30 minutes)", lambda: self._set_awake(True, duration_minutes=30)))
        items.append(("Display · Keep Awake (1 hour)", lambda: self._set_awake(True, duration_minutes=60)))
        items.append(("Display · Keep Awake (2 hours)", lambda: self._set_awake(True, duration_minutes=120)))
        if self.btn_awake.isChecked():
            items.append(("Display · Turn off Keep Awake", lambda: self._set_awake(False)))
        items.append((f"Display · Switch to {'Light' if self._dark else 'Dark'} mode", self._toggle_windows_theme))
        items.append(("Wallpaper · Toggle Live Animation", lambda: self._toggle_wallpaper_live(not bool(getattr(self.config, "wallpaper_live", False)))))
        items.append(("Wallpaper · Toggle Sync with Lighting", lambda: self._toggle_wallpaper_sync(not bool(getattr(self.config, "wallpaper_sync_lighting", True)))))
        for slug, title, _eff in WALLPAPER_PRESETS:
            items.append((f"Wallpaper · {title}", lambda s=slug: self._wallpaper(s)))
        for kind in ("Automatic", "Ethernet", "Wi-Fi"):
            items.append((f"Network · Prefer {kind}", lambda k=kind: self._prefer_network(k)))
        if self._last_perf_snapshot is not None:
            for drv in self._last_perf_snapshot.drives:
                target = getattr(drv, "mountpoint", "") or drv.letter
                items.append((f"Storage · Open {drv.letter} {drv.label}", lambda t=target: self._open_drive(t)))
            for task in self._last_perf_snapshot.sync_tasks:
                if task.name.lower() not in {n.lower() for n in self.config.hidden_sync_tasks}:
                    items.append((f"Sync · Run {task.display_name}", lambda t=task.name: self._run_sync_task(t)))
        items.extend([
            ("Help · Open logs folder", self._open_logs_folder),
            ("Tab · Controls", lambda: self._open_page(0)),
            ("Tab · Performance", lambda: self._open_page(1)),
            ("Tab · Settings", lambda: self._open_page(2)),
        ])
        if sys.platform == "win32":
            for mode in POWER_MODES:
                lbl = POWER_MODE_LABELS[mode]
                items.append((f"Power Mode · {lbl}", lambda m=mode: self._set_power_mode(m)))
        snap = self._last_perf_snapshot
        if snap is not None and getattr(getattr(snap, "cooling", None), "sensors", ()):
            items.append((
                "Cooling · View Fan Speeds & Liquid Loop (Read-only)",
                lambda: (self._open_page(1), self._set_perf_subview("cooling")),
            ))
        return items

    def _open_command_palette(self):
        if self.cmd_overlay.isVisible():
            self._close_command_palette()
            return
        self.cmd_input.blockSignals(True)
        self.cmd_input.setText("")
        self.cmd_input.blockSignals(False)
        self._update_command_results("")
        if hasattr(self, "cmd_scrim"):
            self.cmd_scrim.setGeometry(self.root.rect())
            self.cmd_scrim.show()
            self.cmd_scrim.raise_()
        self.cmd_overlay.show()
        self.cmd_overlay.raise_()
        if self.isVisible() and not self.preview and animations_enabled():
            self._position_command_palette(update_y=False)
            self._cmd_slide_spring.snap(40.0)
            self._cmd_slide_spring.set_target(48.0, animate=True)
        else:
            self._cmd_slide_spring.snap(48.0)
            self._position_command_palette(update_y=True)
        self.cmd_input.setFocus(Qt.FocusReason.ShortcutFocusReason)

    def _close_command_palette(self):
        if hasattr(self, "cmd_scrim") and self.cmd_scrim.isVisible():
            self.cmd_scrim.hide()
        if hasattr(self, "cmd_overlay") and self.cmd_overlay.isVisible():
            self._cmd_slide_spring.snap(48.0)
            self.cmd_overlay.hide()
            self.setFocus(Qt.FocusReason.OtherFocusReason)

    def _update_command_results(self, query: str = ""):
        q = str(query or "").strip().lower()
        all_cmds = self._command_items()
        if q:
            tokens_q = q.split()
            matched = [(title, cb) for title, cb in all_cmds if all(tok in title.lower() for tok in tokens_q)]
        else:
            matched = all_cmds
        self._cmd_matches = matched[:5]
        _clear_layout(self.cmd_list_layout)
        self._cmd_buttons = []
        self._cmd_selected_index = 0
        if not self._cmd_matches:
            empty = label("No matching command", "muted")
            empty.setContentsMargins(8, 6, 8, 6)
            self.cmd_list_layout.addWidget(empty)
        else:
            prefix = "⌘" if sys.platform == "darwin" else "Ctrl+"
            shortcuts = {
                "Tab · Controls": f"{prefix}1",
                "Tab · Performance": f"{prefix}2",
                "Tab · Settings": f"{prefix}3",
            }
            for idx, (title, _) in enumerate(self._cmd_matches):
                btn = self._button("", lambda checked=False, i=idx: self._execute_command(i), checkable=True, role="cmdRow")
                btn.setAccessibleName(title)
                btn.setFixedHeight(28)
                btn.setChecked(idx == 0)
                rl = QHBoxLayout(btn)
                rl.setContentsMargins(8, 0, 8, 0)
                rl.setSpacing(7)
                if " · " in title:
                    cat, rest = title.split(" · ", 1)
                    cat_lbl = label(cat, "cmdCategory")
                    cat_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                    rl.addWidget(cat_lbl)
                else:
                    rest = title
                act_lbl = label(rest, "cmdAction")
                act_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                rl.addWidget(act_lbl, 1)
                shortcut = shortcuts.get(title)
                if shortcut:
                    sc_lbl = label(shortcut, "cmdShortcut")
                    sc_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                    rl.addWidget(sc_lbl)
                self.cmd_list_layout.addWidget(btn)
                self._cmd_buttons.append(btn)
        self._position_command_palette(update_y=False)

    def _execute_command(self, index: int):
        if 0 <= index < len(self._cmd_matches):
            _, cb = self._cmd_matches[index]
            self._close_command_palette()
            cb()

    def eventFilter(self, obj, event):
        if obj is getattr(self, "cmd_scrim", None) and event.type() == QEvent.Type.MouseButtonPress:
            self._close_command_palette()
            return True
        if obj is getattr(self, "cmd_input", None) and event.type() == QEvent.Type.KeyPress:
            key = event.key()
            if key == Qt.Key.Key_Escape:
                self._close_command_palette()
                return True
            if key in (Qt.Key.Key_Down, Qt.Key.Key_Up) and self._cmd_buttons:
                delta = 1 if key == Qt.Key.Key_Down else -1
                self._cmd_selected_index = (self._cmd_selected_index + delta) % len(self._cmd_buttons)
                for idx, btn in enumerate(self._cmd_buttons):
                    btn.setChecked(idx == self._cmd_selected_index)
                return True
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self._cmd_matches:
                self._execute_command(self._cmd_selected_index)
                return True
        return super().eventFilter(obj, event)

    def _setting_row(self, title: str, subtitle_or_label, control: QWidget, *, divider: bool = False) -> QFrame:
        row_widget = QFrame()
        row_widget.setProperty("role", "settingRowDivided" if divider else "settingRow")
        row = QHBoxLayout(row_widget)
        row.setContentsMargins(0, 1, 0, 2 if divider else 0)
        row.setSpacing(12)
        col = QVBoxLayout()
        col.setSpacing(0)
        col.addWidget(label(title, "rowTitle"))
        sub = label(subtitle_or_label, "settingDesc", True) if isinstance(subtitle_or_label, str) else subtitle_or_label
        col.addWidget(sub)
        row.addLayout(col, 1)
        row.addWidget(control)
        return row_widget

    def _position_notice(self):
        self.lbl_error.setFixedWidth(max(180, self.root.width() - 24))
        self.lbl_error.adjustSize()
        self.lbl_error.setFixedHeight(min(84, max(32, self.lbl_error.sizeHint().height())))
        self.lbl_error.move(12, max(8, self.root.height() - self.lbl_error.height() - 12))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "lbl_error"):
            self._position_notice()
        if hasattr(self, "toast_bar") and self.toast_bar.isVisible():
            self._position_toast()
        if hasattr(self, "onboarding_bar") and self.onboarding_bar.isVisible():
            self._position_onboarding()
        if hasattr(self, "cmd_overlay") and self.cmd_overlay.isVisible():
            self._position_command_palette()
        self._update_scroll_chrome()

    def _queue_backdrop(self):
        if self.preview or self._closing or self._backdrop_pending:
            return
        self._backdrop_pending = True
        QTimer.singleShot(0, self._apply_backdrop)

    def _apply_backdrop(self):
        self._backdrop_pending = False
        if self._closing or not self.isVisible():
            return
        hwnd = int(self.winId())
        if self._identity_hwnd != hwnd:
            apply_window_app_identity(hwnd)
            self._identity_hwnd = hwnd
        self._ensure_native_hooks(hwnd)
        result = apply_backdrop(hwnd, dark=bool(self._dark))
        if result != self._backdrop:
            logging.getLogger(__name__).info("Window frame: %s%s", result.mode, f" ({result.error})" if result.error else "")
        self._backdrop = result

    def _on_macos_hotkey(self):
        if not self._closing:
            self._dismiss_onboarding()
            if not self.isVisible():
                self.position_near_tray()
            self.toggle_hud(animate=False)

    def _ensure_startup_hooks(self):
        if self.preview or self._closing or os.environ.get("QT_QPA_PLATFORM") == "offscreen":
            return
        if sys.platform == "darwin":
            self._ensure_native_hooks()
            return
        if sys.platform != "win32":
            return
        hwnd = int(self.winId())
        if hwnd:
            self._ensure_native_hooks(hwnd)

    def _ensure_native_hooks(self, hwnd: int | None = None):
        if self.preview or self._closing or os.environ.get("QT_QPA_PLATFORM") == "offscreen":
            return
        if sys.platform == "darwin":
            if self.config.hotkey_enabled and not self._hotkey_registered:
                try:
                    from .macos_hotkey import MacOSGlobalHotkey

                    if self._mac_hotkey is None:
                        self._mac_hotkey = MacOSGlobalHotkey()
                    ok = self._mac_hotkey.register(
                        self.config.hotkey,
                        lambda: QTimer.singleShot(0, self._on_macos_hotkey),
                    )
                    self._hotkey_registered = ok
                    if not ok:
                        logging.getLogger(__name__).warning("Global shortcut %s could not be registered", self.config.hotkey)
                except Exception:
                    logging.getLogger(__name__).exception("macOS hotkey setup failed")
            return
        if sys.platform != "win32":
            return
        if hwnd is None:
            if not self.testAttribute(Qt.WidgetAttribute.WA_WState_Created):
                return
            hwnd = int(self.winId())
        if not hwnd:
            return
        if self._native_hooks_hwnd and self._native_hooks_hwnd != hwnd:
            self._unregister_native_hooks()
        if not self._wts_registered:
            try:
                wtsapi32 = ctypes.WinDLL("wtsapi32", use_last_error=True)
                wtsapi32.WTSRegisterSessionNotification.argtypes = [wintypes.HWND, wintypes.DWORD]
                wtsapi32.WTSRegisterSessionNotification.restype = wintypes.BOOL
                self._wts_registered = bool(wtsapi32.WTSRegisterSessionNotification(wintypes.HWND(hwnd), 0))
                if self._wts_registered:
                    self._native_hooks_hwnd = hwnd
            except Exception:
                pass
        if self.config.hotkey_enabled and not self._hotkey_registered:
            parsed = parse_hotkey(self.config.hotkey)
            if parsed is not None:
                mods, vk = parsed
                try:
                    user32 = ctypes.WinDLL("user32", use_last_error=True)
                    user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
                    user32.RegisterHotKey.restype = wintypes.BOOL
                    ok = bool(user32.RegisterHotKey(wintypes.HWND(hwnd), _HOTKEY_ID, mods, vk))
                    self._hotkey_registered = ok
                    if ok:
                        self._native_hooks_hwnd = hwnd
                    else:
                        logging.getLogger(__name__).warning("Global shortcut %s is already claimed by another app", self.config.hotkey)
                except Exception:
                    pass

    def _unregister_native_hooks(self):
        if sys.platform == "darwin" and self._mac_hotkey is not None:
            try:
                self._mac_hotkey.unregister()
            except Exception:
                pass
        hwnd = self._native_hooks_hwnd
        if sys.platform == "win32" and hwnd:
            if self._hotkey_registered:
                try:
                    ctypes.windll.user32.UnregisterHotKey(wintypes.HWND(hwnd), _HOTKEY_ID)
                except Exception:
                    pass
            if self._wts_registered:
                try:
                    ctypes.WinDLL("wtsapi32").WTSUnRegisterSessionNotification(wintypes.HWND(hwnd))
                except Exception:
                    pass
        self._hotkey_registered = False
        self._wts_registered = False
        self._native_hooks_hwnd = None

    def _foreground_is_taskbar(self) -> bool:
        if sys.platform != "win32" or os.environ.get("QT_QPA_PLATFORM") == "offscreen":
            return False
        try:
            user32 = ctypes.windll.user32
            fg = user32.GetForegroundWindow()
            if not fg:
                return False
            buf = ctypes.create_unicode_buffer(128)
            if not user32.GetClassNameW(fg, buf, 128):
                return False
            return buf.value in {
                "Shell_TrayWnd",
                "Shell_SecondaryTrayWnd",
                "NotifyIconOverflowWindow",
                "TopLevelWindowForOverflowXamlIsland",
            }
        except Exception:
            return False

    def _should_auto_minimize(self) -> bool:
        return (
            not self.preview
            and not self._hiding_to_tray
            and not self._suppress_auto_minimize
            and not self.config.window_pinned
            and self.isVisible()
            and not self.isMinimized()
            and not self.isActiveWindow()
            and not self._in_modal
            and QApplication.activePopupWidget() is None
            and QApplication.activeModalWidget() is None
        )

    def setVisible(self, visible: bool):
        if not visible:
            self._hiding_to_tray = True
        try:
            super().setVisible(visible)
        finally:
            if not visible:
                self._hiding_to_tray = False

    def _auto_minimize_if_inactive(self):
        if self._should_auto_minimize():
            self._auto_hidden_at = time.monotonic()
            self.showMinimized()

    def _warm_background_tabs(self):
        if self._closing or self.preview:
            return
        if "perf-status" not in self._jobs:
            self._run("perf-status", lambda: self.perf_mgr.snapshot(include_gpu=False), quiet=True, done=self._perf_result)
        if "startup-status" not in self._jobs:
            self._run(
                "startup-status",
                lambda: (self.startup_mgr.is_startup_enabled(), self.startup_mgr.is_boot_light_enabled()),
                quiet=True,
                done=lambda result, failed: self._sync_startup(*result) if not failed and result else None,
            )

    def _trim_idle_memory(self):
        # The wallpaper still needs its frame buffers while the flyout is hidden.
        if self._closing or self.preview or self.live_wallpaper.is_running:
            return
        if self.isVisible() and not self.isMinimized():
            return

        def work():
            gc.collect()
            if hasattr(self.cleaner, "optimize_ram"):
                return self.cleaner.optimize_ram()
            return 0.0

        self._run("mem-trim", work, quiet=True)

    def showEvent(self, event):
        super().showEvent(event)
        self.setFocus(Qt.FocusReason.OtherFocusReason)
        self._queue_backdrop()
        self._sync_timers()
        if not self.preview and not getattr(self.config, "onboarding_dismissed", True):
            QTimer.singleShot(180, self._show_onboarding)

    def hideEvent(self, event):
        super().hideEvent(event)
        self._auto_minimize_timer.stop()
        self._close_command_palette()
        self._sync_timers()

    def changeEvent(self, event):
        super().changeEvent(event)
        if self._closing:
            return
        et = event.type()
        if et == QEvent.Type.WindowStateChange:
            self._sync_timers()
            is_min = self.isMinimized()
            if is_min:
                self._auto_minimize_timer.stop()
                self._close_command_palette()
            elif self._was_minimized and self.isVisible():
                self.tab_bar.set_active_index(self.stack.currentIndex(), animate=False)
                self._poll()
                self._poll_network()
                self._poll_performance()
                self._poll_startup()
            self._was_minimized = is_min
        elif et == QEvent.Type.ActivationChange:
            if self.isActiveWindow():
                self._auto_minimize_timer.stop()
            elif self._should_auto_minimize():
                if self._foreground_is_taskbar():
                    self._auto_minimize_timer.start()
                else:
                    self._auto_hidden_at = time.monotonic()
                    self.showMinimized()

    def nativeEvent(self, event_type, message):
        if sys.platform == "win32" and event_type in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
            native = wintypes.MSG.from_address(int(message))
            msg = native.message
            if msg in (0x001A, 0x031A, 0x0015) and hasattr(self, "root"):
                self._apply_theme(is_windows_dark(), high_contrast=is_high_contrast())
                self._queue_backdrop()
            elif msg == _WM_HOTKEY and native.wParam == _HOTKEY_ID and not self._closing:
                self._dismiss_onboarding()
                self.toggle_hud(animate=False)
                return True, 0
            elif msg == _WM_POWERBROADCAST and not self.preview and not self._closing:
                if native.wParam == _PBT_APMSUSPEND:
                    self.rgb_engine.suspend_for_power()
                    self.live_wallpaper.set_system_paused(True)
                elif native.wParam in (_PBT_APMRESUMESUSPEND, _PBT_APMRESUMEAUTOMATIC):
                    QTimer.singleShot(1200, self.rgb_engine.resume_from_power)
                    QTimer.singleShot(4500, self.rgb_engine.nudge_sync)
                    self.live_wallpaper.set_system_paused(False)
                    QTimer.singleShot(600, self.live_wallpaper.reattach)
            elif msg == _WM_WTSSESSION_CHANGE and not self.preview and not self._closing:
                if native.wParam == _WTS_SESSION_LOCK:
                    self.rgb_engine.on_session_lock()
                    self.live_wallpaper.set_system_paused(True)
                elif native.wParam == _WTS_SESSION_UNLOCK:
                    QTimer.singleShot(400, self.rgb_engine.on_session_unlock)
                    self.live_wallpaper.set_system_paused(False)
                    QTimer.singleShot(600, self.live_wallpaper.reattach)
            elif msg == _WM_DEVICECHANGE and native.wParam == _DBT_DEVNODES_CHANGED and not self.preview and not self._closing:
                self.rgb_engine.nudge_sync()
        return super().nativeEvent(event_type, message)

    def _sync_timers(self):
        if not hasattr(self, "_status_timer"):
            return
        active = not self._closing and not self.preview and self.isVisible() and not self.isMinimized()
        if not active:
            self._status_timer.stop()
            self._network_timer.stop()
            self._perf_timer.stop()
            self._anim_timer.stop()
            if not self._closing and not self.preview and hasattr(self, "_idle_trim_timer"):
                self._idle_trim_timer.start()
            return
        if hasattr(self, "_idle_trim_timer"):
            self._idle_trim_timer.stop()
        if not self._status_timer.isActive():
            self._status_timer.start()
        page = self.stack.currentIndex()
        if page == 0:
            if not self._network_timer.isActive():
                self._network_timer.start()
            self._perf_timer.stop()
            active_profile = self.rgb_engine.active_profile
            if self.rgb_engine.rgb_enabled and any(matches_preset(active_profile, p) for p in PRESETS):
                target_ms = 100 if active_profile.effect == "spectrum_cycle" else 66
                if self._anim_timer.interval() != target_ms:
                    self._anim_timer.setInterval(target_ms)
                if not self._anim_timer.isActive():
                    self._anim_timer.start()
            else:
                self._anim_timer.stop()
        elif page == 1:
            self._network_timer.stop()
            self._anim_timer.stop()
            if not self._perf_timer.isActive():
                self._perf_timer.start()
        else:
            self._network_timer.stop()
            self._perf_timer.stop()
            self._anim_timer.stop()

    def _run(self, key, work, success="", controls=(), done=None, quiet=False, coalesce=False):
        if self._closing:
            return
        if key in self._jobs:
            if coalesce:
                self._queued[key] = (work, success, controls, done, quiet, coalesce)
            return
        self._jobs[key] = (success, controls, done, quiet)
        for control in controls:
            control.setEnabled(False)
        self._pool.start(Job(key, work, self._signals))

    def _finished(self, key, result, error):
        record = self._jobs.pop(key, None)
        if not record or self._closing:
            return
        success, controls, callback, quiet = record
        for control in controls:
            control.setEnabled(True)
        failed = error is not None or result is False
        if not quiet and failed:
            self._notice(str(error) if error else "Could not apply that change. Check the device connection.", True)
        if callback:
            callback(result, failed)
        queued = self._queued.pop(key, None)
        if queued:
            work, success, controls, done, quiet, coalesce = queued
            self._run(key, work, success, controls, done, quiet, coalesce)

    def _debounce(self, key, callback):
        if key not in self._debounces:
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.timeout.connect(lambda k=key: self._debounce_callbacks.pop(k)())
            self._debounces[key] = timer
        timer = self._debounces[key]
        self._debounce_callbacks[key] = callback
        timer.start(180)

    def _throttle(self, key: str, callback, interval_ms: int = 40):
        if key not in self._throttle_timers:
            timer = QTimer(self)
            timer.setSingleShot(True)

            def _fire(k=key):
                cb = self._throttle_callbacks.pop(k, None)
                if cb is not None:
                    self._throttle_last_sent[k] = time.monotonic()
                    cb()

            timer.timeout.connect(_fire)
            self._throttle_timers[key] = timer
        self._throttle_callbacks[key] = callback
        timer = self._throttle_timers[key]
        if not timer.isActive():
            elapsed_ms = (time.monotonic() - self._throttle_last_sent.get(key, 0.0)) * 1000.0
            delay = 0 if elapsed_ms >= interval_ms else max(1, int(interval_ms - elapsed_ms + 0.999))
            timer.start(delay)

    def _is_throttled(self, key: str) -> bool:
        return (key in self._throttle_timers and self._throttle_timers[key].isActive()) or (
            key in self._debounces and self._debounces[key].isActive()
        )

    def _notice(self, message, error=False):
        if not error:
            return
        record = (message, True)
        if not self._notifications or self._notifications[-1] != record:
            self._notifications.append(record)
            self._notifications = self._notifications[-20:]
        if hasattr(self, "toast_bar") and self.toast_bar.isVisible():
            self._toast_timer.stop()
            self.toast_bar.hide()
        self.lbl_error.setText(message if len(message) <= 220 else message[:217] + "…")
        self.lbl_error.setToolTip(message)
        self._position_notice()
        self.lbl_error.show()
        self.lbl_error.raise_()
        self._notice_timer.start(6000)

    def _save_config(self):
        if not self.preview and not self.config.save():
            self._notice(self.config.last_error, True)

    def _update_window_height(self):
        screen = QGuiApplication.screenAt(self.frameGeometry().center()) or QGuiApplication.primaryScreen()
        max_w, max_h = self.COMPACT_SIZE
        if (
            not self.preview
            and hasattr(self, "stack")
            and self.stack.currentIndex() == 0
            and self.rgb_engine.discovery_completed
            and not self.rgb_engine.has_lighting_hardware
        ):
            max_h = self.COMPACT_NO_LIGHTING_HEIGHT
        if screen:
            area = screen.availableGeometry()
            max_w = min(max_w, area.width() - 24)
            max_h = min(max_h, area.height() - 24)
        old_h = self.height()
        if old_h != max_h or self.width() != max_w:
            self.setFixedSize(max_w, max_h)
            if (
                screen is not None
                and self.isVisible()
                and self._resting_pos is not None
                and self.pos() == self._resting_pos
                and old_h > 0
            ):
                area = screen.availableGeometry()
                if self.y() > area.center().y():
                    new_y = max(area.top() + 12, self.y() + (old_h - max_h))
                    self.move(self.x(), new_y)
                    self._resting_pos = QPoint(self.x(), new_y)

    def _settle_widget_layout(self, widget: QWidget) -> None:
        if widget is None:
            return
        if isinstance(widget, QScrollArea) and widget.widget() is not None:
            inner = widget.widget()
            vp = widget.viewport()
            vw = max(1, vp.width())
            vh = max(1, vp.height())
            if inner.layout() is not None:
                inner.layout().activate()
            target_h = max(vh, inner.sizeHint().height())
            inner.resize(vw, target_h)
            if inner.layout() is not None:
                inner.layout().activate()
        if widget.layout() is not None:
            widget.layout().activate()
        QApplication.sendPostedEvents(widget, QEvent.Type.LayoutRequest)

    def _overlay_rect_for(self, widget: QWidget) -> QRect:
        tl = widget.mapTo(self.root, QPoint(0, 0))
        return QRect(tl, widget.size())

    def _set_controls_subview(self, view: str):
        mapping = {"main": 0, "apps": 1, "displays": 2}
        idx = mapping.get(view, 0)
        self._mixer_expanded = idx == 1
        old_idx = self.controls_stack.currentIndex() if hasattr(self, "controls_stack") else idx
        if hasattr(self, "_controls_transition"):
            self._controls_transition.stop()
        should_slide = (
            old_idx != idx
            and self.isVisible()
            and not self.preview
            and animations_enabled()
            and hasattr(self, "_controls_transition")
        )
        old_pix = self.controls_stack.grab() if should_slide else None
        if hasattr(self, "controls_stack"):
            pages = (
                (0, self.controls_main_page),
                (1, self.app_mixer_page),
                (2, self.displays_page),
            )
            for p_idx, page_w in pages:
                page_w.setSizePolicy(
                    QSizePolicy.Policy.Preferred,
                    QSizePolicy.Policy.Preferred if p_idx == idx else QSizePolicy.Policy.Ignored,
                )
            self.controls_stack.setCurrentIndex(idx)
            self.controls_stack.updateGeometry()
        if idx == 1:
            self._sync_app_mixer(self._app_sessions)
        elif idx == 2:
            self._sync_monitors(self._monitors)
        self._refresh_icons()
        if should_slide and old_pix is not None:
            self._settle_widget_layout(self.controls_stack.currentWidget())
            self._settle_widget_layout(self.controls_stack)
            new_pix = self.controls_stack.grab()
            direction = 1 if idx > old_idx else -1
            self._controls_transition.start_slide(
                old_pix,
                new_pix,
                direction=direction,
                distance=32.0,
                response=0.20,
                target_rect=self._overlay_rect_for(self.controls_stack),
            )

    def _set_app_mixer_open(self, open_: bool):
        self._set_controls_subview("apps" if open_ else "main")

    def _page_slide_active(self) -> bool:
        return hasattr(self, "_page_transition") and self._page_transition.isVisible()

    def _refresh_active_page(self) -> None:
        self._poll()
        self._poll_network()
        self._poll_performance()
        self._poll_startup()

    def _on_page_transition_finished(self) -> None:
        if self._closing or not self._pending_page_refresh:
            return
        self._pending_page_refresh = False
        self._refresh_active_page()

    def _open_page(self, index):
        index = max(0, min(2, int(index)))
        self._pending_page_refresh = False
        self._close_command_palette()
        old_index = self.stack.currentIndex()
        if hasattr(self, "_page_transition"):
            self._page_transition.stop()
        if hasattr(self, "_controls_transition"):
            self._controls_transition.stop()
        should_slide = (
            old_index != index
            and self.isVisible()
            and not self.preview
            and animations_enabled()
            and hasattr(self, "_page_transition")
        )
        if hasattr(self, "controls_stack") and self.controls_stack.currentIndex() != 0:
            self._mixer_expanded = False
            self.controls_main_page.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
            self.app_mixer_page.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Ignored)
            self.displays_page.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Ignored)
            self.controls_stack.setCurrentIndex(0)
            self.controls_stack.updateGeometry()
        if hasattr(self, "perf_stack") and self.perf_stack.currentIndex() != 0:
            self.perf_main_page.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
            self.perf_cooling_page.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Ignored)
            self.perf_stack.setCurrentIndex(0)
            self.perf_stack.updateGeometry()
        old_pix = self.stack.grab() if should_slide else None
        self.stack.setCurrentIndex(index)
        for idx, btn in enumerate(self._tab_buttons):
            btn.blockSignals(True)
            btn.setChecked(idx == index)
            btn.blockSignals(False)
        self.tab_bar.set_active_index(index, animate=self.isVisible())
        self._update_window_height()
        self._sync_hidden_sync_row()
        if should_slide and old_pix is not None:
            self._settle_widget_layout(self.stack.currentWidget())
            new_pix = self.stack.grab()
            self._page_transition.start_slide(
                old_pix,
                new_pix,
                direction=1 if index > old_index else -1,
                distance=14.0,
                response=0.18,
                target_rect=self._overlay_rect_for(self.stack),
            )
        self._update_scroll_chrome()
        self._sync_timers()
        if self._page_slide_active():
            self._pending_page_refresh = True
        else:
            self._refresh_active_page()

    def _escape(self):
        if getattr(self, "btn_hotkey_record", None) and self.btn_hotkey_record._recording:
            self.btn_hotkey_record._cancel()
        elif self.cmd_overlay.isVisible():
            self._close_command_palette()
        elif self.stack.currentIndex() == 0 and hasattr(self, "controls_stack") and self.controls_stack.currentIndex() != 0:
            self._set_controls_subview("main")
        elif self.stack.currentIndex() == 1 and hasattr(self, "perf_stack") and self.perf_stack.currentIndex() != 0:
            self._set_perf_subview("main")
        elif self.stack.currentIndex() != 0:
            self._open_page(0)
        else:
            self.showMinimized()

    def _refresh_icons(self):
        if self._dark is None:
            return
        t = tokens(self._dark, self._accent, high_contrast=self._high_contrast)
        self.btn_minimize.setIcon(vector_icon("minimize", t["muted"], 12))
        self.btn_close.setIcon(vector_icon("close", t["muted"], 12))
        if hasattr(self, "btn_header_cmd"):
            self.btn_header_cmd.setIcon(vector_icon("search", t["muted"], 13))
        if hasattr(self, "onboarding_icon"):
            self.onboarding_icon.setPixmap(vector_icon("sparkles", t["accent"], 13).pixmap(13, 13))
        self.btn_sleep_screens.setIcon(vector_icon("sleep", t["muted"], 11))
        self.btn_theme_toggle.setIcon(vector_icon("theme_light" if self._dark else "theme_dark", t["muted"], 13))
        os_name = "macOS" if sys.platform == "darwin" else "Windows"
        self.btn_theme_toggle.setToolTip(f"Switch {os_name} to Light mode" if self._dark else f"Switch {os_name} to Dark mode")
        awake_on = self.btn_awake.isChecked()
        self.btn_awake.setIcon(vector_icon("awake", t["accent"] if awake_on else t["muted"], 11))
        if hasattr(self, "btn_awake_menu"):
            self.btn_awake_menu.setIcon(vector_icon("chevron_down", t["muted"], 9))
        if hasattr(self, "btn_display_input"):
            self.btn_display_input.setIcon(vector_icon("chevron_down", t["muted"], 10))
        if hasattr(self, "btn_display_scale"):
            self.btn_display_scale.setIcon(vector_icon("chevron_down", t["muted"], 10))
        if hasattr(self, "btn_mic_menu"):
            self.btn_mic_menu.setIcon(vector_icon("chevron_down", t["muted"], 9))
        if hasattr(self, "btn_custom_color"):
            self.btn_custom_color.setIcon(vector_icon("palette", t["muted"], 13))
        self.btn_app_mixer.setIcon(vector_icon("chevron_right", t["muted"], 10))
        if hasattr(self, "btn_mixer_back"):
            self.btn_mixer_back.setIcon(vector_icon("chevron_left", t["muted"], 12))
        if hasattr(self, "btn_displays_back"):
            self.btn_displays_back.setIcon(vector_icon("chevron_left", t["muted"], 12))
        if hasattr(self, "btn_cooling_back"):
            self.btn_cooling_back.setIcon(vector_icon("chevron_left", t["muted"], 12))
        self._refresh_mute_icon()
        self._refresh_mic_icon()
        if hasattr(self, "combo_output"):
            for i in range(self.combo_output.count()):
                icon_name = self.combo_output.itemData(i, Qt.ItemDataRole.UserRole + 1)
                if icon_name:
                    self.combo_output.setItemIcon(i, vector_icon(str(icon_name), t["muted"], 13))

    def _refresh_mute_icon(self):
        if self._dark is None:
            return
        t = tokens(self._dark, self._accent, high_contrast=self._high_contrast)
        muted = self.btn_mute.isChecked()
        if muted:
            glyph, color = "volume_mute", t["accent"]
        elif self._last_volume is not None and self._last_volume < 45:
            glyph, color = "volume_low", t["muted"]
        else:
            glyph, color = "volume_high", t["muted"]
        icon = vector_icon(glyph, color, 13)
        tip = "Unmute audio" if muted else "Mute audio"
        self.btn_mute.setIcon(icon)
        self.btn_mute.setToolTip(tip)
        if hasattr(self, "slider_volume"):
            self.slider_volume.set_icon_name(glyph)
            self.slider_volume.set_muted(muted)
        if hasattr(self, "slider_mixer_master"):
            self.slider_mixer_master.set_icon_name(glyph)
            self.slider_mixer_master.set_muted(muted)
        if hasattr(self, "btn_mixer_master_mute"):
            self.btn_mixer_master_mute.setIcon(icon)
            self.btn_mixer_master_mute.setToolTip(tip)

    def _refresh_mic_icon(self):
        if self._dark is None:
            return
        t = tokens(self._dark, self._accent, high_contrast=self._high_contrast)
        muted = self.btn_mic_mute.isChecked()
        glyph = "mic_mute" if muted else "mic"
        color = t["error"] if muted else t["muted"]
        self.btn_mic_mute.setIcon(vector_icon(glyph, color, 12))
        mic_visible = not self.btn_mic_mute.isHidden()
        if hasattr(self, "mic_group"):
            self.mic_group.setVisible(mic_visible)
        if hasattr(self, "btn_mic_menu"):
            show_mic_menu = mic_visible and len(self._input_devices) >= 2
            self.btn_mic_menu.setVisible(show_mic_menu)
            if hasattr(self, "mic_split_divider"):
                self.mic_split_divider.setVisible(show_mic_menu)
        if hasattr(self, "audio_input_divider"):
            self.audio_input_divider.hide()
        active_mic = next((d.name for d in self._input_devices if d.is_default), "")
        base_tip = "Unmute microphone" if muted else "Mute microphone"
        if active_mic and len(self._input_devices) >= 2:
            self.btn_mic_mute.setToolTip(f"{base_tip} · {active_mic} (use ▾ or right-click to switch)")
        elif active_mic:
            self.btn_mic_mute.setToolTip(f"{base_tip} · {active_mic}")
        else:
            self.btn_mic_mute.setToolTip(base_tip)

    def _tray_tooltip_text(self, awake: bool = False) -> str:
        parts = ["Deskbar"]
        if awake and self._awake_until is not None:
            rem = max(1.0, self._awake_until - time.monotonic())
            parts.append(f"Awake {format_countdown(rem)}")
        elif awake:
            parts.append("Awake")
        if self._last_muted:
            parts.append("Muted")
        elif self._last_volume is not None:
            parts.append(f"Vol {int(self._last_volume)}%")
        snap = self._last_perf_snapshot
        if snap is not None:
            parts.append(f"CPU {snap.cpu_pct}%")
            if snap.gpu is not None:
                if snap.gpu.temp_c is not None:
                    parts.append(f"GPU {snap.gpu.temp_c}°C")
                else:
                    parts.append(f"GPU {snap.gpu.utilization_pct}%")
            cool_sensors = getattr(getattr(snap, "cooling", None), "sensors", ()) or ()
            coolant = next((s for s in cool_sensors if s.kind == "coolant"), None)
            if coolant is not None:
                parts.append(f"Coolant {coolant.value:.1f}°C")
            bat = getattr(snap, "battery", None)
            if bat is not None:
                parts.append(f"Bat {bat.percent}%")
        text = " · ".join(parts)
        return text if len(text) <= 120 else text[:117] + "…"

    def _update_tray_badge(self):
        if not hasattr(self, "tray"):
            return
        awake = bool(self.display_mgr.caffeine_active) or bool(self.config.caffeine_enabled and "awake" not in self._jobs)
        t = tokens(bool(self._dark), self._accent, high_contrast=self._high_contrast)
        self.tray.setIcon(create_tray_icon(awake=awake, accent=t["accent"], template=(sys.platform == "darwin")))
        self.tray.setToolTip(self._tray_tooltip_text(awake=awake))

    def _apply_theme(self, dark=False, accent=None, high_contrast=None):
        dark = bool(dark)
        accent_name = self._accent if accent is None else (accent if accent in ACCENT_PRESETS else "blue")
        hc = self._high_contrast if high_contrast is None else bool(high_contrast)
        if self._dark is dark and self._accent == accent_name and self._high_contrast == hc and self.styleSheet():
            return
        should_fade = (
            self._dark is not None
            and (self._dark is not dark or self._high_contrast != hc)
            and self.isVisible()
            and not self.preview
            and animations_enabled()
            and hasattr(self, "_theme_transition")
        )
        old_pix = self.root.grab() if should_fade else None
        self._dark = dark
        self._accent = accent_name
        self._high_contrast = hc
        self.setStyleSheet(stylesheet(dark, accent_name, high_contrast=hc))
        t = tokens(dark, accent_name, high_contrast=hc)
        self.tab_bar.dark = dark
        self.tab_bar.accent = accent_name
        self.tab_bar.high_contrast = hc
        self.tab_bar.sync_widths()
        self.net_segmented.dark = dark
        self.net_segmented.accent = accent_name
        self.net_segmented.high_contrast = hc
        if hasattr(self, "power_mode_seg"):
            self.power_mode_seg.dark = dark
            self.power_mode_seg.accent = accent_name
            self.power_mode_seg.high_contrast = hc
        self.accent_picker.dark = dark
        self.accent_picker.high_contrast = hc
        self.accent_picker.set_selected(accent_name)
        for sw in (self.detail_rgb_toggle, self.btn_startup, self.btn_boot_light, self.btn_pin, self.btn_hotkey, self.btn_wallpaper_live):
            sw.dark = dark
            sw.accent = accent_name
            sw.high_contrast = hc
            sw.update()
        self.combo_output.dark = dark
        self.combo_output.high_contrast = hc
        self.traffic_chart.color = QColor(t["sparkline"])
        for sp_name in ("cpu_sparkline", "gpu_sparkline"):
            sp = getattr(self, sp_name, None)
            if sp is not None:
                last_pct = sp.samples[-1] if sp.sample_count else 0.0
                g_temp = self._last_gpu_temp if sp_name == "gpu_sparkline" else None
                if last_pct >= 90 or (g_temp is not None and g_temp >= 88):
                    sp.color = QColor(t["error"])
                elif last_pct >= 75 or (g_temp is not None and g_temp >= 78):
                    sp.color = QColor(t["warn"])
                else:
                    sp.color = QColor(t["sparkline"])
                sp.update()
        themed_widgets = [
            *getattr(self, "preset_buttons", ()),
            *getattr(self, "wallpaper_buttons", ()),
            getattr(self, "slider_brightness", None),
            getattr(self, "slider_volume", None),
            getattr(self, "slider_rgb_brightness", None),
            getattr(self, "slider_mixer_master", None),
            getattr(self, "slider_displays_master", None),
            getattr(self, "memory_bar", None),
        ]
        for _, sl, _, _ in getattr(self, "_app_mixer_rows", ()):
            themed_widgets.append(sl)
        for row in getattr(self, "_monitor_rows", ()):
            themed_widgets.append(row[1])
        for _, _, _, dr_bar in getattr(self, "_drive_rows", ()):
            themed_widgets.append(dr_bar)
        for widget in themed_widgets:
            if widget is not None:
                widget.dark = dark
                widget.accent = accent_name
                widget.high_contrast = hc
                widget.update()
        if hasattr(self, "_scroll_fade"):
            self._scroll_fade.dark = dark
        for ov_name in ("_page_transition", "_controls_transition", "_theme_transition"):
            ov = getattr(self, ov_name, None)
            if ov is not None:
                ov.set_background(t["bg"])
        if hasattr(self, "cmd_scrim"):
            self.cmd_scrim.setStyleSheet(f"background: {t['scrim']}; border-radius: 10px;")
        if hasattr(self, "_cmd_shadow"):
            self._cmd_shadow.setColor(QColor(0, 0, 0, 150) if dark else QColor(17, 24, 39, 45))
        if hasattr(self, "_toast_shadow"):
            self._toast_shadow.setColor(QColor(0, 0, 0, 120) if dark else QColor(17, 24, 39, 36))
        if hasattr(self, "_onboarding_shadow"):
            self._onboarding_shadow.setColor(QColor(0, 0, 0, 120) if dark else QColor(17, 24, 39, 36))
        self._refresh_icons()
        if hasattr(self, "lighting_status") and not (
            self.rgb_engine.msi_conflict_running
            or self.rgb_engine.razer_conflict_running
            or self.rgb_engine.last_error
        ):
            hw_html = self._hardware_status_html()
            if hw_html:
                self.lighting_status.setText(hw_html)
        self._update_tray_badge()
        if hasattr(self, "live_wallpaper") and self.live_wallpaper.is_running:
            self.live_wallpaper.set_light_mode(not dark, animate=True)
        for w in (self.tab_bar, self.net_segmented, self.accent_picker, self.combo_output, self.traffic_chart, self.root):
            w.update()
        if hasattr(self, "power_mode_seg"):
            self.power_mode_seg.update()
        self._queue_backdrop()
        if should_fade and old_pix is not None:
            self._theme_transition.start_fade(old_pix, response=0.20)

    def _set_accent(self, name: str):
        if name not in ACCENT_PRESETS:
            return
        self.config.accent_color = name
        self._apply_theme(bool(self._dark), name)
        self._save_timer.start()

    def _toggle_windows_theme(self):
        target_dark = not bool(self._dark)
        prev_dark = bool(self._dark)
        self._apply_theme(target_dark, self._accent)

        def done(result, failed):
            if failed:
                self._apply_theme(prev_dark, self._accent)

        self._run("theme-mode", lambda: self.display_mgr.set_dark_mode(target_dark), done=done)

    def _live_swatch_state(self, effect: str):
        engine = self.rgb_engine
        with engine._lock:
            fans = list(engine.preview_fans) if engine.preview_fans else []
            kb = [list(row) for row in engine.preview_kb_grid] if engine.preview_kb_grid else []
            mouse = list(engine.preview_mouse) if engine.preview_mouse else []
            msi_on = bool(engine.msi_connected)
            kb_on = bool(engine.kb_connected)
            mouse_on = bool(engine.mouse_connected)

        if effect == "spectrum_cycle":
            if kb_on and kb and kb[2]:
                return kb[2][0], None
            if msi_on and fans:
                return fans[0], None
            if mouse_on and mouse:
                return mouse[0], None
            col = kb[2][0] if (kb and kb[2]) else (fans[0] if fans else (mouse[0] if mouse else None))
            return col, None

        if effect in ("spectrum_eclipse", "spectrum_orbit"):
            if msi_on and len(fans) >= 10:
                return None, tuple(fans[0:10])
            if mouse_on and len(mouse) >= 13:
                return None, tuple(mouse[1:13])
            if len(kb) >= 5 and all(len(r) >= 16 for r in kb):
                if effect == "spectrum_eclipse":
                    # Sample counterclockwise from the top, like the fan and mouse.
                    return None, (
                        kb[0][7], kb[0][0], kb[2][0], kb[4][0],
                        kb[4][7], kb[4][15], kb[2][15], kb[0][15],
                    )
                return None, (kb[0][2], kb[0][7], kb[0][13], kb[2][15], kb[4][13], kb[4][7], kb[4][2], kb[2][0])
            if len(fans) >= 10:
                return None, tuple(fans[0:10])
            return None, (tuple(mouse[1:13]) if len(mouse) >= 13 else None)

        if effect == "spectrum_prism":
            if msi_on and len(fans) >= 17:
                return None, tuple(fans[i] for i in (0, 4, 8, 12, 16))
            if kb_on and len(kb) >= 5 and len(kb[4]) >= 16:
                return None, (kb[0][0], kb[1][4], kb[2][8], kb[3][11], kb[4][15])
            if mouse_on and len(mouse) >= 12:
                return None, tuple(mouse[i] for i in (1, 3, 5, 7, 11))
            if len(fans) >= 17:
                return None, tuple(fans[i] for i in (0, 4, 8, 12, 16))
            if len(kb) >= 5 and len(kb[4]) >= 16:
                return None, (kb[0][0], kb[1][4], kb[2][8], kb[3][11], kb[4][15])
            return None, (tuple(mouse[i] for i in (1, 3, 5, 7, 11)) if len(mouse) >= 12 else None)

        if effect == "spectrum_wave":
            if msi_on and len(fans) >= 21:
                return None, tuple(fans[i] for i in (0, 5, 10, 15, 20))
            if kb_on and len(kb) >= 3 and len(kb[2]) >= 16:
                return None, tuple(kb[2][c] for c in (0, 4, 8, 11, 15))
            if mouse_on and len(mouse) >= 8:
                return None, tuple(mouse[i] for i in (1, 2, 4, 6, 7))
            if len(fans) >= 21:
                return None, tuple(fans[i] for i in (0, 5, 10, 15, 20))
            if len(kb) >= 3 and len(kb[2]) >= 16:
                return None, tuple(kb[2][c] for c in (0, 4, 8, 11, 15))
            return None, (tuple(mouse[i] for i in (1, 2, 4, 6, 7)) if len(mouse) >= 8 else None)

        if effect == "spectrum_ripple":
            if msi_on and len(fans) >= 6:
                return None, tuple(fans[i] for i in (0, 2, 3, 5))
            if kb_on and len(kb) >= 3 and len(kb[0]) >= 9 and len(kb[2]) >= 9:
                return None, (kb[2][8], kb[2][5], kb[1][2], kb[0][0])
            if mouse_on and len(mouse) >= 7:
                return None, (mouse[0], mouse[6], mouse[4], mouse[1])
            if len(fans) >= 6:
                return None, tuple(fans[i] for i in (0, 2, 3, 5))
            if len(kb) >= 3 and len(kb[0]) >= 9 and len(kb[2]) >= 9:
                return None, (kb[2][8], kb[2][5], kb[1][2], kb[0][0])
            return None, ((mouse[0], mouse[6], mouse[4], mouse[1]) if len(mouse) >= 7 else None)

        if effect == "spectrum_aurora":
            if msi_on and len(fans) >= 10:
                return None, tuple(fans[i] for i in (0, 3, 6, 9))
            if kb_on and len(kb) >= 5 and len(kb[4]) >= 15:
                return None, (kb[0][1], kb[2][5], kb[2][10], kb[4][14])
            if mouse_on and len(mouse) >= 13:
                return None, (mouse[2], mouse[5], mouse[9], mouse[12])
            if len(fans) >= 10:
                return None, tuple(fans[i] for i in (0, 3, 6, 9))
            if len(kb) >= 5 and len(kb[4]) >= 15:
                return None, (kb[0][1], kb[2][5], kb[2][10], kb[4][14])
            return None, ((mouse[2], mouse[5], mouse[9], mouse[12]) if len(mouse) >= 13 else None)

        if effect == "spectrum_starlight":
            if msi_on and len(fans) >= 20:
                return None, tuple(fans[i] for i in (0, 2, 5, 8, 13, 19))
            if kb_on and len(kb) >= 5 and len(kb[0]) >= 15:
                return None, (kb[0][2], kb[1][6], kb[2][11], kb[3][4], kb[4][9], kb[1][14])
            if mouse_on and len(mouse) >= 13:
                return None, tuple(mouse[i] for i in (0, 1, 3, 6, 9, 12))
            if len(fans) >= 20:
                return None, tuple(fans[i] for i in (0, 2, 5, 8, 13, 19))
            if len(kb) >= 5 and len(kb[0]) >= 15:
                return None, (kb[0][2], kb[1][6], kb[2][11], kb[3][4], kb[4][9], kb[1][14])
            return None, (tuple(mouse[i] for i in (0, 1, 3, 6, 9, 12)) if len(mouse) >= 13 else None)

        return None, None

    def _animate(self, *, force: bool = False):
        if not force and (self.preview or not self.isVisible() or self.isMinimized() or self.stack.currentIndex() != 0):
            return
        enabled = self.rgb_engine.rgb_enabled
        active_profile = self.rgb_engine.active_profile
        active_idx = next(
            (i for i, preset in enumerate(PRESETS) if enabled and matches_preset(active_profile, preset)),
            None,
        )
        live_color, live_samples = self._live_swatch_state(active_profile.effect) if active_idx is not None else (None, None)
        glow_rgb = live_color if live_color is not None else (live_samples[0] if live_samples else None)
        for i, (btn, swatch) in enumerate(zip(self.preset_buttons, self.preset_swatches)):
            target_color = live_color if i == active_idx else None
            target_samples = live_samples if i == active_idx else None
            if swatch.live_color != target_color or swatch.live_samples != target_samples:
                swatch.live_color = target_color
                swatch.live_samples = target_samples
                swatch.update()
            if hasattr(btn, "set_glow_color"):
                btn.set_glow_color(glow_rgb if i == active_idx else None)

    def _hardware_text(self):
        engine = self.rgb_engine
        if not engine.rgb_enabled:
            return "Lighting paused"
        parts = []
        for name, connected, battery in (
            ("Fans", engine.msi_connected, None),
            ("Keyboard", engine.kb_connected, engine.kb_battery),
            ("Mouse", engine.mouse_connected, engine.mouse_battery),
            ("OpenRGB", engine.openrgb_connected, None),
        ):
            if connected:
                parts.append(name + (f" {battery}%" if battery is not None else ""))
        hw = " · ".join(parts) if parts else "No compatible lights detected"
        profile = engine.active_profile
        if not any(matches_preset(profile, preset) for preset in PRESETS) and parts:
            return f"{profile.name} · {hw}"
        return hw

    def _hardware_status_html(self) -> str | None:
        engine = self.rgb_engine
        if not engine.rgb_enabled:
            return None
        t = tokens(bool(self._dark), self._accent, high_contrast=self._high_contrast)
        has_low = False
        parts = []
        for name, connected, battery in (
            ("Fans", engine.msi_connected, None),
            ("Keyboard", engine.kb_connected, engine.kb_battery),
            ("Mouse", engine.mouse_connected, engine.mouse_battery),
            ("OpenRGB", engine.openrgb_connected, None),
        ):
            if not connected:
                continue
            if battery is not None and battery <= 20:
                has_low = True
                col = t["error"] if battery <= 10 else t["warn"]
                parts.append(f'<span style="color:{col}; font-weight:600;">{html.escape(name)} {int(battery)}%</span>')
            elif battery is not None:
                parts.append(html.escape(f"{name} {int(battery)}%"))
            else:
                parts.append(html.escape(name))
        if not has_low:
            return None
        hw_html = " · ".join(parts)
        profile = engine.active_profile
        if not any(matches_preset(profile, preset) for preset in PRESETS) and parts:
            return f"{html.escape(profile.name)} · {hw_html}"
        return hw_html

    def _sync_lighting_visibility(self):
        if self.preview:
            self.lighting_section.show()
            return
        if self.rgb_engine.discovery_completed:
            show_lighting = self.rgb_engine.has_lighting_hardware
            was_visible = self.lighting_section.isVisible()
            self.lighting_section.setVisible(show_lighting)
            if hasattr(self, "boot_light_row"):
                self.boot_light_row.setVisible(
                    bool(self.btn_boot_light.isChecked() or self.rgb_engine.kb_connected)
                )
            if was_visible != show_lighting:
                self._update_window_height()

    def _poll(self):
        if self._closing or self.preview or not self.isVisible() or self.isMinimized():
            return
        if self._page_slide_active():
            self._pending_page_refresh = True
            return
        self._sync_lighting_visibility()
        warnings = []
        has_conflict = bool(self.rgb_engine.msi_conflict_running or self.rgb_engine.razer_conflict_running)
        if self.rgb_engine.msi_conflict_running and self.rgb_engine.razer_conflict_running:
            warnings.append("Razer and MSI software are overriding lights.")
        elif self.rgb_engine.msi_conflict_running:
            warnings.append("MSI software owns the fans.")
        elif self.rgb_engine.razer_conflict_running:
            warnings.append("Razer software may override colors.")
        if self.rgb_engine.last_error:
            warnings.append(self.rgb_engine.last_error)
        status_role = "warnText" if warnings else "muted"
        if self.lighting_status.property("role") != status_role:
            self.lighting_status.setProperty("role", status_role)
            self.lighting_status.style().unpolish(self.lighting_status)
            self.lighting_status.style().polish(self.lighting_status)
        self.lighting_status.setText(html.escape(" ".join(warnings)) if warnings else (self._hardware_status_html() or html.escape(self._hardware_text())))
        self.btn_take_over.setVisible(has_conflict)

        page = self.stack.currentIndex()
        first = not self._initial_poll_done

        def read():
            dark = bool(self.display_mgr.is_dark_mode()) if hasattr(self.display_mgr, "is_dark_mode") else is_windows_dark()
            stats = self.cleaner.get_bloatware_stats() if (page == 2 or first) else None
            if page == 0 or first:
                vol_pair = self.audio_mgr.get_master_volume()
                devices = self.audio_mgr.list_audio_devices()
                mic_muted = self.audio_mgr.get_mic_mute() if hasattr(self.audio_mgr, "get_mic_mute") else None
                sessions = self.audio_mgr.list_app_sessions() if hasattr(self.audio_mgr, "list_app_sessions") else []
                inputs = self.audio_mgr.list_input_devices() if hasattr(self.audio_mgr, "list_input_devices") else []
                monitors = self.display_mgr.list_monitors() if hasattr(self.display_mgr, "list_monitors") else []
            else:
                vol_pair, devices, mic_muted, sessions, inputs, monitors = None, None, None, None, None, None
            return (
                vol_pair,
                devices,
                dark,
                stats,
                mic_muted,
                sessions,
                inputs,
                monitors,
            )

        self._run("status", read, quiet=True, done=self._status_result)
        self._poll_startup(force=first)

    def _status_result(self, result, failed):
        if failed:
            self._notice("Could not refresh device status.", True)
            return
        self._initial_poll_done = True
        if len(result) == 4:
            vol_pair, devices, dark, stats = result
            mic_muted = getattr(self.audio_mgr, "get_mic_mute", lambda: None)() if self.preview else None
            sessions = getattr(self.audio_mgr, "list_app_sessions", lambda: [])() if self.preview else None
            inputs = getattr(self.audio_mgr, "list_input_devices", lambda: [])() if self.preview else None
            monitors = getattr(self.display_mgr, "list_monitors", lambda: [])() if self.preview else None
        elif len(result) == 6:
            vol_pair, devices, dark, stats, mic_muted, sessions = result
            inputs, monitors = None, None
        else:
            vol_pair, devices, dark, stats, mic_muted, sessions, inputs, monitors = result

        if inputs is not None:
            self._input_devices = list(inputs)
        if monitors is not None:
            self._monitors = list(monitors)
            self._sync_display_input_button()
            self._sync_display_scale_button()

        self._apply_theme(dark, self._accent)
        self._sync_awake_state()
        self._sync_lighting_visibility()

        if vol_pair is not None:
            volume, muted = vol_pair
            busy = "volume" in self._jobs or self._is_throttled("volume")
            self._last_volume = volume
            if not self.slider_volume.isSliderDown() and not self.slider_mixer_master.isSliderDown() and not busy:
                self.slider_volume.blockSignals(True)
                self.slider_volume.setValue(volume or 0)
                self.slider_volume.blockSignals(False)
                self.slider_mixer_master.blockSignals(True)
                self.slider_mixer_master.setValue(volume or 0)
                self.slider_mixer_master.blockSignals(False)
                vol_text = "Unavailable" if volume is None else f"{volume}%"
                self.volume_label.setText(vol_text)
                self.mixer_master_value.setText(vol_text)
            self.slider_volume.setEnabled(volume is not None)
            self.slider_mixer_master.setEnabled(volume is not None)
            if "mute" not in self._jobs:
                self._last_muted = bool(muted)
                for btn in (self.btn_mute, self.btn_mixer_master_mute):
                    btn.blockSignals(True)
                    btn.setChecked(bool(muted))
                    btn.setEnabled(volume is not None)
                    btn.blockSignals(False)
                self._refresh_mute_icon()

            if "mic-mute" not in self._jobs:
                if isinstance(mic_muted, bool):
                    self._last_mic_muted = mic_muted
                    self.btn_mic_mute.show()
                    self.btn_mic_mute.blockSignals(True)
                    self.btn_mic_mute.setChecked(mic_muted)
                    self.btn_mic_mute.blockSignals(False)
                    self._refresh_mic_icon()
                else:
                    self._last_mic_muted = None
                    self.btn_mic_mute.hide()
                    if hasattr(self, "btn_mic_menu"):
                        self.btn_mic_menu.hide()
                    if hasattr(self, "audio_input_divider"):
                        self.audio_input_divider.hide()

        if sessions is not None:
            self._sync_app_mixer(sessions)

        if devices is not None:
            self._audio_devices = devices
            if not self.combo_output.view().isVisible() and "route" not in self._jobs and "bluetooth" not in self._jobs:
                self._populate_unified_outputs(devices)

        if vol_pair is not None or monitors is not None or self.preview:
            available = self.display_mgr.brightness_available
            has_multi_controls = available or any(len(getattr(m, "supported_scales", ())) >= 2 for m in self._monitors)
            multi_mon = len(self._monitors) >= 2 and has_multi_controls
            self.slider_brightness.setEnabled(available)
            if hasattr(self, "slider_displays_master"):
                self.slider_displays_master.setEnabled(available)
            self.brightness_label.setEnabled(multi_mon)
            target_b_role = "valuePill" if multi_mon else "valueBtn"
            if self.brightness_label.property("role") != target_b_role:
                self.brightness_label.setProperty("role", target_b_role)
                self.brightness_label.style().unpolish(self.brightness_label)
                self.brightness_label.style().polish(self.brightness_label)
            self.brightness_label.setCursor(Qt.CursorShape.PointingHandCursor if multi_mon else Qt.CursorShape.ArrowCursor)
            self.brightness_hint.hide()
            bright_tip = "Adjust individual monitors" if multi_mon else ("" if available else "Monitor brightness unavailable (DDC/CI off)")
            self.brightness_label.setToolTip(bright_tip)
            self.slider_brightness.setToolTip("" if available else "Monitor brightness unavailable (DDC/CI off)")
            if not self.slider_brightness.isSliderDown() and not (hasattr(self, "slider_displays_master") and self.slider_displays_master.isSliderDown()) and "brightness" not in self._jobs and not self._is_throttled("brightness"):
                b_val = self.display_mgr.get_brightness()
                self.slider_brightness.blockSignals(True)
                self.slider_brightness.setValue(b_val)
                self.slider_brightness.blockSignals(False)
                if hasattr(self, "slider_displays_master"):
                    self.slider_displays_master.blockSignals(True)
                    self.slider_displays_master.setValue(b_val)
                    self.slider_displays_master.blockSignals(False)
                    self.displays_master_value.setText(f"{b_val}%" if available else "—")
                if available:
                    self.brightness_label.setText(self._brightness_text(b_val))
                else:
                    self.brightness_label.setText("Displays ›" if multi_mon else "Unavailable")
            if monitors is not None:
                self._sync_monitors(self._monitors)
                self._sync_display_input_button()
                self._sync_display_scale_button()

        if stats:
            razer_installed = getattr(stats, "razer_installed", True)
            msi_installed = getattr(stats, "msi_installed", True)
            show_razer = self.preview or bool(razer_installed or stats.razer_count > 0)
            show_msi = self.preview or bool(msi_installed or stats.msi_count > 0)
            self.razer_row.setVisible(show_razer)
            self.msi_row.setVisible(show_msi)
            show_apps_section = self.preview or show_razer or show_msi or self.rgb_engine.has_lighting_hardware
            self.lighting_apps_section.setVisible(show_apps_section)
            if hasattr(self, "rgb_setup_hint"):
                show_hint = (
                    sys.platform == "win32"
                    and not self.preview
                    and not self.rgb_engine.has_lighting_hardware
                    and (show_razer or show_msi)
                )
                self.rgb_setup_hint.setVisible(show_hint)

            self.razer_status.setText(f"{stats.razer_count} running · {stats.razer_mb:.0f} MB" if stats.razer_count else "Not running")
            if "vendor" not in self._jobs:
                self.btn_stop_razer.setEnabled(stats.razer_count > 0)
            self.msi_status.setText(f"{stats.msi_count} running · {stats.msi_mb:.0f} MB" if stats.msi_count else "Not running")
            if "vendor" not in self._jobs:
                self.btn_stop_msi.setEnabled(stats.msi_count > 0)
        self._update_tray_badge()

    @staticmethod
    def _audio_device_icon_name(dev) -> str:
        raw = f"{getattr(dev, 'name', '')} {getattr(dev, 'raw_name', '')}".lower()
        is_bt = bool(getattr(dev, "is_bluetooth", False))
        if any(tok in raw for tok in ("headphone", "headset", "airpod", "earbud", "earphone", "buds")):
            return "headphones"
        if is_bt:
            return "bluetooth"
        if any(tok in raw for tok in ("monitor", "display", "hdmi", "dp", "nvidia", "amd", "studio", "p32p", "lg ", "dell ")):
            return "display"
        return "volume_high"

    def _populate_unified_outputs(self, devices):
        connected = [d for d in devices if d.is_connected]
        disconnected_bt = [d for d in devices if d.is_bluetooth and not d.is_connected]
        t = tokens(bool(self._dark), self._accent, high_contrast=self._high_contrast)

        self.combo_output.blockSignals(True)
        self.combo_output.clear()

        default_idx = -1
        for dev in connected:
            icon_name = self._audio_device_icon_name(dev)
            self.combo_output.addItem(vector_icon(icon_name, t["muted"], 13), dev.name, f"route:{dev.id}")
            idx = self.combo_output.count() - 1
            tip = getattr(dev, "raw_name", "") or dev.name
            self.combo_output.setItemData(idx, tip, Qt.ItemDataRole.ToolTipRole)
            self.combo_output.setItemData(idx, icon_name, Qt.ItemDataRole.UserRole + 1)
            if dev.is_default:
                default_idx = idx

        if not connected:
            self.combo_output.addItem("No connected output", "none:")
            default_idx = 0

        if disconnected_bt:
            self.combo_output.insertSeparator(self.combo_output.count())
            for dev in disconnected_bt:
                icon_name = self._audio_device_icon_name(dev)
                self.combo_output.addItem(vector_icon(icon_name, t["muted"], 13), f"{dev.name} · Connect", f"bt-connect:{dev.id}")
                idx = self.combo_output.count() - 1
                tip = f"Connect {dev.name} and switch output"
                self.combo_output.setItemData(idx, tip, Qt.ItemDataRole.ToolTipRole)
                self.combo_output.setItemData(idx, icon_name, Qt.ItemDataRole.UserRole + 1)

        self.combo_output.insertSeparator(self.combo_output.count())
        self.combo_output.addItem("Bluetooth settings…", "bt-pair:")

        if default_idx >= 0:
            self.combo_output.setCurrentIndex(default_idx)
        self._active_output_index = max(0, default_idx) if self.combo_output.count() else -1
        if hasattr(self, "mixer_output_label"):
            active_name = connected[default_idx].name if (0 <= default_idx < len(connected)) else "No output"
            fm = self.mixer_output_label.fontMetrics()
            self.mixer_output_label.setText(fm.elidedText(active_name, Qt.TextElideMode.ElideRight, 180))
            self.mixer_output_label.setToolTip(active_name)
        self.combo_output.blockSignals(False)

        active_bt = next((d for d in connected if d.is_default and d.is_bluetooth), None)
        if active_bt is None and len(connected) == 1 and connected[0].is_bluetooth:
            active_bt = connected[0]
        if active_bt is not None:
            self.btn_bt_disconnect.setProperty("btDeviceId", active_bt.id)
            self.btn_bt_disconnect.setToolTip(f"Disconnect {active_bt.name}")
            self.btn_bt_disconnect.show()
        else:
            self.btn_bt_disconnect.setProperty("btDeviceId", "")
            self.btn_bt_disconnect.hide()

    def _select_audio_action(self, payload):
        if not isinstance(payload, str) or ":" not in payload:
            return
        action, _, dev_id = payload.partition(":")
        if action == "route" and dev_id:
            self._run(
                "route",
                lambda: self.audio_mgr.set_default_endpoint(dev_id),
                controls=(self.combo_output,),
                done=lambda r, f: self._poll(),
            )
        elif action == "bt-connect" and dev_id:
            dev_name = next((d.name for d in self._audio_devices if d.id == dev_id), "Bluetooth device")

            def bt_done(result, failed):
                if not failed:
                    self._toast(f"Connected {dev_name}", kind="success")
                self._poll()

            self._run(
                "bluetooth",
                lambda: self.audio_mgr.toggle_bluetooth_device(dev_id, True),
                controls=(self.combo_output, self.btn_bt_disconnect),
                done=bt_done,
            )
        elif action == "bt-pair":
            self._settings("bluetooth")

    def _route_audio(self, index):
        payload = self.combo_output.itemData(index)
        if payload in ("bt-pair:", "none:") or not payload:
            if 0 <= self._active_output_index < self.combo_output.count():
                self.combo_output.blockSignals(True)
                self.combo_output.setCurrentIndex(self._active_output_index)
                self.combo_output.blockSignals(False)
        self._select_audio_action(payload)

    def _disconnect_active_bluetooth(self):
        dev_id = self.btn_bt_disconnect.property("btDeviceId") or ""
        if not dev_id:
            return
        dev_name = next((d.name for d in self._audio_devices if d.id == dev_id), "Bluetooth device")

        def bt_done(result, failed):
            if not failed:
                self._toast(f"Disconnected {dev_name}", kind="info")
            self._poll()

        self._run(
            "bluetooth",
            lambda: self.audio_mgr.toggle_bluetooth_device(dev_id, False),
            controls=(self.combo_output, self.btn_bt_disconnect),
            done=bt_done,
        )

    def _app_icon(self, exe_path: str, app_name: str) -> QPixmap:
        key = (str(exe_path or ""), str(app_name or ""))
        cached = self._app_icon_cache.get(key)
        if cached is not None:
            return cached
        pix: QPixmap | None = None
        if exe_path and pathlib.Path(exe_path).is_file():
            try:
                ico = self._icon_provider.icon(QFileInfo(exe_path))
                if not ico.isNull():
                    pix = ico.pixmap(16, 16)
            except Exception:
                pix = None
        if pix is None or pix.isNull():
            dpr = 2
            pix = QPixmap(16 * dpr, 16 * dpr)
            pix.setDevicePixelRatio(dpr)
            pix.fill(Qt.GlobalColor.transparent)
            p = QPainter(pix)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            pal = (
                "#2563EB",
                "#7C3AED",
                "#059669",
                "#D97706",
                "#DC2626",
                "#0891B2",
                "#4F46E5",
            )
            bg = QColor(pal[sum(ord(ch) for ch in (app_name or "A")) % len(pal)])
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(bg)
            p.drawRoundedRect(QRectF(0.5, 0.5, 15.0, 15.0), 4.0, 4.0)
            font = p.font()
            font.setPixelSize(9)
            font.setWeight(font.Weight.Bold)
            p.setFont(font)
            p.setPen(QColor("#FFFFFF"))
            p.drawText(QRectF(0.0, 0.0, 16.0, 16.0), Qt.AlignmentFlag.AlignCenter, (app_name or "A")[:1].upper())
            p.end()
        if len(self._app_icon_cache) >= 32:
            self._app_icon_cache.clear()
        self._app_icon_cache[key] = pix
        return pix

    def _sync_app_mixer(self, sessions):
        clean_sessions = list(sessions)[:6]
        self._app_sessions = clean_sessions
        has_sessions = bool(clean_sessions)
        self.btn_app_mixer.setVisible(has_sessions)

        self.app_mixer_container.setVisible(has_sessions)
        self.app_mixer_empty.setVisible(not has_sessions)
        if not has_sessions:
            _clear_layout(self.app_mixer_layout)
            self._app_mixer_rows = []
            return
        if not self._mixer_expanded:
            return

        if len(self._app_mixer_rows) != len(clean_sessions):
            _clear_layout(self.app_mixer_layout)
            self._app_mixer_rows = []
            for _ in clean_sessions:
                row_w = QWidget()
                row_w.setObjectName("Page")
                row_w.setFixedHeight(self._row_height(40))
                rl = QVBoxLayout(row_w)
                rl.setContentsMargins(0, 0, 0, 0)
                rl.setSpacing(3)
                top = QHBoxLayout()
                top.setContentsMargins(0, 0, 0, 0)
                top.setSpacing(6)
                icon_lbl = QLabel()
                icon_lbl.setFixedSize(16, 16)
                top.addWidget(icon_lbl)
                name_lbl = label("", "rowTitle")
                top.addWidget(name_lbl, 1)
                val_lbl = label("—", "value")
                val_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                val_lbl.setFixedWidth(32)
                top.addWidget(val_lbl)
                mute_btn = self._button("", None, checkable=True, role="dangerIconGhost", tip="Mute app")
                mute_btn.setFixedSize(24, 22)
                mute_btn.setIconSize(QSize(12, 12))
                top.addWidget(mute_btn)
                rl.addLayout(top)

                slider = ClickSlider(
                    Qt.Orientation.Horizontal,
                    dark=bool(self._dark),
                    accent=self._accent,
                    compact=True,
                )
                slider.setObjectName("AppMixerSlider")
                slider.setRange(0, 100)
                rl.addWidget(slider)

                slider.valueChanged.connect(
                    lambda val, s=slider, v_lbl=val_lbl: self._on_app_slider(s, v_lbl, val)
                )
                mute_btn.clicked.connect(lambda checked=False, b=mute_btn: self._on_app_mute(b, checked))
                self.app_mixer_layout.addWidget(row_w)
                self._app_mixer_rows.append(((icon_lbl, name_lbl), slider, val_lbl, mute_btn))

        t = tokens(bool(self._dark), self._accent, high_contrast=self._high_contrast)
        for ((icon_lbl, name_lbl), slider, val_lbl, mute_btn), sess in zip(self._app_mixer_rows, clean_sessions):
            icon_lbl.setPixmap(self._app_icon(getattr(sess, "exe_path", ""), sess.name))
            fm = name_lbl.fontMetrics()
            name_lbl.setText(fm.elidedText(sess.name, Qt.TextElideMode.ElideRight, 210))
            name_lbl.setToolTip(sess.name)
            slider.setProperty("procName", sess.process_name)
            mute_btn.setProperty("procName", sess.process_name)
            if not slider.isSliderDown() and not self._is_throttled(f"app-vol-{sess.process_name}"):
                slider.blockSignals(True)
                slider.setValue(sess.volume)
                slider.blockSignals(False)
                val_lbl.setText(f"{sess.volume}%")
            slider.set_muted(sess.muted)
            mute_btn.blockSignals(True)
            mute_btn.setChecked(sess.muted)
            mute_btn.blockSignals(False)
            glyph = "volume_mute" if sess.muted else "volume_low"
            mute_btn.setIcon(vector_icon(glyph, t["error"] if sess.muted else t["muted"], 12))
            mute_btn.setToolTip(f"Unmute {sess.name}" if sess.muted else f"Mute {sess.name}")

    def _toggle_app_mixer(self, checked: bool = True):
        self._set_app_mixer_open(bool(checked))

    def _on_app_slider(self, slider: QSlider, val_lbl: QLabel, value: int):
        proc = slider.property("procName") or ""
        val_lbl.setText(f"{value}%")
        if not proc:
            return
        self._throttle(
            f"app-vol-{proc}",
            lambda p=proc, v=value: self._run(
                f"app-vol-{p}",
                lambda: self.audio_mgr.set_app_volume(p, v),
                coalesce=True,
                quiet=True,
            ),
            interval_ms=35,
        )

    def _on_app_mute(self, btn: QPushButton, checked: bool | None = None):
        proc = btn.property("procName") or ""
        if not proc:
            return
        t = tokens(bool(self._dark), self._accent)
        muted = bool(btn.isChecked()) if checked is None else bool(checked)
        btn.blockSignals(True)
        btn.setChecked(muted)
        btn.blockSignals(False)
        btn.setIcon(vector_icon("volume_mute" if muted else "volume_low", t["error"] if muted else t["muted"], 12))
        for (_, sl, _, mb) in self._app_mixer_rows:
            if mb is btn:
                sl.set_muted(muted)
                break
        self._run(
            f"app-mute-{proc}",
            lambda: self.audio_mgr.toggle_app_mute(proc),
            done=lambda r, f: self._poll(),
        )

    def _sync_awake_state(self):
        awake = bool(self.display_mgr.caffeine_active) or bool(self.config.caffeine_enabled and "awake" not in self._jobs)
        self.btn_awake.blockSignals(True)
        self.btn_awake.setChecked(awake)
        if awake and self._awake_until is not None:
            rem = max(0.0, self._awake_until - time.monotonic())
            self.btn_awake.setText(f"Awake · {format_countdown(rem)}" if rem > 0 else "Awake")
        else:
            self.btn_awake.setText("Awake")
        self.btn_awake.blockSignals(False)
        self.btn_awake.setToolTip(
            "Keeping display and PC awake (click to allow sleep, right-click for timer)"
            if awake
            else "Keep display and PC awake (right-click for timer)"
        )
        self._refresh_icons()
        if hasattr(self, "lighting_status") and not (
            self.rgb_engine.msi_conflict_running
            or self.rgb_engine.razer_conflict_running
            or self.rgb_engine.last_error
        ):
            hw_html = self._hardware_status_html()
            if hw_html:
                self.lighting_status.setText(hw_html)
        self._update_tray_badge()

    def _set_awake(self, enabled: bool, *, duration_minutes: int | None = None):
        prev_enabled = bool(self.config.caffeine_enabled)
        prev_until = self._awake_until
        enabled = bool(enabled)
        if enabled and duration_minutes is not None:
            self._awake_until = time.monotonic() + max(1, int(duration_minutes)) * 60.0
            if not self.preview and not self._awake_timer.isActive():
                self._awake_timer.start()
        elif not enabled:
            self._awake_until = None
            self._awake_timer.stop()
        else:
            self._awake_until = None
            self._awake_timer.stop()

        self.config.caffeine_enabled = enabled
        self._sync_awake_state()

        def work():
            ok = self.display_mgr.set_caffeine(enabled)
            if not ok:
                raise OSError("Windows did not allow Keep Awake mode")
            return (enabled,)

        def done(result, failed):
            if failed:
                self.config.caffeine_enabled = prev_enabled
                self._awake_until = prev_until
                if prev_until is None:
                    self._awake_timer.stop()
            else:
                self._save_timer.start()
            self._sync_awake_state()

        self._run("awake", work, done=done)

    def _toggle_awake(self, enabled: bool):
        self._set_awake(bool(enabled))

    def _awake_menu(self, pos: QPoint):
        menu = QMenu(self.btn_awake)
        for label_txt, mins in (("30 minutes", 30), ("1 hour", 60), ("2 hours", 120), ("Indefinitely", None)):
            act = QAction(label_txt, menu)
            act.triggered.connect(lambda checked=False, m=mins: self._set_awake(True, duration_minutes=m))
            menu.addAction(act)
        if self.btn_awake.isChecked():
            menu.addSeparator()
            off = QAction("Turn off", menu)
            off.triggered.connect(lambda checked=False: self._set_awake(False))
            menu.addAction(off)
        menu.exec(self.btn_awake.mapToGlobal(pos))

    def _check_awake_expiry(self):
        if self._closing or self._awake_until is None:
            return
        if time.monotonic() >= self._awake_until:
            self._set_awake(False)
        else:
            self._sync_awake_state()

    def _open_drive(self, letter: str):
        raw = str(letter or "").strip()
        if not raw:
            return
        if not self.preview:
            if raw.startswith("/"):
                QDesktopServices.openUrl(QUrl.fromLocalFile(raw))
            else:
                clean = raw.rstrip("\\/")
                if clean:
                    QDesktopServices.openUrl(QUrl.fromLocalFile(f"{clean}\\"))

    def _poll_performance(self):
        if self._closing or self.preview or not self.isVisible() or self.stack.currentIndex() != 1:
            return
        if self._page_slide_active():
            self._pending_page_refresh = True
            return
        self._gpu_probed = True
        self._run("perf-status", self.perf_mgr.snapshot, quiet=True, done=self._perf_result)

    def _set_perf_subview(self, view: str):
        idx = 1 if view == "cooling" else 0
        old_idx = self.perf_stack.currentIndex() if hasattr(self, "perf_stack") else idx
        if hasattr(self, "_controls_transition"):
            self._controls_transition.stop()
        should_slide = (
            old_idx != idx
            and self.isVisible()
            and not self.preview
            and animations_enabled()
            and hasattr(self, "_controls_transition")
        )
        old_pix = self.perf_stack.grab() if should_slide else None
        if hasattr(self, "perf_stack"):
            for p_idx, page_w in ((0, self.perf_main_page), (1, self.perf_cooling_page)):
                page_w.setSizePolicy(
                    QSizePolicy.Policy.Preferred,
                    QSizePolicy.Policy.Preferred if p_idx == idx else QSizePolicy.Policy.Ignored,
                )
            self.perf_stack.setCurrentIndex(idx)
            self.perf_stack.updateGeometry()
        if idx == 1 and self._last_perf_snapshot is not None:
            self._sync_cooling_subview(getattr(self._last_perf_snapshot, "cooling", None))
        self._refresh_icons()
        if should_slide and old_pix is not None:
            self._settle_widget_layout(self.perf_stack.currentWidget())
            self._settle_widget_layout(self.perf_stack)
            new_pix = self.perf_stack.grab()
            direction = 1 if idx > old_idx else -1
            self._controls_transition.start_slide(
                old_pix,
                new_pix,
                direction=direction,
                distance=32.0,
                response=0.18,
                target_rect=self._overlay_rect_for(self.perf_stack),
            )

    def _sync_power_mode_buttons(self, mode: str | None, *, animate: bool = False):
        if not hasattr(self, "power_mode_seg"):
            return
        self._power_mode = mode
        for btn in self.power_mode_buttons:
            btn.blockSignals(True)
            btn.setChecked(btn.property("powerMode") == mode)
            btn.blockSignals(False)
        self.power_mode_seg.sync_selection(animate=animate and self.isVisible())

    def _set_power_mode(self, mode: str):
        if mode not in POWER_MODES:
            return
        prev_mode = self._power_mode
        self._sync_power_mode_buttons(mode, animate=True)

        def done(result, failed):
            if failed or not result:
                self._sync_power_mode_buttons(prev_mode, animate=False)
                if not failed:
                    self._notice("Could not change Windows Power Mode", error=True)
                return
            self._toast(f"Power mode set to {POWER_MODE_LABELS[mode]}", kind="success")
            self._poll_performance()

        self._run(
            "power-mode",
            lambda m=mode: self.perf_mgr.set_power_mode(m),
            controls=tuple(self.power_mode_buttons),
            done=done,
        )

    @staticmethod
    def _format_cooling_sensor_value(sensor) -> str:
        if sensor.kind == "coolant":
            return f"{sensor.value:.1f} {sensor.unit}"
        if sensor.kind == "flow":
            val = f"{sensor.value:.0f}" if sensor.value >= 10.0 else f"{sensor.value:.1f}"
            return f"{val} {sensor.unit}"
        if sensor.unit == "RPM":
            if sensor.value == 0:
                return "Zero-RPM" if sensor.kind == "fan" else "0 RPM"
            if sensor.percent is not None:
                return f"{int(round(sensor.value)):,} RPM · {sensor.percent}%"
            return f"{int(round(sensor.value)):,} RPM"
        return f"{int(round(sensor.value))} {sensor.unit}"

    def _sync_cooling_subview(self, cooling):
        sensors = tuple(getattr(cooling, "sensors", ()) or ())
        sources = tuple(getattr(cooling, "sources", ()) or ())
        liquid = [s for s in sensors if s.kind in ("coolant", "flow", "pump")]
        fans = [s for s in sensors if s.kind == "fan"]
        sig = (
            tuple((s.name, s.kind, s.value, s.unit, s.percent, s.source) for s in sensors),
            sources,
        )
        if sig == self._last_cooling_signature:
            return
        self._last_cooling_signature = sig

        def _populate(layout, items):
            _clear_layout(layout)
            for idx, s in enumerate(items):
                row_w = QWidget()
                row_w.setObjectName("Page")
                row_w.setFixedHeight(self._row_height(22))
                rl = QHBoxLayout(row_w)
                rl.setContentsMargins(0, 0, 0, 0)
                rl.setSpacing(8)
                name_lbl = label(s.name, "rowTitle")
                val_lbl = label(self._format_cooling_sensor_value(s), "value")
                val_lbl.setToolTip(f"Source: {s.source} (read-only)")
                rl.addWidget(name_lbl, 1)
                rl.addWidget(val_lbl)
                layout.addWidget(row_w)

        self.cooling_liquid_card.setVisible(bool(liquid))
        if liquid:
            _populate(self.cooling_liquid_layout, liquid)
        self.cooling_fans_card.setVisible(bool(fans))
        if fans:
            _populate(self.cooling_fans_layout, fans)

        if sources:
            self.cooling_sources_label.setText(f"Read-only · {' · '.join(sources)} · BIOS / firmware controls curves")
        else:
            self.cooling_sources_label.setText(
                "No cooling sensors detected. Auto-detects NVML, aquasuite, Aqua Computer HID, HWiNFO & LHM."
            )

    def _open_aquasuite_dialog(self):
        self._in_modal = True
        try:
            dlg = QDialog(self)
            dlg.setWindowTitle("Link aquasuite Export")
            dlg.setFixedWidth(360)
            t = tokens(bool(self._dark), self._accent, high_contrast=self._high_contrast)
            dlg.setStyleSheet(
                f"QDialog {{ background: {t['bg']}; color: {t['text']}; }}"
                f"QLineEdit {{ background: {t['subtle']}; color: {t['text']}; "
                f"border: 1px solid {t['border']}; border-radius: 6px; padding: 5px 8px; }}"
            )
            lay = QVBoxLayout(dlg)
            lay.setContentsMargins(14, 12, 14, 12)
            lay.setSpacing(8)
            info = label(
                "Enter your aquasuite Shared Memory export name (e.g. LogDataExport) "
                "or choose an XML file. Strictly read-only.",
                "muted",
                True,
            )
            lay.addWidget(info)

            row = QHBoxLayout()
            row.setSpacing(6)
            edit = QLineEdit(str(getattr(self.config, "aquasuite_export", "") or ""))
            edit.setPlaceholderText("LogDataExport or C:\\path\\export.xml")
            row.addWidget(edit, 1)

            def _browse():
                chosen, _ = QFileDialog.getOpenFileName(
                    dlg,
                    "Select aquasuite XML Export",
                    "",
                    "XML Files (*.xml);;All Files (*)",
                )
                if chosen:
                    edit.setText(chosen)

            btn_browse = self._button("Browse…", _browse, role="subtle")
            btn_browse.setFixedHeight(26)
            row.addWidget(btn_browse)
            lay.addLayout(row)

            btns = QHBoxLayout()
            btns.setSpacing(6)
            btn_clear = self._button("Clear", lambda: edit.setText(""), role="subtle")
            btn_clear.setFixedHeight(26)
            btns.addWidget(btn_clear)
            btns.addStretch()
            btn_cancel = self._button("Cancel", dlg.reject, role="subtle")
            btn_cancel.setFixedHeight(26)
            btns.addWidget(btn_cancel)
            btn_save = self._button("Save", dlg.accept, role="accent")
            btn_save.setFixedHeight(26)
            btns.addWidget(btn_save)
            lay.addLayout(btns)

            if dlg.exec() == QDialog.DialogCode.Accepted:
                val = edit.text().strip()[:260]
                self.config.aquasuite_export = val
                self.config.save()
                if hasattr(self.perf_mgr, "set_aquasuite_export"):
                    self.perf_mgr.set_aquasuite_export(val)
                self._last_cooling_signature = None
                self._poll_performance()
                self._toast(
                    "aquasuite export linked (read-only)" if val else "aquasuite export reset to auto-detect",
                    kind="success",
                )
        finally:
            self._in_modal = False

    def _perf_result(self, snap, failed):
        if failed or snap is None:
            return
        self._last_perf_snapshot = snap
        t = tokens(bool(self._dark), self._accent, high_contrast=self._high_contrast)
        if hasattr(self, "battery_label"):
            bat_text, bat_tip = format_battery_badge(getattr(snap, "battery", None))
            if bat_text:
                self.battery_label.setText(f"· {bat_text}")
                self.battery_label.setToolTip(bat_tip)
                self.battery_label.show()
            else:
                self.battery_label.hide()
        self._update_tray_badge()
        pm = getattr(snap, "power_mode", None)
        if hasattr(self, "power_mode_seg") and "power-mode" not in self._jobs:
            if pm in POWER_MODES:
                self.power_mode_seg.setVisible(True)
                self._sync_power_mode_buttons(pm, animate=False)
            elif sys.platform != "win32":
                self.power_mode_seg.setVisible(False)

        cooling = getattr(snap, "cooling", None)
        cool_sensors = tuple(getattr(cooling, "sensors", ()) or ())
        if hasattr(self, "cooling_row"):
            has_cool = bool(cool_sensors)
            self.cooling_row.setVisible(has_cool)
            self.cooling_divider.setVisible(has_cool)
            if has_cool:
                summary = format_cooling_summary(cooling)
                self.cooling_summary_label.setText(f"{summary}  ›" if summary else "Details  ›")
                tip_lines = [f"{s.name}: {self._format_cooling_sensor_value(s)}" for s in cool_sensors]
                if getattr(cooling, "sources", ()):
                    tip_lines.append(f"Sources: {', '.join(cooling.sources)} (read-only)")
                self.cooling_row.setToolTip("\n".join(tip_lines))
            if hasattr(self, "perf_stack") and self.perf_stack.currentIndex() == 1:
                self._sync_cooling_subview(cooling)
        self.cpu_title.setToolTip(f"{snap.cpu_name} ({snap.cpu_cores} cores)")
        self.cpu_value.setText(f"{snap.cpu_pct}%")
        self.cpu_sub_value.setText(f"{snap.cpu_freq_ghz:.1f} GHz" if snap.cpu_freq_ghz else "")
        if hasattr(self, "cpu_sparkline"):
            self.cpu_sparkline.color = QColor(t["error"] if snap.cpu_pct >= 90 else (t["warn"] if snap.cpu_pct >= 75 else t["sparkline"]))
            if not self.preview:
                self.cpu_sparkline.append(snap.cpu_pct)
            else:
                self.cpu_sparkline.update()

        if snap.gpu is None:
            self._last_gpu_temp = None
            if self.preview or self._gpu_probed:
                self.gpu_widget.hide()
        else:
            self._last_gpu_temp = snap.gpu.temp_c
            self.gpu_widget.show()
            self.gpu_title.setText("GPU")
            self.gpu_title.setToolTip(snap.gpu.name)
            self.gpu_value.setText(f"{snap.gpu.utilization_pct}%")
            if snap.gpu.temp_c is not None:
                self.gpu_sub_value.setText(f"{snap.gpu.temp_c}°C")
            else:
                self.gpu_sub_value.setText(f"{snap.gpu.vram_used_gb:.1f}G")
            self.gpu_value.setToolTip(f"VRAM: {snap.gpu.vram_used_gb:.1f} / {snap.gpu.vram_total_gb:.0f} GB")
            self.gpu_sub_value.setToolTip(f"VRAM: {snap.gpu.vram_used_gb:.1f} / {snap.gpu.vram_total_gb:.0f} GB")
            if hasattr(self, "gpu_sparkline"):
                g_pct = snap.gpu.utilization_pct
                g_temp = snap.gpu.temp_c
                if g_pct >= 90 or (g_temp is not None and g_temp >= 88):
                    self.gpu_sparkline.color = QColor(t["error"])
                elif g_pct >= 75 or (g_temp is not None and g_temp >= 78):
                    self.gpu_sparkline.color = QColor(t["warn"])
                else:
                    self.gpu_sparkline.color = QColor(t["sparkline"])
                if not self.preview:
                    self.gpu_sparkline.append(g_pct)
                else:
                    self.gpu_sparkline.update()

        self.memory_value.setText(f"{snap.memory_used_gb:.1f} / {snap.memory_total_gb:.0f} GB")
        free_mem = max(0.0, snap.memory_total_gb - snap.memory_used_gb)
        self.memory_value.setToolTip(f"{free_mem:.1f} GB available · {snap.memory_pct}% used")
        self.memory_bar.setValue(max(0, min(100, snap.memory_pct)))

        if self._drive_placeholder_shown or len(self._drive_rows) != len(snap.drives):
            _clear_layout(self.drives_layout)
            self._drive_rows = []
            self._drive_placeholder_shown = False
            if not snap.drives:
                self.drives_layout.addWidget(label("No drives detected", "muted"))
            for _ in snap.drives:
                row_btn = QPushButton("")
                row_btn.setProperty("role", "driveRow")
                row_btn.setCursor(Qt.CursorShape.PointingHandCursor)
                row_btn.setFocusPolicy(Qt.FocusPolicy.TabFocus)
                row_btn.setFlat(True)
                vbox = QVBoxLayout(row_btn)
                vbox.setContentsMargins(0, 1, 0, 1)
                vbox.setSpacing(2)
                top = QHBoxLayout()
                top.setSpacing(8)
                name_lbl = label("", "rowTitle")
                name_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                val_lbl = label("", "value")
                val_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                top.addWidget(name_lbl, 1)
                top.addWidget(val_lbl)
                bar = SmoothProgressBar(
                    dark=bool(self._dark),
                    accent=self._accent,
                    semantic_mode="storage",
                )
                bar.high_contrast = self._high_contrast
                bar.setRange(0, 100)
                bar.setTextVisible(False)
                bar.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                vbox.addLayout(top)
                vbox.addWidget(bar)
                row_btn.setFixedHeight(self._row_height(26))
                row_btn.clicked.connect(
                    lambda checked=False, btn=row_btn: self._open_drive(btn.property("driveLetter") or "")
                )
                self.drives_layout.addWidget(row_btn)
                self._drive_rows.append((row_btn, name_lbl, val_lbl, bar))

        for (row_btn, name_lbl, val_lbl, bar), drv in zip(self._drive_rows, snap.drives):
            row_btn.setProperty("driveLetter", getattr(drv, "mountpoint", "") or drv.letter)
            name_lbl.setText(f"{drv.letter} {drv.label}")
            val_lbl.setText(f"{format_bytes_gb(drv.free_gb)} free")
            row_btn.setToolTip(
                f"{format_bytes_gb(drv.used_gb)} used of {format_bytes_gb(drv.total_gb)} ({drv.percent}%) — Click to open"
            )
            bar.setValue(drv.percent)
            role = "critical" if drv.percent >= 90 else ("warn" if drv.percent >= 80 else "")
            if bar.property("role") != role:
                bar.setProperty("role", role)
            bar.update()

        hidden = {name.lower() for name in self.config.hidden_sync_tasks}
        visible_tasks = [t for t in snap.sync_tasks if t.name.lower() not in hidden]
        has_sync = bool(visible_tasks or snap.cloud_apps)
        self.sync_section.setVisible(has_sync)
        if not has_sync:
            self._last_sync_signature = None
            return

        job_busy = "sync-run" in self._jobs
        task_rows = []
        for task in visible_tasks:
            rel = format_relative_time(getattr(task, "last_run_at", None)) if getattr(task, "last_run_at", None) is not None else task.last_run
            is_running = bool(getattr(task, "is_running", False)) or (job_busy and self._running_sync_task == task.name)
            status_kind = getattr(task, "status_kind", "")
            result_note = getattr(task, "result_note", "")
            if is_running:
                status_txt, status_role = "Syncing now…", "muted"
            elif status_kind == "warn":
                status_txt, status_role = f"Synced · warnings ({rel})", "warnText"
            elif task.last_ok is True:
                status_txt, status_role = f"Synced {rel}", "muted"
            elif task.last_ok is False:
                status_txt, status_role = f"Failed {rel}", "warnText"
            else:
                status_txt, status_role = "Not run yet", "muted"
            task_rows.append((task, status_txt, status_role, is_running, result_note))

        sync_sig = (
            tuple((t.name, status_txt, status_role, is_running, job_busy, note) for t, status_txt, status_role, is_running, note in task_rows),
            tuple(snap.cloud_apps),
        )
        t = tokens(bool(self._dark), self._accent, high_contrast=self._high_contrast)
        if sync_sig != self._last_sync_signature:
            self._last_sync_signature = sync_sig
            _clear_layout(self.sync_tasks_layout)
            self._sync_task_buttons = {}
            for task, status_txt, status_role, is_running, result_note in task_rows:
                row = QWidget()
                row.setObjectName("Page")
                row.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
                row.customContextMenuRequested.connect(
                    lambda pos, r=row, name=task.name: self._sync_task_menu(r, pos, name)
                )
                rlay = QHBoxLayout(row)
                rlay.setContentsMargins(0, 0, 0, 0)
                rlay.setSpacing(10)
                col = QVBoxLayout()
                col.setSpacing(1)
                col.addWidget(label(task.display_name, "rowTitle"))
                status_row = QHBoxLayout()
                status_row.setContentsMargins(0, 0, 0, 0)
                status_row.setSpacing(6)
                status_dot = QFrame()
                status_dot.setFixedSize(7, 7)
                if is_running:
                    dot_col = t["accent"]
                elif getattr(task, "status_kind", "") == "warn":
                    dot_col = t["warn"]
                elif task.last_ok is True:
                    dot_col = t["ok"]
                elif task.last_ok is False:
                    dot_col = t["error"]
                else:
                    dot_col = t["muted"]
                status_dot.setStyleSheet(f"background: {dot_col}; border: none; border-radius: 3px;")
                status_row.addWidget(status_dot)
                status_lbl = label(status_txt, status_role, True)
                tip = f"Last run: {task.last_run}"
                if result_note:
                    tip += f" · {result_note}"
                elif task.last_ok is False and task.result_code is not None:
                    tip += f" (exit code {task.result_code})"
                status_lbl.setToolTip(tip)
                status_row.addWidget(status_lbl, 1)
                col.addLayout(status_row)
                rlay.addLayout(col, 1)

                btn_text = "Syncing…" if is_running else "Run"
                run_btn = self._button(
                    btn_text,
                    lambda checked=False, t=task.name: self._run_sync_task(t),
                    role="syncRunning" if is_running else "subtle",
                    tip=f"Run {task.display_name} now",
                )
                run_btn.setFixedWidth(72 if is_running else 56)
                if job_busy or is_running:
                    run_btn.setEnabled(False)
                self._sync_task_buttons[task.name] = run_btn
                rlay.addWidget(run_btn, 0, Qt.AlignmentFlag.AlignVCenter)
                self.sync_tasks_layout.addWidget(row)

            if snap.cloud_apps:
                self.cloud_sync_label.setContentsMargins(0, 2, 0, 0)
                self.cloud_sync_label.setText("Cloud · " + " · ".join(snap.cloud_apps))
                self.cloud_sync_label.show()
            else:
                self.cloud_sync_label.hide()

    def _sync_task_menu(self, row: QWidget, pos: QPoint, task_name: str):
        menu = QMenu(row)
        hide_action = QAction("Hide from Deskbar", menu)
        hide_action.triggered.connect(lambda checked=False, n=task_name: self._hide_sync_task(n))
        menu.addAction(hide_action)
        if self.config.hidden_sync_tasks:
            restore_action = QAction("Show hidden sync tasks", menu)
            restore_action.triggered.connect(self._restore_hidden_sync_tasks)
            menu.addAction(restore_action)
        menu.exec(row.mapToGlobal(pos))

    def _sync_section_menu(self, pos: QPoint):
        if not self.config.hidden_sync_tasks:
            return
        menu = QMenu(self.sync_section)
        restore_action = QAction("Show hidden sync tasks", menu)
        restore_action.triggered.connect(self._restore_hidden_sync_tasks)
        menu.addAction(restore_action)
        menu.exec(self.sync_section.mapToGlobal(pos))

    def _sync_hidden_sync_row(self):
        if not hasattr(self, "hidden_sync_row"):
            return
        hidden = list(getattr(self.config, "hidden_sync_tasks", []) or [])
        has_hidden = bool(hidden)
        self.hidden_sync_row.setVisible(has_hidden)
        if has_hidden:
            count = len(hidden)
            self.btn_restore_hidden_sync.setText(f"Restore sync ({count})")

    def _hide_sync_task(self, task_name: str):
        cleaned = str(task_name or "").strip()
        if not cleaned:
            return
        display_name = cleaned.replace("_", " ")
        if self._last_perf_snapshot is not None:
            for t in self._last_perf_snapshot.sync_tasks:
                if t.name.lower() == cleaned.lower():
                    display_name = t.display_name
                    break
        if cleaned.lower() not in {n.lower() for n in self.config.hidden_sync_tasks}:
            self.config.hidden_sync_tasks.append(cleaned)
            self._save_config()
        self._sync_hidden_sync_row()
        if self._last_perf_snapshot is not None:
            self._perf_result(self._last_perf_snapshot, False)
        self._toast(f"Hid {display_name}", kind="info", undo_cb=lambda n=cleaned: self._unhide_sync_task(n))

    def _unhide_sync_task(self, task_name: str):
        cleaned = str(task_name or "").strip().lower()
        if not cleaned:
            return
        before = len(self.config.hidden_sync_tasks)
        self.config.hidden_sync_tasks = [t for t in self.config.hidden_sync_tasks if t.lower() != cleaned]
        if len(self.config.hidden_sync_tasks) != before:
            self._save_config()
            self._sync_hidden_sync_row()
            if self._last_perf_snapshot is not None:
                self._perf_result(self._last_perf_snapshot, False)

    def _restore_hidden_sync_tasks(self):
        if not self.config.hidden_sync_tasks:
            return
        self.config.hidden_sync_tasks.clear()
        self._save_config()
        self._sync_hidden_sync_row()
        if self._last_perf_snapshot is not None:
            self._perf_result(self._last_perf_snapshot, False)

    def _run_sync_task(self, task_name: str):
        self._running_sync_task = task_name
        display_name = str(task_name or "").replace("_", " ")
        if self._last_perf_snapshot is not None:
            for t in self._last_perf_snapshot.sync_tasks:
                if t.name.lower() == task_name.lower():
                    display_name = t.display_name
                    break
        btn = self._sync_task_buttons.get(task_name)
        if btn is not None:
            btn.setText("Syncing…")
            btn.setFixedWidth(72)
        controls = tuple(self._sync_task_buttons.values())

        def done(result, failed):
            self._running_sync_task = None
            if not failed:
                self._toast(f"{display_name} finished", kind="success")
            if self._last_perf_snapshot is not None:
                self._perf_result(self._last_perf_snapshot, False)
            self._run("perf-status", lambda: self.perf_mgr.snapshot(refresh_tasks=True), quiet=True, done=self._perf_result)

        self._run(
            "sync-run",
            lambda: self.perf_mgr.run_sync_task(task_name),
            controls=controls,
            done=done,
        )

    def _poll_network(self):
        if self._closing or self.preview or not self.isVisible() or self.stack.currentIndex() != 0:
            return
        if self._page_slide_active():
            self._pending_page_refresh = True
            return
        self._run("network-status", self.network_mgr.snapshot, quiet=True, done=self._network_result)

    def _sync_startup(self, startup_enabled, boot_light_enabled):
        if "startup" not in self._jobs:
            self.btn_startup.blockSignals(True)
            self.btn_startup.setChecked(bool(startup_enabled))
            self.btn_startup.blockSignals(False)
        if "boot-light" not in self._jobs:
            self.btn_boot_light.blockSignals(True)
            self.btn_boot_light.setChecked(bool(boot_light_enabled))
            self.btn_boot_light.blockSignals(False)
        show_boot_light = bool(boot_light_enabled or self.rgb_engine.kb_connected or self.preview)
        self.boot_light_row.setVisible(show_boot_light)

    def _poll_startup(self, *, force: bool = False):
        if self._closing or self.preview or not self.isVisible():
            return
        if not force and self.stack.currentIndex() != 2:
            return
        if self._page_slide_active():
            self._pending_page_refresh = True
            return
        self._run(
            "startup-status",
            lambda: (self.startup_mgr.is_startup_enabled(), self.startup_mgr.is_boot_light_enabled()),
            quiet=True,
            done=lambda result, failed: self._sync_startup(*result) if not failed and result else None,
        )

    def _toggle_startup(self, enabled):
        def work():
            self.startup_mgr.set_startup_enabled(enabled)
            return (self.startup_mgr.is_startup_enabled(), self.startup_mgr.is_boot_light_enabled())

        def done(result, failed):
            if not failed and result:
                self._sync_startup(*result)
            else:
                self._sync_startup(not enabled, self.btn_boot_light.isChecked())

        self._run("startup", work, controls=(self.btn_startup,), done=done)

    def _toggle_boot_light(self, enabled):
        def work():
            self.startup_mgr.set_boot_light_enabled(enabled)
            return (self.startup_mgr.is_startup_enabled(), self.startup_mgr.is_boot_light_enabled())

        def done(result, failed):
            if not failed and result:
                self._sync_startup(*result)
            else:
                self._sync_startup(self.btn_startup.isChecked(), not enabled)

        self._run("boot-light", work, controls=(self.btn_boot_light,), done=done)

    def _toggle_pin(self, pinned):
        self.config.window_pinned = bool(pinned)
        if not self.preview:
            self.config.save()
            was_visible = self.isVisible()
            self._unregister_native_hooks()
            self.setWindowFlags(self._window_flags(self.config.window_pinned))
            if was_visible:
                self.show()
                self.raise_()
                self.activateWindow()
                self._identity_hwnd = None
                self._queue_backdrop()

    def _change_hotkey(self, chord: str):
        parsed = parse_hotkey(chord)
        if parsed is None:
            self.btn_hotkey_record.set_hotkey(self.config.hotkey)
            self._notice("Include Ctrl, Alt, or Shift with a key.", True)
            return
        prev_chord = self.config.hotkey
        prev_enabled = self.config.hotkey_enabled
        hwnd = self._native_hooks_hwnd
        if self._hotkey_registered and hwnd and sys.platform == "win32":
            try:
                ctypes.windll.user32.UnregisterHotKey(wintypes.HWND(hwnd), _HOTKEY_ID)
            except Exception:
                pass
            self._hotkey_registered = False
        elif sys.platform == "darwin" and self._mac_hotkey is not None:
            self._mac_hotkey.unregister()
            self._hotkey_registered = False

        self.config.hotkey = chord
        self.config.hotkey_enabled = True
        self.btn_hotkey_record.set_hotkey(chord)
        self.btn_hotkey.setChecked(True)
        self.btn_hotkey.setToolTip(f"Toggle Deskbar from anywhere with {chord}")

        if not self.preview and sys.platform in ("win32", "darwin") and os.environ.get("QT_QPA_PLATFORM") != "offscreen":
            self._ensure_native_hooks()
            if not self._hotkey_registered:
                self.config.hotkey = prev_chord
                self.config.hotkey_enabled = prev_enabled
                self.btn_hotkey_record.set_hotkey(prev_chord)
                self.btn_hotkey.setChecked(prev_enabled)
                if prev_enabled:
                    self._ensure_native_hooks()
                self._notice(f"Shortcut {chord} is already used by another app.", True)
                return
        self._save_timer.start()

    def _toggle_hotkey(self, enabled: bool):
        self.config.hotkey_enabled = bool(enabled)
        if not self.preview:
            self.config.save()
            if enabled:
                self._ensure_native_hooks()
                if not self._hotkey_registered and sys.platform in ("win32", "darwin") and os.environ.get("QT_QPA_PLATFORM") != "offscreen":
                    self.config.hotkey_enabled = False
                    self.config.save()
                    self.btn_hotkey.blockSignals(True)
                    self.btn_hotkey.setChecked(False)
                    self.btn_hotkey.blockSignals(False)
                    self._notice(f"Shortcut {self.config.hotkey} is unavailable right now.", True)
            else:
                hwnd = self._native_hooks_hwnd
                if self._hotkey_registered and hwnd and sys.platform == "win32":
                    try:
                        ctypes.windll.user32.UnregisterHotKey(wintypes.HWND(hwnd), _HOTKEY_ID)
                    except Exception:
                        pass
                elif sys.platform == "darwin" and self._mac_hotkey is not None:
                    self._mac_hotkey.unregister()
                self._hotkey_registered = False

    def _network_result(self, result, failed):
        if failed:
            self.network_rate_label.setText("Unavailable")
            self.traffic_chart.clear()
            return
        adapters, rates = result
        self._network_adapters = adapters
        active = next((a for a in adapters if a.default_route and a.connected), None)
        down, up = rates.get(active.index, ("—", "—")) if active else ("—", "—")
        pref = getattr(self, "_network_pref", "Automatic")
        if active and pref == "Automatic":
            self.network_rate_label.setText(f"{active.kind} · ↓ {down} · ↑ {up}")
        elif active:
            self.network_rate_label.setText(f"↓ {down} · ↑ {up}")
        else:
            self.network_rate_label.setText("Offline")

        active_index = active.index if active else None
        if getattr(self, "_traffic_adapter", None) != active_index:
            self.traffic_chart.clear()
        self._traffic_adapter = active_index

        try:
            value, unit = down.split()
            value = float(value) * {"Kbps": 0.001, "Mbps": 1, "Gbps": 1000}[unit]
        except (ValueError, KeyError):
            value = None
        if value is not None:
            self.traffic_chart.append(value)

        kind_connected: dict[str, bool] = {}
        kind_default: dict[str, bool] = {}
        for kind in ("Ethernet", "Wi-Fi"):
            matches = [a for a in adapters if a.kind == kind]
            kind_connected[kind] = any(a.connected for a in matches)
            kind_default[kind] = any(a.default_route and a.connected for a in matches)

        checked_kind = pref if (pref in ("Ethernet", "Wi-Fi") and kind_connected.get(pref)) else (
            "Automatic" if pref == "Automatic" else (
                "Ethernet" if kind_default.get("Ethernet") else ("Wi-Fi" if kind_default.get("Wi-Fi") else "Automatic")
            )
        )

        for button in self.network_buttons:
            kind = button.property("networkKind")
            if kind == "Automatic":
                button.setEnabled(True)
                button.setChecked(checked_kind == "Automatic")
                continue
            matches = [a for a in adapters if a.kind == kind]
            button.setEnabled(kind_connected.get(kind, False))
            button.setChecked(checked_kind == kind)
            adapter = next((a for a in matches if a.default_route), matches[0] if matches else None)
            if adapter:
                button.setToolTip(f"{adapter.name} · {adapter.link_speed}")
        self.net_segmented.sync_selection(animate=self.isVisible())

    def _sync_lighting(self):
        profile = self.rgb_engine.active_profile
        enabled = self.rgb_engine.rgb_enabled
        self.detail_rgb_toggle.blockSignals(True)
        self.detail_rgb_toggle.setChecked(enabled)
        self.detail_rgb_toggle.blockSignals(False)
        for button, preset in zip(self.preset_buttons, PRESETS):
            button.blockSignals(True)
            button.setChecked(enabled and matches_preset(profile, preset))
            button.blockSignals(False)
        bright = max(5, min(100, int(profile.brightness)))
        if not self.slider_rgb_brightness.isSliderDown():
            self.slider_rgb_brightness.blockSignals(True)
            self.slider_rgb_brightness.setValue(bright)
            self.slider_rgb_brightness.blockSignals(False)
            self.rgb_brightness_label.setText(f"{bright}%")
        self.slider_rgb_brightness.setEnabled(enabled)
        for swatch in self.preset_swatches:
            if swatch.live_color is not None or swatch.live_samples is not None:
                swatch.live_color = None
                swatch.live_samples = None
                swatch.update()
        self._sync_timers()
        self._animate(force=self.preview)

    def _rgb_brightness(self, value: int):
        val = max(5, min(100, int(value)))
        self.rgb_brightness_label.setText(f"{val}%")
        self.rgb_engine.update_profile(brightness=val)
        self._save_timer.start()

    def _preset(self, index, *, _from_wallpaper: bool = False):
        preset = PRESETS[index]
        # Optimistic immediate UI update — never lock buttons while USB syncs.
        self.detail_rgb_toggle.setChecked(True)
        for idx, btn in enumerate(self.preset_buttons):
            btn.blockSignals(True)
            btn.setChecked(idx == index)
            btn.blockSignals(False)

        with self.rgb_engine._lock:
            target = next(
                (i for i, existing in enumerate(self.config.profiles) if matches_preset(existing, preset)),
                None,
            )
            if target is None:
                self.config.profiles.append(deepcopy(preset))
                target = len(self.config.profiles) - 1

        def apply():
            self.rgb_engine.set_msi_hardware_mode(False)
            self.rgb_engine.set_active_profile(target)
            return self.rgb_engine.set_rgb_enabled(True)

        self._run(
            "lighting",
            apply,
            done=lambda r, f: self._sync_lighting(),
            coalesce=True,
        )
        if not _from_wallpaper and getattr(self.config, "wallpaper_live", False) and getattr(self.config, "wallpaper_sync_lighting", True):
            wp_slug = effect_to_wallpaper_preset(preset.effect, fallback=getattr(self.config, "wallpaper_preset", "aurora"))
            self.config.wallpaper_preset = wp_slug
            self.live_wallpaper.set_tint(None)
            self.live_wallpaper.set_preset(wp_slug, animate=True)
            self._sync_wallpaper_ui()
            self._save_timer.start()

    def _lighting_color_menu(self, anchor: QPushButton, pos: QPoint):
        menu = QMenu(anchor)
        for label_txt, rgb in _WHITE_TEMPS:
            act = QAction(label_txt, menu)
            act.triggered.connect(lambda checked=False, n=label_txt, c=rgb: self._apply_custom_static_color(c, n))
            menu.addAction(act)
        menu.addSeparator()
        custom_act = QAction("Custom color…", menu)
        custom_act.triggered.connect(self._pick_custom_color)
        menu.addAction(custom_act)
        menu.exec(anchor.mapToGlobal(pos))

    def _pick_custom_color(self):
        cur = self.rgb_engine.active_profile.colors[0] if self.rgb_engine.active_profile.colors else (96, 185, 255)
        self._in_modal = True
        try:
            chosen = QColorDialog.getColor(QColor(*cur), self, "Choose lighting color")
        finally:
            self._in_modal = False
        if chosen.isValid():
            self._apply_custom_static_color((chosen.red(), chosen.green(), chosen.blue()), "Custom")

    def _apply_custom_static_color(self, rgb: tuple[int, int, int], name: str = "Custom"):
        r, g, b = (max(0, min(255, int(c))) for c in rgb)
        bright = max(5, min(100, int(self.slider_rgb_brightness.value())))
        custom_profile = RGBProfile(
            name=name,
            effect="static_gradient",
            colors=[(r, g, b), (r, g, b)],
            speed=0.10,
            spread=0.0,
            brightness=bright,
        )
        self.detail_rgb_toggle.setChecked(True)
        for btn in self.preset_buttons:
            btn.blockSignals(True)
            btn.setChecked(False)
            btn.blockSignals(False)

        with self.rgb_engine._lock:
            existing_idx = next(
                (
                    i
                    for i, p in enumerate(self.config.profiles)
                    if not any(matches_preset(p, preset) for preset in PRESETS)
                    and p.effect == "static_gradient"
                ),
                None,
            )
            if existing_idx is not None:
                self.config.profiles[existing_idx] = deepcopy(custom_profile)
                target = existing_idx
            else:
                self.config.profiles.append(deepcopy(custom_profile))
                target = len(self.config.profiles) - 1

        def apply():
            self.rgb_engine.set_msi_hardware_mode(False)
            self.rgb_engine.set_active_profile(target)
            return self.rgb_engine.set_rgb_enabled(True)

        self._run("lighting", apply, done=lambda res, fail: self._sync_lighting(), coalesce=True)
        if getattr(self.config, "wallpaper_live", False) and getattr(self.config, "wallpaper_sync_lighting", True):
            self.live_wallpaper.set_tint((r, g, b))
        self._save_timer.start()

    def _toggle_rgb(self, enabled):
        enabled = bool(enabled)
        self.detail_rgb_toggle.setChecked(enabled)
        self.slider_rgb_brightness.setEnabled(enabled)
        self._run(
            "lighting",
            lambda: self.rgb_engine.set_rgb_enabled(enabled),
            done=lambda r, f: self._sync_lighting(),
            coalesce=True,
        )

    def _take_over_lighting(self):
        razer = bool(self.rgb_engine.razer_conflict_running)
        msi = bool(self.rgb_engine.msi_conflict_running)
        if not razer and not msi:
            return
        stop_fn = getattr(self.cleaner, "stop_vendor_with_services", None) or self.cleaner.kill_bloatware
        self._run(
            "vendor",
            lambda: stop_fn(razer, msi),
            controls=(self.btn_take_over, self.btn_stop_razer, self.btn_stop_msi),
            done=lambda r, f: (
                self._run("lighting", self.rgb_engine._check_hardware_and_conflicts, quiet=True),
                self._poll(),
            ),
        )

    def _check_colors(self):
        if "lighting" in self._jobs:
            self._notice("Wait for the current lighting change to finish.", True)
            return
        self._in_modal = True
        dialog = QDialog(self)
        dialog.setWindowTitle("Check lighting colors")
        dialog.setMinimumWidth(340)
        layout = QVBoxLayout(dialog)
        layout.addWidget(label("Compare your lights with a solid color", "section", True))
        layout.addWidget(label("Every device should show the same color. Closing restores your profile.", "muted", True))
        swatch_caption = label("Choose a color", "rowTitle")
        swatch_caption.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(swatch_caption)
        swatch = QFrame()
        swatch.setMinimumHeight(88)
        layout.addWidget(swatch)
        buttons = []
        row = QHBoxLayout()

        def choose(name, color):
            def completed(result, failed):
                if not failed:
                    swatch_caption.setText(f"Expected: {name}")
                    swatch.setStyleSheet(f"background: rgb{color}; border-radius: 8px;")

            self._run("color-check", lambda: self.rgb_engine.check_color(color), controls=tuple(buttons), done=completed)

        for name, color in (("Red", (255, 0, 0)), ("Green", (0, 255, 0)), ("Blue", (0, 0, 255)), ("White", (255, 255, 255)), ("Off", (0, 0, 0))):
            button = self._button(name, lambda checked=False, n=name, c=color: choose(n, c))
            buttons.append(button)
            row.addWidget(button)
        layout.addLayout(row)
        done = self._button("Done", dialog.accept)
        buttons.append(done)
        layout.addWidget(done)
        dialog.setModal(True)

        def restore():
            if "color-check" in self._jobs:
                QTimer.singleShot(50, restore)
                return
            self._run("lighting", self.rgb_engine.end_color_check)

        def on_finished(result):
            self._in_modal = False
            restore()

        dialog.finished.connect(on_finished)
        self._color_dialog = dialog
        dialog.show()
        choose("Red", (255, 0, 0))

    def _apply_master_volume_ui(self, value: int):
        val = max(0, min(100, int(value)))
        self._last_volume = val
        self.volume_label.setText(f"{val}%")
        if hasattr(self, "mixer_master_value"):
            self.mixer_master_value.setText(f"{val}%")
        if self.slider_volume.value() != val and not self.slider_volume.isSliderDown():
            self.slider_volume.blockSignals(True)
            self.slider_volume.setValue(val)
            self.slider_volume.blockSignals(False)
        if hasattr(self, "slider_mixer_master") and self.slider_mixer_master.value() != val and not self.slider_mixer_master.isSliderDown():
            self.slider_mixer_master.blockSignals(True)
            self.slider_mixer_master.setValue(val)
            self.slider_mixer_master.blockSignals(False)
        self._refresh_mute_icon()
        self._volume(val)

    def _on_volume_slider(self, value: int):
        self._apply_master_volume_ui(value)

    def _on_mixer_master_slider(self, value: int):
        self._apply_master_volume_ui(value)

    def _volume(self, value):
        self._throttle("volume", lambda: self._run("volume", lambda: self.audio_mgr.set_master_volume(value), coalesce=True), interval_ms=35)

    def _sync_mute_buttons(self, muted: bool):
        for btn in (self.btn_mute, getattr(self, "btn_mixer_master_mute", None)):
            if btn is not None:
                btn.blockSignals(True)
                btn.setChecked(muted)
                btn.blockSignals(False)
        self._refresh_mute_icon()

    def _mute(self, target: bool | None = None):
        prev = bool(self._last_muted)
        desired = (not prev) if target is None else bool(target)
        self._last_muted = desired
        self._sync_mute_buttons(desired)

        def work():
            value = self.audio_mgr.toggle_mute()
            if value is None:
                raise OSError("Audio output is unavailable")
            return (value,)

        def done(result, failed):
            if failed:
                self._last_muted = prev
                self._sync_mute_buttons(prev)
            self._poll()

        self._run("mute", work, done=done)

    def _toggle_mic_mute(self, target: bool | None = None):
        prev = bool(self._last_mic_muted)
        desired = (not prev) if target is None else bool(target)
        self._last_mic_muted = desired
        self.btn_mic_mute.blockSignals(True)
        self.btn_mic_mute.setChecked(desired)
        self.btn_mic_mute.blockSignals(False)
        self._refresh_mic_icon()

        def work():
            val = self.audio_mgr.toggle_mic_mute()
            if val is None:
                raise OSError("Microphone unavailable")
            return (val,)

        def done(result, failed):
            if failed:
                self._last_mic_muted = prev
                self.btn_mic_mute.blockSignals(True)
                self.btn_mic_mute.setChecked(prev)
                self.btn_mic_mute.blockSignals(False)
                self._refresh_mic_icon()
            self._poll()

        self._run("mic-mute", work, done=done)

    def _mic_menu(self, pos: QPoint):
        menu = QMenu(self.btn_mic_mute)
        if self._input_devices:
            for dev in self._input_devices:
                act = QAction(dev.name, menu)
                act.setCheckable(True)
                act.setChecked(bool(dev.is_default))
                act.triggered.connect(lambda checked=False, d=dev.id: self._select_input_device(d))
                menu.addAction(act)
            menu.addSeparator()
        settings_act = QAction("Sound settings…", menu)
        settings_act.triggered.connect(lambda: self._settings("sound"))
        menu.addAction(settings_act)
        menu.exec(self.btn_mic_mute.mapToGlobal(pos))

    def _select_input_device(self, device_id: str):
        if not device_id:
            return
        self._run(
            "mic-route",
            lambda: self.audio_mgr.set_default_endpoint(device_id),
            done=lambda r, f: self._poll(),
        )

    def _brightness_text(self, value: int) -> str:
        return f"{int(value)}% ›" if len(self._monitors) >= 2 else f"{int(value)}%"

    def _apply_master_brightness_ui(self, value: int):
        val = max(0, min(100, int(value)))
        self.brightness_label.setText(self._brightness_text(val))
        if hasattr(self, "displays_master_value"):
            self.displays_master_value.setText(f"{val}%")
        if self.slider_brightness.value() != val and not self.slider_brightness.isSliderDown():
            self.slider_brightness.blockSignals(True)
            self.slider_brightness.setValue(val)
            self.slider_brightness.blockSignals(False)
        if hasattr(self, "slider_displays_master") and self.slider_displays_master.value() != val and not self.slider_displays_master.isSliderDown():
            self.slider_displays_master.blockSignals(True)
            self.slider_displays_master.setValue(val)
            self.slider_displays_master.blockSignals(False)
        self._brightness(val)

    def _on_brightness_slider(self, value: int):
        self._apply_master_brightness_ui(value)

    def _on_displays_master_slider(self, value: int):
        val = max(0, min(100, int(value)))
        for row in self._monitor_rows:
            slider, val_lbl = row[1], row[2]
            if slider.isEnabled() and not slider.isSliderDown():
                slider.blockSignals(True)
                slider.setValue(val)
                slider.blockSignals(False)
                val_lbl.setText(f"{val}%")
        self._apply_master_brightness_ui(val)

    def _sync_display_input_button(self):
        if not hasattr(self, "btn_display_input"):
            return
        input_mons = [m for m in self._monitors if len(getattr(m, "inputs", ())) >= 2]
        if not input_mons:
            self.btn_display_input.hide()
            return
        primary = input_mons[0]
        cur = getattr(primary, "current_input", None)
        active = next((inp for inp in primary.inputs if inp.code == cur), None)
        self.btn_display_input.setText(active.short_name if active is not None else "Input")
        tip_name = active.name if active is not None else "Unknown"
        self.btn_display_input.setToolTip(f"{primary.name} input: {tip_name} (click to switch)")
        self.btn_display_input.show()

    def _display_input_menu_for_monitor(self, mon, anchor: QWidget) -> None:
        inputs = tuple(getattr(mon, "inputs", ()) or ())
        if len(inputs) < 2:
            return
        menu = QMenu(anchor)
        cur = getattr(mon, "current_input", None)
        for inp in inputs:
            act = QAction(inp.name, menu)
            act.setCheckable(True)
            act.setChecked(cur == inp.code)
            act.triggered.connect(
                lambda checked=False, mid=mon.id, code=inp.code, iname=inp.name: self._switch_monitor_input(mid, code, iname)
            )
            menu.addAction(act)
        menu.exec(anchor.mapToGlobal(QPoint(0, anchor.height())))

    def _open_display_input_menu(self):
        input_mons = [m for m in self._monitors if len(getattr(m, "inputs", ())) >= 2]
        if not input_mons:
            return
        if len(input_mons) == 1:
            self._display_input_menu_for_monitor(input_mons[0], self.btn_display_input)
            return
        menu = QMenu(self.btn_display_input)
        for mon in input_mons:
            menu.addSection(mon.name)
            cur = getattr(mon, "current_input", None)
            for inp in mon.inputs:
                act = QAction(inp.name, menu)
                act.setCheckable(True)
                act.setChecked(cur == inp.code)
                act.triggered.connect(
                    lambda checked=False, mid=mon.id, code=inp.code, iname=inp.name: self._switch_monitor_input(mid, code, iname)
                )
                menu.addAction(act)
        menu.exec(self.btn_display_input.mapToGlobal(QPoint(0, self.btn_display_input.height())))

    def _switch_monitor_input(self, monitor_id: str, input_code: int, input_name: str):
        if not hasattr(self.display_mgr, "set_monitor_input"):
            return

        def work():
            ok = self.display_mgr.set_monitor_input(monitor_id, int(input_code))
            if not ok:
                raise OSError(getattr(self.display_mgr, "last_error", "") or "Monitor rejected the input switch")
            return True

        def done(result, failed):
            if not failed:
                for mon in self._monitors:
                    if mon.id == monitor_id:
                        mon.current_input = int(input_code)
                self._sync_display_input_button()
                if hasattr(self, "controls_stack") and self.controls_stack.currentIndex() == 2:
                    self._sync_monitors(self._monitors)
                self._toast(f"Switched input to {input_name}", kind="success")
            self._poll()

        controls = (self.btn_display_input,) if hasattr(self, "btn_display_input") else ()
        self._run("display-input", work, controls=controls, done=done)

    def _sync_display_scale_button(self):
        if not hasattr(self, "btn_display_scale"):
            return
        scale_mons = [m for m in self._monitors if len(getattr(m, "supported_scales", ())) >= 2]
        if not scale_mons:
            self.btn_display_scale.hide()
            return
        primary = next((m for m in scale_mons if getattr(m, "is_primary", False)), scale_mons[0])
        cur = getattr(primary, "scale_percent", None)
        rec = getattr(primary, "recommended_scale", None)
        self.btn_display_scale.setText(f"{cur}%" if cur is not None else "Scale")
        if cur is not None and rec == cur:
            tip = f"{primary.name} scale: {cur}% (Recommended — click to change)"
        elif cur is not None:
            tip = f"{primary.name} scale: {cur}% (click to change)"
        else:
            tip = f"Change {primary.name} display scale"
        self.btn_display_scale.setToolTip(tip)
        self.btn_display_scale.show()

    def _display_scale_menu_for_monitor(self, mon, anchor: QWidget) -> None:
        scales = tuple(getattr(mon, "supported_scales", ()) or ())
        if len(scales) < 2:
            return
        menu = QMenu(anchor)
        cur = getattr(mon, "scale_percent", None)
        rec = getattr(mon, "recommended_scale", None)
        for pct in scales:
            lbl = f"{pct}% (Recommended)" if rec == pct else f"{pct}%"
            act = QAction(lbl, menu)
            act.setCheckable(True)
            act.setChecked(cur == pct)
            act.triggered.connect(
                lambda checked=False, mid=mon.id, p=pct, mname=mon.name: self._switch_monitor_scale(mid, p, mname)
            )
            menu.addAction(act)
        menu.exec(anchor.mapToGlobal(QPoint(0, anchor.height())))

    def _open_display_scale_menu(self):
        scale_mons = [m for m in self._monitors if len(getattr(m, "supported_scales", ())) >= 2]
        if not scale_mons:
            return
        if len(scale_mons) == 1:
            self._display_scale_menu_for_monitor(scale_mons[0], self.btn_display_scale)
            return
        menu = QMenu(self.btn_display_scale)
        for mon in scale_mons:
            menu.addSection(mon.name)
            cur = getattr(mon, "scale_percent", None)
            rec = getattr(mon, "recommended_scale", None)
            for pct in mon.supported_scales:
                lbl = f"{pct}% (Recommended)" if rec == pct else f"{pct}%"
                act = QAction(lbl, menu)
                act.setCheckable(True)
                act.setChecked(cur == pct)
                act.triggered.connect(
                    lambda checked=False, mid=mon.id, p=pct, mname=mon.name: self._switch_monitor_scale(mid, p, mname)
                )
                menu.addAction(act)
        menu.exec(self.btn_display_scale.mapToGlobal(QPoint(0, self.btn_display_scale.height())))

    def _switch_monitor_scale(self, monitor_id: str, scale_percent: int, monitor_name: str = ""):
        if not hasattr(self.display_mgr, "set_monitor_scale"):
            return
        pct = int(scale_percent)

        def work():
            ok = self.display_mgr.set_monitor_scale(monitor_id, pct)
            if not ok:
                raise OSError(getattr(self.display_mgr, "last_error", "") or f"Display rejected {pct}% scaling")
            return True

        def done(result, failed):
            if not failed:
                for mon in self._monitors:
                    if mon.id == monitor_id:
                        mon.scale_percent = pct
                self._sync_display_scale_button()
                if hasattr(self, "controls_stack") and self.controls_stack.currentIndex() == 2:
                    self._sync_monitors(self._monitors)
                multi = len([m for m in self._monitors if len(getattr(m, "supported_scales", ())) >= 2]) >= 2
                msg = f"{monitor_name} scale set to {pct}%" if (multi and monitor_name) else f"Display scale set to {pct}%"
                self._toast(msg, kind="success")
            self._poll()

        controls = (self.btn_display_scale,) if hasattr(self, "btn_display_scale") else ()
        self._run("display-scale", work, controls=controls, done=done)

    def _sync_monitors(self, monitors):
        clean_monitors = list(monitors or [])[:6]
        self._monitors = clean_monitors
        self._sync_display_input_button()
        self._sync_display_scale_button()
        if hasattr(self, "displays_count_label"):
            self.displays_count_label.setText(f"{len(clean_monitors)} displays" if len(clean_monitors) != 1 else "1 display")
        if not hasattr(self, "monitors_container"):
            return
        if not clean_monitors:
            _clear_layout(self.monitors_layout)
            self._monitor_rows = []
            return
        if not hasattr(self, "controls_stack") or self.controls_stack.currentIndex() != 2:
            return
        if len(self._monitor_rows) != len(clean_monitors):
            _clear_layout(self.monitors_layout)
            self._monitor_rows = []
            for _ in clean_monitors:
                row_w = QWidget()
                row_w.setObjectName("Page")
                row_w.setFixedHeight(self._row_height(43))
                rl = QVBoxLayout(row_w)
                rl.setContentsMargins(0, 0, 0, 0)
                rl.setSpacing(3)
                top = QHBoxLayout()
                top.setContentsMargins(0, 0, 0, 0)
                top.setSpacing(6)
                icon_lbl = QLabel()
                icon_lbl.setFixedSize(13, 13)
                top.addWidget(icon_lbl)
                name_lbl = label("", "rowTitle")
                top.addWidget(name_lbl, 1)
                in_pills_host = QWidget()
                in_pills_host.setObjectName("Page")
                in_pills_lay = QHBoxLayout(in_pills_host)
                in_pills_lay.setContentsMargins(0, 0, 0, 0)
                in_pills_lay.setSpacing(3)
                in_pills_host.hide()
                top.addWidget(in_pills_host)
                in_btn = self._button("Input", None, role="pillSegment", tip="Switch monitor input")
                in_btn.setMinimumHeight(20)
                in_btn.setIconSize(QSize(10, 10))
                in_btn.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
                in_btn.hide()
                top.addWidget(in_btn)
                val_lbl = label("—", "value")
                val_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                val_lbl.setFixedWidth(34)
                top.addWidget(val_lbl)
                rl.addLayout(top)
                bottom = QHBoxLayout()
                bottom.setContentsMargins(0, 0, 0, 0)
                bottom.setSpacing(6)
                slider = ClickSlider(
                    Qt.Orientation.Horizontal,
                    icon_name="brightness",
                    dark=bool(self._dark),
                    accent=self._accent,
                    compact=True,
                )
                slider.setObjectName("AppMixerSlider")
                slider.setRange(0, 100)
                bottom.addWidget(slider, 1)
                scale_btn = self._button("100%", None, role="pillSegment", tip="Change display scaling")
                apply_tabular_figures(scale_btn)
                scale_btn.setFixedHeight(20)
                scale_btn.setIconSize(QSize(9, 9))
                scale_btn.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
                scale_btn.hide()
                bottom.addWidget(scale_btn)
                hz_btn = self._button("60 Hz", None, role="pillSegment", tip="Change display refresh rate")
                apply_tabular_figures(hz_btn)
                hz_btn.setFixedHeight(20)
                hz_btn.setIconSize(QSize(9, 9))
                hz_btn.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
                hz_btn.hide()
                bottom.addWidget(hz_btn)
                rl.addLayout(bottom)
                slider.valueChanged.connect(
                    lambda val, s=slider, v_lbl=val_lbl: self._on_monitor_slider(s, v_lbl, val)
                )
                in_btn.clicked.connect(
                    lambda checked=False, b=in_btn: self._on_monitor_row_input(b)
                )
                scale_btn.clicked.connect(
                    lambda checked=False, b=scale_btn: self._on_monitor_row_scale(b)
                )
                hz_btn.clicked.connect(
                    lambda checked=False, b=hz_btn: self._on_monitor_row_refresh(b)
                )
                self.monitors_layout.addWidget(row_w)
                self._monitor_rows.append(((icon_lbl, name_lbl), slider, val_lbl, in_btn, (in_pills_host, in_pills_lay), scale_btn, hz_btn))

        t = tokens(bool(self._dark), self._accent, high_contrast=self._high_contrast)
        chevron = vector_icon("chevron_down", t["muted"], 10)
        chevron_sm = vector_icon("chevron_down", t["muted"], 9)
        for ((icon_lbl, name_lbl), slider, val_lbl, in_btn, (in_pills_host, in_pills_lay), scale_btn, hz_btn), mon in zip(self._monitor_rows, clean_monitors):
            icon_name = "laptop" if getattr(mon, "method", "") == "wmi" else "display"
            icon_lbl.setPixmap(vector_icon(icon_name, t["muted"], 13).pixmap(13, 13))
            inputs = tuple(getattr(mon, "inputs", ()) or ())
            fm = name_lbl.fontMetrics()
            max_name_w = 135 if 2 <= len(inputs) <= 4 else (180 if len(inputs) > 4 else 240)
            name_lbl.setText(fm.elidedText(mon.name, Qt.TextElideMode.ElideRight, max_name_w))
            name_lbl.setToolTip(mon.name)
            slider.setProperty("monitorId", mon.id)
            in_btn.setProperty("monitorId", mon.id)
            scale_btn.setProperty("monitorId", mon.id)
            hz_btn.setProperty("monitorId", mon.id)
            if 2 <= len(inputs) <= 4:
                in_btn.hide()
                _clear_layout(in_pills_lay)
                cur_code = getattr(mon, "current_input", None)
                for inp in inputs:
                    p_btn = self._button(
                        inp.short_name,
                        lambda checked=False, mid=mon.id, code=inp.code, iname=inp.name: self._switch_monitor_input(mid, code, iname),
                        checkable=True,
                        role="pillSegment",
                        tip=f"Switch {mon.name} to {inp.name}",
                    )
                    p_btn.setMinimumHeight(19)
                    p_btn.setChecked(cur_code == inp.code)
                    in_pills_lay.addWidget(p_btn)
                in_pills_host.show()
            elif len(inputs) > 4:
                in_pills_host.hide()
                cur_inp = next((i for i in inputs if i.code == getattr(mon, "current_input", None)), None)
                in_btn.setText(cur_inp.short_name if cur_inp is not None else "Input")
                in_btn.setIcon(chevron)
                in_btn.show()
            else:
                in_pills_host.hide()
                in_btn.hide()
            scales = tuple(getattr(mon, "supported_scales", ()) or ())
            if len(scales) >= 2:
                cur_scale = getattr(mon, "scale_percent", None)
                rec_scale = getattr(mon, "recommended_scale", None)
                scale_btn.setText(f"{cur_scale}%" if cur_scale is not None else "Scale")
                scale_btn.setIcon(chevron_sm)
                if cur_scale is not None and rec_scale == cur_scale:
                    scale_btn.setToolTip(f"{mon.name} scale: {cur_scale}% (Recommended)")
                elif cur_scale is not None:
                    scale_btn.setToolTip(f"{mon.name} scale: {cur_scale}%")
                else:
                    scale_btn.setToolTip(f"Change {mon.name} display scale")
                scale_btn.show()
            else:
                scale_btn.hide()
            rates = tuple(getattr(mon, "supported_refresh_rates", ()) or ())
            if len(rates) >= 2:
                cur_hz = getattr(mon, "refresh_hz", None)
                hz_btn.setText(f"{cur_hz} Hz" if cur_hz is not None else "Hz")
                hz_btn.setIcon(chevron_sm)
                hz_btn.setToolTip(
                    f"{mon.name} refresh rate: {cur_hz} Hz" if cur_hz is not None else f"Change {mon.name} refresh rate"
                )
                hz_btn.show()
            else:
                hz_btn.hide()
            bright_ok = bool(getattr(mon, "brightness_supported", True))
            slider.setEnabled(bright_ok)
            if not bright_ok:
                val_lbl.setText("—")
            else:
                key = f"mon-bright-{mon.id}"
                busy = key in self._jobs or self._is_throttled(key)
                if not slider.isSliderDown() and not busy:
                    slider.blockSignals(True)
                    slider.setValue(mon.brightness)
                    slider.blockSignals(False)
                    val_lbl.setText(f"{mon.brightness}%")

    def _on_monitor_row_scale(self, btn: QPushButton):
        mon_id = btn.property("monitorId") or ""
        mon = next((m for m in self._monitors if m.id == mon_id), None)
        if mon is not None:
            self._display_scale_menu_for_monitor(mon, btn)

    def _on_monitor_row_refresh(self, btn: QPushButton):
        mon_id = btn.property("monitorId") or ""
        mon = next((m for m in self._monitors if m.id == mon_id), None)
        if mon is None:
            return
        rates = tuple(getattr(mon, "supported_refresh_rates", ()) or ())
        if len(rates) < 2:
            return
        cur_hz = getattr(mon, "refresh_hz", None)
        menu = self._styled_menu()
        for hz in rates:
            act = menu.addAction(f"{hz} Hz")
            act.setCheckable(True)
            act.setChecked(cur_hz == hz)
            act.triggered.connect(
                lambda checked=False, mid=mon.id, r=hz, mname=mon.name: self._switch_monitor_refresh_rate(mid, r, mname)
            )
        menu.exec(btn.mapToGlobal(QPoint(0, btn.height() + 2)))

    def _switch_monitor_refresh_rate(self, monitor_id: str | None, hz: int, monitor_name: str = ""):
        def work():
            if not self.display_mgr.set_monitor_refresh_rate(monitor_id, hz):
                raise OSError(getattr(self.display_mgr, "last_error", "") or f"Could not set refresh rate to {hz} Hz")
            return True

        def done(result, failed):
            if not failed and result:
                for mon in self._monitors:
                    if not monitor_id or mon.id == monitor_id:
                        mon.refresh_hz = hz
                        break
                if hasattr(self, "controls_stack") and self.controls_stack.currentIndex() == 2:
                    self._sync_monitors(self._monitors)
                multi = len([m for m in self._monitors if len(getattr(m, "supported_refresh_rates", ())) >= 2]) >= 2
                msg = f"{monitor_name} set to {hz} Hz" if (multi and monitor_name) else f"Refresh rate set to {hz} Hz"
                self._toast(msg, kind="success")
            self._poll()

        self._run("display-refresh", work, done=done)

    def _on_monitor_row_input(self, btn: QPushButton):
        mon_id = btn.property("monitorId") or ""
        mon = next((m for m in self._monitors if m.id == mon_id), None)
        if mon is not None:
            self._display_input_menu_for_monitor(mon, btn)

    def _on_monitor_slider(self, slider: QSlider, val_lbl: QLabel, value: int):
        mon_id = slider.property("monitorId") or ""
        val = max(0, min(100, int(value)))
        val_lbl.setText(f"{val}%")
        if not mon_id or not hasattr(self.display_mgr, "set_monitor_brightness"):
            return
        self._throttle(
            f"mon-bright-{mon_id}",
            lambda m=mon_id, v=val: self._run(
                f"mon-bright-{m}",
                lambda: self.display_mgr.set_monitor_brightness(m, v),
                coalesce=True,
                done=lambda r, f: self._poll(),
            ),
            interval_ms=75,
        )

    def _brightness(self, value):
        self._throttle("brightness", lambda: self._run("brightness", lambda: self.display_mgr.set_brightness(value), coalesce=True), interval_ms=75)

    def _prefer_network(self, kind):
        prev_pref = self._network_pref
        self._network_pref = kind
        for btn in self.network_buttons:
            btn.blockSignals(True)
            btn.setChecked(btn.property("networkKind") == kind)
            btn.blockSignals(False)
        self.net_segmented.sync_selection(animate=self.isVisible())

        def done(result, failed):
            if failed:
                self._network_pref = prev_pref
            else:
                self.config.network_preference = kind
                self._save_timer.start()
            self._poll_network()

        self._run(
            "network-preference",
            lambda: self.network_mgr.prefer(kind),
            controls=tuple(self.network_buttons),
            done=done,
        )

    def _stop_vendor(self, razer, msi):
        name = "Razer" if razer else "MSI"
        stop_fn = getattr(self.cleaner, "stop_vendor_with_services", None) or self.cleaner.kill_bloatware

        def done(result, failed):
            if not failed:
                self._toast(f"Stopped {name} lighting apps", kind="success")
            self._run("lighting", self.rgb_engine._check_hardware_and_conflicts, quiet=True)
            self._poll()

        self._run(
            "vendor",
            lambda: stop_fn(razer, msi),
            controls=(self.btn_stop_razer, self.btn_stop_msi),
            done=done,
        )

    def _sync_wallpaper_ui(self):
        if not hasattr(self, "wallpaper_buttons"):
            return
        try:
            active_slug = normalize_wallpaper_style(getattr(self.config, "wallpaper_preset", "aurora"))
        except ValueError:
            active_slug = "aurora"
        live_on = bool(getattr(self.config, "wallpaper_live", False))
        sync_on = bool(getattr(self.config, "wallpaper_sync_lighting", True))
        if hasattr(self, "btn_wallpaper_live"):
            self.btn_wallpaper_live.blockSignals(True)
            self.btn_wallpaper_live.setChecked(live_on)
            self.btn_wallpaper_live.blockSignals(False)
        if hasattr(self, "btn_wallpaper_sync"):
            self.btn_wallpaper_sync.blockSignals(True)
            self.btn_wallpaper_sync.setChecked(sync_on)
            self.btn_wallpaper_sync.blockSignals(False)
        for btn in self.wallpaper_buttons:
            is_active = btn.style_name == active_slug
            btn.blockSignals(True)
            btn.setChecked(is_active)
            btn.blockSignals(False)
            btn.set_live_indicator(live_on and is_active)

    def _wallpaper_lighting_time(self) -> float | None:
        return self.rgb_engine.elapsed if self.config.wallpaper_sync_lighting else None

    def _active_wallpaper_tint(self):
        prof = getattr(self.rgb_engine, "active_profile", None)
        if prof is not None and getattr(prof, "effect", "") == "static_gradient" and getattr(prof, "colors", None):
            return tuple(prof.colors[0])
        return None

    def _restore_live_wallpaper(self):
        if self._closing or self.preview or not getattr(self.config, "wallpaper_live", False):
            return
        if getattr(self.config, "wallpaper_sync_lighting", True):
            prof = getattr(self.rgb_engine, "active_profile", None)
            slug = effect_to_wallpaper_preset(getattr(prof, "effect", ""), fallback=getattr(self.config, "wallpaper_preset", "aurora"))
            tint = self._active_wallpaper_tint()
        else:
            slug = normalize_wallpaper_style(getattr(self.config, "wallpaper_preset", "aurora"))
            tint = None
        ok = self.live_wallpaper.start(
            slug,
            light_mode=not bool(self._dark),
            tint_rgb=tint,
            own_hwnds={int(self.winId())},
        )
        if not ok:
            self.config.wallpaper_live = False
        self._sync_wallpaper_ui()

    def _toggle_wallpaper_live(self, checked: bool):
        enabled = bool(checked)
        if enabled:
            if getattr(self.config, "wallpaper_sync_lighting", True):
                prof = getattr(self.rgb_engine, "active_profile", None)
                slug = effect_to_wallpaper_preset(getattr(prof, "effect", ""), fallback=getattr(self.config, "wallpaper_preset", "aurora"))
                tint = self._active_wallpaper_tint()
            else:
                try:
                    slug = normalize_wallpaper_style(getattr(self.config, "wallpaper_preset", "aurora"))
                except ValueError:
                    slug = "aurora"
                tint = None
            own_hwnds = {int(self.winId())} if (not self.preview and sys.platform == "win32") else set()
            ok = self.live_wallpaper.start(
                slug,
                light_mode=not bool(self._dark),
                tint_rgb=tint,
                own_hwnds=own_hwnds,
            )
            if not ok:
                self.config.wallpaper_live = False
                self._sync_wallpaper_ui()
                self._notice("Live wallpaper requires hardware OpenGL and desktop access.", True)
                return
            self.config.wallpaper_live = True
            self.config.wallpaper_preset = slug
            self._sync_wallpaper_ui()
            self._save_timer.start()
            self._toast("Live wallpaper enabled", kind="success")
        else:
            self.live_wallpaper.stop()
            self.config.wallpaper_live = False
            self._sync_wallpaper_ui()
            self._save_timer.start()
            self._toast("Live wallpaper paused", kind="info")

    def _toggle_wallpaper_sync(self, checked: bool):
        enabled = bool(checked)
        self.config.wallpaper_sync_lighting = enabled
        if enabled and getattr(self.config, "wallpaper_live", False):
            prof = getattr(self.rgb_engine, "active_profile", None)
            slug = effect_to_wallpaper_preset(getattr(prof, "effect", ""), fallback=getattr(self.config, "wallpaper_preset", "aurora"))
            self.config.wallpaper_preset = slug
            self.live_wallpaper.set_tint(self._active_wallpaper_tint())
            self.live_wallpaper.set_preset(slug, animate=True)
        elif not enabled and self.live_wallpaper.is_running:
            self.live_wallpaper.set_tint(None)
        self._sync_wallpaper_ui()
        self._save_timer.start()

    def _undo_wallpaper(self, prev_path: str):
        if not prev_path:
            return
        restore_fn = getattr(self.wallpaper_mgr, "restore_wallpaper", None) or self.wallpaper_mgr.set_wallpaper_file
        self._run(
            "wallpaper",
            lambda: restore_fn(prev_path),
            controls=tuple(getattr(self, "wallpaper_buttons", ())),
            done=lambda r, f: self._toast("Previous wallpaper restored", kind="info") if not f else None,
        )

    def _wallpaper(self, style):
        try:
            slug = normalize_wallpaper_style(style)
        except ValueError:
            self._notice("Unknown wallpaper style.", True)
            return
        label_name = WALLPAPER_PRESET_LABELS.get(slug, "Deskbar")
        self.config.wallpaper_preset = slug

        if getattr(self.config, "wallpaper_live", False):
            self.live_wallpaper.set_tint(None)
            self.live_wallpaper.set_preset(slug, animate=True)
            if getattr(self.config, "wallpaper_sync_lighting", True):
                match_idx = next((i for i, p in enumerate(PRESETS) if effect_to_wallpaper_preset(p.effect) == slug), None)
                if match_idx is not None and (self.lighting_section.isVisible() or getattr(self.rgb_engine, "has_lighting_hardware", False)):
                    cur_prof = getattr(self.rgb_engine, "active_profile", None)
                    if cur_prof is None or not matches_preset(cur_prof, PRESETS[match_idx]):
                        self._preset(match_idx, _from_wallpaper=True)
            self._sync_wallpaper_ui()
            self._save_timer.start()
            self._toast(f"{label_name} live wallpaper active", kind="success")
            return

        if getattr(self.config, "wallpaper_sync_lighting", True):
            match_idx = next((i for i, p in enumerate(PRESETS) if effect_to_wallpaper_preset(p.effect) == slug), None)
            if match_idx is not None and (self.lighting_section.isVisible() or getattr(self.rgb_engine, "has_lighting_hardware", False)):
                cur_prof = getattr(self.rgb_engine, "active_profile", None)
                if cur_prof is None or not matches_preset(cur_prof, PRESETS[match_idx]):
                    self._preset(match_idx, _from_wallpaper=True)

        self._sync_wallpaper_ui()
        self._save_timer.start()
        prev_wp = self.wallpaper_mgr.get_current_wallpaper() if hasattr(self.wallpaper_mgr, "get_current_wallpaper") else ""
        dark_now = bool(self._dark)
        gpu_img = self.live_wallpaper.render_static_4k(slug, light_mode=not dark_now)

        def generate():
            # A preset selection uses its own art direction on either renderer.
            return self.wallpaper_mgr.generate_and_apply_palette_wallpaper(
                [], slug, light_mode=not dark_now, pre_rendered_image=gpu_img,
            )

        def done(result, failed):
            if failed:
                return
            applied = str(result or "")
            undo = (lambda p=prev_wp: self._undo_wallpaper(p)) if (isinstance(prev_wp, str) and prev_wp and prev_wp != applied) else None
            self._toast(f"{label_name} wallpaper applied", kind="success", undo_cb=undo)

        self._run(
            "wallpaper",
            generate,
            controls=tuple(getattr(self, "wallpaper_buttons", ())),
            done=done,
        )

    def _custom_wallpaper(self):
        self._in_modal = True
        try:
            path, _ = QFileDialog.getOpenFileName(self, "Choose wallpaper", "", "Images (*.png *.jpg *.jpeg *.bmp *.webp)")
        finally:
            self._in_modal = False
        if path:
            if getattr(self.config, "wallpaper_live", False):
                self.live_wallpaper.stop()
                self.config.wallpaper_live = False
                self._sync_wallpaper_ui()
                self._save_timer.start()
            prev_wp = self.wallpaper_mgr.get_current_wallpaper() if hasattr(self.wallpaper_mgr, "get_current_wallpaper") else ""

            def done(result, failed):
                if failed:
                    return
                undo = (lambda p=prev_wp: self._undo_wallpaper(p)) if (isinstance(prev_wp, str) and prev_wp and prev_wp != path) else None
                self._toast("Custom wallpaper applied", kind="success", undo_cb=undo)

            self._run("wallpaper", lambda: self.wallpaper_mgr.set_wallpaper_file(path), done=done)

    def _confirm(self, title, message):
        self._in_modal = True
        try:
            return (
                QMessageBox.question(
                    self,
                    title,
                    message,
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                    QMessageBox.StandardButton.Cancel,
                )
                == QMessageBox.StandardButton.Yes
            )
        finally:
            self._in_modal = False

    def _open_logs_folder(self):
        log_dir = (
            pathlib.Path.home() / "Library" / "Logs" / "Deskbar"
            if sys.platform == "darwin"
            else pathlib.Path(os.environ.get("LOCALAPPDATA", str(pathlib.Path.home()))) / "Deskbar"
        )
        try:
            log_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(log_dir))):
            self._notice("Logs folder could not be opened", True)

    def _check_updates(self):
        pending = self._pending_update
        if pending and pending.installer_url and pending.checksums_url:
            self._version_reset_timer.stop()
            self.btn_version.setText("Downloading…")

            def install_done(exe_path, failed):
                if failed or not exe_path:
                    self.btn_version.setText("Install failed")
                    self.btn_version.setToolTip("Could not verify installer; click to open GitHub release")
                    self._pending_update = None
                    self._notice("Could not verify installer download; opening release page instead.", True)
                    if pending.release_url:
                        QDesktopServices.openUrl(QUrl(pending.release_url))
                    self._version_reset_timer.start()
                    return
                try:
                    if sys.platform == "darwin":
                        subprocess.Popen(["open", str(exe_path)])
                    else:
                        subprocess.Popen([str(exe_path), "/CLOSEAPPLICATIONS"])
                except OSError as exc:
                    self._notice(f"Could not launch installer: {exc}", True)
                    self._pending_update = None
                    self._version_reset_timer.start()
                    return
                self.shutdown()
                QApplication.quit()

            self._run(
                "update-download",
                lambda: download_and_verify_installer(pending),
                controls=(self.btn_version,),
                quiet=True,
                done=install_done,
            )
            return

        if self._pending_update_url:
            QDesktopServices.openUrl(QUrl(self._pending_update_url))
            return
        self._version_reset_timer.stop()
        self.btn_version.setText("Checking…")
        repo = getattr(self.config, "update_repo", "")

        def done(result, failed):
            if failed or result is None:
                self.btn_version.setText("Check failed")
                self._version_reset_timer.start()
                return
            if result.status == "update_available":
                self._pending_update = result
                self._pending_update_url = result.release_url
                self.btn_version.setProperty("updateAvailable", "true")
                self.btn_version.style().unpolish(self.btn_version)
                self.btn_version.style().polish(self.btn_version)
                if result.installer_url and result.checksums_url:
                    self.btn_version.setText(f"Install {result.latest_version} ↓")
                    self.btn_version.setToolTip(f"Download and install Deskbar {result.latest_version}")
                else:
                    self.btn_version.setText(f"Update {result.latest_version} ↗")
                    self.btn_version.setToolTip(f"Open release {result.latest_version} on GitHub")
            elif result.status == "up_to_date":
                self._pending_update = None
                self.btn_version.setProperty("updateAvailable", "false")
                self.btn_version.style().unpolish(self.btn_version)
                self.btn_version.style().polish(self.btn_version)
                self.btn_version.setText("Up to date")
                self.btn_version.setToolTip("You are running the latest version")
                self._version_reset_timer.start()
            elif result.status == "unconfigured":
                self._pending_update = None
                self.btn_version.setProperty("updateAvailable", "false")
                self.btn_version.style().unpolish(self.btn_version)
                self.btn_version.style().polish(self.btn_version)
                self.btn_version.setText(f"Deskbar {__version__} · Local")
                self.btn_version.setToolTip("Set DESKBAR_GITHUB_REPO to enable remote update checks")
                self._version_reset_timer.start()
            else:
                self._pending_update = None
                self.btn_version.setProperty("updateAvailable", "false")
                self.btn_version.style().unpolish(self.btn_version)
                self.btn_version.style().polish(self.btn_version)
                self.btn_version.setText("Check failed")
                self.btn_version.setToolTip(result.message or "Could not check for updates")
                self._version_reset_timer.start()

        self._run(
            "update-check",
            lambda: check_for_update(__version__, repo),
            controls=(self.btn_version,),
            quiet=True,
            done=done,
        )

    def _reset_version_button(self):
        if not self._pending_update_url and not self._pending_update and hasattr(self, "btn_version"):
            self.btn_version.setProperty("updateAvailable", "false")
            self.btn_version.style().unpolish(self.btn_version)
            self.btn_version.style().polish(self.btn_version)
            self.btn_version.setText(f"Deskbar {__version__}")
            self.btn_version.setToolTip("Click to check for updates")

    def _settings(self, page):
        if sys.platform == "darwin":
            url_map = {
                "bluetooth": "x-apple.systempreferences:com.apple.BluetoothSettings",
                "sound": "x-apple.systempreferences:com.apple.Sound-Settings.extension",
                "display": "x-apple.systempreferences:com.apple.Displays-Settings.extension",
            }
            target = url_map.get(page, "x-apple.systempreferences:")
            if not QDesktopServices.openUrl(QUrl(target)):
                self._notice("macOS System Settings could not be opened", True)
            return
        if not QDesktopServices.openUrl(QUrl(f"ms-settings:{page}")):
            self._notice("Windows Settings could not be opened", True)

    def _on_macos_color_scheme_changed(self, scheme):
        if self._closing:
            return
        if scheme == Qt.ColorScheme.Dark:
            dark = True
        elif scheme == Qt.ColorScheme.Light:
            dark = False
        else:
            return
        if dark != bool(self._dark):
            self._apply_theme(dark, self._accent)
            self._queue_backdrop()

    def _on_tray_activated(self, reason):
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            if sys.platform == "darwin" and not self.isVisible():
                self.position_near_tray()
            self.toggle_hud(animate=True)
        elif reason == QSystemTrayIcon.ActivationReason.Context:
            if sys.platform == "darwin" and getattr(self, "_tray_menu", None) is not None:
                self._tray_menu.popup(QCursor.pos())
        elif reason == QSystemTrayIcon.ActivationReason.MiddleClick:
            self._mute()

    def _setup_tray(self):
        self.tray = QSystemTrayIcon(create_tray_icon(template=(sys.platform == "darwin")), self)
        self.tray.setToolTip("Deskbar")
        menu = QMenu(self)

        def _open_from_tray(page=None):
            if sys.platform == "darwin" and not self.isVisible():
                self.position_near_tray()
            self._show_hud(page, animate=True)

        for title, callback in (
            ("Open Deskbar", lambda: _open_from_tray()),
            ("Performance", lambda: _open_from_tray(1)),
            ("Settings", lambda: _open_from_tray(2)),
            ("Pause / resume lighting", lambda: self._toggle_rgb(not self.rgb_engine.rgb_enabled)),
        ):
            action = QAction(title, self)
            action.triggered.connect(lambda checked=False, cb=callback: cb())
            menu.addAction(action)
        menu.addSeparator()
        action = QAction("Quit Deskbar", self)
        action.triggered.connect(self._quit_app)
        menu.addAction(action)
        self._tray_menu = menu
        # On macOS, omitting setContextMenu lets left-click toggle Deskbar like Control Center.
        if sys.platform != "darwin":
            self.tray.setContextMenu(menu)
        self.tray.activated.connect(self._on_tray_activated)
        if not self.preview:
            self.tray.show()

    def _show_hud(self, page=None, *, animate=True):
        self._suppress_auto_minimize = True
        try:
            if self._exit_anim is not None:
                self._exit_anim.stop()
                self._exit_anim = None
            was_hidden = not self.isVisible()
            if self._entrance_anim is not None:
                self._entrance_anim.stop()
                self._entrance_anim = None
            if was_hidden and not self.isMinimized():
                target_pos = QPoint(self._resting_pos or self.pos())
                self._resting_pos = target_pos
                if animate and not self.preview and animations_enabled():
                    start_opacity = self.windowOpacity() if self.windowOpacity() < 0.99 else 0.0
                    start_pos = QPoint(target_pos.x(), target_pos.y() + 6)
                    self.setWindowOpacity(start_opacity)
                    self.move(start_pos)
                    self.showNormal()
                    opacity_anim = QPropertyAnimation(self, b"windowOpacity", self)
                    opacity_anim.setDuration(140)
                    opacity_anim.setStartValue(start_opacity)
                    opacity_anim.setEndValue(1.0)
                    opacity_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
                    pos_anim = QPropertyAnimation(self, b"pos", self)
                    pos_anim.setDuration(150)
                    pos_anim.setStartValue(start_pos)
                    pos_anim.setEndValue(target_pos)
                    pos_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
                    group = QParallelAnimationGroup(self)
                    group.addAnimation(opacity_anim)
                    group.addAnimation(pos_anim)
                    self._entrance_anim = group
                    group.start()
                else:
                    self.setWindowOpacity(1.0)
                    self.move(target_pos)
                    self.showNormal()
                    if sys.platform == "darwin":
                        self.move(target_pos)
            else:
                self.setWindowOpacity(1.0)
                if self._resting_pos is not None:
                    self.move(self._resting_pos)
                self.showNormal()

            if page is not None:
                self._open_page(page)
            else:
                self.tab_bar.set_active_index(self.stack.currentIndex(), animate=False)
            self.raise_()
            self.activateWindow()
        finally:
            self._suppress_auto_minimize = False
        if not self.preview and self.rgb_engine.rgb_enabled:
            self.rgb_engine.nudge_sync()
        self._sync_timers()
        self._poll()
        self._poll_network()
        self._poll_performance()

    def _hide_to_tray(self, *, animate: bool = True):
        if self._closing or not self.isVisible():
            self.hide()
            return
        if self._entrance_anim is not None:
            self._entrance_anim.stop()
            self._entrance_anim = None
        if self._exit_anim is not None:
            self._exit_anim.stop()
            self._exit_anim = None
        if not animate or self.preview or not animations_enabled() or self.isMinimized():
            self.setWindowOpacity(1.0)
            self.hide()
            return
        rest_pos = QPoint(self._resting_pos or self.pos())
        self._resting_pos = rest_pos
        end_pos = QPoint(rest_pos.x(), rest_pos.y() + 6)
        opacity_anim = QPropertyAnimation(self, b"windowOpacity", self)
        opacity_anim.setDuration(120)
        opacity_anim.setStartValue(self.windowOpacity())
        opacity_anim.setEndValue(0.0)
        opacity_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        pos_anim = QPropertyAnimation(self, b"pos", self)
        pos_anim.setDuration(120)
        pos_anim.setStartValue(self.pos())
        pos_anim.setEndValue(end_pos)
        pos_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        group = QParallelAnimationGroup(self)
        group.addAnimation(opacity_anim)
        group.addAnimation(pos_anim)

        def finish():
            self._exit_anim = None
            if not self._closing:
                self.hide()
                self.move(rest_pos)
                self.setWindowOpacity(1.0)

        group.finished.connect(finish)
        self._exit_anim = group
        group.start()

    def toggle_hud(self, *, animate=True):
        if self.isVisible() and not self.isMinimized():
            self.showMinimized()
        elif (time.monotonic() - self._auto_hidden_at) < 0.30:
            return
        else:
            if not self.isVisible():
                self.position_near_tray()
            self._show_hud(animate=animate)

    def position_near_tray(self):
        tray_rect = self.tray.geometry() if hasattr(self, "tray") else QRectF().toRect()
        tray_center = tray_rect.center() if not tray_rect.isNull() else QPoint()
        cursor_pos = QCursor.pos()
        screen = (
            (QGuiApplication.screenAt(tray_center) if not tray_center.isNull() else None)
            or QGuiApplication.screenAt(cursor_pos)
            or QGuiApplication.primaryScreen()
        )
        if screen:
            geo = screen.geometry()
            area = screen.availableGeometry()
            target_h = (
                self.COMPACT_NO_LIGHTING_HEIGHT
                if (
                    not self.preview
                    and hasattr(self, "stack")
                    and self.stack.currentIndex() == 0
                    and self.rgb_engine.discovery_completed
                    and not self.rgb_engine.has_lighting_hardware
                )
                else self.COMPACT_SIZE[1]
            )
            w = min(self.COMPACT_SIZE[0], area.width() - 24)
            h = min(self.height() or target_h, area.height() - 24)
            self.setFixedSize(w, h)
            min_x = area.left() + 12
            max_x = max(min_x, area.right() - self.width() - 12)
            min_y = area.top() + 12
            max_y = max(min_y, area.bottom() - self.height() - 12)
            top_docked = (sys.platform == "darwin") or ((area.top() - geo.top()) > 24)
            left_docked = (area.left() - geo.left()) > 24
            if not tray_rect.isNull():
                x = max(min_x, min(max_x, tray_center.x() - self.width() // 2))
                y = min_y if (top_docked or tray_center.y() < geo.center().y()) else max_y
            else:
                x = min_x if left_docked else max_x
                y = min_y if top_docked else max_y
            self.move(x, y)
            self._resting_pos = QPoint(x, y)

    def _quit_app(self):
        active = [key for key in self._jobs if key not in ("status", "network-status", "startup-status", "perf-status", "mem-trim")]
        if active:
            self._show_hud()
            self._notice("Wait for the current device action to finish before quitting.", True)
            return
        self.shutdown()
        QApplication.quit()

    def shutdown(self):
        if self._closing:
            return
        self._closing = True
        if self._entrance_anim is not None:
            self._entrance_anim.stop()
        if self._exit_anim is not None:
            self._exit_anim.stop()
        for ov_name in ("_page_transition", "_controls_transition", "_theme_transition"):
            ov = getattr(self, ov_name, None)
            if ov is not None:
                ov.stop()
        for timer in (
            self._status_timer,
            self._anim_timer,
            self._network_timer,
            self._perf_timer,
            self._awake_timer,
            self._auto_minimize_timer,
            self._idle_trim_timer,
            self._version_reset_timer,
            self._save_timer,
            self._notice_timer,
            *( [self._toast_timer] if hasattr(self, "_toast_timer") else () ),
            *self._debounces.values(),
            *self._throttle_timers.values(),
        ):
            timer.stop()
        self._unregister_native_hooks()
        if hasattr(self, "live_wallpaper"):
            try:
                self.live_wallpaper.cleanup()
            except Exception:
                pass
        self.tray.hide()
        if hasattr(self.perf_mgr, "close"):
            try:
                self.perf_mgr.close()
            except Exception:
                pass
        if not self.preview:
            self.config.save()
            self.display_mgr.set_caffeine(False)
            self.rgb_engine.stop()
        self._pool.waitForDone(16000)

    def closeEvent(self, event):
        if self.preview or not QSystemTrayIcon.isSystemTrayAvailable():
            self._quit_app()
        else:
            self._hide_to_tray(animate=not self.preview)
        event.ignore()

    def mousePressEvent(self, event):
        if self.cmd_overlay.isVisible() and not self.cmd_overlay.geometry().contains(event.position().toPoint()):
            self._close_command_palette()
        if event.button() == Qt.MouseButton.LeftButton and event.position().y() <= self.window_bar.geometry().bottom():
            if self.windowHandle() and self.windowHandle().startSystemMove():
                event.accept()
                return
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._drag_offset is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self._drag_offset = None
        if self.isVisible() and not self.isMinimized():
            self._resting_pos = self.pos()
        super().mouseReleaseEvent(event)
