"""UI style constants and stylesheet generation."""

from __future__ import annotations

# ── color palette ────────────────────────────────────────────────────────────

COLORS = {
    "primary": "#6366F1",
    "p_hover": "#4F46E5",
    "secondary": "#10B981",
    "s_hover": "#059669",
    "accent": "#EC4899",
    "a_hover": "#DB2777",
    "danger": "#DC2626",
    "d_hover": "#991B1B",
    "warning": "#B45309",
    "neutral": "#6B7280",
    "n_hover": "#4B5563",
    "bg_dark": "#151521",
    "bg_light": "#F0F0F5",
    "card_dark": "#1E1E2E",
    "card_light": "#FFFFFF",
    "sidebar_dark": "#1A1A27",
    "sidebar_light": "#E8E8EF",
    "hover_dark": "#2A2A3C",
    "hover_light": "#D1D1E0",
    "text_dark": "#E2E2E2",
    "text_light": "#1A1A2E",
    "muted_dark": "#8888A0",
    "muted_light": "#666680",
    "border_dark": "#2D2D44",
    "border_light": "#C5C5D5",
    "text_muted": "#888888",
    "row_dark": "#1E1E2E",
    "row_light": "#F5F5FA",
    "row_alt_dark": "#252536",
    "row_alt_light": "#EBEBF5",
}

# ── layout / misc constants ─────────────────────────────────────────────────

SORT_OPTIONS = ["Default", "Size", "Seeders", "Leechers"]
LIMIT_OPTIONS = ["10", "20", "50", "100"]
FONT_FAMILY = "Consolas"
SIDEBAR_W = 200


# ── helpers ──────────────────────────────────────────────────────────────────

def get_row_bg(dark: bool) -> str:
    return COLORS["row_dark"] if dark else COLORS["row_light"]


def get_stylesheet(dark: bool) -> str:
    """Return the application stylesheet for the given theme."""
    bg = COLORS["bg_dark"] if dark else COLORS["bg_light"]
    text = COLORS["text_dark"] if dark else COLORS["text_light"]
    muted = COLORS["muted_dark"] if dark else COLORS["muted_light"]
    card = COLORS["card_dark"] if dark else COLORS["card_light"]
    border = COLORS["border_dark"] if dark else COLORS["border_light"]
    sidebar = COLORS["sidebar_dark"] if dark else COLORS["sidebar_light"]
    hover = COLORS["hover_dark"] if dark else COLORS["hover_light"]
    primary = COLORS["primary"]
    p_hover = COLORS["p_hover"]

    return f"""
        QWidget {{
            font-family: "{FONT_FAMILY}";
            font-size: 13px;
            color: {text};
            background-color: {bg};
            outline: none;
        }}
        QLineEdit {{
            background-color: {card};
            border: 1px solid {border};
            border-radius: 8px;
            padding: 6px 10px;
            color: {text};
        }}
        QLineEdit:focus {{
            border: 1px solid {primary};
        }}
        QPushButton {{
            background-color: {primary};
            color: white;
            border: none;
            border-radius: 8px;
            padding: 6px 14px;
        }}
        QPushButton:hover {{
            background-color: {p_hover};
        }}
        QPushButton:pressed {{
            background-color: {primary};
            padding: 7px 13px 5px 15px;
        }}
        QPushButton:disabled {{
            background-color: {border};
        }}
        QPushButton[flat="true"] {{
            background-color: transparent;
            color: {text};
            text-align: left;
            padding-left: 24px;
            border-radius: 0;
        }}
        QPushButton[flat="true"]:hover {{
            background-color: {hover};
        }}
        QPushButton[active="true"] {{
            background-color: {hover};
            border-left: 3px solid {primary};
        }}
        QComboBox {{
            background-color: {card};
            border: 1px solid {border};
            border-radius: 8px;
            padding: 6px 10px;
            color: {text};
            min-width: 80px;
        }}
        QComboBox:hover {{
            border: 1px solid {primary};
        }}
        QComboBox::drop-down {{
            border: none;
            width: 24px;
        }}
        QComboBox QAbstractItemView {{
            background-color: {card};
            border: 1px solid {border};
            border-radius: 8px;
            selection-background-color: {primary};
            selection-color: white;
            padding: 4px;
        }}
        QProgressBar {{
            background-color: {border};
            border-radius: 4px;
            height: 8px;
            text-align: center;
        }}
        QProgressBar::chunk {{
            background-color: {primary};
            border-radius: 4px;
        }}
        QScrollBar:vertical {{
            background: {bg};
            width: 8px;
            border: none;
        }}
        QScrollBar::handle:vertical {{
            background: {border};
            border-radius: 4px;
            min-height: 40px;
        }}
        QScrollBar::handle:vertical:hover {{
            background: {primary};
        }}
        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
            height: 0px;
        }}
        QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
            background: none;
        }}
        QScrollBar:horizontal {{
            background: {bg};
            height: 8px;
            border: none;
        }}
        QScrollBar::handle:horizontal {{
            background: {border};
            border-radius: 4px;
            min-width: 40px;
        }}
        QScrollBar::handle:horizontal:hover {{
            background: {primary};
        }}
        QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{
            width: 0px;
        }}
        QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{
            background: none;
        }}
        QScrollArea {{
            border: none;
        }}
        QFrame#card {{
            background-color: {card};
            border: 1px solid {border};
            border-radius: 12px;
        }}
        QLabel#muted {{
            color: {muted};
            font-size: 11px;
        }}
    """