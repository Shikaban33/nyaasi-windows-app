"""Visual design: palettes, the application stylesheet and painted artwork.

The look takes its cues from moon-tracker apps: a quiet night sky behind
everything, frosted "glass" panels, soft moonlight accents and light, elegant
type. There are two themes: "night" (dark) and "dawn" (light).
"""

from __future__ import annotations

import random

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QIcon,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPixmap,
    QRadialGradient,
    QResizeEvent,
)
from PySide6.QtWidgets import QWidget

FONT_FAMILY = "Segoe UI"
SIDEBAR_W = 220

# ── Palettes ─────────────────────────────────────────────────────────────────

NIGHT = {
    "sky_top": "#060A1D",
    "sky_mid": "#0F1638",
    "sky_bottom": "#1E1947",
    "halo": "#C9C2FF",
    "star": "#FFFFFF",
    "text": "#E9EBFA",
    "muted": "#9CA3C9",
    "faint": "#6B7299",
    "glass": "rgba(255, 255, 255, 0.055)",
    "glass_hover": "rgba(255, 255, 255, 0.09)",
    "glass_strong": "rgba(255, 255, 255, 0.12)",
    "edge": "rgba(255, 255, 255, 0.09)",
    "edge_strong": "rgba(255, 255, 255, 0.18)",
    "field": "rgba(6, 10, 30, 0.55)",
    "popup": "#151B3F",
    "primary": "#B9C2FF",
    "primary_hover": "#D4DAFF",
    "on_primary": "#0B1026",
    "moon": "#F4DDB0",
    "rose": "#F5A3C7",
    "ok": "#7EE0B5",
    "warn": "#F2C36B",
    "error": "#F58A8A",
}

DAWN = {
    "sky_top": "#F4F2FC",
    "sky_mid": "#E9E8F8",
    "sky_bottom": "#F8E7E0",
    "halo": "#FFE3C2",
    "star": "#FFFFFF",
    "text": "#1A1E3A",
    "muted": "#5A6088",
    "faint": "#8A8FB0",
    "glass": "rgba(255, 255, 255, 0.60)",
    "glass_hover": "rgba(255, 255, 255, 0.85)",
    "glass_strong": "rgba(255, 255, 255, 0.80)",
    "edge": "rgba(30, 34, 80, 0.08)",
    "edge_strong": "rgba(30, 34, 80, 0.16)",
    "field": "rgba(255, 255, 255, 0.80)",
    "popup": "#FFFFFF",
    "primary": "#4C4FD8",
    "primary_hover": "#3B3EC4",
    "on_primary": "#FFFFFF",
    "moon": "#C98A2E",
    "rose": "#D6457F",
    "ok": "#13915F",
    "warn": "#B7791F",
    "error": "#C9384A",
}

# Status roles for labels (set with set_role) and the palette color of each
_ROLE_COLOR = {
    "info": "primary",
    "ok": "ok",
    "warn": "warn",
    "error": "error",
    "muted": "muted",
}


def palette(dark: bool) -> dict[str, str]:
    return NIGHT if dark else DAWN


def tint(color: str, alpha: float) -> str:
    """`color` at the given opacity, as a stylesheet rgba() value."""
    c = QColor(color)
    return f"rgba({c.red()}, {c.green()}, {c.blue()}, {alpha})"


def badge_style(color: str) -> str:
    """A soft tinted pill (size / seeders / leechers)."""
    return (
        f"background-color: {tint(color, 0.14)}; color: {color};"
        f" border: 1px solid {tint(color, 0.30)}; border-radius: 9px;"
        " padding: 2px 10px; font-size: 12px; font-weight: 600;"
    )


def set_role(widget: QWidget, role: str) -> None:
    """Restyle a label for a status role: info, ok, warn, error or muted."""
    widget.setProperty("role", role)
    widget.style().unpolish(widget)
    widget.style().polish(widget)


# ── Stylesheet ───────────────────────────────────────────────────────────────


def get_stylesheet(dark: bool) -> str:
    """The application stylesheet for the night (dark) or dawn (light) theme."""
    p = palette(dark)
    roles = "\n".join(
        f'QLabel[role="{role}"] {{ color: {p[key]}; }}'
        for role, key in _ROLE_COLOR.items()
    )
    return f"""
        QWidget {{
            font-family: "{FONT_FAMILY}";
            font-size: 13px;
            color: {p["text"]};
            outline: none;
        }}
        QLabel {{ background: transparent; }}
        QToolTip {{
            background-color: {p["popup"]};
            color: {p["text"]};
            border: 1px solid {p["edge_strong"]};
            padding: 6px 8px;
        }}
        QDialog, QMessageBox {{ background-color: {p["popup"]}; }}
        QMenu {{
            background-color: {p["popup"]};
            border: 1px solid {p["edge_strong"]};
            padding: 4px;
        }}
        QMenu::item {{ padding: 6px 18px; border-radius: 6px; }}
        QMenu::item:selected {{ background-color: {p["glass_strong"]}; }}

        /* Sidebar */
        QWidget#sidebar {{
            background-color: {p["glass"]};
            border-right: 1px solid {p["edge"]};
        }}
        QLabel#brand {{
            font-size: 19px;
            font-weight: 300;
        }}
        QPushButton#nav {{
            background: transparent;
            color: {p["muted"]};
            border: none;
            border-radius: 12px;
            text-align: left;
            padding: 0 18px;
            font-size: 14px;
        }}
        QPushButton#nav:hover {{
            background-color: {p["glass_hover"]};
            color: {p["text"]};
        }}
        QPushButton#nav[active="true"] {{
            background-color: {p["glass_strong"]};
            color: {p["primary"]};
            font-weight: 600;
        }}
        QPushButton#themeToggle {{
            background: transparent;
            color: {p["muted"]};
            border: 1px solid {p["edge"]};
            border-radius: 16px;
            padding: 0 14px;
        }}
        QPushButton#themeToggle:hover {{
            background-color: {p["glass_hover"]};
            color: {p["text"]};
        }}

        /* Type */
        QLabel#pageTitle {{
            font-size: 28px;
            font-weight: 300;
            letter-spacing: 0.5px;
        }}
        QLabel#sectionTitle {{ font-size: 16px; font-weight: 600; }}
        QLabel#cardTitle {{ font-size: 14px; font-weight: 600; }}
        QLabel#count, QLabel#hint {{ color: {p["muted"]}; }}
        QLabel#count {{ font-size: 15px; font-weight: 300; }}
        QLabel#info {{ color: {p["moon"]}; font-size: 12px; }}
        {roles}

        /* Glass panels */
        QFrame#card {{
            background-color: {p["glass"]};
            border: 1px solid {p["edge"]};
            border-radius: 18px;
        }}
        QFrame#card:hover {{ border: 1px solid {p["edge_strong"]}; }}
        QFrame#card[expanded="true"] {{
            background-color: {p["glass_hover"]};
            border: 1px solid {tint(p["primary"], 0.45)};
        }}
        QFrame#divider {{ background-color: {p["edge"]}; border: none; }}
        QLabel#detailTitle {{ font-size: 22px; font-weight: 300; }}
        QLabel#fileIcon {{
            background-color: {p["glass_strong"]};
            color: {p["faint"]};
            border: 1px solid {p["edge"]};
            border-radius: 12px;
            font-size: 10px;
            font-weight: 600;
            letter-spacing: 1px;
        }}

        /* Home page posters */
        QFrame#poster {{ background: transparent; border: none; }}
        QLabel#posterCover {{
            background-color: {p["glass_strong"]};
            border: 1px solid {p["edge"]};
            border-radius: 14px;
        }}
        QLabel#posterTitle {{ font-size: 13px; font-weight: 600; }}
        QLabel#posterCaption {{ color: {p["muted"]}; font-size: 12px; }}
        QPushButton#roundArrow {{
            border-radius: 16px;
            padding: 0 0 3px 0;
            font-size: 20px;
        }}

        /* Buttons: glass by default; the objectName picks a variant */
        QPushButton {{
            background-color: {p["glass_strong"]};
            color: {p["text"]};
            border: 1px solid {p["edge_strong"]};
            border-radius: 12px;
            padding: 6px 16px;
        }}
        QPushButton:hover {{
            background-color: {p["glass_hover"]};
            border: 1px solid {p["primary"]};
        }}
        QPushButton:pressed {{ background-color: {p["glass"]}; }}
        QPushButton:disabled {{
            color: {p["faint"]};
            border: 1px solid {p["edge"]};
        }}
        QPushButton#primary {{
            background-color: {p["primary"]};
            color: {p["on_primary"]};
            border: none;
            font-weight: 600;
        }}
        QPushButton#primary:hover {{ background-color: {p["primary_hover"]}; }}
        QPushButton#danger {{
            background-color: {tint(p["error"], 0.14)};
            color: {p["error"]};
            border: 1px solid {tint(p["error"], 0.35)};
        }}
        QPushButton#danger:hover {{ background-color: {tint(p["error"], 0.26)}; }}
        /* Rows of a card's episode list */
        QPushButton#episode {{
            background-color: transparent;
            border: 1px solid transparent;
            border-radius: 10px;
            padding: 0 10px;
        }}
        QPushButton#episode:hover {{
            background-color: {p["glass_hover"]};
            border: 1px solid {tint(p["primary"], 0.45)};
        }}
        QPushButton#episode[current="true"] {{
            background-color: {p["glass_strong"]};
        }}
        QLabel#thumb {{
            background-color: {p["glass_strong"]};
            border: 1px solid {p["edge"]};
            border-radius: 8px;
        }}
        QLabel#episodeName {{ font-size: 13px; }}
        QLabel#episodeName[watched="true"] {{ color: {p["muted"]}; }}
        QLabel#episodeMeta {{ color: {p["muted"]}; font-size: 12px; }}
        QLabel#episodeStatus {{ color: {p["primary"]}; font-size: 12px; }}
        QLabel#episodeStatus[watched="true"] {{ color: {p["ok"]}; }}

        /* Release groups: chips, headers, a card's quality picker */
        QPushButton#groupChip {{
            background-color: {p["glass"]};
            color: {p["muted"]};
            border: 1px solid {p["edge_strong"]};
            border-radius: 13px;
            padding: 0 12px;
            font-size: 12px;
        }}
        QPushButton#groupChip:hover {{
            border: 1px solid {p["primary"]};
            color: {p["text"]};
        }}
        QPushButton#groupChip:checked, QPushButton#groupChip[picked="true"] {{
            background-color: {tint(p["primary"], 0.18)};
            color: {p["primary"]};
            border: 1px solid {tint(p["primary"], 0.55)};
            font-weight: 600;
        }}
        QPushButton#groupToggle:checked {{
            background-color: {tint(p["primary"], 0.18)};
            color: {p["primary"]};
            border: 1px solid {tint(p["primary"], 0.55)};
            font-weight: 600;
        }}
        QFrame#groupHeader {{ background: transparent; border: none; }}
        QFrame#groupHeader:hover QLabel#groupName {{ color: {p["primary"]}; }}
        QLabel#groupName {{ font-size: 15px; font-weight: 600; }}
        QLabel#groupNameMuted {{
            font-size: 15px;
            font-weight: 600;
            color: {p["muted"]};
        }}
        QLabel#groupChevron, QLabel#groupMeta {{
            color: {p["muted"]};
            font-size: 12px;
        }}
        QFrame#groupRule {{ background-color: {p["edge"]}; border: none; }}
        QPushButton#groupLink {{
            background: transparent;
            border: none;
            color: {p["muted"]};
            padding: 0 6px;
            font-size: 12px;
            min-height: 24px;
            text-align: left;
        }}
        QPushButton#groupLink:hover {{ color: {p["primary"]}; border: none; }}
        QFrame#seg {{
            background-color: {p["field"]};
            border: 1px solid {p["edge_strong"]};
            border-radius: 12px;
        }}
        QPushButton#segBtn {{
            background: transparent;
            border: none;
            border-radius: 10px;
            padding: 0 10px;
            color: {p["muted"]};
            font-size: 12px;
            font-weight: 600;
        }}
        QPushButton#segBtn:hover {{
            color: {p["text"]};
            background-color: {p["glass_hover"]};
            border: none;
        }}
        QPushButton#segBtn:checked {{
            background-color: {p["primary"]};
            color: {p["on_primary"]};
        }}

        /* Inputs */
        QLineEdit {{
            background-color: {p["field"]};
            border: 1px solid {p["edge_strong"]};
            border-radius: 12px;
            padding: 6px 14px;
            selection-background-color: {p["primary"]};
            selection-color: {p["on_primary"]};
        }}
        QLineEdit#search {{
            border-radius: 20px;
            padding: 6px 18px;
            font-size: 14px;
        }}
        QLineEdit:focus {{ border: 1px solid {p["primary"]}; }}
        QComboBox {{
            background-color: {p["field"]};
            border: 1px solid {p["edge_strong"]};
            border-radius: 12px;
            padding: 6px 12px;
            min-width: 80px;
        }}
        QComboBox:hover {{ border: 1px solid {p["primary"]}; }}
        QComboBox::drop-down {{ border: none; width: 26px; }}
        QAbstractItemView {{
            background-color: {p["popup"]};
            color: {p["text"]};
            border: 1px solid {p["edge_strong"]};
            selection-background-color: {p["glass_strong"]};
            selection-color: {p["primary"]};
            padding: 4px;
            outline: none;
        }}
        QCheckBox {{ background: transparent; spacing: 8px; }}
        QCheckBox::indicator {{
            width: 18px;
            height: 18px;
            border-radius: 6px;
            border: 1px solid {p["edge_strong"]};
            background-color: {p["field"]};
        }}
        QCheckBox::indicator:hover {{ border: 1px solid {p["primary"]}; }}
        QCheckBox::indicator:checked {{
            background-color: {p["primary"]};
            border: 1px solid {p["primary"]};
        }}

        /* Progress and sliders */
        QProgressBar {{
            background-color: {p["edge"]};
            border: none;
            border-radius: 3px;
        }}
        QProgressBar::chunk {{
            border-radius: 3px;
            background-color: qlineargradient(x1: 0, y1: 0, x2: 1, y2: 0,
                stop: 0 {p["primary"]}, stop: 1 {p["rose"]});
        }}
        QSlider::groove:horizontal {{
            height: 4px;
            border-radius: 2px;
            background: {p["edge_strong"]};
        }}
        QSlider::sub-page:horizontal {{
            border-radius: 2px;
            background: {p["primary"]};
        }}
        QSlider::handle:horizontal {{
            width: 14px;
            height: 14px;
            margin: -5px 0;
            border-radius: 7px;
            background: {p["primary_hover"]};
        }}

        /* Scrolling */
        QScrollArea, QScrollArea > QWidget > QWidget {{
            background: transparent;
            border: none;
        }}
        QStackedWidget {{ background: transparent; }}
        QScrollBar:vertical {{ background: transparent; width: 6px; margin: 2px; }}
        QScrollBar:horizontal {{ background: transparent; height: 6px; margin: 2px; }}
        QScrollBar::handle:vertical, QScrollBar::handle:horizontal {{
            background: {p["edge_strong"]};
            border-radius: 3px;
            min-height: 40px;
            min-width: 40px;
        }}
        QScrollBar::handle:vertical:hover, QScrollBar::handle:horizontal:hover {{
            background: {p["primary"]};
        }}
        QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
        QScrollBar::add-page, QScrollBar::sub-page {{ background: none; }}
    """


# ── Artwork ──────────────────────────────────────────────────────────────────

_ART_SCALE = 3  # draw large so icons stay sharp on high-DPI screens


def _canvas(size: int) -> QPixmap:
    pixmap = QPixmap(size * _ART_SCALE, size * _ART_SCALE)
    pixmap.fill(Qt.GlobalColor.transparent)
    return pixmap


def moon_pixmap(color: str, size: int = 20) -> QPixmap:
    """A crescent moon, drawn so it doesn't depend on font glyphs."""
    pixmap = _canvas(size)
    d = size * _ART_SCALE
    disc = QPainterPath()
    disc.addEllipse(QRectF(d * 0.08, d * 0.08, d * 0.84, d * 0.84))
    bite = QPainterPath()
    bite.addEllipse(QRectF(d * 0.34, d * 0.0, d * 0.78, d * 0.78))
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(color))
    painter.drawPath(disc.subtracted(bite))
    painter.end()
    pixmap.setDevicePixelRatio(_ART_SCALE)
    return pixmap


def moon_icon(color: str, size: int = 20) -> QIcon:
    return QIcon(moon_pixmap(color, size))


def sun_icon(color: str, size: int = 20) -> QIcon:
    """A small soft sun, for the dawn theme."""
    pixmap = _canvas(size)
    d = size * _ART_SCALE
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    halo = QColor(color)
    halo.setAlphaF(0.30)
    painter.setBrush(halo)
    painter.drawEllipse(QRectF(d * 0.10, d * 0.10, d * 0.80, d * 0.80))
    painter.setBrush(QColor(color))
    painter.drawEllipse(QRectF(d * 0.27, d * 0.27, d * 0.46, d * 0.46))
    painter.end()
    pixmap.setDevicePixelRatio(_ART_SCALE)
    return QIcon(pixmap)


class SkyBackground(QWidget):
    """The window background: a gradient sky with a soft halo and stars.

    Rendered once per size/theme into a pixmap, so repaints are cheap.
    """

    STAR_COUNT = 140

    def __init__(self, dark: bool = True, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._dark = dark
        self._cache: QPixmap | None = None
        self._blackout = False  # fullscreen video: plain black, no sky
        rng = random.Random(7)  # the same sky every launch
        # (x, y) as fractions, stars thinning out towards the bottom
        self._stars = [
            (rng.random(), rng.random() ** 1.6, rng.uniform(0.4, 1.4), rng.random())
            for _ in range(self.STAR_COUNT)
        ]

    def set_dark(self, dark: bool) -> None:
        self._dark = dark
        self._cache = None
        self.update()

    def set_blackout(self, on: bool) -> None:
        """Paint plain black instead of the sky (fullscreen video). Any pixel
        the video doesn't cover (rounding at fractional scales leaves a 1 px
        edge around the native video window) then shows black, not sky."""
        self._blackout = on
        self.update()

    def blackout(self) -> bool:
        return self._blackout

    def resizeEvent(self, event: QResizeEvent) -> None:
        self._cache = None
        super().resizeEvent(event)

    def paintEvent(self, event: QPaintEvent) -> None:
        if self._blackout:
            QPainter(self).fillRect(self.rect(), QColor("black"))
            return
        if self._cache is None:
            self._cache = self._render()
        QPainter(self).drawPixmap(0, 0, self._cache)

    def _render(self) -> QPixmap:
        p = palette(self._dark)
        w, h = max(1, self.width()), max(1, self.height())
        pixmap = QPixmap(w, h)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        sky = QLinearGradient(0, 0, 0, h)
        sky.setColorAt(0.0, QColor(p["sky_top"]))
        sky.setColorAt(0.55, QColor(p["sky_mid"]))
        sky.setColorAt(1.0, QColor(p["sky_bottom"]))
        painter.fillRect(0, 0, w, h, sky)

        # Moonlight (or dawn light) glowing from the top-right corner
        halo = QRadialGradient(QPointF(w * 0.86, h * 0.04), max(w, h) * 0.55)
        glow = QColor(p["halo"])
        glow.setAlphaF(0.16 if self._dark else 0.55)
        halo.setColorAt(0.0, glow)
        glow.setAlphaF(0.0)
        halo.setColorAt(1.0, glow)
        painter.fillRect(0, 0, w, h, halo)

        if self._dark:
            painter.setPen(Qt.PenStyle.NoPen)
            for x, y, radius, brightness in self._stars:
                star = QColor(p["star"])
                star.setAlphaF(0.15 + 0.55 * brightness * (1 - y * 0.6))
                painter.setBrush(star)
                painter.drawEllipse(QPointF(x * w, y * h), radius, radius)
        painter.end()
        return pixmap
