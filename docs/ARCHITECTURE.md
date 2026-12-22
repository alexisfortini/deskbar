# 🏗️ Deskbar Architecture

Deskbar is a compact, cross-platform desktop flyout built with **Python 3.12+**, **PySide6**, and **OpenGL 3.3 Core** — designed around native OS integrations, responsive non-blocking UI updates, and strict platform isolation.

---

## 🧭 Overview

- **Single-process tray / menu-bar application** (`src/deskbar`) launched via `deskbar:main`.
- **UI stays silky at `396 × 512`:** Slow hardware/OS queries (DDC/CI monitors, CoreAudio enumeration, Bluetooth status, GPU sensors, network tables, Task Scheduler) run off the main Qt thread with leading-edge throttling for interactive sliders.
- The six wallpapers render locally with `PySide6.QtOpenGL`. If OpenGL is unavailable, `QPainter` draws static frames directly at 3840×2160.
- **Strict OS isolation:** All macOS-specific implementations are guarded by `sys.platform == "darwin"` so Windows startup speed, memory footprint, and runtime behavior remain completely untouched.

---

## 🗺️ System Architecture

```mermaid
flowchart TB
    Entry["__init__.py / __main__.py<br/>CLI flags & single-instance bootstrap"] --> UI["ui.py<br/>DeskbarWindow (396×512 flyout, tray & palette)"]
    UI --> Theme["theme.py & widgets.py<br/>Tokens, QSS, springs, sparklines, tiles"]
    UI --> Backdrop["backdrop.py<br/>Win32 DWM frame / macOS NSVisualEffectView"]
    UI --> Config["config.py<br/>Atomic ~/.deskbar.json persistence"]

    UI --> Display["display_power.py<br/>Brightness, DDC/CI, CCD/CG scaling, Awake"]
    UI --> Audio["audio_bt.py<br/>CoreAudio, mic mute, BT & Win app mixer"]
    UI --> Network["network.py<br/>Throughput & Auto/Ethernet/Wi-Fi priority"]
    UI --> Perf["performance.py & cooling.py<br/>CPU, GPU, RAM, drives, Power Mode & read-only cooling"]
    UI --> Startup["startup.py & updater.py<br/>Login item & SHA-256 GitHub updater"]

    UI --> Hotkey["macos_hotkey.py (macOS)<br/>Win32 RegisterHotKey (Windows)"]
    UI --> Wallpaper["wallpaper.py<br/>Static 4K PNG & OS apply"]
    UI --> LiveWP["live_wallpaper.py<br/>Desktop-layer live canvas & auto-pause"]
    Wallpaper --> Shaders["wallpaper_shaders.py<br/>GLSL #version 330 core (6 presets)"]
    LiveWP --> Shaders

    UI --> RGB["rgb_engine.py<br/>Effects, palettes & frame scheduler"]
    RGB --> Devices["lamparray.py · razer.py · openrgb.py<br/>Hardware & SDK backends"]
    RGB --> Presets["presets.py"]
    UI --> Cleaner["system_cleaner.py<br/>Vendor conflict takeover (Windows)"]
    UI --> Identity["app_identity.py<br/>Icon & app ID generation"]
```

---

## 📦 Module Guide (`src/deskbar/`)

| Module | Responsibility |
| --- | --- |
| `__init__.py` | Main entrypoint, logging setup, single-instance guard, and CLI flags (`--startup`, `--boot-light`, `--check-colors`). |
| `__main__.py` | Enables `python -m deskbar` execution. |
| `app_identity.py` | Procedural tray/app icon generation (`.ico` / `.icns` / template icon) and Windows AppUserModelID registration. |
| `audio_bt.py` | Default output/input device switching, master & mic mute, Bluetooth audio connect/disconnect, and Windows per-app volume sessions. |
| `backdrop.py` | Platform window styling: crisp opaque DWM rounded frame on Windows 11, native AppKit `NSVisualEffectView` vibrancy on macOS. |
| `config.py` | Dataclass config schema (`~/.deskbar.json`) with atomic temp-file writes and corruption backup (`.invalid-*.json`). |
| `cooling.py` | Windows 11 Power Mode overlay switcher (`powrprof.dll`, non-admin, BIOS-safe) and strictly read-only cooling telemetry aggregator (**aquasuite** XML/SHM, **Aqua Computer** passive HID, **HWiNFO64** SHM, **LHM/OHM** WMI, and NVML GPU fans). |
| `display_power.py` | Monitor discovery, brightness (DDC/CI `DXVA2`, laptop `WMI`, macOS `DisplayServices`/optional `m1ddc`), input switching, HiDPI scaling (Windows CCD / macOS CoreGraphics), display sleep, and timed Keep Awake. |
| `lamparray.py` | Windows Dynamic Lighting (`LampArray`) backend. |
| `live_wallpaper.py` | Desktop embedding (`raised_24h2` / `WorkerW` on Windows, `CGWindowLevelForKey(18) - 1` on macOS), physical pixel mapping, and power management. |
| `macos_hotkey.py` | Carbon `RegisterEventHotKey` global shortcut handler on macOS (zero Accessibility / Input Monitoring permission required). |
| `network.py` | Live download/upload throughput polling and **Auto / Ethernet / Wi-Fi** interface priority switching. |
| `openrgb.py` | Optional local OpenRGB SDK client (`127.0.0.1:6742`). |
| `performance.py` | Live CPU, GPU (`NVML`/`DXGI`/`PDH` or macOS `ioreg` `IOAccelerator`), memory, drive free space, Task Scheduler sync tasks (Windows), and cloud sync app detection. |
| `presets.py` | Built-in RGB lighting profiles aligned with the 6 wallpaper presets. |
| `razer.py` | Direct HID protocol helpers for supported Razer peripherals. |
| `rgb_engine.py` | Unified lighting engine computing per-device frames across `LampArray`, Razer/MSI HID, and OpenRGB, plus sleep/wake hand-off. |
| `startup.py` | Start-at-login integration (`HKCU\...\Run` on Windows, `~/Library/LaunchAgents` plist on macOS) and Windows `--boot-light` hook. |
| `system_cleaner.py` | Windows vendor lighting conflict detection and optional one-click takeover. |
| `theme.py` | Design tokens (dark/light surfaces, 4 curated accents), QSS generation, and OS font selection (`Segoe UI Variable` / `SF Pro`). |
| `ui.py` | `DeskbarWindow` controller composing Controls, Performance, Settings, sub-views, `Ctrl+K` / `⌘K` command palette, toasts, and tray menu. |
| `updater.py` | Optional GitHub Releases update checker with strict `https://github.com/` allowlist and mandatory SHA-256 verification. |
| `wallpaper.py` | Applies and restores static wallpapers. Its software renderer also paints the preset buttons. |
| `wallpaper_shaders.py` | Six GLSL wallpaper designs (Spectrum, Aurora, Eclipse, Orbit, Prism, Starlight) and a shared renderer for native surfaces and offscreen images. Eclipse accepts the old Wave wallpaper name. Saved Wave lighting profiles retain their original effect. Orbit accepts the old Ripple name and pairs with the Orbit lighting preset (while still matching legacy saved Ripple profiles). |
| `widgets.py` | Custom-painted Qt controls: `SpringValue` toggles, capsule sliders, sparklines, segmented controls, `WallpaperTile` previews, and overlay menus. |

---

## 🧵 Concurrency & Performance Model

- **Non-blocking telemetry & enumeration:** Background worker threads refresh audio devices, monitors, network counters, and performance snapshots, then marshal results back to the Qt UI thread via signals.
- **Leading-edge slider throttling:** Volume drags (`35ms`) and DDC/CI brightness drags (`75ms`) apply immediately on pointer-down and throttle intermediate events so hardware buses never stall.
- **Smart live wallpaper lifecycle:**
  - `canvas.show()` is executed off-screen *before* Windows `SetParent` / `SetWindowPos` behind `SHELLDLL_DefView`, preventing desktop shortcuts from ever being occluded on Windows 11 24H2+.
  - On Windows, one native-size display on AC power can present directly from OpenGL. A child surface inside the desktop canvas avoids a GPU readback and full-frame CPU copy. If unavailable, the renderer uses the shared image path.
  - The image path renders once for the largest display, capped at 3840 pixels wide on AC power and 1920 on battery. Each canvas converts physical dimensions to fractional Qt coordinates and crops the frame to preserve the monitor's aspect ratio.
  - A precise timer tracks successive frame deadlines at 30 Hz on AC or 15 Hz on battery. Motion pauses with the renderer. With Sync enabled, the base hue follows the RGB engine's clock and rejoins it gradually after a pause.
  - Pauses when all Windows canvases are covered, the session is locked or asleep, or battery power drops to 20% or less.
- **PySide6 OpenGL uniform note:** Always use `prog.setUniformValue1f(loc, float(val))` for scalar floats (Shiboken routes `setUniformValue(int, float)` to `GLint`).

---

## 🍏 Cross-Platform Guardrails

- Guard every macOS-only import, AppKit call, or CLI invocation with `sys.platform == "darwin"`.
- Guard Windows-only APIs (`ctypes.windll`, `pycaw`, `comtypes`, `screen_brightness_control`) with `sys.platform == "win32"`.
- Mark strictly OS-specific unit tests with `@unittest.skipUnless(sys.platform == "win32", ...)` or `@unittest.skipUnless(sys.platform == "darwin", ...)`.
- Keep all dependencies in `pyproject.toml` properly environment-marked so `uv sync --locked` resolves cleanly on both operating systems.
