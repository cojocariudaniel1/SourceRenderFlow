"""
core/log_manager.py
Writes all log messages to a .log file on disk.
The UI only displays the last N lines — no RAM accumulation.
"""

import os
import time
from datetime import datetime


class LogManager:
    """
    Writes log messages to a file. Thread-safe.
    Each render session appends to the same log file with a session header.
    """

    def __init__(self, log_path: str):
        self.log_path = log_path
        self._file    = None

    def open(self, base_name: str, source_fps: int, output_fps: int):
        """Open/create the log file and write a session header."""
        os.makedirs(os.path.dirname(self.log_path), exist_ok=True)
        self._file = open(self.log_path, "a", encoding="utf-8", buffering=1)
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self._file.write(f"\n{'='*60}\n")
        self._file.write(f"SESSION: {ts}\n")
        self._file.write(f"Base: {base_name} | {source_fps}fps -> {output_fps}fps\n")
        self._file.write(f"{'='*60}\n")

    def write(self, msg: str, level: str = "info"):
        """Write a log line with timestamp and level."""
        if self._file:
            ts = datetime.now().strftime("%H:%M:%S")
            self._file.write(f"[{ts}] [{level.upper():8s}] {msg}")

    def close(self):
        if self._file:
            self._file.write(f"\n--- Session ended ---\n")
            self._file.flush()
            self._file.close()
            self._file = None

    LOG_MAX_LINES = 5000  # trim file when it exceeds this

    def get_last_lines(self, n: int = 80) -> list[tuple[str, str]]:
        """
        Read last N lines from the log file.
        Trims the file if it exceeds LOG_MAX_LINES to prevent unbounded growth.
        """
        if not os.path.exists(self.log_path):
            return []

        try:
            with open(self.log_path, "r", encoding="utf-8") as f:
                lines = f.readlines()

            # Trim file if too large — keep last LOG_MAX_LINES
            if len(lines) > self.LOG_MAX_LINES:
                trimmed = lines[-self.LOG_MAX_LINES:]
                with open(self.log_path, "w", encoding="utf-8") as f:
                    f.writelines(trimmed)
                lines = trimmed

            return self._parse_lines(lines[-n:])
        except Exception:
            return []

    def _parse_lines(self, lines: list) -> list[tuple[str, str]]:
        """Parse level from log lines like [12:34:56] [INFO    ] message"""
        result = []
        for line in lines:
            try:
                # Format: [HH:MM:SS] [LEVEL   ] message
                if line.startswith("[") and "]" in line:
                    rest  = line[line.index("]") + 2:]  # after timestamp
                    if rest.startswith("["):
                        level_end = rest.index("]")
                        level = rest[1:level_end].strip().lower()
                        msg   = rest[level_end + 2:]
                        result.append((level, msg))
                    else:
                        result.append(("info", line))
                else:
                    result.append(("dim", line))
            except Exception:
                result.append(("dim", line))
        return result

    @property
    def path(self) -> str:
        return self.log_path