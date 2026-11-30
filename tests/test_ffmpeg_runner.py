import unittest

from core.ffmpeg_runner import _normalize_returncode


class FFmpegRunnerTests(unittest.TestCase):
    def test_normalize_windows_error_code(self):
        self.assertEqual(_normalize_returncode(4294967274), -22)

    def test_preserve_success_and_signed_return_codes(self):
        self.assertEqual(_normalize_returncode(0), 0)
        self.assertEqual(_normalize_returncode(1), 1)
        self.assertEqual(_normalize_returncode(-22), -22)


if __name__ == "__main__":
    unittest.main()
