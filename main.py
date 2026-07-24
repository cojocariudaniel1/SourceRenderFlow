"""
main.py
Entry point for Render Flow.

Usage:
    python main.py

Requirements:
    pip install PySide6
"""

import sys
from PySide6.QtWidgets import QApplication
from PySide6.QtGui import QPalette, QColor
from app import MainWindow
from constants import BG
from widgets.styled import init_theme
import config as cfg_module

def main():
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    # Force dark palette so native widgets don't flash light
    palette = QPalette()
    palette.setColor(QPalette.ColorRole.Window,          QColor(BG))
    palette.setColor(QPalette.ColorRole.WindowText,      QColor("#e8e8e8"))
    palette.setColor(QPalette.ColorRole.Base,            QColor("#1a1a1a"))
    palette.setColor(QPalette.ColorRole.AlternateBase,   QColor("#242424"))
    palette.setColor(QPalette.ColorRole.ToolTipBase,     QColor("#242424"))
    palette.setColor(QPalette.ColorRole.ToolTipText,     QColor("#e8e8e8"))
    palette.setColor(QPalette.ColorRole.Text,            QColor("#e8e8e8"))
    palette.setColor(QPalette.ColorRole.Button,          QColor("#242424"))
    palette.setColor(QPalette.ColorRole.ButtonText,      QColor("#e8e8e8"))
    palette.setColor(QPalette.ColorRole.Highlight,       QColor("#e8ff47"))
    palette.setColor(QPalette.ColorRole.HighlightedText, QColor("#000000"))
    app.setPalette(palette)
    # Apply theme before building any widgets
    _cfg = cfg_module.load()
    init_theme(_cfg.get("font_size_offset", 2))
    window = MainWindow()
    window.show()
    sys.exit(app.exec())
if __name__ == "__main__":
    main()