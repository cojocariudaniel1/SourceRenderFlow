"""
main.py
Entry point for Render Flow.

Usage:
    python main.py

Requirements:
    pip install PySide6
"""

import sys
import os

# Qt's FFmpeg backend can produce a black video surface on some Windows GPU
# drivers when converting decoded frames to hardware textures.
os.environ.setdefault("QT_DISABLE_HW_TEXTURES_CONVERSION", "1")

from PySide6.QtWidgets import QApplication
from PySide6.QtGui import QPalette, QColor
from app import MainWindow
from constants import BG, BG2, BG3, ACCENT, ACCENT2, FG, FG2, BORDER
from widgets.styled import init_theme
import config as cfg_module


def application_stylesheet() -> str:
    return f"""
        * {{
            font-family: "Segoe UI";
            color: {FG};
        }}
        QMainWindow, #appRoot, #workspace, #pageStack, #gpuPage {{
            background: {BG2};
        }}
        #sidebar {{
            background: {BG};
            border-right: 1px solid {BORDER};
        }}
        #brandMark {{
            color: {BG};
            background: {ACCENT};
            border-radius: 11px;
            font-size: 12pt;
            font-weight: 800;
        }}
        #brandTitle {{
            color: {FG};
            font-size: 11pt;
            font-weight: 700;
            letter-spacing: 1px;
        }}
        #brandAccent {{
            color: {ACCENT};
            font-size: 8pt;
            font-weight: 700;
            letter-spacing: 2px;
        }}
        #navCaption {{
            color: #667384;
            font-size: 7pt;
            font-weight: 700;
            letter-spacing: 2px;
            padding: 0 8px 6px 8px;
        }}
        QPushButton#navButton {{
            background: transparent;
            border: none;
            border-radius: 9px;
        }}
        QPushButton#navButton:hover {{
            background: {BG3};
        }}
        QPushButton#navButton:checked {{
            background: #1e2a24;
            border-left: 3px solid {ACCENT};
        }}
        #navItemTitle {{
            font-size: 9.5pt;
            font-weight: 650;
        }}
        #navItemSubtitle {{
            font-size: 8.5pt;
            font-weight: 400;
        }}
        #sidebarFoot {{
            color: #526071;
            font-size: 7pt;
            line-height: 1.5;
            padding: 10px 8px;
        }}
        #topbar {{
            background: {BG2};
            border-bottom: 1px solid {BORDER};
        }}
        #topbarTitle {{
            font-size: 10pt;
            color: {FG2};
            font-weight: 650;
            letter-spacing: 1px;
        }}
        #topbarStatus {{
            color: {ACCENT2};
            background: #102521;
            border: 1px solid #245047;
            border-radius: 9px;
            padding: 5px 10px;
            font-size: 7pt;
            font-weight: 700;
        }}
        #pageTitle {{
            font-size: 21pt;
            font-weight: 700;
            color: {FG};
        }}
        #pageSubtitle {{
            color: {FG2};
            font-size: 10pt;
        }}
        #card, #metricCard {{
            background: #141c26;
            border: 1px solid {BORDER};
            border-radius: 12px;
        }}
        #cardTitle {{
            color: {FG};
            font-size: 10pt;
            font-weight: 750;
            letter-spacing: 1px;
        }}
        #cardSubtitle, #hint {{
            color: {FG2};
            font-size: 9pt;
        }}
        #detailValue {{
            color: {FG};
            font-size: 9.5pt;
            font-weight: 600;
        }}
        #targetPath {{
            color: #d7dee8;
            font-size: 9pt;
            font-weight: 500;
            padding-bottom: 2px;
        }}
        #pathLabel {{
            color: #718096;
            background: #0c1219;
            border-radius: 7px;
            padding: 8px;
            font-family: Consolas;
            font-size: 8pt;
        }}
        #stepBox {{
            background: #101720;
            border: 1px solid #253241;
            border-radius: 9px;
        }}
        #stepNumber {{
            color: {ACCENT};
            font-size: 10pt;
            font-weight: 800;
        }}
        #stepTitle {{
            color: {FG};
            font-weight: 650;
        }}
        #stepDetail, #metricTitle {{
            color: {FG2};
            font-size: 8.75pt;
        }}
        #metricValue {{
            color: {FG};
            font-size: 12.5pt;
            font-weight: 700;
        }}
        QPlainTextEdit#console {{
            background: #090e14;
            color: #b7c4d4;
            border: 1px solid #202c39;
            border-radius: 8px;
            padding: 10px;
            font-family: Consolas;
            font-size: 9pt;
            selection-background-color: {ACCENT};
            selection-color: {BG};
        }}
        QComboBox {{
            background: {BG3};
            color: {FG};
            border: 1px solid {BORDER};
            border-radius: 7px;
            padding: 7px 10px;
            font-size: 9.5pt;
        }}
        QLineEdit#captureField {{
            font-size: 10pt;
            padding: 7px 10px;
        }}
        QLabel#captureFieldLabel {{
            font-size: 9.5pt;
            font-weight: 500;
        }}
        QComboBox QAbstractItemView {{
            background: {BG3};
            color: {FG};
            selection-background-color: {ACCENT};
            selection-color: {BG};
        }}
        QScrollBar:vertical {{
            background: transparent;
            width: 10px;
            margin: 2px;
        }}
        QScrollBar::handle:vertical {{
            background: #344254;
            border-radius: 4px;
            min-height: 32px;
        }}
        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
            height: 0;
        }}
        QToolTip {{
            background: {BG3};
            color: {FG};
            border: 1px solid {BORDER};
            padding: 6px;
        }}
    """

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
    app.setStyleSheet(application_stylesheet())
    # Apply theme before building any widgets
    _cfg = cfg_module.load()
    init_theme(_cfg.get("font_size_offset", 2))
    window = MainWindow()
    window.show()
    sys.exit(app.exec())
if __name__ == "__main__":
    main()
