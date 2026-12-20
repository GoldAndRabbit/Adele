import unittest
import json
import math
import numpy as np
from unittest.mock import patch

from PIL import Image
from workflow import make_cover as cover


class CoverLayoutTests(unittest.TestCase):
    def test_songti_black_fills_only_missing_credit_glyph(self):
        credit = "田柾国 Jung Kook"
        normal = cover.font("sub", 110)
        runs = cover.cover_font_runs(credit, normal)
        self.assertEqual([word for word, _ in runs], ["田", "柾", "国 Jung Kook"])
        self.assertEqual([face.getname() for _, face in runs],
                         [("Songti SC", "Black"), ("Songti SC", "Bold"), ("Songti SC", "Black")])
        self.assertTrue(all(face.size == normal.size for _, face in runs))
        _, face, baseline, stroke, _ = cover.compact_credit_layout("Seven", credit, "cjk", 1920, 1080)[-1]
        canvas = Image.new("RGBA", (1920, 1080))
        cover.draw_text(canvas, (960, baseline), credit, face, stroke=stroke)
        self.assertLessEqual(canvas.getbbox()[3], round(1080 * .85))

    def test_hangul_title_has_glyphs_in_both_landscape_sizes(self):
        title = "작은 것들을 위한 시 (Boy With Luv)"
        credit = "防弹少年团 BTS 舞蹈练习版"
        for size in ((1920, 1080), (1440, 1080)):
            with self.subTest(size=size):
                args = cover.build_parser().parse_args([
                    "--name", "test", "--title", title, "--subtitle", credit,
                ])
                args.compact_credits = args.exact_subtitle = True
                with patch.object(cover, "layout_faces", return_value=[]), \
                        patch.object(cover, "draw_text_tracked") as draw:
                    cover.compose(Image.new("RGB", size), args)
                for call in draw.call_args_list[:-1]:
                    text, face = call.args[3:5]
                    missing = bytes(face.getmask(chr(0x10FFFF)))
                    self.assertNotEqual(bytes(face.getmask("작")), missing)
                    self.assertEqual(face.getname(), ("Apple SD Gothic Neo", "Heavy"))
                self.assertEqual(draw.call_args.args[4].getname(), cover.font("sub", 64).getname())

    def test_pink_heart_is_colored_and_measured_in_the_cover_title(self):
        face = cover.font("sans", 96)
        title = "u + me = 🩷"
        canvas = Image.new("RGBA", (850, 180))
        cover.draw_text(canvas, (425, 140), title, face)
        def pink_pixels(region):
            return sum(r > 180 and g < 130 and b > 90 and a > 200 for r, g, b, a in region.getdata())

        self.assertGreater(pink_pixels(canvas.crop((425, 0, 850, 180))), 400)
        self.assertEqual(pink_pixels(canvas.crop((0, 0, 425, 180))), 0)
        self.assertAlmostEqual(cover.ink_width(title, face), sum(w for _,w in cover.symbol_runs(title, face)))

    def test_reviewed_solo_lead_can_represent_duet(self):
        import hashlib
        from workflow.fibo_concert import check_group_reference
        item = {"name": "drunk_in_love", "artist": "Beyoncé & Jay-Z"}
        frame = b"selected image"
        spec = {"group_performance": True, "solo_review": {
            "performer": "Beyoncé", "front_clear": True, "reason": "Unobstructed front view",
            "reference_sha256": hashlib.sha256(frame).hexdigest()}}
        check_group_reference(item, spec, frame)
        with self.assertRaises(ValueError):
            check_group_reference(item, spec, b"another image")
        spec["solo_review"]["front_clear"] = False
        with self.assertRaises(ValueError):
            check_group_reference(item, spec, frame)

    def test_closed_eyes_are_excluded_even_when_all_candidates_are_closed(self):
        pool = {"close": [{"t": 1.0, "box": None, "sharp": 1, "place": 1, "vlm": {"eyes": "closed"}}]}
        self.assertEqual(cover.select_final(pool, {"close": 5}), {"close": []})

    def test_blink_review_is_tied_to_exact_image_and_role(self):
        import hashlib
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from workflow.cover_eye_review import check_for_blink

        with TemporaryDirectory() as tmp, patch("workflow.cover_eye_review.inspect_eyes",
                                                return_value=[{"check_closed": True}]):
            image = Path(tmp) / "reference.jpg"
            image.write_bytes(b"original")
            spec = {"eye_review": {"reference": {"reason": "Opaque sunglasses",
                                                 "sha256": hashlib.sha256(image.read_bytes()).hexdigest()}}}
            check_for_blink(image, spec, "reference")
            with patch("builtins.print") as flag:
                check_for_blink(image, spec, "master")
                flag.assert_called_once()
            image.write_bytes(b"new frame")
            with patch("builtins.print") as flag:
                check_for_blink(image, spec, "reference")
                flag.assert_called_once()

    def test_badge_stays_top_left_even_when_a_face_overlaps(self):
        args = cover.build_parser().parse_args(["--name", "test", "--title", "Royals",
                                                "--subtitle", "Lorde"])
        args.compact_credits = True
        args.brand_scale = .54
        for size in [(1920, 1080), (1440, 1080), (1080, 1440)]:
            with patch.object(cover, "layout_faces", return_value=[(50, 50, 140, 140)]), \
                    patch.object(cover, "paste_with_shadow", wraps=cover.paste_with_shadow) as paste:
                cover.compose(Image.new("RGB", size), args)
                _, badge, (x, y) = paste.call_args_list[0].args
                logo_width = round(size[0] * (.18 if size[0] < size[1] else .17))
                self.assertEqual(badge.width, round(logo_width * .231 / .284))
                self.assertEqual(x, 60 + (logo_width - badge.width) // 2)
                self.assertGreater(y, 34)

    def test_compact_medleys_preserve_song_metadata_and_two_song_titles(self):
        from workflow.live import package
        for title, expected in [("Nothing Even Matters / Brown Sugar / Lady", "Nothing Even Matters等串烧"),
                                ("Beautiful / Brave", "Beautiful / Brave")]:
            item = {"title": title}
            with patch.object(package, "cover_title", return_value=title):
                self.assertEqual(package.compact_cover_title(None, item), expected)
            self.assertEqual(item["title"], title)

    def test_optional_artist_and_event_before_language_tag(self):
        self.assertEqual(cover.cover_subtitle("Eminem · 中英字幕", "埃米纳姆", "奥斯卡2020"),
                         "埃米纳姆 Eminem·奥斯卡2020·中英字幕")
        self.assertEqual(cover.cover_subtitle("埃米纳姆 Eminem · 中英字幕", "埃米纳姆"),
                         "埃米纳姆 Eminem·中英字幕")

    def test_compact_ai_titles_and_independent_credits_fit_each_canvas(self):
        for width, height in ((1920, 1080), (1440, 1080), (1080, 1440)):
            for title in ("One", "Drunk in Love", "Beautiful / Brave", "Follow Your Arrow", "m.A.A.d city / Radioactive", "Try / Just Give Me a Reason"):
                with self.subTest(title=title, width=width):
                    layout = cover.compact_credit_layout(title, "歌手 · 2014格莱美", "cjk", width, height)
                    if title == "Try / Just Give Me a Reason" and width == 1080:
                        self.assertEqual([entry[0] for entry in layout[:-1]], title.split(" / "))
                    elif title != "Try / Just Give Me a Reason":
                        self.assertEqual([entry[0] for entry in layout[:-1]], [title])
                    heights = []
                    last_bottom = 0
                    for line, face, baseline, _, tracking in layout:
                        left, top, right, bottom = face.getbbox(line, anchor="ms")
                        self.assertLessEqual(cover.ink_width(line, face, tracking), width * .90)
                        self.assertGreater(baseline + top, last_bottom)
                        last_bottom = baseline + bottom
                        heights.append(bottom - top)
                    self.assertEqual(layout[-1][1].size, cover.cover_credit_font_size(width, height))
                    self.assertEqual(last_bottom, round(height * (.83 if width < height else .80)))

    def test_subtitle_size_does_not_depend_on_title_length(self):
        for size, expected in [((1920, 1080), 110), ((1440, 1080), 82), ((1080, 1440), 110)]:
            sizes = [cover.compact_credit_layout(t, "Lorde 现场", "cjk", *size)[-1][1].size
                     for t in ("One", "The Angel (North London Forever)", "Estoy Aquí / ¿Dónde Estás Corazón?")]
            self.assertEqual(sizes, [expected]*3)

    def test_single_line_repair_fits_title_without_changing_credit_font(self):
        for size in [(1440,1080),(1080,1440)]:
            normal=cover.compact_credit_layout('Sing for the Moment','Eminem 现场','cjk',*size)
            fixed=cover.compact_credit_layout('Sing for the Moment','Eminem 现场','cjk',*size,single_line_title=True)
            self.assertEqual([x[0] for x in fixed],['Sing for the Moment','Eminem 现场'])
            self.assertEqual(fixed[-1][1].size,normal[-1][1].size)
            self.assertLessEqual(cover.ink_width(fixed[0][0],fixed[0][1]),size[0]*.90)
            self.assertLessEqual(max(x[2]+x[1].getbbox(x[0],anchor='ms')[3] for x in fixed),size[1]*.85)

    def test_multiline_does_not_move_without_occlusion(self):
        report = {}
        layout = cover.compact_credit_layout("The Angel (North London Forever)",
                    "阿森纳队歌 Louis Dunford", "cjk", 1920, 1080, review=report)
        self.assertEqual(len(layout), 3)
        self.assertEqual(report['offset_px'], 0)
        self.assertEqual(report['reason'], 'default')

    def test_detector_coordinates_produce_json_safe_review_metadata(self):
        report = {}
        cover.compact_credit_layout('The Angel (North London Forever)', 'Louis Dunford',
            'cjk', 1920, 1080, faces=np.array([[900, 400, 100, 200]], dtype=np.float64),
            requested_offset=40, review=report)
        self.assertEqual(json.loads(json.dumps(report)), report)

    def test_multiline_moves_only_when_it_improves_protected_area(self):
        face = cover.font('sub', 70)
        placement = [('Lorde', face, 400, .035, 0)]
        top = 400+face.getbbox('Lorde', anchor='ms')[1]-13
        protected = [(950, top-2, 20, 14)]
        reports = []
        for lines in (1, 2):
            report = {}
            cover.position_credit_block(placement, 1920, 1080, lines,
                                         protected_boxes=protected, review=report)
            reports.append(report)
        self.assertGreater(reports[0]['offset_px'], 0)
        self.assertEqual(reports[0]['protected_overlap'], 0)
        self.assertGreater(reports[1]['offset_px'], 0)
        self.assertEqual(reports[1]['protected_overlap'], 0)

    def test_reviewed_shift_cannot_worsen_occlusion(self):
        face = cover.font('sub', 70)
        placement = [('Lorde', face, 400, .035, 0)]
        bottom = 400+face.getbbox('Lorde', anchor='ms')[3]+13
        report = {}
        cover.position_credit_block(placement, 1920, 1080, 2,
                    protected_boxes=[(950, bottom+2, 20, 40)], requested_offset=40, review=report)
        self.assertEqual(report['offset_px'], 0)
        self.assertEqual(report['reason'], 'offset_would_worsen_occlusion')

    def test_reviewed_shift_respects_platform_safe_area_and_is_bounded(self):
        for size in ((1920, 1080), (1440, 1080), (1080, 1440)):
            report = {}
            layout = cover.compact_credit_layout('The Angel (North London Forever)',
                'Louis Dunford', 'cjk', *size, requested_offset=10000, review=report)
            self.assertLessEqual(report['offset_px'], round(40*size[1]/1080))
            for text, face, baseline, stroke, _ in layout:
                pad = math.ceil(max(2, int(face.size*stroke))*6.1)
                self.assertLessEqual(baseline+face.getbbox(text, anchor='ms')[3]+pad,
                                     round(size[1]*.85))
            with self.assertRaises(ValueError):
                cover.compact_credit_layout('One', 'Lorde', 'cjk', *size, requested_offset=-20)

    def test_repair_layout_preserves_credit_size_and_clears_face_and_brand(self):
        report = {}
        cover.repair_credit_layout('A Long Song Title', 'Artist Name', 'cjk', 1440, 1080,
            faces=[(540, 220, 350, 295)], protected_boxes=[(48, 20, 280, 240)], review=report)
        self.assertEqual(report['protected_overlap'], 0)
        self.assertEqual(report['subtitle_font'], cover.cover_credit_font_size(1440, 1080))
        self.assertLessEqual(report['ink_bottom_px'], report['safe_bottom_px'])
        self.assertGreaterEqual(report['ink_bottom_px'], 600)

    def test_reviewed_static_artwork_can_keep_original_lettering_uncovered(self):
        args = cover.build_parser().parse_args([
            "--name", "test", "--title", "Falling", "--subtitle", "田柾国 Jung Kook 单曲",
        ])
        args.compact_credits = args.exact_subtitle = args.repair_credit_layout = True
        args.credit_bottom_fraction = .25
        args.credit_center_offset = 50
        args.credit_protected_boxes = [(336, 306, 760, 470)]
        with patch.object(cover, "layout_faces", return_value=[]), \
                patch.object(cover, "draw_text_tracked") as draw:
            cover.compose(Image.new("RGB", (1440, 1080)), args)
        self.assertEqual([call.args[1] for call in draw.call_args_list], [770, 770])
        self.assertEqual(args.credit_layout_review['protected_overlap'], 0)
        self.assertTrue(all(0 <= rect[1] < rect[3] < 306 for rect in args.credit_layout_review['ink_rects']))

    def test_long_medley_lead_keeps_its_own_width(self):
        title = "Does Anybody Really Know What Time It Is?"
        credit = "Beginnings 等串烧 · 芝加哥乐队 & 罗宾·西克 · 2014格莱美"
        for width, height in ((1920, 1080), (1440, 1080), (1080, 1440)):
            lines = cover.compact_credit_layout(title, credit, "cjk", width, height)
            widths = [cover.ink_width(text, face, tracking) for text, face, _, _, tracking in lines]
            self.assertEqual(" ".join(line[0] for line in lines[:-1]), title)
            self.assertGreater(max(widths[:-1]), width * .85)
            self.assertEqual(lines[-1][-1], 0)

    def test_credit_can_extend_past_a_short_title(self):
        for size in ((1920, 1080), (1440, 1080), (1080, 1440)):
            title, credit = cover.compact_credit_layout("TQG", "夏奇拉 Shakira · 马德里演唱会2026", "cjk", *size)
            self.assertGreater(cover.ink_width(*credit[:2]), cover.ink_width(*title[:2]))
            self.assertEqual(credit[-1], 0)

    def test_natural_layout_never_expands_character_spacing(self):
        for title in ("Stan", "The Real Slim Shady"):
            for size in ((1920, 1080), (1440, 1080)):
                with self.subTest(title=title, size=size):
                    args = cover.build_parser().parse_args([
                        "--name", "test", "--title", title, "--subtitle", "Eminem · 中英字幕",
                        "--artist-zh", "埃米纳姆", "--event", "奥斯卡2020",
                    ])
                    original = args.subtitle
                    with patch.object(cover, "draw_text_tracked") as draw:
                        cover.compose(Image.new("RGB", size), args)
                        cover.compose(Image.new("RGB", size), args)
                    self.assertEqual(args.subtitle, original)
                    self.assertEqual(args.sub_fit, "natural")
                    for call in draw.call_args_list:
                        text, font, tracking = call.args[3:6]
                        self.assertEqual(tracking, 0)
                        self.assertLessEqual(cover.ink_width(text, font), size[0] * 0.90)
                        self.assertEqual(text.count("奥斯卡2020"), 1)


if __name__ == "__main__":
    unittest.main()
