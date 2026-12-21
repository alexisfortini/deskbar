from __future__ import annotations

import ctypes
import gc
import math
import pathlib
import subprocess
import sys
import time
from typing import List, Tuple

from .rgb_engine import ECLIPSE_ROTATIONS_PER_SECOND, sample_palette, wallpaper_hue
from .wallpaper_shaders import (
    ORBIT_RINGS,
    STATIC_SIGNATURE_TIMES,
    WALLPAPER_PRESET_INDEX,
    WALLPAPER_PRESETS,
    normalize_wallpaper_style,
)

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
        style: str = "aurora",
        *,
        light_mode: bool = False,
        pre_rendered_image=None,
    ) -> pathlib.Path:
        """Apply a 4K GPU frame, or paint the preset in software if OpenGL is unavailable."""
        canonical = normalize_wallpaper_style(style)
        WALLPAPER_DIR.mkdir(parents=True, exist_ok=True)
        out_path = WALLPAPER_DIR / f"deskbar_sync_{canonical}.png"

        saved_gpu = False
        if pre_rendered_image is not None:
            try:
                from PySide6.QtCore import Qt
                from PySide6.QtGui import QImage

                img_qt = pre_rendered_image
                if img_qt.width() != 3840 or img_qt.height() != 2160:
                    img_qt = img_qt.scaled(
                        3840,
                        2160,
                        Qt.AspectRatioMode.IgnoreAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                if img_qt.format() != QImage.Format.Format_RGB888:
                    img_qt = img_qt.convertToFormat(QImage.Format.Format_RGB888)
                saved_gpu = bool(img_qt.save(str(out_path), "PNG"))
            except Exception:
                saved_gpu = False

        if not saved_gpu:
            image = render_software_wallpaper(canonical, 3840, 2160, colors, light_mode=light_mode)
            if not image.save(str(out_path), "PNG"):
                raise OSError(f"Could not save wallpaper to {out_path}")
            del image

        gc.collect()
        if not self.set_wallpaper_file(out_path):
            os_name = "macOS" if sys.platform == "darwin" else "Windows"
            raise OSError(f"{os_name} could not apply the wallpaper")
        gc.collect()
        return out_path


def render_software_wallpaper(
    canonical: str,
    width: int,
    height: int,
    colors: List[Tuple[int, int, int]],
    *,
    light_mode: bool = False,
):
    """Paint directly at the requested resolution, even on a worker without OpenGL."""
    from PySide6.QtGui import QImage, QPainter

    image = QImage(width, height, QImage.Format.Format_RGB32)
    with QPainter(image) as painter:
        paint_wallpaper(painter, width, height, canonical, colors, light_mode=light_mode)
    return image


def paint_wallpaper(
    painter,
    width: float,
    height: float,
    canonical: str,
    colors: List[Tuple[int, int, int]],
    *,
    light_mode: bool = False,
) -> None:
    """Draw the preset into the current clip, for either a tiny swatch or a 4K export."""
    from PySide6.QtCore import QPointF, QRectF, Qt
    from PySide6.QtGui import (
        QBrush, QColor, QConicalGradient, QLinearGradient, QPainter, QPainterPath,
        QPainterStateGuard, QPen, QRadialGradient,
    )

    # Work in design coordinates. Qt rasterizes curves at the actual device resolution.
    frame = QRectF(0, 0, 1600, 900)
    if width <= 0 or height <= 0:
        return
    small = width < 320 or height < 120
    circle_scale = 1600 * height / (900 * width)
    effect = WALLPAPER_PRESETS[WALLPAPER_PRESET_INDEX[canonical]][2]
    seconds = STATIC_SIGNATURE_TIMES[canonical]
    base_hue = wallpaper_hue(effect, seconds)

    def pigment(offset, saturation=0.87, value=0.96, alpha=1.0):
        hue = (base_hue + offset) % 1
        shade = QColor.fromHsvF(hue, saturation, value, alpha)
        if colors:
            # Let the lighting palette tint the midtones without flattening shadows and glints.
            weight = 0.22 * (1 - abs(2 * shade.lightnessF() - 1))
            target = sample_palette(colors, hue)
            rgb = [round(a + weight * (b - a)) for a, b in zip(shade.getRgb(), target)]
            shade.setRgb(*rgb, shade.alpha())
        return shade

    def illuminate(a, b, power, foil, white):
        bg = (240, 242, 252) if light_mode else (3, 4, 12)
        gain = 0.85 if light_mode else 1
        offset = white * 255 - (gain * 255 * (power + foil) if light_mode else 0)
        return QColor(*(min(255, max(0, round(v + gain * (power * x + foil * y) + offset)))
                        for v, x, y in zip(bg, a.getRgb(), b.getRgb())))

    def trace(path, brush, thickness, alpha=1.0):
        painter.setOpacity(alpha)
        painter.strokePath(path, QPen(brush, thickness, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.setOpacity(1)

    def node(x, y, hue, radius):
        glow = QRadialGradient(x, y, radius)
        glow.setColorAt(0, pigment(hue, 0.86, 0.62) if light_mode else QColor("#ffffff"))
        glow.setColorAt(0.11, pigment(hue, 0.90 if light_mode else 0.04))
        glow.setColorAt(0.15, pigment(hue, alpha=0.83))
        glow.setColorAt(0.34, pigment(hue, alpha=0.33))
        glow.setColorAt(0.60, pigment(hue, alpha=0.12))
        glow.setColorAt(1, pigment(hue, alpha=0))
        painter.fillRect(QRectF(x - radius, y - radius, 2 * radius, 2 * radius), glow)

    with QPainterStateGuard(painter):
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.scale(width / 1600, height / 900)
        painter.setClipRect(frame, Qt.ClipOperation.IntersectClip)
        backdrop = QRadialGradient(864, 430, 830)
        tint = {"orbit": 0.56, "starlight": 0.10}.get(canonical, 0)
        backdrop.setColorAt(0, pigment(tint, 0.10, 1) if light_mode else pigment(tint, 0.57, 0.105))
        backdrop.setColorAt(1, QColor("#fafbff" if light_mode else "#030510"))
        painter.fillRect(frame, backdrop)

        if canonical == "spectrum":
            # Paint each satin fold from its shadow up to the lip. A gradient
            # along the fold carries the color through its reflection.
            s = 0.046 * seconds
            painter.translate(800, 450)
            painter.rotate(math.degrees(-0.78 + 0.128 * math.sin(s)))
            painter.translate(-85.5 * math.cos(0.83 * s), 0)
            base = QLinearGradient(-480, -480, 480, 480)
            for i in range(13):
                hue = (i / 12 - 0.5) * 0.56
                base.setColorAt(i / 12, pigment(hue, 0.19, 1) if light_mode else pigment(hue, 0.89, 0.21))
            painter.fillRect(QRectF(-1100, -1100, 2200, 2200), base)
            spans = 6 if small else 26
            points = spans * 4
            steps = 8 if small else min(225, max(80, int(height / 9)))
            for k in (2.5, 1.5, 0.5, -0.5, -1.5, -2.5):
                fold, twin = QPainterPath(), QPainterPath()
                light = QLinearGradient(-1080, 0, 1080, 0)
                samples = []
                for i in range(points + 1):
                    x = 2.4 * (i / points - 0.5)
                    y = 0.163 * math.sin(3.72 * x + 0.74 * math.sin(s)) - 0.04 + 0.228 * k
                    y += 0.085 * math.sin(4.18 * x + k * 0.82 + s * 0.86) + 0.122 * math.cos(3.5 * x + 1.3 * k - 0.64 * s)
                    shift = 0.026 + 0.021 * math.sin(3.4 * x + k + s * 0.68)
                    for path, v in ((fold, y), (twin, y - shift)):
                        (path.lineTo if i else path.moveTo)(x * 900, v * 900)
                    if i % 4 == 0:
                        hue = 0.255 * x + 0.271 * y + 0.033 * k + 0.058 * math.sin(x * 3.3 + 0.94 * k + s * 0.38)
                        rim = hue + 0.129 + 0.059 * math.cos(3.6 * x - s)
                        key = 0.48 + 0.52 * math.cos(3.43 * x - 1.75 * k + s * 1.12)
                        light.setColorAt(i / points, pigment(rim, 0.33, 1, 0.11 + 0.47 * key))
                        samples.append((hue, rim, key, shift, 0.094 + 0.07 * math.sin(2.8 * x + s + k)))
                far = fold.toReversed()
                for j in range(steps - 1, -1, -1):
                    depth = 0.68 * (j / steps)**2
                    far_depth = 0.68 * ((j + 1) / steps)**2
                    strip = fold.translated(0, -900 * depth)
                    strip.connectPath(far.translated(0, -900 * far_depth - 2400 / height))
                    satin = QLinearGradient(-1080, 0, 1080, 0)
                    for i, (hue, rim, key, shift, focus) in enumerate(samples):
                        reflection = math.exp(-((depth - focus) * 8.4)**2)
                        energy = (0.17 + 0.57 * key) * math.exp(-depth * 7.7) + (0.053 + 0.32 * key) * reflection
                        foil = math.exp(-(depth * 56)**2) * (0.22 + 0.34 * key)
                        foil += 0.14 * math.exp(-((depth - 0.012) * 98)**2)
                        glint = 0.083 * reflection * key + 0.16 * foil
                        if not small:
                            foil += 0.125 * key * math.sin(depth * 314 + k)**2 * math.exp(-((depth - shift) * 18)**2)
                        color = illuminate(pigment(hue - 0.511 * depth), pigment(rim - 0.271 * depth),
                                           0.035 + energy * 0.85, foil, glint)
                        satin.setColorAt(i / spans, color)
                    painter.fillPath(strip, QBrush(satin))
                if not small:
                    trace(twin, QBrush(light), 1.97, 0.41)
                trace(fold, QBrush(light), 9 if small else 1.91)

        elif canonical == "aurora":
            # Each column integrates the light through a different depth of the curtain.
            curtain = QLinearGradient()
            step = 16 if small else 1600 / width
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            painter.shear(-0.125, 0)
            for layer in (2, 1, 0):
                for i in range(math.ceil(1720 / step)):
                    x = i * step
                    u = (x - 893) / 900
                    y = 562 - 189 * u - 147 * math.sin(4.4 * u + 0.73 * layer) - 106 * layer
                    y -= 67 * math.cos(8.2 * u - 0.94 * layer)
                    rays = 0.24 * math.cos(u * 17) + 0.09 * math.sin(44 * u) + 0.045 * math.sin(205 * u)
                    h = 674 + 114 * math.cos(u * 11)
                    power = (0.77 + rays) * math.exp(-((u + 0.21 - 0.21 * layer) * 2.0)**2) * (1 - 0.25 * layer)
                    if power < 0.005 and not small:
                        continue
                    painter.setOpacity(min(1.0, power))
                    hue = 0.12 * layer - 0.09 + 0.27 * u
                    curtain.setStart(x, y - h * 0.8)
                    curtain.setFinalStop(x, y + h * 0.2)
                    if not small or i % 5 == 0:
                        for v, opacity in ((0, 0), (0.41, 0.26), (0.76, 0.85), (0.82, 0.24), (1, 0)):
                            curtain.setColorAt(v, pigment(hue + (0.80 - v) * 0.29, alpha=opacity))
                        curtain.setColorAt(0.79, pigment(hue))
                        curtain.setColorAt(0.796, pigment(hue, 0.35))
                        curtain.setColorAt(0.80, pigment(hue, alpha=0.72))
                    painter.fillRect(QRectF(x, y - h * 0.8, step, h), curtain)

        elif canonical == "eclipse":
            painter.translate(800 + 40.5 * circle_scale, 450)
            painter.scale(circle_scale, 1)
            phase = math.tau * seconds * ECLIPSE_ROTATIONS_PER_SECOND
            radius = 0.304 * 900
            origin = QPointF(0, 0)
            source = QPointF(radius * math.cos(phase), -radius * math.sin(phase))
            rim = QConicalGradient(origin, math.degrees(phase % math.tau))
            refraction = QConicalGradient(rim)
            rays = []
            count = 16 if small else 88
            for i in range(count + 1):
                angle = math.tau * i / count
                x, y = math.cos(angle), math.sin(angle)
                arc = (0.5 + 0.5 * x)**4
                back = (0.5 - 0.5 * x)**7
                beam = 0.65 + 0.24 * math.cos(14 * y + 0.07 * seconds) + 0.11 * math.cos(22 * y - 0.13 * seconds)
                hue = 0.095 * y + 0.225 * back
                rim.setColorAt(i / count, pigment(hue, 0.45 - 0.44 * arc, 1, min(1, 0.31 + arc + 0.54 * back)))
                refraction.setColorAt(i / count, pigment(hue, alpha=0.64 * (1 - abs(x))**2))
                rays.append((arc, back, beam, y, pigment(0.095 * y), pigment(0.225 + 0.088 * y)))

            # Sample more tightly near the limb, where the corona falls off fastest.
            steps = 8 if small else min(184, max(72, int(height / 6)))
            for j in range(steps, 0, -1):
                d = 0.65 * (j / steps)**2
                outer = radius + d * 900
                inner = radius + 585 * ((j - 1) / steps)**2
                ring = QPainterPath()
                ring.addEllipse(origin, outer + 1100 / height, outer + 1100 / height)
                ring.addEllipse(origin, inner, inner)
                colors_at_radius = QConicalGradient(origin, math.degrees(phase % math.tau))
                blaze = math.exp(-d * 7.8)
                spread = 0.64 * math.exp(-d * 28) + 0.37 * math.exp(-(d * 11)**2)
                for i, (arc, back, beam, y, core, remote) in enumerate(rays):
                    fringe = pigment(-0.18 + 0.12 * y + 0.42 * d)
                    a = (0.11 + 0.61 * beam * arc) * blaze
                    b = arc * spread
                    c = back * (0.38 * blaze + 0.55 * math.exp(-(d * 57)**2))
                    rgb = [a * f + b * k + c * r for f, k, r in zip(fringe.getRgb()[:3], core.getRgb(), remote.getRgb())]
                    if light_mode:
                        rgb = [max(0, round(251 + 0.81 * v - max(rgb))) for v in rgb]
                    else:
                        rgb = [min(255, round(v + bg)) for v, bg in zip(rgb, (3, 5, 13))]
                    colors_at_radius.setColorAt(i / count, QColor(*rgb))
                painter.fillPath(ring, QBrush(colors_at_radius))

            disk = QRadialGradient(source, radius * 0.91)
            disk.setColorAt(0, pigment(-0.18, 0.18, 1) if light_mode else pigment(-0.18, 0.7, 0.17))
            disk.setColorAt(1, QColor("#f8faff" if light_mode else "#020308"))
            painter.setBrush(disk)
            painter.drawEllipse(origin, radius, radius)
            edge = QPainterPath()
            edge.addEllipse(origin, radius, radius)
            trace(edge, QBrush(rim), 17 if small else 6, 0.45)
            trace(edge, QBrush(rim), 13 if small else 2.6)
            if not small:
                caustic = QPainterPath()
                caustic.addEllipse(source * 0.056, radius + 15, radius + 15)
                trace(caustic, QBrush(refraction), 1.65)

            painter.translate(source)
            flare = QRadialGradient(origin, 160)
            for at, intensity in ((0, 1), (0.055, 0.94), (0.16, 0.46), (0.38, 0.14), (1, 0)):
                flare.setColorAt(at, pigment(0, min(0.64, 2 * at), 1, intensity))
            painter.setBrush(flare)
            painter.drawEllipse(origin, 160, 160)
            streak = QLinearGradient(-580, 0, 580, 0)
            for at, alpha in ((0, 0), (0.5, 0.8), (1, 0)):
                streak.setColorAt(at, pigment(0, 0.17, 1, alpha))
            painter.fillRect(QRectF(-580, -1, 1160, 2), streak)

        elif canonical == "orbit":
            painter.translate(831.5, 450)
            stars = []
            for i, (major, minor, rotation, phase, hue) in enumerate(ORBIT_RINGS):
                a, b = major * 900, minor * 900
                with QPainterStateGuard(painter):
                    painter.rotate(-math.degrees(rotation))
                    orbit = QPainterPath()
                    orbit.addEllipse(QPointF(0, 0), a, b)
                    # Project the wake onto the orbit normal, so its brightness
                    # follows angular distance even on the most tilted planes.
                    c, s = math.cos(phase), math.sin(phase)
                    normal = QPointF(c / a, -s / b)
                    end = normal / QPointF.dotProduct(normal, normal)
                    color = QLinearGradient(end, -end)
                    for j in range(11):
                        u = j / 10
                        power = 0.22 + 0.74 * (1 - u)**6 + 0.09 * math.cos(0.83 * i)
                        color.setColorAt(u, pigment(hue - 0.162 * u * c, alpha=min(1, power)))
                    wire = QBrush(color)
                    if not small:
                        for stroke in range(4, 32, 4):
                            trace(orbit, wire, stroke, 0.04 * math.exp(-((stroke - 12) / 12)**2))
                    trace(orbit, wire, 15 if small else 2.17)
                    near = 0.5 + 0.5 * s * math.sqrt(1 - (b / a)**2)
                    size = (0.0054 + 0.0021 * math.cos(1.54 * i)) * (0.80 + 0.46 * near)
                    stars.append((rotation, a * c, -b * s, hue, 7200 * size))
            for rotation, x, y, hue, radius in stars:
                with QPainterStateGuard(painter):
                    painter.rotate(-math.degrees(rotation))
                    node(x, y, hue, radius * (3 if small else 1))

        elif canonical == "prism":
            from PySide6.QtGui import QPolygonF, QTransform

            s = 0.053 * seconds
            painter.translate(800, 450)
            painter.rotate(math.degrees(-0.235 + 0.081 * math.sin(s)))
            painter.scale(900, -900)

            def polygon(*vertices):
                path = QPainterPath()
                path.addPolygon(QPolygonF(vertices))
                path.closeSubpath()
                return path

            def glass(x, y, angle, scale, phase, hue, hit_y):
                transform = QTransform().translate(x, y).rotateRadians(angle).scale(scale, scale)
                depth = QPointF(0.121 + 0.028 * math.sin(phase * 0.9), -0.079 + 0.022 * math.cos(phase * 0.73))
                top, left, right = QPointF(0, 0.378), QPointF(-0.378, -0.276), QPointF(0.378, -0.276)
                face = polygon(top, left, right)
                rim = QBrush(pigment(hue, 0.76 if light_mode else 0.18, alpha=0.76))
                with QPainterStateGuard(painter):
                    painter.setTransform(transform, True)
                    glow = QRadialGradient(0, 0, 0.59)
                    glow.setColorAt(0, pigment(hue, alpha=0.19))
                    glow.setColorAt(1, pigment(hue, alpha=0))
                    painter.fillRect(QRectF(-0.6, -0.6, 1.2, 1.2), glow)
                    # The two visible side faces carry thin, parallel reflections.
                    for start, normal in ((top, QPointF(0.866, 0.5)), (left, QPointF(0, -1))):
                        cut = polygon(start, start + depth, right + depth, right)
                        side = QLinearGradient(start, start + normal * QPointF.dotProduct(normal, depth))
                        for u, power in ((0, 0.58), (0.12, 0.24), (0.21, 0.15), (0.29, 0.52), (0.39, 0.12),
                                         (0.57, 0.14), (0.69, 0.49), (0.77, 0.24), (0.94, 0.35), (1, 0.14)):
                            tint = hue + (0.14 if u < 0.4 else -0.13) + normal.y() * 0.08
                            side.setColorAt(u, illuminate(pigment(tint), pigment(hue), power, 0.04, 0.03))
                        painter.fillPath(cut, QBrush(side))
                        trace(cut, rim, 0.008 if small else 0.0018)
                    pane = QLinearGradient(-0.34, -0.09, 0.30, -0.19)
                    for u, alpha in ((0, 0.31), (0.18, 0.12), (0.34, 0.04), (0.82, 0.08), (1, 0.43)):
                        pane.setColorAt(u, pigment(hue - 0.24 + 0.30 * u, alpha=alpha))
                    painter.fillPath(face, QBrush(pane))
                    sheen = QLinearGradient(0, 0.33, -0.22, -0.18)
                    for u, alpha in ((0, 0.04), (0.31, 0.18), (0.312, 0), (0.74, 0), (1, 0.15)):
                        sheen.setColorAt(u, pigment(hue - 0.17, alpha=alpha))
                    painter.fillPath(face, QBrush(sheen))
                    trace(face.translated(depth), rim, 0.008 if small else 0.002, 0.58)
                    trace(face, rim, 0.011 if small else 0.0027)
                # Project each hit and the slope of its enclosing glass face.
                crossings = []
                for side in ((-1, 1) if scale > 0 else (1, -1)):
                    hit = QPointF(side * (0.378 - hit_y) * 0.57735, hit_y)
                    tangent = transform.map(QPointF(-side * 0.57735, 1)) - QPointF(x, y)
                    crossings.append((transform.map(hit + depth * 0.26), tangent / tangent.y()))
                return crossings

            left = glass(-0.333, 0.036 + 0.029 * math.sin(s), -0.16 + 0.13 * math.cos(s),
                         0.90, s, -0.09, 0.101 + 0.046 * math.sin(1.12 * s))
            right = glass(0.346, -0.039 + 0.041 * math.cos(s), -0.024 + 0.12 * math.sin(0.82 * s),
                          -0.79, s + 1.7, 0.024, 0.060 + 0.039 * math.cos(1.23 * s))
            hits, slopes = zip(*(left + right))

            # Carry each color continuously through all four sloped interfaces.
            points = [hits[0] - QPointF(1, 0.29), *hits, hits[-1] + QPointF(1, 0.178)]
            widths = [QPointF(0, 0.005), *(v * w for v, w in zip(slopes, (0.005, 0.024, 0.077, 0.016))),
                      QPointF(0, 0.426)]
            mode = QPainter.CompositionMode
            painter.setCompositionMode(mode.CompositionMode_Multiply if light_mode else mode.CompositionMode_Plus)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            steps = 42 if small else max(200, int(height * 0.46))
            last = [p - v * 1.45 for p, v in zip(points, widths)]
            for i in range(1, steps + 1):
                f = 2.9 * i / steps - 1.45
                current = [p + v * f for p, v in zip(points, widths)]
                power = 0.61 * math.exp(-(f * 1.28)**2) + 0.16 * math.exp(-(f * 3.7)**2)
                power *= min(1, (1.45 - abs(f)) / 0.45)
                for stripe, breadth, intensity in ((-0.71, 0.046, 0.36), (0.59, 0.04, 0.29), (0.44, 0.018, 0.24)):
                    power += intensity * math.exp(-((f - stripe) / breadth)**2)
                ray = QLinearGradient(hits[0], QPointF(points[-1].x(), hits[0].y()))
                ray.setColorAt(0, pigment(0, 0.19, 1, power * 0.37))
                for p in (hits[1], hits[3], points[-1]):
                    u = (p.x() - hits[0].x()) / (points[-1].x() - hits[0].x())
                    ray.setColorAt(u, pigment(0.11 * p.x() - f * 0.31, 0.96, 1, power))
                painter.fillPath(polygon(*last, *reversed(current)), QBrush(ray))
                last = current
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            beam = QPainterPath(points[0])
            beam.lineTo(hits[0])
            beam.lineTo(hits[1])
            trace(beam, QBrush(pigment(0, 0.76 if light_mode else 0.12)), 0.012 if small else 0.0016)
            for p in hits:
                flare = QRadialGradient(p, 0.16)
                hue = 0.39 * p.x()
                flare.setColorAt(0, pigment(hue, 0.94 if light_mode else 0.04, 1))
                for u, alpha in ((0.09, 0.6), (0.32, 0.33), (0.6, 0.1), (1, 0)):
                    flare.setColorAt(u, pigment(hue, alpha=alpha))
                painter.setBrush(flare)
                painter.drawEllipse(p, 0.16, 0.16)

        else:  # starlight
            from random import Random

            # Sample the same sinuous band as the shader. Repeatable seeds keep
            # the pin lights fixed across repaints and export resolutions.
            painter.translate(800, 450)
            painter.rotate(math.degrees(-0.36 + 0.065 * math.sin(0.041 * seconds)))
            drift = 0.054 * math.sin(0.077 * seconds)

            def position(x, y):
                y += 0.116 * math.sin(x * 4.4 + 0.076 * seconds)
                y -= 0.052 * math.sin(x * 6.75 - 0.061 * seconds)
                return QPointF((x - drift) * 900, -y * 900)

            for i in range(-6, 7):
                x = i / 12
                center = position(x, 0)
                glow = QRadialGradient(center, 153)
                glow.setColorAt(0, pigment(x * 0.51, alpha=0.09 * math.exp(-(x * 2.4)**2)))
                glow.setColorAt(1, pigment(x * 0.51, alpha=0))
                painter.setBrush(glow)
                painter.drawEllipse(center, 153, 153)

            counts = (37, 28, 19, 12) if small else (6400, 1720, 330, 90)
            for layer, count in enumerate(counts):
                rng = Random(581 + layer)
                for _ in range(count):
                    x, y = rng.uniform(-1, 1), rng.gauss(0, 0.15)
                    p = position(x, y)
                    hue = 0.51 * x + 0.48 * y + rng.uniform(-0.09, 0.09)
                    band = math.hypot(x * 0.67, y * 2.5)
                    fade = math.exp(-(band * (4 - layer * 0.62))**2)
                    power = rng.uniform(0.18, 2.08) * (0.052 + fade)
                    size = 0.68 * 1.59**layer * (6 if small else 1) * rng.uniform(0.54, 1.29)
                    painter.setOpacity(min(1, power))
                    if layer >= 2:
                        node(p.x(), p.y(), hue, 5.5 * size)
                    else:
                        painter.setBrush(pigment(hue, 0.88 if light_mode else 0.64))
                        painter.drawEllipse(p, size, size)
