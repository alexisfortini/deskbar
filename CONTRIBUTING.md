# 🤝 Contributing to Deskbar

Thanks for helping make Deskbar faster, cleaner, and better across **Windows 11** and **macOS**!

---

## 🛠️ Development Setup

Requires [uv](https://docs.astral.sh/uv/) and **Python 3.12+**:

```bash
git clone https://github.com/alexisfortini/deskbar.git
cd deskbar
uv sync
uv run deskbar
```

To verify that `uv.lock` stays consistent with `pyproject.toml`:

```bash
uv lock --check
```

---

## 🧪 Running Tests & Probes

### Windows
```powershell
# Full unit test suite
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v

# CI-parity offscreen test run
$env:QT_QPA_PLATFORM = "offscreen"
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v

# Render Controls / Performance / Settings previews (Dark & Light)
.\.venv\Scripts\python.exe -B tests\preview_ui.py

# Verify native window geometry, DPI scaling & zero unintended config writes
.\.venv\Scripts\python.exe -B tests\native_window_probe.py
```

### macOS
```bash
.venv/bin/python -B -m unittest discover -s tests -v
```

Check `~/Library/Logs/Deskbar/deskbar.log` and stdout/stderr for zero font or Cocoa warnings after UI changes.

---

## 🖼️ Updating README Showcase Visuals

Whenever you make noticeable UI or wallpaper shader changes, regenerate the banners under `docs/images/` using the reproducible script:

```powershell
# Windows (uses real OpenGL 3.3 Core shaders)
$env:QT_QPA_PLATFORM = "windows"
.\.venv\Scripts\python.exe -B scripts\generate_readme_assets.py
```

```bash
# macOS
.venv/bin/python -B scripts/generate_readme_assets.py
```

This refreshes:
- `docs/images/hero-dark.png`
- `docs/images/hero-light.png`
- `docs/images/wallpapers-showcase.png`

---

## 🧭 Engineering Guardrails

- **Cross-platform isolation:** Keep all macOS-specific code strictly guarded by `sys.platform == "darwin"` (or inside macOS-only modules imported only on `darwin`) so Windows startup speed and memory footprint stay untouched.
- **Platform-scoped tests:** Guard OS-specific unit tests with `@unittest.skipUnless(sys.platform == "win32", ...)` or `@unittest.skipUnless(sys.platform == "darwin", ...)`.
- **Layout contract:** Keep the `396 × 512` flyout crisp with `verticalScrollBar().maximum() == 0` and zero text clipping at Windows `100%` / `150%` DPI and macOS Retina `2.0×` DPR.
- **PySide6 OpenGL scalars:** Always use `prog.setUniformValue1f(loc, float(val))` for scalar float uniforms.
- **No standalone installer rebuilds for routine tweaks:** Leave `scripts/build_standalone.ps1` and `scripts/build_macos.sh` for releases, launcher changes, or dependency/packaging updates.

---

## 📋 Pull Request Checklist

- [ ] Changes stay focused and follow [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) and [docs/DESIGN.md](docs/DESIGN.md).
- [ ] New OS-specific code is properly platform-guarded (`win32` / `darwin`).
- [ ] Unit tests pass locally (and offscreen CI-parity tests pass if UI code changed).
- [ ] `tests/native_window_probe.py` passes on Windows after window, backdrop, or layout edits.
- [ ] No secrets, personal paths, or generated `artifacts/` files are committed.
- [ ] Documentation or `docs/images/` updated if user-facing behavior or visuals changed.
