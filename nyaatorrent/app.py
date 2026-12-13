"""Application entry point."""

import sys

from PySide6.QtWidgets import QApplication

from nyaatorrent.gui.main_window import MainWindow
from nyaatorrent.gui.smooth_scroll import install_smooth_scrolling


def main() -> None:
    app = QApplication(sys.argv)
    install_smooth_scrolling(app)
    window = MainWindow()
    window.show()
    sys.exit(app.exec())
