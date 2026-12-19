# Deskbar Agent Guidelines

## Cross-Platform Guardrail
Keep all macOS-specific code strictly guarded by `sys.platform == "darwin"` (or in macOS-only modules imported only on `darwin`) so Windows behavior, startup speed, and memory footprint remain untouched. Likewise, guard strictly Windows-only tests with `@unittest.skipUnless(sys.platform == "win32", ...)`.

## Live Quit & Relaunch Workflow
Deskbar runs directly from `src/deskbar` via editable install. After making and verifying code or UI changes, quit any running Deskbar processes (filtering strictly by `deskbar` so unrelated Python processes are never touched) and relaunch so the user can see updates live immediately.

### Windows
```powershell
Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='Deskbar.exe'" | Where-Object { $_.CommandLine -match '\bdeskbar\b' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }; Start-Process -FilePath ".\Deskbar.exe"
```

### macOS
```bash
pkill -f '\-m deskbar' 2>/dev/null || true; sleep 0.3; .venv/bin/python -B -m deskbar &
```

## Standalone Installer Builds
Do **not** run `scripts\build_standalone.ps1` or `./scripts/build_macos.sh` on every iterative code or UI tweak. Only rebuild standalone bundles/installers when explicitly requested, preparing a release, or changing the launcher, packaging, or dependencies.

## Verification
- **Windows tests:** `.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v`
- **macOS tests:** `.venv/bin/python -B -m unittest discover -s tests -v`
- Keep the `396×512` layout crisp with zero vertical scrollbars (`verticalScrollBar().maximum() == 0`) and zero text clipping at Windows 100% / 150% DPI and macOS Retina `2.0×` DPR.
- **Windows probe:** run `.\.venv\Scripts\python.exe -B tests\native_window_probe.py` after window, backdrop, or UI changes.
- **macOS log:** inspect `~/Library/Logs/Deskbar/deskbar.log` and stdout/stderr for zero font or Cocoa warnings.
- Commit locally to `master` when requested; do not push unless explicitly asked.
