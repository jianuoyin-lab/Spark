"""续火花桌面端。"""
from __future__ import annotations

import ctypes
import inspect
import math
import sys
import threading
from pathlib import Path

from PySide6.QtCore import QEasingCurve, QEvent, QPointF, QRectF, Qt, QThread, QTimer, QVariantAnimation, Signal
from PySide6.QtGui import QColor, QFont, QIcon, QKeySequence, QPainter, QPainterPath, QPen, QShortcut
from PySide6.QtWidgets import (
    QApplication, QDialog, QFrame, QGraphicsOpacityEffect, QHBoxLayout, QLabel, QLineEdit,
    QPushButton, QScrollArea, QSizePolicy, QVBoxLayout, QWidget,
)

from mooner.models import SparkContact, SparkMessageTemplate, SparkStatus
from mooner.spark import NATIVE_SPARK_EMOJI, SPARK_CONTACT_LIMIT, SparkRepository, build_message_map, chrome_available
from spark_standalone.launch import _contact_rows, _worker as _launch_worker, data_root
from spark_standalone.effects import SparkEffects
from spark_standalone.motion_widgets import (
    DialogActionButton,
    LoginButton,
    RefreshButton,
    SearchField,
    SegmentedControl,
    SelectAllButton,
    SendActionButton,
    SmoothProgressBar,
    SpringDriver,
    UnifiedToolbar,
    WinCaptionButton,
    _SegmentProxy,
    anim_ms,
    animations_enabled,
    apply_win11_dwm_style,
    win32_resize_nchittest,
)

_worker = _launch_worker

FONT_STACK = "'Segoe UI Variable Text', 'Segoe UI', 'PingFang SC', 'Microsoft YaHei UI'"
MAX_CUSTOM_MESSAGE_LEN = 500
RESIZE_MARGIN = 5

APP_STYLESHEET = f"""
QWidget#window, QDialog#sheet {{
    background: #FFFFFF;
    color: #1D1D1F;
    font-family: {FONT_STACK};
}}
QFrame#toolbar {{
    background: #1B1C1E;
    border: none;
}}
QLabel#appTitle {{
    font-size: 17px;
    font-weight: 700;
    color: #FFFFFF;
}}
QFrame#tools {{
    background: #FFFFFF;
    border: none;
    border-bottom: 1px solid #EDECEB;
}}
QFrame#footer {{
    background: #FAFAF9;
    border: none;
    border-top: 1px solid #ECECF0;
}}
QFrame#sendFooter {{
    background: #1B1C1E;
    border: none;
}}
QScrollArea {{
    border: none;
    background: transparent;
}}
QWidget#listBody, QWidget#previewListBody {{
    background: #FFFFFF;
}}
QScrollBar:vertical {{
    background: transparent;
    width: 11px;
    margin: 6px 5px 6px 0px;
}}
QScrollBar::handle:vertical {{
    background: #DCDCE1;
    border-radius: 3px;
    min-height: 28px;
}}
QScrollBar::handle:vertical:hover {{
    background: #B8B8BF;
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
    background: none;
    height: 0px;
}}
QLineEdit#searchInner {{
    background: transparent;
    color: #1D1D1F;
    border: none;
    padding: 0px 4px 0px 0px;
    font-size: 13px;
}}
QLineEdit#searchInner:disabled {{
    color: #AEAEB2;
}}
QLabel#contactName {{
    font-size: 14px;
    font-weight: 400;
    color: #1D1D1F;
}}
QLabel#contactName[done="true"] {{
    color: #737578;
}}
QLabel#streakText {{
    font-size: 13px;
    color: #606165;
}}
QLabel#doneText, QLabel#failText, QLabel#workingText {{
    font-size: 12px;
    font-weight: 500;
    padding: 2px 7px;
    border-radius: 6px;
}}
QLabel#doneText {{
    color: #484B4E;
    background: #F0F0EE;
}}
QLabel#failText {{
    color: #BE090D;
    background: #FFEBE9;
}}
QLabel#workingText {{
    color: #544106;
    background: #FFF0AA;
}}
QLabel#emptyTitle {{
    font-size: 15px;
    font-weight: 600;
    color: #1D1D1F;
}}
QLabel#emptySub {{
    font-size: 13px;
    color: #8E8E93;
}}
QLabel#sheetTitle, QLabel#previewTitle {{
    font-size: 17px;
    font-weight: 600;
    color: #1D1D1F;
}}
QPushButton#previewRemove {{
    background: transparent;
    color: #8E8E93;
    border: none;
    border-radius: 5px;
    padding: 2px 6px;
    font-size: 12px;
}}
QPushButton#previewRemove:hover {{
    background: #F2F2F6;
    color: #1D1D1F;
}}
QLineEdit#messageInput {{
    background: #FFFFFF;
    color: #1D1D1F;
    border: 1px solid #D8D8DE;
    border-radius: 8px;
    padding: 7px 10px;
    font-size: 13px;
}}
QLineEdit#messageInput:focus {{
    border-color: #D7090C;
}}
QLabel#charCount {{
    font-size: 11px;
    color: #8E8E93;
}}
"""


def _app_icon() -> QIcon:
    roots = [Path(getattr(sys, "_MEIPASS", "")), Path(__file__).resolve().parents[1]]
    for base in roots:
        for name in ("spark.ico", "spark.png"):
            candidate = base / "assets" / name
            if candidate.is_file():
                return QIcon(str(candidate))
    return QIcon()


def merge_contacts(previous: list[SparkContact], fresh: list[SparkContact]) -> list[SparkContact]:
    selected = {item.conversation_key for item in previous if item.selected}
    for item in fresh:
        item.selected = item.conversation_key in selected
    return fresh


def pending_contacts(contacts: list[SparkContact], repository: SparkRepository) -> list[SparkContact]:
    sent_keys = repository.sent_today_keys()
    return [item for item in contacts if item.selected and item.conversation_key not in sent_keys]


class SparkTask(QThread):
    progress = Signal(object)
    result = Signal(int, object)

    def __init__(self, action: str, profile: Path, items: list[dict] | None = None):
        super().__init__()
        self.action = action
        self.profile = profile
        self.items = items
        self.cancelled = threading.Event()

    def run(self) -> None:
        try:
            params = inspect.signature(_worker).parameters
            options = {}
            if "on_event" in params:
                options["on_event"] = self.progress.emit
            if "cancelled" in params:
                options["cancelled"] = self.cancelled
            code, events = _worker(self.action, self.profile, self.items, **options)
        except Exception as exc:
            code, events = 1, [{"event": "error", "message": str(exc)}]
        self.result.emit(code, events)


class CheckCircle(QWidget):
    """Velocity-preserving spring checkbox with two-stage progressive checkmark stroke."""

    def __init__(self, checked: bool = False, done: bool = False, parent: QWidget | None = None):
        super().__init__(parent)
        self._checked = checked
        self._done = done
        self.setFixedSize(18, 18)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

        self._spring = SpringDriver(1.0 if checked else 0.0, stiffness=420.0, damping=24.0, parent=self)
        self._spring.changed.connect(lambda _v: self.update())

    def set_state(self, checked: bool, done: bool, *, animate: bool = True) -> None:
        self._done = done
        if checked == self._checked:
            self.update()
            return
        self._checked = checked
        target = 1.0 if checked else 0.0
        if not animate:
            self._spring.set_immediate(target)
            return
        self._spring.animate_to(target, impulse=2.2 if checked else -1.5)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        p = self._spring.value

        if p < 0.95:
            ring_alpha = int(max(0.0, min(1.0, 1.0 - p)) * 255)
            painter.setPen(QPen(QColor(209, 209, 214, ring_alpha), 1.4))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(QRectF(1.5, 1.5, 15.0, 15.0))

        if p > 0.02:
            clamped = max(0.0, min(1.0, p))
            scale = 0.72 + 0.28 * p
            fill = QColor("#7B7E81" if self._done else "#1C1D1F")
            fill.setAlpha(int(clamped * 255))

            painter.save()
            painter.translate(9.0, 9.0)
            painter.scale(scale, scale)
            painter.translate(-9.0, -9.0)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(fill)
            painter.drawEllipse(QRectF(1.0, 1.0, 16.0, 16.0))

            draw_t = max(0.0, min(1.0, (clamped - 0.16) / 0.84))
            if draw_t > 0.0:
                pen = QPen(
                    QColor("#FFFFFF"), 1.85, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin
                )
                painter.setPen(pen)
                painter.setBrush(Qt.BrushStyle.NoBrush)
                p0, p1, p2 = QPointF(5.1, 9.2), QPointF(7.8, 11.9), QPointF(13.0, 6.4)
                path = QPainterPath()
                path.moveTo(p0)
                if draw_t <= 0.36:
                    s = draw_t / 0.36
                    path.lineTo(QPointF(p0.x() + (p1.x() - p0.x()) * s, p0.y() + (p1.y() - p0.y()) * s))
                else:
                    s = (draw_t - 0.36) / 0.64
                    path.lineTo(p1)
                    path.lineTo(QPointF(p1.x() + (p2.x() - p1.x()) * s, p1.y() + (p2.y() - p1.y()) * s))
                painter.drawPath(path)
            painter.restore()


class StreakLabel(QLabel):
    """Keep the day counts aligned, with a small flame at the start of the column."""

    def __init__(self, days: int, parent: QWidget | None = None):
        super().__init__(f"{days} 天", parent)
        self.setObjectName("streakText")
        self.setContentsMargins(18, 0, 0, 0)
        self.setMinimumWidth(65)
        self.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.translate(1, self.height() / 2 - 8)
        flame = QPainterPath(QPointF(5, 0.5))
        flame.cubicTo(6, 5, 0.5, 6, 0.5, 10)
        flame.cubicTo(0.5, 17.5, 12.5, 17.5, 12.5, 10)
        flame.quadTo(12.5, 7, 10.5, 5)
        flame.quadTo(10.5, 7, 9, 7.5)
        flame.quadTo(9.5, 3, 5, 0.5)
        painter.fillPath(flame, QColor("#E10600"))
        core = QPainterPath(QPointF(6.5, 8))
        core.cubicTo(0, 17, 13, 17, 6.5, 8)
        painter.fillPath(core, QColor("#FFCF00"))


class ContactRow(QWidget):
    """List row with smooth hover fade, click-origin ripple, wave-stagger check, and failure shake."""

    toggled = Signal(bool)

    def __init__(self, contact: SparkContact, done: bool, show_divider: bool, parent: QWidget | None = None):
        super().__init__(parent)
        self.contact = contact
        self._done = done
        self._show_divider = show_divider
        self._selection_locked = False
        self._hover_alpha = 0.0
        self._ripple_pos = QPointF(0.0, 0.0)
        self._ripple_t = 1.0
        self._shake_offset = 0
        self._enter_timer: QTimer | None = None
        self._enter_anim: QVariantAnimation | None = None
        self._wave_timer: QTimer | None = None
        self._opacity_effect: QGraphicsOpacityEffect | None = None

        self.setFixedHeight(46)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        self._hover_anim = QVariantAnimation(self)
        self._hover_anim.valueChanged.connect(self._on_hover_alpha)

        self._ripple_anim = QVariantAnimation(self)
        self._ripple_anim.valueChanged.connect(self._on_ripple_t)

        self._shake_anim = QVariantAnimation(self)
        self._shake_anim.valueChanged.connect(self._on_shake_t)

        self._layout = QHBoxLayout(self)
        self._layout.setContentsMargins(18, 0, 18, 0)
        self._layout.setSpacing(12)

        self.check = CheckCircle(contact.selected, done, self)
        self._layout.addWidget(self.check, 0, Qt.AlignmentFlag.AlignVCenter)

        self.name_label = QLabel(contact.display_name, self)
        self.name_label.setTextFormat(Qt.TextFormat.PlainText)
        self.name_label.setToolTip(contact.display_name)
        self.name_label.setMinimumWidth(0)
        self.name_label.setObjectName("contactName")
        self.name_label.setProperty("done", "true" if done else "false")
        self.name_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._layout.addWidget(self.name_label, 1, Qt.AlignmentFlag.AlignVCenter)

        self.state_label = QLabel(self)
        self.state_label.setVisible(False)
        self._layout.addWidget(self.state_label, 0, Qt.AlignmentFlag.AlignVCenter)
        if done:
            self._apply_done_label()

        self._layout.addWidget(StreakLabel(contact.streak_days, self), 0, Qt.AlignmentFlag.AlignVCenter)

    def set_activity(self, text: str, detail: str = "") -> None:
        self.state_label.setObjectName("workingText")
        self.state_label.setText(text)
        self.state_label.setToolTip(detail)
        self.state_label.setVisible(True)
        self.state_label.style().unpolish(self.state_label)
        self.state_label.style().polish(self.state_label)

    def _apply_done_label(self) -> None:
        self.state_label.setObjectName("doneText")
        self.state_label.setText("已续")
        self.state_label.setToolTip("")
        self.state_label.setVisible(True)
        self.state_label.style().unpolish(self.state_label)
        self.state_label.style().polish(self.state_label)

    def set_done(self, done: bool) -> None:
        self._done = done
        self.name_label.setProperty("done", "true" if done else "false")
        self.name_label.style().unpolish(self.name_label)
        self.name_label.style().polish(self.name_label)
        self.check.set_state(self.contact.selected, done, animate=False)
        if done:
            self._apply_done_label()
        elif self.state_label.objectName() == "doneText":
            self.state_label.setVisible(False)

    def set_failed(self, error: str, *, shake: bool = False) -> None:
        if not error:
            if not self._done:
                self.state_label.setVisible(False)
                self.state_label.setToolTip("")
            return
        self.state_label.setObjectName("failText")
        self.state_label.setText("失败")
        self.state_label.setToolTip(error)
        self.state_label.setVisible(True)
        self.state_label.style().unpolish(self.state_label)
        self.state_label.style().polish(self.state_label)
        if shake:
            self._trigger_shake()

    def _trigger_shake(self) -> None:
        self._shake_anim.stop()
        ms = anim_ms(280)
        if ms <= 0:
            self._shake_offset = 0
            self._layout.setContentsMargins(18, 0, 18, 0)
            return
        self._shake_anim.setStartValue(0.0)
        self._shake_anim.setEndValue(1.0)
        self._shake_anim.setDuration(ms)
        self._shake_anim.start()

    def _on_shake_t(self, value: float) -> None:
        p = float(value)
        dx = int(round(math.sin(p * math.pi * 4.0) * 4.0 * (1.0 - p)))
        self._shake_offset = dx
        self._layout.setContentsMargins(18 + dx, 0, 18 - dx, 0)

    def set_checked(self, checked: bool, *, animate: bool = True) -> None:
        self.cancel_wave()
        self.check.set_state(checked, self._done, animate=animate)

    def schedule_checked(self, checked: bool, delay_ms: int) -> None:
        self.cancel_wave()
        ms = anim_ms(delay_ms)
        if ms <= 0:
            self.check.set_state(checked, self._done, animate=True)
            return
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.timeout.connect(lambda c=checked: self.check.set_state(c, self._done, animate=True))
        self._wave_timer = timer
        timer.start(ms)

    def cancel_wave(self) -> None:
        if self._wave_timer is not None:
            self._wave_timer.stop()
            self._wave_timer = None

    def set_show_divider(self, show: bool) -> None:
        if self._show_divider != show:
            self._show_divider = show
            self.update()

    def start_entrance(self, delay_ms: int) -> None:
        duration = anim_ms(200)
        if duration <= 0:
            return
        effect = QGraphicsOpacityEffect(self)
        effect.setOpacity(0.0)
        self._opacity_effect = effect
        self.setGraphicsEffect(effect)
        self._layout.setContentsMargins(18, 8, 18, 0)

        def _begin() -> None:
            if self._opacity_effect is None:
                return
            anim = QVariantAnimation(self)
            anim.setStartValue(0.0)
            anim.setEndValue(1.0)
            anim.setDuration(duration)
            anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            anim.valueChanged.connect(self._on_enter_progress)
            anim.finished.connect(self.finish_entrance)
            self._enter_anim = anim
            anim.start()

        if delay_ms > 0:
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.timeout.connect(_begin)
            self._enter_timer = timer
            timer.start(delay_ms)
        else:
            _begin()

    def _on_enter_progress(self, value: float) -> None:
        p = float(value)
        if self._opacity_effect is not None:
            self._opacity_effect.setOpacity(p)
        self._layout.setContentsMargins(18, int(round((1.0 - p) * 8.0)), 18, 0)

    def finish_entrance(self) -> None:
        if self._enter_timer is not None:
            self._enter_timer.stop()
            self._enter_timer = None
        if self._enter_anim is not None:
            self._enter_anim.stop()
            self._enter_anim = None
        if self._opacity_effect is not None:
            self._opacity_effect = None
            self.setGraphicsEffect(None)
        self._layout.setContentsMargins(18 + self._shake_offset, 0, 18 - self._shake_offset, 0)

    def _on_hover_alpha(self, value: float) -> None:
        self._hover_alpha = float(value)
        self.update()

    def _on_ripple_t(self, value: float) -> None:
        self._ripple_t = float(value)
        self.update()

    def _animate_hover(self, target: float, duration: int) -> None:
        self._hover_anim.stop()
        ms = anim_ms(duration)
        if ms <= 0:
            self._hover_alpha = target
            self.update()
            return
        self._hover_anim.setStartValue(self._hover_alpha)
        self._hover_anim.setEndValue(target)
        self._hover_anim.setDuration(ms)
        self._hover_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._hover_anim.start()

    def _trigger_ripple(self, pos: QPointF) -> None:
        ms = anim_ms(260)
        if ms <= 0:
            return
        self._ripple_pos = pos
        self._ripple_t = 0.0
        self._ripple_anim.stop()
        self._ripple_anim.setStartValue(0.0)
        self._ripple_anim.setEndValue(1.0)
        self._ripple_anim.setDuration(ms)
        self._ripple_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._ripple_anim.start()

    def set_selection_locked(self, locked: bool) -> None:
        if self._selection_locked == locked:
            return
        self._selection_locked = locked
        self.setCursor(Qt.CursorShape.ArrowCursor if locked else Qt.CursorShape.PointingHandCursor)

    def enterEvent(self, event) -> None:
        if self.isEnabled():
            self._animate_hover(1.0, 110)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._animate_hover(0.0, 140)
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.isEnabled() and not self._selection_locked:
            self._trigger_ripple(event.position())
            self.toggled.emit(not self.contact.selected)
        super().mousePressEvent(event)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        pill_rect = QRectF(8, 2, self.width() - 16, self.height() - 4)

        if self._hover_alpha > 0.01 and self.isEnabled():
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(251, 244, 241, int(self._hover_alpha * 255)))
            painter.drawRoundedRect(pill_rect, 8, 8)
            h = 23 * self._hover_alpha
            painter.setBrush(QColor("#E10600"))
            painter.drawRoundedRect(QRectF(8, (self.height()-h)/2, 3, h), 1.5, 1.5)

        # Subtle click-origin ripple clipped cleanly to the rounded row
        if self._ripple_t < 0.99:
            clip = QPainterPath()
            clip.addRoundedRect(pill_rect, 8, 8)
            painter.save()
            painter.setClipPath(clip)
            radius = 12.0 + self._ripple_t * max(120.0, self.width() * 0.42)
            alpha = int((1.0 - self._ripple_t) * 20)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(225, 6, 0, alpha))
            painter.drawEllipse(self._ripple_pos, radius, radius)
            painter.restore()

        if self._show_divider and self._hover_alpha < 0.7:
            alpha = int((1.0 - self._hover_alpha) * 255)
            painter.setPen(QPen(QColor(242, 242, 245, alpha), 1))
            painter.drawLine(48, self.height() - 1, self.width() - 18, self.height() - 1)


class SummaryCapsule(QWidget):
    """Footer anchor capsule with smooth 0->180 deg rotating chevron and subtle selection-change pulse."""

    clicked = Signal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._text = ""
        self._tone = ""
        self._interactive = False
        self._expanded = False
        self._hovered = False
        self._chevron_angle = 0.0
        self._pulse_t = 0.0
        self.setMinimumHeight(28)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        font = QFont("Microsoft YaHei UI", 9)
        font.setPixelSize(12)
        self.setFont(font)

        self._chevron_anim = QVariantAnimation(self)
        self._chevron_anim.valueChanged.connect(self._on_chevron)

        self._pulse_anim = QVariantAnimation(self)
        self._pulse_anim.valueChanged.connect(self._on_pulse)

    def text(self) -> str:
        return self._text

    def setText(self, text: str) -> None:
        self._text = text
        self.updateGeometry()
        self.update()

    def _on_chevron(self, v: float) -> None:
        self._chevron_angle = float(v)
        self.update()

    def _on_pulse(self, v: float) -> None:
        self._pulse_t = float(v)
        self.update()

    def pulse_sync(self) -> None:
        """Brief translucent accent pulse acknowledging a list selection change."""
        ms = anim_ms(240)
        if ms <= 0:
            return
        self._pulse_anim.stop()
        self._pulse_anim.setStartValue(1.0)
        self._pulse_anim.setEndValue(0.0)
        self._pulse_anim.setDuration(ms)
        self._pulse_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._pulse_anim.start()

    def set_state(self, text: str, tone: str = "", interactive: bool = False, expanded: bool = False) -> None:
        was_expanded = self._expanded
        self._text = text
        self.setToolTip(text if tone == "error" else "")
        self._tone = tone
        self._interactive = interactive
        self._expanded = expanded
        self.setCursor(Qt.CursorShape.PointingHandCursor if interactive else Qt.CursorShape.ArrowCursor)
        if was_expanded != expanded:
            target = 180.0 if expanded else 0.0
            self._chevron_anim.stop()
            ms = anim_ms(200)
            if ms <= 0:
                self._chevron_angle = target
            else:
                self._chevron_anim.setStartValue(self._chevron_angle)
                self._chevron_anim.setEndValue(target)
                self._chevron_anim.setDuration(ms)
                self._chevron_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
                self._chevron_anim.start()
        self.updateGeometry()
        self.update()

    def capsule_rect_in_window(self, window: QWidget) -> QRectF:
        fm = self.fontMetrics()
        extra = 28 if self._interactive else 12
        width = min(self.width(), fm.horizontalAdvance(self._text) + extra)
        top_left = self.mapTo(window, QPointF(0, 0).toPoint())
        return QRectF(top_left.x(), top_left.y(), max(96, width), self.height())

    def enterEvent(self, event) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._interactive:
            self.clicked.emit()
        super().mousePressEvent(event)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        fm = self.fontMetrics()
        extra = 26 if self._interactive else 12
        pill_w = min(float(self.width()), float(fm.horizontalAdvance(self._text) + extra))
        pill_rect = QRectF(0.0, 1.0, max(60.0, pill_w), float(self.height() - 2))

        if self._interactive and (self._hovered or self._expanded):
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#404144" if self._expanded else "#343638"))
            painter.drawRoundedRect(pill_rect, 7, 7)
        if self._pulse_t > 0.02 and self._interactive:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(225, 6, 0, int(24 * self._pulse_t)))
            painter.drawRoundedRect(pill_rect, 7, 7)

        colors = {
            "info": QColor("#F6F6F4"),
            "success": QColor("#FFDC50"),
            "error": QColor("#FF8581"),
        }
        fg = colors.get(self._tone, QColor("#FFFFFF" if (self._hovered and self._interactive) else "#E8E8E6"))
        painter.setPen(fg)
        painter.setFont(self.font())
        pad_l = 6.0 if (self._interactive and (self._hovered or self._expanded or self._pulse_t > 0.02)) else 0.0
        max_text_w = max(20, int(self.width() - pad_l - (20 if self._interactive else 6)))
        elided = fm.elidedText(self._text, Qt.TextElideMode.ElideRight, max_text_w)
        painter.drawText(QRectF(pad_l, 0.0, max_text_w + 2, float(self.height())),
                         Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, elided)

        # Crisp vector chevron smoothly rotating 0 <-> 180 deg
        if self._interactive:
            cx = min(self.width() - 10.0, pad_l + fm.horizontalAdvance(elided) + 11.0)
            cy = self.height() / 2.0
            painter.save()
            painter.translate(cx, cy)
            painter.rotate(self._chevron_angle)
            painter.setPen(QPen(fg, 1.3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            painter.drawLine(QPointF(-3.0, 1.4), QPointF(0.0, -1.6))
            painter.drawLine(QPointF(0.0, -1.6), QPointF(3.0, 1.4))
            painter.restore()


class SelectedPreviewOverlay(QWidget):
    """Spring-morphing preview overlay anchored to SummaryCapsule with slide-out row removal."""

    remove_requested = Signal(object)
    closed = Signal()

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self._opening = False
        self._anchor_rect = QRectF(18, 540, 140, 28)
        self._target_rect = QRectF(16, 260, 340, 260)
        self.hide()

        self._spring = SpringDriver(0.0, stiffness=360.0, damping=28.0, parent=self)
        self._spring.changed.connect(self._on_progress)
        self._spring.settled.connect(self._on_settled)

        self.card = QWidget(self)
        self._card_opacity = QGraphicsOpacityEffect(self.card)
        self._card_opacity.setOpacity(0.0)
        self.card.setGraphicsEffect(self._card_opacity)

        card_layout = QVBoxLayout(self.card)
        card_layout.setContentsMargins(14, 12, 14, 10)
        card_layout.setSpacing(8)

        head = QHBoxLayout()
        head.setSpacing(8)
        self.title_label = QLabel("已选名单", self.card)
        self.title_label.setObjectName("previewTitle")
        close_btn = QPushButton("收起", self.card)
        close_btn.setObjectName("previewRemove")
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.clicked.connect(self.collapse)
        self.window().fx.watch(close_btn, "fold")
        head.addWidget(self.title_label, 1)
        head.addWidget(close_btn)
        card_layout.addLayout(head)

        self.scroll = QScrollArea(self.card)
        self.scroll.setWidgetResizable(True)
        self.body = QWidget()
        self.body.setObjectName("previewListBody")
        self.body_layout = QVBoxLayout(self.body)
        self.body_layout.setContentsMargins(0, 0, 6, 0)
        self.body_layout.setSpacing(4)
        self.scroll.setWidget(self.body)
        card_layout.addWidget(self.scroll, 1)

    @property
    def is_open(self) -> bool:
        return self.isVisible() and self._opening

    def populate(self, selected: list[SparkContact], sent_keys: set[str]) -> None:
        while self.body_layout.count():
            item = self.body_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()
        pending = [c for c in selected if c.conversation_key not in sent_keys]
        done = [c for c in selected if c.conversation_key in sent_keys]
        ordered = pending + done
        self.title_label.setText(f"已选 {len(ordered)} 位" + (f"（待发 {len(pending)}）" if done else ""))
        for contact in ordered:
            row = QWidget(self.body)
            row.setFixedHeight(32)
            hl = QHBoxLayout(row)
            hl.setContentsMargins(2, 0, 2, 0)
            hl.setSpacing(8)
            is_done = contact.conversation_key in sent_keys
            name = QLabel(contact.display_name, row)
            name.setTextFormat(Qt.TextFormat.PlainText)
            name.setToolTip(contact.display_name)
            name.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            name.setObjectName("contactName")
            name.setProperty("done", "true" if is_done else "false")
            hl.addWidget(name, 1)
            if is_done:
                tag = QLabel("已续", row)
                tag.setObjectName("doneText")
                hl.addWidget(tag)
            hl.addWidget(StreakLabel(contact.streak_days, row))
            remove = QPushButton("移除", row)
            remove.setObjectName("previewRemove")
            remove.setCursor(Qt.CursorShape.PointingHandCursor)
            self.window().fx.watch(remove, "remove")
            remove.clicked.connect(lambda _c=False, r=row, item_c=contact: self._animate_remove_row(r, item_c))
            hl.addWidget(remove)
            self.body_layout.addWidget(row)
        self.body_layout.addStretch(1)

    def _animate_remove_row(self, row: QWidget, contact: SparkContact) -> None:
        self.window().fx.play("remove", row, 400)
        ms = anim_ms(140)
        if ms <= 0:
            self.remove_requested.emit(contact)
            return
        effect = QGraphicsOpacityEffect(row)
        row.setGraphicsEffect(effect)
        anim = QVariantAnimation(row)
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)
        anim.setDuration(ms)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        layout = row.layout()

        def _tick(v: float) -> None:
            p = float(v)
            effect.setOpacity(1.0 - p)
            if layout is not None:
                layout.setContentsMargins(2 + int(14 * p), 0, 2, 0)

        anim.valueChanged.connect(_tick)
        anim.finished.connect(lambda c=contact: self.remove_requested.emit(c))
        anim.start(QVariantAnimation.DeletionPolicy.DeleteWhenStopped)

    def _compute_target_rect(self, count: int) -> QRectF:
        w = min(360, max(280, self.width() - 32))
        content_h = min(230, max(72, count * 36 + 12))
        h = content_h + 52
        x = 16.0
        y = max(14.0, self._anchor_rect.top() - h - 10.0)
        return QRectF(x, y, float(w), float(h))

    def expand(self, anchor_rect: QRectF, selected: list[SparkContact], sent_keys: set[str]) -> None:
        self.setGeometry(self.parentWidget().rect())
        self._anchor_rect = anchor_rect
        self.populate(selected, sent_keys)
        self._target_rect = self._compute_target_rect(len(selected))
        self._opening = True
        self.show()
        self.raise_()
        self._spring.animate_to(1.0, impulse=1.2)

    def refresh_items(self, selected: list[SparkContact], sent_keys: set[str]) -> None:
        if not selected:
            self.collapse()
            return
        self.populate(selected, sent_keys)
        self._target_rect = self._compute_target_rect(len(selected))
        self._sync_card_geometry()

    def collapse(self) -> None:
        if not self.isVisible():
            return
        self._opening = False
        self._spring.animate_to(0.0, impulse=-1.5)

    def _current_rect(self) -> QRectF:
        t = max(0.0, min(1.04, self._spring.value))
        a, b = self._anchor_rect, self._target_rect
        return QRectF(
            a.x() + (b.x() - a.x()) * t,
            a.y() + (b.y() - a.y()) * t,
            a.width() + (b.width() - a.width()) * t,
            a.height() + (b.height() - a.height()) * t,
        )

    def _sync_card_geometry(self) -> None:
        rect = self._current_rect()
        self.card.setGeometry(rect.toRect())
        clamped = max(0.0, min(1.0, self._spring.value))
        content_alpha = max(0.0, min(1.0, (clamped - 0.32) / 0.68))
        self._card_opacity.setOpacity(content_alpha)
        self.update()

    def _on_progress(self, _value: float) -> None:
        self._sync_card_geometry()

    def _on_settled(self, value: float) -> None:
        if not self._opening and value <= 0.02:
            self.hide()
            self.closed.emit()

    def mousePressEvent(self, event) -> None:
        if not self._current_rect().contains(event.position()):
            self.collapse()
        super().mousePressEvent(event)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        t = max(0.0, min(1.0, self._spring.value))
        scrim_h = max(0.0, self._anchor_rect.top() - 12.0)
        painter.fillRect(QRectF(0, 0, self.width(), scrim_h), QColor(29, 29, 31, int(34 * t)))

        rect = self._current_rect()
        radius = 8.0 + 4.0 * t
        if t > 0.1:
            for offset, alpha in ((6, int(14 * t)), (2, int(22 * t))):
                shadow = rect.adjusted(-1, offset, 1, offset)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(24, 24, 32, alpha))
                painter.drawRoundedRect(shadow, radius + 1, radius + 1)

        painter.setPen(QPen(QColor("#E2E2E8"), 1.0))
        painter.setBrush(QColor("#FFFFFF"))
        painter.drawRoundedRect(rect.adjusted(0.5, 0.5, -0.5, -0.5), radius, radius)


class CharacterMeter(QLabel):
    def __init__(self):
        super().__init__()
        self.setObjectName("charCount")
        self.setContentsMargins(0, 0, 21, 0)
        self.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.setFixedHeight(18)
        self.set_count(0)

    def set_count(self, count: int):
        self.fraction = count / MAX_CUSTOM_MESSAGE_LEN
        self.setText(f"{count} / {MAX_CUSTOM_MESSAGE_LEN}")

    def paintEvent(self, event):
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        circle = QRectF(self.width() - 14, 3, 12, 12)
        p.setPen(QPen(QColor("#E8E8E6"), 2))
        p.drawEllipse(circle)
        p.setPen(QPen(QColor("#E10600" if self.fraction > 0.85 else "#242528"), 2))
        p.drawArc(circle, 90 * 16, -round(360 * 16 * self.fraction))


class ConfirmSendDialog(QDialog):
    """Frameless confirmation sheet with spring segmented control, animated input reveal, and differentiated CTAs."""

    def __init__(self, pending: list[SparkContact], parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("sheet")
        self.setWindowTitle("确认发送")
        self.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint)
        self.setModal(True)
        self.resize(404, max(312, 188 + min(7, len(pending)) * 28))
        self.setMinimumWidth(360)
        self.setStyleSheet(APP_STYLESHEET)
        self._fade_anim: QVariantAnimation | None = None
        self._input_anim: QVariantAnimation | None = None
        self._dwm_applied = False

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        content = QWidget()
        body = QVBoxLayout(content)
        body.setContentsMargins(20, 16, 20, 16)
        body.setSpacing(12)

        top = QHBoxLayout()
        title = QLabel(f"发送给 {len(pending)} 位好友")
        title.setObjectName("sheetTitle")
        close_btn = WinCaptionButton("close", self)
        close_btn.clicked.connect(self.reject)
        top.addWidget(title, 1, Qt.AlignmentFlag.AlignVCenter)
        top.addWidget(close_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        body.addLayout(top)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setMinimumHeight(30)
        list_holder = QWidget()
        list_holder.setObjectName("listBody")
        list_box = QVBoxLayout(list_holder)
        list_box.setContentsMargins(0, 0, 14, 0)
        list_box.setSpacing(8)
        for contact in pending:
            line = QHBoxLayout()
            line.setSpacing(8)
            name = QLabel(contact.display_name)
            name.setObjectName("contactName")
            name.setTextFormat(Qt.TextFormat.PlainText)
            name.setToolTip(contact.display_name)
            name.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            streak = StreakLabel(contact.streak_days)
            line.addWidget(name, 1)
            line.addWidget(streak)
            list_box.addLayout(line)
        list_box.addStretch(1)
        scroll.setWidget(list_holder)
        body.addWidget(scroll, 1)

        self.segment = SegmentedControl(["续火花表情", "自定义文字"], self)
        self.emoji_tab = _SegmentProxy(self.segment, 0)
        self.text_tab = _SegmentProxy(self.segment, 1)
        self.segment.changed.connect(lambda idx: self._switch_mode(custom=idx == 1))
        body.addWidget(self.segment)

        self.input_container = QWidget()
        self.input_container.setMaximumHeight(0)
        self._input_opacity = QGraphicsOpacityEffect(self.input_container)
        self._input_opacity.setOpacity(0.0)
        self.input_container.setGraphicsEffect(self._input_opacity)
        input_box = QVBoxLayout(self.input_container)
        input_box.setContentsMargins(0, 2, 0, 0)
        input_box.setSpacing(4)
        self.message_input = QLineEdit()
        self.message_input.setObjectName("messageInput")
        self.message_input.setMaxLength(MAX_CUSTOM_MESSAGE_LEN)
        self.message_input.setPlaceholderText("输入发送内容")
        self.char_count = CharacterMeter()
        input_box.addWidget(self.message_input)
        input_box.addWidget(self.char_count)
        self.input_container.hide()
        body.addWidget(self.input_container)
        root.addWidget(content, 1)

        footer = QFrame()
        footer.setObjectName("footer")
        foot = QHBoxLayout(footer)
        foot.setContentsMargins(20, 12, 20, 12)
        foot.setSpacing(8)
        foot.addStretch(1)
        cancel = DialogActionButton("取消", role="cancel")
        cancel.clicked.connect(self.reject)
        self.confirm = DialogActionButton("发送", role="confirm")
        self.confirm.setDefault(True)
        self.confirm.clicked.connect(self.accept)
        foot.addWidget(cancel)
        foot.addWidget(self.confirm)
        root.addWidget(footer)

        self.message_input.textChanged.connect(self._on_text_changed)
        self.fx = SparkEffects(self)
        self.fx.watch(close_btn, "close")
        self.fx.watch(cancel, "cancel")
        self.fx.watch(self.confirm, "confirm")
        self.fx.watch(self.message_input, "type")
        self.message_input.textEdited.connect(lambda _: self.fx.play("type", self.message_input, 330))
        self.segment.changed.connect(lambda i: self.fx.play("type" if i else "emoji", self.segment.cell(i), 540))

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and event.position().y() <= 46:
            handle = self.windowHandle()
            if handle is not None:
                handle.startSystemMove()
                event.accept()
                return
        super().mousePressEvent(event)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._dwm_applied:
            self._dwm_applied = True
            apply_win11_dwm_style(self)
            self.fx.play("emoji", self.segment.cell(0), 720)
        ms = anim_ms(200)
        if ms > 0:
            self.setWindowOpacity(0.0)
            anim = QVariantAnimation(self)
            anim.setStartValue(0.0)
            anim.setEndValue(1.0)
            anim.setDuration(ms)
            anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            anim.valueChanged.connect(lambda v: self.setWindowOpacity(float(v)))
            self._fade_anim = anim
            anim.start()

    def _switch_mode(self, *, custom: bool) -> None:
        if self._input_anim is not None:
            self._input_anim.stop()
        target_h = 64 if custom else 0
        ms = anim_ms(180 if custom else 140)
        if custom:
            self.input_container.show()
            self.message_input.setFocus()
            self._on_text_changed(self.message_input.text())
        else:
            self.confirm.setEnabled(True)

        if ms <= 0:
            self.input_container.setMaximumHeight(target_h)
            self._input_opacity.setOpacity(1.0 if custom else 0.0)
            if not custom:
                self.input_container.hide()
            return

        start_h = float(self.input_container.maximumHeight())
        anim = QVariantAnimation(self)
        anim.setStartValue(start_h)
        anim.setEndValue(float(target_h))
        anim.setDuration(ms)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)

        def _tick(v: float) -> None:
            h = float(v)
            self.input_container.setMaximumHeight(int(round(h)))
            self._input_opacity.setOpacity(max(0.0, min(1.0, h / 64.0)))

        anim.valueChanged.connect(_tick)
        if not custom:
            anim.finished.connect(self.input_container.hide)
        self._input_anim = anim
        anim.start()

    def _on_text_changed(self, value: str) -> None:
        self.char_count.set_count(len(value))
        if self.text_tab.isChecked():
            self.confirm.setEnabled(bool(value.strip()))

    def custom_message(self) -> str:
        return self.message_input.text().strip() if self.text_tab.isChecked() else ""


class SparkWindow(QWidget):
    def __init__(self, root: Path | None = None):
        super().__init__()
        self.root = root or data_root()
        self.path = self.root / "spark.sqlite3"
        self.profile = self.root / "chrome-profile"
        self._repo: SparkRepository | None = None
        self.contacts = self._repository().contacts() if self.path.exists() else []
        self._rows: list[ContactRow] = []
        self._row_by_key: dict[str, ContactRow] = {}
        self._failed_reasons: dict[str, str] = {}
        self.task: SparkTask | None = None
        self._close_after_task = False
        self._busy = False
        self._selection_locked = False
        self._send_total = 0
        self._send_done = 0
        self._status_override: tuple[str, str] | None = None
        self._dwm_applied = False
        self._no_match_label: QLabel | None = None
        self._success_reset_timer = QTimer(self)
        self._success_reset_timer.setSingleShot(True)
        self._success_reset_timer.timeout.connect(self._clear_success_flash)

        self.setWindowTitle("续火花")
        self.setWindowFlags(Qt.WindowType.Window | Qt.WindowType.FramelessWindowHint)
        icon = _app_icon()
        if not icon.isNull():
            self.setWindowIcon(icon)
        self.resize(528, 630)
        self.setMinimumSize(460, 440)
        self._build_ui()
        self._bind_shortcuts()
        self._show_contacts(animate_entrance=False)

    def _build_ui(self) -> None:
        self.setObjectName("window")
        self.setStyleSheet(APP_STYLESHEET)
        self.fx = SparkEffects(self)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Frameless Windows 11 unified toolbar with semantically distinct controls
        self.toolbar = UnifiedToolbar(self)
        self.toolbar.double_clicked.connect(self._toggle_maximize)
        bar = QHBoxLayout(self.toolbar)
        bar.setContentsMargins(14, 9, 8, 9)
        bar.setSpacing(3)

        mark = self.mark = QLabel()
        mark.setPixmap(self.windowIcon().pixmap(28, 28))
        title = QLabel("续火花")
        title.setObjectName("appTitle")
        for widget in (mark, title):
            widget.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            bar.addWidget(widget)
        bar.addStretch(1)

        self.refresh_button = RefreshButton(self.toolbar)
        self.refresh_button.clicked.connect(self.refresh)
        bar.addWidget(self.refresh_button)

        self.login_button = LoginButton(self.toolbar)
        self.login_button.clicked.connect(self.login)
        bar.addWidget(self.login_button)

        bar.addSpacing(4)
        sep = QFrame(self.toolbar)
        sep.setFixedSize(1, 16)
        sep.setStyleSheet("background: #48494A; border: none;")
        bar.addWidget(sep, 0, Qt.AlignmentFlag.AlignVCenter)
        bar.addSpacing(2)

        self.min_button = WinCaptionButton("min", self.toolbar)
        self.min_button.clicked.connect(self.showMinimized)
        self.max_button = WinCaptionButton("max", self.toolbar)
        self.max_button.clicked.connect(self._toggle_maximize)
        self.close_button = WinCaptionButton("close", self.toolbar)
        self.close_button.clicked.connect(self.close)
        bar.addWidget(self.min_button, 0, Qt.AlignmentFlag.AlignVCenter)
        bar.addWidget(self.max_button, 0, Qt.AlignmentFlag.AlignVCenter)
        bar.addWidget(self.close_button, 0, Qt.AlignmentFlag.AlignVCenter)
        root.addWidget(self.toolbar)

        tools = QFrame()
        tools.setObjectName("tools")
        filters = QHBoxLayout(tools)
        filters.setContentsMargins(14, 10, 16, 10)
        filters.setSpacing(10)
        self.list_filter = SegmentedControl(["全部", "待续", "失败"], tools)
        self.list_filter.setFixedWidth(207)
        self.list_filter.changed.connect(self._change_filter)
        filters.addWidget(self.list_filter)
        self.search_input = SearchField("搜索好友", tools)
        self.search_input.textChanged.connect(self._filter_rows)
        filters.addWidget(self.search_input, 1)
        self.select_all_button = SelectAllButton(tools)
        self.select_all_button.clicked.connect(self._toggle_all)
        self.select_all_button.setToolTip("仅更改当前列表中好友的勾选状态")
        filters.addWidget(self.select_all_button)
        root.addWidget(tools)

        # Pure white edge-to-edge list canvas
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.verticalScrollBar().valueChanged.connect(self._finish_all_entrances)
        self._last_scroll = 0
        self.scroll.verticalScrollBar().valueChanged.connect(self._scroll_trail)
        self.list_body = QWidget()
        self.list_body.setObjectName("listBody")
        self.list_layout = QVBoxLayout(self.list_body)
        self.list_layout.setContentsMargins(0, 6, 0, 6)
        self.list_layout.setSpacing(0)
        self.scroll.setWidget(self.list_body)
        root.addWidget(self.scroll, 1)

        # Real-event smooth progress bar (600ms OutCubic translateX, hidden when idle)
        self.progress_bar = SmoothProgressBar(self)
        root.addWidget(self.progress_bar)

        footer = QFrame()
        footer.setObjectName("sendFooter")
        foot = QHBoxLayout(footer)
        foot.setContentsMargins(16, 11, 16, 11)
        foot.setSpacing(12)

        self.summary = SummaryCapsule()
        self.summary.clicked.connect(self._toggle_selected_preview)
        self.notice = self.summary
        foot.addWidget(self.summary, 1)

        self.start_button = SendActionButton("续火花")
        self.start_button.clicked.connect(self.start_send)
        foot.addWidget(self.start_button, 0, Qt.AlignmentFlag.AlignVCenter)
        root.addWidget(footer)

        # Spring-morphing selected preview overlay
        self.preview_overlay = SelectedPreviewOverlay(self)
        self.preview_overlay.remove_requested.connect(self._remove_from_preview)
        self.preview_overlay.closed.connect(self._update_summary)
        for widget, kind in (
            (self.min_button, "min"), (self.max_button, "max"), (self.close_button, "close"),
            (self.refresh_button, "refresh"), (self.login_button, "portal"),
            (self.start_button, "action"), (self.select_all_button, "batch"),
            (self.summary, "summary"), (self.search_input, "search"),
        ):
            self.fx.watch(widget, kind)
        self.search_input.textChanged.connect(
            lambda text: self.fx.play("search" if text else "clear", self.search_input, 400)
        )

        if not chrome_available():
            self._notice("未检测到 Chrome，请先安装 Chrome", tone="error")

    def _toggle_maximize(self) -> None:
        if self.isMaximized():
            self.showNormal()
        else:
            self.showMaximized()

    def _resize_edges(self, pos: QPointF) -> Qt.Edge:
        edges = Qt.Edge(0)
        if self.isMaximized():
            return edges
        x, y, w, h = pos.x(), pos.y(), self.width(), self.height()
        if x <= RESIZE_MARGIN:
            edges |= Qt.Edge.LeftEdge
        elif x >= w - RESIZE_MARGIN:
            edges |= Qt.Edge.RightEdge
        if y <= RESIZE_MARGIN:
            edges |= Qt.Edge.TopEdge
        elif y >= h - RESIZE_MARGIN:
            edges |= Qt.Edge.BottomEdge
        return edges

    def _restore_cursor_state(self) -> None:
        self.unsetCursor()
        while QApplication.overrideCursor() is not None:
            QApplication.restoreOverrideCursor()

    def nativeEvent(self, eventType, message):
        if sys.platform == "win32":
            handled, result = win32_resize_nchittest(self, message, RESIZE_MARGIN)
            if handled:
                return True, result
        return super().nativeEvent(eventType, message)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._dwm_applied:
            self._dwm_applied = True
            apply_win11_dwm_style(self)
            self.fx.play("ignite", self.mark, 900)
            self.fx.play("spark", self.mark, 780, delay=150)

    def changeEvent(self, event) -> None:
        if event.type() == QEvent.Type.WindowStateChange:
            self.max_button.set_maximized(self.isMaximized())
        super().changeEvent(event)

    def leaveEvent(self, event) -> None:
        self.unsetCursor()
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:
        if sys.platform != "win32" and event.button() == Qt.MouseButton.LeftButton:
            edges = self._resize_edges(event.position())
            if edges:
                handle = self.windowHandle()
                if handle is not None:
                    handle.startSystemResize(edges)
                    event.accept()
                    return
        super().mousePressEvent(event)

    def _bind_shortcuts(self) -> None:
        QShortcut(QKeySequence("Ctrl+R"), self, activated=self._shortcut_refresh)
        QShortcut(QKeySequence("F5"), self, activated=self._shortcut_refresh)
        QShortcut(QKeySequence("Ctrl+F"), self, activated=self._focus_search)
        QShortcut(QKeySequence("Escape"), self, activated=self._close_preview)

    def _focus_search(self) -> None:
        self.search_input.focus_and_select()

    def _close_preview(self) -> None:
        if self.preview_overlay.is_open:
            self.preview_overlay.collapse()

    def _shortcut_refresh(self) -> None:
        if self.task is None:
            self.refresh()

    def _finish_all_entrances(self) -> None:
        for row in self._rows:
            row.finish_entrance()

    def _scroll_trail(self, value: int) -> None:
        direction = -1 if self._last_scroll < value else 1
        self._last_scroll = value
        bar = self.scroll.verticalScrollBar()
        if bar.isVisible() and bar.maximum():
            rect = self.fx.bounds(bar)
            center = rect.top() + rect.height() * value / bar.maximum()
            self.fx.play("scroll", QRectF(rect.left(), center, 2, 2), 390, end=QPointF(0, direction))

    def _cancel_all_waves(self) -> None:
        for row in self._rows:
            if row._wave_timer is not None:
                row.set_checked(row.contact.selected, animate=False)

    def _clear_success_flash(self) -> None:
        self.start_button.set_success_state(False)
        self._update_summary()

    def _repository(self) -> SparkRepository:
        if self._repo is None:
            self._repo = SparkRepository(self.path)
        return self._repo

    def _sent_today_keys(self) -> set[str]:
        return self._repository().sent_today_keys() if self.path.exists() else set()

    def _notice(self, message: str, tone: str = "info") -> None:
        self._status_override = (message, tone) if message else None
        self._update_summary()

    def _show_contacts(self, *, animate_entrance: bool = False) -> None:
        saved_scroll = self.scroll.verticalScrollBar().value()
        self._rows.clear()
        self._row_by_key.clear()
        self._no_match_label = None
        while self.list_layout.count():
            item = self.list_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()

        sent_keys = self._sent_today_keys()
        self.search_input.setEnabled(bool(self.contacts))
        self.list_filter.setVisible(bool(self.contacts))
        self.select_all_button.setVisible(bool(self.contacts))
        self.search_input.setVisible(bool(self.contacts))

        if not self.contacts:
            self.list_layout.addStretch(1)
            empty_box = QWidget()
            empty_layout = QVBoxLayout(empty_box)
            empty_layout.setContentsMargins(24, 24, 24, 24)
            empty_layout.setSpacing(6)
            empty_title = QLabel("暂无好友")
            empty_title.setObjectName("emptyTitle")
            empty_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty_sub = QLabel("点击顶部“登录”或“刷新”加载列表")
            empty_sub.setObjectName("emptySub")
            empty_sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty_layout.addWidget(empty_title)
            empty_layout.addWidget(empty_sub)
            self.list_layout.addWidget(empty_box)
        else:
            total = len(self.contacts)
            for index, contact in enumerate(self.contacts):
                done = contact.conversation_key in sent_keys
                row = ContactRow(contact, done=done, show_divider=index < total - 1, parent=self.list_body)
                if not done and contact.conversation_key in self._failed_reasons:
                    row.set_failed(self._failed_reasons[contact.conversation_key], shake=False)
                row.set_selection_locked(self._selection_locked)
                row.toggled.connect(lambda checked, c=contact, r=row: self._toggle_contact(c, checked, r))
                self._rows.append(row)
                self._row_by_key[contact.conversation_key] = row
                self.list_layout.addWidget(row)
                if animate_entrance and index < 10:
                    row.start_entrance(index * 30)

            self._no_match_label = QLabel("无匹配好友", self.list_body)
            self._no_match_label.setObjectName("emptySub")
            self._no_match_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self._no_match_label.setContentsMargins(0, 48, 0, 48)
            self._no_match_label.hide()
            self.list_layout.addWidget(self._no_match_label)
            self._filter_rows(self.search_input.text(), sent_keys)

        self.list_layout.addStretch(1)
        if saved_scroll > 0 and self.contacts:
            QTimer.singleShot(
                0,
                lambda pos=saved_scroll: self.scroll.verticalScrollBar().setValue(
                    min(pos, self.scroll.verticalScrollBar().maximum())
                ),
            )
        self._update_summary(sent_keys)

    def _visible_contacts(self) -> list[SparkContact]:
        return [row.contact for row in self._rows if not row.isHidden()]

    def _change_filter(self, _index: int) -> None:
        self.fx.play(("all", "clock", "alert")[_index], self.list_filter.cell(_index), 620)
        if not self._busy:
            self._status_override = None
            self._success_reset_timer.stop()
            self.start_button.set_success_state(False)
        self._filter_rows(self.search_input.text())
        self.scroll.verticalScrollBar().setValue(0)
        for i, row in enumerate([r for r in self._rows if not r.isHidden()][:10]):
            row.start_entrance(i * 19)

    def _filter_rows(self, query: str, sent_keys: set[str] | None = None) -> None:
        self._finish_all_entrances()
        needle = query.strip().casefold()
        keys = self._sent_today_keys() if sent_keys is None else sent_keys
        mode = self.list_filter.current_index
        visible_rows: list[ContactRow] = []
        for row in self._rows:
            key = row.contact.conversation_key
            eligible = mode == 0 or (key not in keys and (mode == 1 or key in self._failed_reasons))
            matched = eligible and needle in row.contact.display_name.casefold()
            row.setVisible(matched)
            if matched:
                visible_rows.append(row)
        for index, row in enumerate(visible_rows):
            row.set_show_divider(index < len(visible_rows) - 1)
        if self._no_match_label is not None:
            self._no_match_label.setText("无匹配好友" if needle else ("暂无失败记录" if mode == 2 else "今天都已续过"))
            self._no_match_label.setVisible(not visible_rows)
        self._update_summary(keys)

    def _update_summary(self, sent_keys: set[str] | None = None) -> None:
        keys = self._sent_today_keys() if sent_keys is None else sent_keys
        visible = self._visible_contacts()
        total = len(visible)
        selected = sum(item.selected for item in visible)
        done = sum(item.conversation_key in keys for item in visible if item.selected)
        remaining = [c for c in self.contacts if c.conversation_key not in keys]
        failed = sum(c.conversation_key in self._failed_reasons for c in remaining)
        self.list_filter.set_labels([f"全部 {len(self.contacts)}", f"待续 {len(remaining)}", f"失败 {failed}"])
        pending = selected - done
        failed_pending = sum(
            item.selected and item.conversation_key not in keys and item.conversation_key in self._failed_reasons
            for item in visible
        )
        busy_now = self.task is not None or self.start_button._busy_mode
        can_preview = selected > 0 and not busy_now

        if self._status_override is not None:
            msg, tone = self._status_override
            self.summary.set_state(msg, tone=tone, interactive=can_preview, expanded=self.preview_overlay.is_open)
        else:
            if not total:
                text = "未加载好友" if not self.contacts else "当前列表为空"
            elif done > 0:
                text = f"已选 {selected} / {total} · 今日已续 {done}"
            else:
                text = f"已选 {selected} / {total}"
            self.summary.set_state(text, tone="", interactive=can_preview, expanded=self.preview_overlay.is_open)

        all_selected = bool(total) and selected == total
        self.select_all_button.setEnabled(bool(total) and not busy_now)
        self.select_all_button.set_mode_text("清空" if all_selected else "全选", all_selected, 0 < selected < total)

        if not busy_now and not self.start_button._success_mode and not self._success_reset_timer.isActive():
            if pending > 0 and failed_pending == pending:
                self.start_button.set_count_label("重试失败", pending, retry=True)
                self.start_button.setEnabled(True)
            elif pending > 0:
                self.start_button.set_count_label("续火花", pending, retry=False)
                self.start_button.setEnabled(True)
            elif selected > 0:
                self.start_button.set_count_label("今日已完成", None)
                self.start_button.setEnabled(False)
            else:
                self.start_button.set_count_label("续火花", None)
                self.start_button.setEnabled(bool(total))

    def _toggle_selected_preview(self) -> None:
        if self.task is not None:
            return
        if self.preview_overlay.is_open:
            self.preview_overlay.collapse()
            self._update_summary()
            return
        selected = [c for c in self._visible_contacts() if c.selected]
        if not selected:
            return
        anchor = self.summary.capsule_rect_in_window(self)
        self.preview_overlay.expand(anchor, selected, self._sent_today_keys())
        self.fx.play("summary", anchor)
        self._update_summary()

    def _remove_from_preview(self, contact: SparkContact) -> None:
        if self._selection_locked or self.task is not None:
            return
        row = self._row_by_key.get(contact.conversation_key)
        self._toggle_contact(contact, False, row)
        selected = [c for c in self._visible_contacts() if c.selected]
        self.preview_overlay.refresh_items(selected, self._sent_today_keys())

    def _toggle_all(self) -> None:
        if self._selection_locked or self.task is not None:
            return
        self._finish_all_entrances()
        self._cancel_all_waves()
        self._success_reset_timer.stop()
        self.start_button.set_success_state(False)
        self._status_override = None
        targets = self._visible_contacts()
        selected = not all(item.selected for item in targets)
        for item in targets:
            item.selected = selected
        self._repository().save_contacts(self.contacts)

        # Coordinated wave choreography: top-to-bottom on select-all, bottom-to-top on clear
        visible = [r for r in self._rows if not r.isHidden()]
        ordered = visible if selected else list(reversed(visible))
        for idx, row in enumerate(ordered):
            if idx < 12:
                row.schedule_checked(selected, idx * 18)
            else:
                row.set_checked(selected, animate=False)
        onscreen = [row for row in ordered if not row.visibleRegion().isEmpty()]
        for i, row in enumerate(onscreen[:18]):
            self.fx.play("spark" if selected else "unpick", row.check, 480, delay=i * 38)

        if not selected and self.preview_overlay.is_open:
            self.preview_overlay.collapse()
        self._update_summary()
        self.summary.pulse_sync()

    def _toggle_contact(self, contact: SparkContact, checked: bool, row: ContactRow | None = None) -> None:
        if self._selection_locked or self.task is not None:
            return
        self._finish_all_entrances()
        self._cancel_all_waves()
        self._success_reset_timer.stop()
        self.start_button.set_success_state(False)
        self._status_override = None
        contact.selected = checked
        self._repository().save_contacts(self.contacts)
        if row is not None:
            row.set_checked(checked, animate=True)
            if not self.preview_overlay.is_open:
                self.fx.play("pick" if checked else "unpick", row.check, 610,
                             end=self.fx.bounds(self.start_button).center())
        self._update_summary()
        self.summary.pulse_sync()

    def _set_busy(self, busy: bool, action: str = "", message: str = "", button_label: str = "") -> None:
        self._busy = busy
        self._selection_locked = busy
        if busy:
            self._success_reset_timer.stop()
            self.start_button.set_success_state(False)
            if self.preview_overlay.is_open:
                self.preview_overlay.collapse()
            if action in {"scan", "send"}:
                self.progress_bar.start_progress(0.10 if action == "scan" else 0.0)
        self.refresh_button.setEnabled(not busy)
        self.refresh_button.set_spinning(busy and action == "scan")
        self.login_button.setEnabled(not busy)
        self.login_button.set_waiting(busy and action == "login")
        self.start_button.setEnabled(True)
        self.start_button.set_busy_shimmer(busy)
        self.select_all_button.setEnabled(not busy and bool(self._visible_contacts()))
        # Keep scroll area and search enabled so user can freely scroll, drag scrollbar, search, and inspect live status
        self.search_input.setEnabled(bool(self.contacts))
        for row in self._rows:
            row.set_selection_locked(busy)
        if not busy:
            self._restore_cursor_state()
        else:
            if button_label:
                self.start_button.setText(f"停止 · {button_label}")
            if message:
                self._notice(message, tone="info")

    def _run(self, action: str, items: list[dict] | None = None) -> None:
        if self.task is not None:
            return
        self._send_total = len(items) if items else 0
        self._send_done = 0
        labels = {
            "scan": ("正在打开聊天页…", "同步中…"),
            "login": ("请在 Chrome 中完成登录…", "登录中…"),
            "send": (f"准备发送 (0/{self._send_total})…", f"发送中 0/{self._send_total}"),
        }
        status_msg, btn_label = labels[action]
        self._set_busy(True, action, status_msg, btn_label)
        if action == "send":
            self.fx.play("launch", self.start_button, 840, end=self.fx.bounds(self.mark).center())
        elif action == "scan":
            self.fx.play("refresh", self.refresh_button, 860)
        else:
            self.fx.play("portal", self.login_button, 920)
        task = SparkTask(action, self.profile, items)
        self.task = task
        task.progress.connect(lambda event, a=action: self._on_progress(a, event))
        task.result.connect(lambda code, events, a=action: self._finished(a, code, events))
        task.finished.connect(self._clear_task)
        task.finished.connect(task.deleteLater)
        task.start()

    def _on_progress(self, action: str, event: dict) -> None:
        if not isinstance(event, dict):
            return
        kind = event.get("event")
        stopping = self.task is not None and self.task.cancelled.is_set()
        if action == "scan" and kind == "scan_stage":
            if stopping:
                return
            progress = float(event.get("progress") or 0.0)
            msg = str(event.get("message") or "正在同步好友…")
            self.progress_bar.set_progress(progress)
            self._notice(msg, tone="info")
            return
        if action != "send":
            return
        row = self._row_by_key.get(str(event.get("conversation_key") or ""))
        if kind == "retry_pending" and not stopping:
            name = str(event.get("display_name") or "好友")
            if row is not None:
                row.set_activity("待重试", str(event.get("error") or ""))
                self.fx.play("clock", row.check, 760)
            self._notice(f"{name} 暂未发出，本轮结束后自动重试", tone="info")
        elif kind == "contact_started":
            if stopping:
                return
            idx = int(event.get("index") or 0) + 1
            name = str(event.get("display_name") or "好友")
            retrying = event.get("retrying")
            if row is not None:
                row.set_activity("重试中" if retrying else "发送中")
                self.fx.play("rewind" if retrying else "ignite", row.check, 720)
            if self._send_total > 0:
                ratio = (self._send_done + 0.35) / self._send_total
                self.progress_bar.set_progress(ratio)
            if retrying:
                self._notice(f"正在自动重试 · {name}", tone="info")
                self.start_button.setText("停止 · 重试中")
                return
            if self._send_total > 0:
                pct = int(round(ratio * 100))
                self._notice(f"正在发给 {name} · {idx}/{self._send_total} ({pct}%)", tone="info")
            else:
                self._notice(f"正在发给 {name}…", tone="info")
            self.start_button.setText(f"停止 · {idx}/{self._send_total}")
        elif kind == "contact_result":
            self._send_done += 1
            if self._send_total > 0:
                self.progress_bar.set_progress(self._send_done / self._send_total)
            key = str(event.get("conversation_key") or "")
            name = str(event.get("display_name") or "")
            if event.get("status") == "success":
                self._failed_reasons.pop(key, None)
                if key:
                    self._repository().record_result(key, name, SparkStatus.SUCCESS)
                if row is not None:
                    row.set_done(True)
                    self.fx.play("stamp", row.check, 640)
            else:
                reason = str(event.get("error") or "发送失败")
                if key:
                    self._failed_reasons[key] = reason
                if row is not None:
                    row.set_failed(reason, shake=True)
                    self.fx.play("fail", row.check, 500)
                if not stopping:
                    self._notice(f"{name or '好友'}：{reason}", tone="error")
            self._filter_rows(self.search_input.text())

    def _clear_task(self) -> None:
        self.task = None
        if self._busy:
            self._set_busy(False)
            self.progress_bar.reset_hidden()
        else:
            self.refresh_button.set_spinning(False)
            self.login_button.set_waiting(False)
            self.start_button.set_busy_shimmer(False)
            self._restore_cursor_state()
        self._update_summary()
        if self._close_after_task:
            self._close_after_task = False
            self.close()

    def _stop_task(self) -> None:
        if self.task is None:
            return
        self.task.cancelled.set()
        self.fx.play("brake", self.start_button, 430)
        self.start_button.setEnabled(False)
        self.start_button.setText("正在停止…")
        self._notice("正在停止，等待当前操作收尾", tone="info")

    def refresh(self) -> None:
        self._run("scan")

    def login(self) -> None:
        self._run("login")

    def start_send(self) -> None:
        if self.task is not None:
            self._stop_task()
            return
        if not any(item.selected for item in self._visible_contacts()):
            self.start_button.trigger_error_shake()
            self._notice("请先勾选好友", tone="info")
            return
        self._confirm_send()

    def _confirm_send(self) -> None:
        pending = pending_contacts(self._visible_contacts(), self._repository())
        if not pending:
            self._notice("选中的好友今天都已续过", tone="success")
            return
        if len(pending) > SPARK_CONTACT_LIMIT:
            self._notice(f"单次最多发送 {SPARK_CONTACT_LIMIT} 位好友", tone="error")
            return
        dialog = ConfirmSendDialog(pending, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            self.fx.play("cancel", self.start_button, 420)
            self._status_override = None
            self._update_summary()
            return
        custom = dialog.custom_message()
        templates = [SparkMessageTemplate("manual", custom)] if custom else []
        items = build_message_map(pending, templates, native_emoji="" if custom else NATIVE_SPARK_EMOJI)
        self._run("send", items)

    def _finished(self, action: str, code: int, events: list[dict]) -> None:
        try:
            self._set_busy(False)
            errors = [
                str(item.get("message"))
                for item in events
                if item.get("event") in {"error", "login_required", "rate_limited"}
            ]
            cancelled = any(item.get("event") == "cancelled" for item in events)
            if cancelled and action != "send":
                self.progress_bar.reset_hidden()
                self._notice("已停止", tone="info")
                return
            if action == "scan":
                raw = next((item.get("contacts") for item in events if item.get("event") == "contacts"), None)
                if code == 0 and raw:
                    self.progress_bar.complete(success=True)
                    was_empty = not self.contacts
                    self.contacts = merge_contacts(self.contacts, _contact_rows(raw))
                    self._repository().save_contacts(self.contacts)
                    self._status_override = None
                    self._show_contacts(animate_entrance=was_empty)
                    return
                self.progress_bar.reset_hidden()
                self._update_summary()
                self._notice(errors[0] if errors else "未读取到好友，请重试", tone="error")
            elif action == "login":
                self.progress_bar.reset_hidden()
                self._update_summary()
                if code == 0:
                    self._notice("登录成功", tone="success")
                else:
                    self._notice(errors[0] if errors else "登录未完成", tone="error")
            else:
                successes = [item for item in events if item.get("event") == "contact_result" and item.get("status") == "success"]
                failures = [item for item in events if item.get("event") == "contact_result" and item.get("status") != "success"]
                repo = self._repository()
                for item in successes:
                    key = str(item.get("conversation_key") or "")
                    self._failed_reasons.pop(key, None)
                    if key:
                        repo.record_result(key, str(item.get("display_name") or ""), SparkStatus.SUCCESS)
                    row = self._row_by_key.get(key)
                    if row is not None:
                        row.set_done(True)
                for item in failures:
                    key = str(item.get("conversation_key") or "")
                    reason = str(item.get("error") or "发送失败")
                    if key:
                        self._failed_reasons[key] = reason
                    row = self._row_by_key.get(key)
                    if row is not None:
                        row.set_failed(reason, shake=False)
                self._status_override = None
                for row in self._rows:
                    if row.state_label.objectName() == "workingText":
                        row.set_failed(self._failed_reasons.get(row.contact.conversation_key, ""))
                self._filter_rows(self.search_input.text())
                if cancelled:
                    self.progress_bar.reset_hidden()
                    self._notice(f"已停止 · 成功 {len(successes)} 位 · 失败 {len(failures)} 位", tone="info")
                elif failures:
                    self.progress_bar.complete(success=False)
                    first = failures[0]
                    detail = str(first.get("error") or "失败")
                    self._notice(f"成功 {len(successes)}，失败 {len(failures)}（{first.get('display_name') or '好友'}：{detail}）", tone="error")
                elif errors:
                    self.progress_bar.reset_hidden()
                    self._notice(f"成功 {len(successes)} · {errors[0]}", tone="error")
                elif code != 0:
                    self.progress_bar.reset_hidden()
                    self._notice(f"成功 {len(successes)}，操作未完成", tone="error")
                else:
                    self.progress_bar.complete(success=True)
                    retried = sum(1 for item in successes if item.get("retrying"))
                    suffix = f" · 自动重试成功 {retried} 位" if retried else ""
                    self._notice(f"已发送 {len(successes)} 位好友{suffix}", tone="success")
                    if successes:
                        self.fx.play("party", self.start_button, 910)
                        self.fx.play("party", self.mark, 920, delay=150)
                        self.start_button.set_success_state(True, f"已发送 {len(successes)} 位")
                        self.start_button.setEnabled(False)
                        self._success_reset_timer.start(1800)
        finally:
            if self._busy:
                self._set_busy(False)
            self._restore_cursor_state()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self.preview_overlay.isVisible():
            self.preview_overlay.setGeometry(self.rect())
            self.preview_overlay._anchor_rect = self.summary.capsule_rect_in_window(self)
            selected = [c for c in self._visible_contacts() if c.selected]
            self.preview_overlay._target_rect = self.preview_overlay._compute_target_rect(len(selected))
            self.preview_overlay._sync_card_geometry()

    def closeEvent(self, event) -> None:
        if self.task is not None:
            self._close_after_task = True
            self._stop_task()
            event.ignore()
            return
        super().closeEvent(event)


def main() -> int:
    if "--self-check" in sys.argv:
        import os
        import tempfile
        from playwright._impl._driver import compute_driver_executable
        from playwright.sync_api import sync_playwright
        from mooner.browser_profile import own_profile

        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        app = QApplication(sys.argv)
        with tempfile.TemporaryDirectory(prefix="spark-test-") as temp:
            window = SparkWindow(Path(temp))
            window.show()
            app.processEvents()
            valid = (not window.grab().isNull() and not _app_icon().isNull()
                     and not window.contacts and not list(Path(temp).iterdir())
                     and all(Path(x).is_file() for x in compute_driver_executable()))
            window.close()
            app.processEvents()
        return 0 if valid else 1
    if sys.platform == "win32":
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Spark.Desktop")
    app = QApplication(sys.argv)
    app.setApplicationName("续火花")
    app.setFont(QFont("Microsoft YaHei UI", 10))
    icon = _app_icon()
    if not icon.isNull():
        app.setWindowIcon(icon)
    window = SparkWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
