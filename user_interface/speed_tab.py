"""Change video playback speed while keeping its audio in sync."""

import os

from PySide6.QtCore import QObject, Signal, Slot
from PySide6.QtWidgets import QDoubleSpinBox, QMessageBox, QVBoxLayout, QWidget

from constants import ACCENT, FG2, RED
from core.ffmpeg_runner import FFmpegRunner
from widgets import LogWidget, make_browse_row, make_button, make_entry, make_label
from widgets.styled import _FS_MD


def _atempo_chain(speed: float) -> str:
    """Build atempo filters, each within FFmpeg's supported 0.5–2 range."""
    factors = []
    remaining = speed
    while remaining > 2.0:
        factors.append(2.0)
        remaining /= 2.0
    while remaining < 0.5:
        factors.append(0.5)
        remaining /= 0.5
    factors.append(remaining)
    return ",".join(f"atempo={factor:.8g}" for factor in factors)


class SpeedSignals(QObject):
    output = Signal(str)
    finished = Signal(int)


class SpeedTab(QWidget):
    """Re-encode a media file at a selected playback speed."""

    def __init__(self, cfg: dict, parent=None):
        super().__init__(parent)
        self.cfg = cfg
        self.runner = None
        self._signals = SpeedSignals()
        self._signals.output.connect(self._on_output)
        self._signals.finished.connect(self._on_finished)
        self._build()

    def _build(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)

        layout.addWidget(make_label("VIDEO SPEED", ACCENT, bold=True, size=12))
        layout.addWidget(make_label(
            "Change playback speed and keep audio in sync. 1.1× plays 10% faster.", FG2))

        self.input_edit = make_entry("Select a video file")
        self.output_edit = make_entry("Choose where to save the sped up video")
        layout.addLayout(make_browse_row("Source video", self.input_edit, cfg=self.cfg))

        layout.addWidget(make_label("PLAYBACK SPEED", ACCENT, bold=True))
        self.speed_spin = QDoubleSpinBox()
        self.speed_spin.setRange(0.1, 100.0)
        self.speed_spin.setDecimals(2)
        self.speed_spin.setSingleStep(0.1)
        self.speed_spin.setValue(1.1)
        self.speed_spin.setSuffix("×")
        self.speed_spin.setStyleSheet(
            f"QDoubleSpinBox {{ background:#171b22; color:#e6edf3; "
            f"border:1px solid #303844; padding:5px 8px; font-size:{_FS_MD}pt; }}")
        self.speed_spin.valueChanged.connect(self._suggest_output)
        layout.addWidget(self.speed_spin)
        layout.addWidget(make_label(
            "Audio pitch is preserved. The output is re-encoded, so processing takes time.", FG2))

        self.input_edit.textChanged.connect(self._suggest_output)
        layout.addLayout(make_browse_row("Output video", self.output_edit, save=True, cfg=self.cfg))

        self.speed_btn = make_button("CHANGE SPEED", ACCENT, "#000000")
        self.cancel_btn = make_button("CANCEL", RED, "#ffffff")
        self.cancel_btn.setEnabled(False)
        self.speed_btn.clicked.connect(self._change_speed)
        self.cancel_btn.clicked.connect(self._cancel)
        layout.addWidget(self.speed_btn)
        layout.addWidget(self.cancel_btn)

        layout.addWidget(make_label("OUTPUT", ACCENT, bold=True))
        self.log = LogWidget(font_size=_FS_MD)
        layout.addWidget(self.log, 1)

    def _suggest_output(self, *_):
        source = self.input_edit.text().strip()
        if not source:
            return
        stem, extension = os.path.splitext(source)
        if not extension:
            extension = ".mp4"
        suffix = f"{self.speed_spin.value():g}x"
        self.output_edit.setText(f"{stem}_{suffix}{extension}")

    def _change_speed(self):
        source = self.input_edit.text().strip()
        output = self.output_edit.text().strip()
        if not source or not output:
            QMessageBox.critical(self, "Missing video", "Select both a source video and an output file.")
            return
        if not os.path.isfile(source):
            QMessageBox.critical(self, "Source not found", f"The source video does not exist:\n{source}")
            return
        if os.path.abspath(source) == os.path.abspath(output):
            QMessageBox.critical(self, "Invalid output", "The output must be a different file from the source.")
            return

        speed = self.speed_spin.value()
        filters = f"setpts=PTS/{speed:.8g},{_atempo_chain(speed)}"
        command = [
            self.cfg.get("ffmpeg", "ffmpeg"), "-y", "-i", source,
            "-filter:v", f"setpts=PTS/{speed:.8g}",
            "-filter:a", _atempo_chain(speed),
            "-c:v", "libx264", "-preset", "medium", "-crf", "18",
            "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", output,
        ]

        self.log.clear()
        self.log.write(f"Speed: {speed:g}×\nFilters: {filters}\nStarting:\n  {' '.join(command)}\n\n", "accent")
        self.speed_btn.setEnabled(False)
        self.cancel_btn.setEnabled(True)
        self.runner = FFmpegRunner(
            on_output=lambda line: self._signals.output.emit(line),
            on_finished=lambda rc: self._signals.finished.emit(rc),
        )
        self.runner.run(command)

    def _cancel(self):
        if self.runner:
            self.runner.kill()
            self.log.write("\nCancellation requested.\n", "error")

    @Slot(str)
    def _on_output(self, text: str):
        self.log.write(text, "dim")

    @Slot(int)
    def _on_finished(self, return_code: int):
        self.speed_btn.setEnabled(True)
        self.cancel_btn.setEnabled(False)
        if return_code == 0:
            self.log.write("\nSpeed adjustment complete.\n", "success")
        else:
            self.log.write(f"\nProcessing stopped (exit code {return_code}).\n", "error")
