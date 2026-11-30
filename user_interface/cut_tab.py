"""Video cutter and multi-file concatenator."""

import os
import shlex
import tempfile

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QFrame, QCheckBox, QMessageBox,
    QFileDialog, QListWidget, QSlider, QLabel, QSizePolicy, QScrollArea,
    QComboBox,
)
from PySide6.QtCore import Qt, QUrl, Signal, QTimer, QObject, Slot
from PySide6.QtMultimedia import QMediaPlayer, QAudioOutput, QVideoSink, QMediaMetaData
from PySide6.QtGui import QPixmap

from constants import BG3, ACCENT, FG, BORDER
from core.ffmpeg_runner import FFmpegRunner
from widgets import LogWidget, make_button, make_entry, make_label, make_browse_row
from widgets.styled import browse_start_directory, remember_browse_directory
from widgets.styled import _FS_MD


class RangeSlider(QWidget):
    """Range slider with draggable start and end handles."""
    rangeChanged = Signal(int, int)

    def __init__(self):
        super().__init__()
        self.setMinimumHeight(30)
        self.duration = self.start = self.end = 0
        self._drag = None

    def set_duration(self, duration):
        self.duration = max(0, duration)
        self.start, self.end = 0, self.duration
        self.rangeChanged.emit(self.start, self.end)
        self.update()

    def set_range(self, start, end):
        self.start = max(0, min(int(start), self.duration))
        self.end = max(self.start, min(int(end), self.duration))
        self.rangeChanged.emit(self.start, self.end)
        self.update()

    def _x(self, value):
        return 10 + (self.width()-20) * (value/self.duration if self.duration else 0)

    def paintEvent(self, event):
        from PySide6.QtGui import QPainter, QPen, QColor
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        y = self.height() // 2
        p.setPen(QPen(QColor(BORDER), 5, Qt.SolidLine, Qt.RoundCap))
        p.drawLine(10, y, self.width()-10, y)
        p.setPen(QPen(QColor(ACCENT), 5, Qt.SolidLine, Qt.RoundCap))
        p.drawLine(int(self._x(self.start)), y, int(self._x(self.end)), y)
        p.setBrush(QColor(ACCENT)); p.setPen(Qt.NoPen)
        p.drawEllipse(int(self._x(self.start))-7, y-7, 14, 14)
        p.drawEllipse(int(self._x(self.end))-7, y-7, 14, 14)

    def mousePressEvent(self, event):
        if not self.duration: return
        x = event.position().x()
        self._drag = "start" if abs(x-self._x(self.start)) <= abs(x-self._x(self.end)) else "end"
        self._move(x)

    def mouseMoveEvent(self, event):
        if self._drag: self._move(event.position().x())

    def mouseReleaseEvent(self, event):
        self._drag = None

    def _move(self, x):
        value = round(max(0, min(1, (x-10)/max(1, self.width()-20))) * self.duration)
        if self._drag == "start": self.start = min(value, self.end)
        else: self.end = max(value, self.start)
        self.rangeChanged.emit(self.start, self.end)
        self.update()


class CutSignals(QObject):
    output = Signal(str, str)
    finished = Signal(int)


class CutTab(QWidget):
    def __init__(self, cfg: dict, parent=None):
        super().__init__(parent)
        self.cfg = cfg
        self.runner = None
        self._manifest_path = None
        self._loaded_media = ""
        self._current_frame_image = None
        self._signals = CutSignals()
        self._signals.output.connect(self._on_output)
        self._signals.finished.connect(self._finished)
        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setFrameShape(QFrame.NoFrame)
        self.content_widget = QWidget()
        self.scroll_area.setWidget(self.content_widget)
        outer_layout = QVBoxLayout(self)
        outer_layout.setContentsMargins(0, 0, 0, 0)
        outer_layout.addWidget(self.scroll_area)
        self._build()

    def _build(self):
        layout = QVBoxLayout(self.content_widget)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)
        layout.addWidget(make_label("VIDEO CUTTER", ACCENT, bold=True, size=12))

        files_frame = QFrame()
        files_frame.setStyleSheet(f"background:{BG3}; border:1px solid {BORDER}; border-radius:4px;")
        ff = QVBoxLayout(files_frame)
        ff.setContentsMargins(12, 10, 12, 10)
        ff.setSpacing(6)
        ff.addWidget(make_label("FILES", ACCENT, bold=True))
        self.input_edit = make_entry("path/to/input.mp4")
        self.output_edit = make_entry("path/to/output.mp4")
        ff.addLayout(make_browse_row("Input", self.input_edit, cfg=self.cfg))
        self.combine_list = QListWidget()
        self.combine_list.setSelectionMode(QListWidget.ExtendedSelection)
        self.combine_list.setStyleSheet(f"background:{BG3}; color:{FG}; border:1px solid {BORDER};")
        self.combine_list.hide()
        ff.addWidget(self.combine_list)
        buttons = QHBoxLayout()
        self.add_btn = make_button("ADD VIDEOS", ACCENT, "#000000")
        self.remove_btn = make_button("REMOVE SELECTED", ACCENT, "#000000")
        self.add_btn.clicked.connect(self._add_videos)
        self.remove_btn.clicked.connect(self._remove_videos)
        self.add_btn.hide()
        self.remove_btn.hide()
        buttons.addWidget(self.add_btn)
        buttons.addWidget(self.remove_btn)
        buttons.addStretch()
        ff.addLayout(buttons)
        ff.addLayout(make_browse_row("Output", self.output_edit, save=True, cfg=self.cfg))
        self.input_edit.textChanged.connect(self._suggest_output)
        layout.addWidget(files_frame)

        preview = QFrame()
        preview.setStyleSheet(f"background:{BG3}; border:1px solid {BORDER}; border-radius:4px;")
        pv = QVBoxLayout(preview)
        pv.setContentsMargins(10, 10, 10, 10)
        pv.setSpacing(8)
        self.video_widget = QLabel("Loading preview…")
        self.video_widget.setAlignment(Qt.AlignCenter)
        self.video_widget.setFixedHeight(360)
        self.video_widget.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.video_widget.setStyleSheet("background:#000000; color:#8993a0; border:0;")
        pv.addWidget(self.video_widget)
        controls = QHBoxLayout()
        self.play_btn = make_button("PLAY", ACCENT, "#000000")
        self.play_btn.clicked.connect(self._toggle_playback)
        self.position_slider = QSlider(Qt.Horizontal)
        self.position_slider.setRange(0, 0)
        self.position_slider.sliderMoved.connect(self._seek)
        self.position_label = make_label("FRAME 00:00:00.000 / 00:00:00.000")
        controls.addWidget(self.play_btn)
        controls.addWidget(self.position_slider, 1)
        controls.addWidget(self.position_label)
        pv.addLayout(controls)
        frame_controls = QHBoxLayout()
        self.previous_frame_btn = make_button("◀| PREV FRAME", ACCENT, "#000000")
        self.next_frame_btn = make_button("NEXT FRAME |▶", ACCENT, "#000000")
        self.previous_frame_btn.clicked.connect(lambda: self._step_frame(-1))
        self.next_frame_btn.clicked.connect(lambda: self._step_frame(1))
        frame_controls.addWidget(self.previous_frame_btn)
        frame_controls.addWidget(self.next_frame_btn)
        frame_controls.addSpacing(16)
        frame_controls.addWidget(make_label("PLAYBACK SPEED"))
        self.speed_combo = QComboBox()
        self.speed_combo.addItems(["0.25×", "0.5×", "0.75×", "1×", "1.25×", "1.5×", "2×", "4×"])
        self.speed_combo.setCurrentText("1×")
        self.speed_combo.setStyleSheet(f"QComboBox {{ background:{BG3}; color:{FG}; border:1px solid {BORDER}; padding:5px; }} QComboBox QAbstractItemView {{ background:{BG3}; color:{FG}; }}")
        self.speed_combo.currentTextChanged.connect(self._set_playback_speed)
        frame_controls.addWidget(self.speed_combo)
        frame_controls.addStretch()
        pv.addLayout(frame_controls)
        seek_controls = QHBoxLayout()
        self.skip_back_10_btn = make_button("−10 SEC", ACCENT, "#000000")
        self.skip_back_5_btn = make_button("−5 SEC", ACCENT, "#000000")
        self.skip_forward_5_btn = make_button("+5 SEC", ACCENT, "#000000")
        self.skip_forward_10_btn = make_button("+10 SEC", ACCENT, "#000000")
        self.skip_back_10_btn.setToolTip("Seek backward 10 seconds")
        self.skip_back_5_btn.setToolTip("Seek backward 5 seconds")
        self.skip_forward_5_btn.setToolTip("Seek forward 5 seconds")
        self.skip_forward_10_btn.setToolTip("Seek forward 10 seconds")
        self.skip_back_10_btn.clicked.connect(lambda: self._skip_seconds(-10))
        self.skip_back_5_btn.clicked.connect(lambda: self._skip_seconds(-5))
        self.skip_forward_5_btn.clicked.connect(lambda: self._skip_seconds(5))
        self.skip_forward_10_btn.clicked.connect(lambda: self._skip_seconds(10))
        for button in (
            self.skip_back_10_btn,
            self.skip_back_5_btn,
            self.skip_forward_5_btn,
            self.skip_forward_10_btn,
        ):
            seek_controls.addWidget(button)
        seek_controls.addStretch()
        pv.addLayout(seek_controls)
        self.preview_status = make_label("Select a video to preview")
        pv.addWidget(self.preview_status)
        layout.addWidget(preview)
        self.audio = QAudioOutput()
        self.audio.setVolume(0.0)
        self.player = QMediaPlayer(self)
        self.player.setAudioOutput(self.audio)
        self.video_sink = QVideoSink(self)
        self.player.setVideoOutput(self.video_sink)
        self.video_sink.videoFrameChanged.connect(self._show_video_frame)
        self.player.durationChanged.connect(self._duration_changed)
        self.player.positionChanged.connect(self._position_changed)
        self.player.errorOccurred.connect(self._preview_error)
        self.player.mediaStatusChanged.connect(self._media_status_changed)
        self.player.playbackStateChanged.connect(self._playback_state_changed)
        self.player.metaDataChanged.connect(self._metadata_changed)
        self._frame_rate = 30.0
        self._hold_paused_after_step = False
        self._frame_step_generation = 0
        self.input_edit.textChanged.connect(self._load_preview)

        time_frame = QFrame()
        time_frame.setStyleSheet(f"background:{BG3}; border:1px solid {BORDER}; border-radius:4px;")
        tf = QVBoxLayout(time_frame)
        tf.setContentsMargins(12, 10, 12, 10)
        tf.setSpacing(6)
        tf.addWidget(make_label("TIME RANGE", ACCENT, bold=True))
        self.start_edit = make_entry("HH:MM:SS.mmm", width=160)
        self.end_edit = make_entry("HH:MM:SS.mmm", width=160)
        self.range_slider = RangeSlider()
        self.range_slider.rangeChanged.connect(self._range_changed)
        tf.addWidget(self.range_slider)
        self.set_start_btn = make_button("SET START", ACCENT, "#000000")
        self.set_start_btn.setToolTip("Use the video's current playback position as the start time")
        self.set_start_btn.clicked.connect(self._set_start_from_playhead)
        self.set_end_btn = make_button("SET END", ACCENT, "#000000")
        self.set_end_btn.setToolTip("Use the video's current playback position as the end time")
        self.set_end_btn.clicked.connect(self._set_end_from_playhead)
        for label, widget, button in [
            ("Start (HH:MM:SS or sec)", self.start_edit, self.set_start_btn),
            ("End   (HH:MM:SS or sec)", self.end_edit, self.set_end_btn),
        ]:
            row = QHBoxLayout()
            lbl = make_label(label)
            lbl.setFixedWidth(180)
            row.addWidget(lbl)
            row.addWidget(widget)
            row.addWidget(button)
            row.addStretch()
            tf.addLayout(row)
        self.start_edit.editingFinished.connect(self._time_fields_changed)
        self.end_edit.editingFinished.connect(self._time_fields_changed)
        layout.addWidget(time_frame)

        self.reenc_check = QCheckBox("Re-encode (slower but frame-accurate; needed for some formats)")
        self.combine_check = QCheckBox("Combine multiple videos in listed order (matching streams/codecs required)")
        style = f"QCheckBox {{ color:{FG}; font-family:Consolas; font-size:9pt; background:transparent; }} QCheckBox::indicator {{ width:14px; height:14px; background:{BG3}; border:1px solid {BORDER}; }} QCheckBox::indicator:checked {{ background:{ACCENT}; }}"
        self.reenc_check.setStyleSheet(style)
        self.combine_check.setStyleSheet(style)
        self.combine_check.toggled.connect(self._set_combine_mode)
        layout.addWidget(self.combine_check)
        layout.addWidget(self.reenc_check)
        self.cut_btn = make_button("✂  CUT VIDEO", ACCENT, "#000000")
        self.cut_btn.clicked.connect(self._cut)
        layout.addWidget(self.cut_btn)
        layout.addWidget(make_label("OUTPUT", ACCENT, bold=True))
        self.log = LogWidget(font_size=_FS_MD)
        self.log.setFixedHeight(150)
        layout.addWidget(self.log)

    def _suggest_output(self, *_):
        if self.combine_check.isChecked():
            if not self.combine_list.count():
                return
            source = self.combine_list.item(0).text()
            suffix = "_combined"
        else:
            source = self.input_edit.text().strip()
            suffix = "_cut"
        if source:
            stem, extension = os.path.splitext(source)
            self.output_edit.setText(f"{stem}{suffix}{extension or '.mp4'}")

    def _load_preview(self, path):
        path = path.strip()
        if path and os.path.isfile(path) and path != self._loaded_media:
            self._loaded_media = path
            self.player.setSource(QUrl.fromLocalFile(os.path.abspath(path)))

    def _duration_changed(self, duration):
        self.preview_status.setText("Preview ready" if duration else "Unable to read video duration")
        self.position_slider.setRange(0, duration)
        self.range_slider.set_duration(duration)

    def _media_status_changed(self, status):
        if status == QMediaPlayer.LoadedMedia:
            self._metadata_changed()
            # Start playback so Qt requests decoded frames from the backend.
            self.player.play()
            self.play_btn.setText("PAUSE")

    def _show_video_frame(self, frame):
        image = frame.toImage()
        if image.isNull():
            return
        self._current_frame_image = image
        self._render_preview_frame()
        self.preview_status.setText("Preview ready")

    def _render_preview_frame(self):
        if self._current_frame_image is None or self.video_widget.size().isEmpty():
            return
        image_size = self._current_frame_image.size()
        if image_size.height() <= 0:
            return
        target_height = max(1, round(self.video_widget.width() * image_size.height() / image_size.width()))
        if abs(self.video_widget.height() - target_height) > 1:
            self.video_widget.setFixedHeight(target_height)
        pixmap = QPixmap.fromImage(self._current_frame_image).scaled(
            self.video_widget.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation)
        self.video_widget.setPixmap(pixmap)
        self.video_widget.setText("")

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._render_preview_frame()

    def _preview_error(self, error, message):
        self.preview_status.setText(f"Preview error: {message}")

    def _position_changed(self, position):
        self.position_slider.setValue(position)
        self.position_label.setText(
            f"FRAME {self._format_time(position)} / {self._format_time(self.player.duration())}")

    def _seek(self, position):
        self.player.setPosition(position)

    def _skip_seconds(self, seconds):
        duration = self.player.duration()
        if duration <= 0:
            return
        position = self.player.position() + seconds * 1000
        self.player.setPosition(max(0, min(position, duration)))

    def _metadata_changed(self):
        try:
            fps = self.player.metaData().value(QMediaMetaData.Key.VideoFrameRate)
            if fps and float(fps) > 0:
                self._frame_rate = float(fps)
        except (AttributeError, TypeError, ValueError):
            pass

    def _step_frame(self, direction):
        if self.player.duration() <= 0:
            return
        self._hold_paused_after_step = True
        self._frame_step_generation += 1
        generation = self._frame_step_generation
        if self.player.playbackState() == QMediaPlayer.PlayingState:
            self.player.pause()
            self.audio.setVolume(0.0)
        self.play_btn.setText("PLAY")
        frame_ms = max(1, round(1000 / self._frame_rate))
        position = self.player.position() + direction * frame_ms
        self.player.setPosition(max(0, min(position, self.player.duration())))
        # Some backends briefly resume while completing a seek. Keep the
        # frame-step action paused until that transition has settled.
        QTimer.singleShot(500, lambda: self._finish_frame_step(generation))

    def _finish_frame_step(self, generation):
        if generation != self._frame_step_generation:
            return
        self._hold_paused_after_step = False
        if self.player.playbackState() == QMediaPlayer.PlayingState:
            self.player.pause()
            self.audio.setVolume(0.0)

    def _set_playback_speed(self, text):
        try:
            self.player.setPlaybackRate(float(text.rstrip("×")))
        except ValueError:
            self.player.setPlaybackRate(1.0)

    def _toggle_playback(self):
        self._hold_paused_after_step = False
        if self.player.playbackState() == QMediaPlayer.PlayingState:
            self.player.pause()
            self.audio.setVolume(0.0)
            self.play_btn.setText("PLAY")
        else:
            self.audio.setVolume(1.0)
            self.player.play()
            self.play_btn.setText("PAUSE")

    def _playback_state_changed(self, state):
        if self._hold_paused_after_step and state == QMediaPlayer.PlayingState:
            self.player.pause()
            self.audio.setVolume(0.0)
            return
        self.play_btn.setText("PAUSE" if state == QMediaPlayer.PlayingState else "PLAY")

    @staticmethod
    def _format_time(milliseconds):
        total_ms = max(0, milliseconds)
        seconds, millis = divmod(total_ms, 1000)
        return f"{seconds // 3600:02d}:{(seconds % 3600) // 60:02d}:{seconds % 60:02d}.{millis:03d}"

    @staticmethod
    def _parse_time(value):
        try:
            parts = [float(part) for part in value.strip().split(":")]
            return max(0, int(sum(part * (60 ** index) for index, part in enumerate(reversed(parts))) * 1000))
        except ValueError:
            return 0

    def _range_changed(self, start, end):
        self.start_edit.setText(self._format_time(start))
        self.end_edit.setText(self._format_time(end))

    def _time_fields_changed(self):
        self.range_slider.set_range(self._parse_time(self.start_edit.text()),
                                    self._parse_time(self.end_edit.text()))

    def _set_start_from_playhead(self):
        self.start_edit.setText(self._format_time(self.player.position()))
        self._time_fields_changed()

    def _set_end_from_playhead(self):
        self.end_edit.setText(self._format_time(self.player.position()))
        self._time_fields_changed()

    def _set_combine_mode(self, enabled):
        self.combine_list.setVisible(enabled)
        self.add_btn.setVisible(enabled)
        self.remove_btn.setVisible(enabled)
        self.start_edit.setEnabled(not enabled)
        self.end_edit.setEnabled(not enabled)
        self.set_start_btn.setEnabled(not enabled)
        self.set_end_btn.setEnabled(not enabled)
        self.reenc_check.setEnabled(not enabled)
        self.range_slider.setEnabled(not enabled)
        self.position_slider.setEnabled(not enabled)
        self.play_btn.setEnabled(not enabled)
        self.previous_frame_btn.setEnabled(not enabled)
        self.next_frame_btn.setEnabled(not enabled)
        for button in (
            self.skip_back_10_btn,
            self.skip_back_5_btn,
            self.skip_forward_5_btn,
            self.skip_forward_10_btn,
        ):
            button.setEnabled(not enabled)
        self.speed_combo.setEnabled(not enabled)
        self.cut_btn.setText("COMBINE VIDEOS" if enabled else "✂  CUT VIDEO")
        self._suggest_output()

    def _add_videos(self):
        start_directory = browse_start_directory(self.cfg)
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Select videos in combine order", start_directory,
            "Video files (*.mp4 *.mkv *.mov *.avi *.webm);;All files (*)")
        if paths:
            remember_browse_directory(self.cfg, paths[0])
        existing = {self.combine_list.item(i).text() for i in range(self.combine_list.count())}
        for path in paths:
            if path not in existing:
                self.combine_list.addItem(path)
                existing.add(path)
        self._suggest_output()

    def _remove_videos(self):
        for item in self.combine_list.selectedItems():
            self.combine_list.takeItem(self.combine_list.row(item))
        self._suggest_output()

    def _cut(self):
        if self.combine_check.isChecked():
            self._combine()
            return
        inp = self.input_edit.text().strip()
        out = self.output_edit.text().strip()
        start = self.start_edit.text().strip()
        end = self.end_edit.text().strip()
        ffmpeg = self.cfg.get("ffmpeg", "ffmpeg")
        if not inp or not out:
            QMessageBox.critical(self, "Error", "Input and output files are required.")
            return
        cmd = ([ffmpeg, "-y", "-i", inp, "-ss", start, "-to", end, out]
               if self.reenc_check.isChecked() else
               [ffmpeg, "-y", "-ss", start, "-to", end, "-i", inp, "-c", "copy", out])
        self._run(cmd)

    def _combine(self):
        files = [self.combine_list.item(i).text() for i in range(self.combine_list.count())]
        out = self.output_edit.text().strip()
        if len(files) < 2 or not out:
            QMessageBox.critical(self, "Missing videos", "Add at least two videos and choose an output file.")
            return
        missing = [path for path in files if not os.path.isfile(path)]
        if missing:
            QMessageBox.critical(self, "Video not found", "These files do not exist:\n" + "\n".join(missing))
            return
        if os.path.abspath(out) in {os.path.abspath(path) for path in files}:
            QMessageBox.critical(self, "Invalid output", "Output must differ from every input video.")
            return
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", suffix=".txt",
                                         delete=False, newline="\n") as manifest:
            self._manifest_path = manifest.name
            for path in files:
                safe = os.path.abspath(path).replace("\\", "/").replace("'", "'\\''")
                manifest.write(f"file '{safe}'\n")
        cmd = [self.cfg.get("ffmpeg", "ffmpeg"), "-y", "-f", "concat", "-safe", "0",
               "-i", self._manifest_path, "-c", "copy", out]
        self._run(cmd)

    def _run(self, cmd):
        self.log.clear()
        self.log.write("$ " + shlex.join(cmd) + "\n\n", "accent")
        self.cut_btn.setEnabled(False)
        self.runner = FFmpegRunner(
            on_output=lambda line: self._signals.output.emit(line, "info"),
            on_finished=lambda rc: self._signals.finished.emit(rc),
        )
        self.runner.run(cmd)

    @Slot(str, str)
    def _on_output(self, line, level):
        self.log.write(line, level)

    @Slot(int)
    def _finished(self, rc):
        self.cut_btn.setEnabled(True)
        self.log.write(f"\nDone (exit code {rc})\n", "success" if rc == 0 else "error")
        if self._manifest_path:
            try:
                os.remove(self._manifest_path)
            except OSError:
                pass
            self._manifest_path = None
