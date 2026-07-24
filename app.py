"""
app.py
Main application window.
"""

from PySide6.QtWidgets import (
    QMainWindow, QWidget, QVBoxLayout,
    QHBoxLayout, QTabWidget, QLabel, QFrame
)
from PySide6.QtCore import Qt
from PySide6.QtGui import QFont

import config
from constants import BG, BG2, BG3, ACCENT, FG, FG2, BORDER
from widgets.styled import _FS_XL, _FS_SM
from user_interface import RenderTab, FFmpegTab, ConverterTab, CutTab, AudioTab, SettingsTab, MonitorTab


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.cfg = config.load()
        self.setWindowTitle("Render Flow — Momentum Mod Renderer")
        self.resize(1100, 880)
        self.setMinimumSize(800, 600)

        central = QWidget()
        central.setStyleSheet(f"background: {BG2};")
        self.setCentralWidget(central)

        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        root.addWidget(self._build_header())
        root.addWidget(self._build_accent_line())
        root.addWidget(self._build_tabs(), 1)

    def _build_header(self) -> QWidget:
        header = QWidget()
        header.setStyleSheet(f"background: {BG};")
        layout = QHBoxLayout(header)
        layout.setContentsMargins(20, 14, 20, 10)
        layout.setSpacing(0)

        lbl_render = QLabel("RENDER")
        lbl_render.setFont(QFont("Consolas", _FS_XL, QFont.Weight.Bold))
        lbl_render.setStyleSheet(f"color: {ACCENT}; background: transparent;")

        lbl_flow = QLabel(" FLOW")
        lbl_flow.setFont(QFont("Consolas", _FS_XL, QFont.Weight.Bold))
        lbl_flow.setStyleSheet(f"color: {FG}; background: transparent;")

        lbl_sub = QLabel("  momentum mod renderer + ffmpeg utilities")
        lbl_sub.setFont(QFont("Consolas", _FS_SM))
        lbl_sub.setStyleSheet(f"color: {FG2}; background: transparent; padding-top: 6px;")

        layout.addWidget(lbl_render)
        layout.addWidget(lbl_flow)
        layout.addWidget(lbl_sub)
        layout.addStretch()
        return header

    def _build_accent_line(self) -> QFrame:
        line = QFrame()
        line.setFixedHeight(2)
        line.setStyleSheet(f"background: {ACCENT}; border: none;")
        return line

    def _build_tabs(self) -> QTabWidget:
        tabs = QTabWidget()
        tabs.setStyleSheet(f"""
            QTabWidget::pane {{
                background: {BG2};
                border: none;
            }}
            QTabBar {{
                background: {BG};
            }}
            QTabBar::tab {{
                background: {BG};
                color: {FG2};
                padding: 10px 20px;
                font-family: Consolas;
                font-size: 11pt;
                border: none;
                border-bottom: 2px solid transparent;
            }}
            QTabBar::tab:selected {{
                color: {ACCENT};
                border-bottom: 2px solid {ACCENT};
                background: {BG};
            }}
            QTabBar::tab:hover:!selected {{
                color: {FG};
            }}
        """)

        tab_defs = [
            ("  RENDER FLOW  ", RenderTab),
            ("  FFMPEG  ",      FFmpegTab),
            ("  CONVERT  ",     ConverterTab),
            ("  CUT  ",         CutTab),
            ("  AUDIO  ",       AudioTab),
            ("  SETTINGS  ",    SettingsTab),
            ("  MONITOR  ",     MonitorTab),
        ]

        self._tabs = []
        for label, TabClass in tab_defs:
            widget = TabClass(self.cfg)
            tabs.addTab(widget, label)
            self._tabs.append(widget)

        return tabs

    def closeEvent(self, event):
        # Check if renderer or any ffmpeg process is still running
        running = []

        for tab in self._tabs:
            # Renderer (RenderTab)
            if hasattr(tab, "renderer") and tab.renderer and tab.renderer.is_running():
                running.append("Render Flow — TGA processing is still active")
            
            # FFmpegRunner (FFmpegTab, CutTab, AudioTab sub-runners)
            # Verificăm dacă există un atribut 'runner' și dacă procesul FFmpeg încă rulează
            if hasattr(tab, "runner") and tab.runner and hasattr(tab.runner, "_proc") and tab.runner._proc:
                if tab.runner._proc.poll() is None:
                    running.append(f"{type(tab).__name__} — FFmpeg process is still running")

        if running:
            from PySide6.QtWidgets import QMessageBox
            msg = "The following processes are still running:\n"
            msg += "".join(f"  • {r}\n" for r in running)
            msg += "\nClose anyway and kill all processes?"
            
            reply = QMessageBox.warning(
                self, "Processes Still Running", msg,
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No)
            
            if reply == QMessageBox.No:
                event.ignore()
                return

            # Kill everything logic
            for tab in self._tabs:
                if hasattr(tab, "renderer") and tab.renderer:
                    tab.renderer.stop()
                if hasattr(tab, "runner") and tab.runner:
                    tab.runner.kill()

        # Salvăm configurația finală
        config.save(self.cfg)
        
        # OPȚIONAL DAR RECOMANDAT: Curățare explicită înainte de exit
        import gc
        self._tabs.clear()
        gc.collect()
        
        event.accept()
