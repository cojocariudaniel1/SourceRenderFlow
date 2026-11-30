"""
tabs/audio_tab.py
Audio tools — add/replace, remove, extract.
"""

import os

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QFrame,
    QTabWidget, QCheckBox, QButtonGroup, QRadioButton, QMessageBox
)
from PySide6.QtCore import Qt

from constants import BG, BG2, BG3, ACCENT, ACCENT2, FG, FG2, BORDER
from widgets.styled import _FS_MD
from core.ffmpeg_runner import FFmpegRunner
from widgets import LogWidget, make_button, make_entry, make_label, make_browse_row


def _section(title: str) -> tuple[QFrame, QVBoxLayout]:
    frame = QFrame()
    frame.setStyleSheet(f"background:{BG3}; border:1px solid {BORDER}; border-radius:4px;")
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(12, 10, 12, 10)
    layout.setSpacing(6)
    layout.addWidget(make_label(title, ACCENT, bold=True))
    return frame, layout


class AudioTab(QWidget):
    def __init__(self, cfg: dict, parent=None):
        super().__init__(parent)
        self.cfg = cfg
        self._build()

    def _build(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)

        layout.addWidget(make_label("AUDIO TOOLS", ACCENT, bold=True, size=12))

        tabs = QTabWidget()
        tabs.setStyleSheet(f"""
            QTabWidget::pane {{ background: {BG2}; border: 1px solid {BORDER}; }}
            QTabBar::tab {{
                background: {BG3}; color: {FG2};
                padding: 6px 16px; font-family: Consolas; font-size: 9pt;
                border: none;
            }}
            QTabBar::tab:selected {{ background: {BG}; color: {ACCENT2}; }}
            QTabBar::tab:hover {{ color: {FG}; }}
        """)

        tabs.addTab(self._build_add_tab(),     "  Add / Replace Audio  ")
        tabs.addTab(self._build_remove_tab(),  "  Remove Audio  ")
        tabs.addTab(self._build_extract_tab(), "  Extract Audio  ")
        layout.addWidget(tabs, 1)

    # ── Add / Replace ─────────────────────────────────────────

    def _build_add_tab(self) -> QWidget:
        w = QWidget()
        w.setStyleSheet(f"background: {BG2};")
        layout = QVBoxLayout(w)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)

        frame, fl = _section("FILES")
        self.aa_video = make_entry("path/to/video.mp4")
        self.aa_audio = make_entry("path/to/audio.mp3")
        self.aa_out   = make_entry("path/to/output.mp4")
        fl.addLayout(make_browse_row("Video",  self.aa_video, cfg=self.cfg))
        fl.addLayout(make_browse_row("Audio",  self.aa_audio, cfg=self.cfg))
        fl.addLayout(make_browse_row("Output", self.aa_out, save=True, cfg=self.cfg))
        self.aa_video.textChanged.connect(self._suggest_add_output)
        layout.addWidget(frame)

        self.aa_shortest = QCheckBox("Trim output to shortest stream")
        self.aa_shortest.setChecked(True)
        self.aa_shortest.setStyleSheet(self._check_style())
        layout.addWidget(self.aa_shortest)

        btn = make_button("▶  ADD / REPLACE AUDIO", ACCENT, "#000000")
        self.aa_log = LogWidget(font_size=_FS_MD)
        btn.clicked.connect(lambda: self._run_add_audio())
        layout.addWidget(btn)
        layout.addWidget(make_label("OUTPUT", ACCENT, bold=True))
        layout.addWidget(self.aa_log, 1)
        return w

    def _suggest_add_output(self, *_):
        source = self.aa_video.text().strip()
        if source:
            stem, extension = os.path.splitext(source)
            self.aa_out.setText(f"{stem}_with_audio{extension or '.mp4'}")

    def _suggest_remove_output(self, *_):
        source = self.ra_in.text().strip()
        if source:
            stem, extension = os.path.splitext(source)
            self.ra_out.setText(f"{stem}_no_audio{extension or '.mp4'}")

    def _suggest_extract_output(self, *_):
        source = self.ea_in.text().strip()
        if source:
            stem, _ = os.path.splitext(source)
            formats = ["aac", "mp3", "wav", "flac", "aac"]
            fmt = formats[max(0, self.ea_fmt_group.checkedId())]
            self.ea_out.setText(f"{stem}_audio.{fmt}")

    def _run_add_audio(self):
        video = self.aa_video.text().strip()
        audio = self.aa_audio.text().strip()
        out   = self.aa_out.text().strip()
        if not video or not audio or not out:
            QMessageBox.critical(self, "Error", "All three fields are required.")
            return
        ffmpeg   = self.cfg.get("ffmpeg", "ffmpeg")
        shortest = "-shortest" if self.aa_shortest.isChecked() else ""
        cmd = f'"{ffmpeg}" -i "{video}" -i "{audio}" -c:v copy -c:a aac -map 0:v:0 -map 1:a:0 {shortest} "{out}"'
        self._run(cmd, self.aa_log)

    # ── Remove ────────────────────────────────────────────────

    def _build_remove_tab(self) -> QWidget:
        w = QWidget()
        w.setStyleSheet(f"background: {BG2};")
        layout = QVBoxLayout(w)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)

        frame, fl = _section("FILES")
        self.ra_in  = make_entry("path/to/input.mp4")
        self.ra_out = make_entry("path/to/output.mp4")
        fl.addLayout(make_browse_row("Input",  self.ra_in, cfg=self.cfg))
        fl.addLayout(make_browse_row("Output", self.ra_out, save=True, cfg=self.cfg))
        self.ra_in.textChanged.connect(self._suggest_remove_output)
        layout.addWidget(frame)

        btn = make_button("▶  REMOVE AUDIO", ACCENT, "#000000")
        self.ra_log = LogWidget(font_size=_FS_MD)
        btn.clicked.connect(self._run_remove_audio)
        layout.addWidget(btn)
        layout.addWidget(make_label("OUTPUT", ACCENT, bold=True))
        layout.addWidget(self.ra_log, 1)
        return w

    def _run_remove_audio(self):
        inp = self.ra_in.text().strip()
        out = self.ra_out.text().strip()
        if not inp or not out:
            QMessageBox.critical(self, "Error", "Both fields are required.")
            return
        ffmpeg = self.cfg.get("ffmpeg", "ffmpeg")
        cmd = f'"{ffmpeg}" -i "{inp}" -an -c:v copy "{out}"'
        self._run(cmd, self.ra_log)

    # ── Extract ───────────────────────────────────────────────

    def _build_extract_tab(self) -> QWidget:
        w = QWidget()
        w.setStyleSheet(f"background: {BG2};")
        layout = QVBoxLayout(w)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)

        frame, fl = _section("FILES")
        self.ea_in  = make_entry("path/to/input.mp4")
        self.ea_out = make_entry("path/to/output.aac")
        fl.addLayout(make_browse_row("Input",  self.ea_in, cfg=self.cfg))
        fl.addLayout(make_browse_row("Output", self.ea_out, save=True, cfg=self.cfg))
        self.ea_in.textChanged.connect(self._suggest_extract_output)
        layout.addWidget(frame)

        fmt_frame, fmt_layout = _section("FORMAT")
        fmt_row = QHBoxLayout()
        self.ea_fmt_group = QButtonGroup(self)
        for i, fmt in enumerate(["aac", "mp3", "wav", "flac", "copy"]):
            rb = QRadioButton(fmt)
            rb.setStyleSheet(f"""
                QRadioButton {{ color: {FG}; font-family: Consolas; font-size: 9pt; background: transparent; }}
                QRadioButton::indicator {{ width:13px; height:13px; }}
                QRadioButton::indicator:checked {{ background: {ACCENT}; border: 2px solid {BG3}; border-radius: 6px; }}
                QRadioButton::indicator:unchecked {{ background: {BG3}; border: 1px solid {BORDER}; border-radius: 6px; }}
            """)
            if i == 0:
                rb.setChecked(True)
            self.ea_fmt_group.addButton(rb, i)
            fmt_row.addWidget(rb)
        fmt_row.addStretch()
        fmt_layout.addLayout(fmt_row)
        self.ea_fmt_group.buttonClicked.connect(self._suggest_extract_output)
        layout.addWidget(fmt_frame)

        btn = make_button("▶  EXTRACT AUDIO", ACCENT, "#000000")
        self.ea_log = LogWidget(font_size=_FS_MD)
        btn.clicked.connect(self._run_extract_audio)
        layout.addWidget(btn)
        layout.addWidget(make_label("OUTPUT", ACCENT, bold=True))
        layout.addWidget(self.ea_log, 1)
        return w

    def _run_extract_audio(self):
        inp = self.ea_in.text().strip()
        out = self.ea_out.text().strip()
        if not inp or not out:
            QMessageBox.critical(self, "Error", "Both fields are required.")
            return
        ffmpeg = self.cfg.get("ffmpeg", "ffmpeg")
        fmts   = ["aac", "mp3", "wav", "flac", "copy"]
        fmt    = fmts[self.ea_fmt_group.checkedId()]
        codec  = "copy" if fmt == "copy" else fmt
        cmd = f'"{ffmpeg}" -i "{inp}" -vn -c:a {codec} "{out}"'
        self._run(cmd, self.ea_log)

    # ── Shared runner ─────────────────────────────────────────

    def _run(self, cmd: str, log: LogWidget):
        log.clear()
        log.write(f"$ {cmd}\n\n", "accent")
        FFmpegRunner(
            on_output   = lambda line: log.write(line, "dim"),
            on_finished = lambda rc: log.write(
                f"\nDone (exit code {rc})\n",
                "success" if rc == 0 else "error"),
        ).run(cmd)

    def _check_style(self) -> str:
        return f"""
            QCheckBox {{ color: {FG}; font-family: Consolas; font-size: 9pt; background: transparent; }}
            QCheckBox::indicator {{ width: 14px; height: 14px; background: {BG3}; border: 1px solid {BORDER}; }}
            QCheckBox::indicator:checked {{ background: {ACCENT}; }}
        """
