"""A little secret: click the moon in the sidebar 10 times."""

from __future__ import annotations

import math
import time

from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
    QObject,
    QPointF,
    QRectF,
    QRunnable,
    Qt,
    QThreadPool,
    QTimer,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QKeyEvent,
    QLinearGradient,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPen,
    QPixmap,
    QRadialGradient,
)
from PySide6.QtWidgets import QWidget

from nyaatorrent.backend.anime_info import fetch_anime_info, fetch_image
from nyaatorrent.gui.anime_details import rounded_cover
from nyaatorrent.gui.styles import FONT_FAMILY

CLICKS_NEEDED = 10
CLICK_GAP_S = 1.5  # a longer pause between clicks starts the count over
EGG_W, EGG_H = 54, 68
EGG_MARGIN = 26
SECRET_SHOW = "Gintama"
SECRET_TEXT = "Best anime"
IMAGE_W, IMAGE_H = 230, 326


class MoonClickCounter(QObject):
    """Counts quick clicks on a widget; `unlocked` fires on the 10th."""

    unlocked = Signal()

    def __init__(self, widget: QWidget) -> None:
        super().__init__(widget)
        self._count = 0
        self._last = 0.0
        widget.installEventFilter(self)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if (
            event.type() == QEvent.Type.MouseButtonPress
            and event.button() == Qt.MouseButton.LeftButton
        ):
            now = time.monotonic()
            self._count = self._count + 1 if now - self._last < CLICK_GAP_S else 1
            self._last = now
            if self._count >= CLICKS_NEEDED:
                self._count = 0
                self.unlocked.emit()
        return False


class _ImageSignals(QObject):
    done = Signal(bytes)


class _ImageJob(QRunnable):
    def __init__(self, signals: _ImageSignals) -> None:
        super().__init__()
        self._signals = signals

    def run(self) -> None:
        data = b""
        try:
            info = fetch_anime_info(SECRET_SHOW)
            if info and info.cover_url:
                data = fetch_image(info.cover_url)
        except (OSError, ValueError, KeyError):
            pass  # the reveal still works, just without the picture
        try:
            self._signals.done.emit(data)
        except RuntimeError:
            pass  # the window closed meanwhile


def _egg_path(rect: QRectF) -> QPainterPath:
    """An egg: narrower at the top, round at the bottom."""
    x, y, w, h = rect.x(), rect.y(), rect.width(), rect.height()
    cx = x + w / 2
    path = QPainterPath(QPointF(cx, y))
    path.cubicTo(x + w * 0.86, y, x + w, y + h * 0.55, x + w, y + h * 0.66)
    path.cubicTo(x + w, y + h * 0.88, x + w * 0.78, y + h, cx, y + h)
    path.cubicTo(x + w * 0.22, y + h, x, y + h * 0.88, x, y + h * 0.66)
    path.cubicTo(x, y + h * 0.55, x + w * 0.14, y, cx, y)
    return path


class EasterEgg(QWidget):
    """A painted egg that pops up in the bottom-right corner and wobbles."""

    clicked = Signal()

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setFixedSize(EGG_W + 20, EGG_H + 20)  # room for wobble and shadow
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Hmm? Something hatched…")
        self._scale = 0.0
        self._angle = 0.0
        self._hover = False
        parent.installEventFilter(self)  # follow the window's corner

        self._pop = QVariantAnimation(self)
        self._pop.setDuration(650)
        self._pop.setEasingCurve(QEasingCurve.Type.OutBack)
        self._pop.setStartValue(0.0)
        self._pop.setEndValue(1.0)
        self._pop.valueChanged.connect(self._set_scale)

        self._wobble = QVariantAnimation(self)
        self._wobble.setDuration(900)
        self._wobble.setStartValue(0.0)
        self._wobble.setEndValue(1.0)
        self._wobble.valueChanged.connect(self._wobble_step)
        self._wobble_timer = QTimer(self)
        self._wobble_timer.setInterval(3200)
        self._wobble_timer.timeout.connect(self._wobble.start)
        self.hide()

    def appear(self) -> None:
        self._place()
        self.show()
        self.raise_()
        self._pop.start()
        self._wobble_timer.start()
        QTimer.singleShot(700, self._wobble.start)

    def _place(self) -> None:
        parent = self.parentWidget()
        self.move(
            parent.width() - self.width() - EGG_MARGIN,
            parent.height() - self.height() - EGG_MARGIN,
        )

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.Resize and self.isVisible():
            self._place()
        return False

    def _set_scale(self, value: float) -> None:
        self._scale = value
        self.update()

    def _wobble_step(self, t: float) -> None:
        self._angle = 12 * math.sin(t * math.pi * 4) * (1 - t)  # fading shake
        self.update()

    def enterEvent(self, event: QEvent) -> None:
        self._hover = True
        self.update()

    def leaveEvent(self, event: QEvent) -> None:
        self._hover = False
        self.update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(
            event.position().toPoint()
        ):
            self.clicked.emit()

    def paintEvent(self, event: QPaintEvent) -> None:
        if self._scale <= 0:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        bottom = QPointF(self.width() / 2, self.height() - 10)
        # Soft shadow on the "ground"
        shadow = QRadialGradient(bottom, EGG_W * 0.5)
        shadow.setColorAt(0, QColor(0, 0, 0, 90))
        shadow.setColorAt(1, QColor(0, 0, 0, 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(shadow)
        p.drawEllipse(bottom, EGG_W * 0.5 * self._scale, 7 * self._scale)
        # Grow and rock around the egg's bottom
        p.translate(bottom)
        p.rotate(self._angle)
        grow = self._scale * (1.06 if self._hover else 1.0)
        p.scale(grow, grow)
        egg = _egg_path(QRectF(-EGG_W / 2, -EGG_H, EGG_W, EGG_H))
        shell = QLinearGradient(0, -EGG_H, 0, 0)
        shell.setColorAt(0, QColor("#fff8ec"))
        shell.setColorAt(1, QColor("#f2dcc4"))
        p.setBrush(shell)
        p.setPen(QPen(QColor(120, 90, 70, 90), 1.2))
        p.drawPath(egg)
        p.save()
        p.setClipPath(egg)
        # A zigzag band and some speckles
        band = QPainterPath(QPointF(-EGG_W, -EGG_H * 0.45))
        steps = 8
        for i in range(steps + 1):
            x = -EGG_W / 2 + EGG_W * i / steps
            band.lineTo(x, -EGG_H * (0.5 if i % 2 else 0.4))
        for i in range(steps, -1, -1):
            x = -EGG_W / 2 + EGG_W * i / steps
            band.lineTo(x, -EGG_H * (0.36 if i % 2 else 0.26))
        band.closeSubpath()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#a99cff"))
        p.drawPath(band)
        p.setBrush(QColor("#ff9fc0"))
        for sx, sy, r in (
            (-12, -56, 3.2),
            (10, -60, 2.4),
            (14, -14, 3.6),
            (-8, -10, 2.8),
        ):
            p.drawEllipse(QPointF(sx, sy), r, r)
        # Shine
        p.setBrush(QColor(255, 255, 255, 120))
        p.drawEllipse(QPointF(-EGG_W * 0.2, -EGG_H * 0.7), 5, 9)
        p.restore()
        p.end()


class SecretReveal(QWidget):
    """Covers the window: a dimmed sky with the picture and the verdict.
    Click anywhere or press Esc to close."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._progress = 0.0
        self._picture: QPixmap | None = None
        self._loading = True
        parent.installEventFilter(self)
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(520)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._set_progress)
        self._anim.finished.connect(self._after_anim)
        self.hide()

        self._signals = _ImageSignals(self)
        self._signals.done.connect(self._on_image)
        QThreadPool.globalInstance().start(_ImageJob(self._signals))

    def _on_image(self, data: bytes) -> None:
        self._loading = False
        self._picture = rounded_cover(data, IMAGE_W, IMAGE_H, 18)
        self.update()

    def open(self) -> None:
        self.setGeometry(self.parentWidget().rect())
        self.show()
        self.raise_()
        self.setFocus()
        self._run(1.0)

    def close_reveal(self) -> None:
        self._run(0.0)

    def _run(self, end: float) -> None:
        self._anim.stop()
        self._anim.setStartValue(self._progress)
        self._anim.setEndValue(end)
        self._anim.start()

    def _after_anim(self) -> None:
        if self._progress <= 0:
            self.hide()

    def _set_progress(self, value: float) -> None:
        self._progress = value
        self.update()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.Resize and self.isVisible():
            self.setGeometry(self.parentWidget().rect())
        return False

    def mousePressEvent(self, event: QMouseEvent) -> None:
        self.close_reveal()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() in (Qt.Key.Key_Escape, Qt.Key.Key_Space, Qt.Key.Key_Return):
            self.close_reveal()
        else:
            super().keyPressEvent(event)

    def paintEvent(self, event: QPaintEvent) -> None:
        t = self._progress
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        p.fillRect(self.rect(), QColor(6, 8, 24, int(185 * t)))
        p.setOpacity(t)

        card_w, card_h = IMAGE_W + 64, IMAGE_H + 140
        center = QPointF(self.width() / 2, self.height() / 2)
        p.translate(center.x(), center.y() + 24 * (1 - t))  # rises into place
        s = 0.88 + 0.12 * t
        p.scale(s, s)
        card = QRectF(-card_w / 2, -card_h / 2, card_w, card_h)

        glow = QRadialGradient(QPointF(0, 0), card_w)
        glow.setColorAt(0, QColor(169, 156, 255, 90))
        glow.setColorAt(1, QColor(169, 156, 255, 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(glow)
        p.drawEllipse(QPointF(0, 0), card_w, card_w)

        p.setBrush(QColor(18, 22, 52, 235))
        p.setPen(QPen(QColor(200, 190, 255, 110), 1.2))
        p.drawRoundedRect(card, 26, 26)

        image = QRectF(-IMAGE_W / 2, card.top() + 32, IMAGE_W, IMAGE_H)
        if self._picture is not None:
            p.drawPixmap(image, self._picture, QRectF(self._picture.rect()))
        else:
            p.setBrush(QColor(255, 255, 255, 18))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(image, 18, 18)
            p.setPen(QColor(220, 215, 255, 200))
            p.setFont(QFont(FONT_FAMILY, 13))
            p.drawText(
                image,
                Qt.AlignmentFlag.AlignCenter,
                "Loading…" if self._loading else SECRET_SHOW,
            )

        text_rect = QRectF(card.left(), image.bottom() + 16, card_w, 54)
        font = QFont(FONT_FAMILY, 26)
        font.setWeight(QFont.Weight.Light)
        font.setLetterSpacing(QFont.SpacingType.PercentageSpacing, 104)
        p.setFont(font)
        p.setPen(QColor("#f4f1ff"))
        p.drawText(text_rect, Qt.AlignmentFlag.AlignCenter, SECRET_TEXT)
        hint_rect = QRectF(card.left(), text_rect.bottom() - 4, card_w, 24)
        p.setFont(QFont(FONT_FAMILY, 9))
        p.setPen(QColor(200, 196, 235, 150))
        p.drawText(hint_rect, Qt.AlignmentFlag.AlignCenter, "click anywhere to close")
        p.end()


class EasterEggController(QObject):
    """Wires it all together on `host` (the window's central widget)."""

    def __init__(self, moon: QWidget, host: QWidget) -> None:
        super().__init__(host)
        self._host = host
        self._egg: EasterEgg | None = None
        self._reveal: SecretReveal | None = None
        self._counter = MoonClickCounter(moon)
        self._counter.unlocked.connect(self._unlock)

    def _unlock(self) -> None:
        if self._egg is None:
            self._egg = EasterEgg(self._host)
            self._egg.clicked.connect(self._reveal_secret)
            self._reveal = SecretReveal(self._host)  # starts loading the picture
        if not self._egg.isVisible():
            self._egg.appear()

    def _reveal_secret(self) -> None:
        self._reveal.open()
