"""Synthetic end-to-end stress benchmark for the optimized renderer."""

from __future__ import annotations

import argparse
import json
import tempfile
import time
from pathlib import Path

from core.renderer import Renderer


def tga_header(width: int, height: int) -> bytes:
    header = bytearray(18)
    header[2] = 2
    header[12:14] = width.to_bytes(2, "little")
    header[14:16] = height.to_bytes(2, "little")
    header[16] = 24
    header[17] = 0  # Momentum-style bottom-up orientation
    return bytes(header)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--frames", type=int, default=180)
    parser.add_argument("--width", type=int, default=1920)
    parser.add_argument("--height", type=int, default=1080)
    args = parser.parse_args()

    with tempfile.TemporaryDirectory(prefix="render-flow-benchmark-") as temp:
        root = Path(temp)
        input_folder = root / "momentum"
        output_folder = root / "output"
        input_folder.mkdir()
        output_folder.mkdir()

        logs: list[tuple[str, str]] = []
        renderer = Renderer(
            {
                "source_fps": 3600,
                "output_fps": 60,
                "exposure": 0.5,
                "momentum_folder": str(input_folder),
                "output_folder": str(output_folder),
                "base_name": "benchmark",
                "idle_timeout": 1,
                "ffmpeg": "ffmpeg",
                "width": args.width,
                "height": args.height,
                "total_ticks": 0,
                "kill_momentum_on_done": False,
            },
            on_log=lambda message, level: logs.append((level, message)),
            on_status=lambda message, level: None,
            on_finished=lambda: None,
            on_progress=lambda message: None,
        )
        renderer.start()
        time.sleep(0.1)

        header = tga_header(args.width, args.height)
        pixels = bytes(args.width * args.height * 3)
        producer_started = time.perf_counter()
        for number in range(args.frames):
            path = input_folder / f"benchmark{number:06d}.tga"
            with path.open("wb", buffering=0) as file:
                file.write(header)
                file.write(pixels)
        producer_seconds = time.perf_counter() - producer_started

        render_thread = renderer._thread
        if render_thread is None:
            raise RuntimeError("renderer thread did not start")
        render_thread.join(timeout=120)
        if renderer.is_running():
            renderer.stop()
            raise RuntimeError("renderer benchmark did not finish")

        metrics_files = list(
            output_folder.glob("benchmark_render_metrics_*.json")
        )
        if len(metrics_files) != 1:
            raise RuntimeError("renderer did not produce one metrics file")
        metrics = json.loads(metrics_files[0].read_text(encoding="utf-8"))
        summary = metrics["summary"]

        print(f"Produced:  {args.frames / producer_seconds:.2f} TGA/s")
        print(
            "Processed: "
            f"{summary['active_processing_fps']:.2f} TGA/s active"
        )
        print(
            "FFmpeg feed: "
            f"{summary['total_frames_fed_to_ffmpeg']} frames "
            f"({summary['total_frames_skipped_by_exposure']} reclaimed "
            "without pixel reads)"
        )
        print(f"Peak backlog: {summary['peak_backlog_tgas']} TGAs")
        print(
            "Stage seconds: "
            + json.dumps(summary["stage_seconds"], sort_keys=True)
        )
        print(f"Status: {summary['status']}")

        if summary["status"] != "completed":
            for level, message in logs[-20:]:
                print(f"[{level}] {message}", end="")
            return 1
        if summary["total_frames_processed"] != args.frames:
            raise AssertionError(
                f"processed {summary['total_frames_processed']} of {args.frames}"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
