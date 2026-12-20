"""成品画面卡住检查：成品不动而原片在动才失败；原片本身静止的不算。"""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from workflow import media

FFMPEG = "/opt/homebrew/bin/ffmpeg"


def run(*args):
    subprocess.run([FFMPEG, "-nostdin", "-v", "error", "-y", *args], check=True)


@unittest.skipUnless(Path(FFMPEG).exists(), "需要 ffmpeg")
class FreezeCheckTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        d = cls.dir = Path(tempfile.mkdtemp())
        enc = ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p"]
        run("-f", "lavfi", "-i", "testsrc2=size=320x180:rate=30:duration=60", *enc, str(d / "moving30.mp4"))
        run("-f", "lavfi", "-i", "testsrc2=size=320x180:rate=60:duration=60", *enc, str(d / "moving60.mp4"))
        # 前 20 s 在动，之后一直是同一帧（插帧程序卡住后的样子）
        run("-f", "lavfi", "-i", "testsrc2=size=320x180:rate=60:duration=20", *enc, str(d / "head.mp4"))
        run("-i", str(d / "head.mp4"), "-vf", "select=eq(n\\,1199)", "-frames:v", "1", str(d / "last.png"))
        run("-loop", "1", "-framerate", "60", "-t", "40", "-i", str(d / "last.png"), *enc, str(d / "tail.mp4"))
        (d / "list.txt").write_text(f"file '{d}/head.mp4'\nfile '{d}/tail.mp4'\n")
        run("-f", "concat", "-safe", "0", "-i", str(d / "list.txt"), "-c", "copy", str(d / "frozen60.mp4"))
        # 本身就是静止画面的原片 / 成品
        run("-loop", "1", "-framerate", "30", "-t", "60", "-i", str(d / "last.png"), *enc, str(d / "still30.mp4"))
        run("-loop", "1", "-framerate", "60", "-t", "60", "-i", str(d / "last.png"), *enc, str(d / "still60.mp4"))

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir, ignore_errors=True)

    def test_moving_product_of_a_moving_original_passes(self):
        media.check_no_freeze(self.dir / "moving60.mp4", self.dir / "moving30.mp4", 0, 60)

    def test_product_that_stops_while_the_original_keeps_moving_fails(self):
        with self.assertRaisesRegex(ValueError, "画面卡住"):
            media.check_no_freeze(self.dir / "frozen60.mp4", self.dir / "moving30.mp4", 0, 60)

    def test_a_still_original_is_not_a_failure(self):
        media.check_no_freeze(self.dir / "still60.mp4", self.dir / "still30.mp4", 0, 60)

    def test_freeze_in_the_tail_is_found_even_when_the_start_is_fine(self):
        with self.assertRaises(ValueError) as caught:
            media.check_no_freeze(self.dir / "frozen60.mp4", self.dir / "moving30.mp4", 0, 60)
        # 卡住从第 20 秒起，报告的起点应在 20 秒附近而不是 0
        self.assertIn("约", str(caught.exception))

    def test_source_offset_uses_the_selected_slice(self):
        media.check_no_freeze(self.dir / "moving60.mp4", self.dir / "moving30.mp4", 10, 40)


if __name__ == "__main__":
    unittest.main()
