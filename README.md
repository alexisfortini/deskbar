# Deskbar

A compact `396 × 512` native Windows 11 tray flyout for daily desktop controls: **Display**, **Audio & Bluetooth**, **RGB Lighting**, **Network**, and live **System Performance**—built with Python and PySide6 following a calm, monochrome-first design system ([DESIGN.md](DESIGN.md)).

## Highlights

- **Native Flyout & Instant Shortcuts:** Auto-dismisses when clicking outside (or toggle **Keep window on top**), toggles instantaneously (`0ms`) from anywhere with your customizable global shortcut (**`Ctrl+Shift+Space`**), and includes a built-in **`Ctrl+K`** quick command bar.
- **Display, Theme & Timed Keep Awake:** Sync brightness across connected DDC/CI external monitors and laptop panels, sleep screens in one click, flip Windows Light/Dark mode from the header, or right-click **Awake** for **`30m` / `1h` / `2h`** timed stay-awake countdowns.
- **Unified Audio, Mic Mute & App Mixer:** Switch active outputs or connect paired Bluetooth devices from one clean dropdown (with inline **Disconnect**), toggle speaker or microphone mute optimistically, middle-click the tray icon to mute, and expand **Apps ▾** for per-app volume sliders.
- **Synchronized RGB Lighting:** Six curated full-spectrum presets (**Spectrum**, **Aurora**, **Wave**, **Ripple**, **Prism**, **Starlight**) plus solid/white-temp quick colors, master brightness, smart sleep/wake and lock-screen hand-off, optional **OpenRGB SDK** (`127.0.0.1:6742`) support for broader hardware, and 1-click vendor conflict takeover. Automatically hides when no compatible RGB hardware is attached.
- **Network Telemetry & Routing:** Live download/upload throughput via native Win32 APIs (`GetIfTable2` / `GetBestInterface`) with sparkline history and a smooth **Auto** / **Ethernet** / **Wi-Fi** segmented switcher.
- **Human-Friendly Performance Tab:** Live CPU, universal GPU (NVIDIA NVML + Windows DXGI/PDH for AMD & Intel), Memory, clickable storage drives (`free` space at a glance), detected scheduled backup/sync tasks, and active cloud-drive indicators.
- **Personalization & Adaptive Settings:** Record your own global shortcut, pick from 4 curated accent hues (**Blue**, **Indigo**, **Emerald**, **Mono**), toggle **Start with Windows** or pre-sign-in keyboard lighting, apply 4K procedural wallpapers, and hide uninstalled vendor tools automatically.

## Shortcuts & Tray Actions

| Action | Shortcut / Gesture |
| --- | --- |
| Show / hide Deskbar anywhere | `Ctrl+Shift+Space` *(customizable)* |
| Open quick command bar | `Ctrl+K` |
| Switch tabs | `Ctrl+1` · `Ctrl+2` · `Ctrl+3` |
| Close palette / back / hide | `Esc` |
| Timed Keep Awake (`30m` · `1h` · `2h`) | Right-click **Awake** |
| Show / hide from tray | Left-click tray icon |
| Toggle Mute from tray | Middle-click tray icon |
| Quick menu & Quit | Right-click tray icon |

## Download & Install (Recommended)

For most Windows 11 PCs (no Python required):

1. Download **`Deskbar-Setup-0.4.0.exe`** (or the portable **`Deskbar-Windows-x64.zip`**) from GitHub Releases and verify its checksum against `SHA256SUMS.txt`.
2. Run **`Deskbar-Setup-0.4.0.exe`**. The installer requires no admin privileges, pins shortcuts cleanly, and supports updating in place from **Settings -> Deskbar v0.4.0** (clicking the version link checks GitHub Releases and verifies `SHA256SUMS.txt` before launching the installer).
3. **Windows SmartScreen note:** Because the installer is unsigned, Windows Defender SmartScreen may show *"Windows protected your PC"* on first launch. Click **More info -> Run anyway** after verifying the SHA-256 hash.

## Quick Start (From Source)

Requires Windows 11 and [uv](https://docs.astral.sh/uv/) (Python 3.12+):

```powershell
uv sync
uv run deskbar
```

Or launch quietly without a console window:

```powershell
.venv\Scripts\pythonw.exe -B -m deskbar
```

Optional CLI flags:
- `--startup`: launch minimized to the tray while lighting sync stays active.
- `--boot-light`: apply pre-sign-in keyboard lighting and exit without opening the GUI.
- `--check-colors`: open the solid-color lighting verification dialog.

## Standalone Windows Build & Releases

Build a self-contained portable folder (`dist\Deskbar\Deskbar.exe`) and distributable zip (`dist\Deskbar-Windows-x64.zip`) that runs on any Windows 11 PC with no Python installation required:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\build_standalone.ps1
```

Tagging a release (`v*`) automatically runs tests on Windows CI and publishes `Deskbar-Setup-<version>.exe`, `Deskbar-Windows-x64.zip`, and `SHA256SUMS.txt` via GitHub Actions (`.github/workflows/release.yml`). If [Inno Setup 6](https://jrsoftware.org/isinfo.php) is installed locally, `scripts\build_standalone.ps1` compiles [deskbar.iss](packaging/deskbar.iss) into `dist\Deskbar-Setup-0.4.0.exe` and writes `dist\SHA256SUMS.txt`. See [SECURITY.md](SECURITY.md) for update verification details.

## Settings & Logs

- **Settings:** `%USERPROFILE%\.deskbar.json` (atomic writes with corruption backup `.invalid-*.json`).
- **Logs:** `%LOCALAPPDATA%\Deskbar\deskbar.log` (and `%ProgramData%\Deskbar\boot_light.log` when sign-in lighting runs at boot).

## Verification

```powershell
.venv\Scripts\python.exe -B -m unittest discover -s tests -v
.venv\Scripts\python.exe -B tests/preview_ui.py
```

## License

[MIT](LICENSE)
