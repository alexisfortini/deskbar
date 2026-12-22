from __future__ import annotations

import json
import logging
import math
import os
import pathlib
import tempfile
import threading
import shutil
import uuid
from dataclasses import asdict, dataclass, field
from typing import List, Tuple

CONFIG_PATH = pathlib.Path.home() / ".deskbar.json"
LEGACY_CONFIG_PATH = pathlib.Path.home() / ".desktop_command_center.json"
_SAVE_LOCK = threading.RLock()
EFFECTS = (
    "spectrum_cycle",
    "spectrum_orbit",
    "spectrum_prism",
    "spectrum_eclipse",
    "spectrum_wave",
    "spectrum_ripple",
    "spectrum_aurora",
    "spectrum_starlight",
    "palette_wave",
    "spectrum_window",
    "dual_breathe",
    "static_gradient",
    "off",
)
ACCENT_CHOICES = ("blue", "indigo", "emerald", "mono")
NETWORK_PREF_CHOICES = ("Automatic", "Ethernet", "Wi-Fi")
WALLPAPER_PRESET_CHOICES = ("spectrum", "aurora", "eclipse", "orbit", "prism", "starlight")


def _number(value, default, low, high):
    try:
        result = float(value)
        return max(low, min(high, result)) if math.isfinite(result) else default
    except (TypeError, ValueError):
        return default


def _boolean(value, default):
    return value if isinstance(value, bool) else default


@dataclass
class RGBProfile:
    name: str
    effect: str  # One of EFFECTS
    colors: List[Tuple[int, int, int]]  # 2 to 4 RGB tuples
    speed: float = 0.14  # Smooth cycles per second (0.05 to 1.0)
    spread: float = 0.75  # Spatial multi-color density across each device
    brightness: int = 100  # 0 to 100
    direction: int = 0  # 0 = forward, 1 = reverse


DEFAULT_PROFILES: List[RGBProfile] = [
    RGBProfile(
        name="Spectrum Cycle",
        effect="spectrum_cycle",
        colors=[(0, 245, 255), (180, 0, 255), (255, 0, 128)],
        speed=0.12,
        spread=0.0,
        brightness=100,
    ),
    RGBProfile(
        name="Cyberpunk Wave",
        effect="palette_wave",
        colors=[(0, 245, 255), (255, 0, 127), (138, 43, 226), (0, 119, 255)],
        speed=0.20,
        spread=0.75,
        brightness=100,
    ),
    RGBProfile(
        name="Spectrum Wave",
        effect="spectrum_window",
        colors=[(0, 245, 255), (180, 0, 255), (255, 0, 128)],
        speed=0.18,
        spread=0.72,
        brightness=100,
    ),
    RGBProfile(
        name="Northern Aurora",
        effect="palette_wave",
        colors=[(0, 255, 180), (0, 187, 255), (80, 70, 255), (160, 0, 220)],
        speed=0.18,
        spread=0.72,
        brightness=100,
    ),
    RGBProfile(
        name="Solar Flare",
        effect="palette_wave",
        colors=[(255, 0, 70), (255, 95, 0), (255, 210, 0), (190, 0, 90)],
        speed=0.20,
        spread=0.75,
        brightness=100,
    ),
    RGBProfile(
        name="Synthwave Sunset",
        effect="palette_wave",
        colors=[(255, 20, 147), (123, 44, 191), (58, 12, 163), (0, 245, 255)],
        speed=0.19,
        spread=0.75,
        brightness=100,
    ),
    RGBProfile(
        name="Toxic Matrix",
        effect="palette_wave",
        colors=[(112, 255, 0), (0, 255, 160), (0, 130, 200)],
        speed=0.19,
        spread=0.72,
        brightness=100,
    ),
    RGBProfile(
        name="Stealth Blackout",
        effect="off",
        colors=[(0, 0, 0), (0, 0, 0)],
        speed=0.10,
        spread=0.50,
        brightness=0,
    ),
]


@dataclass
class AppConfig:
    active_profile_index: int = 0
    rgb_enabled: bool = True
    msi_hardware_mode: bool = False
    profiles: List[RGBProfile] = field(default_factory=lambda: [RGBProfile(**asdict(p)) for p in DEFAULT_PROFILES])
    fan_led_count: int = 60
    auto_suppress_msi_keeper: bool = False
    caffeine_enabled: bool = False
    sleep_timeout_minutes: int = 30
    window_pinned: bool = False
    hotkey: str = "Ctrl+Shift+Space"
    hotkey_enabled: bool = True
    accent_color: str = "blue"
    network_preference: str = "Automatic"
    update_repo: str = ""
    hidden_sync_tasks: List[str] = field(default_factory=list)
    onboarding_dismissed: bool = False
    wallpaper_live: bool = False
    wallpaper_preset: str = "aurora"
    wallpaper_sync_lighting: bool = True
    aquasuite_export: str = ""
    last_error: str = field(default="", init=False, repr=False)
    _preserve_invalid_file: bool = field(default=False, init=False, repr=False)

    def save(self) -> bool:
        """Atomically replace settings, retaining the last good file if writing fails."""
        with _SAVE_LOCK:
            return self._save()

    def _save(self) -> bool:
        temporary = None
        try:
            if self._preserve_invalid_file and CONFIG_PATH.exists():
                backup = CONFIG_PATH.with_name(CONFIG_PATH.stem + ".invalid-" + uuid.uuid4().hex[:8] + ".json")
                shutil.copy2(CONFIG_PATH, backup)
                self._preserve_invalid_file = False
            data = {
                "config_version": 6,
                "active_profile_index": self.active_profile_index,
                "rgb_enabled": self.rgb_enabled,
                "msi_hardware_mode": self.msi_hardware_mode,
                "fan_led_count": self.fan_led_count,
                "auto_suppress_msi_keeper": self.auto_suppress_msi_keeper,
                "caffeine_enabled": self.caffeine_enabled,
                "sleep_timeout_minutes": self.sleep_timeout_minutes,
                "window_pinned": self.window_pinned,
                "hotkey": self.hotkey,
                "hotkey_enabled": self.hotkey_enabled,
                "accent_color": self.accent_color,
                "network_preference": self.network_preference,
                "update_repo": self.update_repo,
                "hidden_sync_tasks": list(self.hidden_sync_tasks),
                "onboarding_dismissed": bool(self.onboarding_dismissed),
                "wallpaper_live": bool(self.wallpaper_live),
                "wallpaper_preset": self.wallpaper_preset,
                "wallpaper_sync_lighting": bool(self.wallpaper_sync_lighting),
                "aquasuite_export": str(self.aquasuite_export or "").strip()[:260],
                "profiles": [asdict(p) for p in self.profiles],
            }
            CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=CONFIG_PATH.parent, delete=False) as out:
                temporary = pathlib.Path(out.name)
                json.dump(data, out, indent=2, allow_nan=False)
                out.flush()
                os.fsync(out.fileno())
            os.replace(temporary, CONFIG_PATH)
            self.last_error = ""
            return True
        except (OSError, TypeError, ValueError) as exc:
            self.last_error = f"Could not save settings: {exc}"
            logging.getLogger(__name__).exception(self.last_error)
            return False
        finally:
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    logging.getLogger(__name__).warning("Could not remove temporary settings file")

    @classmethod
    def load(cls) -> "AppConfig":
        source = CONFIG_PATH if CONFIG_PATH.exists() else (LEGACY_CONFIG_PATH if LEGACY_CONFIG_PATH.exists() else None)
        if source is not None:
            try:
                raw = json.loads(source.read_text(encoding="utf-8"))
                if not isinstance(raw, dict):
                    raise ValueError("Settings must contain an object")
                profiles = []
                stored_profiles = raw.get("profiles", [])
                for p in (stored_profiles if isinstance(stored_profiles, list) else [])[:64]:
                    if not isinstance(p, dict):
                        continue
                    colors = []
                    stored_colors = p.get("colors", [])
                    for col in (stored_colors if isinstance(stored_colors, list) else [])[:4]:
                        if isinstance(col, (list, tuple)) and len(col) == 3:
                            colors.append(tuple(int(_number(c, 0, 0, 255)) for c in col))
                    if not colors:
                        colors = [(0, 245, 255), (255, 0, 127)]
                    if len(colors) == 1:
                        colors *= 2
                    profiles.append(
                        RGBProfile(
                            name=str(p.get("name", "Custom"))[:80] or "Custom",
                            effect=p.get("effect") if p.get("effect") in EFFECTS else "palette_wave",
                            colors=colors,  # type: ignore[arg-type]
                            speed=_number(p.get("speed"), 0.14, 0.05, 1.0),
                            spread=_number(p.get("spread"), 0.75, 0, 1),
                            brightness=int(_number(p.get("brightness"), 100, 0, 100)),
                            direction=int(_number(p.get("direction"), 0, 0, 1)),
                        )
                    )
                if not profiles:
                    profiles = [RGBProfile(**asdict(p)) for p in DEFAULT_PROFILES]
                idx = int(_number(raw.get("active_profile_index"), 0, 0, len(profiles) - 1))
                if idx < 0 or idx >= len(profiles):
                    idx = 0
                hidden_sync_tasks: List[str] = []
                seen_hidden: set[str] = set()
                stored_hidden = raw.get("hidden_sync_tasks", [])
                if isinstance(stored_hidden, list):
                    for item in stored_hidden[:64]:
                        if isinstance(item, str):
                            cleaned = item.strip()[:128]
                            if cleaned and cleaned.lower() not in seen_hidden:
                                seen_hidden.add(cleaned.lower())
                                hidden_sync_tasks.append(cleaned)
                raw_hotkey = raw.get("hotkey", "Ctrl+Shift+Space")
                hotkey = raw_hotkey.strip()[:40] if isinstance(raw_hotkey, str) and raw_hotkey.strip() else "Ctrl+Shift+Space"
                raw_accent = str(raw.get("accent_color", "blue")).strip().lower()
                accent_color = raw_accent if raw_accent in ACCENT_CHOICES else "blue"
                raw_net_pref = str(raw.get("network_preference", "Automatic")).strip()
                network_preference = raw_net_pref if raw_net_pref in NETWORK_PREF_CHOICES else "Automatic"
                raw_repo = str(raw.get("update_repo", "")).strip().strip("/")
                if "/" not in raw_repo or any(ch.isspace() for ch in raw_repo):
                    raw_repo = ""
                raw_wp_preset = str(raw.get("wallpaper_preset", "aurora")).strip().lower()
                if raw_wp_preset == "wave":
                    raw_wp_preset = "eclipse"
                elif raw_wp_preset == "ripple":
                    raw_wp_preset = "orbit"
                wallpaper_preset = raw_wp_preset if raw_wp_preset in WALLPAPER_PRESET_CHOICES else "aurora"
                raw_aquasuite = raw.get("aquasuite_export", "")
                aquasuite_export = raw_aquasuite.strip()[:260] if isinstance(raw_aquasuite, str) else ""
                return cls(
                    active_profile_index=idx,
                    rgb_enabled=_boolean(raw.get("rgb_enabled"), True),
                    msi_hardware_mode=_boolean(raw.get("msi_hardware_mode"), False),
                    profiles=profiles,
                    fan_led_count=int(_number(raw.get("fan_led_count"), 60, 1, 60)),
                    auto_suppress_msi_keeper=_boolean(raw.get("auto_suppress_msi_keeper"), False),
                    caffeine_enabled=_boolean(raw.get("caffeine_enabled"), False),
                    sleep_timeout_minutes=int(_number(raw.get("sleep_timeout_minutes"), 30, 0, 1440)),
                    window_pinned=_boolean(raw.get("window_pinned"), False),
                    hotkey=hotkey,
                    hotkey_enabled=_boolean(raw.get("hotkey_enabled"), True),
                    accent_color=accent_color,
                    network_preference=network_preference,
                    update_repo=raw_repo[:120],
                    hidden_sync_tasks=hidden_sync_tasks,
                    onboarding_dismissed=_boolean(raw.get("onboarding_dismissed"), True),
                    wallpaper_live=_boolean(raw.get("wallpaper_live"), False),
                    wallpaper_preset=wallpaper_preset,
                    wallpaper_sync_lighting=_boolean(raw.get("wallpaper_sync_lighting"), True),
                    aquasuite_export=aquasuite_export,
                )
            except (OSError, ValueError, TypeError) as exc:
                cfg = cls()
                cfg.last_error = f"Settings could not be loaded; defaults are active: {exc}"
                cfg._preserve_invalid_file = True
                logging.getLogger(__name__).warning(cfg.last_error)
                return cfg
        from .presets import PRESETS

        return cls(profiles=[RGBProfile(**asdict(p)) for p in PRESETS], active_profile_index=0)
