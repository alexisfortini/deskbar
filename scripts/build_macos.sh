#!/usr/bin/env bash
set -euo pipefail

SKIP_DMG=0
SIGN_IDENTITY=""
NOTARY_PROFILE=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --skip-dmg)
      SKIP_DMG=1
      shift
      ;;
    --sign)
      SIGN_IDENTITY="${2:-}"
      if [[ -z "$SIGN_IDENTITY" ]]; then
        echo "--sign requires a codesign identity string." >&2
        exit 2
      fi
      shift 2
      ;;
    --notarize)
      NOTARY_PROFILE="${2:-}"
      if [[ -z "$NOTARY_PROFILE" ]]; then
        echo "--notarize requires a notarytool keychain profile name." >&2
        exit 2
      fi
      shift 2
      ;;
    *)
      echo "Unknown option: $1" >&2
      exit 2
      ;;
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
  --exclude-module PySide6.QtWebEngineCore \
  --exclude-module PySide6.QtWebEngineWidgets \
  --exclude-module PySide6.QtWebEngineQuick \
  --exclude-module PySide6.QtPdf \
  --exclude-module PySide6.QtPdfWidgets \
  --exclude-module PySide6.Qt3DCore \
  --exclude-module PySide6.Qt3DRender \
  --exclude-module PySide6.QtQuick \
  --exclude-module PySide6.QtQml \
  --exclude-module PySide6.QtMultimedia \
  --exclude-module PySide6.QtCharts \
  --exclude-module PySide6.QtSql \
  --exclude-module PySide6.QtOpenGLWidgets \
  --exclude-module PySide6.QtDesigner \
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

if [[ -n "$SIGN_IDENTITY" ]]; then
  echo "4. Signing Deskbar.app with Developer ID '$SIGN_IDENTITY'..."
  codesign --force --deep --options runtime --timestamp --sign "$SIGN_IDENTITY" "$APP_BUNDLE"
else
  echo "4. Applying ad-hoc local signature to Deskbar.app..."
  codesign --force --deep --sign - "$APP_BUNDLE"
fi
codesign --verify --deep --strict "$APP_BUNDLE"

if [[ "$SKIP_DMG" -eq 0 ]]; then
  DMG_PATH="$ROOT/dist/Deskbar-${VERSION}-macOS-${ARCH}.dmg"
  DMG_STAGE="$(mktemp -d "${TMPDIR:-/tmp}/deskbar-dmg.XXXXXX")"
  cp -R "$APP_BUNDLE" "$DMG_STAGE/Deskbar.app"
  ln -s /Applications "$DMG_STAGE/Applications"
  rm -f "$DMG_PATH"
  echo "5. Creating $DMG_PATH..."
  hdiutil create -volname "Deskbar" -srcfolder "$DMG_STAGE" -ov -format UDZO "$DMG_PATH"
  if [[ -n "$NOTARY_PROFILE" ]]; then
    echo "6. Notarizing and stapling $DMG_PATH..."
    xcrun notarytool submit "$DMG_PATH" --keychain-profile "$NOTARY_PROFILE" --wait
    xcrun stapler staple "$DMG_PATH"
  fi
  SUMS_PATH="$ROOT/dist/SHA256SUMS-macOS.txt"
  (cd "$ROOT/dist" && shasum -a 256 "$(basename "$DMG_PATH")") > "$SUMS_PATH"
  echo "7. Wrote checksums: $SUMS_PATH"
fi

echo "Done: $APP_BUNDLE"
