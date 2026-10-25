"""Main application shell with sidebar navigation."""

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

import config
from constants import ACCENT, BG, BG2, BG3, BORDER, FG, FG2, RED
from user_interface import (
    AudioTab,
    ConverterTab,
    CutTab,
    FFmpegTab,
    GpuCaptureTab,
    MonitorTab,
    RenderTab,
    SettingsTab,
    SpeedTab,
)


class NavigationButton(QPushButton):
    """Two-row navigation item with explicit typography and line spacing."""

    def __init__(self, title: str, subtitle: str, parent=None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setObjectName("navButton")
        self.setMinimumHeight(52)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(2)
        self.title_label = QLabel(title)
        self.title_label.setObjectName("navItemTitle")
        self.subtitle_label = QLabel(subtitle)
        self.subtitle_label.setObjectName("navItemSubtitle")
        for label in (self.title_label, self.subtitle_label):
            label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        layout.addWidget(self.title_label)
        layout.addWidget(self.subtitle_label)
        self.toggled.connect(self._sync_label_colors)
        self._sync_label_colors(False)

    def _sync_label_colors(self, checked: bool):
        title_color = ACCENT if checked else FG
        subtitle_color = "#a6b1bf" if checked else FG2
        self.title_label.setStyleSheet(
            f"color:{title_color}; background:transparent;"
        )
        self.subtitle_label.setStyleSheet(
            f"color:{subtitle_color}; background:transparent;"
        )

    def sizeHint(self):
        hint = super().sizeHint()
        hint.setHeight(52)
        return hint


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.cfg = config.load()
        self.setWindowTitle("Source Render Flow")
        self.resize(1320, 900)
        self.setMinimumSize(980, 680)
        self._tabs = []
        self._nav_buttons = []
        self._build()

    def _build(self):
        central = QWidget()
        central.setObjectName("appRoot")
        self.setCentralWidget(central)
        root = QHBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        root.addWidget(self._sidebar())

        workspace = QWidget()
        workspace.setObjectName("workspace")
        workspace_layout = QVBoxLayout(workspace)
        workspace_layout.setContentsMargins(0, 0, 0, 0)
        workspace_layout.setSpacing(0)
        workspace_layout.addWidget(self._topbar())

        self.stack = QStackedWidget()
        self.stack.setObjectName("pageStack")
        workspace_layout.addWidget(self.stack, 1)
        root.addWidget(workspace, 1)

        definitions = [
            ("GPU CAPTURE", "Direct D3D11 recording", GpuCaptureTab),
            ("TGA RENDER", "Legacy image workflow", RenderTab),
            ("MONITOR", "System performance", MonitorTab),
            ("CONVERT", "Format and delivery", ConverterTab),
            ("CUT", "Trim media", CutTab),
            ("SPEED", "Adjust playback speed", SpeedTab),
            ("FFMPEG", "Advanced commands", FFmpegTab),
            ("AUDIO", "Audio utilities", AudioTab),
            ("SETTINGS", "Application defaults", SettingsTab),
        ]
        for index, (label, description, tab_class) in enumerate(definitions):
            widget = tab_class(self.cfg)
            self.stack.addWidget(widget)
            self._tabs.append(widget)
            button = self._make_nav_button(label, description, index)
            self.nav_layout.addWidget(button)
            self._nav_buttons.append(button)

        self._nav_buttons[0].setChecked(True)
        self._select_page(0)

    def _sidebar(self) -> QWidget:
        sidebar = QFrame()
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(244)
        layout = QVBoxLayout(sidebar)
        layout.setContentsMargins(16, 20, 16, 16)
        layout.setSpacing(6)

        brand = QHBoxLayout()
        mark = QLabel("SR")
        mark.setObjectName("brandMark")
        mark.setAlignment(Qt.AlignCenter)
        mark.setFixedSize(40, 40)
        names = QVBoxLayout()
        title = QLabel("SOURCE")
        title.setObjectName("brandTitle")
        sub = QLabel("RENDER FLOW")
        sub.setObjectName("brandAccent")
        names.addWidget(title)
        names.addWidget(sub)
        brand.addWidget(mark)
        brand.addLayout(names, 1)
        layout.addLayout(brand)

        caption = QLabel("WORKSPACES")
        caption.setObjectName("navCaption")
        layout.addSpacing(22)
        layout.addWidget(caption)

        nav_widget = QWidget()
        nav_widget.setObjectName("navList")
        self.nav_layout = QVBoxLayout(nav_widget)
        self.nav_layout.setContentsMargins(0, 0, 0, 0)
        self.nav_layout.setSpacing(6)
        layout.addWidget(nav_widget)
        self.nav_group = QButtonGroup(self)
        self.nav_group.setExclusive(True)

        layout.addStretch()
        version = QLabel("GPU PIPELINE  •  D3D11\nLOCAL / OFFLINE CAPTURE")
        version.setObjectName("sidebarFoot")
        layout.addWidget(version)
        return sidebar

    def _make_nav_button(
        self, title: str, subtitle: str, index: int
    ) -> NavigationButton:
        button = NavigationButton(title, subtitle)
        button.clicked.connect(lambda checked=False, i=index: self._select_page(i))
        self.nav_group.addButton(button)
        return button

    def _topbar(self) -> QWidget:
        bar = QFrame()
        bar.setObjectName("topbar")
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(28, 16, 28, 16)
        self.page_name = QLabel("GPU CAPTURE")
        self.page_name.setObjectName("topbarTitle")
        layout.addWidget(self.page_name)
        layout.addStretch()
        status = QLabel("LOCAL WORKSTATION")
        status.setObjectName("topbarStatus")
        layout.addWidget(status)
        return bar

    def _select_page(self, index: int):
        self.stack.setCurrentIndex(index)
        if index < len(self._nav_buttons):
            self._nav_buttons[index].setChecked(True)
            self.page_name.setText(self._nav_buttons[index].title_label.text())

    def closeEvent(self, event):
        running = []
        for tab in self._tabs:
            if hasattr(tab, "renderer") and tab.renderer and tab.renderer.is_running():
                running.append("TGA rendering is active")
            if hasattr(tab, "runner") and tab.runner:
                proc = getattr(tab.runner, "_proc", None)
                if proc is not None and proc.poll() is None:
                    running.append(f"{type(tab).__name__} is processing media")
            if hasattr(tab, "has_running_process") and tab.has_running_process():
                running.append("GPU capture or a native action is active")

        if running:
            message = "The following work is still running:\n\n"
            message += "\n".join(f"• {item}" for item in running)
            message += "\n\nClose anyway?"
            reply = QMessageBox.warning(
                self,
                "Work still running",
                message,
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if reply == QMessageBox.No:
                event.ignore()
                return

        for tab in self._tabs:
            if hasattr(tab, "renderer") and tab.renderer:
                tab.renderer.stop()
            if hasattr(tab, "runner") and tab.runner:
                tab.runner.kill()
            if hasattr(tab, "shutdown"):
                tab.shutdown()
        config.save(self.cfg)
        event.accept()
