"""
core/renderer.py
Pure rendering logic — no UI imports.
Runs in a worker thread; communicates via callbacks.
"""

import os
import gc
import json
import time
import subprocess
import threading
from dataclasses import dataclass
from datetime import datetime
from .log_manager import LogManager


@dataclass(frozen=True)
class TGAHeader:
    """Fields needed to safely stream an uncompressed 24-bit TGA."""

    id_length: int
    width: int
    height: int
    pixel_depth: int
    image_type: int
    top_down: bool

    @property
    def pixel_offset(self) -> int:
        return 18 + self.id_length

    @property
    def pixel_bytes(self) -> int:
        return self.width * self.height * (self.pixel_depth // 8)

    @property
    def file_bytes(self) -> int:
        return self.pixel_offset + self.pixel_bytes


def get_tga_frames(folder: str, base_name: str) -> list[tuple[int, str]]:
    """Return matching ``(frame_number, path)`` pairs in numeric order.

    ``os.scandir`` avoids glob expansion and each filename is parsed only once.
    This matters when a temporary backlog contains thousands of large frames.
    """
    prefix = base_name.lower()
    frames: list[tuple[int, str]] = []

    try:
        with os.scandir(folder) as entries:
            for entry in entries:
                name = entry.name
                lower_name = name.lower()
                if not lower_name.startswith(prefix) or not lower_name.endswith(".tga"):
                    continue

                digits = name[len(base_name):-4]
                if not digits.isdigit():
                    continue

                frames.append((int(digits), entry.path))
    except FileNotFoundError:
        return []

    frames.sort(key=lambda item: item[0])
    return frames


def get_tga_files(folder: str, base_name: str) -> list[str]:
    """Compatibility wrapper returning only paths in numeric frame order."""
    return [path for _, path in get_tga_frames(folder, base_name)]


def delete_tga_files(folder: str, base_name: str) -> int:
    """Delete all matching TGA files. Returns count deleted."""
    files = get_tga_files(folder, base_name)
    deleted = 0
    for f in files:
        try:
            os.remove(f)
            deleted += 1
        except Exception:
            pass
    return deleted


def extract_frame_number(filepath: str) -> int:
    """Extract the trailing number from a TGA filename.
    Operates on basename only to avoid matching digits in folder paths."""
    name = os.path.basename(filepath)
    if not name.lower().endswith(".tga"):
        return -1

    stem = name[:-4]
    index = len(stem)
    while index > 0 and stem[index - 1].isdigit():
        index -= 1
    return int(stem[index:]) if index < len(stem) else -1


def read_tga_header(filepath: str) -> TGAHeader:
    """Read and validate the fixed 18-byte TGA header."""
    with open(filepath, "rb") as file:
        raw = file.read(18)

    if len(raw) != 18:
        raise EOFError("TGA header is not complete")
    if raw[1] != 0:
        raise ValueError("color-mapped TGA files are not supported")

    header = TGAHeader(
        id_length=raw[0],
        image_type=raw[2],
        width=int.from_bytes(raw[12:14], "little"),
        height=int.from_bytes(raw[14:16], "little"),
        pixel_depth=raw[16],
        top_down=bool(raw[17] & 0x20),
    )
    if header.image_type != 2:
        raise ValueError(
            f"unsupported TGA image type {header.image_type}; expected uncompressed true-color"
        )
    if header.pixel_depth != 24:
        raise ValueError(
            f"unsupported TGA pixel depth {header.pixel_depth}; expected 24-bit"
        )
    if header.width <= 0 or header.height <= 0:
        raise ValueError("invalid TGA dimensions")
    return header


def is_tga_file_ready(path: str, expected_size: int) -> bool:
    """Return immediately once a file has reached its complete expected size."""
    try:
        return os.path.getsize(path) >= expected_size
    except OSError:
        return False


def wait_until_file_ready(
    path: str,
    expected_size: int,
    timeout: float = 10.0,
    poll_interval: float = 0.005,
) -> bool:
    """
    Wait only while a file is shorter than its known complete TGA size.

    Completed backlog files return on the first size check instead of paying a
    mandatory stability delay for every frame.
    """
    deadline = time.monotonic() + max(0.0, timeout)
    while True:
        if is_tga_file_ready(path, expected_size):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(poll_interval)


def read_tga_pixels(
    filepath: str,
    width: int,
    height: int,
    id_length: int | None = None,
    flip_vertical: bool = True,
) -> bytes:
    """
    Read raw pixel data from a TGA file using seek — avoids loading
    the full file into memory (saves ~11MB allocation per frame).
    Returns BGR24 bytes ready for FFmpeg rawvideo pipe.
    """
    with open(filepath, "rb") as f:
        # Read only the header bytes we need
        header = f.read(18)
        id_len     = header[0] if id_length is None else id_length
        image_desc = header[17]

        # Seek directly to pixel data — skip the header
        f.seek(18 + id_len)
        expected = width * height * 3
        pixels   = f.read(expected)

    # Preserve the legacy helper's top-down output by default. The optimized
    # renderer disables this copy and lets FFmpeg flip only retained frames.
    if flip_vertical and not (image_desc & 0x20):
        row_size = width * 3
        rows = [pixels[i * row_size:(i + 1) * row_size] for i in range(height)]
        rows.reverse()
        pixels = b"".join(rows)

    return pixels


def read_tga_pixels_into(
    filepath: str,
    pixel_offset: int,
    destination: bytearray,
) -> int:
    """Read pixel bytes into a reusable frame buffer and return bytes read."""
    view = memoryview(destination)
    total = 0
    with open(filepath, "rb", buffering=0) as file:
        file.seek(pixel_offset)
        while total < len(view):
            count = file.readinto(view[total:])
            if not count:
                break
            total += count
    return total


def write_all(stream, data: bytearray | bytes | memoryview) -> None:
    """Write a complete frame to an unbuffered subprocess pipe."""
    view = memoryview(data)
    written = 0
    while written < len(view):
        count = stream.write(view[written:])
        if not count:
            raise BrokenPipeError("FFmpeg pipe closed during frame write")
        written += count


def source_frame_contributes(
    source_index: int,
    frames_per_output: int,
    blend_frames: int,
) -> bool:
    """Return whether a source frame affects a retained ``tmix`` output.

    The legacy graph keeps tmix outputs at source indexes ``0, F, 2F, ...``.
    For a blend window ``B <= F``, each retained output depends only on its
    endpoint and the preceding ``B - 1`` frames. Other frames can be reclaimed
    without reading their pixel payload.
    """
    if blend_frames >= frames_per_output:
        return True
    remainder = source_index % frames_per_output
    return remainder == 0 or remainder > frames_per_output - blend_frames


def build_ffmpeg_command(
    ffmpeg: str,
    width: int,
    height: int,
    source_fps: int,
    output_fps: int,
    blend_frames: int,
    frames_per_output: int,
    output_file: str,
    flip_vertical: bool = False,
) -> list[str]:
    weights = " ".join(["1"] * blend_frames)
    filters = [
        f"tmix=frames={blend_frames}:weights='{weights}'",
        f"framestep={frames_per_output}",
    ]
    if flip_vertical:
        # Spatial flipping commutes with temporal averaging, so doing this
        # after framestep flips only output frames instead of every source TGA.
        filters.append("vflip")
    vf = ",".join(filters)
    return [
        ffmpeg, "-y",
        "-f", "rawvideo",
        "-vcodec", "rawvideo",
        "-pix_fmt", "bgr24",
        "-s", f"{width}x{height}",
        "-framerate", str(source_fps),
        "-i", "pipe:0",
        "-vf", vf,
        "-r", str(output_fps),
        "-an",
        "-c:v", "dnxhd",
        "-profile:v", "dnxhr_hq",
        "-pix_fmt", "yuv422p",
        "-color_primaries", "bt709",
        "-color_trc", "bt709",
        "-colorspace", "bt709",
        "-color_range", "mpeg",
        output_file,
    ]


class RenderMetrics:
    """Persist comparable renderer throughput and backlog measurements."""

    SAMPLE_INTERVAL = 1.0

    def __init__(self, path: str, metadata: dict):
        self.path = path
        self.started_at = datetime.now().astimezone().isoformat()
        self.started = time.perf_counter()
        self.metadata = metadata
        self.samples: list[dict] = []
        self.summary = None
        self.stage_seconds = {
            "scan": 0.0,
            "read": 0.0,
            "pipe": 0.0,
            "delete": 0.0,
        }
        self.total_input_bytes = 0
        self.total_frames_fed = 0
        self.total_frames_skipped = 0
        self.ready_deferred = 0
        self.peak_backlog = 0
        self._first_frame_time = None
        self._last_frame_time = None
        self._last_sample_time = self.started
        self._last_total_frames = 0
        self._last_total_bytes = 0
        self._last_stage_seconds = self.stage_seconds.copy()
        self._save()

    def add_stage(self, name: str, seconds: float) -> None:
        self.stage_seconds[name] += seconds

    def record_source_frame(self, input_bytes: int, fed_to_ffmpeg: bool) -> None:
        now = time.perf_counter()
        if self._first_frame_time is None:
            self._first_frame_time = now
        self._last_frame_time = now
        self.total_input_bytes += input_bytes
        if fed_to_ffmpeg:
            self.total_frames_fed += 1
        else:
            self.total_frames_skipped += 1

    def add_input_bytes(self, count: int) -> None:
        """Backward-compatible shorthand for a frame fed to FFmpeg."""
        self.record_source_frame(count, fed_to_ffmpeg=True)

    def defer_incomplete_file(self) -> None:
        self.ready_deferred += 1

    def sample(
        self,
        total_frames: int,
        total_deleted: int,
        backlog: int,
        force: bool = False,
    ) -> None:
        now = time.perf_counter()
        interval = now - self._last_sample_time
        self.peak_backlog = max(self.peak_backlog, backlog)
        if not force and interval < self.SAMPLE_INTERVAL:
            return
        if interval <= 0:
            return

        interval_frames = total_frames - self._last_total_frames
        interval_bytes = self.total_input_bytes - self._last_total_bytes
        stage_delta = {
            name: self.stage_seconds[name] - self._last_stage_seconds[name]
            for name in self.stage_seconds
        }
        elapsed = now - self.started
        self.samples.append(
            {
                "recorded_at": datetime.now().astimezone().isoformat(),
                "elapsed_seconds": elapsed,
                "interval_seconds": interval,
                "frames_processed_in_interval": interval_frames,
                "processing_fps": interval_frames / interval,
                "average_processing_fps": total_frames / elapsed,
                "input_bytes_per_second": interval_bytes / interval,
                "total_frames_processed": total_frames,
                "total_frames_fed_to_ffmpeg": self.total_frames_fed,
                "total_frames_skipped_by_exposure": self.total_frames_skipped,
                "total_frames_deleted": total_deleted,
                "backlog_tgas": backlog,
                "peak_backlog_tgas": self.peak_backlog,
                "ready_deferred_total": self.ready_deferred,
                "stage_milliseconds": {
                    name: seconds * 1000.0 for name, seconds in stage_delta.items()
                },
            }
        )

        self._last_sample_time = now
        self._last_total_frames = total_frames
        self._last_total_bytes = self.total_input_bytes
        self._last_stage_seconds = self.stage_seconds.copy()
        self._save()

    def finish(
        self,
        status: str,
        total_frames: int,
        total_deleted: int,
        ffmpeg_return_code: int | None,
    ) -> None:
        elapsed = max(time.perf_counter() - self.started, 0.000001)
        if (
            self._first_frame_time is not None
            and self._last_frame_time is not None
            and self._last_frame_time > self._first_frame_time
            and total_frames > 1
        ):
            active_seconds = self._last_frame_time - self._first_frame_time
            active_fps = (total_frames - 1) / active_seconds
        else:
            active_seconds = 0.0
            active_fps = 0.0
        self.summary = {
            "ended_at": datetime.now().astimezone().isoformat(),
            "status": status,
            "elapsed_seconds": elapsed,
            "total_frames_processed": total_frames,
            "total_frames_fed_to_ffmpeg": self.total_frames_fed,
            "total_frames_skipped_by_exposure": self.total_frames_skipped,
            "total_frames_deleted": total_deleted,
            "wall_clock_average_processing_fps": total_frames / elapsed,
            "active_processing_seconds": active_seconds,
            "active_processing_fps": active_fps,
            "total_input_bytes": self.total_input_bytes,
            "average_input_bytes_per_second": self.total_input_bytes / elapsed,
            "peak_backlog_tgas": self.peak_backlog,
            "ready_deferred_total": self.ready_deferred,
            "stage_seconds": self.stage_seconds.copy(),
            "ffmpeg_return_code": ffmpeg_return_code,
        }
        self._save()

    def _save(self) -> None:
        payload = {
            "schema_version": 1,
            "started_at": self.started_at,
            **self.metadata,
            "samples": self.samples,
            "summary": self.summary,
        }
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        temporary = self.path + ".tmp"
        with open(temporary, "w", encoding="utf-8") as file:
            json.dump(payload, file, indent=2)
        os.replace(temporary, self.path)

# ── Renderer ──────────────────────────────────────────────────────────────────

class Renderer:
    """
    Watches a folder for TGA frames, pipes them to FFmpeg, deletes as it goes.

    Callbacks (all called from worker thread — bridge via Qt signals in UI):
        on_log(msg: str, level: str)
        on_status(msg: str, level: str)
        on_progress(msg: str)
        on_finished()
    """

    def __init__(self, params: dict, on_log, on_status, on_finished, on_progress=None, on_log_manager_ready=None):
        self.params               = params
        self.on_log               = on_log
        self.on_status            = on_status
        self.on_finished          = on_finished
        self.on_progress          = on_progress or (lambda m: None)
        self.on_log_manager_ready = on_log_manager_ready or (lambda m: None)
        self._stop_event          = threading.Event()
        self._thread              = None
        self._log_manager         = None

    def start(self):
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self):
        self._stop_event.set()

    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _run(self):
        try:
            self._render()
        except Exception as e:
            self.on_log(f"Unexpected error: {e}\n", "error")
        finally:
            self.on_finished()

    def _render(self):
        p = self.params
        source_fps = int(p["source_fps"])
        output_fps = int(p["output_fps"])
        exposure = float(p["exposure"])
        folder = p["momentum_folder"]
        out_folder = p["output_folder"]
        base = p["base_name"]
        idle_timeout = int(p["idle_timeout"])
        ffmpeg = p["ffmpeg"]
        configured_width = int(p["width"])
        configured_height = int(p["height"])
        total_ticks = int(p.get("total_ticks", 0))

        if source_fps <= 0 or output_fps <= 0:
            raise ValueError("Source and output FPS must be greater than zero.")
        if source_fps < output_fps:
            raise ValueError("Source FPS must be at least the output FPS.")
        if not os.path.isdir(folder):
            raise ValueError(f"Momentum folder does not exist: {folder}")

        frames_per_output = source_fps // output_fps
        blend_frames = max(1, int(frames_per_output * exposure))
        exposure_pruning = (
            source_fps % output_fps == 0
            and blend_frames < frames_per_output
        )
        ffmpeg_input_fps = (
            output_fps * blend_frames if exposure_pruning else source_fps
        )
        ffmpeg_frame_step = (
            blend_frames if exposure_pruning else frames_per_output
        )
        output_file = os.path.join(out_folder, f"{base}_output.mov")
        log_path = os.path.join(out_folder, f"{base}_render.log")

        os.makedirs(out_folder, exist_ok=True)
        self._log_manager = LogManager(log_path)
        self._log_manager.open(base, source_fps, output_fps)
        self.on_log_manager_ready(self._log_manager)

        base_on_log = self.on_log
        base_on_progress = self.on_progress
        log_manager = self._log_manager

        def logged_on_log(msg, level):
            log_manager.write(msg, level)
            base_on_log(msg, level)

        def logged_on_progress(msg):
            log_manager.write(msg + "\n", "progress")
            base_on_progress(msg)

        self.on_log = logged_on_log
        self.on_progress = logged_on_progress

        ffmpeg_proc = None
        metrics = None
        metrics_path = ""
        total_processed = 0
        total_fed = 0
        total_deleted = 0
        finished_naturally = False
        run_status = "stopped"
        ffmpeg_return_code = None

        try:
            # Remove stale frames before establishing the first-frame header.
            existing = get_tga_files(folder, base)
            if existing:
                self.on_log(f"Deleting {len(existing)} old TGA files...\n", "dim")
                deleted = delete_tga_files(folder, base)
                self.on_log(f"Deleted {deleted} files.\n", "dim")

            self.on_log(f"\nWaiting for TGA frames in:\n  {folder}\n\n", "accent")
            self.on_log("Start your Momentum recording now.\n\n", "info")
            self.on_status("WAITING FOR FRAMES...", "accent")

            first_path = ""
            header = None
            while not self._stop_event.is_set():
                frames = get_tga_frames(folder, base)
                if not frames:
                    time.sleep(0.05)
                    continue

                first_path = frames[0][1]
                try:
                    candidate_header = read_tga_header(first_path)
                except (EOFError, FileNotFoundError, PermissionError, OSError):
                    time.sleep(0.005)
                    continue
                except ValueError as error:
                    self.on_log(f"ERROR: {error}\n", "error")
                    return

                if not is_tga_file_ready(first_path, candidate_header.file_bytes):
                    time.sleep(0.005)
                    continue

                header = candidate_header
                self.on_log(
                    f"First frame detected: {os.path.basename(first_path)}\n",
                    "success",
                )
                self.on_progress(
                    f"► First frame detected: {os.path.basename(first_path)}"
                )
                break

            if self._stop_event.is_set() or header is None:
                self.on_log("Stopped before recording started.\n", "error")
                return

            if (
                header.width != configured_width
                or header.height != configured_height
            ):
                self.on_log(
                    "ERROR: TGA resolution "
                    f"{header.width}x{header.height} does not match Settings "
                    f"{configured_width}x{configured_height}.\n",
                    "error",
                )
                return

            width = header.width
            height = header.height
            expected_size = header.pixel_bytes
            expected_total = header.file_bytes
            flip_vertical = not header.top_down
            orientation = "bottom-up" if flip_vertical else "top-down"
            self.on_log(
                f"TGA: {width}x{height}, 24-bit, {orientation}, "
                f"{expected_total} bytes expected.\n",
                "dim",
            )
            if flip_vertical:
                self.on_log(
                    "Vertical orientation will be corrected in FFmpeg after frame reduction.\n",
                    "dim",
                )

            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            metrics_path = os.path.join(
                out_folder, f"{base}_render_metrics_{timestamp}.json"
            )
            metrics = RenderMetrics(
                metrics_path,
                {
                    "renderer_architecture": "fast-stream-v1",
                    "base_name": base,
                    "source_fps": source_fps,
                    "output_fps": output_fps,
                    "exposure": exposure,
                    "blend_frames": blend_frames,
                    "frames_per_output": frames_per_output,
                    "exposure_pruning": exposure_pruning,
                    "ffmpeg_input_fps": ffmpeg_input_fps,
                    "ffmpeg_frame_step": ffmpeg_frame_step,
                    "width": width,
                    "height": height,
                    "frame_bytes": expected_size,
                    "momentum_folder": os.path.abspath(folder),
                    "output_file": os.path.abspath(output_file),
                },
            )

            command = build_ffmpeg_command(
                ffmpeg,
                width,
                height,
                ffmpeg_input_fps,
                output_fps,
                blend_frames,
                ffmpeg_frame_step,
                output_file,
                flip_vertical=flip_vertical,
            )
            if exposure_pruning:
                self.on_log(
                    "Exposure-aware ingestion enabled: only "
                    f"{blend_frames} of every {frames_per_output} source "
                    "frames require pixel reads.\n",
                    "success",
                )
            self.on_log(f"\nFFmpeg command:\n  {' '.join(command)}\n\n", "dim")
            self.on_log(f"Render metrics: {metrics_path}\n", "dim")
            self.on_status("ENCODING...", "success")

            ffmpeg_proc = subprocess.Popen(
                command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                bufsize=0,
            )

            def read_ffmpeg_output():
                for line in ffmpeg_proc.stdout:
                    decoded = line.decode("utf-8", errors="replace")
                    if decoded.startswith("frame="):
                        continue
                    self.on_log(decoded, "dim")

            threading.Thread(target=read_ffmpeg_output, daemon=True).start()

            frame_buffer = bytearray(expected_size)
            processed_up_to = -1
            last_new_frame = time.monotonic()
            render_started = time.monotonic()
            fps_history: list[tuple[float, int]] = []
            duplicate_streak = 0
            last_duplicate_signature = None
            duplicate_limit = 5
            ffmpeg_dead = False

            while not self._stop_event.is_set():
                scan_started = time.perf_counter()
                all_frames = get_tga_frames(folder, base)
                metrics.add_stage("scan", time.perf_counter() - scan_started)

                new_frames = [
                    item for item in all_frames if item[0] > processed_up_to
                ]
                duplicate_frames = [
                    item for item in all_frames if item[0] == processed_up_to
                ]
                metrics.sample(
                    total_processed,
                    total_deleted,
                    backlog=len(new_frames),
                )

                if duplicate_frames and not new_frames:
                    _, duplicate_path = duplicate_frames[-1]
                    try:
                        stat = os.stat(duplicate_path)
                        signature = (stat.st_mtime_ns, stat.st_size)
                    except OSError:
                        signature = None

                    if signature is not None and signature != last_duplicate_signature:
                        last_duplicate_signature = signature
                        duplicate_streak += 1
                        delete_started = time.perf_counter()
                        try:
                            os.remove(duplicate_path)
                            total_deleted += 1
                        except OSError:
                            pass
                        metrics.add_stage(
                            "delete", time.perf_counter() - delete_started
                        )

                    if duplicate_streak >= duplicate_limit:
                        self.on_log(
                            f"\nLast frame repeated {duplicate_streak}x — "
                            "Momentum recording finished.\n",
                            "accent",
                        )
                        finished_naturally = True
                        run_status = "completed"
                        break

                processed_any = False
                if new_frames:
                    duplicate_streak = 0
                    last_duplicate_signature = None

                    for index, (frame_number, frame_path) in enumerate(new_frames):
                        if self._stop_event.is_set() or ffmpeg_dead:
                            break

                        if not is_tga_file_ready(frame_path, expected_total):
                            metrics.defer_incomplete_file()
                            break

                        contributes = (
                            not exposure_pruning
                            or source_frame_contributes(
                                total_processed,
                                frames_per_output,
                                blend_frames,
                            )
                        )

                        if contributes:
                            read_started = time.perf_counter()
                            try:
                                bytes_read = read_tga_pixels_into(
                                    frame_path,
                                    header.pixel_offset,
                                    frame_buffer,
                                )
                            except (
                                FileNotFoundError,
                                PermissionError,
                                OSError,
                            ):
                                metrics.add_stage(
                                    "read", time.perf_counter() - read_started
                                )
                                metrics.defer_incomplete_file()
                                break
                            metrics.add_stage(
                                "read", time.perf_counter() - read_started
                            )

                            if bytes_read != expected_size:
                                metrics.defer_incomplete_file()
                                break

                            pipe_started = time.perf_counter()
                            try:
                                write_all(ffmpeg_proc.stdin, frame_buffer)
                            except (BrokenPipeError, OSError):
                                metrics.add_stage(
                                    "pipe", time.perf_counter() - pipe_started
                                )
                                self.on_log(
                                    "\nFFmpeg pipe closed unexpectedly.\n",
                                    "error",
                                )
                                ffmpeg_dead = True
                                run_status = "ffmpeg_error"
                                break
                            metrics.add_stage(
                                "pipe", time.perf_counter() - pipe_started
                            )
                            metrics.record_source_frame(
                                expected_size, fed_to_ffmpeg=True
                            )
                            total_fed += 1
                        else:
                            metrics.record_source_frame(
                                0, fed_to_ffmpeg=False
                            )

                        total_processed += 1
                        processed_up_to = frame_number
                        processed_any = True
                        last_new_frame = time.monotonic()

                        delete_started = time.perf_counter()
                        try:
                            os.remove(frame_path)
                            total_deleted += 1
                        except OSError:
                            pass
                        metrics.add_stage(
                            "delete", time.perf_counter() - delete_started
                        )

                        remaining_backlog = len(new_frames) - index - 1
                        metrics.sample(
                            total_processed,
                            total_deleted,
                            backlog=remaining_backlog,
                        )

                        if total_processed % 60 == 0:
                            now = time.monotonic()
                            fps_history.append((now, total_processed))
                            if len(fps_history) > 10:
                                fps_history.pop(0)

                            speed_text = ""
                            eta_text = ""
                            if len(fps_history) >= 2:
                                first_time, first_count = fps_history[0]
                                last_time, last_count = fps_history[-1]
                                history_elapsed = last_time - first_time
                                if history_elapsed > 0:
                                    rate = (
                                        last_count - first_count
                                    ) / history_elapsed
                                    speed_text = f" | Speed: {rate:.1f} f/s"

                                    if total_ticks > 0:
                                        ticks_sent = total_processed / (
                                            source_fps / 64
                                        )
                                        ticks_remaining = max(
                                            0, total_ticks - ticks_sent
                                        )
                                        percent = min(
                                            100.0,
                                            (ticks_sent / total_ticks) * 100,
                                        )
                                        if ticks_remaining < 60:
                                            eta = f"{ticks_remaining:.0f}s"
                                        elif ticks_remaining < 3600:
                                            eta = (
                                                f"{ticks_remaining / 60:.1f}min"
                                            )
                                        else:
                                            eta = (
                                                f"{ticks_remaining / 3600:.1f}h"
                                            )
                                        eta_text = (
                                            f" | ETA: {eta} ({percent:.1f}%)"
                                        )
                                    else:
                                        eta_text = (
                                            " | ETA: unknown (set Total Ticks)"
                                        )

                            elapsed = now - render_started
                            if elapsed < 60:
                                elapsed_text = f"{elapsed:.0f}s"
                            elif elapsed < 3600:
                                elapsed_text = f"{elapsed / 60:.1f}min"
                            else:
                                elapsed_text = f"{elapsed / 3600:.1f}h"

                            self.on_progress(
                                f"► Processed {total_processed} frames | "
                                f"Fed {total_fed} | "
                                f"Deleted {total_deleted} | "
                                f"Backlog: {remaining_backlog} | "
                                f"Elapsed: {elapsed_text}"
                                f"{speed_text}{eta_text} | "
                                f"Current: {os.path.basename(frame_path)}"
                            )

                if ffmpeg_dead:
                    break

                if not processed_any:
                    idle = time.monotonic() - last_new_frame
                    if idle > idle_timeout:
                        self.on_log(
                            f"\nNo new frames for {idle_timeout}s — "
                            "recording finished.\n",
                            "accent",
                        )
                        finished_naturally = True
                        run_status = "completed"
                        break
                    time.sleep(0.005 if new_frames else 0.01)

            if self._stop_event.is_set():
                run_status = "stopped"

        except Exception:
            if not self._stop_event.is_set():
                run_status = "error"
            raise
        finally:
            if ffmpeg_proc is not None:
                self.on_progress(
                    f"► Flushing FFmpeg — {total_fed} contributing frames sent..."
                )
                self.on_log(
                    f"\nFlushing FFmpeg ({total_processed} processed, "
                    f"{total_fed} sent)...\n",
                    "info",
                )
                try:
                    ffmpeg_proc.stdin.close()
                except (BrokenPipeError, OSError, AttributeError):
                    pass
                ffmpeg_return_code = ffmpeg_proc.wait()
                if ffmpeg_return_code != 0 and run_status == "completed":
                    run_status = "ffmpeg_error"

                cleanup_started = time.perf_counter()
                remaining = get_tga_files(folder, base)
                for path in remaining:
                    try:
                        os.remove(path)
                        total_deleted += 1
                    except OSError:
                        pass
                if metrics is not None:
                    metrics.add_stage(
                        "delete", time.perf_counter() - cleanup_started
                    )
                    metrics.sample(
                        total_processed,
                        total_deleted,
                        backlog=0,
                        force=True,
                    )
                    metrics.finish(
                        run_status,
                        total_processed,
                        total_deleted,
                        ffmpeg_return_code,
                    )

                self.on_log(
                    f"\nDeleted {total_deleted} TGA files total.\n",
                    "success",
                )
                if ffmpeg_return_code == 0 and os.path.exists(output_file):
                    self.on_log(f"Output saved to: {output_file}\n", "accent")
                else:
                    self.on_log(
                        f"FFmpeg failed with exit code {ffmpeg_return_code}.\n",
                        "error",
                    )
                if metrics_path:
                    self.on_log(
                        f"Render metrics saved to: {metrics_path}\n", "dim"
                    )
                self.on_log(f"Full log saved to: {log_path}\n", "dim")

                if (
                    finished_naturally
                    and p.get("kill_momentum_on_done", True)
                ):
                    self._kill_momentum()

                if ffmpeg_return_code == 0:
                    self.on_status("DONE", "success")
                else:
                    self.on_status("ERROR", "error")
            elif metrics is not None:
                metrics.sample(
                    total_processed,
                    total_deleted,
                    backlog=len(get_tga_frames(folder, base)),
                    force=True,
                )
                metrics.finish(
                    run_status,
                    total_processed,
                    total_deleted,
                    ffmpeg_return_code,
                )
                self.on_log(
                    f"Render metrics saved to: {metrics_path}\n", "dim"
                )
                self.on_status("ERROR", "error")

            self.on_log = base_on_log
            self.on_progress = base_on_progress
            if self._log_manager:
                self._log_manager.close()
            gc.collect()

    def _kill_momentum(self):
        """
        Find and terminate the Momentum Mod process after render completes.
        Momentum has no built-in stop — it loops the last frame forever,
        which would waste resources if left running overnight.
        Only called when the render finished naturally (idle timeout), never
        when the user manually stopped the render.
        """
        MOMENTUM_NAMES = {"momentum.exe", "momentum_mod.exe", "hl2.exe"}
        found = []

        try:
            import psutil
            for proc in psutil.process_iter(["name", "pid"]):
                try:
                    name = proc.info["name"].lower()
                    if name in MOMENTUM_NAMES:
                        found.append(proc)
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    pass
        except ImportError:
            self.on_log("psutil not available — cannot auto-kill Momentum.\n", "error")
            return

        if not found:
            self.on_log("Momentum process not found — may have already exited.\n", "dim")
            return

        for proc in found:
            try:
                name = proc.name()
                pid  = proc.pid
                proc.terminate()          # SIGTERM first — clean shutdown
                try:
                    proc.wait(timeout=5)  # give it 5 seconds to exit
                except psutil.TimeoutExpired:
                    proc.kill()           # SIGKILL if it didn't respond
                    self.on_log(f"Force-killed {name} (PID {pid}).\n", "error")
                else:
                    self.on_log(f"Momentum ({name}, PID {pid}) terminated cleanly.\n", "success")
            except (psutil.NoSuchProcess, psutil.AccessDenied) as e:
                self.on_log(f"Could not kill Momentum: {e}\n", "error")
