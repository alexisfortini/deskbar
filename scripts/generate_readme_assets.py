"""Generate optimized showcase banners for README.md into docs/images/.

Usage:
    # Windows (enables real OpenGL 3.3 shader rendering)
    $env:QT_QPA_PLATFORM = "windows"
    .venv\\Scripts\\python.exe -B scripts\\generate_readme_assets.py

    # macOS
    .venv/bin/python -B scripts/generate_readme_assets.py
"""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

from PIL import Image, ImageDraw, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parent.parent
PREVIEWS_DIR = ROOT / "artifacts" / "previews"
OUT_DIR = ROOT / "docs" / "images"


def _load_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = (
        [
            "C:/Windows/Fonts/seguisb.ttf" if bold else "C:/Windows/Fonts/segoeui.ttf",
            "C:/Windows/Fonts/segoeuib.ttf",
            "/System/Library/Fonts/SFNS.ttf",
            "/System/Library/Fonts/Supplemental/Arial Bold.ttf" if bold else "/System/Library/Fonts/Supplemental/Arial.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        ]
    )
    for path in candidates:
        if Path(path).is_file():
            try:
                return ImageFont.truetype(path, size)
            except OSError:
                continue
    return ImageFont.load_default()


def _make_gradient_canvas(
    width: int,
    height: int,
    top_rgb: tuple[int, int, int],
    bottom_rgb: tuple[int, int, int],
    glows: list[tuple[float, float, float, tuple[int, int, int], float]],
) -> Image.Image:
    """Create a smooth vertical gradient background with soft radial light blooms."""
    base = Image.new("RGBA", (width, height), (*top_rgb, 255))
    draw = ImageDraw.Draw(base)
    denom = max(1, height - 1)
    for y in range(height):
        t = y / denom
        r = int(top_rgb[0] + (bottom_rgb[0] - top_rgb[0]) * t)
        g = int(top_rgb[1] + (bottom_rgb[1] - top_rgb[1]) * t)
        b = int(top_rgb[2] + (bottom_rgb[2] - top_rgb[2]) * t)
        draw.line([(0, y), (width, y)], fill=(r, g, b, 255))

    for gx, gy, rad_frac, color, alpha in glows:
        layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        ld = ImageDraw.Draw(layer)
        cx = int(width * gx)
        cy = int(height * gy)
        rad = int(max(width, height) * rad_frac)
        ld.ellipse((cx - rad, cy - rad, cx + rad, cy + rad), fill=(*color, int(255 * alpha)))
        layer = layer.filter(ImageFilter.GaussianBlur(radius=max(16, int(rad * 0.48))))
        base = Image.alpha_composite(base, layer)

    return base


def _rounded_mask(size: tuple[int, int], radius: int, scale: int = 2) -> Image.Image:
    w, h = size
    mask = Image.new("L", (w * scale, h * scale), 0)
    md = ImageDraw.Draw(mask)
    md.rounded_rectangle((0, 0, w * scale - 1, h * scale - 1), radius=radius * scale, fill=255)
    return mask.resize((w, h), Image.Resampling.LANCZOS)


def _paste_card(
    canvas: Image.Image,
    card: Image.Image,
    pos: tuple[int, int],
    *,
    radius: int = 16,
    shadow_alpha: int = 120,
    shadow_blur: int = 20,
    shadow_offset_y: int = 12,
    border_rgba: tuple[int, int, int, int] = (255, 255, 255, 34),
) -> None:
    x, y = pos
    w, h = card.size

    # Soft multi-layer drop shadow
    pad = shadow_blur * 2 + 16
    shadow_box = Image.new("RGBA", (w + pad * 2, h + pad * 2), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow_box)
    sd.rounded_rectangle(
        (pad, pad, pad + w - 1, pad + h - 1),
        radius=radius,
        fill=(0, 0, 0, shadow_alpha),
    )
    shadow_box = shadow_box.filter(ImageFilter.GaussianBlur(radius=shadow_blur))
    canvas.alpha_composite(shadow_box, (x - pad, y - pad + shadow_offset_y))

    # Rounded card image
    card_rgba = card.convert("RGBA")
    mask = _rounded_mask((w, h), radius=radius)
    rounded = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    rounded.paste(card_rgba, (0, 0), mask)

    # Crisp 1px perimeter highlight
    border_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    bd = ImageDraw.Draw(border_layer)
    bd.rounded_rectangle((0, 0, w - 1, h - 1), radius=radius, outline=border_rgba, width=1)
    rounded = Image.alpha_composite(rounded, border_layer)

    canvas.alpha_composite(rounded, (x, y))


def _ensure_ui_previews() -> None:
    env = os.environ.copy()
    env["QT_QPA_PLATFORM"] = "offscreen"
    print("Rendering UI previews via tests/preview_ui.py...")
    subprocess.run(
        [sys.executable, "-B", str(ROOT / "tests" / "preview_ui.py")],
        cwd=str(ROOT),
        env=env,
        check=True,
    )


def _build_hero_banner(mode: str, out_path: Path) -> None:
    is_dark = mode == "dark"
    panels = [
        ("Controls", PREVIEWS_DIR / f"controls-{mode}.png"),
        ("Performance", PREVIEWS_DIR / f"performance-{mode}.png"),
        ("Settings", PREVIEWS_DIR / f"settings-{mode}.png"),
    ]
    loaded = [(label, Image.open(path).convert("RGBA")) for label, path in panels]

    pw, ph = loaded[0][1].size
    gap = 34
    pad_x = 56
    pad_top = 66
    pad_bottom = 44
    width = pad_x * 2 + pw * 3 + gap * 2
    height = pad_top + ph + pad_bottom

    if is_dark:
        canvas = _make_gradient_canvas(
            width,
            height,
            top_rgb=(7, 10, 18),
            bottom_rgb=(17, 24, 39),
            glows=[
                (0.18, 0.22, 0.34, (14, 116, 244), 0.22),
                (0.52, 0.85, 0.36, (94, 106, 210), 0.16),
                (0.84, 0.26, 0.32, (16, 185, 129), 0.14),
            ],
        )
        label_color = (229, 234, 242, 230)
        border_rgba = (255, 255, 255, 36)
        shadow_alpha = 140
    else:
        canvas = _make_gradient_canvas(
            width,
            height,
            top_rgb=(229, 236, 245),
            bottom_rgb=(244, 247, 251),
            glows=[
                (0.20, 0.18, 0.35, (147, 197, 253), 0.32),
                (0.55, 0.88, 0.35, (196, 181, 253), 0.26),
                (0.84, 0.24, 0.32, (167, 243, 208), 0.25),
            ],
        )
        label_color = (30, 41, 59, 235)
        border_rgba = (15, 23, 42, 24)
        shadow_alpha = 48

    draw = ImageDraw.Draw(canvas)
    font = _load_font(17, bold=True)

    for idx, (label, img) in enumerate(loaded):
        x = pad_x + idx * (pw + gap)
        y = pad_top
        bbox = draw.textbbox((0, 0), label, font=font)
        tw = bbox[2] - bbox[0]
        th = bbox[3] - bbox[1]
        draw.text((x + (pw - tw) // 2, y - th - 18), label, font=font, fill=label_color)
        _paste_card(
            canvas,
            img,
            (x, y),
            radius=15,
            shadow_alpha=shadow_alpha,
            shadow_blur=20,
            shadow_offset_y=12,
            border_rgba=border_rgba,
        )
        img.close()

    canvas.convert("RGB").save(out_path, "PNG", optimize=True)
    size_kb = out_path.stat().st_size / 1024
    print(f"Wrote {out_path.relative_to(ROOT)} ({width}x{height}, {size_kb:.1f} KB)")


def _qimage_to_pil(qimg) -> Image.Image:
    from PySide6.QtGui import QImage

    rgb = qimg.convertToFormat(QImage.Format.Format_RGBA8888)
    w, h = rgb.width(), rgb.height()
    ptr = rgb.constBits()
    raw = bytes(ptr)
    return Image.frombytes("RGBA", (w, h), raw, "raw", "RGBA", rgb.bytesPerLine(), 1)


def _render_wallpaper_tiles(tile_w: int, tile_h: int) -> list[tuple[str, Image.Image]]:
    sys.path.insert(0, str(ROOT / "src"))
    from deskbar.wallpaper import render_software_wallpaper
    from deskbar.wallpaper_shaders import (
        STATIC_SIGNATURE_TIMES,
        WALLPAPER_PRESETS,
        ShaderWallpaperRenderer,
    )

    tiles: list[tuple[str, Image.Image]] = []
    renderer = ShaderWallpaperRenderer()
    used_gpu = False
    try:
        from PySide6.QtGui import QGuiApplication

        _app = QGuiApplication.instance() or QGuiApplication([])
        if renderer.ensure_initialized():
            used_gpu = True
            for slug, label, _eff in WALLPAPER_PRESETS:
                qimg = renderer.render_qimage(
                    slug,
                    tile_w,
                    tile_h,
                    time_sec=STATIC_SIGNATURE_TIMES[slug],
                    light_mode=0.0,
                )
                if qimg is not None and not qimg.isNull():
                    tiles.append((label, _qimage_to_pil(qimg)))
    except Exception as exc:
        print(f"OpenGL shader renderer unavailable ({exc}), using software rendering.")
    finally:
        renderer.cleanup()

    if len(tiles) != len(WALLPAPER_PRESETS):
        tiles.clear()
        used_gpu = False
        for slug, label, _eff in WALLPAPER_PRESETS:
            qimg = render_software_wallpaper(slug, tile_w, tile_h, [])
            tiles.append((label, _qimage_to_pil(qimg)))

    print(f"Rendered {len(tiles)} wallpaper tiles (backend={'OpenGL 3.3' if used_gpu else 'Qt software'}).")
    return tiles


def _build_wallpapers_showcase(out_path: Path) -> None:
    cols, rows = 3, 2
    tile_w, tile_h = 400, 225
    gap_x, gap_y = 24, 24
    pad_x, pad_top, pad_bottom = 44, 40, 40

    width = pad_x * 2 + tile_w * cols + gap_x * (cols - 1)
    height = pad_top + tile_h * rows + gap_y * (rows - 1) + pad_bottom

    canvas = _make_gradient_canvas(
        width,
        height,
        top_rgb=(7, 10, 18),
        bottom_rgb=(15, 22, 36),
        glows=[
            (0.14, 0.28, 0.30, (56, 189, 248), 0.14),
            (0.52, 0.50, 0.36, (139, 92, 246), 0.14),
            (0.86, 0.72, 0.30, (244, 63, 94), 0.12),
        ],
    )

    tiles = _render_wallpaper_tiles(tile_w * 2, tile_h * 2)
    pill_font = _load_font(15, bold=True)

    for idx, (label, img) in enumerate(tiles):
        r, c = divmod(idx, cols)
        x = pad_x + c * (tile_w + gap_x)
        y = pad_top + r * (tile_h + gap_y)

        # Downsample 2x supersampled GPU frame for ultra-crisp edges
        tile = img.resize((tile_w, tile_h), Image.Resampling.LANCZOS)
        img.close()

        # Subtle frosted pill caption in bottom-left corner
        overlay = Image.new("RGBA", (tile_w, tile_h), (0, 0, 0, 0))
        od = ImageDraw.Draw(overlay)
        bbox = od.textbbox((0, 0), label, font=pill_font)
        tw = bbox[2] - bbox[0]
        th = bbox[3] - bbox[1]
        pill_x, pill_y = 14, tile_h - th - 26
        pill_w, pill_h = tw + 24, th + 14
        od.rounded_rectangle(
            (pill_x, pill_y, pill_x + pill_w, pill_y + pill_h),
            radius=pill_h // 2,
            fill=(10, 14, 24, 178),
            outline=(255, 255, 255, 58),
            width=1,
        )
        od.text((pill_x + 12, pill_y + 5 - bbox[1]), label, font=pill_font, fill=(244, 246, 250, 245))
        tile = Image.alpha_composite(tile, overlay)

        _paste_card(
            canvas,
            tile,
            (x, y),
            radius=14,
            shadow_alpha=125,
            shadow_blur=16,
            shadow_offset_y=10,
            border_rgba=(255, 255, 255, 42),
        )
        tile.close()

    canvas.convert("RGB").save(out_path, "PNG", optimize=True)
    size_kb = out_path.stat().st_size / 1024
    print(f"Wrote {out_path.relative_to(ROOT)} ({width}x{height}, {size_kb:.1f} KB)")


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    _ensure_ui_previews()
    _build_hero_banner("dark", OUT_DIR / "hero-dark.png")
    _build_hero_banner("light", OUT_DIR / "hero-light.png")
    _build_wallpapers_showcase(OUT_DIR / "wallpapers-showcase.png")


if __name__ == "__main__":
    main()
