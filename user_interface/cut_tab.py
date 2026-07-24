"""
tabs/cut_tab.py
Video cutter — trim by start/end timestamp.
"""

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QFrame,
    QCheckBox, QMessageBox
)
from PySide6.QtCore import Qt

import config
from constants import BG3, ACCENT, FG, FG2, BORDER
from core.ffmpeg_runner import FFmpegRunner
from widgets import LogWidget, make_button, make_entry, make_label, make_browse_row
from widgets.styled import _FS_MD


class CutTab(QWidget):
    def __init__(self, cfg: dict, parent=None):
        super().__init__(parent)
        self.cfg    = cfg
        self.runner = None
        self._build()

    def _build(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)

        layout.addWidget(make_label("VIDEO CUTTER", ACCENT, bold=True, size=12))

        # Files section
        files_frame = QFrame()
        files_frame.setStyleSheet(f"background:{BG3}; border:1px solid {BORDER}; border-radius:4px;")
        ff = QVBoxLayout(files_frame)
        ff.setContentsMargins(12, 10, 12, 10)
        ff.setSpacing(6)
        ff.addWidget(make_label("FILES", ACCENT, bold=True))

        self.input_edit  = make_entry("path/to/input.mp4")
        self.output_edit = make_entry("path/to/output.mp4")

        ff.addLayout(make_browse_row("Input",  self.input_edit))
        ff.addLayout(make_browse_row("Output", self.output_edit, save=True))
        layout.addWidget(files_frame)

        # Time section
        time_frame = QFrame()
        time_frame.setStyleSheet(f"background:{BG3}; border:1px solid {BORDER}; border-radius:4px;")
        tf = QVBoxLayout(time_frame)
        tf.setContentsMargins(12, 10, 12, 10)
        tf.setSpacing(6)
        tf.addWidget(make_label("TIME RANGE", ACCENT, bold=True))

        self.start_edit = make_entry("00:00:00", width=140)
        self.end_edit   = make_entry("00:00:10", width=140)

        for label, widget in [("Start (HH:MM:SS or sec)", self.start_edit),
                               ("End   (HH:MM:SS or sec)", self.end_edit)]:
            row = QHBoxLayout()
            lbl = make_label(label)
            lbl.setFixedWidth(180)
            row.addWidget(lbl)
            row.addWidget(widget)
            row.addStretch()
            tf.addLayout(row)

        layout.addWidget(time_frame)

        # Options
        self.reenc_check = QCheckBox("Re-encode (slower but frame-accurate; needed for some formats)")
        self.reenc_check.setStyleSheet(f"""
            QCheckBox {{ color: {FG}; font-family: Consolas; font-size: 9pt; background: transparent; }}
            QCheckBox::indicator {{ width: 14px; height: 14px; background: {BG3}; border: 1px solid {BORDER}; }}
            QCheckBox::indicator:checked {{ background: {ACCENT}; }}
        """)
        layout.addWidget(self.reenc_check)

        # Button
        cut_btn = make_button("✂  CUT VIDEO", ACCENT, "#000000")
        cut_btn.clicked.connect(self._cut)
        layout.addWidget(cut_btn)

        # Log
        layout.addWidget(make_label("OUTPUT", ACCENT, bold=True))
        self.log = LogWidget(font_size=_FS_MD)
        layout.addWidget(self.log, 1)

    def _cut(self):
        inp   = self.input_edit.text().strip()
        out   = self.output_edit.text().strip()
        start = self.start_edit.text().strip()
        end   = self.end_edit.text().strip()
        ffmpeg = self.cfg.get("ffmpeg", "ffmpeg")

        if not inp or not out:
            QMessageBox.critical(self, "Error", "Input and output files are required.")
            return

        if self.reenc_check.isChecked():
            cmd = f'"{ffmpeg}" -i "{inp}" -ss {start} -to {end} "{out}"'
        else:
            cmd = f'"{ffmpeg}" -ss {start} -to {end} -i "{inp}" -c copy "{out}"'

        self.log.clear()
        self.log.write(f"$ {cmd}\n\n", "accent")

        self.runner = FFmpegRunner(
            on_output   = lambda line: self.log.write(line, "dim"),
            on_finished = lambda rc: self.log.write(
                f"\nDone (exit code {rc})\n",
                "success" if rc == 0 else "error"),
        )
        self.runner.run(cmd)