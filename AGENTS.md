# Deskbar Agent Guidelines

## Live Quit & Relaunch Workflow
Deskbar runs directly from `src/deskbar` via editable install (`.venv\Scripts\pythonw.exe -B -m deskbar`, launched by `.\Deskbar.exe`).

After making and verifying code or UI changes, quit any running Deskbar processes (filtering strictly by `deskbar` in the command line so unrelated Python processes are never touched) and relaunch `.\Deskbar.exe` so the user can see updates live immediately:

```powershell
Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='Deskbar.exe'" | Where-Object { $_.CommandLine -match '\bdeskbar\b' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }; Start-Process -FilePath ".\Deskbar.exe"
```

## Standalone Installer Builds
Do **not** run `scripts\build_standalone.ps1` on every iterative code or UI tweak (it takes ~1 minute). Only rebuild the standalone bundle/installer when explicitly requested, preparing a release, or changing the launcher, packaging, or dependencies.

## Verification
- Run unit tests: `.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v`
- Keep the `396×512` layout crisp with zero vertical scrollbars (`verticalScrollBar().maximum() == 0`) and zero text clipping at both 100% and 150% Windows DPI.
- Run `.\.venv\Scripts\python.exe -B tests\native_window_probe.py` after window, backdrop, or UI changes.
- Commit locally to `master` when requested; do not push unless explicitly asked.
