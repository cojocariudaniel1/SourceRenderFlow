"""
tabs/settings_tab.py
Global settings — FFmpeg path, default folders, resolution, idle timeout, theme.
"""

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QFrame,
    QFileDialog, QMessageBox, QSlider, QLabel, QScrollArea
)
from PySide6.QtCore import Qt, QTimer

import config
from constants import BG3, BG2, ACCENT, ACCENT2, GREEN, FG, FG2, BORDER, PROGRESS
from widgets import make_button, make_entry, make_label, make_browse_row
from widgets.styled import browse_start_directory, remember_browse_directory
from widgets.styled import init_theme


class SettingsTab(QWidget):
    def __init__(self, cfg: dict, parent=None):
        super().__init__(parent)
        self.cfg = cfg
        self._build()

    def _build(self):
        # Wrap in scroll area so it never clips on small windows
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setStyleSheet("QScrollArea { border: none; background: transparent; }")

        container = QWidget()
        container.setStyleSheet(f"background: {BG2};")
        scroll.setWidget(container)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)

        layout = QVBoxLayout(container)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)
        layout.setAlignment(Qt.AlignTop)

        layout.addWidget(make_label("SETTINGS", ACCENT, bold=True, size=12))

        # ── FFmpeg ────────────────────────────────────────────
        layout.addWidget(self._section_label("FFMPEG"))
        ff_frame = self._frame()
        ff = QVBoxLayout(ff_frame)
        ff.setContentsMargins(12, 10, 12, 10)
        ff.setSpacing(8)

        self.ffmpeg_edit = make_entry("ffmpeg or full path to ffmpeg.exe")
        self.ffmpeg_edit.setText(self.cfg.get("ffmpeg", "ffmpeg"))
        row = QHBoxLayout()
        row.addWidget(make_label("FFmpeg binary", FG2))
        row.addWidget(self.ffmpeg_edit, 1)
        btn = make_button("…", FG2, "#000")
        btn.setFixedWidth(28)
        btn.clicked.connect(self._browse_ffmpeg)
        row.addWidget(btn)
        ff.addLayout(row)
        layout.addWidget(ff_frame)

        # ── Default Paths ─────────────────────────────────────
        layout.addWidget(self._section_label("DEFAULT PATHS"))
        path_frame = self._frame()
        pf = QVBoxLayout(path_frame)
        pf.setContentsMargins(12, 10, 12, 10)
        pf.setSpacing(8)

        self.momentum_edit = make_entry()
        self.momentum_edit.setText(self.cfg.get("momentum_folder", ""))
        self.output_edit = make_entry()
        self.output_edit.setText(self.cfg.get("output_folder", ""))

        pf.addLayout(make_browse_row("Momentum folder", self.momentum_edit, is_dir=True, cfg=self.cfg))
        pf.addLayout(make_browse_row("Output folder",   self.output_edit,   is_dir=True, cfg=self.cfg))
        layout.addWidget(path_frame)

        # ── Recording ─────────────────────────────────────────
        layout.addWidget(self._section_label("RECORDING"))
        rec_frame = self._frame()
        rf = QVBoxLayout(rec_frame)
        rf.setContentsMargins(12, 10, 12, 10)
        rf.setSpacing(8)

        self.width_edit  = make_entry("2560", width=100)
        self.height_edit = make_entry("1440", width=100)
        self.idle_edit   = make_entry("120",  width=100)
        self.width_edit.setText(str(self.cfg.get("video_width",  2560)))
        self.height_edit.setText(str(self.cfg.get("video_height", 1440)))
        self.idle_edit.setText(str(self.cfg.get("idle_timeout",   120)))

        for label, widget in [
            ("Video width",      self.width_edit),
            ("Video height",     self.height_edit),
            ("Idle timeout (s)", self.idle_edit),
        ]:
            row = QHBoxLayout()
            lbl = make_label(label, FG2)
            lbl.setFixedWidth(160)
            row.addWidget(lbl)
            row.addWidget(widget)
            row.addStretch()
            rf.addLayout(row)
        layout.addWidget(rec_frame)

        # ── Theme / Font Size ──────────────────────────────────
        layout.addWidget(self._section_label("THEME"))
        theme_frame = self._frame()
        tf = QVBoxLayout(theme_frame)
        tf.setContentsMargins(12, 10, 12, 10)
        tf.setSpacing(10)

        tf.addWidget(make_label(
            "Font size scale  (0 = default, +2 = slightly larger, +4 = comfortable)",
            FG2))

        slider_row = QHBoxLayout()
        self.font_slider = QSlider(Qt.Horizontal)
        self.font_slider.setMinimum(-2)
        self.font_slider.setMaximum(8)
        self.font_slider.setValue(self.cfg.get("font_size_offset", 2))
        self.font_slider.setTickInterval(1)
        self.font_slider.setTickPosition(QSlider.TicksBelow)
        self.font_slider.setStyleSheet(f"""
            QSlider::groove:horizontal {{
                background: {BG3}; height: 6px; border-radius: 3px;
            }}
            QSlider::handle:horizontal {{
                background: {ACCENT}; width: 16px; height: 16px;
                margin: -5px 0; border-radius: 8px;
            }}
            QSlider::sub-page:horizontal {{
                background: {ACCENT}; border-radius: 3px;
            }}
        """)
        self.font_val_label = make_label(
            self._offset_label(self.font_slider.value()), ACCENT2)
        self.font_slider.valueChanged.connect(self._on_font_slider)

        slider_row.addWidget(self.font_slider, 1)
        slider_row.addWidget(self.font_val_label)
        tf.addLayout(slider_row)

        # Preview box
        tf.addWidget(make_label("Preview:", FG2))
        self.preview_label = QLabel(
            "  Sent 720 frames | Deleted 680 | Current: surf_eryr20719.tga\n"
            "  FFmpeg encoding at 60fps DNxHR HQ → output.mov\n"
            "  ✓ Recording finished — 7000 frames processed")
        self._update_preview_style()
        tf.addWidget(self.preview_label)

        layout.addWidget(theme_frame)

        # ── Save ──────────────────────────────────────────────
        save_btn = make_button("💾  SAVE SETTINGS", ACCENT, "#000000")
        save_btn.clicked.connect(self._save)
        layout.addWidget(save_btn)

        self.status_label = make_label("", GREEN)
        layout.addWidget(self.status_label)
        layout.addStretch()

    # ── Helpers ───────────────────────────────────────────────

    def _frame(self) -> QFrame:
        f = QFrame()
        f.setStyleSheet(f"background:{BG3}; border:1px solid {BORDER}; border-radius:4px;")
        return f

    def _section_label(self, text: str) -> QLabel:
        return make_label(text, ACCENT, bold=True)

    def _offset_label(self, val: int) -> str:
        sign = "+" if val >= 0 else ""
        scaled = round(val * 0.5)
        sizes = (9 + scaled, 10 + scaled, 12 + scaled)
        return f"{sign}{val}  (sizes: {sizes[0]} / {sizes[1]} / {sizes[2]}pt)"

    def _update_preview_style(self):
        size = 10 + self.font_slider.value()
        self.preview_label.setStyleSheet(f"""
            QLabel {{
                font-family: Consolas;
                font-size: {size}pt;
                color: {PROGRESS};
                background: #0a0a0a;
                border: 1px solid {BORDER};
                border-radius: 4px;
                padding: 8px;
            }}
        """)

    def _on_font_slider(self, val: int):
        self.font_val_label.setText(self._offset_label(val))
        self._update_preview_style()

    # ── Actions ───────────────────────────────────────────────

    def _browse_ffmpeg(self):
        start_directory = browse_start_directory(self.cfg, self.ffmpeg_edit.text().strip())
        path, _ = QFileDialog.getOpenFileName(
            self, "Select FFmpeg executable", start_directory,
            "Executable (*.exe);;All (*.*)")
        if path:
            self.ffmpeg_edit.setText(path.replace("/", "\\"))
            remember_browse_directory(self.cfg, path)

    def _save(self):
        try:
            self.cfg["ffmpeg"]           = self.ffmpeg_edit.text().strip()
            self.cfg["momentum_folder"]  = self.momentum_edit.text().strip()
            self.cfg["output_folder"]    = self.output_edit.text().strip()
            self.cfg["video_width"]      = int(self.width_edit.text())
            self.cfg["video_height"]     = int(self.height_edit.text())
            self.cfg["idle_timeout"]     = int(self.idle_edit.text())
            self.cfg["font_size_offset"] = self.font_slider.value()
            config.save(self.cfg)

            # Apply font size immediately to all existing log widgets via init_theme
            init_theme(self.cfg["font_size_offset"])

            self.status_label.setText("✓  Settings saved  (restart the app to apply font size everywhere)")
            QTimer.singleShot(4000, lambda: self.status_label.setText(""))
        except Exception as e:
            QMessageBox.critical(self, "Error", str(e))
