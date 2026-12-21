from __future__ import annotations

import colorsys
from contextlib import nullcontext
import ctypes
import logging
import math
import sys
import threading
import time
from typing import List, Optional, Tuple

try:
    import hid
except Exception:
    hid = None  # type: ignore[assignment]
import psutil

from .config import AppConfig, RGBProfile
from .lamparray import LampArray
from .openrgb import OpenRGBClient
from .presets import PRESETS
from .razer import RazerKeyboard, RazerMouse, RazerTimeoutError

RGBTuple = Tuple[int, int, int]
_ZERO_727 = bytes(727)

# Physical front-to-back normalized Y position of the 13 LEDs on Razer Basilisk V3 Pro 35K
MOUSE_13_SPATIAL_POS: List[float] = [
    0.82,  # 0: Palm Logo
    0.04,  # 1: Scroll Wheel
    0.15,  # 2: Left strip 1 (front)
    0.32,  # 3: Left strip 2
    0.50,  # 4: Left strip 3 (mid)
    0.68,  # 5: Left strip 4
    0.85,  # 6: Left strip 5 (rear)
    1.00,  # 7: Bottom rear center
    0.85,  # 8: Right strip 5 (rear)
    0.68,  # 9: Right strip 4
    0.50,  # 10: Right strip 3 (mid)
    0.32,  # 11: Right strip 2
    0.15,  # 12: Right strip 1 (front)
]

# Closed 12-LED perimeter ring phase [0..1) around the mouse (None for center Palm Logo)
MOUSE_13_PERIMETER_POS: List[Optional[float]] = [
    None,        # 0: Palm Logo (center)
    0.0 / 12.0,  # 1: Scroll Wheel (top)
    1.0 / 12.0,  # 2: Left strip 1
    2.0 / 12.0,  # 3: Left strip 2
    3.0 / 12.0,  # 4: Left strip 3
    4.0 / 12.0,  # 5: Left strip 4
    5.0 / 12.0,  # 6: Left strip 5
    6.0 / 12.0,  # 7: Bottom rear center
    7.0 / 12.0,  # 8: Right strip 5
    8.0 / 12.0,  # 9: Right strip 4
    9.0 / 12.0,  # 10: Right strip 3
    10.0 / 12.0, # 11: Right strip 2
    11.0 / 12.0, # 12: Right strip 1
]

# 2D (x, y) normalized coordinates across the 13 mouse LEDs
MOUSE_13_XY: List[Tuple[float, float]] = [
    (0.50, 0.78),
    (0.50, 0.04),
    (0.05, 0.15),
    (0.02, 0.32),
    (0.00, 0.50),
    (0.02, 0.68),
    (0.08, 0.85),
    (0.50, 1.00),
    (0.92, 0.85),
    (0.98, 0.68),
    (1.00, 0.50),
    (0.98, 0.32),
    (0.95, 0.15),
]

# Normalized outward radial distance from Palm Logo (0.00) to Scroll Wheel (1.00)
MOUSE_13_RADIAL: List[float] = [
    0.00, 1.00, 0.90, 0.78, 0.62, 0.48, 0.36, 0.28, 0.36, 0.48, 0.62, 0.78, 0.90,
]


def clamp_byte(v: float) -> int:
    return max(0, min(255, int(round(v))))


def _hsv_rgb(hue: float, sat: float, val: float) -> RGBTuple:
    r, g, b = colorsys.hsv_to_rgb(hue % 1.0, max(0.0, min(1.0, sat)), max(0.0, min(1.0, val)))
    return (clamp_byte(r * 255.0), clamp_byte(g * 255.0), clamp_byte(b * 255.0))


# Color drift is slower than the spatial motion of each lighting effect.
_HUE_FACTORS = {
    "spectrum_cycle": 0.22,
    "spectrum_aurora": 0.65,
    "spectrum_eclipse": 0.50,
    "spectrum_wave": 0.60,
    "spectrum_ripple": 0.62,
    "spectrum_prism": 0.52,
    "spectrum_starlight": 0.25,
}
_STOCK_SPEEDS = {preset.effect: preset.speed for preset in PRESETS}
_STOCK_SPEEDS["spectrum_wave"] = 0.08  # Retain the former preset's timing for existing profiles.

# Counterclockwise from the right edge, shared with the Eclipse wallpaper.
ECLIPSE_ROTATIONS_PER_SECOND = 1.0 / 16.0

_BALANCED_HUE_STOPS: Tuple[float, ...] = (
    0.000,  # Red
    0.055,  # Orange
    0.125,  # Gold / Yellow
    0.333,  # Green
    0.500,  # Cyan
    0.650,  # Blue
    0.775,  # Violet
    0.900,  # Magenta / Pink
    1.000,  # Red (wrap)
)


def _balanced_hue(phase: float) -> float:
    u = (phase % 1.0) * 8.0
    idx = min(7, int(u))
    frac = u - idx
    h0 = _BALANCED_HUE_STOPS[idx]
    h1 = _BALANCED_HUE_STOPS[idx + 1]
    return (h0 + (h1 - h0) * frac) % 1.0


def wallpaper_hue(effect: str, elapsed: float) -> float:
    """Return the stock preset's hue before any per-LED spatial offsets."""
    phase = elapsed * _STOCK_SPEEDS[effect] * _HUE_FACTORS[effect]
    if effect in ("spectrum_cycle", "spectrum_starlight"):
        return phase % 1.0
    return _balanced_hue(phase)


def _starlight_led(
    seed_idx: int,
    elapsed: float,
    speed: float,
    dir_sign: float,
    drift_hue: float,
    b_scale: float,
    floor: float = 0.05,
) -> RGBTuple:
    phi = (seed_idx * 0.61803398875) % 1.0
    rate = 0.68 + ((seed_idx * 0.38196601125) % 1.0) * 0.64
    hue_off = (seed_idx * 0.2718281828) % 1.0
    cycle = elapsed * speed * 3.2 * rate * dir_sign + phi
    bloom = (0.5 + 0.5 * math.sin(2.0 * math.pi * cycle)) ** 3.2
    val = b_scale * (floor + (1.0 - floor) * bloom)
    sat = 0.96 - 0.22 * (bloom * bloom)
    return _hsv_rgb(drift_hue + hue_off, sat, val)


def cosine_interp(c1: RGBTuple, c2: RGBTuple, t: float) -> RGBTuple:
    mu = (1.0 - math.cos(t * math.pi)) * 0.5
    return (
        clamp_byte(c1[0] * (1.0 - mu) + c2[0] * mu),
        clamp_byte(c1[1] * (1.0 - mu) + c2[1] * mu),
        clamp_byte(c1[2] * (1.0 - mu) + c2[2] * mu),
    )


def sample_palette(colors: List[RGBTuple], phase: float, brightness_scale: float = 1.0) -> RGBTuple:
    if not colors:
        return (0, 0, 0)
    if len(colors) == 1:
        c = colors[0]
        return (
            clamp_byte(c[0] * brightness_scale),
            clamp_byte(c[1] * brightness_scale),
            clamp_byte(c[2] * brightness_scale),
        )
    u = (phase % 1.0) * len(colors)
    idx1 = int(math.floor(u)) % len(colors)
    idx2 = (idx1 + 1) % len(colors)
    frac = u - math.floor(u)
    r, g, b = cosine_interp(colors[idx1], colors[idx2], frac)
    return (
        clamp_byte(r * brightness_scale),
        clamp_byte(g * brightness_scale),
        clamp_byte(b * brightness_scale),
    )


def smooth_ring_spatial(leds: List[RGBTuple], ring_size: int = 15) -> List[RGBTuple]:
    """Applies a subtle 3-tap circular anti-aliasing kernel to each fan ring so transitions between adjacent LEDs are silky."""
    if len(leds) < ring_size or ring_size < 3:
        return leds
    out: List[RGBTuple] = list(leds)
    num_rings = len(leds) // ring_size
    for ring in range(num_rings):
        base = ring * ring_size
        for i in range(ring_size):
            prev_c = leds[base + ((i - 1) % ring_size)]
            curr_c = leds[base + i]
            next_c = leds[base + ((i + 1) % ring_size)]
            out[base + i] = (
                clamp_byte(prev_c[0] * 0.20 + curr_c[0] * 0.60 + next_c[0] * 0.20),
                clamp_byte(prev_c[1] * 0.20 + curr_c[1] * 0.60 + next_c[1] * 0.20),
                clamp_byte(prev_c[2] * 0.20 + curr_c[2] * 0.60 + next_c[2] * 0.20),
            )
    return out


def _smooth_strip_spatial(leds: List[RGBTuple], strip_size: int = 30) -> List[RGBTuple]:
    """Non-wrapping 3-tap spatial filter per ARGB header so adjacent fan LEDs blend without end-seam jumps."""
    if len(leds) < 3 or strip_size < 3:
        return leds
    out: List[RGBTuple] = list(leds)
    for base in range(0, len(leds), strip_size):
        chunk_len = min(strip_size, len(leds) - base)
        for i in range(chunk_len):
            prev_c = leds[base + max(0, i - 1)]
            curr_c = leds[base + i]
            next_c = leds[base + min(chunk_len - 1, i + 1)]
            out[base + i] = (
                clamp_byte(prev_c[0] * 0.18 + curr_c[0] * 0.64 + next_c[0] * 0.18),
                clamp_byte(prev_c[1] * 0.18 + curr_c[1] * 0.64 + next_c[1] * 0.18),
                clamp_byte(prev_c[2] * 0.18 + curr_c[2] * 0.64 + next_c[2] * 0.18),
            )
    return out


def _starlight_fan_frame(
    n_fans: int,
    elapsed: float,
    speed: float,
    dir_sign: float,
    drift_hue: float,
    b_scale: float,
) -> List[RGBTuple]:
    """Silky multi-color constellation blooms across each ARGB header without strobing at fan refresh rates."""
    raw_fans: List[RGBTuple] = []
    for i in range(n_fans):
        header = i // 30
        pos = i % 30
        hue = (
            drift_hue
            + (pos / 10.0) * 0.85
            + header * 0.33
            + 0.08 * math.sin(2.0 * math.pi * (elapsed * speed * 0.9 * dir_sign + i * 0.23))
        ) % 1.0
        phi = (i * 0.61803398875) % 1.0
        rate = 0.75 + ((i * 0.38196601125) % 1.0) * 0.50
        cycle = elapsed * speed * 1.45 * rate * dir_sign + phi
        bloom = (0.5 + 0.5 * math.sin(2.0 * math.pi * cycle)) ** 1.5
        val = b_scale * (0.34 + 0.66 * bloom)
        sat = 0.94 - 0.18 * (bloom * bloom)
        raw_fans.append(_hsv_rgb(hue, sat, val))
    return _smooth_strip_spatial(raw_fans, 30)


def blend_temporal(prev: Optional[List[RGBTuple]], target: List[RGBTuple], alpha: float) -> List[RGBTuple]:
    """Exponential moving average across frames to eliminate any stepping or jitter."""
    if prev is None or len(prev) != len(target) or alpha >= 0.99:
        return list(target)
    inv = 1.0 - alpha
    return [
        (
            clamp_byte(p[0] * inv + t[0] * alpha),
            clamp_byte(p[1] * inv + t[1] * alpha),
            clamp_byte(p[2] * inv + t[2] * alpha),
        )
        for p, t in zip(prev, target)
    ]


class ChromaSDKBridge:
    """Bridge to RzChromaSDK64.dll when Razer Synapse 4 / AppEngine is actively running."""

    def __init__(self) -> None:
        self.dll: Optional[ctypes.WinDLL] = None
        self.initialized = False

    def ensure_init(self) -> bool:
        if sys.platform != "win32":
            return False
        if self.initialized and self.dll is not None:
            return True
        try:
            self.dll = ctypes.WinDLL(r"C:\Windows\System32\RzChromaSDK64.dll")
            res = self.dll.Init()
            if res == 0:
                self.initialized = True
                return True
        except Exception:
            self.dll = None
        return False

    def uninit(self) -> None:
        if self.initialized and self.dll is not None:
            try:
                self.dll.UnInit()
            except Exception:
                pass
        self.initialized = False

    def send_frames(self, kb_grid: List[List[RGBTuple]], mouse_leds: List[RGBTuple]) -> bool:
        if not self.ensure_init() or self.dll is None:
            return False
        try:
            # Keyboard Custom Effect: CHROMA_CUSTOM = 2 (6 rows x 22 cols of COLORREF 0x00BBGGRR)
            kb_buf = (ctypes.c_uint32 * (6 * 22))()
            n_rows = len(kb_grid)
            for r in range(6):
                src_row = kb_grid[min(r, n_rows - 1)]
                n_cols = len(src_row)
                for c in range(22):
                    idx = int(round((c / 21.0) * (n_cols - 1)))
                    red, green, blue = src_row[idx]
                    kb_buf[r * 22 + c] = red | (green << 8) | (blue << 16)
            res_kb = self.dll.CreateKeyboardEffect(2, ctypes.byref(kb_buf), None)

            # Mouse Custom Effect2: CHROMA_CUSTOM2 = 8 (9 rows x 7 cols of COLORREF)
            m_buf = (ctypes.c_uint32 * (9 * 7))()
            for r in range(9):
                t_pos = r / 8.0
                best_idx = min(range(len(MOUSE_13_SPATIAL_POS)), key=lambda k: abs(MOUSE_13_SPATIAL_POS[k] - t_pos))
                red, green, blue = mouse_leds[best_idx % len(mouse_leds)]
                col_ref = red | (green << 8) | (blue << 16)
                for c in range(7):
                    m_buf[r * 7 + c] = col_ref
            res_m = self.dll.CreateMouseEffect(8, ctypes.byref(m_buf), None)
            return res_kb == 0 and res_m == 0
        except Exception:
            return False


class RGBEngine:
    """
    Shared 30 Hz RGB frame clock with independent, bounded device writers.
    Hardware discovery runs separately from frame generation and is serialized
    with release so reconnects cannot reopen handles after shutdown.
    """

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self._running = False
        self._razer_thread: Optional[threading.Thread] = None
        self._msi_thread: Optional[threading.Thread] = None
        self._monitor_thread: Optional[threading.Thread] = None

        self._lock = threading.RLock()
        self._razer_io_lock = threading.RLock()
        self._msi_io_lock = threading.RLock()
        self._lifecycle_lock = threading.RLock()
        self._stop_event = threading.Event()
        self._wake_clock = threading.Event()
        self._monitor_wake = threading.Event()
        self._frame_dirty = True
        self._last_published_frame = None
        self._last_published_at = 0.0
        self._last_full_hid_scan = -60.0
        self._msi_buf51 = bytearray(727)
        self._frame_ready = threading.Condition()
        self._frame = None
        self._frame_sequence = 0
        self._frame_thread = None
        self.last_error = ""
        self._test_profile: Optional[RGBProfile] = None
        self.msi_frame_rate = 0.0
        self._msi_last_frame = 0.0
        self._msi_frame_interval = 0.0
        self._msi_frame_count = 0

        self._msi_dev: Optional[hid.device] = None
        self._msi_base_report50: Optional[bytearray] = None
        self._msi_adv_initialized: bool = False
        self._msi_hw_wave_applied: bool = False
        self._msi_active_areas: List[int] = [0x0400, 0x0401]
        self._openrgb = OpenRGBClient()
        self._last_openrgb_probe = -60.0

        self._kb_razer: Optional[hid.device] = None
        self._mouse_razer: Optional[hid.device] = None
        self._kb_lamp = None
        self._kb_native = None
        self._mouse_lamp = None
        self._mouse_native: Optional[RazerMouse] = None
        self._mouse_backoff_until = 0.0
        self._mouse_timeout_streak = 0
        self._mouse_needs_resync = False
        self._mouse_rate_limited = False
        self._fast_reconnect_until = 0.0
        self._seen_kb = False
        self._seen_mouse = False
        self._seen_msi = False
        self._chroma_sdk = ChromaSDKBridge()

        self.msi_connected = False
        self.kb_connected = False
        self.mouse_connected = False
        self.openrgb_connected = False

        self.kb_battery: Optional[int] = None
        self.mouse_battery: Optional[int] = None

        self.msi_conflict_running = False
        self.razer_conflict_running = False
        self.discovery_completed = False
        self._power_suspended = False
        self._session_locked = False

        # Live preview state for UI
        self.preview_fans: List[RGBTuple] = [(0, 245, 255)] * 60
        self.preview_kb_grid: List[List[RGBTuple]] = [[(0, 245, 255)] * 16 for _ in range(5)]
        self.preview_kb: List[RGBTuple] = [(0, 245, 255)] * 16
        self.preview_mouse: List[RGBTuple] = [(0, 245, 255)] * 13

        # Temporal smoothing state
        self._prev_fans: Optional[List[RGBTuple]] = None
        self._prev_kb_rows: Optional[List[List[RGBTuple]]] = None
        self._prev_mouse: Optional[List[RGBTuple]] = None

        self._t0 = time.perf_counter()

    @property
    def elapsed(self) -> float:
        """Seconds on the lighting clock, including resets on wake and unlock."""
        return time.perf_counter() - self._t0

    @property
    def rgb_enabled(self) -> bool:
        return self.config.rgb_enabled or self._test_profile is not None

    @property
    def has_lighting_hardware(self) -> bool:
        return bool(
            self.kb_connected
            or self.mouse_connected
            or self.msi_connected
            or self.openrgb_connected
            or self.msi_conflict_running
            or self.razer_conflict_running
        )

    @property
    def is_streaming_paused(self) -> bool:
        return bool(not self.rgb_enabled or self._power_suspended or self._session_locked)

    def _mark_dirty(self) -> None:
        with self._lock:
            self._frame_dirty = True
        self._wake_clock.set()

    def suspend_for_power(self) -> None:
        """Pause streaming and release handles cleanly before Windows sleeps."""
        with self._lifecycle_lock:
            self._power_suspended = True
            self._mouse_backoff_until = 0.0
            self.release_to_vendor_mode()

    def resume_from_power(self) -> None:
        """Re-discover hardware and resume synced lighting after Windows wakes."""
        with self._lifecycle_lock:
            self._power_suspended = False
            self._msi_adv_initialized = False
            self._msi_hw_wave_applied = False
            self._mouse_backoff_until = 0.0
            self._mouse_timeout_streak = 0
            self._mouse_needs_resync = True
            self._fast_reconnect_until = max(self._fast_reconnect_until, time.monotonic() + 20.0)
            self._t0 = time.perf_counter()
        self._mark_dirty()
        self._monitor_wake.set()
        if self.rgb_enabled and not self._session_locked and not self._stop_event.is_set():
            self._check_hardware_and_conflicts()

    def on_session_lock(self) -> None:
        """Hand keyboard lighting over smoothly while the session is locked."""
        with self._lifecycle_lock:
            self._session_locked = True
            self._mouse_backoff_until = 0.0
            self.release_to_vendor_mode()

    def on_session_unlock(self) -> None:
        """Take back synced lighting when the user unlocks their Windows session."""
        with self._lifecycle_lock:
            self._session_locked = False
            self._power_suspended = False
            self._msi_adv_initialized = False
            self._msi_hw_wave_applied = False
            self._mouse_backoff_until = 0.0
            self._mouse_timeout_streak = 0
            self._mouse_needs_resync = True
            self._fast_reconnect_until = max(self._fast_reconnect_until, time.monotonic() + 20.0)
            self._t0 = time.perf_counter()
        self._mark_dirty()
        self._monitor_wake.set()
        if self.rgb_enabled and not self._stop_event.is_set():
            self._check_hardware_and_conflicts()

    def nudge_sync(self) -> None:
        """Wake lighting loops and clear wireless backoff so idle/resumed mice resync fast."""
        if self._stop_event.is_set() or not self.rgb_enabled:
            return
        with self._lifecycle_lock:
            if self._power_suspended or self._session_locked:
                return
            self._mouse_backoff_until = 0.0
            self._mouse_timeout_streak = 0
            self._mouse_needs_resync = True
            self._fast_reconnect_until = max(self._fast_reconnect_until, time.monotonic() + 10.0)
        self._mark_dirty()
        self._monitor_wake.set()

    def check_color(self, color: RGBTuple) -> None:
        """Temporary solid output using this engine and preview, without saving."""
        if len(color) != 3 or any(type(v) is not int or not 0 <= v <= 255 for v in color):
            raise ValueError("Color must contain three byte values")
        with self._lifecycle_lock:
            with self._lock:
                self._test_profile = RGBProfile("Color check", "static_gradient", [color], brightness=100)
                self._msi_hw_wave_applied = False
            self._mark_dirty()
            self._check_hardware_and_conflicts()

    def end_color_check(self) -> None:
        with self._lifecycle_lock:
            with self._lock:
                self._test_profile = None
                self._msi_hw_wave_applied = False
                self._msi_adv_initialized = False
            self._mark_dirty()
            if not self.config.rgb_enabled:
                self.release_to_vendor_mode()

    def set_rgb_enabled(self, enabled: bool) -> None:
        with self._lifecycle_lock:
            with self._lock:
                self.config.rgb_enabled = enabled
                self.config.save()
            self._mark_dirty()
            if not enabled:
                self.release_to_vendor_mode()
            else:
                self._msi_adv_initialized = False
                self._msi_hw_wave_applied = False
                self._check_hardware_and_conflicts()

    def set_msi_hardware_mode(self, enabled: bool) -> None:
        with self._lock:
            self.config.msi_hardware_mode = enabled
            self.config.save()
            self._msi_adv_initialized = False
            self._msi_hw_wave_applied = False
        self._mark_dirty()

    def release_to_vendor_mode(self) -> None:
        """Hands lighting control back to Razer Synapse / hardware mode and MSI hardware wave."""
        with self._lifecycle_lock, self._razer_io_lock, self._msi_io_lock:
            try:
                self._chroma_sdk.uninit()
            except Exception:
                pass

            if self._kb_native is not None:
                try:
                    self._kb_native.release()
                except Exception:
                    pass
            if self._mouse_native is not None:
                try:
                    self._mouse_native.release()
                except Exception:
                    pass
            elif self._mouse_razer is not None:
                try:
                    # Class 0x0F, Cmd 0x02, Effect 0x03 = Spectrum / Default Hardware Mode
                    self._razer_send_pkt(self._mouse_razer, 0x1F, 0x0F, 0x02, 0x06, [0x00, 0x00, 0x03])
                except Exception:
                    pass

            if self._msi_dev is not None:
                try:
                    if self._msi_base_report50:
                        report = bytearray(self._msi_base_report50)
                        report[289] = 0
                        self._send_checked(self._msi_dev, bytes(report))
                except Exception:
                    pass

            self._msi_adv_initialized = False
            self._msi_hw_wave_applied = False
            self._close_devices()

    @property
    def active_profile(self) -> RGBProfile:
        with self._lock:
            idx = max(0, min(self.config.active_profile_index, len(self.config.profiles) - 1))
            return self.config.profiles[idx]

    def update_profile(self, **changes) -> None:
        with self._lock:
            for key, value in changes.items():
                if key not in {"colors", "effect", "speed", "spread", "brightness", "direction"}:
                    raise ValueError(f"Unknown profile field: {key}")
                setattr(self.active_profile, key, value)
            self._msi_hw_wave_applied = False
        self._mark_dirty()

    def set_active_profile(self, index: int) -> None:
        with self._lock:
            if 0 <= index < len(self.config.profiles):
                self.config.active_profile_index = index
                if not self.config.rgb_enabled:
                    self.config.rgb_enabled = True
                self._msi_hw_wave_applied = False
                self.config.save()
        self._mark_dirty()

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._stop_event.clear()
        self._mark_dirty()

        self._razer_thread = threading.Thread(target=self._razer_loop, name="RazerRGBThread", daemon=True)
        self._msi_thread = threading.Thread(target=self._msi_loop, name="MSIRGBThread", daemon=True)
        self._monitor_thread = threading.Thread(target=self._monitor_loop, name="RGBMonitorThread", daemon=True)
        self._frame_thread = threading.Thread(target=self._produce_frames, name="RGBFrameClock", daemon=True)

        self._frame_thread.start()
        self._razer_thread.start()
        self._msi_thread.start()
        self._monitor_thread.start()

    def stop(self) -> None:
        self._running = False
        self._stop_event.set()
        self._wake_clock.set()
        self._monitor_wake.set()
        with self._frame_ready:
            self._frame_ready.notify_all()
        for t in (self._frame_thread, self._razer_thread, self._msi_thread, self._monitor_thread):
            if t and t.is_alive():
                t.join(timeout=1.0)
        self.release_to_vendor_mode()

    def _close_devices(self) -> None:
        self._kb_native = None
        self._mouse_native = None
        for attr in ("_msi_dev", "_kb_lamp", "_mouse_lamp", "_kb_razer", "_mouse_razer"):
            dev = getattr(self, attr, None)
            if dev is not None:
                try:
                    dev.close()
                except Exception:
                    pass
                setattr(self, attr, None)
        with self._msi_io_lock:
            self._openrgb.close()
        self.msi_connected = self.kb_connected = self.mouse_connected = self.openrgb_connected = False
        self.msi_frame_rate = 0.0
        self._msi_last_frame = 0.0
        self._msi_frame_interval = 0.0
        self._msi_frame_count = 0
        self.kb_battery = self.mouse_battery = None

    def _check_hardware_and_conflicts(self) -> None:
        with self._lifecycle_lock:
            if self._stop_event.is_set():
                return
            self._discover_hardware()

    def _discover_hardware(self) -> None:
        try:
            self._discover_hardware_inner()
        finally:
            self.discovery_completed = True

    def _discover_hardware_inner(self) -> None:
        msi_proc = False
        razer_ui_proc = False
        razer_ui_proc = False
        try:
            for p in psutil.process_iter(["name"]):
                n = (p.info.get("name") or "").lower()
                if n == "ledkeeper2.exe":
                    msi_proc = True
                elif n in ("razerappengine.exe", "razeraxon.exe"):
                    razer_ui_proc = True
        except Exception:
            pass
        self.msi_conflict_running = msi_proc
        self.razer_conflict_running = razer_ui_proc

        if self.is_streaming_paused:
            return
        if hid is None:
            return

        # Open Razer BlackWidow V4 Mini HyperSpeed (0x1532:0x02B9, MI_03) first because
        # its firmware accepts LampArray writes without changing LEDs; native is verified.
        if self._kb_razer is None and self._kb_lamp is None:
            with self._razer_io_lock:
                for d in hid.enumerate(0x1532, 0x02B9):
                    try:
                        if d["interface_number"] == 3:
                            dev = hid.device()
                            dev.open_path(d["path"])
                            native = RazerKeyboard(dev)
                            self._kb_razer = dev
                            self._kb_native = native
                            self.kb_connected = True
                            self._seen_kb = True
                            self._mark_dirty()
                            if self.last_error.startswith("Keyboard "):
                                self.last_error = ""
                            break
                    except Exception as exc:
                        self.last_error = f"Keyboard connection failed: {exc}"
                        try:
                            dev.close()
                        except Exception:
                            pass

        # Open Razer Basilisk V3 Pro 35K (0x1532:0x00CD, MI_00) via acknowledged native HID
        # so wireless sleep/wake or battery reads never desync it from the keyboard.
        if self._mouse_razer is None and self._mouse_lamp is None:
            with self._razer_io_lock:
                for d in hid.enumerate(0x1532, 0x00CD):
                    try:
                        if d["interface_number"] == 0:
                            dev = hid.device()
                            dev.open_path(d["path"])
                            native = RazerMouse(dev, allow_asleep=True)
                            self._mouse_razer = dev
                            self._mouse_native = native
                            self.mouse_connected = True
                            self._seen_mouse = True
                            self._mouse_timeout_streak = 0
                            self._mouse_needs_resync = True
                            self._mouse_backoff_until = time.monotonic() + 0.6 if getattr(native, "asleep", False) else 0.0
                            self._mark_dirty()
                            if self.last_error.startswith("Mouse "):
                                self.last_error = ""
                            break
                    except Exception:
                        try:
                            dev.close()
                        except Exception:
                            pass

        # Discover standard USB HID LampArray keyboards and mice across any vendor.
        now_mono = time.monotonic()
        scan_lamparray = (not self.discovery_completed) or ((now_mono - self._last_full_hid_scan) >= 30.0)
        if scan_lamparray and ((self._kb_lamp is None and self._kb_native is None) or (self._mouse_lamp is None and self._mouse_native is None)):
            self._last_full_hid_scan = now_mono
            with self._razer_io_lock:
                for info in hid.enumerate(0, 0):
                    if info.get("usage_page") != 0x59 or info.get("usage") != 1:
                        continue
                    vid = info.get("vendor_id")
                    pid = info.get("product_id")
                    if (vid, pid) in {(0x1532, 0x02B9), (0x1532, 0x00CD)}:
                        continue
                    targets = []
                    if self._kb_lamp is None and self._kb_native is None:
                        targets.append((1, "_kb_lamp", "kb_connected"))
                    if self._mouse_lamp is None and self._mouse_native is None:
                        targets.append((2, "_mouse_lamp", "mouse_connected"))
                    if not targets:
                        break
                    for kind, attribute, status in targets:
                        device = hid.device()
                        try:
                            device.open_path(info["path"])
                            lamp = LampArray(device, kind)
                            setattr(self, attribute, lamp)
                            setattr(self, status, True)
                            if status == "kb_connected":
                                self._seen_kb = True
                            elif status == "mouse_connected":
                                self._seen_mouse = True
                                self._mouse_needs_resync = True
                            self._mark_dirty()
                            if self.last_error.startswith("LampArray"):
                                self.last_error = ""
                            break
                        except Exception:
                            try:
                                device.close()
                            except Exception:
                                pass

        # Open MSI Mystic Light USB HID motherboard controller (0x0DB0:0x0076)
        if self.msi_conflict_running and self._msi_dev is not None:
            with self._msi_io_lock:
                self._msi_dev.close()
                self._msi_dev = None
                self.msi_connected = False
        if self._msi_dev is None and not self.msi_conflict_running:
            with self._msi_io_lock:
                for d in hid.enumerate(0x0DB0, 0x0076):
                    try:
                        dev = hid.device()
                        dev.open_path(d["path"])
                        raw = dev.get_feature_report(0x50, 761)
                        if raw and len(raw) >= 290:
                            self._msi_base_report50 = bytearray(raw[:290])
                        self._msi_dev = dev
                        self.msi_connected = True
                        self._seen_msi = True
                        self._msi_adv_initialized = False
                        self._msi_hw_wave_applied = False
                        self._mark_dirty()
                        break
                    except Exception:
                        self.msi_connected = False
                        try:
                            dev.close()
                        except Exception:
                            pass

        # Connect to optional OpenRGB SDK server on localhost:6742 for broader hardware support.
        if not self._openrgb.connected:
            probe_due = (not self.discovery_completed) or ((now_mono - self._last_openrgb_probe) >= 30.0)
            if probe_due:
                self._last_openrgb_probe = now_mono
                client = OpenRGBClient()
                if client.connect(timeout=0.05):
                    with self._msi_io_lock:
                        self._openrgb.close()
                        self._openrgb = client
                        self.openrgb_connected = True
                        self._mark_dirty()
                else:
                    self.openrgb_connected = False

    def _poll_razer_batteries(self) -> None:
        if self.is_streaming_paused or self._stop_event.is_set():
            return
        # LampArray owns a separate HID endpoint. Its frames must not wait for
        # slow vendor battery reads, but raw lighting shares that endpoint.
        with self._lifecycle_lock, (self._razer_io_lock if self._kb_razer or self._mouse_razer else nullcontext()):
            if self.is_streaming_paused or self._stop_event.is_set():
                return
            for existing, native, product, interface, tx_ids, attr in [
                (self._kb_razer, self._kb_native, 0x02B9, 3, (0x1F, 0x01), "kb_battery"),
                (self._mouse_razer, self._mouse_native, 0x00CD, 0, (0x1F, 0x14), "mouse_battery"),
            ]:
                if attr == "mouse_battery" and self._mouse_native is not None and time.monotonic() < self._mouse_backoff_until:
                    continue
                device = existing
                try:
                    # Battery reports use the vendor endpoint even when lighting
                    # uses LampArray. Keep the extra handle short-lived.
                    if device is None:
                        if hid is None:
                            continue
                        info = next((item for item in hid.enumerate(0x1532, product)
                                     if item.get("interface_number") == interface), None)
                        if info is None:
                            continue
                        device = hid.device()
                        device.open_path(info["path"])
                    elif isinstance(native, (RazerKeyboard, RazerMouse)):
                        response = native.command(0x07, 0x80, 2, [])
                        if response and len(response) >= 11 and response[1] == 2:
                            setattr(self, attr, round(response[10] / 255 * 100))
                        continue
                    for tx_id in tx_ids:
                        self._razer_send_pkt(device, tx_id, 0x07, 0x80, 2, [])
                        time.sleep(.008)
                        response = device.get_feature_report(0, 91)
                        if response and len(response) >= 11 and response[1] == 2 and bytes(response[7:9]) == bytes((7, 128)):
                            setattr(self, attr, round(response[10] / 255 * 100))
                            break
                except RazerTimeoutError:
                    # Wireless nap/busy should not clear the last battery reading.
                    pass
                except Exception:
                    setattr(self, attr, None)
                finally:
                    if device is not None and device is not existing:
                        device.close()
                    if attr == "mouse_battery" and self._mouse_lamp is not None:
                        self._mouse_lamp.last_control = 0.0

    def compute_frame(
        self, elapsed: float, profile: RGBProfile
    ) -> Tuple[List[RGBTuple], List[List[RGBTuple]], List[RGBTuple]]:
        n_fans = max(1, self.config.fan_led_count)
        kb_rows, kb_cols = 5, 16
        n_mouse = 13

        if profile.effect == "off" or profile.brightness <= 0:
            off_f = [(0, 0, 0)] * n_fans
            off_k = [[(0, 0, 0)] * kb_cols for _ in range(kb_rows)]
            off_m = [(0, 0, 0)] * n_mouse
            return off_f, off_k, off_m

        b_scale = max(0.0, min(1.0, profile.brightness / 100.0))
        dir_sign = -1.0 if profile.direction == 1 else 1.0
        base_phase = elapsed * profile.speed * dir_sign
        device_span = 0.45 + max(0.10, min(1.0, profile.spread)) * 0.65
        palette = profile.colors if profile.colors else [(0, 245, 255), (255, 0, 127), (138, 43, 226)]

        fans: List[RGBTuple] = []
        kb_grid: List[List[RGBTuple]] = []
        mouse: List[RGBTuple] = []

        if profile.effect == "spectrum_cycle":
            # Basic slow rainbow spectrum cycle: one unified color at a time across all 3 devices
            hue = (base_phase * _HUE_FACTORS[profile.effect]) % 1.0
            r_f, g_f, b_f = colorsys.hsv_to_rgb(hue, 0.96, b_scale)
            col: RGBTuple = (clamp_byte(r_f * 255), clamp_byte(g_f * 255), clamp_byte(b_f * 255))
            fans = [col] * n_fans
            kb_grid = [[col] * kb_cols for _ in range(kb_rows)]
            mouse = [col] * n_mouse
            return fans, kb_grid, mouse

        if profile.effect == "spectrum_orbit":
            orbit_phase = elapsed * profile.speed * 1.9 * dir_sign
            hue_phase = elapsed * profile.speed * 0.56 * dir_sign
            for i in range(n_fans):
                ring_idx = i // 10
                ring_pos = (i % 10) / 10.0
                spin_sign = 1.0 if (ring_idx % 2 == 0) else -1.0
                phase_arg = ring_pos * spin_sign - orbit_phase - ring_idx * 0.20
                arc = (0.5 + 0.5 * math.cos(2.0 * math.pi * phase_arg)) ** 2.2
                val = b_scale * (0.07 + 0.93 * arc)
                sat = 0.96 - 0.16 * (arc * arc)
                hue = _balanced_hue(hue_phase + 0.04 * math.sin(2.0 * math.pi * phase_arg))
                fans.append(_hsv_rgb(hue, sat, val))

            for r in range(kb_rows):
                ny = r / float(kb_rows - 1)
                row_list = []
                for c in range(kb_cols):
                    nx = c / float(kb_cols - 1)
                    ang_pos = (math.atan2((ny - 0.5) * 1.15, (nx - 0.5) * 1.85) / (2.0 * math.pi)) % 1.0
                    phase_arg = ang_pos - orbit_phase
                    arc = (0.5 + 0.5 * math.cos(2.0 * math.pi * phase_arg)) ** 2.0
                    val = b_scale * (0.28 + 0.72 * arc)
                    sat = 0.96 - 0.16 * (arc * arc)
                    hue = _balanced_hue(hue_phase + 0.04 * math.sin(2.0 * math.pi * phase_arg))
                    row_list.append(_hsv_rgb(hue, sat, val))
                kb_grid.append(row_list)

            for i in range(n_mouse):
                p = MOUSE_13_PERIMETER_POS[i % len(MOUSE_13_PERIMETER_POS)]
                if p is None:
                    palm = 0.5 + 0.5 * math.cos(2.0 * math.pi * orbit_phase)
                    mouse.append(_hsv_rgb(_balanced_hue(hue_phase), 0.94, b_scale * (0.38 + 0.54 * palm)))
                else:
                    phase_arg = p - orbit_phase
                    arc = (0.5 + 0.5 * math.cos(2.0 * math.pi * phase_arg)) ** 2.2
                    val = b_scale * (0.10 + 0.90 * arc)
                    sat = 0.96 - 0.16 * (arc * arc)
                    hue = _balanced_hue(hue_phase + 0.04 * math.sin(2.0 * math.pi * phase_arg))
                    mouse.append(_hsv_rgb(hue, sat, val))
            return fans, kb_grid, mouse

        if profile.effect == "spectrum_prism":
            drift = elapsed * profile.speed * 1.15 * dir_sign
            hue_phase = base_phase * _HUE_FACTORS[profile.effect]
            for i in range(n_fans):
                header = i // 30
                u = (i % 30) / 14.0 + header * 0.30
                blend = 0.5 + 0.5 * math.sin(2.0 * math.pi * (u - drift * 0.55))
                hue = _balanced_hue(hue_phase + 0.24 * blend + 0.06 * math.cos(2.0 * math.pi * (u * 0.5 + drift * 0.35)))
                val = b_scale * (0.48 + 0.52 * (0.5 + 0.5 * math.cos(2.0 * math.pi * (u * 0.7 - drift * 0.45))))
                sat = 0.90 + 0.08 * blend
                fans.append(_hsv_rgb(hue, sat, val))
            fans = _smooth_strip_spatial(fans, 30)

            for r in range(kb_rows):
                ny = r / float(kb_rows - 1)
                row_list = []
                for c in range(kb_cols):
                    nx = c / float(kb_cols - 1)
                    pos = nx * 0.72 + ny * 0.35
                    blend = 0.5 + 0.5 * math.sin(2.0 * math.pi * (pos * 0.85 - drift * 0.45))
                    hue = _balanced_hue(hue_phase + 0.24 * blend)
                    val = b_scale * (0.55 + 0.45 * (0.5 + 0.5 * math.cos(2.0 * math.pi * (pos * 0.7 - drift * 0.35))))
                    sat = 0.90 + 0.08 * blend
                    row_list.append(_hsv_rgb(hue, sat, val))
                kb_grid.append(row_list)

            for i in range(n_mouse):
                mx, my = MOUSE_13_XY[i % len(MOUSE_13_XY)]
                pos = my * 0.70 + mx * 0.30
                blend = 0.5 + 0.5 * math.sin(2.0 * math.pi * (pos * 0.85 - drift * 0.45))
                hue = _balanced_hue(hue_phase + 0.24 * blend)
                val = b_scale * (0.44 + 0.56 * (0.5 + 0.5 * math.cos(2.0 * math.pi * (pos * 0.7 - drift * 0.35))))
                sat = 0.90 + 0.08 * blend
                mouse.append(_hsv_rgb(hue, sat, val))
            return fans, kb_grid, mouse

        if profile.effect == "spectrum_eclipse":
            rotation = base_phase * ECLIPSE_ROTATIONS_PER_SECOND / _STOCK_SPEEDS[profile.effect]
            hue = _balanced_hue(base_phase * _HUE_FACTORS[profile.effect])

            def crescent(turn: float, rim: float = 1.0) -> RGBTuple:
                angle = math.tau * (turn - rotation)
                light = rim * (0.5 + 0.5 * math.cos(angle)) ** 4
                # Separate neighboring hues on the two sides of the bright arc.
                tint = hue + 0.11 * rim * math.sin(angle)
                return _hsv_rgb(tint, 0.94 - 0.30 * light, b_scale * (0.32 + 0.68 * light))

            # Start each 10-LED fan at the top, with a small lag down the chain.
            fans = [crescent(0.25 + (i % 10) / 10 + (i // 10) * 0.012) for i in range(n_fans)]
            for row in range(kb_rows):
                y = 1.0 - 2.0 * row / (kb_rows - 1)
                keys = []
                for col in range(kb_cols):
                    x = 2.0 * col / (kb_cols - 1) - 1.0
                    # Follow the rectangular keyboard perimeter and dim its center.
                    rim = 1.0 - (1.0 - x * x) * (1.0 - y * y)
                    keys.append(crescent(math.atan2(y, x) / math.tau, rim))
                kb_grid.append(keys)
            mouse = [
                crescent(0.25 + pos) if pos is not None else crescent(0.0, 0.0)
                for pos in MOUSE_13_PERIMETER_POS
            ]
            return fans, kb_grid, mouse

        if profile.effect == "spectrum_wave":
            flow = elapsed * profile.speed * 2.0 * dir_sign
            hue_phase = base_phase * _HUE_FACTORS[profile.effect]
            for i in range(n_fans):
                header = i // 30
                pos_h = (i % 30) / 30.0
                phase = (i % 30) / 12.0 + header * 0.35 - flow * 0.85
                crest = 0.5 + 0.5 * math.cos(2.0 * math.pi * phase)
                val = b_scale * (0.42 + 0.58 * (crest ** 1.2))
                sat = 0.95 - 0.10 * (crest * crest)
                hue = _balanced_hue(hue_phase + 0.18 * math.sin(2.0 * math.pi * phase) + pos_h * 0.14)
                fans.append(_hsv_rgb(hue, sat, val))
            fans = _smooth_strip_spatial(fans, 30)

            for r in range(kb_rows):
                ny = r / float(kb_rows - 1)
                row_list = []
                for c in range(kb_cols):
                    nx = c / float(kb_cols - 1)
                    pos = nx * 0.85 + ny * 0.18
                    phase = pos - flow
                    crest = (0.5 + 0.5 * math.cos(2.0 * math.pi * phase)) ** 2.2
                    val = b_scale * (0.28 + 0.72 * crest)
                    sat = 0.95 - 0.12 * (crest * crest)
                    hue = _balanced_hue(hue_phase + 0.055 * math.sin(2.0 * math.pi * phase))
                    row_list.append(_hsv_rgb(hue, sat, val))
                kb_grid.append(row_list)

            for i in range(n_mouse):
                pos = MOUSE_13_SPATIAL_POS[i % len(MOUSE_13_SPATIAL_POS)]
                phase = 0.85 + pos * 0.45 - flow
                crest = (0.5 + 0.5 * math.cos(2.0 * math.pi * phase)) ** 2.2
                val = b_scale * (0.12 + 0.88 * crest)
                sat = 0.95 - 0.12 * (crest * crest)
                hue = _balanced_hue(hue_phase + 0.055 * math.sin(2.0 * math.pi * phase))
                mouse.append(_hsv_rgb(hue, sat, val))
            return fans, kb_grid, mouse

        if profile.effect == "spectrum_ripple":
            wave_t = elapsed * profile.speed * 2.2 * dir_sign
            fan_wave_t = elapsed * profile.speed * 1.55 * dir_sign
            hue_phase = base_phase * _HUE_FACTORS[profile.effect]
            for i in range(n_fans):
                header = i // 30
                ring_dist = 0.5 - 0.5 * math.cos(2.0 * math.pi * (i % 30) / 10.0)
                dist = 0.50 * ring_dist + ((i % 30) / 30.0) * 0.55 + header * 0.30
                phase = dist - fan_wave_t
                crest = 0.5 + 0.5 * math.cos(2.0 * math.pi * phase)
                val = b_scale * (0.42 + 0.58 * (crest ** 1.25))
                sat = 0.95 - 0.12 * (crest * crest)
                hue = _balanced_hue(hue_phase - dist * 0.24 + 0.08 * math.sin(2.0 * math.pi * phase))
                fans.append(_hsv_rgb(hue, sat, val))
            fans = _smooth_strip_spatial(fans, 30)

            for r in range(kb_rows):
                ny = r / float(kb_rows - 1)
                row_list = []
                for c in range(kb_cols):
                    nx = c / float(kb_cols - 1)
                    dist = math.hypot((nx - 0.5) * 1.9, (ny - 0.5) * 1.15) / 1.15
                    phase = dist * 1.25 - wave_t
                    crest = 0.5 + 0.5 * math.cos(2.0 * math.pi * phase)
                    val = b_scale * (0.34 + 0.66 * (crest ** 1.5))
                    sat = 0.95 - 0.14 * (crest * crest)
                    hue = _balanced_hue(hue_phase - dist * 0.20)
                    row_list.append(_hsv_rgb(hue, sat, val))
                kb_grid.append(row_list)

            for i in range(n_mouse):
                dist = MOUSE_13_RADIAL[i % len(MOUSE_13_RADIAL)]
                phase = dist * 1.05 - wave_t
                crest = 0.5 + 0.5 * math.cos(2.0 * math.pi * phase)
                val = b_scale * (0.26 + 0.74 * (crest ** 1.5))
                sat = 0.95 - 0.14 * (crest * crest)
                hue = _balanced_hue(hue_phase - dist * 0.20)
                mouse.append(_hsv_rgb(hue, sat, val))
            return fans, kb_grid, mouse

        if profile.effect == "spectrum_aurora":
            t1 = elapsed * profile.speed * 3.1 * dir_sign
            t2 = elapsed * profile.speed * 2.15 * dir_sign
            t1_f = elapsed * profile.speed * 2.0 * dir_sign
            t2_f = elapsed * profile.speed * 1.35 * dir_sign
            hue_phase = base_phase * _HUE_FACTORS[profile.effect]
            for i in range(n_fans):
                header = i // 30
                u = (i % 30) / 10.0
                w1 = math.sin(u * 2.0 * math.pi * 0.65 + 2.0 * math.pi * t1_f + header * 1.1)
                w2 = math.cos(u * 2.0 * math.pi * 1.15 - 2.0 * math.pi * t2_f + header * 1.7)
                curtain = 0.5 + 0.30 * w1 + 0.20 * w2
                val = b_scale * (0.40 + 0.60 * (curtain ** 1.25))
                hue = _balanced_hue(hue_phase + 0.14 * w1 + 0.08 * w2)
                sat = 0.90 + 0.08 * curtain
                fans.append(_hsv_rgb(hue, sat, val))
            fans = _smooth_strip_spatial(fans, 30)

            for r in range(kb_rows):
                ny = r / float(kb_rows - 1)
                row_list = []
                for c in range(kb_cols):
                    nx = c / float(kb_cols - 1)
                    w1 = math.sin(nx * 4.4 + 2.0 * math.pi * t1 + ny * 1.2)
                    w2 = math.cos(nx * 2.6 - ny * 3.1 - 2.0 * math.pi * t2)
                    curtain = 0.5 + 0.32 * w1 + 0.18 * w2
                    val = b_scale * (0.22 + 0.78 * (curtain ** 2.0))
                    hue = _balanced_hue(hue_phase + 0.06 * w1 + 0.04 * w2)
                    sat = 0.88 + 0.10 * curtain
                    row_list.append(_hsv_rgb(hue, sat, val))
                kb_grid.append(row_list)

            for i in range(n_mouse):
                mx, my = MOUSE_13_XY[i % len(MOUSE_13_XY)]
                w1 = math.sin(my * 3.6 + 2.0 * math.pi * t1 + mx * 1.5)
                w2 = math.cos(my * 2.4 - mx * 2.2 - 2.0 * math.pi * t2)
                curtain = 0.5 + 0.32 * w1 + 0.18 * w2
                val = b_scale * (0.09 + 0.91 * (curtain ** 2.2))
                hue = _balanced_hue(hue_phase + 0.06 * w1 + 0.04 * w2)
                sat = 0.88 + 0.10 * curtain
                mouse.append(_hsv_rgb(hue, sat, val))
            return fans, kb_grid, mouse

        if profile.effect == "spectrum_starlight":
            drift_hue = (base_phase * _HUE_FACTORS[profile.effect]) % 1.0
            fans = _starlight_fan_frame(n_fans, elapsed, profile.speed, dir_sign, drift_hue, b_scale)
            kb_grid = [
                [
                    _starlight_led(100 + r * kb_cols + c, elapsed, profile.speed, dir_sign, drift_hue, b_scale, floor=0.28)
                    for c in range(kb_cols)
                ]
                for r in range(kb_rows)
            ]
            mouse = [_starlight_led(200 + i, elapsed, profile.speed, dir_sign, drift_hue, b_scale, floor=0.10) for i in range(n_mouse)]
            return fans, kb_grid, mouse

        if profile.effect == "palette_wave":
            for i in range(n_fans):
                ring_pos = (i % 10) / 10.0
                fans.append(sample_palette(palette, base_phase + ring_pos * device_span, b_scale))

            for r in range(kb_rows):
                row_list: List[RGBTuple] = []
                for c in range(kb_cols):
                    pos = (c / float(kb_cols - 1)) + (r / float(kb_rows - 1)) * 0.14
                    row_list.append(sample_palette(palette, base_phase + pos * device_span, b_scale))
                kb_grid.append(row_list)

            for i in range(n_mouse):
                pos = MOUSE_13_SPATIAL_POS[i % len(MOUSE_13_SPATIAL_POS)]
                mouse.append(sample_palette(palette, base_phase + pos * device_span, b_scale))

        elif profile.effect == "spectrum_window":
            hue_window = 0.34 + max(0.10, min(1.0, profile.spread)) * 0.24
            drift_hue = (base_phase * 0.35) % 1.0

            for i in range(n_fans):
                ring_pos = (i % 10) / 10.0
                hue = (drift_hue + ring_pos * hue_window) % 1.0
                r, g, b = colorsys.hsv_to_rgb(hue, 0.95, b_scale)
                fans.append((clamp_byte(r * 255), clamp_byte(g * 255), clamp_byte(b * 255)))

            for r_idx in range(kb_rows):
                row_list = []
                for c_idx in range(kb_cols):
                    pos = (c_idx / float(kb_cols - 1)) + (r_idx / float(kb_rows - 1)) * 0.14
                    hue = (drift_hue + pos * hue_window) % 1.0
                    r, g, b = colorsys.hsv_to_rgb(hue, 0.95, b_scale)
                    row_list.append((clamp_byte(r * 255), clamp_byte(g * 255), clamp_byte(b * 255)))
                kb_grid.append(row_list)

            for i in range(n_mouse):
                pos = MOUSE_13_SPATIAL_POS[i % len(MOUSE_13_SPATIAL_POS)]
                hue = (drift_hue + pos * hue_window) % 1.0
                r, g, b = colorsys.hsv_to_rgb(hue, 0.95, b_scale)
                mouse.append((clamp_byte(r * 255), clamp_byte(g * 255), clamp_byte(b * 255)))

        elif profile.effect == "dual_breathe":
            pulse = 0.35 + 0.65 * (0.5 + 0.5 * math.sin(elapsed * profile.speed * math.pi * 2.0))
            eff_scale = b_scale * pulse
            for i in range(n_fans):
                ring_pos = (i % 10) / 10.0
                fans.append(sample_palette(palette, base_phase * 0.5 + ring_pos * device_span, eff_scale))
            for r_idx in range(kb_rows):
                row_list = []
                for c_idx in range(kb_cols):
                    pos = (c_idx / float(kb_cols - 1)) + (r_idx / float(kb_rows - 1)) * 0.14
                    row_list.append(sample_palette(palette, base_phase * 0.5 + pos * device_span, eff_scale))
                kb_grid.append(row_list)
            for i in range(n_mouse):
                pos = MOUSE_13_SPATIAL_POS[i % len(MOUSE_13_SPATIAL_POS)]
                mouse.append(sample_palette(palette, base_phase * 0.5 + pos * device_span, eff_scale))

        else:  # static_gradient
            for i in range(n_fans):
                ring_pos = (i % 10) / 10.0
                fans.append(sample_palette(palette, ring_pos * device_span, b_scale))
            for r_idx in range(kb_rows):
                row_list = []
                for c_idx in range(kb_cols):
                    pos = c_idx / float(kb_cols - 1)
                    row_list.append(sample_palette(palette, pos * device_span, b_scale))
                kb_grid.append(row_list)
            for i in range(n_mouse):
                pos = MOUSE_13_SPATIAL_POS[i % len(MOUSE_13_SPATIAL_POS)]
                mouse.append(sample_palette(palette, pos * device_span, b_scale))

        # Apply spatial ring smoothing to fans so adjacent LEDs blend smoothly
        fans = smooth_ring_spatial(fans, 10)
        return fans, kb_grid, mouse

    def _init_msi_adv_mode(self) -> None:
        """
        Executes MSI's Init_MB_Adv_v2 handshake to configure all motherboard and ARGB areas
        into Enum_LightingMode.Advanced (0x09) with 30-60 LEDs per port.
        """
        if self._msi_dev is None:
            return
        try:
            buf50 = bytearray(self._msi_base_report50) if self._msi_base_report50 else bytearray(290)
            buf50[0] = 0x50
            for area in range(18):
                base = 1 + area * 16
                buf50[base + 0] = 0x09  # Enum_LightingMode.Advanced
                sel_all = 0 if area < 4 else 1
                opt2 = (sel_all << 7) | (1 << 5) | (5 << 2) | 0
                buf50[base + 13] = 0x00
                buf50[base + 14] = opt2
                buf50[base + 15] = 30 if area < 4 else 0
            buf50[289] = 0x00
            self._send_checked(self._msi_dev, bytes(buf50))
            self._msi_active_areas = [0x0400, 0x0401]
            self._msi_adv_initialized = True
        except Exception as exc:
            self._msi_adv_initialized = False
            self.last_error = f"MSI initialization failed: {exc}"
            raise

    def _send_openrgb_frame(
        self,
        fans: List[RGBTuple],
        keyboard: List[List[RGBTuple]],
        mouse: List[RGBTuple],
    ) -> None:
        if not self._openrgb.connected or self.is_streaming_paused or self._stop_event.is_set():
            return
        with self._msi_io_lock:
            if not self._openrgb.connected or self.is_streaming_paused or self._stop_event.is_set():
                return
            ok = self._openrgb.send_frame(
                fans,
                keyboard,
                mouse,
                skip_kb=bool(self._kb_native or self._kb_lamp),
                skip_mouse=bool(self._mouse_native or self._mouse_lamp),
                skip_msi=bool(self._msi_dev or self.msi_conflict_running),
            )
            if not self._openrgb.connected:
                self.openrgb_connected = False
            elif ok and not self._msi_dev:
                with self._lock:
                    self.preview_fans = list(fans)

    def _send_msi_frame(self, fans: List[RGBTuple], profile: RGBProfile) -> None:
        if self._msi_dev is None:
            return
        with self._msi_io_lock:
            if self._msi_dev is None or self.is_streaming_paused or self._stop_event.is_set() or self.msi_conflict_running:
                return
            try:
                if self.config.msi_hardware_mode and self._test_profile is None:
                    if not self._msi_hw_wave_applied:
                        self._msi_hw_wave_applied = self._apply_msi_hardware_wave_internal(store=False)
                    return

                if not self._msi_adv_initialized:
                    self._init_msi_adv_mode()
                if not self._msi_adv_initialized:
                    return

                # Stream per-LED RGB array via Report 0x51 (non-resetting DMA buffer) to active ARGB headers
                # (0x0600 SelectAll, 0x0400 JARGB1, 0x0401 JARGB2)
                for port, area_code in enumerate(self._msi_active_areas):
                    strip_leds = fans[port * 30:(port + 1) * 30]
                    buf51 = self._msi_buf51
                    buf51[:] = _ZERO_727
                    buf51[0] = 0x51
                    buf51[1] = 0x09  # Enum_LightingMode.Advanced
                    buf51[2] = (area_code >> 8) & 0xFF
                    buf51[3] = area_code & 0xFF
                    cnt = len(strip_leds)
                    buf51[6] = cnt
                    for k, (r, g, b) in enumerate(strip_leds[:cnt]):
                        off = 7 + k * 3
                        buf51[off] = r
                        buf51[off + 1] = g
                        buf51[off + 2] = b
                    self._send_checked(self._msi_dev, bytes(buf51))
                now = time.perf_counter()
                if self._msi_last_frame:
                    interval = now - self._msi_last_frame
                    self._msi_frame_interval = (self._msi_frame_interval * .8 + interval * .2) if self._msi_frame_interval else interval
                    self._msi_frame_count += 1
                    if self._msi_frame_count >= 5:
                        self.msi_frame_rate = 1 / max(.001, self._msi_frame_interval)
                self._msi_last_frame = now
                with self._lock:
                    self.preview_fans = list(fans)
                if self.last_error.startswith("MSI "):
                    self.last_error = ""
            except Exception as exc:
                self.last_error = f"MSI connection lost: {exc}"
                try:
                    if self._msi_dev:
                        self._msi_dev.close()
                except Exception:
                    pass
                self._msi_dev = None
                self.msi_connected = False
                self._msi_adv_initialized = False

    def _apply_msi_hardware_wave_internal(self, store: bool = True) -> bool:
        if self._msi_dev is None:
            return False
        profile = self.active_profile
        buf50 = bytearray(self._msi_base_report50) if self._msi_base_report50 else bytearray(290)
        buf50[0] = 0x50
        pal = profile.colors if profile.colors else [(0, 245, 255), (255, 0, 127)]
        c1 = pal[0]
        c2 = pal[1 % len(pal)]
        c3 = pal[2 % len(pal)]
        c4 = pal[3 % len(pal)]

        opt1 = max(0, min(3, len(pal) - 1))
        bright_step = max(0, min(5, int(round(profile.brightness / 20.0))))
        speed_step = 0 if profile.speed < 0.16 else (1 if profile.speed < 0.35 else 2)
        color_sel = (
            0
            if profile.effect in (
                "spectrum_window",
                "spectrum_orbit",
                "spectrum_prism",
                "spectrum_eclipse",
                "spectrum_wave",
                "spectrum_ripple",
                "spectrum_aurora",
                "spectrum_starlight",
            )
            else 1
        )
        mode = 0x00 if profile.effect == "off" else 0x01  # Onboard wave mode

        for area in range(18):
            base = 1 + area * 16
            sel_all = 0 if area < 4 else 1
            opt2 = (sel_all << 7) | ((profile.direction & 1) << 6) | (color_sel << 5) | (bright_step << 2) | speed_step
            buf50[base + 0] = mode
            buf50[base + 1 : base + 4] = bytes(c1)
            buf50[base + 4 : base + 7] = bytes(c2)
            buf50[base + 7 : base + 10] = bytes(c3)
            buf50[base + 10 : base + 13] = bytes(c4)
            buf50[base + 13] = opt1
            buf50[base + 14] = opt2
            buf50[base + 15] = 0x1E if area < 4 else 0x00
        buf50[289] = 0x01 if store else 0x00
        self._send_checked(self._msi_dev, bytes(buf50))
        if store:
            self._msi_base_report50 = bytearray(buf50)
        self._msi_adv_initialized = False
        return True

    def apply_msi_hardware_wave(self) -> bool:
        with self._msi_io_lock:
            if self._msi_dev is None:
                return False
            try:
                return self._apply_msi_hardware_wave_internal(store=True)
            except Exception:
                return False

    @staticmethod
    def _send_checked(dev, report: bytes) -> None:
        if dev.send_feature_report(report) != len(report):
            raise OSError("Incomplete USB lighting report")

    @staticmethod
    def _razer_send_pkt(
        dev: hid.device, tx_id: int, cmd_class: int, cmd_id: int, data_size: int, args: List[int]
    ) -> None:
        pkt = bytearray(91)
        pkt[2] = tx_id
        pkt[6] = data_size
        pkt[7] = cmd_class
        pkt[8] = cmd_id
        for i, b in enumerate(args):
            pkt[9 + i] = b
        crc = 0
        for i in range(3, 89):
            crc ^= pkt[i]
        pkt[89] = crc
        RGBEngine._send_checked(dev, bytes(pkt))

    def _send_razer_frame(self, kb_grid: List[List[RGBTuple]], mouse_leds: List[RGBTuple]) -> None:
        # Only call ChromaSDKBridge when RazerAppEngine.exe is actively running so we don't waste 23ms
        # or collide on the USB bus with direct hardware packets.
        with self._razer_io_lock:
            if self.is_streaming_paused or self._stop_event.is_set():
                return
            if self.razer_conflict_running and self._kb_razer is None and self._mouse_razer is None and self._kb_lamp is None and self._mouse_lamp is None:
                if self._chroma_sdk.send_frames(kb_grid, mouse_leds):
                    with self._lock:
                        self.preview_kb_grid = kb_grid
                        self.preview_kb = kb_grid[2]
                        self.preview_mouse = list(mouse_leds)
                else:
                    self.last_error = "Razer software is active; its lighting bridge is unavailable. Close it to use direct sync."
                return
            for attribute, status in (("_kb_lamp", "kb_connected"), ("_mouse_lamp", "mouse_connected")):
                lamp = getattr(self, attribute)
                if lamp is None:
                    continue
                try:
                    if attribute == "_kb_lamp":
                        colors = [kb_grid[round(y * (len(kb_grid)-1))][round(x * (len(kb_grid[0])-1))] for x, y in lamp.positions]
                    else:
                        colors = [mouse_leds[min(range(len(MOUSE_13_SPATIAL_POS)), key=lambda i: abs(MOUSE_13_SPATIAL_POS[i]-y))] for x, y in lamp.positions]
                    lamp.send(colors)
                    with self._lock:
                        if attribute == "_kb_lamp":
                            self.preview_kb_grid = kb_grid
                            self.preview_kb = kb_grid[2]
                        else:
                            self.preview_mouse = list(mouse_leds)
                except Exception as exc:
                    self.last_error = f"LampArray connection lost: {exc}"
                    try:
                        lamp.close()
                    except Exception:
                        pass
                    setattr(self, attribute, None)
                    setattr(self, status, False)
            if self._kb_native is not None:
                try:
                    self._kb_native.send(kb_grid)
                    with self._lock:
                        self.preview_kb_grid = kb_grid
                        self.preview_kb = kb_grid[2]
                except Exception as exc:
                    self.last_error = f"Keyboard connection lost: {exc}"
                    try:
                        self._kb_razer.close()
                    except Exception:
                        pass
                    self._kb_razer = None
                    self._kb_native = None
                    self.kb_connected = False

            if self._mouse_native is not None:
                if time.monotonic() >= self._mouse_backoff_until:
                    try:
                        if self._mouse_needs_resync:
                            sent = self._mouse_native.send(mouse_leds, force=True)
                        else:
                            sent = self._mouse_native.send(mouse_leds)
                        self._mouse_backoff_until = 0.0
                        if sent is not False:
                            self._mouse_timeout_streak = 0
                            self._mouse_needs_resync = False
                            self._mouse_rate_limited = False
                            with self._lock:
                                self.preview_mouse = list(mouse_leds)
                        else:
                            self._mouse_rate_limited = True
                    except RazerTimeoutError:
                        # Wireless mouse is idle/asleep; back off briefly without dropping the handle.
                        self._mouse_timeout_streak += 1
                        self._mouse_needs_resync = True
                        delay = 0.6 if self._mouse_timeout_streak <= 2 else 1.2
                        self._mouse_backoff_until = time.monotonic() + delay
                    except Exception as exc:
                        self.last_error = f"Mouse connection lost: {exc}"
                        try:
                            self._mouse_razer.close()
                        except Exception:
                            pass
                        self._mouse_razer = None
                        self._mouse_native = None
                        self.mouse_connected = False
                        self._mouse_needs_resync = True
                        self._fast_reconnect_until = max(self._fast_reconnect_until, time.monotonic() + 20.0)
                        self._monitor_wake.set()
            elif self._mouse_razer is not None:
                try:
                    args = [0x00, 0x00, 0x00, 0x00, 0x0C]
                    for r, g, b in mouse_leds[:13]:
                        args.extend((r, g, b))
                    self._razer_send_pkt(self._mouse_razer, 0x1F, 0x0F, 0x03, 0x47, args)
                    self._razer_send_pkt(self._mouse_razer, 0x1F, 0x0F, 0x02, 0x06, [0x00, 0x00, 0x08])
                    with self._lock:
                        self.preview_mouse = list(mouse_leds)
                except Exception:
                    try:
                        self._mouse_razer.close()
                    except Exception:
                        pass
                    self._mouse_razer = None
                    self.mouse_connected = False

    def _produce_frames(self) -> None:
        """One adaptive 30 Hz clock with static/off wakeup and duplicate-frame skipping."""
        while not self._stop_event.is_set():
            if self.is_streaming_paused:
                self._stop_event.wait(0.2)
                continue
            self._wake_clock.clear()
            started = time.perf_counter()
            is_static = False
            profile = None
            try:
                with self._lock:
                    src = self._test_profile or self.active_profile
                    profile = RGBProfile(
                        src.name,
                        src.effect,
                        list(src.colors),
                        src.speed,
                        src.spread,
                        src.brightness,
                        src.direction,
                    )
                    dirty = self._frame_dirty
                fans, keyboard, mouse = self.compute_frame(started - self._t0, profile)
                is_static = profile.effect in ("static_gradient", "off") or profile.brightness <= 0
                keepalive = 4.0 if is_static else 2.0
                frame_key = (fans, keyboard, mouse)
                now_mono = time.monotonic()
                mouse_due = (
                    (self._mouse_needs_resync or self._mouse_rate_limited)
                    and self._mouse_native is not None
                    and now_mono >= self._mouse_backoff_until
                )
                if dirty or mouse_due or frame_key != self._last_published_frame or (now_mono - self._last_published_at) >= keepalive:
                    with self._frame_ready:
                        self._frame = (fans, keyboard, mouse, profile)
                        self._frame_sequence += 1
                        self._frame_ready.notify_all()
                    self._last_published_frame = frame_key
                    self._last_published_at = now_mono
                    with self._lock:
                        if dirty:
                            self._frame_dirty = False
            except Exception as exc:
                self.last_error = f"Lighting frame failed: {exc}"
                logging.getLogger(__name__).exception(self.last_error)

            if self._stop_event.is_set():
                return
            if is_static:
                static_wait = 0.25 if ((self._mouse_needs_resync or self._mouse_rate_limited) and self._mouse_native is not None) else 0.5
                self._wake_clock.wait(timeout=static_wait)
            else:
                interval = 0.05 if (profile is not None and profile.effect == "spectrum_cycle" and profile.speed <= 0.12) else (1.0 / 30.0)
                time.sleep(max(0.001, interval - (time.perf_counter() - started)))

    def _consume_frames(self, device: str) -> None:
        sequence = 0
        while not self._stop_event.is_set():
            with self._frame_ready:
                self._frame_ready.wait_for(
                    lambda: self._stop_event.is_set() or self._frame_sequence != sequence,
                    timeout=0.5,
                )
                if self._stop_event.is_set():
                    return
                if self._frame is None or self._frame_sequence == sequence:
                    continue
                sequence = self._frame_sequence
                fans, keyboard, mouse, profile = self._frame
            if self.is_streaming_paused:
                continue
            try:
                if device == "msi":
                    self._send_msi_frame(fans, profile)
                    self._send_openrgb_frame(fans, keyboard, mouse)
                else:
                    self._send_razer_frame(keyboard, mouse)
            except Exception as exc:
                self.last_error = f"{device.upper()} lighting unavailable: {exc}"
                logging.getLogger(__name__).exception(self.last_error)

    def _razer_loop(self) -> None:
        self._consume_frames("razer")

    def _msi_loop(self) -> None:
        self._consume_frames("msi")

    def _monitor_loop(self) -> None:
        last_battery = 0.0
        while not self._stop_event.is_set():
            self._monitor_wake.clear()
            try:
                self._check_hardware_and_conflicts()
                now = time.monotonic()
                if now - last_battery > 120:
                    self._poll_razer_batteries()
                    last_battery = now
            except Exception as exc:
                self.last_error = f"Device discovery failed: {exc}"
                logging.getLogger(__name__).exception(self.last_error)
            missing_known = (
                (self._seen_kb and not self.kb_connected)
                or (self._seen_mouse and not self.mouse_connected)
                or (self._seen_msi and not self.msi_connected)
            )
            fast_window = missing_known or (time.monotonic() < self._fast_reconnect_until)
            self._monitor_wake.wait(timeout=2.0 if fast_window else 15.0)
