import os
"""
widgets/log_widget.py
Styled log output widget for PySide6.

Design:
  - Displays only the last DISPLAY_LINES lines in the UI (no RAM accumulation)
  - All messages are written to disk via LogManager
  - Can load and display last N lines from log file at any time
  - dim messages throttled to avoid UI flooding during renders
"""

import time
from PySide6.QtWidgets import (
    QTextEdit, QPushButton, QHBoxLayout, QVBoxLayout, QWidget, QLabel
)
from PySide6.QtGui import QTextCharFormat, QColor, QFont
from PySide6.QtCore import Qt, QTimer
from constants import BG, FG, FG2, ACCENT, ACCENT2, GREEN, RED, BORDER, BG3, PROGRESS

LOG_COLORS = {
    "info":     FG,
    "dim":      FG2,
    "accent":   ACCENT,
    "accent2":  ACCENT2,
    "success":  GREEN,
    "error":    RED,
    "progress": PROGRESS,
}

DISPLAY_LINES    = 80    # max lines shown in UI at once
LOG_DIM_INTERVAL = 0.5   # seconds between dim messages in UI


class LogWidget(QWidget):
    """
    Scrollable log widget — displays last DISPLAY_LINES lines only.
    Older lines are on disk in the log file, not in RAM.
    """

    def __init__(self, parent=None, show_clear_btn=True, font_size: int = 10):
        super().__init__(parent)
        self._font_size     = font_size
        self._last_dim_time = 0.0
        self._line_count    = 0

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)

        # Top row: label + log file path button
        top_row = QHBoxLayout()
        top_row.setContentsMargins(0, 0, 0, 0)
        self._log_path_label = QLabel("No log file")
        self._log_path_label.setStyleSheet(f"color: {FG2}; font-family: Consolas; font-size: 8pt; background: transparent;")
        self._log_path_label.setWordWrap(False)
        top_row.addWidget(self._log_path_label, 1)
        layout.addLayout(top_row)

        self._edit = QTextEdit()
        self._edit.setReadOnly(True)
        self._apply_font()
        self._edit.setStyleSheet(f"""
            QTextEdit {{
                background: #0a0a0a;
                color: {FG};
                border: 1px solid {BORDER};
                border-radius: 4px;
                padding: 6px;
            }}
        """)
        layout.addWidget(self._edit)

        if show_clear_btn:
            btn_row = QHBoxLayout()
            btn_row.setContentsMargins(0, 0, 0, 0)

            self._reload_btn = QPushButton("↺  RELOAD FROM FILE")
            self._reload_btn.setCursor(Qt.PointingHandCursor)
            self._reload_btn.clicked.connect(self._reload_from_file)
            self._reload_btn.setStyleSheet(self._btn_style())
            btn_row.addWidget(self._reload_btn)
            btn_row.addStretch()

            self._clear_btn = QPushButton("CLEAR DISPLAY")
            self._clear_btn.setCursor(Qt.PointingHandCursor)
            self._clear_btn.clicked.connect(self.clear)
            self._clear_btn.setStyleSheet(self._btn_style())
            btn_row.addWidget(self._clear_btn)
            layout.addLayout(btn_row)

        self._log_manager  = None
        self._auto_refresh = None  # QTimer for live reload during render

    # ── Log manager ───────────────────────────────────────────

    def set_log_manager(self, manager):
        """Attach a LogManager and start/stop auto-refresh timer."""
        self._log_manager = manager
        if manager:
            self._log_path_label.setText(f"Log: {manager.path}")
            self._start_auto_refresh()
        else:
            self._log_path_label.setText("No log file")
            self._stop_auto_refresh()

    def _start_auto_refresh(self):
        """Auto-reload from file every 3 seconds during a render."""
        self._refresh_count = 0
        # Stop existing timer first to prevent double-firing
        if self._auto_refresh is not None:
            self._auto_refresh.stop()
            self._auto_refresh.timeout.disconnect()
        self._auto_refresh = QTimer()
        self._auto_refresh.timeout.connect(self._auto_refresh_tick)
        self._auto_refresh.start(3000)

    def _auto_refresh_tick(self):
        self._reload_from_file()
        self._refresh_count = getattr(self, "_refresh_count", 0) + 1
        # Trim log file every 10 ticks (every 30 seconds)
        if self._refresh_count % 10 == 0:
            self.trim_log_file(keep_lines=5000)

    def _stop_auto_refresh(self):
        if self._auto_refresh:
            self._auto_refresh.stop()
        # Trim log file to last 5000 lines to prevent it growing forever
        if self._log_manager:
            self._trim_log_file(5000)

    def _trim_log_file(self, keep_lines: int):
        """Keep only the last N lines in the log file on disk."""
        try:
            path = self._log_manager.path
            if not os.path.exists(path):
                return
            with open(path, "r", encoding="utf-8") as f:
                lines = f.readlines()
            if len(lines) > keep_lines:
                with open(path, "w", encoding="utf-8") as f:
                    f.writelines(lines[-keep_lines:])
        except Exception:
            pass

    def _reload_from_file(self):
        """Load last DISPLAY_LINES from the log file and display them."""
        if not self._log_manager:
            self._log_path_label.setText("No log file attached yet.")
            return

        lines = self._log_manager.get_last_lines(DISPLAY_LINES)
        if not lines:
            return
        self._edit.clear()
        self._line_count    = 0
        self._last_dim_time = 0.0
        for level, msg in lines:
            self._insert_text(msg, level, bypass_throttle=True)
            self._line_count += 1
        self._edit.ensureCursorVisible()
        self._log_path_label.setText(f"Log: {self._log_manager.path}  ({len(lines)} lines loaded)")

    # ── Font ──────────────────────────────────────────────────

    def _apply_font(self):
        self._edit.setFont(QFont("Consolas", self._font_size))

    def set_font_size(self, size: int):
        self._font_size = size
        self._apply_font()

    def _btn_style(self) -> str:
        return f"""
            QPushButton {{
                background: {BG3}; color: {FG2};
                border: none; padding: 4px 12px;
                font-family: Consolas; font-size: {self._font_size - 1}pt;
            }}
            QPushButton:hover {{ background: #2e2e2e; color: {FG}; }}
        """

    # ── Write ─────────────────────────────────────────────────

    def write(self, msg: str, level: str = "info"):
        """
        Append a message. When auto-refresh is active, file is source of truth
        so live writes are suppressed to avoid duplicates with auto-reload.
        """
        # Suppress live writes while auto-refresh is running — file reload handles display
        if self._auto_refresh and self._auto_refresh.isActive():
            return

        if level == "dim":
            if msg.startswith("frame="):
                return
            now = time.time()
            if now - self._last_dim_time < LOG_DIM_INTERVAL:
                return
            self._last_dim_time = now
        # All other levels (info, accent, success, error, progress) always show

        self._insert_text(msg, level)
        self._line_count += 1

        # Trim display only — disk log is untouched
        if self._line_count > DISPLAY_LINES:
            self._trim_display()

    def _insert_text(self, msg: str, level: str, bypass_throttle: bool = False):
        """Insert a colored line into the QTextEdit."""
        color  = LOG_COLORS.get(level, FG)
        cursor = self._edit.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)

        if level == "progress":
            text = msg.rstrip("\n")
            size = self._font_size + 2
            html = (
                f'<span style="font-family:Consolas; font-size:{size}pt; '
                f'font-weight:bold; color:{PROGRESS}; '
                f'background-color:#1f1500;">'
                f'{text}</span>'
            )
            cursor.insertHtml(html)
            if msg.endswith("\n"):
                plain_fmt = QTextCharFormat()
                plain_fmt.setFont(QFont("Consolas", self._font_size))
                plain_fmt.setForeground(QColor(FG))
                plain_fmt.setBackground(QColor("#0a0a0a"))
                cursor.insertText("\n", plain_fmt)
        else:
            fmt = QTextCharFormat()
            fmt.setForeground(QColor(color))
            fmt.setFont(QFont("Consolas", self._font_size))
            cursor.insertText(msg, fmt)

        self._edit.setTextCursor(cursor)
        self._edit.ensureCursorVisible()

    def _trim_display(self):
        """Remove oldest lines from display — disk log is unaffected."""
        doc    = self._edit.document()
        cursor = self._edit.textCursor()
        cursor.movePosition(cursor.MoveOperation.Start)
        lines_to_remove = doc.blockCount() - DISPLAY_LINES
        if lines_to_remove > 0:
            cursor.movePosition(
                cursor.MoveOperation.Down,
                cursor.MoveMode.KeepAnchor,
                lines_to_remove)
            cursor.removeSelectedText()
            self._line_count = DISPLAY_LINES

    def reset_dim_throttle(self):
        self._last_dim_time = 0.0

    def trim_log_file(self, keep_lines: int = 5000):
        """Trim the log file on disk to keep_lines most recent lines."""
        if not self._log_manager:
            return
        log_path = self._log_manager.path
        if not os.path.exists(log_path):
            return
        try:
            with open(log_path, "r", encoding="utf-8") as f:
                lines = f.readlines()
            if len(lines) > keep_lines:
                with open(log_path, "w", encoding="utf-8") as f:
                    f.writelines(lines[-keep_lines:])
        except Exception:
            pass

    def clear(self):
        """Clear display only — disk log is preserved."""
        self._stop_auto_refresh()
        self._edit.clear()
        self._line_count    = 0
        self._last_dim_time = 0.0

    def trim_log_file(self, keep_lines: int = 5000):
        """Trim the log file on disk to keep_lines most recent lines."""
        if not self._log_manager:
            return
        path = self._log_manager.path
        if not os.path.exists(path):
            return
        try:
            with open(path, "r", encoding="utf-8") as f:
                lines = f.readlines()
            if len(lines) > keep_lines:
                with open(path, "w", encoding="utf-8") as f:
                    f.writelines(lines[-keep_lines:])
        except Exception:
            pass