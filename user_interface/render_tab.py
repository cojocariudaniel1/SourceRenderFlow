"""
tabs/render_tab.py
Render Flow tab — watches for TGA frames and processes them through FFmpeg.
"""

import os
import gc
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QComboBox,
    QFormLayout, QFrame, QLabel, QMessageBox, QSplitter, QLineEdit, QCheckBox
)
from PySide6.QtGui import QFont, QColor
from PySide6.QtCore import Qt, Signal, QObject, Slot

import config
from constants import PROFILES, BG, BG2, BG3, ACCENT, ACCENT2, FG, FG2, GREEN, RED, BORDER
from core.renderer import Renderer, get_tga_files, delete_tga_files
from widgets import LogWidget, make_button, make_entry, make_label, make_browse_row
from widgets.styled import _FS_MD


# Bridge signals from worker thread → Qt main thread
class RendererSignals(QObject):
    log             = Signal(str, str)   # msg, level
    status          = Signal(str, str)   # msg, level
    progress        = Signal(str)        # progress bar text
    log_manager_ready = Signal(object)   # LogManager instance
    finished        = Signal()


class RenderTab(QWidget):
    def __init__(self, cfg: dict, parent=None):
        super().__init__(parent)
        self.cfg      = cfg
        self.renderer = None
        self._signals = RendererSignals()
        self._signals.log.connect(self._on_log)
        self._signals.status.connect(self._on_status)
        self._signals.progress.connect(self._on_progress)
        self._signals.log_manager_ready.connect(self._on_log_manager_ready)
        self._signals.finished.connect(self._on_finished)
        self._build()

    def _build(self):
        root = QHBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(12)

        left = QVBoxLayout()
        left.setSpacing(10)
        root.addLayout(left, 0)

        left.addWidget(make_label("PROFILE", ACCENT, bold=True))
        self.profile_combo = QComboBox()
        self.profile_combo.addItems(PROFILES.keys())
        self.profile_combo.setStyleSheet(f"""
            QComboBox {{
                background: {BG3}; color: {FG};
                border: 1px solid {BORDER}; padding: 5px 8px;
                font-family: Consolas; font-size: 10pt;
            }}
            QComboBox::drop-down {{ border: none; }}
            QComboBox QAbstractItemView {{
                background: {BG3}; color: {FG};
                selection-background-color: {ACCENT}; selection-color: #000;
            }}
        """)
        self.profile_combo.currentTextChanged.connect(self._on_profile_change)
        left.addWidget(self.profile_combo)

        form_frame = QFrame()
        form_frame.setStyleSheet(f"background:{BG3}; border:1px solid {BORDER}; border-radius:4px;")
        form = QFormLayout(form_frame)
        form.setContentsMargins(12, 10, 12, 10)
        form.setSpacing(8)
        form.setLabelAlignment(Qt.AlignRight)

        def form_entry(default):
            e = make_entry()
            e.setText(str(default))
            e.setFixedWidth(90)
            return e

        self.src_fps_edit   = form_entry(3600)
        self.out_fps_edit   = form_entry(60)
        self.exposure_edit  = form_entry(0.5)
        self.idle_edit      = form_entry(self.cfg.get("idle_timeout", 120))
        self.total_ticks_edit = form_entry(7000)

        for label, widget in [
            ("Source FPS",     self.src_fps_edit),
            ("Output FPS",     self.out_fps_edit),
            ("Exposure",       self.exposure_edit),
            ("Idle Timeout s", self.idle_edit),
            ("Total Ticks",    self.total_ticks_edit),
        ]:
            form.addRow(make_label(label), widget)

        left.addWidget(form_frame)

        self.info_label = make_label("", ACCENT2)
        self.info_label.setWordWrap(True)
        left.addWidget(self.info_label)

        for e in [self.src_fps_edit, self.out_fps_edit, self.exposure_edit]:
            e.textChanged.connect(self._update_info)
        self._update_info()

        path_frame = QFrame()
        path_frame.setStyleSheet(f"background:{BG3}; border:1px solid {BORDER}; border-radius:4px;")
        path_layout = QVBoxLayout(path_frame)
        path_layout.setContentsMargins(12, 10, 12, 10)
        path_layout.setSpacing(6)
        path_layout.addWidget(make_label("PATHS", ACCENT, bold=True))

        self.momentum_edit = make_entry()
        self.momentum_edit.setText(self.cfg.get("momentum_folder", ""))
        self.output_edit = make_entry()
        self.output_edit.setText(self.cfg.get("output_folder", ""))
        self.basename_edit = make_entry()
        self.basename_edit.setText("surf_eryr2")

        path_layout.addLayout(make_browse_row("Momentum", self.momentum_edit, is_dir=True, cfg=self.cfg))
        path_layout.addLayout(make_browse_row("Output",   self.output_edit,   is_dir=True, cfg=self.cfg))
        path_layout.addWidget(make_label("Base Name"))
        path_layout.addWidget(self.basename_edit)
        left.addWidget(path_frame)

        self.start_btn = make_button("▶  START WATCHING", ACCENT, "#000000")
        self.stop_btn  = make_button("■  STOP", RED, "#ffffff")
        self.del_btn   = make_button("🗑  DELETE ALL TGA", BG3, RED)
        self.stop_btn.setEnabled(False)

        self.start_btn.clicked.connect(self._start)
        self.stop_btn.clicked.connect(self._stop)
        self.del_btn.clicked.connect(self._delete_tga)

        for btn in [self.start_btn, self.stop_btn, self.del_btn]:
            left.addWidget(btn)

        self.kill_momentum_chk = QCheckBox("Kill Momentum when done")
        self.kill_momentum_chk.setChecked(self.cfg.get("kill_momentum_on_done", True))
        self.kill_momentum_chk.setStyleSheet(f"""
            QCheckBox {{
                color: {FG2}; font-family: Consolas; font-size: 9pt;
                background: transparent;
            }}
            QCheckBox::indicator {{
                width: 14px; height: 14px;
                border: 1px solid {BORDER}; background: {BG3};
            }}
            QCheckBox::indicator:checked {{
                background: {ACCENT}; border: 1px solid {ACCENT};
            }}
        """)
        self.kill_momentum_chk.stateChanged.connect(self._on_kill_momentum_toggled)
        left.addWidget(self.kill_momentum_chk)

        self.status_label = make_label("IDLE", FG2)
        left.addWidget(self.status_label)
        left.addStretch()

        right = QVBoxLayout()
        right.setSpacing(6)
        root.addLayout(right, 1)

        right.addWidget(make_label("OUTPUT LOG", ACCENT, bold=True))

        self.progress_bar = QLineEdit("  Waiting to start...")
        self.progress_bar.setReadOnly(True)
        self.progress_bar.setFont(QFont("Consolas", _FS_MD + 2, QFont.Weight.Bold))
        self.progress_bar.setStyleSheet(f"""
            QLineEdit {{
                color: #ff9f2f;
                background: #1a1100;
                border: 1px solid #ff9f2f88;
                border-radius: 4px;
                padding: 8px 12px;
                font-family: Consolas;
            }}
        """)
        right.addWidget(self.progress_bar)

        self.log = LogWidget(font_size=_FS_MD)
        right.addWidget(self.log, 1)

        self._on_profile_change(self.profile_combo.currentText())

    def _on_profile_change(self, name: str):
        p = PROFILES[name]
        self.src_fps_edit.setText(str(p["source_fps"]))
        self.out_fps_edit.setText(str(p["output_fps"]))
        self.exposure_edit.setText(str(p["exposure"]))

    def _update_info(self):
        try:
            src   = int(self.src_fps_edit.text())
            out   = int(self.out_fps_edit.text())
            exp   = float(self.exposure_edit.text())
            fpo   = src // out
            blend = max(1, int(fpo * exp))
            self.info_label.setText(
                f"frames/output: {fpo}  |  blend: {blend}  |  samples/sec: {src}")
        except Exception:
            self.info_label.setText("")

    def _on_kill_momentum_toggled(self, state):
        self.cfg["kill_momentum_on_done"] = self.kill_momentum_chk.isChecked()
        config.save(self.cfg)

    def _get_params(self) -> dict:
        try:
            total_ticks = int(self.total_ticks_edit.text())
        except Exception:
            total_ticks = 0
        return {
            "source_fps":      int(self.src_fps_edit.text()),
            "output_fps":      int(self.out_fps_edit.text()),
            "exposure":        float(self.exposure_edit.text()),
            "momentum_folder": self.momentum_edit.text(),
            "output_folder":   self.output_edit.text(),
            "base_name":       self.basename_edit.text(),
            "idle_timeout":    int(self.idle_edit.text()),
            "ffmpeg":          self.cfg.get("ffmpeg", "ffmpeg"),
            "width":           self.cfg.get("video_width", 2560),
            "height":          self.cfg.get("video_height", 1440),
            "total_ticks":          total_ticks,
            "kill_momentum_on_done": self.kill_momentum_chk.isChecked(),
        }

    def _start(self):
        try:
            params = self._get_params()
        except Exception as e:
            QMessageBox.critical(self, "Invalid input", str(e))
            return

        self.cfg["momentum_folder"] = params["momentum_folder"]
        self.cfg["output_folder"]   = params["output_folder"]
        self.cfg["idle_timeout"]    = params["idle_timeout"]
        config.save(self.cfg)

        self.log.clear()
        self.log.reset_dim_throttle()
        self.progress_bar.setText("  Waiting for first frame...")
        self.start_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)

        self.renderer = Renderer(
            params,
            on_log               = lambda m, l: self._signals.log.emit(m, l),
            on_status            = lambda m, l: self._signals.status.emit(m, l),
            on_progress          = lambda m: self._signals.progress.emit(m),
            on_log_manager_ready = lambda mgr: self._signals.log_manager_ready.emit(mgr),
            on_finished          = lambda: self._signals.finished.emit(),
        )
        self.renderer.start()

    def _stop(self):
        if self.renderer:
            self.renderer.stop()
        self._on_status("STOPPING...", "error")
        gc.collect()

    def _delete_tga(self):
        folder = self.momentum_edit.text()
        base   = self.basename_edit.text()
        files  = get_tga_files(folder, base)
        if not files:
            self.log.write("No TGA files found.\n", "dim")
            return
        reply = QMessageBox.question(
            self, "Delete TGA files",
            f"Delete {len(files)} TGA files from:\n{folder}?")
        if reply == QMessageBox.Yes:
            n = delete_tga_files(folder, base)
            self.log.write(f"Deleted {n} TGA files.\n", "success")

    @Slot(str, str)
    def _on_log(self, msg: str, level: str):
        self.log.write(msg, level)

    @Slot(str)
    def _on_progress(self, msg: str):
        self.progress_bar.setText("  " + msg.strip())

    @Slot(str, str)
    def _on_status(self, msg: str, level: str):
        colors = {"accent": ACCENT, "success": GREEN, "error": RED, "info": FG}
        color  = colors.get(level, FG2)
        self.status_label.setText(msg)
        self.status_label.setStyleSheet(
            f"color: {color}; font-family: Consolas; font-size: 9pt; background: transparent;")

    @Slot(object)
    def _on_log_manager_ready(self, manager):
        self.log.set_log_manager(manager)

    @Slot()
    def _on_finished(self):
        self.start_btn.setEnabled(True)
        self.stop_btn.setEnabled(False)
        self._on_status("IDLE", "info")
        self.progress_bar.setText("  Done.")
        # Final reload from file to show complete log, trim, then stop auto-refresh
        self.log.trim_log_file(keep_lines=5000)
        self.log._reload_from_file()
        self.log._stop_auto_refresh()
        gc.collect()
        self.log.write("\nSystem: Memory cleanup completed.\n", "dim")