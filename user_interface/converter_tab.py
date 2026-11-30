"""Simple video format conversion tab."""

import os

from PySide6.QtCore import QObject, Signal, Slot
from PySide6.QtWidgets import QComboBox, QMessageBox, QVBoxLayout, QWidget

from constants import ACCENT, BG3, FG, FG2, RED, BORDER
from core.ffmpeg_runner import FFmpegRunner
from widgets import LogWidget, make_browse_row, make_button, make_entry, make_label
from widgets.styled import _FS_MD


class ConversionSignals(QObject):
    output = Signal(str, str)
    finished = Signal(int)


class ConverterTab(QWidget):
    """Converts a selected video to a user-selected container format."""

    FORMATS = {
        "MP4 (H.264 + AAC)": ("mp4", ["-c:v", "libx264", "-preset", "medium", "-crf", "18",
                               "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k",
                               "-movflags", "+faststart"]),
        "MP4 (WhatsApp / Messenger)": ("mp4", ["-c:v", "libx264", "-preset", "medium", "-crf", "28",
                                             "-pix_fmt", "yuv420p", "-profile:v", "baseline",
                                             "-c:a", "aac",
                                             "-b:a", "96k", "-movflags", "+faststart"]),
        "MKV (H.264 + AAC)": ("mkv", ["-c:v", "libx264", "-preset", "medium", "-crf", "18",
                               "-c:a", "aac", "-b:a", "192k"]),
        "WebM (VP9 + Opus)": ("webm", ["-c:v", "libvpx-vp9", "-crf", "30", "-b:v", "0",
                                "-c:a", "libopus", "-b:a", "128k"]),
        "WebM (AV1 + Opus, smallest)": ("webm", ["-c:v", "libaom-av1", "-crf", "35", "-b:v", "0",
                                             "-cpu-used", "6", "-c:a", "libopus", "-b:a", "96k"]),
        "MOV (H.264 + AAC)": ("mov", ["-c:v", "libx264", "-preset", "medium", "-crf", "18",
                               "-c:a", "aac", "-b:a", "192k"]),
    }

    RESOLUTIONS = {
        "Keep original resolution": None,
        "1440p (2560 × 1440)": 1440,
        "1080p (1920 × 1080)": 1080,
        "720p (1280 × 720)": 720,
        "480p (854 × 480)": 480,
    }

    FRAME_RATES = {
        "Keep original frame rate": None,
        "60 fps": 60,
        "30 fps": 30,
    }

    def __init__(self, cfg: dict, parent=None):
        super().__init__(parent)
        self.cfg = cfg
        self.runner = None
        self._signals = ConversionSignals()
        self._signals.output.connect(self._on_output)
        self._signals.finished.connect(self._on_finished)
        self._build()

    def _build(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)

        layout.addWidget(make_label("VIDEO CONVERTER", ACCENT, bold=True, size=12))
        layout.addWidget(make_label(
            "Choose a source video and output format. Example: WebM to MP4.", FG2))

        self.input_edit = make_entry("Select a video file")
        self.output_edit = make_entry("Choose where to save the converted video")
        self.format_combo = QComboBox()
        self.format_combo.addItems(self.FORMATS)
        self.resolution_combo = QComboBox()
        self.resolution_combo.addItems(self.RESOLUTIONS)
        self.frame_rate_combo = QComboBox()
        self.frame_rate_combo.addItems(self.FRAME_RATES)
        combo_style = f"""
            QComboBox {{ background:{BG3}; color:{FG}; border:1px solid {BORDER};
                         padding:5px 8px; font-family:Consolas; font-size:{_FS_MD}pt; }}
            QComboBox QAbstractItemView {{ background:{BG3}; color:{FG}; }}
        """
        self.format_combo.setStyleSheet(combo_style)
        self.resolution_combo.setStyleSheet(combo_style)
        self.frame_rate_combo.setStyleSheet(combo_style)
        self.input_edit.textChanged.connect(self._suggest_output)
        self.format_combo.currentTextChanged.connect(self._on_format_change)

        layout.addLayout(make_browse_row("Source video", self.input_edit, cfg=self.cfg))
        layout.addWidget(make_label("CONVERT TO", ACCENT, bold=True))
        layout.addWidget(self.format_combo)
        layout.addWidget(make_label("RESOLUTION", ACCENT, bold=True))
        layout.addWidget(self.resolution_combo)
        layout.addWidget(make_label(
            "Lower resolutions reduce file size. The video keeps its original aspect ratio.", FG2))
        layout.addWidget(make_label("FRAME RATE", ACCENT, bold=True))
        layout.addWidget(self.frame_rate_combo)
        layout.addWidget(make_label(
            "30 fps is best for small, widely compatible chat videos; choose 60 fps for smoother motion.", FG2))
        layout.addLayout(make_browse_row("Output video", self.output_edit, save=True, cfg=self.cfg))

        self.convert_btn = make_button("CONVERT VIDEO", ACCENT, "#000000")
        self.cancel_btn = make_button("CANCEL", RED, "#ffffff")
        self.cancel_btn.setEnabled(False)
        self.convert_btn.clicked.connect(self._convert)
        self.cancel_btn.clicked.connect(self._cancel)
        layout.addWidget(self.convert_btn)
        layout.addWidget(self.cancel_btn)

        layout.addWidget(make_label("OUTPUT", ACCENT, bold=True))
        self.log = LogWidget(font_size=_FS_MD)
        layout.addWidget(self.log, 1)

    def _suggest_output(self, *_):
        source = self.input_edit.text().strip()
        if not source:
            return
        extension, _ = self.FORMATS[self.format_combo.currentText()]
        stem, _ = os.path.splitext(source)
        self.output_edit.setText(f"{stem}.{extension}")

    def _on_format_change(self, _format: str):
        self._suggest_output()
        if self.format_combo.currentText() == "MP4 (WhatsApp / Messenger)":
            self.frame_rate_combo.setCurrentText("30 fps")

    def _convert(self):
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

        extension, options = self.FORMATS[self.format_combo.currentText()]
        output_stem, output_extension = os.path.splitext(output)
        extension_note = ""
        if output_extension.lower() != f".{extension}":
            output = f"{output_stem}.{extension}"
            self.output_edit.setText(output)
            extension_note = f"Output extension changed to .{extension} to match the selected format.\n"
        target_height = self.RESOLUTIONS[self.resolution_combo.currentText()]
        target_fps = self.FRAME_RATES[self.frame_rate_combo.currentText()]
        ffmpeg = self.cfg.get("ffmpeg", "ffmpeg")
        # ``min`` prevents a smaller source from being enlarged.  ``-2``
        # keeps the aspect ratio and guarantees an encoder-safe even width.
        filters = ["-vf", f"scale=-2:min(ih\\,{target_height})"] if target_height else []
        fps_options = ["-r", str(target_fps)] if target_fps else []
        if self.format_combo.currentText() == "MP4 (WhatsApp / Messenger)":
            # Level 3.1 handles 720p30; 60 fps needs the higher level 4.0.
            options = [*options, "-level", "3.1" if target_fps == 30 else "4.0"]
        command = [ffmpeg, "-y", "-i", source, *filters, *options, *fps_options, output]

        self.log.clear()
        self.log.write(extension_note + "Starting conversion:\n  " + " ".join(command) + "\n\n", "accent")
        self.convert_btn.setEnabled(False)
        self.cancel_btn.setEnabled(True)
        self.runner = FFmpegRunner(
            on_output=lambda line: self._signals.output.emit(line, "dim"),
            on_finished=lambda rc: self._signals.finished.emit(rc),
        )
        self.runner.run(command)

    def _cancel(self):
        if self.runner:
            self.runner.kill()
        self.log.write("\nCancellation requested.\n", "error")

    @Slot(str, str)
    def _on_output(self, text: str, level: str):
        self.log.write(text, level)

    @Slot(int)
    def _on_finished(self, return_code: int):
        self.convert_btn.setEnabled(True)
        self.cancel_btn.setEnabled(False)
        if return_code == 0:
            self.log.write("\nConversion complete.\n", "success")
        else:
            self.log.write(f"\nConversion stopped (exit code {return_code}).\n", "error")
