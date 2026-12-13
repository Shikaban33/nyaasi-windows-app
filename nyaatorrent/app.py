"""Application entry point."""

import os
import sys

from PySide6.QtWidgets import QApplication

from nyaatorrent.gui.main_window import MainWindow
from nyaatorrent.gui.settings import load_settings


def apply_ui_scale() -> None:
    """The "Interface size" setting. Qt reads it only before the app starts,
    so a change shows after a restart. A QT_SCALE_FACTOR already set wins."""
    scale = str(load_settings().get("ui_scale", "100%")).rstrip("%")
    if scale.isdigit() and scale != "100" and "QT_SCALE_FACTOR" not in os.environ:
        os.environ["QT_SCALE_FACTOR"] = str(int(scale) / 100)


def main() -> None:
    apply_ui_scale()
    app = QApplication(sys.argv)
    window = MainWindow()  # also turns on smooth scrolling (unless in Lite mode)
    window.show()
    sys.exit(app.exec())
