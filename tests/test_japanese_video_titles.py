import unittest

from workflow.get_ytb_lyrics_from_link import identify_song


class JapaneseVideoTitleTests(unittest.TestCase):
    def test_official_artist_suffix_is_not_the_song(self):
        for song in ('メロンジュース', '12秒', '桜、みんなで食べた'):
            self.assertEqual(identify_song({'title': f'【MV full】{song} / HKT48[公式]',
                                            'artist': 'HKT48'}), (song, 'HKT48'))

    def test_artist_first_and_version_labels_are_preserved(self):
        self.assertEqual(identify_song({'title': 'Adele - Hello (Acoustic)', 'artist': 'Adele'}),
                         ('Hello (Acoustic)', 'Adele'))

    def test_japanese_quotes_and_unspaced_slash(self):
        for title in ('【MV full】「突然 Do love me!」/ HKT48[公式]',
                      '【MV full】「突然 Do love me!」／HKT48[公式]'):
            self.assertEqual(identify_song({'title': title, 'artist': 'HKT48'}),
                             ('突然 Do love me!', 'HKT48'))
