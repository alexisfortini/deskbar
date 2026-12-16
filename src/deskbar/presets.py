"""Curated lighting choices. Existing user profiles remain in settings."""
from .config import RGBProfile

_FULL_SPECTRUM_PREVIEW = [(0, 240, 255), (150, 60, 255), (255, 60, 140)]

PRESETS = (
    RGBProfile("Spectrum", "spectrum_cycle", [(0, 240, 255), (150, 60, 255), (255, 60, 140)], .06, 0),
    RGBProfile("Aurora", "spectrum_aurora", list(_FULL_SPECTRUM_PREVIEW), .07, .80),
    RGBProfile("Wave", "spectrum_wave", list(_FULL_SPECTRUM_PREVIEW), .08, .85),
    RGBProfile("Ripple", "spectrum_ripple", list(_FULL_SPECTRUM_PREVIEW), .09, .75),
    RGBProfile("Prism", "spectrum_prism", list(_FULL_SPECTRUM_PREVIEW), .10, .75),
    RGBProfile("Starlight", "spectrum_starlight", list(_FULL_SPECTRUM_PREVIEW), .08, .85),
)

PRESET_DESCRIPTIONS: dict[str, str] = {
    "spectrum_cycle": "Unified color slowly gliding through the full rainbow",
    "spectrum_aurora": "Soft swaying curtains gliding gently through the full spectrum",
    "spectrum_wave": "Seamless wave drifting across all devices through the full spectrum",
    "spectrum_ripple": "Concentric ripples radiating outward as colors shift across the cycle",
    "spectrum_prism": "Silky liquid multi-tone gradients melting slowly across all colors",
    "spectrum_starlight": "Individual rainbow LEDs gently blooming and dimming like fireflies",
}


def matches_preset(profile: RGBProfile, preset: RGBProfile) -> bool:
    """Return True when profile matches a curated preset regardless of brightness."""
    return (
        profile.name == preset.name
        and profile.effect == preset.effect
        and list(profile.colors) == list(preset.colors)
        and abs(profile.speed - preset.speed) < 1e-9
        and abs(profile.spread - preset.spread) < 1e-9
        and profile.direction == preset.direction
    )
