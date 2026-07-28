"""Direct GPU capture workflow for Momentum Mod."""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys

from PySide6.QtCore import QProcess, QTimer, Qt
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)
from PySide6.QtCore import QUrl

import config
from constants import ACCENT, ACCENT2, BG2, BG3, BORDER, FG, FG2, GREEN, RED
from widgets import make_button, make_entry, make_label


PROJECT_ROOT = Path(__file__).resolve().parent.parent
PROBE_TOOL = PROJECT_ROOT / "tools" / "capture_probe.py"
BUILD_SCRIPT = PROJECT_ROOT / "native" / "capture_probe" / "build.ps1"
DLL_PATH = (
    PROJECT_ROOT
    / "native"
    / "capture_probe"
    / "build"
    / "x64"
    / "SourceRenderFlowCapture.dll"
)


class GpuCaptureTab(QWidget):
    """Build, attach, and record through the native D3D11 capture pipeline."""

    def __init__(self, cfg: dict, parent=None):
        super().__init__(parent)
        self.cfg = cfg
        self.pid: int | None = None
        self.injected = False
        self.output_path = ""
        self.capture_active = False
        self._action_name = ""
        self._action_buffer = ""
        self._action_silent = False
        self._action = QProcess(self)
        self._action.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self._action.readyReadStandardOutput.connect(self._read_action_output)
        self._action.finished.connect(self._action_finished)
        self._status_process = QProcess(self)
        self._status_process.setProcessChannelMode(
            QProcess.ProcessChannelMode.MergedChannels
        )
        self._status_process.finished.connect(self._status_finished)
        self._status_timer = QTimer(self)
        self._status_timer.setInterval(1500)
        self._status_timer.timeout.connect(self._poll_status)
        self._discovery_timer = QTimer(self)
        self._discovery_timer.setInterval(2000)
        self._discovery_timer.timeout.connect(self._auto_discover)
        self._build()
        QTimer.singleShot(250, self.discover)
        self._discovery_timer.start()

    def _build(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        outer.addWidget(scroll)

        page = QWidget()
        page.setObjectName("gpuPage")
        scroll.setWidget(page)
        root = QVBoxLayout(page)
        root.setContentsMargins(28, 24, 28, 28)
        root.setSpacing(18)

        hero = QHBoxLayout()
        titles = QVBoxLayout()
        title = QLabel("Direct GPU Capture")
        title.setObjectName("pageTitle")
        subtitle = QLabel(
            "Render deterministic replays directly from D3D11"
        )
        subtitle.setObjectName("pageSubtitle")
        subtitle.setWordWrap(True)
        titles.addWidget(title)
        titles.addWidget(subtitle)
        hero.addLayout(titles, 1)
        self.state_badge = QLabel("CHECKING")
        self.state_badge.setObjectName("statusBadge")
        self.state_badge.setAlignment(Qt.AlignCenter)
        self.state_badge.setMinimumWidth(128)
        hero.addWidget(self.state_badge, 0, Qt.AlignTop)
        root.addLayout(hero)

        root.addWidget(self._workflow_card())

        columns = QHBoxLayout()
        columns.setSpacing(16)
        columns.addWidget(self._connection_card(), 1)
        columns.addWidget(self._capture_card(), 1)
        root.addLayout(columns)

        metrics = QGridLayout()
        metrics.setSpacing(12)
        self.metric_pid = self._metric(metrics, 0, "MOMENTUM PID", "—")
        self.metric_samples = self._metric(metrics, 1, "SOURCE SAMPLES", "0")
        self.metric_frames = self._metric(metrics, 2, "OUTPUT FRAMES", "0")
        self.metric_video = self._metric(metrics, 3, "VIDEO", "Not recorded")
        root.addLayout(metrics)

        console_card, console_layout = self._card("ACTIVITY", "Build and capture output")
        self.console = QPlainTextEdit()
        self.console.setReadOnly(True)
        self.console.setMaximumBlockCount(1200)
        self.console.setMinimumHeight(210)
        self.console.setObjectName("console")
        console_layout.addWidget(self.console)
        root.addWidget(console_card)
        root.addStretch()

    def _card(self, title: str, subtitle: str = "") -> tuple[QFrame, QVBoxLayout]:
        card = QFrame()
        card.setObjectName("card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(18, 16, 18, 18)
        layout.setSpacing(10)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        label = QLabel(title)
        label.setObjectName("cardTitle")
        layout.addWidget(label)
        if subtitle:
            sub = QLabel(subtitle)
            sub.setObjectName("cardSubtitle")
            sub.setWordWrap(True)
            layout.addWidget(sub)
        return card, layout

    def _workflow_card(self) -> QFrame:
        card, layout = self._card(
            "QUICK WORKFLOW",
            "Momentum must be launched with -insecure. Build before opening "
            "Momentum whenever the native source changes.",
        )
        steps = QHBoxLayout()
        steps.setSpacing(8)
        for number, title, detail in (
            ("01", "Build", "Compile the x64 capture DLL"),
            ("02", "Inject", "Attach to the verified game"),
            ("03", "Record", "Run replay at host_framerate"),
        ):
            box = QFrame()
            box.setObjectName("stepBox")
            row = QHBoxLayout(box)
            badge = QLabel(number)
            badge.setObjectName("stepNumber")
            text = QVBoxLayout()
            heading = QLabel(title)
            heading.setObjectName("stepTitle")
            desc = QLabel(detail)
            desc.setObjectName("stepDetail")
            text.addWidget(heading)
            text.addWidget(desc)
            row.addWidget(badge)
            row.addLayout(text, 1)
            steps.addWidget(box, 1)
        layout.addLayout(steps)
        return card

    def _connection_card(self) -> QFrame:
        card, layout = self._card(
            "NATIVE CONNECTION",
            "Build, find Momentum, and inject without leaving the app.",
        )
        self.target_label = QLabel("Looking for Momentum…")
        self.target_label.setWordWrap(True)
        self.target_label.setObjectName("detailValue")
        layout.addWidget(self.target_label)

        self.target_path_label = QLabel("")
        self.target_path_label.setWordWrap(True)
        self.target_path_label.setObjectName("targetPath")
        layout.addWidget(self.target_path_label)

        self.dll_label = QLabel(self._display_path(DLL_PATH))
        self.dll_label.setWordWrap(True)
        self.dll_label.setObjectName("pathLabel")
        layout.addWidget(self.dll_label)

        row = QHBoxLayout()
        self.build_btn = self._action_button("BUILD DLL", ACCENT, "#10140a")
        self.refresh_btn = self._action_button("REFRESH", BG3, FG)
        self.inject_btn = self._action_button("INJECT", ACCENT2, "#071413")
        self.build_btn.clicked.connect(self.build_dll)
        self.refresh_btn.clicked.connect(self.discover)
        self.inject_btn.clicked.connect(self.inject)
        row.addWidget(self.build_btn)
        row.addWidget(self.refresh_btn)
        row.addWidget(self.inject_btn)
        layout.addLayout(row)

        self.connection_hint = QLabel(
            "Launch option: -insecure  •  Engine command: "
            "fps_max 0; host_framerate 3600"
        )
        self.connection_hint.setWordWrap(True)
        self.connection_hint.setObjectName("hint")
        layout.addWidget(self.connection_hint)
        return card

    def _capture_card(self) -> QFrame:
        card, layout = self._card(
            "RECORDING",
            "Samples remain on the GPU; only completed output frames reach FFmpeg.",
        )

        self.profile = QComboBox()
        self.profile.addItems(
            [
                "Cinematic · 3600 → 60 · 180°",
                "Smooth · 1800 → 60 · 180°",
                "Preview · 480 → 60 · 180°",
                "Custom",
            ]
        )
        self.profile.currentIndexChanged.connect(self._profile_changed)
        layout.addWidget(self.profile)

        self.encoder = QComboBox()
        self.encoder.addItem(
            "Editing Master · DNxHR HQ · 4:2:2 · MOV", "dnxhr"
        )
        self.encoder.addItem(
            "YouTube Upload · H.264 · Maximum Quality · MP4", "youtube"
        )
        selected_encoder = self.cfg.get("gpu_encoder", "dnxhr")
        selected_index = self.encoder.findData(selected_encoder)
        self.encoder.setCurrentIndex(max(0, selected_index))
        layout.addWidget(self.encoder)
        self.encoder_hint = QLabel()
        self.encoder_hint.setObjectName("hint")
        self.encoder_hint.setWordWrap(True)
        layout.addWidget(self.encoder_hint)
        self.encoder.currentIndexChanged.connect(self._update_encoder_hint)
        self._update_encoder_hint()

        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(8)
        self.source_fps = make_entry(width=100)
        self.output_fps = make_entry(width=100)
        self.exposure = make_entry(width=100)
        self.source_fps.setText(str(self.cfg.get("gpu_source_fps", 3600)))
        self.output_fps.setText(str(self.cfg.get("gpu_output_fps", 60)))
        self.exposure.setText(str(self.cfg.get("gpu_exposure", 0.5)))
        for row, (text, field) in enumerate(
            (
                ("Source FPS", self.source_fps),
                ("Output FPS", self.output_fps),
                ("Exposure", self.exposure),
            )
        ):
            field_label = make_label(text)
            field_label.setObjectName("captureFieldLabel")
            field_label.setStyleSheet(
                f"color:{FG2}; background:transparent; "
                'font-family:"Segoe UI"; font-size:9.5pt; font-weight:500;'
            )
            grid.addWidget(field_label, row, 0)
            grid.addWidget(field, row, 1)
            field.setObjectName("captureField")
            field.setStyleSheet(
                f"""
                QLineEdit {{
                    background:{BG3}; color:{FG};
                    border:1px solid {BORDER}; border-radius:7px;
                    padding:7px 10px; font-family:"Segoe UI";
                    font-size:10pt;
                }}
                QLineEdit:focus {{ border:1px solid {ACCENT}; }}
                """
            )
        layout.addLayout(grid)

        self.cadence_label = QLabel()
        self.cadence_label.setObjectName("hint")
        layout.addWidget(self.cadence_label)
        for field in (self.source_fps, self.output_fps, self.exposure):
            field.textChanged.connect(self._update_cadence)
        self._update_cadence()

        buttons = QHBoxLayout()
        self.start_btn = self._action_button("START CAPTURE", GREEN, "#07140b")
        self.stop_btn = self._action_button("STOP & FINALIZE", RED, "#ffffff")
        self.open_btn = self._action_button("OPEN VIDEO", BG3, FG)
        self.stop_btn.setEnabled(False)
        self.open_btn.setEnabled(False)
        self.start_btn.clicked.connect(self.start_capture)
        self.stop_btn.clicked.connect(self.stop_capture)
        self.open_btn.clicked.connect(self.open_video)
        buttons.addWidget(self.start_btn)
        buttons.addWidget(self.stop_btn)
        buttons.addWidget(self.open_btn)
        layout.addLayout(buttons)

        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setTextVisible(False)
        self.progress.hide()
        layout.addWidget(self.progress)
        return card

    def _metric(self, layout: QGridLayout, column: int, title: str, value: str) -> QLabel:
        card = QFrame()
        card.setObjectName("metricCard")
        box = QVBoxLayout(card)
        heading = QLabel(title)
        heading.setObjectName("metricTitle")
        result = QLabel(value)
        result.setObjectName("metricValue")
        result.setWordWrap(True)
        box.addWidget(heading)
        box.addWidget(result)
        layout.addWidget(card, 0, column)
        return result

    def _profile_changed(self, index: int):
        profiles = ((3600, 60, 0.5), (1800, 60, 0.5), (480, 60, 0.5))
        if index < len(profiles):
            source, output, exposure = profiles[index]
            self.source_fps.setText(str(source))
            self.output_fps.setText(str(output))
            self.exposure.setText(str(exposure))

    def _update_encoder_hint(self):
        descriptions = {
            "dnxhr": (
                "SourceDemoRender-style 4:2:2 editing master. Fast GPU YUV "
                "readback and excellent quality."
            ),
            "youtube": (
                "Highly compatible H.264 MP4 at CRF 10. Ready for YouTube or "
                "adding audio without another video encode."
            ),
        }
        profile = str(self.encoder.currentData())
        self.encoder_hint.setText(
            descriptions.get(profile, "")
            + " Resolution follows Momentum; use 2560×1440 for native 1440p."
        )

    def _update_cadence(self):
        try:
            source = int(self.source_fps.text())
            output = int(self.output_fps.text())
            exposure = float(self.exposure.text())
            samples = source // output
            active = max(1, round(samples * exposure))
            valid = source > 0 and output > 0 and source % output == 0
            self.cadence_label.setText(
                f"{samples} samples/output frame · {active} accumulated · "
                f"{'valid cadence' if valid else 'source must divide evenly'} "
                "· engine-synced"
            )
            self.connection_hint.setText(
                "Launch option: -insecure  •  Engine command: "
                f"fps_max 0; host_framerate {source}"
            )
        except (TypeError, ValueError, ZeroDivisionError):
            self.cadence_label.setText("Enter valid recording rates.")
            self.connection_hint.setText(
                "Launch option: -insecure  •  Enter a valid Source FPS."
            )

    def _set_state(self, text: str, color: str = FG2):
        self.state_badge.setText(text.upper())
        self.state_badge.setStyleSheet(
            f"color:{color}; border:1px solid {color}66; "
            f"background:{color}14; border-radius:10px; padding:7px 12px;"
        )

    def _log(self, text: str):
        cleaned = text.rstrip()
        if cleaned:
            self.console.appendPlainText(cleaned)

    def _run_action(
        self,
        name: str,
        program: str,
        arguments: list[str],
        *,
        silent: bool = False,
    ):
        if self._action.state() != QProcess.ProcessState.NotRunning:
            if not silent:
                QMessageBox.information(
                    self, "Please wait", "Another GPU action is running."
                )
            return
        self._action_name = name
        self._action_buffer = ""
        self._action_silent = silent
        if not silent:
            self._log(f"\n› {name}")
            self.progress.show()
            self._set_controls_busy(True)
        self._action.start(program, arguments)

    def _probe_args(self, command: str, *extra: str) -> list[str]:
        args = [str(PROBE_TOOL), command]
        if self.pid is not None and command != "discover":
            args += ["--pid", str(self.pid)]
        args += list(extra)
        return args

    def discover(self):
        self._run_action("Discover Momentum", sys.executable, self._probe_args("discover", "--json"))

    def _auto_discover(self):
        if (
            self.pid is None
            and not self.capture_active
            and self._action.state() == QProcess.ProcessState.NotRunning
        ):
            self._run_action(
                "Discover Momentum",
                sys.executable,
                self._probe_args("discover", "--json"),
                silent=True,
            )

    def build_dll(self):
        if self.injected:
            answer = QMessageBox.question(
                self,
                "Momentum is running",
                "The loaded DLL may lock the build output. Close Momentum before "
                "building.\n\nBuild anyway?",
            )
            if answer != QMessageBox.Yes:
                return
        self._run_action(
            "Build native capture DLL",
            "powershell.exe",
            [
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(BUILD_SCRIPT),
            ],
        )

    def inject(self):
        if self.pid is None:
            QMessageBox.warning(self, "Momentum not found", "Launch Momentum with -insecure first.")
            return
        self._run_action("Inject capture DLL", sys.executable, self._probe_args("inject", "--json"))

    def start_capture(self):
        try:
            source = int(self.source_fps.text())
            output = int(self.output_fps.text())
            exposure = float(self.exposure.text())
            if source <= 0 or output <= 0 or source % output:
                raise ValueError("Source FPS must be an exact multiple of output FPS.")
            if not 0 < exposure <= 1:
                raise ValueError("Exposure must be greater than 0 and at most 1.")
        except ValueError as error:
            QMessageBox.warning(self, "Invalid capture settings", str(error))
            return
        if self.pid is None or not self.injected:
            QMessageBox.warning(self, "Not connected", "Discover and inject Momentum first.")
            return
        self.cfg.update(
            gpu_source_fps=source,
            gpu_output_fps=output,
            gpu_exposure=exposure,
            gpu_encoder=str(self.encoder.currentData()),
        )
        config.save(self.cfg)
        self._run_action(
            "Start GPU capture",
            sys.executable,
            self._probe_args(
                "capture-start",
                "--source-fps",
                str(source),
                "--output-fps",
                str(output),
                "--exposure",
                str(exposure),
                "--ffmpeg",
                str(self.cfg.get("ffmpeg", "ffmpeg")),
                "--output-dir",
                str(self.cfg.get("output_folder", "")),
                "--encoder",
                str(self.encoder.currentData()),
                "--json",
            ),
        )

    def stop_capture(self):
        self._run_action(
            "Stop and finalize GPU capture",
            sys.executable,
            self._probe_args("capture-stop", "--timeout", "30", "--json"),
        )

    def _read_action_output(self):
        data = bytes(self._action.readAllStandardOutput()).decode("utf-8", "replace")
        self._action_buffer += data
        if not self._action_silent:
            self._log(data)

    def _action_finished(self, exit_code: int, _status):
        trailing = bytes(self._action.readAllStandardOutput()).decode("utf-8", "replace")
        self._action_buffer += trailing
        if not self._action_silent:
            self._log(trailing)
        # The current action's JSON is the final JSON object printed by the command.
        payload = self._last_json(self._action_buffer)
        name = self._action_name
        self.progress.hide()
        if exit_code != 0:
            if name == "Inject capture DLL":
                self.pid = None
                self.injected = False
                self.metric_pid.setText("—")
                QTimer.singleShot(250, self._auto_discover)
            self._set_state("Action failed", RED)
            self._set_controls_busy(False)
            return
        if name == "Discover Momentum":
            candidates = payload if isinstance(payload, list) else []
            eligible = [item for item in candidates if item.get("eligible")]
            if len(eligible) == 1:
                discovered_pid = int(eligible[0]["pid"])
                if discovered_pid != self.pid:
                    self.injected = False
                self.pid = discovered_pid
                self.metric_pid.setText(str(self.pid))
                self.target_label.setText(
                    f"Momentum PID {self.pid}"
                )
                self.target_path_label.setText(
                    self._display_path(eligible[0].get("exe", ""))
                )
                self._set_state(
                    "Connected" if self.injected else "Ready to inject",
                    GREEN if self.injected else ACCENT,
                )
            else:
                self.pid = None
                self.injected = False
                self.metric_pid.setText("—")
                self.target_label.setText("No eligible Momentum process. Launch with -insecure.")
                self.target_path_label.clear()
                self._set_state("Offline", FG2)
        elif name == "Build native capture DLL":
            self._set_state("DLL built", GREEN)
            self.dll_label.setText(
                f"{self._display_path(DLL_PATH)}\nBuild completed successfully."
            )
            QTimer.singleShot(250, self._auto_discover)
        elif name == "Inject capture DLL":
            self.injected = True
            self._set_state("Connected", GREEN)
        elif name == "Start GPU capture":
            event = payload.get("event", {}) if isinstance(payload, dict) else {}
            capture_clock = str(event.get("capture_clock", "present"))
            self.capture_active = True
            self.start_btn.setEnabled(False)
            self.stop_btn.setEnabled(True)
            self._set_state(
                "Recording · engine sync"
                if capture_clock == "engine_render_end"
                else "Recording · Present fallback",
                RED,
            )
            self._status_timer.start()
        elif name == "Stop and finalize GPU capture":
            event = payload.get("event", {}) if isinstance(payload, dict) else {}
            self.capture_active = False
            self._status_timer.stop()
            self.start_btn.setEnabled(True)
            self.stop_btn.setEnabled(False)
            self.metric_samples.setText(f"{event.get('source_samples', 0):,}")
            self.metric_frames.setText(f"{event.get('output_frames', 0):,}")
            self.output_path = str(event.get("video_path", ""))
            self.metric_video.setText(
                Path(self.output_path).name if self.output_path else "Not created"
            )
            self.open_btn.setEnabled(bool(self.output_path and Path(self.output_path).is_file()))
            failed = event.get("failed", True)
            self._set_state("Capture failed" if failed else "Video ready", RED if failed else GREEN)
        self._set_controls_busy(False)

    def _last_json(self, text: str):
        try:
            return json.loads(text.strip())
        except json.JSONDecodeError:
            pass
        decoder = json.JSONDecoder()
        candidates = []
        for index, char in enumerate(text):
            if char not in "[{":
                continue
            try:
                value, _ = decoder.raw_decode(text[index:])
            except json.JSONDecodeError:
                continue
            if isinstance(value, (dict, list)):
                candidates.append(value)
        return candidates[0] if candidates else None

    def _set_controls_busy(self, busy: bool):
        self.build_btn.setEnabled(not busy and not self.capture_active)
        self.refresh_btn.setEnabled(not busy and not self.capture_active)
        self.inject_btn.setEnabled(
            not busy
            and not self.capture_active
            and self.pid is not None
            and not self.injected
        )
        self.start_btn.setEnabled(
            not busy
            and not self.capture_active
            and self.pid is not None
            and self.injected
        )
        self.stop_btn.setEnabled(not busy and self.capture_active)

    def _poll_status(self):
        if (
            self.pid is None
            or self._status_process.state() != QProcess.ProcessState.NotRunning
        ):
            return
        self._status_process.start(
            sys.executable, self._probe_args("status", "--json")
        )

    def _status_finished(self, exit_code: int, _status):
        if exit_code != 0:
            return
        raw = bytes(self._status_process.readAllStandardOutput()).decode("utf-8", "replace")
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            return
        latest = payload.get("latest_event") or {}
        if latest.get("event") == "stats":
            self.metric_samples.setText(
                f"{int(latest.get('capture_source_samples', 0)):,}"
            )
            self.metric_frames.setText(
                f"{int(latest.get('capture_output_frames', 0)):,}"
            )

    def open_video(self):
        if self.output_path and Path(self.output_path).is_file():
            QDesktopServices.openUrl(QUrl.fromLocalFile(self.output_path))

    @staticmethod
    def _display_path(path: str | Path) -> str:
        # QLabel does not naturally wrap backslash-delimited Windows paths.
        return str(path).replace("\\", "\\\u200b")

    @staticmethod
    def _action_button(text: str, background: str, foreground: str) -> QPushButton:
        button = QPushButton(text)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setMinimumHeight(40)
        button.setStyleSheet(
            f"""
            QPushButton {{
                background: {background};
                color: {foreground};
                border: none;
                border-radius: 7px;
                padding: 8px 12px;
                font-family: "Segoe UI";
                font-size: 10pt;
                font-weight: 650;
            }}
            QPushButton:hover {{ background: {background}dd; }}
            QPushButton:disabled {{
                background: #282725;
                color: #656565;
            }}
            """
        )
        return button

    def has_running_process(self) -> bool:
        return (
            self.capture_active
            or self._action.state() != QProcess.ProcessState.NotRunning
        )

    def shutdown(self):
        self._status_timer.stop()
        for process in (self._action, self._status_process):
            if process.state() != QProcess.ProcessState.NotRunning:
                process.kill()
