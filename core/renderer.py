"""
core/renderer.py
Pure rendering logic — no UI imports.
Runs in a worker thread; communicates via callbacks.
"""

import os
import re
import gc
import glob
import time
import subprocess
import threading
from .log_manager import LogManager


def get_tga_files(folder: str, base_name: str) -> list[str]:
    """Return sorted list of all TGA frames matching base_name + any number of digits.
    Matches on filename only (not full path) so map names with digits don't interfere."""
    pattern = os.path.join(folder, f"{base_name}*.tga")
    # Match against filename only, not full path -- anchored: ^<base><digits>.tga$
    tga_re = re.compile(rf'^{re.escape(base_name)}\d+\.tga$', re.IGNORECASE)
    files = [
        f for f in glob.glob(pattern)
        if tga_re.match(os.path.basename(f))
    ]
    # Frame numbers are numeric, not text: ``...2.tga`` must precede
    # ``...10.tga``.  Processing them in lexical order would otherwise make
    # the renderer mark lower-numbered frames as already processed.
    return sorted(files, key=extract_frame_number)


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
    m = re.search(r'(\d+)\.tga$', os.path.basename(filepath), re.IGNORECASE)
    return int(m.group(1)) if m else -1


def wait_until_file_ready(path: str, expected_size: int, timeout: float = 10.0) -> bool:
    """
    Wait until a TGA file is fully written by checking size is stable.
    Timeout is generous (10s default) to handle Momentum freezes/hitches.
    Returns True if ready, False if timed out.
    """
    end_time   = time.time() + timeout
    last_size  = -1
    stable_cnt = 0

    while time.time() < end_time:
        try:
            size = os.path.getsize(path)
            if size >= expected_size:
                if size == last_size:
                    stable_cnt += 1
                    if stable_cnt >= 2:
                        return True
                else:
                    stable_cnt = 0
                    last_size  = size
        except OSError:
            pass
        time.sleep(0.01)

    return False


def read_tga_pixels(filepath: str, width: int, height: int, id_length: int = None) -> bytes:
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

    # Bit 5 of image_desc: 1 = top-down (no flip), 0 = bottom-up (flip)
    if not (image_desc & 0x20):
        row_size = width * 3
        rows = [pixels[i * row_size:(i + 1) * row_size] for i in range(height)]
        rows.reverse()
        pixels = b"".join(rows)

    return pixels


def build_ffmpeg_command(
    ffmpeg: str,
    width: int,
    height: int,
    source_fps: int,
    output_fps: int,
    blend_frames: int,
    frames_per_output: int,
    output_file: str,
) -> list[str]:
    weights = " ".join(["1"] * blend_frames)
    vf = f"tmix=frames={blend_frames}:weights='{weights}',framestep={frames_per_output}"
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


# ── Watchdog handler ──────────────────────────────────────────────────────────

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
        p            = self.params
        source_fps   = p["source_fps"]
        output_fps   = p["output_fps"]
        exposure     = p["exposure"]
        folder       = p["momentum_folder"]
        out_folder   = p["output_folder"]
        base         = p["base_name"]
        idle_timeout = p["idle_timeout"]
        ffmpeg       = p["ffmpeg"]
        width        = p["width"]
        height       = p["height"]

        fpo            = source_fps // output_fps
        blend          = max(1, int(fpo * exposure))  # clamp to avoid tmix crash
        expected_size  = width * height * 3
        expected_total = expected_size + 18            # pixels + TGA header
        output_file    = os.path.join(out_folder, f"{base}_output.mov")
        total_ticks    = p.get("total_ticks", 0)
        # total_frames = ticks * frames_per_tick (source_fps / game_tickrate)
        # We don't know tickrate exactly but source_fps frames cover the whole run
        # so total_frames = total_ticks * (source_fps / tickrate)
        # Since tickrate is 64: total_frames = total_ticks * source_fps / 64
        total_frames   = int(total_ticks * source_fps / 64) if total_ticks > 0 else 0

        # ── Setup log file ───────────────────────────────────
        log_path = os.path.join(out_folder, f"{base}_render.log")
        self._log_manager = LogManager(log_path)
        self._log_manager.open(base, source_fps, output_fps)
        self.on_log_manager_ready(self._log_manager)

        # Save originals before wrapping — restored in finally to prevent
        # recursion if renderer is reused across multiple render sessions
        _orig_on_log      = self.__class__.__dict__.get('on_log', None)
        _base_on_log      = self.on_log
        _base_on_progress = self.on_progress
        _log_manager      = self._log_manager

        def _logged_on_log(msg, level):
            _log_manager.write(msg, level)
            _base_on_log(msg, level)

        def _logged_on_progress(msg):
            _log_manager.write(msg + "\n", "progress")
            _base_on_progress(msg)

        self.on_log      = _logged_on_log
        self.on_progress = _logged_on_progress

        # ── Clean up old TGAs ────────────────────────────────
        existing = get_tga_files(folder, base)
        if existing:
            self.on_log(f"Deleting {len(existing)} old TGA files...\n", "dim")
            n = delete_tga_files(folder, base)
            self.on_log(f"Deleted {n} files.\n", "dim")

        # ── Wait for first frame ─────────────────────────────
        self.on_log(f"\nWaiting for TGA frames in:\n  {folder}\n\n", "accent")
        self.on_log("Start your Momentum recording now.\n\n", "info")
        self.on_status("WAITING FOR FRAMES...", "accent")

        while not self._stop_event.is_set():
            files = get_tga_files(folder, base)
            if files:
                self.on_log(f"First frame detected: {os.path.basename(files[0])}\n", "success")
                self.on_progress(f"► First frame detected: {os.path.basename(files[0])}")
                break
            time.sleep(0.3)

        if self._stop_event.is_set():
            self.on_log("Stopped before recording started.\n", "error")
            return

        # ── Verify frame size ────────────────────────────────
        first = get_tga_files(folder, base)[0]
        with open(first, "rb") as f:
            header_bytes = f.read(18)
        id_len = header_bytes[0]
        actual = os.path.getsize(first) - 18 - id_len
        self.on_log(f"TGA: {os.path.getsize(first)} bytes | pixels: {actual} | expected: {expected_size}\n", "dim")

        if actual < expected_size:
            self.on_log("ERROR: TGA pixel data too small. Check resolution in Settings.\n", "error")
            return

        # ── Scan the folder for frames ───────────────────────
        # Polling avoids dropped frames when Windows coalesces file creation
        # notifications during a high-rate Momentum capture.
        self.on_log("Scanning folder for TGA frames.\n", "dim")

        # ── Start FFmpeg ─────────────────────────────────────
        cmd = build_ffmpeg_command(ffmpeg, width, height, source_fps, output_fps, blend, fpo, output_file)
        self.on_log(f"\nFFmpeg command:\n  {' '.join(cmd)}\n\n", "dim")
        self.on_status("ENCODING...", "success")

        ffmpeg_proc = subprocess.Popen(
            cmd, stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            bufsize=10**8)

        def read_ffmpeg_output():
            for line in ffmpeg_proc.stdout:
                decoded = line.decode("utf-8", errors="replace")
                # Filter repetitive frame= progress lines — they flood the log
                if decoded.startswith("frame="):
                    continue
                self.on_log(decoded, "dim")

        threading.Thread(target=read_ffmpeg_output, daemon=True).start()

        # ── Process frames ────────────────────────────────────
        processed_up_to  = -1
        last_new_frame   = time.time()
        render_start     = time.time()
        total_sent       = 0
        total_deleted    = 0
        pending_delete   = []
        ffmpeg_dead      = False
        fps_history      = []  # rolling window of (timestamp, frame_count) for speed calc
        last_frame_num   = -1  # last frame number successfully processed
        duplicate_streak = 0   # consecutive re-creations of the same frame number
        DUPLICATE_LIMIT  = 5   # Momentum re-creates last frame forever -- stop after this many
        finished_naturally = False  # True when idle timeout fires — used to auto-kill Momentum

        try:
            while not self._stop_event.is_set():

                # Windows can coalesce or delay file-system events while
                # Momentum is writing many frames, so scan the directory to
                # ensure every completed frame is discovered.
                all_files = get_tga_files(folder, base)

                # Separate genuinely new frames from re-creations of the last frame.
                # Momentum deletes+rewrites the last frame forever after recording ends,
                # which fires on_created again even though the frame number never advances.
                new_files  = [f for f in all_files if extract_frame_number(f) > processed_up_to]
                dupe_files = [f for f in all_files if extract_frame_number(f) == processed_up_to]

                # Duplicate last-frame re-creations -- delete them and count streak
                if dupe_files and not new_files:
                    duplicate_streak += len(dupe_files)
                    for fp in dupe_files:
                        try:
                            os.remove(fp)
                            total_deleted += 1
                        except Exception:
                            pass
                    if duplicate_streak >= DUPLICATE_LIMIT:
                        self.on_log(
                            f"\nLast frame repeated {duplicate_streak}x "
                            f"-- Momentum recording finished.\n", "accent")
                        finished_naturally = True
                        break

                if new_files:
                    duplicate_streak = 0  # reset whenever a genuinely new frame arrives
                    last_new_frame = time.time()

                    for fp in new_files:
                        if self._stop_event.is_set() or ffmpeg_dead:
                            break

                        try:
                            # Wait for Momentum to finish writing the file
                            if not wait_until_file_ready(fp, expected_total):
                                # Still not stable after 10s -- send whatever we have.
                                # Never skip: a skipped frame = a visible drop in the output.
                                self.on_log(f"WARNING: {os.path.basename(fp)} not stable after 10s, sending anyway\n", "error")

                            # FIX 6: seek to pixels directly — avoids double allocation
                            pixels = read_tga_pixels(fp, width, height)

                            if len(pixels) != expected_size:
                                self.on_log(f"WARNING: wrong size for {os.path.basename(fp)}, skipping\n", "error")
                                del pixels
                                pending_delete.append(fp)  # still delete — never leave orphaned TGAs on disk
                                continue

                            ffmpeg_proc.stdin.write(pixels)
                            del pixels  # free 11MB immediately after write

                            # Periodic flush to keep FFmpeg pipeline moving
                            if total_sent % 5 == 0:
                                ffmpeg_proc.stdin.flush()

                            total_sent      += 1
                            processed_up_to  = extract_frame_number(fp)
                            pending_delete.append(fp)

                            # Batch delete every 10 frames — keeps disk clean aggressively
                            # at high source FPS (e.g. 3600fps) blend can be 1800+, so
                            # a blend-relative cap would let thousands of TGAs pile up,
                            # fragmenting Momentum's virtual address space (mimalloc warning)
                            if len(pending_delete) >= 10:
                                total_deleted += self._cleanup_batch(pending_delete)
                                pending_delete.clear()

                            if total_sent % 60 == 0:
                                # Track fps over last 10 samples for speed calculation
                                now = time.time()
                                fps_history.append((now, total_sent))
                                if len(fps_history) > 10:
                                    fps_history.pop(0)

                                # Calculate frames/sec from rolling window
                                speed_str = ""
                                eta_str   = ""
                                if len(fps_history) >= 2:
                                    t0, f0 = fps_history[0]
                                    t1, f1 = fps_history[-1]
                                    elapsed = t1 - t0
                                    if elapsed > 0:
                                        fps_rate = (f1 - f0) / elapsed
                                        speed_str = f" | Speed: {fps_rate:.1f} f/s"

                                        # ETA calculation
                                        # Momentum renders exactly 1 game tick per real second,
                                        # so ticks_remaining == seconds_remaining. Simple and exact.
                                        if total_ticks > 0:
                                            ticks_sent      = total_sent / (source_fps / 64)
                                            ticks_remaining = max(0, total_ticks - ticks_sent)
                                            pct             = min(100.0, (ticks_sent / total_ticks) * 100)
                                            eta_secs        = ticks_remaining  # 1 tick = 1 real second

                                            if eta_secs < 60:
                                                eta_fmt = f"{eta_secs:.0f}s"
                                            elif eta_secs < 3600:
                                                eta_fmt = f"{eta_secs / 60:.1f}min"
                                            else:
                                                eta_fmt = f"{eta_secs / 3600:.1f}h"
                                            eta_str = f" | ETA: {eta_fmt} ({pct:.1f}%)"
                                        else:
                                            # Fallback when total_ticks not set — warn user
                                            eta_str = " | ETA: unknown (set Total Ticks)"

                                elapsed_total = now - render_start
                                if elapsed_total < 60:
                                    elapsed_str = f"{elapsed_total:.0f}s"
                                elif elapsed_total < 3600:
                                    elapsed_str = f"{elapsed_total/60:.1f}min"
                                else:
                                    elapsed_str = f"{elapsed_total/3600:.1f}h"

                                self.on_progress(
                                    f"► Sent {total_sent} frames | Deleted {total_deleted} | "
                                    f"Elapsed: {elapsed_str}{speed_str}{eta_str} | "
                                    f"Current: {os.path.basename(fp)}")

                        except (BrokenPipeError, OSError):
                            self.on_log("\nFFmpeg pipe closed unexpectedly.\n", "error")
                            ffmpeg_dead = True
                            break
                        except Exception as e:
                            self.on_log(f"Frame error ({os.path.basename(fp)}): {e}\n", "error")

                else:
                    if ffmpeg_dead:
                        break
                    idle = time.time() - last_new_frame
                    if idle > idle_timeout:
                        self.on_log(f"\nNo new frames for {idle_timeout}s — recording finished.\n", "accent")
                        finished_naturally = True
                        break
                    time.sleep(0.05)

        finally:
            # Restore original callbacks to prevent recursion on next render
            self.on_log      = _base_on_log
            self.on_progress = _base_on_progress

            self.on_progress(f"► Flushing FFmpeg — {total_sent} frames sent...")
            self.on_log(f"\nFlushing FFmpeg ({total_sent} frames sent)...\n", "info")
            try:
                ffmpeg_proc.stdin.flush()
                ffmpeg_proc.stdin.close()
            except Exception:
                pass
            ffmpeg_proc.wait()

            total_deleted += self._cleanup_batch(pending_delete)

            remaining = get_tga_files(folder, base)
            for fp in remaining:
                try:
                    os.remove(fp)
                    total_deleted += 1
                except Exception:
                    pass

            self.on_log(f"\nDeleted {total_deleted} TGA files total.\n", "success")
            self.on_log(f"Output saved to: {output_file}\n", "accent")
            self.on_log(f"Full log saved to: {log_path}\n", "dim")

            # Auto-kill Momentum Mod if render completed naturally (not manually stopped)
            # Momentum has no built-in stop — it will loop the last frame forever otherwise
            if finished_naturally and p.get("kill_momentum_on_done", True):
                self._kill_momentum()

            self.on_status("DONE", "success")
            if self._log_manager:
                self._log_manager.close()
            gc.collect()

    def _cleanup_batch(self, paths: list) -> int:
        """Delete a batch of TGA files. Returns count deleted."""
        deleted = 0
        for p in paths:
            try:
                if os.path.exists(p):
                    os.remove(p)
                    deleted += 1
            except Exception:
                pass
        return deleted

    def _kill_momentum(self):
        """
        Find and terminate the Momentum Mod process after render completes.
        Momentum has no built-in stop — it loops the last frame forever,
        which would waste resources if left running overnight.
        Only called when the render finished naturally (idle timeout), never
        when the user manually stopped the render.
        """
        import signal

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
