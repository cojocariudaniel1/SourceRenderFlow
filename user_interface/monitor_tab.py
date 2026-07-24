"""
user_interface/monitor_tab.py
Resource monitor — shows CPU, RAM, GPU usage for the app and FFmpeg over time.
Uses psutil for CPU/RAM and optionally GPUtil for GPU.
"""

import time
import threading
import psutil
import os
from collections import deque

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QFrame,
    QLabel, QGridLayout, QSizePolicy
)
from PySide6.QtCore import Qt, QTimer, Signal, QObject
from PySide6.QtGui import QPainter, QColor, QPen, QFont

from constants import BG, BG2, BG3, ACCENT, ACCENT2, FG, FG2, GREEN, RED, BORDER, PROGRESS

try:
    import GPUtil
    GPU_AVAILABLE = True
except ImportError:
    GPU_AVAILABLE = False

HISTORY_SECONDS = 120   # how many seconds of history to show in graph
SAMPLE_INTERVAL = 1.0   # seconds between samples


# ── Mini graph widget ─────────────────────────────────────────────────────────

class MiniGraph(QWidget):
    """Draws a simple line graph from a deque of float values (0-100)."""

    def __init__(self, color: str, label: str, parent=None):
        super().__init__(parent)
        self._color   = QColor(color)
        self._label   = label
        self._data    = deque(maxlen=HISTORY_SECONDS)
        self.setMinimumHeight(80)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setStyleSheet(f"background: #0a0a0a; border: 1px solid {BORDER}; border-radius: 4px;")

    def push(self, value: float):
        self._data.append(max(0.0, min(100.0, value)))
        self.update()

    def paintEvent(self, event):
        if not self._data:
            return

        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)

        w = self.width()
        h = self.height()
        pad = 4

        # Background grid lines at 25%, 50%, 75%
        grid_pen = QPen(QColor("#1e1e1e"))
        grid_pen.setWidth(1)
        painter.setPen(grid_pen)
        for pct in [25, 50, 75]:
            y = pad + (h - 2 * pad) * (1 - pct / 100)
            painter.drawLine(pad, int(y), w - pad, int(y))

        # Data line
        data = list(self._data)
        if len(data) < 2:
            return

        line_pen = QPen(self._color)
        line_pen.setWidth(2)
        painter.setPen(line_pen)

        step = (w - 2 * pad) / max(len(data) - 1, 1)
        points = []
        for i, val in enumerate(data):
            x = pad + i * step
            y = pad + (h - 2 * pad) * (1 - val / 100)
            points.append((x, y))

        for i in range(len(points) - 1):
            x1, y1 = points[i]
            x2, y2 = points[i + 1]
            painter.drawLine(int(x1), int(y1), int(x2), int(y2))

        # Current value text
        last = data[-1]
        painter.setPen(QPen(self._color))
        painter.setFont(QFont("Consolas", 9, QFont.Weight.Bold))
        painter.drawText(pad + 4, pad + 14, f"{self._label}: {last:.1f}%")

        painter.end()


# ── Stat card ─────────────────────────────────────────────────────────────────

def make_stat_card(title: str) -> tuple[QFrame, QLabel, QLabel]:
    """Returns (frame, value_label, subtitle_label)."""
    frame = QFrame()
    frame.setStyleSheet(f"background: {BG3}; border: 1px solid {BORDER}; border-radius: 4px;")
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(12, 8, 12, 8)
    layout.setSpacing(2)

    title_lbl = QLabel(title)
    title_lbl.setStyleSheet(f"color: {FG2}; font-family: Consolas; font-size: 9pt; background: transparent; border: none;")

    value_lbl = QLabel("—")
    value_lbl.setStyleSheet(f"color: {ACCENT}; font-family: Consolas; font-size: 16pt; font-weight: bold; background: transparent; border: none;")

    sub_lbl = QLabel("")
    sub_lbl.setStyleSheet(f"color: {FG2}; font-family: Consolas; font-size: 8pt; background: transparent; border: none;")

    layout.addWidget(title_lbl)
    layout.addWidget(value_lbl)
    layout.addWidget(sub_lbl)
    return frame, value_lbl, sub_lbl


# ── Monitor tab ───────────────────────────────────────────────────────────────

class MonitorTab(QWidget):
    def __init__(self, cfg: dict, parent=None):
        super().__init__(parent)
        self.cfg       = cfg
        self._running  = False
        self._timer    = None
        self._proc     = psutil.Process(os.getpid())  # this app's process
        self._ffmpeg_proc = None
        self._build()
        self._start_monitoring()

    def _build(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)

        from widgets.styled import make_label
        layout.addWidget(make_label("RESOURCE MONITOR", ACCENT, bold=True, size=12))

        # ── Stat cards row ────────────────────────────────────
        cards_layout = QHBoxLayout()
        cards_layout.setSpacing(8)

        self._card_cpu,  self._cpu_val,    self._cpu_sub    = make_stat_card("APP CPU")
        self._card_ram,  self._ram_val,    self._ram_sub    = make_stat_card("APP RAM")
        self._card_fcpu, self._fcpu_val,   self._fcpu_sub   = make_stat_card("FFMPEG CPU")
        self._card_fram, self._fram_val,   self._fram_sub   = make_stat_card("FFMPEG RAM")
        self._card_scpu, self._syscpu_val, self._syscpu_sub = make_stat_card("SYSTEM CPU")
        self._card_sram, self._sysram_val, self._sysram_sub = make_stat_card("SYSTEM RAM")

        self._gpu_val  = None
        self._gpu_sub  = None
        self._card_gpu = None

        for card in [self._card_cpu, self._card_ram, self._card_fcpu,
                     self._card_fram, self._card_scpu, self._card_sram]:
            cards_layout.addWidget(card)

        if GPU_AVAILABLE:
            self._card_gpu, self._gpu_val, self._gpu_sub = make_stat_card("GPU")
            cards_layout.addWidget(self._card_gpu)

        layout.addLayout(cards_layout)

        # ── Graphs ────────────────────────────────────────────
        graphs_layout = QGridLayout()
        graphs_layout.setSpacing(8)

        self._graph_cpu    = MiniGraph(ACCENT,   "App CPU")
        self._graph_ram    = MiniGraph(ACCENT2,  "App RAM")
        self._graph_fcpu   = MiniGraph(PROGRESS, "FFmpeg CPU")
        self._graph_syscpu = MiniGraph(GREEN,    "System CPU")

        graphs_layout.addWidget(self._make_graph_section("APP CPU %",    self._graph_cpu),    0, 0)
        graphs_layout.addWidget(self._make_graph_section("APP RAM %",    self._graph_ram),    0, 1)
        graphs_layout.addWidget(self._make_graph_section("FFMPEG CPU %", self._graph_fcpu),   1, 0)
        graphs_layout.addWidget(self._make_graph_section("SYSTEM CPU %", self._graph_syscpu), 1, 1)

        layout.addLayout(graphs_layout)

        # ── Status bar ────────────────────────────────────────
        self._status_lbl = QLabel("Monitoring active")
        self._status_lbl.setStyleSheet(f"color: {FG2}; font-family: Consolas; font-size: 9pt; background: transparent;")
        layout.addWidget(self._status_lbl)

        if not GPU_AVAILABLE:
            note = QLabel("GPU monitoring unavailable — run: pip install gputil")
            note.setStyleSheet(f"color: {FG2}; font-family: Consolas; font-size: 8pt; background: transparent;")
            layout.addWidget(note)

        layout.addStretch()

    def _make_graph_section(self, title: str, graph: MiniGraph) -> QFrame:
        frame = QFrame()
        frame.setStyleSheet(f"background: {BG3}; border: 1px solid {BORDER}; border-radius: 4px;")
        fl = QVBoxLayout(frame)
        fl.setContentsMargins(8, 6, 8, 6)
        fl.setSpacing(4)
        t = QLabel(title)
        t.setStyleSheet(f"color: {FG2}; font-family: Consolas; font-size: 9pt; background: transparent; border: none;")
        fl.addWidget(t)
        fl.addWidget(graph)
        return frame

    # ── Monitoring ────────────────────────────────────────────

    def _start_monitoring(self):
        self._timer = QTimer(self)
        self._timer.setInterval(int(SAMPLE_INTERVAL * 1000))
        self._timer.timeout.connect(self._sample)
        self._timer.start()

    def _find_ffmpeg_process(self):
        """Find a running ffmpeg process if any."""
        for proc in psutil.process_iter(['name', 'pid']):
            try:
                if 'ffmpeg' in proc.info['name'].lower():
                    return psutil.Process(proc.info['pid'])
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        return None

    def _sample(self):
        try:
            # App process
            app_cpu = self._proc.cpu_percent(interval=None)
            app_mem = self._proc.memory_info()
            app_ram_mb  = app_mem.rss / 1024 / 1024
            total_ram   = psutil.virtual_memory().total / 1024 / 1024
            app_ram_pct = (app_ram_mb / total_ram) * 100

            self._cpu_val.setText(f"{app_cpu:.1f}%")
            self._cpu_sub.setText("")
            self._ram_val.setText(f"{app_ram_mb:.0f} MB")
            self._ram_sub.setText(f"{app_ram_pct:.1f}% of total")

            self._graph_cpu.push(app_cpu)
            self._graph_ram.push(app_ram_pct)

            # Color RAM value red if over 1GB
            ram_color = RED if app_ram_mb > 1024 else ACCENT
            self._ram_val.setStyleSheet(
                f"color: {ram_color}; font-family: Consolas; font-size: 16pt; font-weight: bold; background: transparent; border: none;")

            # System CPU + RAM
            sys_cpu = psutil.cpu_percent(interval=None)
            sys_mem = psutil.virtual_memory()
            sys_ram_used = sys_mem.used / 1024 / 1024 / 1024
            sys_ram_total = sys_mem.total / 1024 / 1024 / 1024

            self._syscpu_val.setText(f"{sys_cpu:.1f}%")
            self._sysram_val.setText(f"{sys_ram_used:.1f} GB")
            self._sysram_sub.setText(f"{sys_mem.percent:.1f}% of {sys_ram_total:.1f} GB")
            self._graph_syscpu.push(sys_cpu)

            # FFmpeg process
            ffmpeg = self._find_ffmpeg_process()
            if ffmpeg:
                try:
                    f_cpu = ffmpeg.cpu_percent(interval=None)
                    f_mem = ffmpeg.memory_info().rss / 1024 / 1024
                    self._fcpu_val.setText(f"{f_cpu:.1f}%")
                    self._fcpu_sub.setText(f"PID {ffmpeg.pid}")
                    self._fram_val.setText(f"{f_mem:.0f} MB")
                    self._fram_sub.setText("")
                    self._graph_fcpu.push(f_cpu)
                    f_color = RED if f_mem > 2048 else ACCENT
                    self._fram_val.setStyleSheet(
                        f"color: {f_color}; font-family: Consolas; font-size: 16pt; font-weight: bold; background: transparent; border: none;")
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    self._fcpu_val.setText("—")
                    self._fram_val.setText("—")
                    self._graph_fcpu.push(0)
            else:
                self._fcpu_val.setText("not running")
                self._fcpu_sub.setText("")
                self._fram_val.setText("—")
                self._graph_fcpu.push(0)

            # GPU (optional)
            if GPU_AVAILABLE and self._gpu_val:
                try:
                    gpus = GPUtil.getGPUs()
                    if gpus:
                        g = gpus[0]
                        self._gpu_val.setText(f"{g.load * 100:.1f}%")
                        self._gpu_sub.setText(f"{g.memoryUsed:.0f}/{g.memoryTotal:.0f} MB")
                except Exception:
                    self._gpu_val.setText("—")

            ts = time.strftime("%H:%M:%S")
            self._status_lbl.setText(f"Last sample: {ts}  |  App RAM: {app_ram_mb:.0f} MB  |  System RAM: {sys_mem.percent:.1f}%")

        except Exception as e:
            self._status_lbl.setText(f"Monitor error: {e}")

    def closeEvent(self, event):
        if self._timer:
            self._timer.stop()
        super().closeEvent(event)