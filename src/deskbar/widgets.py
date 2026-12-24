"""Compact custom widgets, vector glyphs, and micro-animations for Deskbar."""
from __future__ import annotations

from collections import deque
import math
import time

from PySide6.QtCore import QObject, QPointF, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QConicalGradient, QFont, QFontMetrics, QIcon, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap, QRadialGradient
from PySide6.QtWidgets import QAbstractButton, QComboBox, QHBoxLayout, QProgressBar, QPushButton, QSlider, QStyle, QStyleOptionSlider, QWidget

from .theme import ACCENT_PRESETS, animations_enabled, tokens
from .wallpaper import paint_wallpaper
from .wallpaper_shaders import normalize_wallpaper_style


def project_momentum(velocity_per_sec: float, deceleration_rate: float = 0.996) -> float:
    """Apple exponential-decay projection for gesture momentum."""
    rate = max(0.5, min(0.9999, float(deceleration_rate)))
    return (float(velocity_per_sec) / 1000.0) * rate / (1.0 - rate)


class SpringValue(QObject):
    """Interruptible, velocity-preserving critically damped spring (damping=1.0)."""

    value_changed = Signal(float)
    finished = Signal()

    def __init__(self, initial: float = 0.0, response: float = 0.28, parent=None, epsilon: float = 0.001):
        super().__init__(parent)
        self.value = float(initial)
        self.target = float(initial)
        self.velocity = 0.0
        self.response = max(0.05, float(response))
        self.epsilon = max(1e-5, float(epsilon))
        self._last_t = 0.0
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._tick)

    def is_running(self) -> bool:
        return self._timer.isActive()

    def snap(self, value: float) -> None:
        self._timer.stop()
        v = float(value)
        self.value = v
        self.target = v
        self.velocity = 0.0
        self.value_changed.emit(self.value)

    def set_target(self, target: float, *, animate: bool = True, velocity: float | None = None) -> None:
        t = float(target)
        if not animate or not animations_enabled():
            self._timer.stop()
            self.value = t
            self.target = t
            self.velocity = 0.0
            self.value_changed.emit(self.value)
            self.finished.emit()
            return
        self.target = t
        if velocity is not None:
            self.velocity = float(velocity)
        vel_eps = max(self.epsilon * 10.0, 0.02)
        if abs(self.value - self.target) <= self.epsilon and abs(self.velocity) <= vel_eps:
            self._timer.stop()
            self.value = t
            self.velocity = 0.0
            self.value_changed.emit(self.value)
            self.finished.emit()
            return
        if not self._timer.isActive():
            self._last_t = time.monotonic()
            self._timer.start()

    def step(self, dt: float) -> bool:
        """Advance the analytical critically damped spring by dt seconds. Returns True when settled."""
        dt = max(0.0001, min(0.05, float(dt)))
        omega = 2.0 * math.pi / max(0.05, self.response)
        x0 = self.value - self.target
        v0 = self.velocity
        e = math.exp(-omega * dt)
        c = v0 + omega * x0
        self.value = self.target + e * (x0 + c * dt)
        self.velocity = e * (v0 - omega * c * dt)
        vel_eps = max(self.epsilon * 10.0, 0.02)
        if abs(self.value - self.target) <= self.epsilon and abs(self.velocity) <= vel_eps:
            self.value = self.target
            self.velocity = 0.0
            return True
        return False

    def _tick(self) -> None:
        now = time.monotonic()
        dt = now - self._last_t
        self._last_t = now
        settled = self.step(dt)
        if settled:
            self._timer.stop()
            self.value_changed.emit(self.value)
            self.finished.emit()
        else:
            self.value_changed.emit(self.value)


class TransitionOverlay(QWidget):
    """Opaque-backed painter child overlay for flicker-free slides and theme cross-fades."""

    finished = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._mode = "none"
        self._old_pix: QPixmap | None = None
        self._new_pix: QPixmap | None = None
        self._bg_color = QColor("#090A0E")
        self._clip_bottom_radius = 9.0
        self._direction = 1
        self._distance = 32.0
        self._progress = 0.0
        self._spring = SpringValue(0.0, response=0.20, parent=self, epsilon=0.002)
        self._spring.value_changed.connect(self._on_step)
        self._spring.finished.connect(self._on_spring_finished)
        self.hide()

    def set_background(self, color: str | QColor) -> None:
        self._bg_color = QColor(color)

    def _on_step(self, val: float) -> None:
        self._progress = max(0.0, min(1.0, float(val)))
        self.update()

    def _on_done(self) -> None:
        self.hide()
        self._mode = "none"
        self._old_pix = None
        self._new_pix = None

    def _on_spring_finished(self) -> None:
        self._on_done()
        self.finished.emit()

    def stop(self) -> None:
        if self._spring.is_running() or self.isVisible():
            self._spring.snap(1.0)
            self._on_done()

    def start_slide(
        self,
        old_pix: QPixmap,
        new_pix: QPixmap,
        direction: int = 1,
        distance: float = 32.0,
        response: float = 0.20,
        target_rect: QRect | None = None,
    ) -> None:
        if not animations_enabled() or self.parentWidget() is None or old_pix.isNull() or new_pix.isNull():
            self._on_done()
            return
        self._mode = "slide"
        self._old_pix = old_pix
        self._new_pix = new_pix
        self._direction = 1 if direction >= 0 else -1
        self._distance = float(distance)
        self._spring.response = max(0.08, float(response))
        geom = target_rect if (target_rect is not None and not target_rect.isNull()) else self.parentWidget().rect()
        self.setGeometry(geom)
        self.show()
        self.raise_()
        self._spring.snap(0.0)
        self._spring.set_target(1.0, animate=True)

    def start_fade(self, old_pix: QPixmap, response: float = 0.20, target_rect: QRect | None = None) -> None:
        if not animations_enabled() or self.parentWidget() is None or old_pix.isNull():
            self._on_done()
            return
        self._mode = "fade"
        self._old_pix = old_pix
        self._new_pix = None
        self._spring.response = max(0.08, float(response))
        geom = target_rect if (target_rect is not None and not target_rect.isNull()) else self.parentWidget().rect()
        self.setGeometry(geom)
        self.show()
        self.raise_()
        self._spring.snap(0.0)
        self._spring.set_target(1.0, animate=True)

    def paintEvent(self, event):
        if self._mode == "none":
            return
        t = self._progress
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        if self._mode == "fade" and self._old_pix is not None:
            p.setOpacity(max(0.0, 1.0 - t))
            p.drawPixmap(0, 0, self._old_pix)
        elif self._mode == "slide" and self._old_pix is not None and self._new_pix is not None:
            r = max(0.0, float(self._clip_bottom_radius) - 1.0)
            clip_rect = QRectF(self.rect()).adjusted(1.0, 0.0, -1.0, -1.0)
            if r > 0:
                clip_path = QPainterPath()
                clip_path.addRoundedRect(clip_rect.adjusted(0.0, -r, 0.0, 0.0), r, r)
                p.setClipPath(clip_path)
            else:
                p.setClipRect(clip_rect)
            p.fillRect(clip_rect, self._bg_color)
            old_dx = -self._direction * self._distance * 0.55 * t
            new_dx = self._direction * self._distance * (1.0 - t)
            old_alpha = max(0.0, 1.0 - t * 2.2)
            new_alpha = max(0.0, min(1.0, (t - 0.12) / 0.78))
            if old_alpha > 0.001:
                p.setOpacity(old_alpha)
                p.drawPixmap(QPointF(old_dx, 0.0), self._old_pix)
            if new_alpha > 0.001:
                p.setOpacity(new_alpha)
                p.drawPixmap(QPointF(new_dx, 0.0), self._new_pix)
        p.end()


class ScrollEdgeFade(QWidget):
    """Subtle top scroll-edge gradient separating scrolled content from floating chrome."""

    def __init__(self, parent=None, dark: bool = False):
        super().__init__(parent)
        self.dark = dark
        self.setFixedHeight(10)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.hide()

    def paintEvent(self, event):
        p = QPainter(self)
        grad = QLinearGradient(0, 0, 0, self.height())
        alpha = 88 if self.dark else 26
        top = QColor(0, 0, 0, alpha)
        bottom = QColor(0, 0, 0, 0)
        grad.setColorAt(0.0, top)
        grad.setColorAt(1.0, bottom)
        p.fillRect(self.rect(), grad)
        p.end()


def _token_color(raw: str) -> QColor:
    text = str(raw or "").strip()
    if text.lower().startswith("rgba(") and text.endswith(")"):
        parts = [p.strip() for p in text[5:-1].split(",")]
        if len(parts) == 4:
            r, g, b = int(float(parts[0])), int(float(parts[1])), int(float(parts[2]))
            a_val = float(parts[3])
            alpha = int(round(a_val * 255.0)) if a_val <= 1.0 else int(round(a_val))
            return QColor(max(0, min(255, r)), max(0, min(255, g)), max(0, min(255, b)), max(0, min(255, alpha)))
    if text.lower().startswith("rgb(") and text.endswith(")"):
        parts = [p.strip() for p in text[4:-1].split(",")]
        if len(parts) == 3:
            return QColor(int(float(parts[0])), int(float(parts[1])), int(float(parts[2])))
    return QColor(text)


def _lerp_color(off: QColor, on: QColor, t: float) -> QColor:
    u = max(0.0, min(1.0, float(t)))
    return QColor(
        round(off.red() + (on.red() - off.red()) * u),
        round(off.green() + (on.green() - off.green()) * u),
        round(off.blue() + (on.blue() - off.blue()) * u),
    )


def _draw_vector_glyph(p: QPainter, name: str, color: QColor, bounds: QRectF) -> None:
    """Draw a crisp scalable line/fill glyph inside bounds without allocating a pixmap."""
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(color, max(1.15, bounds.width() * 0.105), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.translate(bounds.topLeft())
    s = min(bounds.width(), bounds.height())

    if name == "minimize":
        p.drawLine(QPointF(s * 0.22, s * 0.52), QPointF(s * 0.78, s * 0.52))
    elif name == "close":
        m = s * 0.26
        p.drawLine(QPointF(m, m), QPointF(s - m, s - m))
        p.drawLine(QPointF(s - m, m), QPointF(m, s - m))
    elif name == "search":
        p.drawEllipse(QPointF(s * 0.43, s * 0.43), s * 0.24, s * 0.24)
        p.drawLine(QPointF(s * 0.61, s * 0.61), QPointF(s * 0.82, s * 0.82))
    elif name == "display":
        p.drawRoundedRect(QRectF(s * 0.14, s * 0.18, s * 0.72, s * 0.50), s * 0.10, s * 0.10)
        p.drawLine(QPointF(s * 0.50, s * 0.68), QPointF(s * 0.50, s * 0.82))
        p.drawLine(QPointF(s * 0.32, s * 0.82), QPointF(s * 0.68, s * 0.82))
    elif name == "laptop":
        p.drawRoundedRect(QRectF(s * 0.20, s * 0.22, s * 0.60, s * 0.44), s * 0.08, s * 0.08)
        p.drawLine(QPointF(s * 0.12, s * 0.75), QPointF(s * 0.88, s * 0.75))
    elif name == "sparkles":
        star = QPainterPath()
        cx, cy = s * 0.46, s * 0.52
        r_out, r_in = s * 0.32, s * 0.10
        for i in range(8):
            ang = math.radians(i * 45 - 90)
            rad = r_out if i % 2 == 0 else r_in
            pt = QPointF(cx + math.cos(ang) * rad, cy + math.sin(ang) * rad)
            if i == 0:
                star.moveTo(pt)
            else:
                star.lineTo(pt)
        star.closeSubpath()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(color)
        p.drawPath(star)
        p.drawEllipse(QPointF(s * 0.80, s * 0.24), s * 0.065, s * 0.065)
    elif name == "sleep":
        outer = QPainterPath()
        outer.addEllipse(QRectF(s * 0.18, s * 0.16, s * 0.66, s * 0.66))
        cut = QPainterPath()
        cut.addEllipse(QRectF(s * 0.36, s * 0.12, s * 0.58, s * 0.58))
        path = outer.subtracted(cut)
        p.setPen(QPen(color, max(1.1, bounds.width() * 0.095), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.drawPath(path)
    elif name == "awake":
        cup = QPainterPath()
        cup.moveTo(s * 0.22, s * 0.42)
        cup.lineTo(s * 0.70, s * 0.42)
        cup.lineTo(s * 0.65, s * 0.76)
        cup.quadTo(s * 0.63, s * 0.84, s * 0.54, s * 0.84)
        cup.lineTo(s * 0.38, s * 0.84)
        cup.quadTo(s * 0.29, s * 0.84, s * 0.27, s * 0.76)
        cup.closeSubpath()
        p.drawPath(cup)
        p.drawArc(QRectF(s * 0.65, s * 0.47, s * 0.20, s * 0.22), -90 * 16, 180 * 16)
        p.drawLine(QPointF(s * 0.38, s * 0.20), QPointF(s * 0.38, s * 0.30))
        p.drawLine(QPointF(s * 0.54, s * 0.17), QPointF(s * 0.54, s * 0.29))
    elif name in ("volume_high", "volume_low", "volume_mute"):
        cone = QPainterPath()
        cone.moveTo(s * 0.16, s * 0.38)
        cone.lineTo(s * 0.32, s * 0.38)
        cone.lineTo(s * 0.50, s * 0.22)
        cone.lineTo(s * 0.50, s * 0.78)
        cone.lineTo(s * 0.32, s * 0.62)
        cone.lineTo(s * 0.16, s * 0.62)
        cone.closeSubpath()
        p.setBrush(color)
        p.drawPath(cone)
        p.setBrush(Qt.BrushStyle.NoBrush)
        if name == "volume_mute":
            p.drawLine(QPointF(s * 0.64, s * 0.36), QPointF(s * 0.86, s * 0.64))
            p.drawLine(QPointF(s * 0.86, s * 0.36), QPointF(s * 0.64, s * 0.64))
        else:
            p.drawArc(QRectF(s * 0.48, s * 0.34, s * 0.24, s * 0.32), -55 * 16, 110 * 16)
            if name == "volume_high":
                p.drawArc(QRectF(s * 0.52, s * 0.22, s * 0.36, s * 0.56), -55 * 16, 110 * 16)
    elif name in ("mic", "mic_mute"):
        p.drawRoundedRect(QRectF(s * 0.38, s * 0.16, s * 0.24, s * 0.42), s * 0.12, s * 0.12)
        p.drawArc(QRectF(s * 0.26, s * 0.32, s * 0.48, s * 0.40), 0, -180 * 16)
        p.drawLine(QPointF(s * 0.50, s * 0.72), QPointF(s * 0.50, s * 0.86))
        p.drawLine(QPointF(s * 0.36, s * 0.86), QPointF(s * 0.64, s * 0.86))
        if name == "mic_mute":
            p.drawLine(QPointF(s * 0.20, s * 0.20), QPointF(s * 0.82, s * 0.82))
    elif name == "brightness":
        r = s * 0.18
        cx, cy = s * 0.5, s * 0.5
        p.drawEllipse(QPointF(cx, cy), r, r)
        for deg in range(0, 360, 45):
            rad = math.radians(deg)
            p.drawLine(
                QPointF(cx + math.cos(rad) * s * 0.31, cy + math.sin(rad) * s * 0.31),
                QPointF(cx + math.cos(rad) * s * 0.41, cy + math.sin(rad) * s * 0.41),
            )
    elif name in ("theme_light", "theme_dark"):
        rect = QRectF(s * 0.18, s * 0.18, s * 0.64, s * 0.64)
        p.drawEllipse(rect)
        half = QPainterPath()
        half.moveTo(s * 0.50, s * 0.18)
        half.arcTo(rect, 90, -180 if name == "theme_light" else 180)
        half.closeSubpath()
        p.setBrush(color)
        p.drawPath(half)
    elif name == "chevron_down":
        p.drawLine(QPointF(s * 0.25, s * 0.38), QPointF(s * 0.50, s * 0.63))
        p.drawLine(QPointF(s * 0.50, s * 0.63), QPointF(s * 0.75, s * 0.38))
    elif name == "chevron_up":
        p.drawLine(QPointF(s * 0.25, s * 0.62), QPointF(s * 0.50, s * 0.37))
        p.drawLine(QPointF(s * 0.50, s * 0.37), QPointF(s * 0.75, s * 0.62))
    elif name == "chevron_left":
        p.drawLine(QPointF(s * 0.62, s * 0.25), QPointF(s * 0.37, s * 0.50))
        p.drawLine(QPointF(s * 0.37, s * 0.50), QPointF(s * 0.62, s * 0.75))
    elif name == "chevron_right":
        p.drawLine(QPointF(s * 0.38, s * 0.25), QPointF(s * 0.63, s * 0.50))
        p.drawLine(QPointF(s * 0.63, s * 0.50), QPointF(s * 0.38, s * 0.75))
    elif name == "external":
        p.drawLine(QPointF(s * 0.30, s * 0.70), QPointF(s * 0.74, s * 0.26))
        p.drawLine(QPointF(s * 0.42, s * 0.26), QPointF(s * 0.74, s * 0.26))
        p.drawLine(QPointF(s * 0.74, s * 0.26), QPointF(s * 0.74, s * 0.58))
    elif name == "palette":
        p.drawEllipse(QRectF(s * 0.16, s * 0.16, s * 0.68, s * 0.68))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(color)
        for dx, dy in ((0.50, 0.35), (0.36, 0.58), (0.64, 0.58)):
            p.drawEllipse(QPointF(s * dx, s * dy), s * 0.065, s * 0.065)
    elif name == "headphones":
        arc = QRectF(s * 0.18, s * 0.16, s * 0.64, s * 0.64)
        p.drawArc(arc, 0 * 16, 180 * 16)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(QRectF(s * 0.15, s * 0.50, s * 0.16, s * 0.32), s * 0.06, s * 0.06)
        p.drawRoundedRect(QRectF(s * 0.69, s * 0.50, s * 0.16, s * 0.32), s * 0.06, s * 0.06)
    elif name == "bluetooth":
        mid_x = s * 0.50
        p.drawLine(QPointF(mid_x, s * 0.14), QPointF(mid_x, s * 0.86))
        p.drawLine(QPointF(mid_x, s * 0.14), QPointF(s * 0.72, s * 0.33))
        p.drawLine(QPointF(s * 0.72, s * 0.33), QPointF(s * 0.28, s * 0.67))
        p.drawLine(QPointF(mid_x, s * 0.86), QPointF(s * 0.72, s * 0.67))
        p.drawLine(QPointF(s * 0.72, s * 0.67), QPointF(s * 0.28, s * 0.33))
    p.restore()


def vector_icon(name: str, color: str, size: int = 14) -> QIcon:
    """Render a crisp 2x HiDPI vector glyph cleanly aligned to pixel boundaries."""
    dpr = 2
    px = max(8, int(size))
    pix = QPixmap(px * dpr, px * dpr)
    pix.setDevicePixelRatio(dpr)
    pix.fill(Qt.GlobalColor.transparent)

    p = QPainter(pix)
    _draw_vector_glyph(p, name, QColor(color), QRectF(0.0, 0.0, float(px), float(px)))
    p.end()
    return QIcon(pix)


class GradientPreview(QWidget):
    """Paint the active submitted keyboard row or a static palette strip."""

    def __init__(self, engine=None, colors=None, dark: bool = False):
        super().__init__()
        self.engine, self.colors, self.dark = engine, colors, dark
        self.setMinimumHeight(6)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAccessibleName("Lighting gradient")

    def paintEvent(self, event):
        colors = self.colors
        if self.engine:
            colors = self.engine.preview_kb if self.engine.rgb_enabled else []
        colors = colors or [(100, 108, 122)]
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        gradient = QLinearGradient(rect.left(), 0, rect.right(), 0)
        for i, color in enumerate(colors):
            gradient.setColorAt(i / max(1, len(colors) - 1), QColor(*color))
        border_alpha = 55 if self.dark else 35
        p.setPen(QPen(QColor(255 if self.dark else 0, 255 if self.dark else 0, 255 if self.dark else 0, border_alpha), 1))
        p.setBrush(gradient)
        radius = min(rect.height() / 2.0, 6.0)
        p.drawRoundedRect(rect, radius, radius)
        p.end()


class PresetTile(QPushButton):
    """Luminous lighting preset pill with soft hover elevation and ambient live-color glow."""

    def __init__(self, tip: str = "", parent=None, dark: bool = True, accent: str = "blue"):
        super().__init__("", parent)
        self.dark = dark
        self.accent = accent
        self.high_contrast = False
        self._glow_color: QColor | None = None
        self._hover = 0.0
        self._hover_spring = SpringValue(0.0, response=0.12, parent=self, epsilon=0.01)
        self._hover_spring.value_changed.connect(self._on_hover)
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        if tip:
            self.setToolTip(tip)
            self.setAccessibleName(tip)

    def _on_hover(self, value: float):
        self._hover = max(0.0, min(1.0, float(value)))
        self.update()

    def set_glow_color(self, rgb: tuple[int, int, int] | None):
        target = QColor(*rgb) if rgb is not None else None
        if target != self._glow_color:
            self._glow_color = target
            self.update()

    def enterEvent(self, event):
        self._hover_spring.set_target(1.0, animate=self.isVisible())
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hover_spring.set_target(0.0, animate=self.isVisible())
        super().leaveEvent(event)

    def paintEvent(self, event):
        t = tokens(self.dark, self.accent, high_contrast=self.high_contrast)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        checked = self.isChecked()
        down = self.isDown()

        base = QColor(t["pressed"]) if down else _lerp_color(QColor(t["subtle"]), QColor(t["hover"]), self._hover)
        if checked:
            base = QColor(t["elevated"]) if self.dark else QColor(t["card"])
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(base)
        p.drawRoundedRect(rect, 8.0, 8.0)

        glow = self._glow_color or QColor(t["accent"])
        if checked:
            clip = QPainterPath()
            clip.addRoundedRect(rect, 8.0, 8.0)
            p.save()
            p.setClipPath(clip)
            radial = QRadialGradient(QPointF(rect.left() + 18.0, rect.center().y()), rect.width() * 0.72)
            inner_col = QColor(glow)
            inner_col.setAlpha(34 if self.dark else 22)
            outer_col = QColor(glow)
            outer_col.setAlpha(5 if self.dark else 2)
            radial.setColorAt(0.0, inner_col)
            radial.setColorAt(1.0, outer_col)
            p.fillRect(rect, radial)
            p.restore()
            border_col = QColor(glow)
            border_col.setAlpha(108 if self.dark else 96)
            p.setPen(QPen(border_col, 1.0))
        else:
            border_col = _token_color(t["pill_hover_border"] if self._hover > 0.35 else t["card_border"])
            p.setPen(QPen(border_col, 1.0))
        if self.hasFocus():
            p.setPen(QPen(_token_color(t["accent"]), 1.4))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(rect, 8.0, 8.0)
        p.end()


class WallpaperTile(QPushButton):
    """Compact miniature visual preview card for the 6 shader wallpaper presets."""

    def __init__(self, label_text: str, style: str, palette=None, parent=None, dark: bool = True, accent: str = "blue"):
        super().__init__("", parent)
        self.label_text = label_text
        self.style_name = normalize_wallpaper_style(style)
        self._palette = list(palette or ())
        self._preview_key = None
        self._preview = QPixmap()
        self.dark = dark
        self.accent = accent
        self.high_contrast = False
        self._live_active = False
        self._hover = 0.0
        self._hover_spring = SpringValue(0.0, response=0.12, parent=self, epsilon=0.01)
        self._hover_spring.value_changed.connect(self._on_hover)
        self.setCheckable(True)
        self.setFixedHeight(28)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setAccessibleName(f"{label_text} wallpaper")
        self.setToolTip(f"Apply {label_text} wallpaper")

    def set_live_indicator(self, active: bool) -> None:
        val = bool(active)
        if val != self._live_active:
            self._live_active = val
            self.update()

    def _on_hover(self, value: float):
        self._hover = max(0.0, min(1.0, float(value)))
        self.update()

    def enterEvent(self, event):
        self._hover_spring.set_target(1.0, animate=self.isVisible())
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hover_spring.set_target(0.0, animate=self.isVisible())
        super().leaveEvent(event)

    def paintEvent(self, event):
        t = tokens(self.dark, self.accent, high_contrast=self.high_contrast)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        clip = QPainterPath()
        clip.addRoundedRect(rect, 7.0, 7.0)
        p.save()
        p.setClipPath(clip)

        # Share the software artwork, without initializing OpenGL on the Settings page.
        # Cache the miniature so hovering and selection only repaint its overlays.
        dpr = self.devicePixelRatioF()
        key = (self.size(), dpr, self.dark)
        if key != self._preview_key:
            self._preview = QPixmap(self.size() * dpr)
            self._preview.setDevicePixelRatio(dpr)
            self._preview.fill(Qt.GlobalColor.transparent)
            with QPainter(self._preview) as preview:
                paint_wallpaper(preview, self.width(), self.height(), self.style_name,
                                self._palette, light_mode=not self.dark)
            self._preview_key = key
        p.drawPixmap(0, 0, self._preview)

        scrim = QRadialGradient(rect.center(), max(1.0, rect.width() * 0.52))
        if self.dark:
            scrim.setColorAt(0.0, QColor(6, 8, 14, 138))
            scrim.setColorAt(0.55, QColor(6, 8, 14, 72))
            scrim.setColorAt(1.0, QColor(6, 8, 14, 16))
        else:
            scrim.setColorAt(0.0, QColor(255, 255, 255, 178))
            scrim.setColorAt(0.55, QColor(255, 255, 255, 105))
            scrim.setColorAt(1.0, QColor(255, 255, 255, 14))
        p.fillRect(rect, scrim)
        if self._hover > 0.01 or self.isDown():
            lift_rgb = 255 if self.dark else 0
            lift = QColor(lift_rgb, lift_rgb, lift_rgb, 30 if self.isDown() else int(round(20 * self._hover)))
            p.fillRect(rect, lift)

        font = p.font()
        font.setPixelSize(11)
        font.setWeight(font.Weight.DemiBold)
        p.setFont(font)
        if self.dark:
            p.setPen(QColor(0, 0, 0, 175))
            p.drawText(rect.translated(0, 0.8), Qt.AlignmentFlag.AlignCenter, self.label_text)
            p.setPen(QColor("#F4F5F7"))
        else:
            p.setPen(QColor(255, 255, 255, 170))
            p.drawText(rect.translated(0, 0.6), Qt.AlignmentFlag.AlignCenter, self.label_text)
            p.setPen(QColor("#111827"))
        p.drawText(rect, Qt.AlignmentFlag.AlignCenter, self.label_text)

        if self._live_active and self.isChecked():
            dot_c = _token_color(t["accent"])
            p.setPen(QPen(QColor(255, 255, 255, 210), 0.7))
            p.setBrush(dot_c)
            p.drawEllipse(QPointF(rect.right() - 7.5, rect.center().y()), 2.6, 2.6)
        p.restore()

        if self.hasFocus() or self.isChecked():
            if self.isChecked():
                inner_sep = QColor(0, 0, 0, 90) if self.dark else QColor(255, 255, 255, 150)
                p.setPen(QPen(inner_sep, 1.0))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawRoundedRect(rect.adjusted(1.0, 1.0, -1.0, -1.0), 6.0, 6.0)
            border_col = _token_color(t["accent"])
            pen_w = 1.6 if self.isChecked() else 1.2
        else:
            border_col = _token_color(t["border_elevated"] if self._hover > 0.3 else t["border"])
            pen_w = 1.0
        p.setPen(QPen(border_col, pen_w))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(rect, 7.0, 7.0)
        p.end()


class PresetSwatch(QWidget):
    """Crisp pill swatch representing a curated lighting profile."""

    def __init__(self, colors, effect: str = "palette_wave", parent=None):
        super().__init__(parent)
        self.colors = list(colors) or [(120, 128, 140)]
        self.effect = effect
        self.live_color: tuple[int, int, int] | None = None
        self.live_samples: tuple[tuple[int, int, int], ...] | None = None
        self.setFixedSize(12, 10)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        if self.live_color is not None:
            p.setBrush(QColor(*self.live_color))
        elif self.live_samples:
            samples = self.live_samples
            n = len(samples)
            if self.effect in ("spectrum_eclipse", "spectrum_orbit") and n >= 2:
                grad = QConicalGradient(rect.center(), 90.0)
                for i, col in enumerate(samples):
                    grad.setColorAt(i / n, QColor(*col))
                grad.setColorAt(1.0, QColor(*samples[0]))
                p.setBrush(grad)
            elif self.effect == "spectrum_wave":
                grad = QLinearGradient(rect.topLeft(), rect.bottomRight())
                for i, col in enumerate(samples):
                    grad.setColorAt(i / max(1, n - 1), QColor(*col))
                p.setBrush(grad)
            elif self.effect == "spectrum_prism":
                grad = QLinearGradient(rect.topRight(), rect.bottomLeft())
                for i, col in enumerate(samples):
                    grad.setColorAt(i / max(1, n - 1), QColor(*col))
                p.setBrush(grad)
            elif self.effect == "spectrum_ripple":
                grad = QRadialGradient(rect.center(), rect.width() * 0.65)
                for i, col in enumerate(samples):
                    grad.setColorAt(i / max(1, n - 1), QColor(*col))
                p.setBrush(grad)
            elif self.effect == "spectrum_aurora":
                grad = QLinearGradient(rect.bottomLeft(), rect.topRight())
                for i, col in enumerate(samples):
                    grad.setColorAt(i / max(1, n - 1), QColor(*col))
                p.setBrush(grad)
            elif self.effect == "spectrum_starlight":
                clip = QPainterPath()
                clip.addRoundedRect(rect, 3.0, 3.0)
                p.save()
                p.setClipPath(clip)
                p.fillRect(rect, QColor("#121324"))
                p.setPen(Qt.PenStyle.NoPen)
                coords = (
                    (0.20, 0.30),
                    (0.46, 0.26),
                    (0.76, 0.28),
                    (0.28, 0.72),
                    (0.56, 0.68),
                    (0.80, 0.70),
                )
                for (dx, dy), col in zip(coords, samples):
                    rad = 0.85 + 0.60 * (max(col) / 255.0)
                    p.setBrush(QColor(*col))
                    p.drawEllipse(QPointF(rect.left() + rect.width() * dx, rect.top() + rect.height() * dy), rad, rad)
                p.restore()
                p.setBrush(Qt.BrushStyle.NoBrush)
            else:
                grad = QLinearGradient(rect.left(), 0, rect.right(), 0)
                for i, col in enumerate(samples):
                    grad.setColorAt(i / max(1, n - 1), QColor(*col))
                p.setBrush(grad)
        elif self.effect == "spectrum_cycle":
            grad = QLinearGradient(rect.left(), 0, rect.right(), 0)
            for stop, col in (
                (0.0, "#EF4444"),
                (0.25, "#FACC15"),
                (0.50, "#22C55E"),
                (0.75, "#3B82F6"),
                (1.0, "#A855F7"),
            ):
                grad.setColorAt(stop, QColor(col))
            p.setBrush(grad)
        elif self.effect == "spectrum_eclipse":
            grad = QConicalGradient(rect.center(), 32.0)
            for stop, col in (
                (0.0, "#F4FEFF"),
                (0.12, "#2BDCFB"),
                (0.33, "#4047B2"),
                (0.63, "#6E2D9E"),
                (0.88, "#EE80E2"),
                (1.0, "#F4FEFF"),
            ):
                grad.setColorAt(stop, QColor(col))
            p.setBrush(grad)
        elif self.effect == "spectrum_orbit":
            grad = QConicalGradient(rect.center(), 45.0)
            for stop, col in (
                (0.0, "#06B6D4"),
                (0.18, "#3B82F6"),
                (0.36, "#A855F7"),
                (0.54, "#EC4899"),
                (0.72, "#F59E0B"),
                (0.88, "#22C55E"),
                (1.0, "#06B6D4"),
            ):
                grad.setColorAt(stop, QColor(col))
            p.setBrush(grad)
        elif self.effect == "spectrum_wave":
            grad = QLinearGradient(rect.topLeft(), rect.bottomRight())
            for stop, col in (
                (0.0, "#22D3EE"),
                (0.25, "#34D399"),
                (0.50, "#FACC15"),
                (0.75, "#FB7185"),
                (1.0, "#818CF8"),
            ):
                grad.setColorAt(stop, QColor(col))
            p.setBrush(grad)
        elif self.effect == "spectrum_prism":
            grad = QLinearGradient(rect.topRight(), rect.bottomLeft())
            for stop, col in (
                (0.0, "#22D3EE"),
                (0.32, "#818CF8"),
                (0.68, "#F472B6"),
                (1.0, "#FBBF24"),
            ):
                grad.setColorAt(stop, QColor(col))
            p.setBrush(grad)
        elif self.effect == "spectrum_ripple":
            grad = QRadialGradient(rect.center(), rect.width() * 0.65)
            for stop, col in (
                (0.0, "#E0F2FE"),
                (0.28, "#38BDF8"),
                (0.56, "#A855F7"),
                (0.80, "#EC4899"),
                (1.0, "#F59E0B"),
            ):
                grad.setColorAt(stop, QColor(col))
            p.setBrush(grad)
        elif self.effect == "spectrum_aurora":
            grad = QLinearGradient(rect.bottomLeft(), rect.topRight())
            for stop, col in (
                (0.0, "#10B981"),
                (0.35, "#38BDF8"),
                (0.70, "#8B5CF6"),
                (1.0, "#F472B6"),
            ):
                grad.setColorAt(stop, QColor(col))
            p.setBrush(grad)
        elif self.effect == "spectrum_starlight":
            clip = QPainterPath()
            clip.addRoundedRect(rect, 3.0, 3.0)
            p.save()
            p.setClipPath(clip)
            bg = QLinearGradient(rect.topLeft(), rect.bottomRight())
            bg.setColorAt(0.0, QColor("#1E1B4B"))
            bg.setColorAt(1.0, QColor("#312E81"))
            p.fillRect(rect, bg)
            p.setPen(Qt.PenStyle.NoPen)
            for dx, dy, rad, col in (
                (0.24, 0.34, 1.2, "#38BDF8"),
                (0.52, 0.64, 1.3, "#FDE047"),
                (0.74, 0.30, 1.1, "#F472B6"),
                (0.80, 0.72, 1.15, "#4ADE80"),
            ):
                p.setBrush(QColor(col))
                p.drawEllipse(QPointF(rect.left() + rect.width() * dx, rect.top() + rect.height() * dy), rad, rad)
            p.restore()
            p.setBrush(Qt.BrushStyle.NoBrush)
        elif len(self.colors) == 1 or self.colors[0] == self.colors[-1]:
            p.setBrush(QColor(*self.colors[0]))
        else:
            grad = QLinearGradient(rect.left(), 0, rect.right(), 0)
            for i, col in enumerate(self.colors):
                grad.setColorAt(i / max(1, len(self.colors) - 1), QColor(*col))
            p.setBrush(grad)
        p.setPen(QPen(QColor(128, 128, 128, 70), 1))
        p.drawRoundedRect(rect, 3.0, 3.0)
        if self.effect == "spectrum_eclipse":
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#121324"))
            p.drawEllipse(rect.center(), 3.1, 2.4)
        p.end()


class ToggleSwitch(QAbstractButton):
    """Compact 36x20 toggle switch with spring physics, press stretch, and 1:1 horizontal drag."""

    def __init__(self, parent=None, dark: bool = False, accent: str = "blue"):
        super().__init__(parent)
        self.dark = dark
        self.accent = accent
        self.high_contrast = False
        self.setCheckable(True)
        self.setFixedSize(36, 20)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._pos = 0.0
        self._press_amount = 0.0
        self._pressing = False
        self._dragging = False
        self._press_x = 0.0
        self._start_pos = 0.0
        self._drag_samples: list[tuple[float, float]] = []

        self._pos_spring = SpringValue(0.0, response=0.25, parent=self, epsilon=0.002)
        self._pos_spring.value_changed.connect(self._on_pos_anim)
        self._press_spring = SpringValue(0.0, response=0.16, parent=self, epsilon=0.01)
        self._press_spring.value_changed.connect(self._on_press_anim)
        self.toggled.connect(self._on_toggled)

    def _on_pos_anim(self, value: float):
        self._pos = float(value)
        self.update()

    def _on_press_anim(self, value: float):
        self._press_amount = max(0.0, min(1.0, float(value)))
        self.update()

    def _on_toggled(self, checked: bool):
        if self._dragging:
            return
        self._pos_spring.set_target(1.0 if checked else 0.0, animate=self.isVisible())

    def setChecked(self, checked: bool):
        was_blocked = self.signalsBlocked()
        super().setChecked(checked)
        if was_blocked or not self.isVisible() or not animations_enabled():
            self._pos_spring.snap(1.0 if self.isChecked() else 0.0)
            self._pos = self._pos_spring.value
            self.update()

    def _track_span(self) -> float:
        return max(12.0, float(self.width() - self.height()))

    def _hit_rect(self):
        return self.rect().adjusted(-10, -10, 10, 10)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.isEnabled():
            self._pressing = True
            self._dragging = False
            self._press_x = float(event.position().x())
            self._start_pos = self._pos
            self._drag_samples = [(self._pos, time.monotonic())]
            self.setDown(True)
            self._press_spring.set_target(1.0, animate=self.isVisible())
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if not self._pressing or not (event.buttons() & Qt.MouseButton.LeftButton):
            super().mouseMoveEvent(event)
            return
        x = float(event.position().x())
        dx = x - self._press_x
        if not self._dragging and abs(dx) >= 4.0:
            self._dragging = True
            self._pos_spring.snap(self._pos)
        if self._dragging:
            next_pos = max(0.0, min(1.0, self._start_pos + dx / self._track_span()))
            self._pos_spring.snap(next_pos)
            self._pos = next_pos
            self._drag_samples.append((next_pos, time.monotonic()))
            self._drag_samples = self._drag_samples[-5:]
            self._press_spring.set_target(1.0, animate=self.isVisible())
            self.update()
        else:
            inside = self._hit_rect().contains(event.position().toPoint())
            self._press_spring.set_target(1.0 if inside else 0.0, animate=self.isVisible())
            self.setDown(inside)
        event.accept()

    def mouseReleaseEvent(self, event):
        if self._pressing and event.button() == Qt.MouseButton.LeftButton:
            self._pressing = False
            self.setDown(False)
            self._press_spring.set_target(0.0, animate=self.isVisible())
            if self._dragging:
                rel_vel = 0.0
                if len(self._drag_samples) >= 2:
                    p0, t0 = self._drag_samples[0]
                    p1, t1 = self._drag_samples[-1]
                    dt = t1 - t0
                    if dt > 0.004:
                        rel_vel = (p1 - p0) / dt
                projected = self._pos + project_momentum(rel_vel * 1000.0, 0.994) / 1000.0
                target_checked = projected >= 0.5
                was_checked = self.isChecked()
                self._dragging = False
                if target_checked != was_checked:
                    self._pos_spring.value = self._pos
                    self._pos_spring.set_target(1.0 if target_checked else 0.0, animate=self.isVisible(), velocity=rel_vel)
                    super().setChecked(target_checked)
                    self.clicked[bool].emit(target_checked)
                else:
                    self._pos_spring.value = self._pos
                    self._pos_spring.set_target(1.0 if target_checked else 0.0, animate=self.isVisible(), velocity=rel_vel)
            else:
                inside = self._hit_rect().contains(event.position().toPoint())
                if inside:
                    next_checked = not self.isChecked()
                    super().setChecked(next_checked)
                    self.clicked[bool].emit(next_checked)
            self._drag_samples.clear()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def sizeHint(self):
        return QSize(36, 20)

    def paintEvent(self, event):
        t = tokens(self.dark, self.accent, high_contrast=self.high_contrast)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(1, 1, self.width() - 2, self.height() - 2)
        track_color = _lerp_color(QColor(t["track_off"]), QColor(t["accent"]), self._pos)
        if not self.isEnabled():
            track_color.setAlpha(130)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(track_color)
        p.drawRoundedRect(rect, rect.height() / 2.0, rect.height() / 2.0)

        thumb_d = rect.height() - 4.0
        stretch = 3.5 * self._press_amount
        thumb_w = thumb_d + stretch
        left_x = rect.left() + 2.0
        right_x = rect.right() - thumb_w - 2.0
        x = left_x + max(0.0, right_x - left_x) * self._pos

        p.setBrush(QColor(0, 0, 0, 42))
        p.drawRoundedRect(QRectF(x, rect.top() + 2.7, thumb_w, thumb_d), thumb_d / 2.0, thumb_d / 2.0)
        p.setBrush(_lerp_color(QColor("#FFFFFF"), QColor(t["thumb_on"]), self._pos))
        p.drawRoundedRect(QRectF(x, rect.top() + 2.0, thumb_w, thumb_d), thumb_d / 2.0, thumb_d / 2.0)
        if self.hasFocus():
            focus_col = _token_color(t["accent"])
            if self.isChecked():
                focus_col = QColor(t["text"])
                focus_col.setAlpha(180)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(focus_col, 1.4))
            p.drawRoundedRect(rect.adjusted(-0.2, -0.2, 0.2, 0.2), rect.height() / 2.0, rect.height() / 2.0)
        p.end()


class TabBar(QWidget):
    """Header tab container painting a spring-driven floating capsule pill."""

    def __init__(self, buttons, parent=None, dark: bool = False, accent: str = "blue"):
        super().__init__(parent)
        self.buttons = tuple(buttons)
        self.dark = dark
        self.accent = accent
        self.high_contrast = False
        self._active_index = 0
        self._indicator_x = 0.0
        self._indicator_w = 0.0
        self._initialized = False
        self.setFixedHeight(28)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(2, 2, 2, 2)
        layout.setSpacing(2)
        for btn in self.buttons:
            layout.addWidget(btn)

        self._x_spring = SpringValue(0.0, response=0.23, parent=self, epsilon=0.2)
        self._w_spring = SpringValue(0.0, response=0.23, parent=self, epsilon=0.2)
        self._x_spring.value_changed.connect(self._on_x)
        self._w_spring.value_changed.connect(self._on_w)
        self.sync_widths()

    def sync_widths(self):
        for btn in self.buttons:
            font = QFont(btn.font())
            font.setPixelSize(12)
            font.setWeight(QFont.Weight.DemiBold)
            tw = QFontMetrics(font).horizontalAdvance(btn.text())
            target_w = tw + 20
            if btn.minimumWidth() != target_w:
                btn.setMinimumWidth(target_w)

    def _target_geometry(self, index: int) -> tuple[float, float]:
        if not self.buttons:
            return 0.0, 0.0
        btn = self.buttons[max(0, min(len(self.buttons) - 1, index))]
        geom = btn.geometry()
        return float(geom.x()), float(geom.width())

    def _on_x(self, val: float):
        self._indicator_x = float(val)
        self.update()

    def _on_w(self, val: float):
        self._indicator_w = float(val)
        self.update()

    def _sync_immediately(self):
        x, w = self._target_geometry(self._active_index)
        if w > 0:
            self._x_spring.snap(x)
            self._w_spring.snap(w)
            self._indicator_x = x
            self._indicator_w = w
            self._initialized = True
        self.update()

    def set_active_index(self, index: int, animate: bool = True):
        self.sync_widths()
        index = max(0, min(len(self.buttons) - 1, int(index)))
        self._active_index = index
        tx, tw = self._target_geometry(index)
        if tw <= 0 or not self._initialized or not animate or not animations_enabled():
            self._sync_immediately()
            return
        self._x_spring.set_target(tx, animate=True)
        self._w_spring.set_target(tw, animate=True)

    def showEvent(self, event):
        super().showEvent(event)
        self.sync_widths()
        self._sync_immediately()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if not self._x_spring.is_running() and not self._w_spring.is_running():
            self._sync_immediately()

    def paintEvent(self, event):
        if self._indicator_w <= 0:
            x, w = self._target_geometry(self._active_index)
            if w > 0:
                self._x_spring.snap(x)
                self._w_spring.snap(w)
                self._indicator_x, self._indicator_w = x, w
                self._initialized = True
        t = tokens(self.dark, self.accent, high_contrast=self.high_contrast)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        outer = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        p.setBrush(_token_color(t["trough"]))
        p.setPen(QPen(_token_color(t["border_hairline"]), 1))
        p.drawRoundedRect(outer, 8.0, 8.0)

        if self._indicator_w > 0:
            pill = QRectF(self._indicator_x, 2.0, self._indicator_w, max(4.0, self.height() - 4.0))
            if not self.dark and not self.high_contrast:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(17, 24, 39, 14))
                p.drawRoundedRect(pill.translated(0.0, 0.8), 6.0, 6.0)
                p.setBrush(QColor("#FFFFFF"))
                p.setPen(QPen(QColor(17, 24, 39, 20), 1.0))
                p.drawRoundedRect(pill, 6.0, 6.0)
            elif self.dark and not self.high_contrast:
                p.setBrush(QColor(t["segment_active"]))
                p.setPen(QPen(QColor(255, 255, 255, 20), 1.0))
                p.drawRoundedRect(pill, 6.0, 6.0)
                p.setPen(QPen(QColor(255, 255, 255, 28), 1.0))
                p.drawLine(QPointF(pill.left() + 5.0, pill.top() + 0.7), QPointF(pill.right() - 5.0, pill.top() + 0.7))
            else:
                p.setBrush(_token_color(t["segment_active"]))
                p.setPen(QPen(_token_color(t["border"]), 1.0))
                p.drawRoundedRect(pill, 6.0, 6.0)
        if any(b.hasFocus() for b in self.buttons):
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(_token_color(t["accent"]), 1.4))
            p.drawRoundedRect(outer, 8.0, 8.0)
        p.end()


class SegmentedControl(QWidget):
    """Subtle track container with an interruptible spring-driven sliding pill."""

    def __init__(self, buttons, parent=None, dark: bool = False, accent: str = "blue"):
        super().__init__(parent)
        self.buttons = list(buttons)
        self.dark = dark
        self.accent = accent
        self.high_contrast = False
        self._pill_x = 0.0
        self._pill_w = 0.0
        self._has_checked = False
        self._initialized = False

        layout = QHBoxLayout(self)
        layout.setContentsMargins(2, 2, 2, 2)
        layout.setSpacing(2)
        for btn in self.buttons:
            layout.addWidget(btn, 1)

        self._x_spring = SpringValue(0.0, response=0.25, parent=self, epsilon=0.2)
        self._w_spring = SpringValue(0.0, response=0.25, parent=self, epsilon=0.2)
        self._x_spring.value_changed.connect(self._on_x)
        self._w_spring.value_changed.connect(self._on_w)

    def _checked_geometry(self) -> tuple[bool, float, float]:
        for btn in self.buttons:
            if btn.isChecked():
                geom = btn.geometry()
                return True, float(geom.x()), float(geom.width())
        return False, 0.0, 0.0

    def _on_x(self, val: float):
        self._pill_x = float(val)
        self.update()

    def _on_w(self, val: float):
        self._pill_w = float(val)
        self.update()

    def sync_selection(self, animate: bool = True):
        has, tx, tw = self._checked_geometry()
        self._has_checked = has
        if not has or tw <= 0:
            self._x_spring.snap(0.0)
            self._w_spring.snap(0.0)
            self._pill_w = 0.0
            self.update()
            return
        if not self._initialized or self._pill_w <= 0 or not animate or not animations_enabled() or not self.isVisible():
            self._x_spring.snap(tx)
            self._w_spring.snap(tw)
            self._pill_x, self._pill_w = tx, tw
            self._initialized = True
            self.update()
            return
        self._x_spring.set_target(tx, animate=True)
        self._w_spring.set_target(tw, animate=True)

    def showEvent(self, event):
        super().showEvent(event)
        self.sync_selection(animate=False)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if not self._x_spring.is_running() and not self._w_spring.is_running():
            self.sync_selection(animate=False)

    def paintEvent(self, event):
        t = tokens(self.dark, self.accent, high_contrast=self.high_contrast)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        outer = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        p.setBrush(_token_color(t["trough"]))
        p.setPen(QPen(_token_color(t["border_hairline"]), 1))
        p.drawRoundedRect(outer, 8.0, 8.0)

        if self._has_checked and self._pill_w > 0:
            pill = QRectF(self._pill_x, 2.5, self._pill_w, max(4.0, self.height() - 5.0))
            if not self.dark and not self.high_contrast:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(17, 24, 39, 14))
                p.drawRoundedRect(pill.translated(0.0, 0.8), 6.0, 6.0)
                p.setBrush(QColor("#FFFFFF"))
                p.setPen(QPen(QColor(17, 24, 39, 20), 1.0))
                p.drawRoundedRect(pill, 6.0, 6.0)
            elif self.dark and not self.high_contrast:
                p.setBrush(QColor(t["segment_active"]))
                p.setPen(QPen(QColor(255, 255, 255, 20), 1.0))
                p.drawRoundedRect(pill, 6.0, 6.0)
                p.setPen(QPen(QColor(255, 255, 255, 28), 1.0))
                p.drawLine(QPointF(pill.left() + 5.0, pill.top() + 0.7), QPointF(pill.right() - 5.0, pill.top() + 0.7))
            else:
                p.setBrush(_token_color(t["segment_active"]))
                p.setPen(QPen(_token_color(t["border"]), 1.0))
                p.drawRoundedRect(pill, 6.0, 6.0)
        if any(b.hasFocus() for b in self.buttons):
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(_token_color(t["accent"]), 1.4))
            p.drawRoundedRect(outer, 8.0, 8.0)
        p.end()


class HotkeyButton(QPushButton):
    """Inline shortcut recorder pill supporting modifier chords like Ctrl+Shift+Space."""

    hotkey_changed = Signal(str)

    _MODIFIER_KEYS = {
        Qt.Key.Key_Control,
        Qt.Key.Key_Shift,
        Qt.Key.Key_Alt,
        Qt.Key.Key_Meta,
        Qt.Key.Key_Super_L,
        Qt.Key.Key_Super_R,
    }

    def __init__(self, hotkey: str = "Ctrl+Shift+Space", parent=None):
        super().__init__(hotkey, parent)
        self._hotkey = hotkey
        self._recording = False
        self.setProperty("role", "hotkeyPill")
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(22)
        self.clicked.connect(self._toggle_recording)

    def set_hotkey(self, hotkey: str):
        self._hotkey = hotkey
        if not self._recording:
            self.setText(hotkey)

    def _toggle_recording(self, checked: bool):
        self._recording = bool(checked)
        if self._recording:
            self.setText("Press keys…")
            self.setFocus(Qt.FocusReason.MouseFocusReason)
        else:
            self.setText(self._hotkey)

    def _cancel(self):
        self._recording = False
        self.setChecked(False)
        self.setText(self._hotkey)

    def focusOutEvent(self, event):
        if self._recording:
            self._cancel()
        super().focusOutEvent(event)

    def keyPressEvent(self, event):
        if not self._recording:
            super().keyPressEvent(event)
            return
        key = event.key()
        if key == Qt.Key.Key_Escape:
            self._cancel()
            event.accept()
            return
        if key in self._MODIFIER_KEYS:
            event.accept()
            return

        mods = event.modifiers()
        parts: list[str] = []
        if mods & Qt.KeyboardModifier.ControlModifier:
            parts.append("Ctrl")
        if mods & Qt.KeyboardModifier.AltModifier:
            parts.append("Alt")
        if mods & Qt.KeyboardModifier.ShiftModifier:
            parts.append("Shift")
        if mods & Qt.KeyboardModifier.MetaModifier:
            parts.append("Win")

        key_name: str | None = None
        if key == Qt.Key.Key_Space:
            key_name = "Space"
        elif Qt.Key.Key_A <= key <= Qt.Key.Key_Z:
            key_name = chr(key)
        elif Qt.Key.Key_0 <= key <= Qt.Key.Key_9:
            key_name = chr(key)
        elif Qt.Key.Key_F1 <= key <= Qt.Key.Key_F12:
            key_name = f"F{key - Qt.Key.Key_F1 + 1}"

        if parts and key_name:
            chord = "+".join((*parts, key_name))
            self._recording = False
            self.setChecked(False)
            self._hotkey = chord
            self.setText(chord)
            self.hotkey_changed.emit(chord)
        event.accept()


class AccentPicker(QWidget):
    """Minimal 4-dot curated accent selector matching DESIGN_RULES Rule 6."""

    accent_selected = Signal(str)

    def __init__(self, selected: str = "blue", parent=None, dark: bool = False):
        super().__init__(parent)
        self.dark = dark
        self.high_contrast = False
        self._selected = selected if selected in ACCENT_PRESETS else "blue"
        self.setFixedHeight(22)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)

        self._buttons: dict[str, QPushButton] = {}
        labels = {"blue": "Blue", "indigo": "Indigo", "emerald": "Emerald", "mono": "Monochrome"}
        for key in ACCENT_PRESETS:
            btn = QPushButton("")
            btn.setFixedSize(22, 22)
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setToolTip(f"{labels.get(key, key)} accent")
            btn.setAccessibleName(f"{labels.get(key, key)} accent")
            btn.setStyleSheet("background: transparent; border: none; padding: 0;")
            btn.clicked.connect(lambda checked=False, name=key: self._choose(name))
            layout.addWidget(btn)
            self._buttons[key] = btn
        self.set_selected(self._selected)

    def _choose(self, name: str):
        self.set_selected(name)
        self.accent_selected.emit(name)

    def set_selected(self, name: str):
        self._selected = name if name in ACCENT_PRESETS else "blue"
        for key, btn in self._buttons.items():
            btn.blockSignals(True)
            btn.setChecked(key == self._selected)
            btn.blockSignals(False)
        self.update()

    def paintEvent(self, event):
        t = tokens(self.dark, self._selected, high_contrast=self.high_contrast)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        mode_key = "dark" if self.dark else "light"
        for key, btn in self._buttons.items():
            swatch = QColor(ACCENT_PRESETS[key][mode_key]["swatch"])
            center = QPointF(btn.geometry().center())
            if btn.hasFocus():
                p.setPen(QPen(_token_color(t["accent"]), 1.4))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawEllipse(center, 8.8, 8.8)
            if key == self._selected:
                p.setPen(QPen(QColor(t["text"]), 1.4))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawEllipse(center, 7.5, 7.5)
            p.setPen(QPen(_token_color(t["border_hairline"]), 1.0))
            p.setBrush(swatch)
            p.drawEllipse(center, 4.8, 4.8)
        p.end()


class SmoothProgressBar(QProgressBar):
    """Pill-rounded semantic meter with 10x sub-percent resolution and spring motion."""

    def __init__(self, parent=None, *, dark: bool = True, accent: str = "blue", semantic_mode: str = "load"):
        super().__init__(parent)
        self.dark = dark
        self.accent = accent
        self.high_contrast = False
        self.semantic_mode = semantic_mode
        self._logical_min = 0
        self._logical_max = 100
        self._logical_value = 0
        self.setFixedHeight(6)
        super().setRange(0, 1000)
        self._spring = SpringValue(0.0, response=0.32, parent=self, epsilon=0.5)
        self._spring.value_changed.connect(self._on_anim_value)

    def _on_anim_value(self, v: float):
        super(SmoothProgressBar, self).setValue(int(round(v)))
        self.update()

    def setRange(self, minimum: int, maximum: int):
        self._logical_min = int(minimum)
        self._logical_max = int(maximum)
        super().setRange(self._logical_min * 10, self._logical_max * 10)

    def value(self) -> int:
        return self._logical_value

    def setValue(self, value: int):
        clamped = max(self._logical_min, min(self._logical_max, int(value)))
        self._logical_value = clamped
        target = clamped * 10
        if not self.isVisible() or not animations_enabled():
            self._spring.snap(target)
            super().setValue(target)
            self.update()
            return
        self._spring.set_target(float(target), animate=True)

    def paintEvent(self, event):
        t = tokens(self.dark, self.accent, high_contrast=self.high_contrast)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect())
        rad = rect.height() / 2.0
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(t["groove"]))
        p.drawRoundedRect(rect, rad, rad)

        anim_pct = max(0.0, min(1.0, float(super().value()) / max(1, super().maximum())))
        if anim_pct <= 0.001:
            p.end()
            return

        role = str(self.property("role") or "")
        pct = anim_pct * 100.0
        warn_at = 80.0 if self.semantic_mode == "storage" else 75.0
        if role == "critical" or pct >= 90.0:
            fill_col = QColor(t["error"])
        elif role == "warn" or pct >= warn_at:
            fill_col = QColor(t["warn"])
        else:
            fill_col = QColor(t["meter_fill"])

        clip = QPainterPath()
        clip.addRoundedRect(rect, rad, rad)
        p.setClipPath(clip)
        fill_w = max(rect.height(), rect.width() * anim_pct)
        p.setBrush(fill_col)
        p.drawRoundedRect(QRectF(rect.left(), rect.top(), fill_w, rect.height()), rad, rad)
        p.end()


class ClickSlider(QSlider):
    """Control Center tactile capsule slider with embedded glyph, click-jump, drag & scroll."""

    icon_clicked = Signal()

    def __init__(
        self,
        orientation=Qt.Orientation.Horizontal,
        parent=None,
        *,
        icon_name: str = "",
        dark: bool = True,
        accent: str = "blue",
        compact: bool = False,
        clickable_icon: bool = False,
    ):
        super().__init__(orientation, parent)
        self.icon_name = icon_name
        self.dark = dark
        self.accent = accent
        self.high_contrast = False
        self.compact = bool(compact)
        self._clickable_icon = bool(clickable_icon)
        self.muted = False
        self._track_dragging = False
        self._icon_press = False
        self._press_pos_x = 0.0
        self._hover = 0.0
        self._hover_spring = SpringValue(0.0, response=0.10, parent=self, epsilon=0.01)
        self._hover_spring.value_changed.connect(self._on_hover)
        self.setFixedHeight(18 if self.compact else 21)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        if self._clickable_icon:
            self.setMouseTracking(True)

    def _on_hover(self, value: float):
        self._hover = max(0.0, min(1.0, float(value)))
        self.update()

    def set_icon_name(self, name: str):
        if name != self.icon_name:
            self.icon_name = name
            self.update()

    def set_muted(self, muted: bool):
        val = bool(muted)
        if val != self.muted:
            self.muted = val
            self.update()

    def _value_for_pos(self, pos_x: float) -> int:
        h = float(max(12, self.height()))
        pad = h / 2.0
        span = max(1.0, float(self.width()) - h)
        ratio = max(0.0, min(1.0, (float(pos_x) - pad) / span))
        return int(round(self.minimum() + ratio * (self.maximum() - self.minimum())))

    def enterEvent(self, event):
        self._hover_spring.set_target(1.0, animate=self.isVisible())
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hover_spring.set_target(0.0, animate=self.isVisible())
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.orientation() == Qt.Orientation.Horizontal and self.isEnabled():
            pos_x = float(event.position().x())
            if self._clickable_icon and pos_x <= float(self.height()) + 2.0:
                self._icon_press = True
                self._track_dragging = False
                self._press_pos_x = pos_x
                event.accept()
                return
            self._icon_press = False
            self._track_dragging = True
            self.setSliderDown(True)
            self.setValue(self._value_for_pos(pos_x))
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._icon_press and (event.buttons() & Qt.MouseButton.LeftButton):
            pos_x = float(event.position().x())
            if abs(pos_x - self._press_pos_x) > 3.0:
                self._icon_press = False
                self._track_dragging = True
                self.setSliderDown(True)
                self.setValue(self._value_for_pos(pos_x))
            event.accept()
            return
        if self._track_dragging and (event.buttons() & Qt.MouseButton.LeftButton):
            self.setValue(self._value_for_pos(event.position().x()))
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._icon_press and event.button() == Qt.MouseButton.LeftButton:
            self._icon_press = False
            if float(event.position().x()) <= float(self.height()) + 4.0:
                self.icon_clicked.emit()
            event.accept()
            return
        if self._track_dragging and event.button() == Qt.MouseButton.LeftButton:
            self._track_dragging = False
            self.setValue(self._value_for_pos(event.position().x()))
            self.setSliderDown(False)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def wheelEvent(self, event):
        if not self.isEnabled():
            super().wheelEvent(event)
            return
        delta = event.angleDelta().y()
        if delta:
            step = 1 if (event.modifiers() & Qt.KeyboardModifier.ShiftModifier) else 5
            next_val = self.value() + (step if delta > 0 else -step)
            self.setValue(max(self.minimum(), min(self.maximum(), next_val)))
            event.accept()
            return
        super().wheelEvent(event)

    def paintEvent(self, event):
        t = tokens(self.dark, self.accent, high_contrast=self.high_contrast)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        rad = rect.height() / 2.0

        track_col = _token_color(t["groove"])
        is_light_layered = (not self.dark) and (not self.high_contrast)
        border_col = QColor(17, 24, 39, 26) if is_light_layered else _token_color(t["border"])
        p.setBrush(track_col)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(rect, rad, rad)

        span = max(1, self.maximum() - self.minimum())
        frac = max(0.0, min(1.0, (self.value() - self.minimum()) / float(span)))
        has_fill = frac > 0.001

        clip = QPainterPath()
        clip.addRoundedRect(rect, rad, rad)
        p.save()
        p.setClipPath(clip)

        fill_w = (rect.height() + frac * max(0.0, rect.width() - rect.height())) if has_fill else 0.0
        if has_fill:
            if is_light_layered:
                if not self.isEnabled():
                    base_fill = QColor(255, 255, 255, 115)
                elif self.muted:
                    base_fill = QColor(255, 255, 255, 148)
                else:
                    base_fill = QColor("#FFFFFF")
                pill_rect = QRectF(rect.left() + 0.5, rect.top() + 0.5, max(rect.height() - 1.0, fill_w - 1.0), rect.height() - 1.0)
                pill_rad = pill_rect.height() / 2.0
                edge_alpha = 61 if (self.isSliderDown() or self._hover > 0.01) else 41
                p.setBrush(base_fill)
                p.setPen(QPen(QColor(17, 24, 39, edge_alpha), 1.0))
                p.drawRoundedRect(pill_rect, pill_rad, pill_rad)
            else:
                base_fill = QColor("#111827") if (not self.dark and self.high_contrast) else QColor(t["slider_fill"])
                if not self.isEnabled():
                    base_fill = QColor(t["muted"])
                    base_fill.setAlpha(135)
                elif self.muted:
                    base_fill = QColor(base_fill)
                    base_fill.setAlpha(95 if self.dark else 85)
                elif self.isSliderDown() or self._hover > 0.01:
                    lift_target = QColor("#FFFFFF") if self.dark else QColor("#000000")
                    amt = 0.35 if self.isSliderDown() else (0.22 * self._hover)
                    base_fill = _lerp_color(base_fill, lift_target, amt)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(base_fill)
                p.drawRoundedRect(QRectF(rect.left(), rect.top(), fill_w, rect.height()), rad, rad)

            if fill_w >= rect.height() + 5.0 and self.isEnabled():
                notch_h = rect.height() * (0.50 if (self._hover > 0.25 or self.isSliderDown()) else 0.42)
                notch_w = 2.5
                notch_x = rect.left() + fill_w - 7.0
                notch_y = rect.center().y() - notch_h / 2.0
                if is_light_layered:
                    notch_col = QColor(17, 24, 39, 105 if (self._hover > 0.25 or self.isSliderDown()) else 68)
                elif self.dark:
                    notch_col = QColor(17, 24, 39, 85 if self._hover > 0.25 else 55)
                else:
                    notch_col = QColor(255, 255, 255, 165)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(notch_col)
                p.drawRoundedRect(QRectF(notch_x, notch_y, notch_w, notch_h), notch_w / 2.0, notch_w / 2.0)

        if self.icon_name:
            icon_sz = 11.0 if self.compact else 12.0
            glyph_rect = QRectF(
                rect.left() + (rect.height() - icon_sz) / 2.0,
                rect.center().y() - icon_sz / 2.0,
                icon_sz,
                icon_sz,
            )
            if is_light_layered:
                glyph_col = QColor("#111827") if (has_fill and self.isEnabled() and not self.muted) else QColor(t["muted"])
            elif has_fill:
                glyph_col = QColor("#111827") if self.dark else QColor("#FFFFFF")
            else:
                glyph_col = QColor(t["muted"])
            _draw_vector_glyph(p, self.icon_name, glyph_col, glyph_rect)

        p.restore()
        p.setBrush(Qt.BrushStyle.NoBrush)
        if self.hasFocus():
            p.setPen(QPen(_token_color(t["accent"]), 1.5))
        else:
            p.setPen(QPen(border_col, 1.0))
        p.drawRoundedRect(rect, rad, rad)
        p.end()


class CleanComboBox(QComboBox):
    """Flat QComboBox with a crisp vector chevron adapted to light/dark mode."""

    def __init__(self, parent=None, dark: bool = False):
        super().__init__(parent)
        self.dark = dark
        self.high_contrast = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def paintEvent(self, event):
        super().paintEvent(event)
        t = tokens(self.dark, high_contrast=self.high_contrast)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(QColor(t["muted"]), 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        cx = self.width() - 14.0
        cy = self.height() / 2.0
        p.drawLine(QPointF(cx - 3.5, cy - 1.5), QPointF(cx, cy + 2.0))
        p.drawLine(QPointF(cx, cy + 2.0), QPointF(cx + 3.5, cy - 1.5))
        p.end()


class Sparkline(QWidget):
    """A bounded history of actual measurements, without invented seed data."""

    def __init__(self, color="#9CA3AF", max_samples=48, parent=None, fixed_range: tuple[float, float] | None = None):
        super().__init__(parent)
        self.color = QColor(color)
        self.fixed_range = fixed_range
        self._samples = deque(maxlen=max(30, min(60, int(max_samples))))
        self.setMinimumSize(32, 16)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAccessibleName("Recent measurements")

    @property
    def sample_count(self):
        return len(self._samples)

    @property
    def samples(self):
        return tuple(self._samples)

    def sizeHint(self):
        return QSize(64, 18)

    def append(self, value):
        try:
            value = float(value)
        except (TypeError, ValueError, OverflowError):
            return False
        if not math.isfinite(value):
            return False
        self._samples.append(value)
        self.update()
        return True

    def clear(self):
        self._samples.clear()
        self.update()

    def paintEvent(self, event):
        if not self._samples:
            return
        bounds = QRectF(self.rect()).adjusted(2, 3, -2, -3)
        if bounds.width() <= 0 or bounds.height() <= 0:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(
            QPen(
                self.color,
                1.5,
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
                Qt.PenJoinStyle.RoundJoin,
            )
        )
        if self.fixed_range is not None:
            low, high = float(self.fixed_range[0]), float(self.fixed_range[1])
            scale = 1.0
            span = max(1e-9, high - low)
            base_col = QColor(self.color)
            base_col.setAlpha(30)
            p.setPen(QPen(base_col, 1.0))
            p.drawLine(QPointF(bounds.left(), bounds.bottom()), QPointF(bounds.right(), bounds.bottom()))
            p.setPen(
                QPen(
                    self.color,
                    1.5,
                    Qt.PenStyle.SolidLine,
                    Qt.PenCapStyle.RoundCap,
                    Qt.PenJoinStyle.RoundJoin,
                )
            )
            clamped = [max(low, min(high, value)) for value in self._samples]
        else:
            low, high = min(self._samples), max(self._samples)
            scale = max(abs(low), abs(high), 1)
            low, high = low / scale, high / scale
            span = high - low
            clamped = list(self._samples)
        points = [
            QPointF(
                bounds.left() + i * bounds.width() / max(1, self.sample_count - 1),
                bounds.center().y()
                if span == 0
                else bounds.bottom() - ((value / scale - low) / span) * bounds.height(),
            )
            for i, value in enumerate(clamped)
        ]
        if len(points) == 1:
            p.setBrush(self.color)
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(points[0], 1.75, 1.75)
            p.end()
            return
        line = QPainterPath(points[0])
        for previous, point in zip(points, points[1:]):
            midpoint = (previous.x() + point.x()) / 2
            line.cubicTo(QPointF(midpoint, previous.y()), QPointF(midpoint, point.y()), point)
        area = QPainterPath(line)
        area.lineTo(points[-1].x(), bounds.bottom())
        area.lineTo(points[0].x(), bounds.bottom())
        area.closeSubpath()
        fill = QLinearGradient(0, bounds.top(), 0, bounds.bottom())
        top, bottom = QColor(self.color), QColor(self.color)
        top.setAlpha(64)
        bottom.setAlpha(4)
        fill.setColorAt(0, top)
        fill.setColorAt(1, bottom)
        p.fillPath(area, fill)
        p.drawPath(line)
        p.setBrush(self.color)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(points[-1], 2.0, 2.0)
        p.end()
