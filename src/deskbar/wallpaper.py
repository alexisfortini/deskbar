from __future__ import annotations

import ctypes
import gc
import math
import pathlib
import subprocess
import sys
import time
from typing import List, Tuple

from .rgb_engine import sample_palette

SPI_SETDESKWALLPAPER = 0x0014
SPI_GETDESKWALLPAPER = 0x0073
SPIF_UPDATEINIFILE = 0x01
SPIF_SENDWININICHANGE = 0x02

WALLPAPER_DIR = pathlib.Path.home() / ".deskbar_wallpapers"


def _apply_macos_wallpaper(path: pathlib.Path) -> bool:
    script = (
        "on run argv\n"
        "  set imgFile to POSIX file (item 1 of argv)\n"
        '  tell application "System Events"\n'
        "    tell every desktop to set picture to imgFile\n"
        "  end tell\n"
        "end run"
    )
    try:
        res = subprocess.run(
            ["osascript", "-e", script, str(path)],
            capture_output=True,
            timeout=10,
        )
        return res.returncode == 0
    except Exception:
        return False


class WallpaperManager:
    """Zero-RAM 4K procedural and custom wallpaper manager."""

    def get_current_wallpaper(self) -> str:
        """Return the current desktop wallpaper path without allocating images."""
        if sys.platform == "darwin":
            try:
                res = subprocess.run(
                    ["osascript", "-e", 'tell application "System Events" to get picture of desktop 1'],
                    capture_output=True,
                    text=True,
                    timeout=5,
                )
                if res.returncode != 0:
                    return ""
                out = res.stdout.strip()
                return "" if not out or out.lower() == "missing value" else out
            except Exception:
                return ""
        if sys.platform != "win32":
            return ""
        try:
            buf = ctypes.create_unicode_buffer(260)
            ctypes.windll.user32.SystemParametersInfoW.argtypes = [
                ctypes.c_uint,
                ctypes.c_uint,
                ctypes.c_void_p,
                ctypes.c_uint,
            ]
            ctypes.windll.user32.SystemParametersInfoW.restype = ctypes.c_int
            ok = ctypes.windll.user32.SystemParametersInfoW(SPI_GETDESKWALLPAPER, 260, buf, 0)
            return buf.value.strip() if ok else ""
        except Exception:
            return ""

    def restore_wallpaper(self, image_path: pathlib.Path | str) -> bool:
        """Restore a previous wallpaper directly when the OS supports its format natively."""
        source = pathlib.Path(image_path).resolve(strict=True)
        if sys.platform == "darwin":
            return _apply_macos_wallpaper(source)
        if source.suffix.lower() in {".bmp", ".jpg", ".jpeg", ".png"}:
            ctypes.windll.user32.SystemParametersInfoW.argtypes = [
                ctypes.c_uint,
                ctypes.c_uint,
                ctypes.c_wchar_p,
                ctypes.c_uint,
            ]
            ctypes.windll.user32.SystemParametersInfoW.restype = ctypes.c_int
            res = ctypes.windll.user32.SystemParametersInfoW(
                SPI_SETDESKWALLPAPER,
                0,
                str(source),
                SPIF_UPDATEINIFILE | SPIF_SENDWININICHANGE,
            )
            return bool(res)
        return self.set_wallpaper_file(source)

    def set_wallpaper_file(self, image_path: pathlib.Path | str) -> bool:
        from PIL import Image

        source = pathlib.Path(image_path).resolve(strict=True)
        WALLPAPER_DIR.mkdir(parents=True, exist_ok=True)
        if sys.platform == "darwin":
            # Write a fresh timestamped PNG so macOS refreshes instead of serving a cached path.
            for old in WALLPAPER_DIR.glob("deskbar_custom_*.png"):
                try:
                    old.unlink()
                except OSError:
                    pass
            out = WALLPAPER_DIR / f"deskbar_custom_{int(time.time() * 1000)}.png"
            with Image.open(source) as image:
                image.convert("RGB").save(out, "PNG")
            return _apply_macos_wallpaper(out)
        # Decode formats such as WebP and write a Windows-supported BMP.
        p = str(WALLPAPER_DIR / "deskbar_custom.bmp")
        with Image.open(source) as image:
            image.convert("RGB").save(p, "BMP")
        ctypes.windll.user32.SystemParametersInfoW.argtypes = [ctypes.c_uint, ctypes.c_uint, ctypes.c_wchar_p, ctypes.c_uint]
        ctypes.windll.user32.SystemParametersInfoW.restype = ctypes.c_int
        res = ctypes.windll.user32.SystemParametersInfoW(
            SPI_SETDESKWALLPAPER,
            0,
            p,
            SPIF_UPDATEINIFILE | SPIF_SENDWININICHANGE,
        )
        return bool(res)

    def generate_and_apply_palette_wallpaper(
        self,
        colors: List[Tuple[int, int, int]],
        style: str = "cyber_grid",
    ) -> pathlib.Path:
        """
        Generates a 3840x2160 4K dark futuristic wallpaper synced to the given RGB palette
        and applies it to the Windows desktop with 0 MB background footprint.
        """
        from PIL import Image, ImageDraw, ImageFilter

        WALLPAPER_DIR.mkdir(parents=True, exist_ok=True)
        if style not in {"cyber_grid", "prism_rings", "aurora_mesh", "solar_horizon"}:
            raise ValueError("Unknown wallpaper style")
        out_path = WALLPAPER_DIR / f"deskbar_sync_{style}.png"

        # Render base glow at 960x540 for ultra-fast smooth Gaussian blur, then composite 4K crisp geometry
        w_low, h_low = 960, 540
        base = Image.new("RGB", (w_low, h_low), (6, 8, 14))
        draw_low = ImageDraw.Draw(base)

        pal = colors if colors else [(0, 245, 255), (255, 0, 127), (123, 44, 191)]

        # Ambient aurora ribbons across the canvas
        for x in range(0, w_low, 4):
            u = x / float(w_low)
            r, g, b = sample_palette(pal, u * 0.65, 0.42)
            cy = int(h_low * (0.52 + 0.14 * math.sin(u * math.pi * 2.2)))
            draw_low.ellipse((x - 90, cy - 110, x + 90, cy + 110), fill=(r // 2, g // 2, b // 2))

        base = base.filter(ImageFilter.GaussianBlur(radius=48))
        img = base.resize((3840, 2160), Image.Resampling.BICUBIC)
        draw = ImageDraw.Draw(img)

        if style == "cyber_grid":
            # Horizon perspective grid + glowing center prism
            horizon_y = 1220
            c_main = sample_palette(pal, 0.15, 0.85)
            c_sec = sample_palette(pal, 0.65, 0.75)

            # Horizontal perspective lines
            for i in range(1, 22):
                t = (i / 21.0) ** 1.85
                y = int(horizon_y + t * (2160 - horizon_y))
                alpha = 0.15 + 0.45 * (i / 21.0)
                col = (int(c_main[0] * alpha), int(c_main[1] * alpha), int(c_main[2] * alpha))
                draw.line([(0, y), (3840, y)], fill=col, width=2)

            # Radial vanishing lines from center horizon
            cx = 1920
            for k in range(-18, 19):
                bx = cx + k * 240
                col = (int(c_sec[0] * 0.28), int(c_sec[1] * 0.28), int(c_sec[2] * 0.28))
                draw.line([(cx, horizon_y), (bx, 2160)], fill=col, width=2)

            # Horizon neon beam
            draw.line([(0, horizon_y), (3840, horizon_y)], fill=c_main, width=4)

        elif style == "prism_rings":
            cx, cy = 1920, 1080
            for idx, rad in enumerate([220, 340, 480, 640, 820]):
                col = sample_palette(pal, idx / 5.0, 0.75 - idx * 0.1)
                draw.ellipse((cx - rad, cy - rad, cx + rad, cy + rad), outline=col, width=3)

        elif style == "solar_horizon":
            for radius in range(460, 0, -3):
                col = sample_palette(pal, radius / 920, 0.8)
                draw.ellipse((1920-radius, 1120-radius, 1920+radius, 1120+radius), fill=col)
            draw.rectangle((0, 1120, 3840, 2160), fill=(9, 14, 24))
            draw.line((0, 1120, 3840, 1120), fill=sample_palette(pal, 0.2), width=3)

        img.save(out_path, "PNG")
        base.close()
        img.close()
        gc.collect()
        if not self.set_wallpaper_file(out_path):
            os_name = "macOS" if sys.platform == "darwin" else "Windows"
            raise OSError(f"{os_name} could not apply the wallpaper")
        gc.collect()
        return out_path
