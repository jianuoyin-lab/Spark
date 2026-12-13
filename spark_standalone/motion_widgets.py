"""Velocity-preserving spring physics and semantically differentiated Windows 11 UI controls."""
from __future__ import annotations

import ctypes
import math
import os
import sys
import time

from PySide6.QtCore import QEasingCurve, QEvent, QObject, QPointF, QRectF, QSize, Qt, QTimer, QVariantAnimation, Signal
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLineEdit, QPushButton, QWidget

SPI_GETCLIENTAREAANIMATION = 0x1042
DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWA_BORDER_COLOR = 34
DWMWCP_ROUND = 2

WM_NCHITTEST = 0x0084
HTLEFT = 10
HTRIGHT = 11
HTTOP = 12
HTTOPLEFT = 13
HTTOPRIGHT = 14
HTBOTTOM = 15
HTBOTTOMLEFT = 16
HTBOTTOMRIGHT = 17


class _WIN32_RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


class _WIN32_POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class _WIN32_MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", ctypes.c_void_p),
        ("message", ctypes.c_uint),
        ("wParam", ctypes.c_size_t),
        ("lParam", ctypes.c_ssize_t),
        ("time", ctypes.c_ulong),
        ("pt", _WIN32_POINT),
    ]


def hit_test_resize_edges(
    x: int, y: int, left: int, top: int, right: int, bottom: int, border: int
) -> int | None:
    """Return Win32 HT* resize code when physical (x, y) falls inside outer window border, else None."""
    if border <= 0 or x < left or x >= right or y < top or y >= bottom:
        return None
    on_left = x < left + border
    on_right = x >= right - border
    on_top = y < top + border
    on_bottom = y >= bottom - border
    if on_top and on_left:
        return HTTOPLEFT
    if on_top and on_right:
        return HTTOPRIGHT
    if on_bottom and on_left:
        return HTBOTTOMLEFT
    if on_bottom and on_right:
        return HTBOTTOMRIGHT
    if on_left:
        return HTLEFT
    if on_right:
        return HTRIGHT
    if on_top:
        return HTTOP
    if on_bottom:
        return HTBOTTOM
    return None


def win32_resize_nchittest(widget: QWidget, message, margin_logical: int = 5) -> tuple[bool, int]:
    """Handle Windows WM_NCHITTEST in physical coordinates so resize cursors never leak into client widgets."""
    if sys.platform != "win32" or widget.isMaximized() or widget.isFullScreen():
        return False, 0
    try:
        msg = _WIN32_MSG.from_address(int(message))
        if msg.message != WM_NCHITTEST or not msg.hwnd:
            return False, 0
        rect = _WIN32_RECT()
        if not ctypes.windll.user32.GetWindowRect(ctypes.c_void_p(msg.hwnd), ctypes.byref(rect)):
            return False, 0
        # Signed 16-bit extraction handles multi-monitor negative screen coordinates accurately
        x = ctypes.c_short(msg.lParam & 0xFFFF).value
        y = ctypes.c_short((msg.lParam >> 16) & 0xFFFF).value
        dpr = max(1.0, float(widget.devicePixelRatioF()))
        border = max(5, int(round(margin_logical * dpr)))
        hit = hit_test_resize_edges(x, y, rect.left, rect.top, rect.right, rect.bottom, border)
        if hit is not None:
            return True, hit
    except Exception:
        return False, 0
    return False, 0


def animations_enabled() -> bool:
    if os.environ.get("SPARK_REDUCED_MOTION") == "1":
        return False
    if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
        return False
    if sys.platform == "win32":
        flag = ctypes.c_int(1)
        if ctypes.windll.user32.SystemParametersInfoW(SPI_GETCLIENTAREAANIMATION, 0, ctypes.byref(flag), 0):
            return bool(flag.value)
    return True


def anim_ms(ms: int) -> int:
    return ms if animations_enabled() else 0


def blend_color(a: QColor, b: QColor, t: float) -> QColor:
    clamped = max(0.0, min(1.0, t))
    return QColor(
        int(round(a.red() + (b.red() - a.red()) * clamped)),
        int(round(a.green() + (b.green() - a.green()) * clamped)),
        int(round(a.blue() + (b.blue() - a.blue()) * clamped)),
        int(round(a.alpha() + (b.alpha() - a.alpha()) * clamped)),
    )


def apply_win11_dwm_style(widget: QWidget) -> None:
    """Apply native Windows 11 rounded corners and subtle hairline border to frameless window."""
    if sys.platform != "win32" or os.environ.get("QT_QPA_PLATFORM") == "offscreen":
        return
    try:
        hwnd = int(widget.winId())
        if not hwnd:
            return
        dwmapi = ctypes.windll.dwmapi
        corner = ctypes.c_int(DWMWCP_ROUND)
        dwmapi.DwmSetWindowAttribute(hwnd, DWMWA_WINDOW_CORNER_PREFERENCE, ctypes.byref(corner), ctypes.sizeof(corner))
        border = ctypes.c_uint(0x00E2DCDC)
        dwmapi.DwmSetWindowAttribute(hwnd, DWMWA_BORDER_COLOR, ctypes.byref(border), ctypes.sizeof(border))
    except Exception:
        pass


class SpringDriver(QObject):
    """60 FPS damped harmonic spring preserving momentum on mid-flight interruption."""

    changed = Signal(float)
    settled = Signal(float)

    def __init__(
        self,
        initial: float = 0.0,
        *,
        stiffness: float = 400.0,
        damping: float = 26.0,
        precision: float = 0.002,
        parent: QObject | None = None,
    ):
        super().__init__(parent)
        self.value = float(initial)
        self.target = float(initial)
        self.velocity = 0.0
        self.stiffness = float(stiffness)
        self.damping = float(damping)
        self.precision = float(precision)
        self._last_ts = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._step)

    @property
    def is_running(self) -> bool:
        return self._timer.isActive()

    def set_immediate(self, value: float) -> None:
        self._timer.stop()
        self.value = float(value)
        self.target = float(value)
        self.velocity = 0.0
        self.changed.emit(self.value)

    def animate_to(self, target: float, *, impulse: float = 0.0) -> None:
        self.target = float(target)
        if not animations_enabled():
            self.set_immediate(self.target)
            self.settled.emit(self.value)
            return
        self.velocity += float(impulse)
        if abs(self.value - self.target) < self.precision and abs(self.velocity) < self.precision:
            self.set_immediate(self.target)
            self.settled.emit(self.value)
            return
        if not self._timer.isActive():
            self._last_ts = time.monotonic()
            self._timer.start()

    def _step(self) -> None:
        now = time.monotonic()
        dt = min(0.032, max(0.001, now - self._last_ts))
        self._last_ts = now
        # Sub-step semi-implicit Euler for unconditional numerical stability
        sub_dt = dt * 0.5
        for _ in range(2):
            accel = -self.stiffness * (self.value - self.target) - self.damping * self.velocity
            self.velocity += accel * sub_dt
            self.value += self.velocity * sub_dt

        if abs(self.value - self.target) < self.precision and abs(self.velocity) < self.precision:
            self.value = self.target
            self.velocity = 0.0
            self._timer.stop()
            self.changed.emit(self.value)
            self.settled.emit(self.value)
        else:
            self.changed.emit(self.value)


class WinCaptionButton(QPushButton):
    """Windows 11 Fluent caption button with directionally distinct micro-feedback per control."""

    def __init__(self, kind: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.kind = kind
        self._hovered = False
        self._pressed = False
        self._maximized = False
        self._hover_t = 0.0
        self._press_t = 0.0
        self.setFixedSize(36, 30)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        self._hover_anim = QVariantAnimation(self)
        self._hover_anim.valueChanged.connect(self._on_hover_t)
        self._press_anim = QVariantAnimation(self)
        self._press_anim.valueChanged.connect(self._on_press_t)

    def set_maximized(self, maximized: bool) -> None:
        if self._maximized != maximized:
            self._maximized = maximized
            self.update()

    def _on_hover_t(self, v: float) -> None:
        self._hover_t = float(v)
        self.update()

    def _on_press_t(self, v: float) -> None:
        self._press_t = float(v)
        self.update()

    def _run(self, anim: QVariantAnimation, start: float, end: float, duration: int) -> None:
        anim.stop()
        ms = anim_ms(duration)
        if ms <= 0:
            if anim is self._hover_anim:
                self._hover_t = end
            else:
                self._press_t = end
            self.update()
            return
        anim.setStartValue(start)
        anim.setEndValue(end)
        anim.setDuration(ms)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.start()

    def enterEvent(self, event) -> None:
        self._hovered = True
        self._run(self._hover_anim, self._hover_t, 1.0, 110)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hovered = False
        self._pressed = False
        self._run(self._hover_anim, self._hover_t, 0.0, 140)
        self._run(self._press_anim, self._press_t, 0.0, 120)
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._pressed = True
            self._run(self._press_anim, self._press_t, 1.0, 80)
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        self._pressed = False
        self._run(self._press_anim, self._press_t, 0.0, 140)
        super().mouseReleaseEvent(event)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect())

        dark = isinstance(self.parentWidget(), UnifiedToolbar)
        if self.kind == "close":
            hover_bg = blend_color(QColor(196, 43, 28, 0), QColor("#E10600"), self._hover_t)
            bg = blend_color(hover_bg, QColor("#A0090C"), self._press_t)
            fg = blend_color(QColor("#F6F6F4" if dark else "#5A5A60"), QColor("#FFFFFF"), max(self._hover_t, self._press_t))
        elif dark:
            bg = QColor(255, 255, 255, int(32 * self._hover_t + 30 * self._press_t))
            fg = QColor("#F6F6F4")
        else:
            hover_bg = blend_color(QColor(238, 238, 243, 0), QColor("#EEEEF3"), self._hover_t)
            bg = blend_color(hover_bg, QColor("#E2E2E8"), self._press_t)
            fg = blend_color(QColor("#5A5A60"), QColor("#1D1D1F"), max(self._hover_t, self._press_t))

        if bg.alpha() > 0:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(bg)
            painter.drawRoundedRect(rect.adjusted(1, 1, -1, -1), 6, 6)

        cx, cy = rect.center().x(), rect.center().y()
        painter.setPen(QPen(fg, 1.15, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        painter.setBrush(Qt.BrushStyle.NoBrush)

        if self.kind == "min":
            # Semantic downward dip toward taskbar
            dy = self._hover_t * 3.0 + self._press_t * 1.8
            painter.drawLine(QPointF(cx - 4.5, cy + dy), QPointF(cx + 4.5, cy + dy))
        elif self.kind == "max":
            # Semantic outward expand (or inward contract when maximized)
            delta = (-1.3 if self._maximized else 2.0) * (self._hover_t + self._press_t * 0.5)
            if self._maximized:
                s = 7.0 + delta
                painter.drawRoundedRect(QRectF(cx - 4.5, cy - 2.5, s, s), 1.0, 1.0)
                path = QPainterPath()
                path.moveTo(QPointF(cx - 2.0, cy - 2.5))
                path.lineTo(QPointF(cx - 2.0, cy - 4.5))
                path.lineTo(QPointF(cx + 4.5, cy - 4.5))
                path.lineTo(QPointF(cx + 4.5, cy + 2.0))
                path.lineTo(QPointF(cx + 2.5, cy + 2.0))
                painter.drawPath(path)
            else:
                half = 4.5 + delta
                painter.drawRoundedRect(QRectF(cx - half, cy - half, half * 2, half * 2), 1.2, 1.2)
        else:
            painter.save()
            painter.translate(cx, cy)
            painter.rotate(90.0 * self._hover_t + 30.0 * self._press_t)
            painter.drawLine(QPointF(-4.2, -4.2), QPointF(4.2, 4.2))
            painter.drawLine(QPointF(4.2, -4.2), QPointF(-4.2, 4.2))
            painter.restore()


class UnifiedToolbar(QFrame):
    """Draggable Windows 11 unified toolbar replacing the legacy titlebar strip."""

    double_clicked = Signal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("toolbar")
        self.setFixedHeight(52)

    def paintEvent(self, event):
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.translate(0, self.height() - 3)
        p.shear(-0.8, 0)
        finish = self.width() - 57
        p.fillRect(QRectF(0, 0, finish, 3), QColor("#E10600"))
        p.fillRect(QRectF(finish + 4, 0, 9, 3), QColor("#E10600"))
        p.fillRect(QRectF(finish + 17, 0, 9, 3), QColor("#FFCF00"))

    def _on_empty_space(self, pos) -> bool:
        child = self.childAt(pos)
        return child is None or child is self

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._on_empty_space(event.position().toPoint()):
            handle = self.window().windowHandle()
            if handle is not None:
                handle.startSystemMove()
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._on_empty_space(event.position().toPoint()):
            self.double_clicked.emit()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


class SmoothProgressBar(QWidget):
    """Real-event smooth progress bar (600ms cubic-bezier(0.33, 1, 0.68, 1) translateX fill + luminous tip)."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._value = 0.0
        self._target = 0.0
        self._completed = False
        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(self.reset_hidden)
        self.setFixedHeight(3)
        self.hide()

        self._anim = QVariantAnimation(self)
        self._anim.valueChanged.connect(self._on_value)

    @property
    def current_value(self) -> float:
        return self._value

    def _on_value(self, value: float) -> None:
        self._value = float(value)
        self.update()

    def start_progress(self, initial: float = 0.0) -> None:
        self._hide_timer.stop()
        self._completed = False
        self._anim.stop()
        self._value = 0.0
        self._target = 0.0
        self.show()
        if initial > 0.0:
            self.set_progress(initial)
        else:
            self.update()

    def set_progress(self, value: float) -> None:
        self._hide_timer.stop()
        target = max(0.0, min(1.0, float(value)))
        self._target = target
        if not self.isVisible():
            self.show()
        self._anim.stop()
        ms = anim_ms(600)
        if ms <= 0:
            self._value = target
            self.update()
            return
        self._anim.setStartValue(self._value)
        self._anim.setEndValue(target)
        self._anim.setDuration(ms)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.start()

    def complete(self, *, success: bool = True) -> None:
        self._completed = success
        self.set_progress(1.0)
        self._hide_timer.start(1000 if success else 500)

    def reset_hidden(self) -> None:
        self._hide_timer.stop()
        self._anim.stop()
        self._value = 0.0
        self._target = 0.0
        self._completed = False
        self.hide()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect())
        painter.fillRect(rect, QColor("#ECECF1"))
        if self._value <= 0.001:
            return
        clip = QPainterPath()
        clip.addRect(rect)
        painter.setClipPath(clip)
        tx = -(1.0 - self._value) * rect.width()
        fill_rect = rect.translated(tx, 0.0)
        color = QColor("#FFC900" if self._completed else "#E10600")
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawRoundedRect(fill_rect, 1.5, 1.5)

        # Subtle luminous tip at the advancing edge while active
        if not self._completed and 0.02 < self._value < 0.99:
            head_x = fill_rect.right()
            tip = QLinearGradient(head_x - 24.0, 0.0, head_x, 0.0)
            tip.setColorAt(0.0, QColor(255, 255, 255, 0))
            tip.setColorAt(1.0, QColor(255, 255, 255, 115))
            painter.fillRect(QRectF(head_x - 24.0, 0.0, 24.0, rect.height()), tip)


class SearchField(QWidget):
    """Search field with lens-tilt focus micro-interaction and smooth focus ring."""

    textChanged = Signal(str)

    def __init__(self, placeholder: str = "搜索好友", parent: QWidget | None = None):
        super().__init__(parent)
        self._focus_t = 0.0
        self._hover_t = 0.0
        self.setFixedHeight(32)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)

        self._focus_anim = QVariantAnimation(self)
        self._focus_anim.valueChanged.connect(self._on_focus_t)
        self._hover_anim = QVariantAnimation(self)
        self._hover_anim.valueChanged.connect(self._on_hover_t)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(26, 0, 6, 0)
        layout.setSpacing(0)

        self._edit = QLineEdit(self)
        self._edit.setObjectName("searchInner")
        self._edit.setPlaceholderText(placeholder)
        self._edit.setClearButtonEnabled(True)
        self._edit.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self._edit.textChanged.connect(self.textChanged.emit)
        self._edit.installEventFilter(self)
        layout.addWidget(self._edit, 1)

    def text(self) -> str:
        return self._edit.text()

    def setText(self, text: str) -> None:
        self._edit.setText(text)

    def setEnabled(self, enabled: bool) -> None:
        super().setEnabled(enabled)
        self._edit.setEnabled(enabled)
        self.update()

    def focus_and_select(self) -> None:
        if self.isEnabled():
            self._edit.setFocus(Qt.FocusReason.ShortcutFocusReason)
            self._edit.selectAll()

    def _on_focus_t(self, value: float) -> None:
        self._focus_t = float(value)
        self.update()

    def _on_hover_t(self, value: float) -> None:
        self._hover_t = float(value)
        self.update()

    def _run(self, anim: QVariantAnimation, start: float, end: float, duration: int) -> None:
        anim.stop()
        ms = anim_ms(duration)
        if ms <= 0:
            if anim is self._focus_anim:
                self._focus_t = end
            else:
                self._hover_t = end
            self.update()
            return
        anim.setStartValue(start)
        anim.setEndValue(end)
        anim.setDuration(ms)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.start()

    def enterEvent(self, event) -> None:
        if self.isEnabled():
            self._run(self._hover_anim, self._hover_t, 1.0, 130)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._run(self._hover_anim, self._hover_t, 0.0, 150)
        super().leaveEvent(event)

    def eventFilter(self, obj, event) -> bool:
        if obj is self._edit:
            if event.type() == QEvent.Type.FocusIn:
                self._run(self._focus_anim, self._focus_t, 1.0, 170)
            elif event.type() == QEvent.Type.FocusOut:
                self._run(self._focus_anim, self._focus_t, 0.0, 150)
        return super().eventFilter(obj, event)

    def mousePressEvent(self, event) -> None:
        if self.isEnabled():
            self._edit.setFocus(Qt.FocusReason.MouseFocusReason)
        super().mousePressEvent(event)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        t = self._focus_t
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)

        base_bg = blend_color(QColor("#F2F2F0"), QColor("#EBEBEA"), self._hover_t * (1.0 - t))
        bg = blend_color(base_bg, QColor("#FFFFFF"), t)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(bg)
        painter.drawRoundedRect(rect, 7, 7)

        if t > 0.02:
            ring = QColor(219, 8, 9, int(220 * t))
            painter.setPen(QPen(ring, 1.25))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(rect, 7, 7)

        # Magnifier tilts 10 deg on focus and slightly enlarges on hover (semantic inspect cue)
        icon_color = QColor("#C7C7CC") if not self.isEnabled() else blend_color(QColor("#727276"), QColor("#D4090B"), t)
        painter.save()
        cy = self.height() / 2.0
        painter.translate(14.0, cy)
        scale = 1.0 + 0.07 * self._hover_t + 0.04 * t
        painter.scale(scale, scale)
        if t > 0.01:
            painter.rotate(10.0 * t)
        painter.setPen(QPen(icon_color, 1.35, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(QPointF(-1.0, -0.8), 3.9, 3.9)
        painter.drawLine(QPointF(1.9, 2.1), QPointF(4.5, 4.7))
        painter.restore()


class _ToolbarBaseButton(QPushButton):
    """Shared hover/press tone track for toolbar buttons; each subclass paints its own semantic icon & motion."""

    def __init__(self, text: str, parent: QWidget | None = None):
        super().__init__(text, parent)
        self._hovered = False
        self._pressed = False
        self._hover_t = 0.0
        self.setMinimumHeight(28)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        font = QFont("Microsoft YaHei UI", 9)
        font.setPixelSize(13)
        font.setWeight(QFont.Weight.Medium)
        self.setFont(font)
        self._hover_anim = QVariantAnimation(self)
        self._hover_anim.valueChanged.connect(self._on_hover_t)

    def _on_hover_t(self, v: float) -> None:
        self._hover_t = float(v)
        self.update()

    def _animate_hover(self, target: float, duration: int) -> None:
        self._hover_anim.stop()
        ms = anim_ms(duration)
        if ms <= 0:
            self._hover_t = target
            self.update()
            return
        self._hover_anim.setStartValue(self._hover_t)
        self._hover_anim.setEndValue(target)
        self._hover_anim.setDuration(ms)
        self._hover_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._hover_anim.start()

    def enterEvent(self, event) -> None:
        self._hovered = True
        if self.isEnabled():
            self._animate_hover(1.0, 110)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hovered = False
        self._pressed = False
        self._animate_hover(0.0, 140)
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.isEnabled():
            self._pressed = True
            self.update()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        self._pressed = False
        self.update()
        super().mouseReleaseEvent(event)

    def _paint_pill_bg(self, painter: QPainter, rect: QRectF) -> QColor:
        if isinstance(self.parentWidget(), UnifiedToolbar):
            if not self.isEnabled():
                return QColor("#96989A")
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(255, 255, 255, 52 if self._pressed else int(32 * self._hover_t)))
            painter.drawRoundedRect(rect, 6, 6)
            return QColor("#F9F9F7")
        if not self.isEnabled():
            return QColor("#C7C7CC")
        bg = QColor("#E5E5EA") if self._pressed else QColor(239, 239, 243, int(255 * self._hover_t))
        if bg.alpha() > 0:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(bg)
            painter.drawRoundedRect(rect, 7, 7)
        return blend_color(QColor("#3A3A3C"), QColor("#1D1D1F"), self._hover_t)


class SelectAllButton(_ToolbarBaseButton):
    """Semantic batch-toggle button: vertical label slide + 180-deg flip icon (no generic scale)."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__("全选", parent)
        self._prev_text: str | None = None
        self._slide_t = 1.0
        self._slide_dir = 1
        self._all_selected = False
        self._partial = False
        self._slide_anim = QVariantAnimation(self)
        self._slide_anim.valueChanged.connect(self._on_slide)

    def sizeHint(self) -> QSize:
        fm = self.fontMetrics()
        w = max(fm.horizontalAdvance("全选"), fm.horizontalAdvance("清空")) + 14 + 18
        return QSize(max(w, 58), 28)

    def _on_slide(self, v: float) -> None:
        self._slide_t = float(v)
        if self._slide_t >= 1.0:
            self._prev_text = None
        self.update()

    def set_mode_text(self, text: str, all_selected: bool, partial: bool = False) -> None:
        old = self.text()
        self._all_selected = all_selected
        self._partial = partial
        self.setAccessibleName("部分已选，点击全选" if partial else text)
        if old != text and anim_ms(160) > 0:
            self._prev_text = old
            self._slide_dir = 1 if all_selected else -1
            self._slide_anim.stop()
            self._slide_anim.setStartValue(0.0)
            self._slide_anim.setEndValue(1.0)
            self._slide_anim.setDuration(160)
            self._slide_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            self._slide_anim.start()
        else:
            self._prev_text = None
            self._slide_t = 1.0
        super().setText(text)
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        fg = self._paint_pill_bg(painter, rect)

        # Mini batch-check icon that horizontally flips 180 deg across mode switch
        cx = rect.left() + 13.0
        cy = rect.center().y()
        t = self._slide_t
        flip_scale_x = abs(math.cos(t * math.pi)) if self._prev_text is not None else 1.0
        show_filled = self._all_selected if t >= 0.5 or self._prev_text is None else (not self._all_selected)

        painter.save()
        painter.translate(cx, cy)
        painter.scale(max(0.08, flip_scale_x), 1.0)
        if self._partial and self.isEnabled():
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#29282B"))
            painter.drawEllipse(QRectF(-6, -6, 12, 12))
            painter.setPen(QPen(QColor("#FFFFFF"), 1.5))
            painter.drawLine(QPointF(-3, 0), QPointF(3, 0))
        elif show_filled and self.isEnabled():
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#29282B"))
            painter.drawEllipse(QRectF(-6, -6, 12, 12))
            painter.setPen(QPen(QColor("#FFFFFF"), 1.35, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            painter.drawLine(QPointF(-2.5, 0.2), QPointF(-0.6, 2.1))
            painter.drawLine(QPointF(-0.6, 2.1), QPointF(2.7, -1.8))
        else:
            painter.setPen(QPen(fg, 1.25))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(QRectF(-4.6, -4.6, 9.2, 9.2))
        painter.restore()

        text_slot = QRectF(rect.left() + 23.0, rect.top() + 2.0, rect.width() - 28.0, rect.height() - 4.0)
        painter.setFont(self.font())
        painter.save()
        painter.setClipRect(text_slot)
        if self._prev_text is not None and t < 1.0:
            dy = 11.0 * self._slide_dir
            c_old = QColor(fg)
            c_old.setAlpha(int((1.0 - t) * 255))
            painter.setPen(c_old)
            painter.drawText(text_slot.translated(0.0, -dy * t), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self._prev_text)
            c_new = QColor(fg)
            c_new.setAlpha(int(t * 255))
            painter.setPen(c_new)
            painter.drawText(text_slot.translated(0.0, dy * (1.0 - t)), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self.text())
        else:
            painter.setPen(fg)
            painter.drawText(text_slot, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self.text())
        painter.restore()


class RefreshButton(_ToolbarBaseButton):
    """Semantic sync button: wind-up -32 deg on press, smooth spin while scanning, coast to 360 deg on stop."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__("刷新", parent)
        self._angle = 0.0
        self._spinning = False
        self._wind_anim = QVariantAnimation(self)
        self._wind_anim.valueChanged.connect(self._on_angle)
        self._spin_anim = QVariantAnimation(self)
        self._spin_anim.setDuration(860)
        self._spin_anim.setLoopCount(-1)
        self._spin_anim.valueChanged.connect(self._on_angle)

    def sizeHint(self) -> QSize:
        fm = self.fontMetrics()
        return QSize(max(fm.horizontalAdvance(self.text()) + 32, 62), 28)

    def _on_angle(self, v: float) -> None:
        self._angle = float(v)
        self.update()

    def _animate_angle(self, start: float, end: float, duration: int, easing: QEasingCurve.Type) -> None:
        self._wind_anim.stop()
        ms = anim_ms(duration)
        if ms <= 0:
            self._angle = end % 360.0
            self.update()
            return
        self._wind_anim.setStartValue(start)
        self._wind_anim.setEndValue(end)
        self._wind_anim.setDuration(ms)
        self._wind_anim.setEasingCurve(easing)
        self._wind_anim.start()

    def set_spinning(self, active: bool) -> None:
        if active == self._spinning:
            return
        self._spinning = active
        if active:
            self._wind_anim.stop()
            if animations_enabled():
                self._spin_anim.stop()
                self._spin_anim.setStartValue(self._angle)
                self._spin_anim.setEndValue(self._angle + 360.0)
                self._spin_anim.start()
        else:
            self._spin_anim.stop()
            # Coast smoothly to the nearest clean 360 deg home angle instead of snapping
            normalized = self._angle % 360.0
            if normalized > 1.0 and animations_enabled():
                remaining = 360.0 - normalized
                duration = max(140, int(remaining / 360.0 * 420))
                self._animate_angle(normalized, 360.0, duration, QEasingCurve.Type.OutCubic)
            else:
                self._angle = 0.0
                self.update()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.isEnabled() and not self._spinning:
            # Counter-clockwise wind-up torque
            self._animate_angle(self._angle, -32.0, 110, QEasingCurve.Type.OutCubic)
        super().mousePressEvent(event)

    def leaveEvent(self, event) -> None:
        if self._pressed and not self._spinning:
            self._animate_angle(self._angle, 0.0, 150, QEasingCurve.Type.OutCubic)
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if not self._spinning and not self.rect().contains(event.position().toPoint()):
            self._animate_angle(self._angle, 0.0, 150, QEasingCurve.Type.OutCubic)
        super().mouseReleaseEvent(event)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        fg = self._paint_pill_bg(painter, rect)

        cx = rect.left() + 14.0
        cy = rect.center().y()
        painter.save()
        painter.translate(cx, cy)
        painter.rotate(self._angle)
        icon_fg = QColor("#FFCF00") if self._spinning else fg
        painter.setPen(QPen(icon_fg, 1.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawArc(QRectF(-5.0, -5.0, 10.0, 10.0), 35 * 16, 285 * 16)
        rad = math.radians(-35)
        ax, ay = 5.0 * math.cos(rad), 5.0 * math.sin(rad)
        painter.drawLine(QPointF(ax, ay), QPointF(ax - 2.9, ay - 0.5))
        painter.drawLine(QPointF(ax, ay), QPointF(ax + 0.4, ay - 2.9))
        painter.restore()

        painter.setPen(fg)
        painter.setFont(self.font())
        painter.drawText(QRectF(rect.left() + 25.0, rect.top(), rect.width() - 28.0, rect.height()),
                         Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self.text())


class LoginButton(_ToolbarBaseButton):
    """Semantic portal-entry button: rightward arrow glide on hover/press + calm breathing dot while awaiting Chrome."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__("登录", parent)
        self._arrow_x = 0.0
        self._waiting = False
        self._pulse = 1.0
        self._arrow_anim = QVariantAnimation(self)
        self._arrow_anim.valueChanged.connect(self._on_arrow)
        self._pulse_anim = QVariantAnimation(self)
        self._pulse_anim.setStartValue(0.32)
        self._pulse_anim.setKeyValueAt(0.5, 1.0)
        self._pulse_anim.setEndValue(0.32)
        self._pulse_anim.setDuration(1500)
        self._pulse_anim.setEasingCurve(QEasingCurve.Type.InOutSine)
        self._pulse_anim.setLoopCount(-1)
        self._pulse_anim.valueChanged.connect(self._on_pulse)

    def sizeHint(self) -> QSize:
        fm = self.fontMetrics()
        return QSize(max(fm.horizontalAdvance(self.text()) + 30, 60), 28)

    def _on_arrow(self, v: float) -> None:
        self._arrow_x = float(v)
        self.update()

    def _on_pulse(self, v: float) -> None:
        self._pulse = float(v)
        self.update()

    def _move_arrow(self, target: float, duration: int) -> None:
        self._arrow_anim.stop()
        ms = anim_ms(duration)
        if ms <= 0:
            self._arrow_x = target
            self.update()
            return
        self._arrow_anim.setStartValue(self._arrow_x)
        self._arrow_anim.setEndValue(target)
        self._arrow_anim.setDuration(ms)
        self._arrow_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._arrow_anim.start()

    def set_waiting(self, waiting: bool) -> None:
        self._waiting = waiting
        if waiting and animations_enabled():
            if self._pulse_anim.state() != QVariantAnimation.State.Running:
                self._pulse_anim.start()
        else:
            self._pulse_anim.stop()
            self._pulse = 1.0
        self.update()

    def enterEvent(self, event) -> None:
        if self.isEnabled():
            self._move_arrow(2.2, 150)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._move_arrow(0.0, 160)
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.isEnabled():
            self._move_arrow(3.8, 90)
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        self._move_arrow(2.2 if self._hovered else 0.0, 150)
        super().mouseReleaseEvent(event)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        fg = self._paint_pill_bg(painter, rect)

        cx = rect.left() + 13.0
        cy = rect.center().y()
        if self._waiting:
            # Calm breathing dot indicating external Chrome login wait
            dot = QColor(255, 207, 0, int(255 * self._pulse))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(dot)
            painter.drawEllipse(QRectF(cx - 3.5, cy - 3.5, 7.0, 7.0))
        else:
            # Portal bracket + sliding arrow entering right
            painter.setPen(QPen(fg, 1.35, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            bracket = QPainterPath()
            bracket.moveTo(QPointF(cx + 0.5, cy - 4.4))
            bracket.lineTo(QPointF(cx + 4.2, cy - 4.4))
            bracket.lineTo(QPointF(cx + 4.2, cy + 4.4))
            bracket.lineTo(QPointF(cx + 0.5, cy + 4.4))
            painter.drawPath(bracket)
            ax = cx - 4.2 + self._arrow_x
            painter.drawLine(QPointF(ax, cy), QPointF(ax + 5.0, cy))
            painter.drawLine(QPointF(ax + 2.6, cy - 2.3), QPointF(ax + 5.0, cy))
            painter.drawLine(QPointF(ax + 2.6, cy + 2.3), QPointF(ax + 5.0, cy))

        painter.setPen(fg)
        painter.setFont(self.font())
        painter.drawText(QRectF(rect.left() + 24.0, rect.top(), rect.width() - 27.0, rect.height()),
                         Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self.text())


class SendActionButton(QPushButton):
    """Primary launch button: weighted sink press, rolling digits, smooth color morph,
    path-drawn success check, busy shimmer, and damped horizontal shake on failure."""

    def __init__(self, text: str = "续火花", parent: QWidget | None = None):
        super().__init__(text, parent)
        self._hovered = False
        self._pressed = False
        self._busy_mode = False
        self._success_mode = False
        self._retry_mode = False
        self._sink_y = 0.0
        self._shake_x = 0.0
        self._check_t = 0.0
        self._shimmer_pos = -0.35
        self._bg_color = QColor("#D7090C")
        self._bg_start = QColor("#D7090C")
        self._bg_target = QColor("#D7090C")
        self._badge_count: int | None = None
        self._badge_prev: int | None = None
        self._badge_dir = 1
        self._badge_t = 1.0

        self.setMinimumHeight(41)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        font = QFont("Microsoft YaHei UI", 9)
        font.setPixelSize(13)
        font.setWeight(QFont.Weight.DemiBold)
        self.setFont(font)

        self._sink_spring = SpringDriver(0.0, stiffness=520.0, damping=32.0, parent=self)
        self._sink_spring.changed.connect(self._on_sink)

        self._color_anim = QVariantAnimation(self)
        self._color_anim.valueChanged.connect(self._on_color_t)

        self._badge_anim = QVariantAnimation(self)
        self._badge_anim.valueChanged.connect(self._on_badge_t)

        self._check_anim = QVariantAnimation(self)
        self._check_anim.valueChanged.connect(self._on_check_t)

        self._shake_anim = QVariantAnimation(self)
        self._shake_anim.valueChanged.connect(self._on_shake_t)

        self._shimmer_anim = QVariantAnimation(self)
        self._shimmer_anim.setStartValue(-0.35)
        self._shimmer_anim.setEndValue(1.35)
        self._shimmer_anim.setDuration(1400)
        self._shimmer_anim.setEasingCurve(QEasingCurve.Type.InOutSine)
        self._shimmer_anim.setLoopCount(-1)
        self._shimmer_anim.valueChanged.connect(self._on_shimmer)

    def sizeHint(self) -> QSize:
        fm = self.fontMetrics()
        icon_extra = 17 if self._success_mode else 0
        return QSize(max(fm.horizontalAdvance(self.text()) + icon_extra + 40, 126), 41)

    def setText(self, text: str) -> None:
        super().setText(text)
        self.updateGeometry()
        self.update()

    def _desired_bg(self) -> QColor:
        if self._success_mode:
            return QColor("#FDD000")
        if self._busy_mode:
            return QColor("#494B4E")
        if not self.isEnabled():
            return QColor("#3B3D40")
        if self._retry_mode:
            return QColor("#920003" if self._pressed else ("#E10600" if self._hovered else "#C1090B"))
        if self._pressed:
            return QColor("#AD0507")
        if self._hovered:
            return QColor("#F10D0D")
        return QColor("#D7090C")

    def _transition_bg(self, duration: int = 200) -> None:
        target = self._desired_bg()
        if target == self._bg_target and self._color_anim.state() == QVariantAnimation.State.Running:
            return
        self._bg_start = QColor(self._bg_color)
        self._bg_target = target
        self._color_anim.stop()
        ms = anim_ms(duration)
        if ms <= 0:
            self._bg_color = target
            self.update()
            return
        self._color_anim.setStartValue(0.0)
        self._color_anim.setEndValue(1.0)
        self._color_anim.setDuration(ms)
        self._color_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._color_anim.start()

    def _on_sink(self, v: float) -> None:
        self._sink_y = float(v)
        self.update()

    def _on_color_t(self, t: float) -> None:
        self._bg_color = blend_color(self._bg_start, self._bg_target, float(t))
        self.update()

    def _on_badge_t(self, t: float) -> None:
        self._badge_t = float(t)
        if self._badge_t >= 1.0:
            self._badge_prev = None
        self.update()

    def _on_check_t(self, t: float) -> None:
        self._check_t = float(t)
        self.update()

    def _on_shake_t(self, t: float) -> None:
        p = float(t)
        self._shake_x = math.sin(p * math.pi * 4.0) * 3.5 * (1.0 - p)
        self.update()

    def _on_shimmer(self, v: float) -> None:
        self._shimmer_pos = float(v)
        self.update()

    def setEnabled(self, enabled: bool) -> None:
        super().setEnabled(enabled)
        self._transition_bg(160)

    def set_count_label(self, prefix: str, count: int | None, *, retry: bool = False) -> None:
        was_retry = self._retry_mode
        self._retry_mode = retry
        self._success_mode = False
        prev = self._badge_count
        self._badge_count = count
        self._transition_bg(200)
        if retry and not was_retry:
            self.trigger_error_shake()
        if count is None:
            self._badge_prev = None
            self._badge_t = 1.0
            self.setText(prefix)
            return

        new_text = f"{prefix} ({count})"
        if prev is not None and prev != count and anim_ms(160) > 0:
            self._badge_prev = prev
            self._badge_dir = 1 if count > prev else -1
            self._badge_anim.stop()
            self._badge_anim.setStartValue(0.0)
            self._badge_anim.setEndValue(1.0)
            self._badge_anim.setDuration(160)
            self._badge_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            self._badge_anim.start()
        else:
            self._badge_prev = None
            self._badge_t = 1.0
        self.setText(new_text)

    def trigger_error_shake(self) -> None:
        self._shake_anim.stop()
        ms = anim_ms(260)
        if ms <= 0:
            self._shake_x = 0.0
            return
        self._shake_anim.setStartValue(0.0)
        self._shake_anim.setEndValue(1.0)
        self._shake_anim.setDuration(ms)
        self._shake_anim.start()

    def set_busy_shimmer(self, active: bool) -> None:
        self._busy_mode = active
        if active:
            self._success_mode = False
            self._retry_mode = False
            self._badge_count = None
            self._badge_prev = None
            if animations_enabled() and self._shimmer_anim.state() != QVariantAnimation.State.Running:
                self._shimmer_pos = -0.35
                self._shimmer_anim.start()
        else:
            self._shimmer_anim.stop()
            self._shimmer_pos = -0.35
        self._transition_bg(200)

    def set_success_state(self, active: bool, text: str = "") -> None:
        self._success_mode = active
        self._busy_mode = False
        self._retry_mode = False
        self._shimmer_anim.stop()
        if active:
            self._badge_count = None
            self._badge_prev = None
            if text:
                self.setText(text)
            self._check_anim.stop()
            ms = anim_ms(260)
            if ms <= 0:
                self._check_t = 1.0
            else:
                self._check_anim.setStartValue(0.0)
                self._check_anim.setEndValue(1.0)
                self._check_anim.setDuration(ms)
                self._check_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
                self._check_anim.start()
        else:
            self._check_anim.stop()
            self._check_t = 0.0
        self._transition_bg(240)

    def enterEvent(self, event) -> None:
        self._hovered = True
        self._transition_bg(120)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hovered = False
        if self._pressed:
            self._pressed = False
            self._sink_spring.animate_to(0.0)
        self._transition_bg(150)
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.isEnabled():
            self._pressed = True
            # Weighted downward sink (+1.5px) rather than generic zoom
            self._sink_spring.animate_to(1.5)
            self._transition_bg(80)
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._pressed and not self.rect().contains(event.position().toPoint()):
            self._pressed = False
            self._sink_spring.animate_to(0.0)
            self._transition_bg(120)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if self._pressed or self._sink_y != 0.0:
            self._pressed = False
            self._sink_spring.animate_to(0.0, impulse=-14.0)
            self._transition_bg(140)
        super().mouseReleaseEvent(event)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        draw_rect = QRectF(self.rect()).adjusted(0.5, 1.5, -0.5, -1.5).translated(self._shake_x, self._sink_y)

        path = QPainterPath()
        path.addRoundedRect(draw_rect, 8.0, 8.0)
        painter.fillPath(path, self._bg_color)
        if self.isEnabled() and not (self._success_mode or self._busy_mode or self._retry_mode):
            painter.save()
            painter.setClipPath(path)
            painter.translate(draw_rect.left(), draw_rect.bottom())
            painter.shear(-0.42, 0)
            painter.fillRect(QRectF(-13, -40, 12, 42), QColor(128, 0, 0, 95))
            painter.fillRect(QRectF(2, -40, 3, 42), QColor(255, 255, 255, 55))
            painter.restore()

        if self._busy_mode and animations_enabled():
            painter.save()
            painter.setClipPath(path)
            w = draw_rect.width()
            cx = draw_rect.left() + self._shimmer_pos * w
            band = max(44.0, w * 0.42)
            grad = QLinearGradient(cx - band, 0.0, cx + band, draw_rect.height() * 0.35)
            grad.setColorAt(0.0, QColor(255, 255, 255, 0))
            grad.setColorAt(0.5, QColor(255, 255, 255, 58))
            grad.setColorAt(1.0, QColor(255, 255, 255, 0))
            painter.fillRect(draw_rect, grad)
            painter.restore()

        fg = QColor("#191A1C" if self._success_mode else "#FFFFFF")
        if not self.isEnabled() and not self._busy_mode and not self._success_mode:
            fg = QColor("#CFD0D1")
        painter.setPen(fg)
        painter.setFont(self.font())
        fm = painter.fontMetrics()
        label = self.text()

        # Rolling digits when count changes
        if not self._success_mode and self._badge_prev is not None and self._badge_count is not None and "(" in label and label.endswith(")"):
            prefix, _rest = label.rsplit("(", 1)
            prefix_open = prefix + "("
            new_num, old_num = str(self._badge_count), str(self._badge_prev)
            w_pre = fm.horizontalAdvance(prefix_open)
            w_num = max(fm.horizontalAdvance(new_num), fm.horizontalAdvance(old_num))
            w_close = fm.horizontalAdvance(")")
            start_x = draw_rect.center().x() - (w_pre + w_num + w_close) / 2.0
            painter.drawText(QRectF(start_x, draw_rect.top(), w_pre, draw_rect.height()),
                             Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, prefix_open)
            painter.drawText(QRectF(start_x + w_pre + w_num, draw_rect.top(), w_close, draw_rect.height()),
                             Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, ")")
            slot = QRectF(start_x + w_pre, draw_rect.top() + 3, w_num, draw_rect.height() - 6)
            painter.save()
            painter.setClipRect(slot)
            dy = 12.0 * self._badge_dir
            t = self._badge_t
            c_old = QColor(fg)
            c_old.setAlpha(int((1.0 - t) * 255))
            painter.setPen(c_old)
            painter.drawText(slot.translated(0.0, -dy * t), Qt.AlignmentFlag.AlignCenter, old_num)
            c_new = QColor(fg)
            c_new.setAlpha(int(t * 255))
            painter.setPen(c_new)
            painter.drawText(slot.translated(0.0, dy * (1.0 - t)), Qt.AlignmentFlag.AlignCenter, new_num)
            painter.restore()
            return

        if self._success_mode:
            text_w = fm.horizontalAdvance(label)
            gap, icon_w = 5.0, 12.0
            start_x = draw_rect.center().x() - (icon_w + gap + text_w) / 2.0
            # Progressive path-drawn completion check
            painter.save()
            painter.translate(start_x + 6.0, draw_rect.center().y())
            painter.setPen(QPen(fg, 1.85, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            p0, p1, p2 = QPointF(-4.5, 0.2), QPointF(-1.4, 3.2), QPointF(4.8, -3.2)
            ct = self._check_t
            cpath = QPainterPath()
            cpath.moveTo(p0)
            if ct <= 0.36:
                s = ct / 0.36 if ct > 0 else 0.0
                cpath.lineTo(QPointF(p0.x() + (p1.x() - p0.x()) * s, p0.y() + (p1.y() - p0.y()) * s))
            else:
                s = (ct - 0.36) / 0.64
                cpath.lineTo(p1)
                cpath.lineTo(QPointF(p1.x() + (p2.x() - p1.x()) * s, p1.y() + (p2.y() - p1.y()) * s))
            painter.drawPath(cpath)
            painter.restore()
            painter.drawText(QRectF(start_x + icon_w + gap, draw_rect.top(), text_w + 2, draw_rect.height()),
                             Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, label)
        else:
            painter.drawText(draw_rect, Qt.AlignmentFlag.AlignCenter, label)


class DialogActionButton(QPushButton):
    """Differentiated dialog footer buttons:
    - cancel: gentle leftward retreat (-2px) expressing safe step-back;
    - confirm: forward arrow glide (+2.5px) expressing deliberate send commit."""

    def __init__(self, text: str, *, role: str = "cancel", parent: QWidget | None = None):
        super().__init__(text, parent)
        self.role = role
        self._hovered = False
        self._pressed = False
        self._offset_x = 0.0
        self.setMinimumHeight(32)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        font = QFont("Microsoft YaHei UI", 9)
        font.setPixelSize(13)
        font.setWeight(QFont.Weight.DemiBold if role == "confirm" else QFont.Weight.Medium)
        self.setFont(font)

        self._spring = SpringDriver(0.0, stiffness=480.0, damping=30.0, parent=self)
        self._spring.changed.connect(self._on_offset)

    def sizeHint(self) -> QSize:
        fm = self.fontMetrics()
        extra = 16 if self.role == "confirm" else 0
        return QSize(max(fm.horizontalAdvance(self.text()) + extra + 30, 64), 32)

    def _on_offset(self, v: float) -> None:
        self._offset_x = float(v)
        self.update()

    def enterEvent(self, event) -> None:
        self._hovered = True
        if self.isEnabled() and self.role == "confirm":
            self._spring.animate_to(2.0)
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hovered = False
        self._pressed = False
        self._spring.animate_to(0.0)
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.isEnabled():
            self._pressed = True
            self._spring.animate_to(-2.0 if self.role == "cancel" else 3.5)
            self.update()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        self._pressed = False
        self._spring.animate_to(2.0 if (self._hovered and self.role == "confirm") else 0.0)
        self.update()
        super().mouseReleaseEvent(event)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        base = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        draw_rect = base.translated(self._offset_x if self.role == "cancel" else 0.0, 0.0)

        if self.role == "confirm":
            bg = QColor("#E5E5EA") if not self.isEnabled() else (
                QColor("#AD0507") if self._pressed else (QColor("#F10D0D") if self._hovered else QColor("#D7090C"))
            )
            fg = QColor("#98989D") if not self.isEnabled() else QColor("#FFFFFF")
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(bg)
            painter.drawRoundedRect(draw_rect, 8, 8)

            painter.setPen(fg)
            painter.setFont(self.font())
            fm = painter.fontMetrics()
            tw = fm.horizontalAdvance(self.text())
            start_x = draw_rect.center().x() - (tw + 14) / 2.0
            painter.drawText(QRectF(start_x, draw_rect.top(), tw + 2, draw_rect.height()),
                             Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self.text())
            ax = start_x + tw + 6.0 + self._offset_x
            cy = draw_rect.center().y()
            painter.setPen(QPen(fg, 1.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            painter.drawLine(QPointF(ax, cy), QPointF(ax + 5.5, cy))
            painter.drawLine(QPointF(ax + 3.0, cy - 2.6), QPointF(ax + 5.5, cy))
            painter.drawLine(QPointF(ax + 3.0, cy + 2.6), QPointF(ax + 5.5, cy))
        else:
            bg = QColor("#E8E8EE") if self._pressed else (QColor("#F2F2F6") if self._hovered else QColor("#FFFFFF"))
            fg = QColor("#1D1D1F") if (self._hovered or self._pressed) else QColor("#3A3A3C")
            painter.setPen(QPen(QColor("#E2E2E7"), 1.0))
            painter.setBrush(bg)
            painter.drawRoundedRect(draw_rect, 8, 8)
            painter.setPen(fg)
            painter.setFont(self.font())
            painter.drawText(draw_rect, Qt.AlignmentFlag.AlignCenter, self.text())


class _SegmentProxy:
    def __init__(self, control: "SegmentedControl", index: int):
        self._control = control
        self._index = index

    def click(self) -> None:
        self._control.set_index(self._index)

    def isChecked(self) -> bool:
        return self._control.current_index == self._index


class SegmentedControl(QWidget):
    """Segmented control driven by real velocity-preserving SpringDriver."""

    changed = Signal(int)

    def __init__(self, labels: list[str], parent: QWidget | None = None):
        super().__init__(parent)
        self._labels = labels
        self._index = 0
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName(labels[0])
        self.setFixedHeight(32)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        font = QFont("Microsoft YaHei UI", 9)
        font.setPixelSize(12)
        self.setFont(font)

        self._spring = SpringDriver(0.0, stiffness=460.0, damping=30.0, parent=self)
        self._spring.changed.connect(lambda _v: self.update())

    @property
    def current_index(self) -> int:
        return self._index

    def cell(self, index: int) -> QRectF:
        origin = self.mapTo(self.window(), QPointF())
        width = self.width() / len(self._labels)
        return QRectF(origin.x() + index * width, origin.y(), width, self.height())

    def set_labels(self, labels: list[str]) -> None:
        if labels != self._labels:
            self._labels = labels
            self.setAccessibleName(labels[self._index])
            self.update()

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Left, Qt.Key.Key_Right):
            self.set_index(self._index + (1 if event.key() == Qt.Key.Key_Right else -1))
            event.accept()
            return
        super().keyPressEvent(event)

    def set_index(self, index: int) -> None:
        if index == self._index or not (0 <= index < len(self._labels)):
            return
        self._index = index
        self.setAccessibleName(self._labels[index])
        self._spring.animate_to(float(index))
        self.changed.emit(index)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._labels:
            seg_w = self.width() / len(self._labels)
            idx = min(len(self._labels) - 1, max(0, int(event.position().x() // seg_w)))
            self.set_index(idx)
        super().mousePressEvent(event)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect())
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#F0F0EE"))
        painter.drawRoundedRect(rect, 8, 8)

        count = len(self._labels)
        if not count:
            return
        pad = 3.0
        seg_w = (rect.width() - pad * 2) / count
        pos = max(-0.04, min(float(count - 1) + 0.04, self._spring.value))
        thumb = QRectF(pad + pos * seg_w, pad, seg_w, rect.height() - pad * 2)

        painter.setBrush(QColor(0, 0, 0, 14))
        painter.drawRoundedRect(thumb.translated(0, 1), 6, 6)
        painter.setBrush(QColor("#CF070B" if self._index == 2 else "#202123"))
        if self.hasFocus():
            painter.setPen(QPen(QColor("#FFCA00"), 1.5))
        painter.drawRoundedRect(thumb, 6, 6)

        for idx, text in enumerate(self._labels):
            cell = QRectF(pad + idx * seg_w, pad, seg_w, rect.height() - pad * 2)
            font = QFont(self.font())
            font.setWeight(QFont.Weight.DemiBold if idx == self._index else QFont.Weight.Medium)
            painter.setFont(font)
            painter.setPen(QColor("#FFFFFF" if abs(pos - idx) < 0.5 else "#515254"))
            painter.drawText(cell, Qt.AlignmentFlag.AlignCenter, text)
