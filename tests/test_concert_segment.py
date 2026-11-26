import unittest

import numpy as np

from workflow.live import segment as S


def scores(rows):
    """rows: 每个窗口 {歌序号: 分数}，其他歌 40 分。"""
    K = max(k for r in rows for k in r) + 1
    out = np.full((len(rows), K), 40.0, np.float32)
    for i, r in enumerate(rows):
        for k, v in r.items():
            out[i, k] = v
    return out


class OrderDpTests(unittest.TestCase):
    def test_noisy_live_song_stays_in_song(self):
        # 现场识别好坏交替：90 / 55 交替的窗口仍然整段归这首，不掉进空档
        rows = [{0: 95}] * 5 + [{1: 90}, {1: 55}, {1: 58}, {1: 92}, {1: 55}, {1: 60}, {1: 88}] + [{2: 95}] * 5
        path = S.order_dp(scores(rows))
        self.assertTrue(all(p == 3 for p in path[5:12]), path)

    def test_talk_between_songs_goes_to_gap(self):
        rows = [{0: 95}] * 6 + [{}] * 8 + [{1: 95}] * 6
        path = S.order_dp(scores(rows))
        self.assertTrue(all(p == 2 for p in path[7:13]), path)

    def test_skipping_song_needs_strong_evidence(self):
        # 第 1 首没唱：后面一首要有足够多的证据（≈ 45 s）才跳过；证据少就留在原状态
        # 没唱的那首最多借道一个窗口，分数不到 TRIM，不会生成歌词核心
        short = S.order_dp(scores([{0: 95}] * 6 + [{2: 95}] * 6))
        self.assertLessEqual(int((short == 3).sum()), 1)
        long = S.order_dp(scores([{0: 95}] * 6 + [{2: 95}] * 25))
        self.assertEqual(set(long[8:]), {5})

    def test_repeat_song_split_at_pause(self):
        songs = [{"name": "a"}, {"name": "b"}]
        lyrics = {"a": ["same words here again"], "b": ["same words here again"]}
        path = np.array([1, 1, 1, 1, 1, 1])
        T0 = np.array([0.0, 3, 6, 60, 63, 66])
        S.split_repeats(path, songs, lyrics, T0)
        self.assertEqual(path.tolist(), [1, 1, 1, 3, 3, 3])


class GapPartTests(unittest.TestCase):
    def test_parts_follow_sound_labels(self):
        L = np.array([1] * 10 + [2] * 10 + [0] * 20)   # 讲话 10 s，欢呼 10 s，音乐 20 s
        parts = S.gap_parts(L, 0.0, 40.0, [(2.0, "hello"), (30.0, "la")])
        self.assertEqual([p["kind"] for p in parts], ["讲话", "欢呼", "音乐"])
        self.assertEqual(parts[0]["text"], "hello")


class BoundaryTests(unittest.TestCase):
    def test_song_is_music_run_plus_cheer_and_talk_goes_to_next(self):
        from workflow.live.music_edges import boundaries
        # 0–100 音乐（第一首），100–110 欢呼，110–140 讲话，140–250 音乐（第二首）
        L = np.array([0] * 100 + [2] * 10 + [1] * 30 + [0] * 110)
        C = [{"name": "a", "title": "A", "a": 10, "b": 90}, {"name": "b", "title": "B", "a": 150, "b": 240}]
        r = boundaries(L, C)
        self.assertEqual((r[0]["start"], r[0]["end"]), (0.0, 110.0))
        self.assertEqual(r[1]["start"], 110.0)      # 讲话 30 s 当开场白
        self.assertEqual(r[1]["end"], 250.0)

    def test_tape_between_keeps_narration_out(self):
        from workflow.live.music_edges import boundaries
        L = np.array([0] * 100 + [1] * 30 + [3] * 10 + [0] * 110)
        C = [{"name": "a", "title": "A", "a": 10, "b": 90}, {"name": "b", "title": "B", "a": 150, "b": 240}]
        r = boundaries(L, C, tape_before={"b"})
        self.assertEqual(r[1]["start"], 140.0)

    def test_seamless_cut_in_middle(self):
        from workflow.live.music_edges import boundaries
        L = np.zeros(200, int)
        C = [{"name": "a", "title": "A", "a": 10, "b": 90}, {"name": "b", "title": "B", "a": 110, "b": 190}]
        r = boundaries(L, C)
        self.assertEqual(r[0]["end"], 100.0)
        self.assertTrue(r[1].get("confirm"))


if __name__ == "__main__":
    unittest.main()


class SpeechRebaseTests(unittest.TestCase):
    def test_review_moves_with_new_slice_and_drops_outside_speech(self):
        from workflow.live.speech_revision import rebase_review
        review = {"slice": [1000.0, 1100.0], "replace_display_ms": [20000, 90000], "keep_until_ms": {"10000": 15000},
                  "spans": [[{"start": 1010000, "end": 1012000, "text": "in", "zh": "里"}],
                            [{"start": 1090000, "end": 1095000, "text": "out", "zh": "外"}]]}
        out, dropped = rebase_review(review, [990.0, 1060.0])   # 新起点早 10 s、终点提前
        self.assertEqual(out["slice"], [990.0, 1060.0])
        self.assertEqual(out["replace_display_ms"], [30000])     # 20000 + 10000；90000 + 10000 超出新长度 70000
        self.assertEqual(out["keep_until_ms"], {"20000": 25000})
        self.assertEqual([q["text"] for span in out["spans"] for q in span], ["in"])
        self.assertEqual(dropped, ["out"])
