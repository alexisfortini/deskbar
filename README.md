<div align="center">

# 🎛️ Deskbar

**A compact, native `396 × 512` desktop command center for Windows 11 & macOS.**<br>
Display, Audio & Bluetooth, Network, live System Telemetry, RGB Lighting, and GPU Shader Wallpapers — zero Electron bloat.

[![CI](https://github.com/alexisfortini/deskbar/actions/workflows/ci.yml/badge.svg)](https://github.com/alexisfortini/deskbar/actions/workflows/ci.yml)
![Platform](https://img.shields.io/badge/platform-Windows%2011%20%7C%20macOS-0A84FF)
![Python](https://img.shields.io/badge/python-3.12%2B-3776AB)
![UI & GPU](https://img.shields.io/badge/UI-PySide6%20%C2%B7%20OpenGL%203.3-10B981)
[![License: MIT](https://img.shields.io/badge/license-MIT-5E6AD2)](LICENSE)

[✨ Features](#-why-deskbar) · [🎨 GPU Wallpapers](#-live--4k-gpu-shader-wallpapers) · [🖥️ Platforms](#️-cross-platform-feature-matrix) · [📦 Install](#-download--install) · [⚡ Quick Start](#-quick-start-from-source) · [🏗️ Architecture](docs/ARCHITECTURE.md) · [📐 Design](docs/DESIGN.md)

<br>

<img src="docs/images/hero-dark.png" alt="Deskbar Dark Mode — Controls, Performance, and Settings tabs" width="100%" />

<details>
<summary><b>☀️ Preview Light Mode</b></summary>
<br>
<img src="docs/images/hero-light.png" alt="Deskbar Light Mode — Controls, Performance, and Settings tabs" width="100%" />
</details>

</div>

---

## ✨ Why Deskbar?

- **Compact & Zero-Scroll (`396 × 512`):** Every daily control lives inside one calm, monochrome-first flyout with crisp hierarchy — no vertical scrollbars, no clutter, no window juggling.
- **Instant Summon (`0ms`):** Pop Deskbar open from anywhere with **`Ctrl+Shift+Space`** (rebindable to `Cmd+Shift+Space` on macOS) and jump to any action with **`Ctrl+K` / `⌘K`**.
- **Native OS APIs, Zero Bloat:** Built with Python & PySide6 directly on top of Windows Win32/CCD/CoreAudio/DXVA2 and macOS AppKit/CoreAudio/CoreGraphics/IOKit — fast startup, tiny footprint, no Chromium runtime.
- **Adaptive by Hardware:** Missing capabilities (no RGB devices, disconnected Bluetooth, laptops without DDC/CI, uninstalled vendor tools) step aside cleanly so the UI stays focused.
- **Privacy-First & Local:** Zero telemetry, zero cloud sync, zero background tracking. The only optional network request is a user-initiated GitHub Releases update check verified with SHA-256 checksums.

---

## 🎨 Live & 4K GPU Shader Wallpapers

The six abstract wallpapers come in light and dark versions. Choose a **4K still** or switch on **Live** for slow motion and a continuous journey through the full color spectrum. **Sync** pairs each design with its RGB lighting preset and follows the lighting clock.

<div align="center">
<img src="docs/images/wallpapers-showcase.png" alt="Deskbar’s six abstract wallpapers in dark mode" width="100%" />
</div>

| Preset | Motion | Lighting effect |
| --- | --- | --- |
| **🌈 Spectrum** | Broad folds of color glide from edge to edge | `spectrum_cycle` |
| **🌌 Aurora** | Translucent curtains overlap as their folds shift | `spectrum_aurora` |
| **🌘 Eclipse** | A bright crescent circles a dark center in time with the LEDs | `spectrum_eclipse` |
| **🪐 Orbit** | Nine rings tilt as stars follow their paths at different speeds | `spectrum_ripple` |
| **💎 Prism** | A ray splits into colors as it passes through two glass prisms | `spectrum_prism` |
| **✨ Starlight** | Layers of colored points drift and gently pulse | `spectrum_starlight` |

On AC power, Live targets 30 frames per second at up to 3840 pixels wide. On battery it targets 15 frames per second at up to 1920 pixels wide and pauses at 20% charge. For a still wallpaper, turn off **Live** and select a preset. Stills also work without OpenGL.

---

## 🖥️ Cross-Platform Feature Matrix

| Capability | Windows 11 | macOS |
| --- | --- | --- |
| **Flyout & Backdrop** | Crisp opaque obsidian/light frame, DWM rounded corners, ClearType | Native AppKit `NSVisualEffectView` vibrancy & rounded shadow |
| **Display Brightness & Input** | External DDC/CI (`DXVA2`) + laptop `WMI` + monitor input switching | Built-in `DisplayServices` + external DDC/CI via optional `m1ddc` |
| **HiDPI Scaling & Refresh Rate** | Native Windows DisplayConfig (`CCD`) scaling + `DEVMODEW` refresh rate switching | Native `CoreGraphics` scaling + refresh rate switching |
| **Keep Awake & Sleep** | One-click sleep + timed **`30m` / `1h` / `2h`** keep-awake | One-click sleep + timed **`30m` / `1h` / `2h`** (`caffeinate -di`) |
| **Audio & Bluetooth** | CoreAudio default output/input, mic mute, BT audio toggle, **Apps ▾** per-app mixer | Pure CoreAudio switching (optional `SwitchAudioSource`), mic mute, BT via optional `blueutil` |
| **Network Telemetry & Routing** | `GetIfTable2` throughput sparkline + **Auto / Ethernet / Wi-Fi** priority | `networksetup` + `ifconfig` + `SPAirPortDataType` link speeds & priority |
| **Performance Telemetry** | CPU, GPU (`NVML`/`AMD ADL`/`Intel IGCL`/`DXGI`/`PDH`), RAM, clickable drives, Task Scheduler sync tasks, cloud status, laptop battery, Windows Power Mode (**Quiet / Balanced / Boost**), **read-only Cooling & Liquid Loop** (NVML, **aquasuite**, **Aqua Computer HID**, HWiNFO64, LHM/OHM), live tray tooltip | CPU, non-root `ioreg` `IOAccelerator` GPU, unified RAM, clickable drives (`/System/Volumes/Data`), cloud status, MacBook battery, live menu bar tooltip |
| **RGB Lighting** | `LampArray`, Razer/MSI HID, optional **OpenRGB SDK** (`127.0.0.1:6742`), smart sleep/wake, lighting-only vendor stop (keeps MSI Center cooling intact) | Automatically hidden when no compatible hardware is attached |
| **Live & 4K Wallpapers** | 6 GLSL 3.3 Core shaders (live behind desktop icons or static 4K PNG) | 6 GLSL 3.3 Core shaders (live at desktop level or static 4K PNG) |
| **Global Hotkey & Palette** | Customizable `Ctrl+Shift+Space` + `Ctrl+K` command bar | Carbon `RegisterEventHotKey` (no Accessibility permission needed) + `⌘K` |
| **Launch at Sign-In** | HKCU Registry Run key + optional `--boot-light` | `LaunchAgent` plist (`~/Library/LaunchAgents`) |

> **Intentional macOS scope choice:** Per-app volume mixing is omitted on macOS because macOS does not provide a built-in per-app volume API without third-party audio tap drivers.

---

## ⌨️ Shortcuts & Tray / Menu Bar Actions

| Action | Windows | macOS |
| --- | --- | --- |
| Show / hide Deskbar anywhere | `Ctrl+Shift+Space` *(customizable)* | `Ctrl+Shift+Space` *(customizable, e.g. `Cmd+Shift+Space`)* |
| Open quick command bar | `Ctrl+K` | `⌘K` |
| Switch tabs | `Ctrl+1` · `Ctrl+2` · `Ctrl+3` | `⌘1` · `⌘2` · `⌘3` |
| Close palette / go back / hide | `Esc` | `Esc` |
| Timed Keep Awake (`30m` · `1h` · `2h`) | Right-click **Awake** | Right-click **Awake** |
| Show / hide from tray / menu bar | Left-click tray icon | Left-click menu bar icon |
| Toggle mute from tray / menu bar | Middle-click tray icon | Middle-click menu bar icon |
| Quick menu & Quit | Right-click tray icon | Right-click menu bar icon |

---

## 📦 Download & Install

### Windows 11
1. Download **`Deskbar-Setup-0.5.0.exe`** (or portable **`Deskbar-Windows-x64.zip`**) from [GitHub Releases](https://github.com/alexisfortini/deskbar/releases) and verify its checksum against `SHA256SUMS.txt`.
2. Run **`Deskbar-Setup-0.5.0.exe`** — no admin privileges required. Supports in-place updates from **Settings → Deskbar v0.5.0**.
3. **SmartScreen note:** Because the installer is currently unsigned, Windows Defender SmartScreen may display *"Windows protected your PC"* on first launch. Click **More info → Run anyway** after verifying the SHA-256 hash.

### macOS (Apple Silicon / Intel)
1. Download **`Deskbar-0.5.0-macOS-arm64.dmg`** from [GitHub Releases](https://github.com/alexisfortini/deskbar/releases) and verify its checksum against `SHA256SUMS-macOS.txt`.
2. Open the `.dmg`, drag **Deskbar.app** into **Applications**, and launch it. Deskbar runs as a menu-bar-only app (`LSUIElement=true`) with an adaptive light/dark template icon.
3. **Gatekeeper note:** Local/CI builds without an Apple Developer ID are ad-hoc signed. If macOS blocks first launch, right-click **Deskbar.app → Open** (or run `xattr -dr com.apple.quarantine /Applications/Deskbar.app`) after verifying the SHA-256 hash.
4. **Optional Homebrew helpers** (not required for core features):
   ```bash
   brew install blueutil m1ddc   # Bluetooth audio connect/disconnect + external DDC/CI brightness
   ```

---

## ⚡ Quick Start (From Source)

Requires [uv](https://docs.astral.sh/uv/) and **Python 3.12+**:

```bash
git clone https://github.com/alexisfortini/deskbar.git
cd deskbar
uv sync
uv run deskbar
```

Launch quietly in the background:

```powershell
# Windows
.venv\Scripts\pythonw.exe -B -m deskbar
```

```bash
# macOS
.venv/bin/python -B -m deskbar
```

Optional CLI flags:
- `--startup` — launch minimized to the tray / menu bar.
- `--boot-light` — *(Windows)* apply pre-sign-in keyboard lighting and exit without opening the GUI.
- `--check-colors` — open the solid-color lighting verification dialog.

---

## 📁 Project Structure

```text
Deskbar/
├── .github/
│   ├── ISSUE_TEMPLATE/        # Bug report & feature request YAML forms
│   └── workflows/             # CI tests & multi-platform release builds
├── assets/
│   └── deskbar.ico            # Generated app icon (icns generated on macOS builds)
├── docs/
│   ├── ARCHITECTURE.md        # System architecture diagram & module reference
│   ├── DESIGN.md              # Cross-platform design system & shader language
│   └── images/                # Showcase banners rendered by scripts/generate_readme_assets.py
├── packaging/
│   ├── DeskbarLauncher.cs     # Lightweight Windows dev launcher wrapper
│   └── deskbar.iss            # Inno Setup 6 installer script
├── scripts/
│   ├── build_macos.sh         # macOS .app / .dmg bundler & signer
│   ├── build_standalone.ps1   # Windows PyInstaller + Inno Setup release builder
│   ├── entry.py               # Packaged app entrypoint
│   └── generate_readme_assets.py  # Reproducible README hero & shader gallery generator
├── src/deskbar/               # Core Python application (24 focused modules)
├── tests/                     # Unit tests, UI preview renderer & native DPI window probe
├── CONTRIBUTING.md            # Dev setup, guardrails & PR checklist
├── SECURITY.md                # Privacy scope, SHA-256 verification & reporting
├── pyproject.toml             # Package metadata & platform-scoped dependencies
└── README.md
```

---

## 🏗️ Building Standalone Releases

### Windows
```powershell
powershell -ExecutionPolicy Bypass -File scripts\build_standalone.ps1
```
Builds `dist\Deskbar\Deskbar.exe`, `dist\Deskbar-Windows-x64.zip`, and (with Inno Setup 6) `dist\Deskbar-Setup-<version>.exe` + `dist\SHA256SUMS.txt`.

### macOS
```bash
./scripts/build_macos.sh                          # ad-hoc signed .app + .dmg
./scripts/build_macos.sh --skip-dmg               # build dist/Deskbar.app only
./scripts/build_macos.sh --sign "Developer ID Application: ..." --notarize "<profile>"
```
Generates `assets/deskbar.icns`, bundles `dist/Deskbar.app` (`LSUIElement=true`, `NSHighResolutionCapable=true`), creates `dist/Deskbar-<version>-macOS-<arch>.dmg`, and writes `dist/SHA256SUMS-macOS.txt`.

Tagging a release (`v*`) runs tests and builds both **Windows** and **macOS** artifacts automatically via [`.github/workflows/release.yml`](.github/workflows/release.yml).

---

## ⚙️ Settings & Logs

- **Settings:** `~/.deskbar.json` (`%USERPROFILE%\.deskbar.json` on Windows) — written atomically with `.invalid-*.json` corruption backup.
- **Logs:**
  - **Windows:** `%LOCALAPPDATA%\Deskbar\deskbar.log` (and `%ProgramData%\Deskbar\boot_light.log`).
  - **macOS:** `~/Library/Logs/Deskbar/deskbar.log`.

---

## 🧪 Verification

```powershell
# Windows
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -B tests\preview_ui.py
.\.venv\Scripts\python.exe -B tests\native_window_probe.py
```

```bash
# macOS
.venv/bin/python -B -m unittest discover -s tests -v
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for guidelines on regenerating showcase images and keeping cross-platform changes clean, and [SECURITY.md](SECURITY.md) for update verification and vulnerability reporting.

---

## 📄 License

Released under the [MIT License](LICENSE).
