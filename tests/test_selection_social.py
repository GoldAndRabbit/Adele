import json
import unittest
from unittest.mock import Mock, patch

from workflow import selection_social as social


class SelectionSocialTests(unittest.TestCase):
    def test_counts_keep_public_rounding(self):
        self.assertEqual(social.compact_count('63.5M subscribers'), 63500000)
        self.assertEqual(social.compact_count('272M Followers'), 272000000)
        self.assertEqual(social.compact_count('55K Followers'), 55000)
        self.assertEqual(social.compact_count('1,234 followers'), 1234)

    def test_youtube_uses_channel_header(self):
        page = 'var ytInitialData = ' + json.dumps({
            'header': {'metadata': {'content': '5.2M subscribers'}},
            'contents': {'content': '999M subscribers'}})
        self.assertEqual(social.youtube_count(page), 5200000)

    def test_instagram_uses_profile_description(self):
        page = '<meta property="og:description" content="272M Followers, 0 Following - Taylor Swift (&#064;taylorswift)">'
        self.assertEqual(social.instagram_count(page), 272000000)

    def test_unavailable_is_not_zero(self):
        response = Mock(text='Sign in to continue')
        with patch.object(social.requests, 'get', return_value=response):
            row = social.fetch('instagram', 'https://www.instagram.com/example/')
        self.assertIsNone(row['count'])
        self.assertEqual(row['status'], 'unavailable')
        self.assertIn('checked_at', row)


if __name__ == '__main__':
    unittest.main()
