"""多遍互证：只有一遍听到、而且被别的遍反驳的词串不进对齐；别的遍只是没听到的（轻声、观众合唱）保留。"""
import contextlib
import io
import unittest

from workflow.song import listen as L


def words(src, seg, items):
    return [{"w": w, "s": s, "e": e, "src": src, "seg": list(seg)} for w, s, e in items]


def steady(src, seg, text, start, step=0.5, length=0.4):
    return words(src, seg, [(w, start + i * step, start + i * step + length) for i, w in enumerate(text.split())])


def run(reads):
    with contextlib.redirect_stdout(io.StringIO()):
        return L.drop_uncorroborated(reads)


class CorroborationTests(unittest.TestCase):
    def test_squeezed_early_echo_is_dropped(self):
        # 第 1 遍把后面的句子提前吐出、每个词 40 ms；别的遍这时只听到拖长的 without me
        lone = words(1, (0, 50), [(w, 25.4 + i * 0.04, 25.44 + i * 0.04) for i, w in
                                  enumerate("he's long gone when he's next to".split())])
        reads = [lone + steady(1, (0, 50), "later words here now", 40),
                 steady(2, (0, 38), "without me without me", 24.8, step=1.0, length=0.9),
                 steady(3, (0, 56), "without me without me", 24.8, step=1.0, length=0.9),
                 steady(4, (10, 40), "without me without me", 24.8, step=1.0, length=0.9)]
        out = run(reads)
        self.assertFalse([w for w in out[0] if 25 <= w["s"] <= 26])
        self.assertEqual(len(out[1]), 4)

    def test_lyrics_heard_by_others_elsewhere_are_dropped(self):
        # 不压扁，但这几句别的遍 12 s 后才听到：第 1 遍把真歌词放错了时间
        line = "and I realize the blame is on"
        reads = [steady(1, (0, 50), line, 26.2, step=0.2, length=0.15),
                 steady(2, (0, 38), "without me", 26.0, step=1.0, length=0.9) + steady(2, (0, 38), line, 38.5),
                 steady(3, (0, 56), "without me", 26.0, step=1.0, length=0.9) + steady(3, (0, 56), line, 38.5),
                 steady(4, (10, 45), "without me", 26.0, step=1.0, length=0.9) + steady(4, (10, 45), line, 38.5)]
        out = run(reads)
        self.assertFalse([w for w in out[0] if 26 <= w["s"] <= 28])

    def test_different_content_heard_by_others_is_dropped(self):
        reads = [steady(1, (0, 56), "cause we're reckless we'll take this way too far", 51.4, step=0.3, length=0.25),
                 steady(2, (38, 76), "grab your passport and my hand I can make", 50.4, step=0.4, length=0.35),
                 steady(3, (30, 60), "grab your passport and my hand I can make", 50.4, step=0.4, length=0.35),
                 steady(4, (40, 90), "grab your passport and my hand I can make", 50.4, step=0.4, length=0.35)]
        out = run(reads)
        self.assertEqual(out[0], [])
        self.assertEqual([len(ws) for ws in out[1:]], [9, 9, 9])

    def test_only_pass_hearing_soft_singing_is_kept(self):
        # 观众合唱 / 轻声：别的遍这时什么都没听到，不是被反驳
        reads = [steady(1, (0, 60), "you betrayed me and I know you'll never feel sorry", 42.0, step=0.8, length=0.6),
                 steady(2, (30, 70), "I should stop", 38.6),
                 steady(3, (30, 85), "I should have known", 38.6),
                 steady(4, (25, 70), "it sure as hell", 38.6)]
        out = run(reads)
        self.assertEqual(len(out[0]), 10)

    def test_corroborated_words_are_kept(self):
        line = "nice to meet you where you been"
        reads = [steady(src, seg, line, 16.0) for src, seg in ((1, (0, 50)), (2, (0, 38)), (3, (0, 56)))]
        self.assertEqual([len(ws) for ws in run(reads)], [7, 7, 7])

    def test_identical_audio_segments_do_not_vouch_for_each_other(self):
        # 同一段音频识别几次结果一样，不算几遍互相印证：它们和覆盖这段的另外两遍对不上，一起去掉
        lone = [w for i in (102, 202) for w in steady(i, (24.7, 37.0), "places I'd never been so you put",
                                                       29.7, step=0.03, length=0.03)]
        reads = [lone[:7], lone[7:],
                 steady(2, (0, 38), "without me", 29.7, step=1.0, length=0.9),
                 steady(3, (0, 56), "without me", 29.7, step=1.0, length=0.9)]
        out = run(reads)
        self.assertEqual(out[0], [])
        self.assertEqual(out[1], [])

    def test_too_few_witnesses_keep_normal_timing(self):
        # 只有一遍覆盖时，别的反驳要靠多数，不够就保留
        reads = [steady(1, (0, 50), "only this pass covers here today", 10.0),
                 steady(2, (0, 38), "something else entirely now", 10.0)]
        self.assertEqual(len(run(reads)[0]), 6)

    def test_squeezed_run_is_dropped_with_a_single_covering_pass(self):
        # 时间被压扁是这一遍自己的特征（Gaga Monster 3:41 的 5 个词挤在 0.45 s 里），一个覆盖的遍没听到就够
        lone = words(1, (0, 50), [(w, 21.6 + i * 0.05, 21.65 + i * 0.05) for i, w in
                                  enumerate("instead he's the monster in my bed".split())])
        reads = [lone, steady(3, (0, 56), "wanna talk to her", 21.0, step=0.7, length=0.6)]
        self.assertEqual(run(reads)[0], [])
        self.assertEqual(len(run(reads)[1]), 4)


class RepetitiveChorusTests(unittest.TestCase):
    def test_hook_heard_elsewhere_is_kept_while_others_are_silent(self):
        # 副歌反复：这几句别的遍在 ±20 s 别处听到，但这时别的遍什么都没听到（观众合唱），不能凭「别处听到」去掉
        hook = "good luck babe you'd have to stop the world"
        reads = [steady(1, (0, 60), hook, 27.0, step=0.8, length=0.6),
                 steady(2, (0, 50), hook, 10.0) + steady(2, (0, 50), "oh", 44.0),
                 steady(3, (10, 56), hook, 10.0) + steady(3, (10, 56), "oh", 44.0)]
        self.assertEqual(len(run(reads)[0]), 9)


if __name__ == "__main__":
    unittest.main()


class SingleWitnessTests(unittest.TestCase):
    def test_passes_near_their_audio_end_still_corroborate_each_other(self):
        # 第 2、3 遍的音频段在 275 s 结束，273.8 s 离段尾不到 1.5 s，不算覆盖；但它们都听到了，不能被唯一覆盖的第 1 遍否决
        phrase = "kissing in my car again"
        quick = lambda src, seg: words(src, seg, [(w, 273.8 + i * 0.05, 273.85 + i * 0.05) for i, w in enumerate(phrase.split())])
        reads = [steady(1, (200, 280), "oh darling", 273.5, step=0.6, length=0.5),
                 quick(2, (230, 275)), quick(3, (225, 275))]
        out = run(reads)
        self.assertEqual([len(ws) for ws in out], [2, 5, 5])
