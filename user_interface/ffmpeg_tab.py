"""
tabs/ffmpeg_tab.py
Raw FFmpeg command runner with quick presets.
"""

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QTextEdit, QFrame, QScrollArea
)
from PySide6.QtCore import Qt, Signal, QObject, Slot
from PySide6.QtGui import QFont

import config
from constants import FFMPEG_PRESETS, BG, BG3, FG, FG2, ACCENT, ACCENT2, GREEN, RED, BORDER
from core.ffmpeg_runner import FFmpegRunner
from widgets import LogWidget, make_button, make_label, make_entry
from widgets.styled import _FS_MD


class FFmpegTab(QWidget):
    def __init__(self, cfg: dict, parent=None):
        super().__init__(parent)
        self.cfg    = cfg
        self.runner = None
        self._build()

    def _build(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)

        # FFmpeg path row
        path_row = QHBoxLayout()
        path_row.addWidget(make_label("FFmpeg binary"))
        self.ffmpeg_edit = make_entry()
        self.ffmpeg_edit.setText(self.cfg.get("ffmpeg", "ffmpeg"))
        path_row.addWidget(self.ffmpeg_edit, 1)
        layout.addLayout(path_row)

        # Command input
        layout.addWidget(make_label("COMMAND", ACCENT, bold=True))
        self.cmd_edit = QTextEdit()
        self.cmd_edit.setFont(QFont("Consolas", 10))
        self.cmd_edit.setFixedHeight(80)
        self.cmd_edit.setStyleSheet(f"""
            QTextEdit {{
                background: {BG3}; color: {FG};
                border: 1px solid {BORDER}; border-radius: 4px;
                padding: 6px; font-family: Consolas; font-size: 10pt;
            }}
            QTextEdit:focus {{ border: 1px solid {ACCENT}; }}
        """)
        self.cmd_edit.setPlainText('ffmpeg -i input.mp4 output.mp4')
        layout.addWidget(self.cmd_edit)

        # Run / Kill buttons
        btn_row = QHBoxLayout()
        run_btn  = make_button("▶  RUN",  ACCENT,  "#000000")
        kill_btn = make_button("■  KILL", RED,     "#ffffff")
        run_btn.clicked.connect(self._run)
        kill_btn.clicked.connect(self._kill)
        btn_row.addWidget(run_btn)
        btn_row.addWidget(kill_btn)
        btn_row.addStretch()
        layout.addLayout(btn_row)

        # Presets
        layout.addWidget(make_label("QUICK PRESETS", ACCENT, bold=True))
        presets_row = QHBoxLayout()
        presets_row.setSpacing(6)
        for label, cmd in FFMPEG_PRESETS:
            btn = make_button(label, BG3, ACCENT2)
            btn.clicked.connect(lambda checked=False, c=cmd: self.cmd_edit.setPlainText(c))
            presets_row.addWidget(btn)
        presets_row.addStretch()
        layout.addLayout(presets_row)

        # Log
        layout.addWidget(make_label("OUTPUT", ACCENT, bold=True))
        self.log = LogWidget(font_size=_FS_MD)
        layout.addWidget(self.log, 1)

    def _run(self):
        cmd = self.cmd_edit.toPlainText().strip()
        if not cmd:
            return
        self.log.clear()
        self.log.write(f"$ {cmd}\n\n", "accent")
        self.cfg["ffmpeg"] = self.ffmpeg_edit.text()
        config.save(self.cfg)

        self.runner = FFmpegRunner(
            on_output   = lambda line: self.log.write(line, "dim"),
            on_finished = lambda rc: self.log.write(
                f"\nProcess exited with code {rc}\n",
                "success" if rc == 0 else "error"),
        )
        self.runner.run(cmd)

    def _kill(self):
        if self.runner:
            self.runner.kill()
            self.log.write("\nProcess killed.\n", "error")