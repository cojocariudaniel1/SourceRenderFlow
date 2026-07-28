import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from core.renderer import (
    RenderMetrics,
    build_ffmpeg_command,
    get_tga_frames,
    is_tga_file_ready,
    read_tga_header,
    read_tga_pixels,
    read_tga_pixels_into,
    source_frame_contributes,
    wait_until_file_ready,
    write_all,
)


def write_tga(
    path: Path,
    width: int,
    height: int,
    top_down_rows: list[bytes],
    *,
    top_down: bool,
    image_id: bytes = b"",
) -> bytes:
    header = bytearray(18)
    header[0] = len(image_id)
    header[2] = 2
    header[12:14] = width.to_bytes(2, "little")
    header[14:16] = height.to_bytes(2, "little")
    header[16] = 24
    header[17] = 0x20 if top_down else 0

    stored_rows = top_down_rows if top_down else list(reversed(top_down_rows))
    stored_pixels = b"".join(stored_rows)
    path.write_bytes(bytes(header) + image_id + stored_pixels)
    return stored_pixels


class PartialWriter:
    def __init__(self, chunk_size: int):
        self.chunk_size = chunk_size
        self.data = bytearray()

    def write(self, data) -> int:
        chunk = bytes(data[: self.chunk_size])
        self.data.extend(chunk)
        return len(chunk)


class RendererHelperTests(unittest.TestCase):
    def test_numeric_tga_discovery(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in [
                "surf_map10.tga",
                "surf_map2.tga",
                "surf_map001.tga",
                "surf_mapx.tga",
                "other3.tga",
            ]:
                (root / name).write_bytes(b"")

            frames = get_tga_frames(directory, "surf_map")
            self.assertEqual([number for number, _ in frames], [1, 2, 10])
            self.assertEqual(
                [Path(path).name for _, path in frames],
                ["surf_map001.tga", "surf_map2.tga", "surf_map10.tga"],
            )

    def test_header_readiness_and_reusable_buffer(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "frame0.tga"
            rows = [
                bytes([1, 2, 3, 4, 5, 6]),
                bytes([7, 8, 9, 10, 11, 12]),
            ]
            stored_pixels = write_tga(
                path,
                2,
                2,
                rows,
                top_down=False,
                image_id=b"id",
            )

            header = read_tga_header(str(path))
            self.assertEqual((header.width, header.height), (2, 2))
            self.assertEqual(header.pixel_depth, 24)
            self.assertEqual(header.pixel_offset, 20)
            self.assertFalse(header.top_down)
            self.assertTrue(is_tga_file_ready(str(path), header.file_bytes))
            self.assertTrue(
                wait_until_file_ready(str(path), header.file_bytes, timeout=0)
            )

            destination = bytearray(header.pixel_bytes)
            count = read_tga_pixels_into(
                str(path), header.pixel_offset, destination
            )
            self.assertEqual(count, header.pixel_bytes)
            self.assertEqual(bytes(destination), stored_pixels)

            native = read_tga_pixels(
                str(path), 2, 2, flip_vertical=False
            )
            top_down = read_tga_pixels(str(path), 2, 2)
            self.assertEqual(native, stored_pixels)
            self.assertEqual(top_down, b"".join(rows))

    def test_incomplete_file_is_not_ready(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "frame0.tga"
            path.write_bytes(b"\0" * 18)
            self.assertFalse(is_tga_file_ready(str(path), 100))
            self.assertFalse(
                wait_until_file_ready(str(path), 100, timeout=0)
            )

    def test_ffmpeg_flip_runs_after_frame_reduction(self):
        command = build_ffmpeg_command(
            "ffmpeg",
            1920,
            1080,
            3600,
            60,
            30,
            60,
            "output.mov",
            flip_vertical=True,
        )
        filter_graph = command[command.index("-vf") + 1]
        self.assertTrue(
            filter_graph.endswith(",framestep=60,vflip"),
            filter_graph,
        )

    def test_exposure_selection_matches_retained_tmix_windows(self):
        selected = [
            index
            for index in range(121)
            if source_frame_contributes(index, 60, 30)
        ]
        self.assertEqual(
            selected,
            [0, *range(31, 61), *range(91, 121)],
        )

    @unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg is not installed")
    def test_exposure_pruning_is_pixel_equivalent(self):
        width, height = 4, 2
        frame_size = width * height * 3
        frames = [
            bytes((index * 17 + byte * 13) % 256 for byte in range(frame_size))
            for index in range(19)
        ]

        def filter_frames(payload: bytes, fps: int, graph: str) -> bytes:
            command = [
                "ffmpeg",
                "-hide_banner",
                "-loglevel",
                "error",
                "-f",
                "rawvideo",
                "-pix_fmt",
                "bgr24",
                "-s",
                f"{width}x{height}",
                "-framerate",
                str(fps),
                "-i",
                "pipe:0",
                "-vf",
                graph,
                "-fps_mode",
                "passthrough",
                "-f",
                "rawvideo",
                "-pix_fmt",
                "bgr24",
                "pipe:1",
            ]
            return subprocess.run(
                command,
                input=payload,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=True,
            ).stdout

        baseline = filter_frames(
            b"".join(frames),
            180,
            "tmix=frames=3:weights='1 1 1',framestep=6",
        )
        selected_frames = [
            frame
            for index, frame in enumerate(frames)
            if source_frame_contributes(index, 6, 3)
        ]
        row_size = width * 3
        bottom_up_selected_frames = [
            b"".join(
                reversed(
                    [
                        frame[offset:offset + row_size]
                        for offset in range(0, len(frame), row_size)
                    ]
                )
            )
            for frame in selected_frames
        ]
        optimized = filter_frames(
            b"".join(bottom_up_selected_frames),
            90,
            "tmix=frames=3:weights='1 1 1',framestep=3,vflip",
        )
        self.assertEqual(len(baseline), 4 * frame_size)
        self.assertEqual(optimized, baseline)

    def test_write_all_handles_partial_pipe_writes(self):
        writer = PartialWriter(chunk_size=3)
        write_all(writer, b"abcdefgh")
        self.assertEqual(bytes(writer.data), b"abcdefgh")

    def test_metrics_file_contains_summary(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "metrics.json")
            metrics = RenderMetrics(path, {"test": True})
            metrics.add_stage("read", 0.25)
            metrics.add_input_bytes(100)
            metrics.sample(1, 1, 2, force=True)
            metrics.finish("completed", 1, 1, 0)

            result = json.loads(Path(path).read_text(encoding="utf-8"))
            self.assertTrue(result["test"])
            self.assertEqual(result["summary"]["status"], "completed")
            self.assertEqual(result["summary"]["total_frames_processed"], 1)
            self.assertEqual(len(result["samples"]), 1)


if __name__ == "__main__":
    unittest.main()
