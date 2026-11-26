import unittest
from workflow.fibo_geometry import output_size


class FiboGeometryTests(unittest.TestCase):
    def test_wide_reference_preserves_existing_primary_and_remote_budget(self):
        self.assertEqual(output_size(16 / 9), (1024, 576))
        self.assertEqual(output_size(16 / 9, max_width=768, max_pixels=768 * 432), (768, 432))

    def test_four_by_three_reference_does_not_become_a_wide_outpainting(self):
        for maximum, pixels in [(1024, 1024 * 576), (768, 768 * 432)]:
            w, h = output_size(4 / 3, max_width=maximum, max_pixels=pixels)
            self.assertAlmostEqual(w / h, 4 / 3)
            self.assertLessEqual(w * h, pixels)
            self.assertEqual(w % 16, 0); self.assertEqual(h % 16, 0)

    def test_other_ratios_remain_bounded_and_invalid_inputs_fail(self):
        w, h = output_size(2.35)
        self.assertLessEqual(w * h, 1024 * 576)
        self.assertLess(abs(w / h - 2.35), .1)
        for value in [0, -1, float('nan')]:
            with self.assertRaises(ValueError):
                output_size(value)
