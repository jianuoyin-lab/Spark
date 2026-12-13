"""Transient vector effects. One clock per window, no input or action delays."""
from __future__ import annotations

import math
import time
from dataclasses import dataclass

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPen, QRadialGradient
from PySide6.QtWidgets import QWidget

from .motion_widgets import animations_enabled

GOLD = "#FFCF00"
FIRE = "#E10600"
CRIMSON = "#A80709"
HIGHLIGHT = "#FFDF60"
SILVER = "#9C9FA3"
GRAPHITE = "#383A3D"
PALETTE = (FIRE, GOLD, CRIMSON, GRAPHITE, SILVER, HIGHLIGHT)
TAU = math.tau


def polar(angle, radius):
    return QPointF(math.cos(angle) * radius, math.sin(angle) * radius)


def pen(color, width=2):
    return QPen(QColor(color), width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)


def light(p, point, radius, color):
    glow = QRadialGradient(point, radius)
    glow.setColorAt(0, QColor(color))
    edge = QColor(color)
    edge.setAlpha(0)
    glow.setColorAt(1, edge)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(glow)
    p.drawEllipse(point, radius, radius)


def star(p, point, size, color):
    p.setBrush(QColor(color))
    p.setPen(Qt.PenStyle.NoPen)
    path = QPainterPath(point + QPointF(0, -size))
    for i in range(4):
        path.quadTo(point, point + polar(i * TAU / 4, size))
    p.drawPath(path)


def burst(p, center, t, colors, radius=33, count=14):
    for i in range(count):
        a = i * 2.4
        pos = center + polar(a, radius * (0.56 + 0.44 * math.sin(i * 13.5) ** 2) * (1 - (1 - t) ** 3))
        pos += QPointF(0, 16 * t * t)
        color = colors[i % len(colors)]
        if i % 3:
            p.setPen(pen(color, 2.4 * (1 - t) + 0.5))
            p.drawLine(pos, pos + polar(a + t * 2, 6 * (1 - t)))
        else:
            star(p, pos, 6 * (1 - t) + 1, color)


def flight(p, start, end, t, plane=False):
    path = QPainterPath(start)
    dx = end.x() - start.x()
    path.cubicTo(start + QPointF(dx * 0.54, -85), end - QPointF(dx * 0.26, 105), end)
    head = path.pointAtPercent(t)
    for i in range(19, -1, -1):
        f = 1 - i / 20
        at = max(0, t - i * 0.012)
        pt = path.pointAtPercent(at)
        pt.setY(pt.y() + math.sin(i * 0.8 + 12 * t) * (1 - f) * 7)
        p.setPen(pen((CRIMSON, FIRE, GOLD)[min(2, int(3 * f))], 0.4 + 4 * f))
        if i < 19:
            p.drawLine(pt, previous)
        previous = pt
    light(p, head, 15, GOLD)
    if not plane:
        star(p, head, 8, "#FFFFFF")
        return
    p.save()
    p.translate(head)
    p.rotate(-path.angleAtPercent(t))
    shape = QPainterPath(QPointF(15, 0))
    shape.lineTo(-11, -10)
    shape.lineTo(-6, 0)
    shape.lineTo(-11, 10)
    shape.closeSubpath()
    p.fillPath(shape, QColor(FIRE))
    p.setPen(pen("#FFFFFF", 1.5))
    p.drawLine(QPointF(-6, 0), QPointF(10, 0))
    p.restore()


@dataclass
class Cue:
    kind: str
    rect: QRectF
    start: float
    seconds: float
    end: QPointF | None


class SparkEffects(QWidget):
    def __init__(self, host):
        super().__init__(host)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.cues: list[Cue] = []
        self.clock = QTimer(self)
        self.clock.setTimerType(Qt.TimerType.PreciseTimer)
        self.clock.setInterval(16)
        self.clock.timeout.connect(self._tick)
        self.hide()

    def watch(self, widget, kind):
        widget.setProperty("sparkEffect", kind)
        widget.installEventFilter(self)

    def eventFilter(self, widget, event):
        if event.type() == QEvent.Type.Enter and widget.isEnabled():
            kind = widget.property("sparkEffect")
            if kind == "action":
                kind = "brake" if widget._busy_mode else ("rewind" if widget._retry_mode else "ignite")
            elif kind == "batch":
                kind = "erase" if widget._all_selected else "stack"
            self.play(kind, widget, 560)
        return False

    def bounds(self, widget):
        return QRectF(widget.mapTo(self.parentWidget(), QPointF()), widget.size())

    def play(self, kind, widget, ms=640, *, end=None, delay=0):
        if not animations_enabled() or not self.parentWidget().isVisible():
            return
        if isinstance(widget, QWidget) and not widget.isVisible():
            return
        rect = QRectF(widget) if isinstance(widget, QRectF) else self.bounds(widget)
        if not rect.intersects(QRectF(self.parentWidget().rect())):
            return
        self.setGeometry(self.parentWidget().rect())
        # Rapid typing/hover changes replace the previous effect at this location.
        self.cues = [c for c in self.cues if not (c.kind == kind and (c.rect == rect or kind == "scroll"))][-31:]
        self.cues.append(Cue(kind, rect, time.monotonic() + delay / 1000, ms / 1000, end))
        self.show()
        self.raise_()
        if not self.clock.isActive():
            self.clock.start()
        self.update()

    def _tick(self):
        now = time.monotonic()
        self.cues = [c for c in self.cues if now < c.start + c.seconds]
        if self.cues and self.parentWidget().isVisible():
            self.update()
        else:
            self.cues.clear()
            self.clock.stop()
            self.hide()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        now = time.monotonic()
        for cue in self.cues:
            t = (now - cue.start) / cue.seconds
            if 0 <= t < 1:
                p.save()
                p.setOpacity(min(1, t * 15, (1 - t) * 4))
                self._draw(p, cue, t)
                p.restore()
        p.end()

    def _draw(self, p, cue, t):
        k, r = cue.kind, cue.rect
        c = r.center()
        u = 1 - (1 - t) ** 3
        pulse = math.sin(math.pi * t)
        icon = QPointF(r.left() + 14, c.y())
        if k == "pick":
            burst(p, c, t, (FIRE, CRIMSON, GOLD))
            flight(p, c, cue.end, t)
        elif k == "launch":
            flight(p, c, cue.end, t, plane=True)
        elif k in ("spark", "stamp", "party"):
            burst(p, c, t, (HIGHLIGHT, "#D4A000", GOLD) if k == "stamp" else PALETTE,
                  95 if k == "party" else 31, 35 if k == "party" else 13)
        elif k == "unpick":
            for i in range(12):
                a = i * TAU / 12 + u * 2
                pt = c + polar(a, (1 - t) * 26)
                p.setPen(pen(SILVER if i % 2 else GRAPHITE, 2))
                p.drawLine(pt, pt + polar(a, 4))
        elif k in ("search", "clear"):
            x = r.left() + r.width() * (u if k == "search" else 1 - u)
            col = FIRE if k == "search" else SILVER
            p.setClipRect(r)
            grad = QLinearGradient(x - 40, 0, x, 0)
            grad.setColorAt(0, QColor(255, 255, 255, 0))
            tint = QColor(col)
            tint.setAlpha(80)
            grad.setColorAt(1, tint)
            p.fillRect(QRectF(x - 40, r.top(), 40, r.height()), grad)
            p.setPen(pen(col, 1.5))
            p.drawLine(QPointF(x, r.top() + 4), QPointF(x, r.bottom() - 4))
            star(p, QPointF(x, r.bottom() - 5), 6, GOLD)
        elif k in ("refresh", "rewind", "clock"):
            center = icon if k == "refresh" else c
            for i in range(3):
                a = (1 if k == "refresh" else -1) * t * TAU + i * TAU / 3
                radius = 9 + 8 * pulse if k == "refresh" else 14 + 11 * pulse
                if k == "rewind":
                    radius *= 1.6 - t
                color = (FIRE, GOLD, CRIMSON)[i] if k != "clock" else (SILVER, GRAPHITE, HIGHLIGHT)[i]
                p.setPen(pen(color, 2))
                p.drawArc(QRectF(center.x()-radius, center.y()-radius, radius*2, radius*2),
                          round(a * 2880 / math.pi), 16 * 64)
                star(p, center + polar(-a, radius), 4, color)
        elif k == "portal":
            for i in range(3):
                f = (t + i / 3) % 1
                p.setPen(pen((GRAPHITE, SILVER, HIGHLIGHT)[i], 2.3 - f))
                p.drawEllipse(icon + QPointF(16 * f - 6, 0), 2 + 6 * f, 5 + 11 * f)
        elif k in ("ignite", "emoji"):
            for i in range(19):
                f = (t + i * 0.362) % 1
                x = c.x() + math.sin(i * 4.3) * (r.width() * 0.45) * (1 - f * 0.42)
                y = r.bottom() - f * (r.height() + 22 + 16 * math.cos(i))
                point = QPointF(x + 4 * math.sin(i + 9 * t), y)
                light(p, point, 6 * (1 - f) + 1, (CRIMSON, FIRE, GOLD)[i % 3])
                star(p, point, 3.5 * (1 - f) + 1, GOLD)
        elif k in ("brake", "cancel"):
            for i in range(3):
                x = r.right() - (i * 8 + 7) - u * (r.width() - 34)
                y = c.y()
                p.setPen(pen((CRIMSON, FIRE, GOLD)[i] if k == "brake" else (GRAPHITE, SILVER, HIGHLIGHT)[i], 2.6))
                bend = 0 if k == "brake" else 7
                p.drawLine(QPointF(x, y - 8), QPointF(x - bend, y))
                p.drawLine(QPointF(x - bend, y), QPointF(x, y + 8))
        elif k == "scroll":
            for i in range(9):
                pt = c + QPointF(math.sin(t * 5 + i) * (3 + i), (i * 7 + t * 38) * cue.end.y())
                star(p, pt, 4 - 0.35 * i, (FIRE, CRIMSON, GOLD)[i % 3])
        elif k in ("summary", "fold"):
            for i in range(3):
                p.save()
                p.translate(r.left() + 14, c.y() + (1 if k == "fold" else -1) * 12 * pulse)
                p.rotate((i - 1) * 42 * pulse)
                p.setBrush(QColor("#FFFFFF"))
                p.setPen(pen((SILVER, GRAPHITE, FIRE)[i], 1.5))
                p.drawRoundedRect(QRectF(-6, -15, 12, 18), 3, 3)
                p.restore()
        elif k in ("stack", "erase"):
            for i in range(3):
                p.setPen(pen((SILVER, GRAPHITE, CRIMSON)[i], 1.8))
                dy = (i + 1) * 5 * pulse * (1 if k == "erase" else -1)
                x = r.left() + 14
                p.drawLine(QPointF(x - 7, c.y() + dy), QPointF(x, c.y() + dy + 3))
                p.drawLine(QPointF(x, c.y() + dy + 3), QPointF(x + 7, c.y() + dy))
        elif k == "min":
            for i in range(3):
                y = c.y() - 10 + u * 22 - i * 4
                p.setPen(pen((GRAPHITE, SILVER, HIGHLIGHT)[i], 2))
                p.drawLine(QPointF(c.x()-6, y), QPointF(c.x()+6, y))
        elif k == "max":
            for i in range(4):
                p.save()
                p.translate(c)
                p.rotate(90 * i)
                s = 6 + 9 * pulse
                p.setPen(pen((GRAPHITE, SILVER, HIGHLIGHT, GOLD)[i], 2))
                p.drawLine(QPointF(s-6, s), QPointF(s, s))
                p.drawLine(QPointF(s, s), QPointF(s, s-6))
                p.restore()
        elif k == "fail":
            for i in range(8):
                pt = c + polar(i * 2.4, 24 * pulse) + QPointF(0, 30 * t * t)
                p.setPen(pen(CRIMSON if i % 2 else FIRE, 2))
                p.drawLine(pt, pt + QPointF(2, 6))
        elif k == "remove":
            x = r.left() + r.width() * t
            for i, color in enumerate((CRIMSON, FIRE)):
                y = c.y() + 3 * i
                p.setPen(pen(color, 2))
                p.drawLine(QPointF(x - 12, y), QPointF(x + 8, y))
        elif k == "close":
            for i in range(2):
                p.setPen(pen(CRIMSON if i else FIRE, 2.5))
                a = math.pi * (0.25 + i * 0.5)
                p.drawLine(c + polar(a, 45*t-22), c + polar(a, 45*t-10))
        elif k == "confirm":
            flight(p, QPointF(r.left(), r.bottom()), r.topRight(), t, plane=True)
        elif k == "all":
            for i in range(6):
                a = -math.pi * (0.1 + i * 0.16)
                star(p, c + polar(a, 8 + 21 * u), 5 * pulse, PALETTE[i])
        elif k in ("alert", "type"):
            for i in range(13):
                f = i / 12
                h = (1 + math.sin(i * 1.3 + t * 14)) * 5 if k == "type" else 13 * math.exp(-150 * (f-t)**2)
                x = r.left() + 5 + f * (r.width()-10)
                y = r.bottom() - 1
                p.setPen(pen((CRIMSON if k == "alert" else GRAPHITE) if i % 2 else GOLD, 2.2))
                p.drawLine(QPointF(x, y), QPointF(x, y - h))
