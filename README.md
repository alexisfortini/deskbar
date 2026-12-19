# Deskbar

A compact `396 × 512` native desktop tray / menu-bar flyout for **Windows 11** and **macOS**: **Display**, **Audio & Bluetooth**, **Network**, live **System Performance**, and **RGB Lighting** (Windows)—built with Python and PySide6 following a calm, monochrome-first design system ([DESIGN.md](DESIGN.md)).

## Highlights

- **Native Flyout & Instant Shortcuts:** Auto-dismisses when clicking outside (or toggle **Keep window on top**), renders with native AppKit vibrancy and rounded shadow on macOS and crisp opaque frames on Windows, toggles instantaneously from anywhere with a customizable global shortcut (**`Ctrl+Shift+Space`**; rebindable to `Cmd+Shift+Space` on macOS, no Accessibility permission required), and includes a built-in **`Ctrl+K` / `⌘K`** quick command bar.
- **Display, Theme & Timed Keep Awake:** Control brightness on macOS built-in displays (`DisplayServices`), external DDC/CI monitors (Windows `DXVA2`/`WMI`, macOS optional `m1ddc`), and HiDPI scaling (Windows CCD, macOS CoreGraphics). Sleep screens in one click, toggle Light/Dark mode (with instant OS auto-sync), or right-click **Awake** for **`30m` / `1h` / `2h`** timed stay-awake countdowns (`caffeinate -di` on macOS).
- **Unified Audio, Mic Mute & Bluetooth:** Switch default output/input devices natively (Windows CoreAudio, macOS pure CoreAudio with optional `SwitchAudioSource` fallback), connect or disconnect paired Bluetooth audio devices (Windows CoreAudio, macOS optional `blueutil`), toggle speaker or microphone mute, and expand **Apps ▾** on Windows for per-app volume sliders.
- **Network Telemetry & Routing:** Live download/upload throughput with sparkline history and an **Auto** / **Ethernet** / **Wi-Fi** priority switcher (Windows `GetIfTable2`, macOS `networksetup` + `ifconfig` + `SPAirPortDataType` link speeds).
- **Human-Friendly Performance Tab:** Live CPU, GPU (Windows NVML/DXGI/PDH, macOS non-root `ioreg` `IOAccelerator`), unified/system Memory, clickable storage drives (`Macintosh HD` measures `/System/Volumes/Data` on macOS and skips read-only `.dmg` mounts), scheduled sync tasks (Windows), and active cloud-drive indicators.
- **Synchronized RGB Lighting (Windows):** Six curated full-spectrum presets (**Spectrum**, **Aurora**, **Wave**, **Ripple**, **Prism**, **Starlight**) plus solid/white-temp quick colors, master brightness, smart sleep/wake and lock-screen hand-off, optional **OpenRGB SDK** (`127.0.0.1:6742`) support, and 1-click vendor conflict takeover. Automatically hides on macOS or when no compatible RGB hardware is attached.
- **Personalization & Adaptive Settings:** Customizable global shortcut, 4 curated accent hues (**Blue**, **Indigo**, **Emerald**, **Mono**), **Start with Windows / macOS** (Registry Run key / LaunchAgent), 4K procedural wallpapers, and automatic hiding of uninstalled vendor tools.

## Shortcuts & Tray / Menu Bar Actions

| Action | Windows | macOS |
| --- | --- | --- |
| Show / hide Deskbar anywhere | `Ctrl+Shift+Space` *(customizable)* | `Ctrl+Shift+Space` *(customizable, e.g. `Cmd+Shift+Space`)* |
| Open quick command bar | `Ctrl+K` | `⌘K` |
| Switch tabs | `Ctrl+1` · `Ctrl+2` · `Ctrl+3` | `⌘1` · `⌘2` · `⌘3` |
| Close palette / back / hide | `Esc` | `Esc` |
| Timed Keep Awake (`30m` · `1h` · `2h`) | Right-click **Awake** | Right-click **Awake** |
| Show / hide from tray / menu bar | Left-click tray icon | Left-click menu bar icon |
| Toggle Mute from tray | Middle-click tray icon | Middle-click menu bar icon |
| Quick menu & Quit | Right-click tray icon | Right-click menu bar icon |

## Download & Install (Recommended)

### Windows 11
1. Download **`Deskbar-Setup-0.4.0.exe`** (or the portable **`Deskbar-Windows-x64.zip`**) from GitHub Releases and verify its checksum against `SHA256SUMS.txt`.
2. Run **`Deskbar-Setup-0.4.0.exe`**. The installer requires no admin privileges and supports in-place updates from **Settings → Deskbar v0.4.0**.
3. **SmartScreen note:** Because the installer is unsigned, Windows Defender SmartScreen may show *"Windows protected your PC"* on first launch. Click **More info → Run anyway** after verifying the SHA-256 hash.

### macOS (Apple Silicon / Intel)
1. Download **`Deskbar-0.4.0-macOS-arm64.dmg`** from GitHub Releases and verify its checksum against `SHA256SUMS-macOS.txt`.
2. Open the `.dmg`, drag **Deskbar.app** into **Applications**, and launch it. Deskbar runs as a menu-bar-only app (`LSUIElement=true`) with an adaptive light/dark template icon.
3. **Gatekeeper note:** Local/CI builds without an Apple Developer ID are ad-hoc signed; if macOS blocks first launch, right-click **Deskbar.app → Open** (or run `xattr -dr com.apple.quarantine /Applications/Deskbar.app` after verifying the SHA-256 hash).
4. **Optional Homebrew helpers** (not required for core features):
   ```bash
   brew install blueutil m1ddc   # Bluetooth connect/disconnect + external DDC/CI monitor brightness
   ```

## Quick Start (From Source)

Requires [uv](https://docs.astral.sh/uv/) and Python 3.12+:

```bash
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
- `--startup`: launch minimized to the tray / menu bar.
- `--boot-light`: (Windows) apply pre-sign-in keyboard lighting and exit without opening the GUI.
- `--check-colors`: open the solid-color lighting verification dialog.

## Standalone Builds & Releases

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
Generates `assets/deskbar.icns`, bundles `dist/Deskbar.app` (`LSUIElement=true`, `NSHighResolutionCapable=true`), creates `dist/Deskbar-<version>-macOS-<arch>.dmg`, and writes portable checksums to `dist/SHA256SUMS-macOS.txt`.

Tagging a release (`v*`) runs tests and builds both **Windows** and **macOS** artifacts automatically via [`.github/workflows/release.yml`](.github/workflows/release.yml). See [SECURITY.md](SECURITY.md) for update verification details.

## Platform Notes

- **macOS per-app volume mixer:** Intentionally omitted (macOS has no built-in per-app volume API without private/tap drivers).
- **Windows-only RGB / Sync / Vendor Cleanup:** `LampArray`, Razer/MSI lighting, Task Scheduler sync monitoring, and bloatware cleanup are automatically hidden on macOS.
- **CoreAudio switching:** Pure CoreAudio ctypes switching works out of the box with no external CLI; `SwitchAudioSource` is supported as an automatic fallback if installed.

## Settings & Logs

- **Settings:** `~/.deskbar.json` (`%USERPROFILE%\.deskbar.json` on Windows; atomic writes with `.invalid-*.json` corruption backup).
- **Logs:**
  - Windows: `%LOCALAPPDATA%\Deskbar\deskbar.log` (and `%ProgramData%\Deskbar\boot_light.log`).
  - macOS: `~/Library/Logs/Deskbar/deskbar.log`.

## Verification

```powershell
# Windows
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -B tests/preview_ui.py
```

```bash
# macOS
.venv/bin/python -B -m unittest discover -s tests -v
```

## License

[MIT](LICENSE)
