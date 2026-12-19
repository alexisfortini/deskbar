#!/usr/bin/env bash
set -euo pipefail

SKIP_DMG=0
for arg in "$@"; do
  case "$arg" in
    --skip-dmg) SKIP_DMG=1 ;;
    *) echo "Unknown option: $arg" >&2; exit 2 ;;
  esac
done

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

PYTHON="$ROOT/.venv/bin/python"
if [[ ! -x "$PYTHON" ]]; then
  echo "Missing virtual environment at $PYTHON. Run 'uv sync' first." >&2
  exit 1
fi
if ! command -v uv >/dev/null 2>&1; then
  echo "Could not find 'uv' on PATH." >&2
  exit 1
fi

VERSION="$("$PYTHON" -B -c "import re, pathlib; m=re.search(r'__version__\s*=\s*\"([^\"]+)\"', pathlib.Path('src/deskbar/__init__.py').read_text()); print(m.group(1) if m else '0.4.0')")"
ARCH="$(uname -m)"
ICON_ICO="$ROOT/assets/deskbar.ico"
ICON_ICNS="$ROOT/assets/deskbar.icns"
ICONSET_DIR="$(mktemp -d "${TMPDIR:-/tmp}/deskbar.XXXXXX.iconset")"
DMG_STAGE=""

cleanup() {
  rm -rf "$ICONSET_DIR"
  if [[ -n "$DMG_STAGE" ]]; then
    rm -rf "$DMG_STAGE"
  fi
}
trap cleanup EXIT

echo "1. Generating assets/deskbar.icns..."
if [[ ! -f "$ICON_ICO" ]]; then
  "$PYTHON" -B -c "from deskbar.app_identity import generate_app_icon; generate_app_icon()"
fi
"$PYTHON" -B - "$ICON_ICO" "$ICONSET_DIR" <<'PY'
from pathlib import Path
import sys
from PIL import Image

src = Path(sys.argv[1])
out_dir = Path(sys.argv[2])
with Image.open(src) as img:
    base = img.convert("RGBA")
    for size in (16, 32, 128, 256, 512):
        base.resize((size, size), Image.Resampling.LANCZOS).save(out_dir / f"icon_{size}x{size}.png", "PNG")
        retina = size * 2
        base.resize((retina, retina), Image.Resampling.LANCZOS).save(out_dir / f"icon_{size}x{size}@2x.png", "PNG")
PY
iconutil -c icns "$ICONSET_DIR" -o "$ICON_ICNS"

echo "2. Building dist/Deskbar.app via PyInstaller..."
uv run --no-sync --with pyinstaller \
  pyinstaller \
  --noconfirm \
  --clean \
  --windowed \
  --onedir \
  --name Deskbar \
  --osx-bundle-identifier com.deskbar.app \
  --icon "$ICON_ICNS" \
  --add-data "$ICON_ICO:assets" \
  --paths "$ROOT/src" \
  --distpath "$ROOT/dist" \
  --workpath "$ROOT/build" \
  --specpath "$ROOT/build" \
  "$ROOT/scripts/entry.py"

APP_BUNDLE="$ROOT/dist/Deskbar.app"
PLIST="$APP_BUNDLE/Contents/Info.plist"
if [[ ! -f "$PLIST" ]]; then
  echo "Expected app bundle missing at $APP_BUNDLE" >&2
  exit 1
fi

echo "3. Patching Info.plist (LSUIElement, Retina, version)..."
PLIST_BUDDY="/usr/libexec/PlistBuddy"
set_plist() {
  local key="$1" type="$2" val="$3"
  "$PLIST_BUDDY" -c "Set :$key $val" "$PLIST" 2>/dev/null || "$PLIST_BUDDY" -c "Add :$key $type $val" "$PLIST"
}
set_plist "LSUIElement" "bool" "true"
set_plist "NSHighResolutionCapable" "bool" "true"
set_plist "CFBundleShortVersionString" "string" "$VERSION"
set_plist "CFBundleVersion" "string" "$VERSION"
set_plist "NSAppleEventsUsageDescription" "string" "Deskbar uses System Events to toggle macOS Light/Dark mode and update your desktop wallpaper."

if [[ "$SKIP_DMG" -eq 0 ]]; then
  DMG_PATH="$ROOT/dist/Deskbar-${VERSION}-macOS-${ARCH}.dmg"
  DMG_STAGE="$(mktemp -d "${TMPDIR:-/tmp}/deskbar-dmg.XXXXXX")"
  cp -R "$APP_BUNDLE" "$DMG_STAGE/Deskbar.app"
  ln -s /Applications "$DMG_STAGE/Applications"
  rm -f "$DMG_PATH"
  echo "4. Creating $DMG_PATH..."
  hdiutil create -volname "Deskbar" -srcfolder "$DMG_STAGE" -ov -format UDZO "$DMG_PATH"
  SUMS_PATH="$ROOT/dist/SHA256SUMS-macOS.txt"
  shasum -a 256 "$DMG_PATH" > "$SUMS_PATH"
  echo "5. Wrote checksums: $SUMS_PATH"
fi

echo "Done: $APP_BUNDLE"
