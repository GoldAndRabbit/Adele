import unittest
import numpy as np
from workflow.cover_v2 import (
    _crop_letterbox_bgr,
    _font_has_glyph,
    _poster_title_font,
    sanitize_cover_text,
)


class CoverV31QualityTests(unittest.TestCase):
    def test_sanitize_cover_text_removes_tofu_and_maps_hearts(self):
        cases = [
            ("u + me = 🩷", "u + me = ♥"),
            ("My Eyes / I Know\xa0? / Fein", "My Eyes / I Know ? / Fein"),
            ("Waka Waka FIFA\ufffd 2010", "Waka Waka FIFA 2010"),
            ("3−2", "3-2"),
            ("Estoy Aquí / ¿Dónde Estás Corazón?", "Estoy Aquí / ¿Dónde Estás Corazón?"),
        ]
        for raw, expected in cases:
            clean = sanitize_cover_text(raw)
            self.assertEqual(clean, expected)
            face = _poster_title_font(clean, 96)
            safe = sanitize_cover_text(clean, face)
            for ch in safe:
                self.assertTrue(_font_has_glyph(face, ch), f"Missing glyph for {ch!r} in {raw!r}")

    def test_symmetric_dark_film_border_stripped(self):
        # 1920x1080 with dark maroon/brown textured film borders on left/right (180px each)
        rng = np.random.default_rng(42)
        img = rng.integers(80, 220, size=(1080, 1920, 3), dtype=np.uint8)
        border_l = rng.integers(4, 24, size=(1080, 180, 3), dtype=np.uint8)
        border_r = rng.integers(4, 24, size=(1080, 180, 3), dtype=np.uint8)
        img[:, :180] = border_l
        img[:, -180:] = border_r
        cropped = _crop_letterbox_bgr(img)
        self.assertLess(cropped.shape[1], 1620)
        self.assertGreater(cropped.shape[1], 1500)


if __name__ == "__main__":
    unittest.main()
