from pathlib import Path
from urllib.parse import urlparse
import json
import tempfile
import unittest
from unittest.mock import Mock

from workflow.billboard_tracker import (
    aggregate_periods,
    build_weekly_charts,
    track_billboard,
)

ROOT = Path(__file__).resolve().parents[1]


class BillboardTrackerTests(unittest.TestCase):
    def test_build_weekly_charts_and_deltas(self):
        weeks = [
            {
                'date': '2026-12-12',
                'data': [
                    {'song': 'Hello', 'artist': 'Adele', 'this_week': 1, 'last_week': 3, 'peak_position': 1, 'weeks_on_chart': 10},
                    {'song': 'Brand New', 'artist': 'Bruno Mars', 'this_week': 2, 'last_week': None, 'peak_position': 2, 'weeks_on_chart': 1},
                ],
            }
        ]

        def enrich(artist, song):
            if artist == 'Adele':
                return 3, ('in_library', None)
            return 3, ('discovered', {'video_id': 'vid123', 'url': 'https://www.youtube.com/watch?v=vid123'})

        weekly = build_weekly_charts(weeks, enrich_fn=enrich)
        self.assertEqual(len(weekly), 1)
        self.assertEqual(weekly[0]['id'], '2026-12-12')
        self.assertEqual(weekly[0]['tier_counts'], {'3': 2, '2': 0, '1': 0})

        first, second = weekly[0]['items']
        self.assertEqual(first['rank'], 1)
        self.assertEqual(first['delta'], 2)
        self.assertFalse(first['is_new'])
        self.assertEqual(first['library_status'], 'in_library')

        self.assertEqual(second['rank'], 2)
        self.assertIsNone(second['delta'])
        self.assertTrue(second['is_new'])
        self.assertEqual(second['library_status'], 'discovered')
        self.assertEqual(second['video_id'], 'vid123')

    def test_aggregate_periods_monthly_and_yearly(self):
        weeks = [
            {
                'date': '2026-12-12',
                'data': [
                    {'song': 'Track A', 'artist': 'Taylor Swift', 'this_week': 1, 'last_week': 2, 'peak_position': 1, 'weeks_on_chart': 5},
                    {'song': 'Track B', 'artist': 'Indigo Artist', 'this_week': 4, 'last_week': 3, 'peak_position': 3, 'weeks_on_chart': 5},
                ],
            },
            {
                'date': '2026-12-05',
                'data': [
                    {'song': 'Track A', 'artist': 'Taylor Swift', 'this_week': 2, 'last_week': 1, 'peak_position': 1, 'weeks_on_chart': 4},
                    {'song': 'Track B', 'artist': 'Indigo Artist', 'this_week': 3, 'last_week': 2, 'peak_position': 3, 'weeks_on_chart': 4},
                ],
            },
            {
                'date': '2026-11-28',
                'data': [
                    {'song': 'Track B', 'artist': 'Indigo Artist', 'this_week': 1, 'last_week': 1, 'peak_position': 1, 'weeks_on_chart': 3},
                    {'song': 'Track A', 'artist': 'Taylor Swift', 'this_week': 5, 'last_week': 5, 'peak_position': 5, 'weeks_on_chart': 3},
                ],
            },
        ]

        def enrich(artist, song):
            return (3 if 'Taylor' in artist else 1), ('missing', None)

        monthly = aggregate_periods(
            weeks,
            key_fn=lambda d: d[:7],
            label_fn=lambda k, wd: f'{k}（{len(wd)}周）',
            enrich_fn=enrich,
        )
        self.assertEqual([m['id'] for m in monthly], ['2026-12', '2026-11'])
        dec = monthly[0]
        self.assertEqual(dec['weeks_count'], 2)
        self.assertEqual(dec['label'], '2026-12（2周）')
        # Track A scored (100 + 99) = 199 in Dec, jumped from #2 in Nov -> delta +1
        self.assertEqual(dec['items'][0]['song'], 'Track A')
        self.assertEqual(dec['items'][0]['score'], 199)
        self.assertEqual(dec['items'][0]['delta'], 1)
        # Track B dropped from #1 in Nov to #2 in Dec -> delta -1
        self.assertEqual(dec['items'][1]['song'], 'Track B')
        self.assertEqual(dec['items'][1]['delta'], -1)

        yearly = aggregate_periods(
            weeks,
            key_fn=lambda d: d[:4],
            label_fn=lambda k, wd: f'{k} 累计（截至 {wd[-1]}）',
            enrich_fn=enrich,
        )
        self.assertEqual(len(yearly), 1)
        self.assertEqual(yearly[0]['id'], '2026')
        self.assertEqual(yearly[0]['weeks_count'], 3)
        # Over 3 weeks: Track A = 100+99+96 = 295, Track B = 97+98+100 = 295; tie breaks on peak (#1 each) then song name ('Track A')
        self.assertEqual(yearly[0]['items'][0]['score'], 295)

    def test_track_billboard_writes_output_with_mocked_weeks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            discovery_path = root / 'selection-discovery.json'
            discovery_path.write_text(
                json.dumps({
                    'days': [
                        {
                            'date': '2026-12-12 10:00',
                            'items': [
                                {
                                    'video_id': 'disc123',
                                    'artist': 'Olivia Rodrigo',
                                    'title': 'Olivia Rodrigo - vampire',
                                    'url': 'https://www.youtube.com/watch?v=disc123',
                                }
                            ],
                        }
                    ]
                })
            )
            out_path = root / 'billboard-tracker.json'
            weeks = [
                {
                    'date': '2026-12-12',
                    'data': [
                        {'song': 'vampire', 'artist': 'Olivia Rodrigo', 'this_week': 1, 'last_week': 2, 'peak_position': 1, 'weeks_on_chart': 5},
                        {'song': 'Unknown Song', 'artist': 'Newcomer', 'this_week': 2, 'last_week': None, 'peak_position': 2, 'weeks_on_chart': 1},
                    ],
                }
            ]
            snapshot = track_billboard(
                output=out_path,
                cache_path=root / 'cache.json',
                discovery_path=discovery_path,
                weeks=weeks,
            )
            self.assertTrue(out_path.exists())
            self.assertEqual(snapshot['latest_week'], '2026-12-12')
            self.assertEqual(len(snapshot['weekly']), 1)
            self.assertEqual(len(snapshot['monthly']), 1)
            self.assertEqual(len(snapshot['yearly']), 1)
            self.assertIn(snapshot['weekly'][0]['items'][0]['library_status'], {'discovered', 'in_library'})

    def test_browser_billboard_flow_switches_units_and_filters(self):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest('playwright is not installed')

        sample = {
            'updated_at': '2026-12-13T10:00:00+08:00',
            'chart': 'Billboard Hot 100',
            'latest_week': '2026-12-12',
            'weekly': [
                {
                    'id': '2026-12-12',
                    'label': '2026-12-12',
                    'weeks_count': 1,
                    'count': 2,
                    'tier_counts': {'3': 1, '2': 0, '1': 1},
                    'items': [
                        {
                            'rank': 1,
                            'last_week': 3,
                            'delta': 2,
                            'is_new': False,
                            'peak_position': 1,
                            'weeks_on_chart': 12,
                            'song': 'Die With A Smile',
                            'artist': 'Lady Gaga & Bruno Mars',
                            'popularity': 3,
                            'library_status': 'discovered',
                            'video_id': 'kPa7bsKwL-c',
                            'url': 'https://www.youtube.com/watch?v=kPa7bsKwL-c',
                        },
                        {
                            'rank': 2,
                            'last_week': None,
                            'delta': None,
                            'is_new': True,
                            'peak_position': 2,
                            'weeks_on_chart': 1,
                            'song': 'Fresh Track',
                            'artist': 'Local Opener',
                            'popularity': 1,
                            'library_status': 'missing',
                        },
                    ],
                }
            ],
            'monthly': [
                {
                    'id': '2026-12',
                    'label': '2026-12（2周）',
                    'weeks_count': 2,
                    'latest_week': '2026-12-12',
                    'count': 1,
                    'tier_counts': {'3': 1, '2': 0, '1': 0},
                    'items': [
                        {
                            'rank': 1,
                            'last_week': 2,
                            'delta': 1,
                            'is_new': False,
                            'score': 199,
                            'peak_position': 1,
                            'weeks_in_period': 2,
                            'weeks_on_chart': 12,
                            'song': 'Die With A Smile',
                            'artist': 'Lady Gaga & Bruno Mars',
                            'popularity': 3,
                            'library_status': 'discovered',
                            'url': 'https://www.youtube.com/watch?v=kPa7bsKwL-c',
                        }
                    ],
                }
            ],
            'yearly': [
                {
                    'id': '2026',
                    'label': '2026 实时累计（截至 2026-12-12）',
                    'weeks_count': 50,
                    'latest_week': '2026-12-12',
                    'count': 1,
                    'tier_counts': {'3': 1, '2': 0, '1': 0},
                    'items': [
                        {
                            'rank': 1,
                            'last_week': None,
                            'delta': None,
                            'is_new': True,
                            'score': 4850,
                            'peak_position': 1,
                            'weeks_in_period': 50,
                            'weeks_on_chart': 50,
                            'song': 'Annual Anthem',
                            'artist': 'Adele',
                            'popularity': 3,
                            'library_status': 'in_library',
                        }
                    ],
                }
            ],
        }

        with sync_playwright() as playwright:
            try:
                browser = playwright.chromium.launch(channel='chrome')
            except Exception as error:
                self.skipTest(str(error))
            try:
                context = browser.new_context()
                page = context.new_page()
                page.set_viewport_size({'width': 1600, 'height': 960})

                def respond(route):
                    url = urlparse(route.request.url)
                    if url.path == '/billboard-tracker.json':
                        route.fulfill(body=json.dumps(sample), content_type='application/json')
                        return
                    if url.path.startswith('/api/'):
                        route.fulfill(json={})
                        return
                    path = ROOT / 'web' / (url.path.lstrip('/') or 'index.html')
                    if path.is_file():
                        route.fulfill(path=str(path))
                    else:
                        route.abort()

                page.route('**/*', respond)
                try:
                    page.goto('http://billboard.test/?flow=billboard', wait_until='domcontentloaded')
                    page.wait_for_selector('.billboard-row', timeout=5000)
                    self.assertEqual(page.locator('.billboard-row').count(), 2)
                    self.assertIn('Die With A Smile', page.locator('.billboard-row').nth(0).inner_text())
                    self.assertIn('▲ +2', page.locator('.billboard-row').nth(0).inner_text())
                    self.assertIn('NEW', page.locator('.billboard-row').nth(1).inner_text())
                    self.assertIn('未收录', page.locator('.billboard-row').nth(1).inner_text())

                    # Filter by missing status
                    page.locator('[data-bb-status="missing"]').click()
                    self.assertEqual(page.locator('.billboard-row').count(), 1)
                    self.assertIn('Fresh Track', page.locator('.billboard-row').nth(0).inner_text())
                    page.locator('[data-bb-status="all"]').click()
                    self.assertEqual(page.locator('.billboard-row').count(), 2)

                    # Switch to monthly unit
                    page.locator('.billboard-unit-btn[data-unit="monthly"]').click()
                    self.assertIn('2026-12（2周）', page.locator('.billboard-period-btn').nth(0).inner_text())
                    self.assertIn('累计分 199', page.locator('.billboard-row').nth(0).inner_text())

                    # Switch to yearly unit
                    page.locator('.billboard-unit-btn[data-unit="yearly"]').click()
                    self.assertIn('Annual Anthem', page.locator('.billboard-row').nth(0).inner_text())
                    self.assertIn('曲库已有', page.locator('.billboard-row').nth(0).inner_text())
                finally:
                    context.close()
            finally:
                browser.close()


if __name__ == '__main__':
    unittest.main()
