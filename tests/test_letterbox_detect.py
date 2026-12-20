"""黑边检测：10-bit HDR 片源也要能检出（旧过滤链对它返回整幅画面）。"""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from workflow import letterbox

FFMPEG = shutil.which("ffmpeg", path="/opt/homebrew/bin:/usr/local/bin:/usr/bin")
BARS = "drawbox=x=0:y=0:w=640:h=35:color=black:t=fill,drawbox=x=0:y=325:w=640:h=35:color=black:t=fill"


def make(path, pix_fmt, bars=True, bars_until=None, duration=14):
    """bars_until：黑边只在前这么多秒出现，之后画面满屏（片尾淡出 / 字卡）。"""
    enable = f":enable='lt(t,{bars_until})'" if bars_until is not None else ""
    graph = f"testsrc2=size=640x360:rate=24:duration={duration}" + (
        "," + BARS.replace(":t=fill", f":t=fill{enable}") if bars else "")
    subprocess.run([FFMPEG, "-nostdin", "-v", "error", "-f", "lavfi", "-i", graph, "-pix_fmt", pix_fmt,
                    "-c:v", "libx265", "-x265-params", "log-level=error", "-y", str(path)], check=True)


@unittest.skipUnless(FFMPEG, "需要 ffmpeg")
class LetterboxDetectTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = Path(tempfile.mkdtemp())
        for name, pix, bars in (("hdr10", "yuv420p10le", True), ("sdr8", "yuv420p", True), ("clean10", "yuv420p10le", False)):
            make(cls.dir / f"{name}.mp4", pix, bars)
        # 70 s：黑边在前 62 s 稳定存在，最后 8 s 满屏（淡出）。cropdetect 每段取 10 s，最后一段是 [55,65]·[59,69] 之类。
        make(cls.dir / "fadeout.mp4", "yuv420p", True, bars_until=62, duration=70)
        # 60 s：黑边只在开头 10 s，之后一直满屏——满屏才是这首的真实情况
        make(cls.dir / "mostly_full.mp4", "yuv420p", True, bars_until=10, duration=60)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir, ignore_errors=True)

    def test_ten_bit_source_with_black_bars_is_detected(self):
        box = letterbox.detect(self.dir / "hdr10.mp4")
        self.assertAlmostEqual(box["y"], 35 / 360, delta=0.02)
        self.assertAlmostEqual(box["h"], 290 / 360, delta=0.03)

    def test_eight_bit_source_result_is_unchanged_by_the_grayscale_step(self):
        new = letterbox.detect(self.dir / "sdr8.mp4")
        old_filter, letterbox.CROP_FILTER = letterbox.CROP_FILTER, "fps=2,cropdetect=limit=24:round=2:reset=0"
        try:
            old = letterbox.detect(self.dir / "sdr8.mp4")
        finally:
            letterbox.CROP_FILTER = old_filter
        self.assertEqual(new, old)
        self.assertLess(new["h"], 0.9)

    def test_source_without_bars_is_not_cropped(self):
        self.assertEqual(letterbox.detect(self.dir / "clean10.mp4"), letterbox.FULL)

    def test_fade_to_full_frame_at_the_end_does_not_erase_the_bars(self):
        box = letterbox.detect(self.dir / "fadeout.mp4")
        self.assertAlmostEqual(box["y"], 35 / 360, delta=0.02)

    def test_without_the_fade_rule_the_ending_would_erase_the_bars(self):
        """记录旧行为：只取每段最后一个结果，片尾满屏会把整首判成没有黑边。"""
        old, letterbox.FULLFRAME_SHARE = letterbox.FULLFRAME_SHARE, -1
        try:
            self.assertEqual(letterbox.detect(self.dir / "fadeout.mp4"), letterbox.FULL)
        finally:
            letterbox.FULLFRAME_SHARE = old

    def test_song_that_is_mostly_full_frame_stays_full(self):
        self.assertEqual(letterbox.detect(self.dir / "mostly_full.mp4"), letterbox.FULL)

    def test_old_filter_missed_the_ten_bit_bars(self):
        """记录旧过滤链的失效，防止有人把 format=gray 拿掉。"""
        old_filter, letterbox.CROP_FILTER = letterbox.CROP_FILTER, "fps=2,cropdetect=limit=24:round=2:reset=0"
        try:
            self.assertEqual(letterbox.detect(self.dir / "hdr10.mp4"), letterbox.FULL)
        finally:
            letterbox.CROP_FILTER = old_filter

    def test_stable_bar_ignores_minority_outliers_and_random_dark_scenes(self):
        # Majority fixed cinema bars (e.g. 4/6 or 5/6) win over minority credits/inserts/4px jitter.
        self.assertEqual(letterbox._stable_bar([140, 34, 140, 34, 140, 140]), 140)
        self.assertEqual(letterbox._stable_bar([132, 132, 132, 132, 132, 50]), 132)
        self.assertEqual(letterbox._stable_bar([218, 214, 218, 218, 218, 218]), 218)
        # Non-clustered dark studio edges (e.g. Kendrick Heart Part 5) fall back to conservative min.
        self.assertEqual(letterbox._stable_bar([0, 134, 418, 512, 554, 608]), 0)


if __name__ == "__main__":
    unittest.main()
