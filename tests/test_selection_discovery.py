from datetime import datetime
import importlib.util
import json
import random
import tempfile
import unittest
from pathlib import Path
from urllib.parse import urlparse

from unittest.mock import Mock

from workflow.selection_discovery import (
    SHANGHAI,
    RateLimitTriggered,
    approx_date_from_text,
    artist_popularity_tier,
    compute_next_run,
    count_chapters_from_html,
    day_converted_count,
    estimate_song_count,
    extract_channel_id,
    extract_third_party_artist,
    fetch_channel_rss_first,
    fetch_channel_via_api,
    fetch_playlist_rss,
    frame_motion_score,
    is_music_mv_or_live,
    is_static_image_video,
    is_third_party_music_performance,
    known_production_state,
    merge_discovery_snapshot,
    parse_iso_duration,
    parse_rss_dates,
    parse_rss_entries,
    parse_uploaded_videos,
    parse_views_count,
    virality_tier,
)

ROOT = Path(__file__).resolve().parents[1]


class SelectionDiscoveryTests(unittest.TestCase):
    def test_extract_channel_id_and_parse_rss_dates(self):
        html = '<link rel="canonical" href="https://www.youtube.com/channel/UCqECaJ8Gagnn7YCbPEzWH6g">'
        self.assertEqual(extract_channel_id(html), 'UCqECaJ8Gagnn7YCbPEzWH6g')

        xml = """<?xml version="1.0" encoding="UTF-8"?>
        <feed xmlns:yt="http://www.youtube.com/xml/schemas/2015" xmlns="http://www.w3.org/2005/Atom">
          <entry>
            <yt:videoId>9Fnn91hjFQE</yt:videoId>
            <title>Olivia Rodrigo - the cure</title>
            <published>2026-12-10T17:00:00+00:00</published>
          </entry>
        </feed>
        """
        self.assertEqual(parse_rss_dates(xml), {'9Fnn91hjFQE': '2026-12-10'})

    def test_parse_uploaded_videos_skips_upcoming_without_duration(self):
        payload = {
            'items': [
                {
                    'videoRenderer': {
                        'videoId': 'upcoming123',
                        'title': {'simpleText': 'Artist - Upcoming Premiere'},
                    }
                },
                {
                    'videoRenderer': {
                        'videoId': '9Fnn91hjFQE',
                        'title': {'simpleText': 'Olivia Rodrigo - the cure'},
                        'lengthText': {'simpleText': '5:07'},
                    }
                },
                {
                    'lockupViewModel': {
                        'contentType': 'LOCKUP_CONTENT_TYPE_VIDEO',
                        'contentId': 'mw3kSNIxjqo',
                        'metadata': {
                            'lockupMetadataViewModel': {
                                'title': {'content': 'Taylor Swift - Patient Zero'}
                            }
                        },
                        'contentImage': {
                            'thumbnailBadgeViewModel': {'text': '5:13'}
                        },
                    }
                },
            ]
        }
        videos = parse_uploaded_videos(payload)
        self.assertEqual([v['video_id'] for v in videos], ['9Fnn91hjFQE', 'mw3kSNIxjqo'])
        self.assertEqual(videos[0]['duration_seconds'], 307)
        self.assertEqual(videos[1]['duration_seconds'], 313)

    def test_parse_uploaded_videos_reads_lockup_accessibility_views(self):
        payload = {
            'items': [
                {
                    'lockupViewModel': {
                        'contentType': 'LOCKUP_CONTENT_TYPE_VIDEO',
                        'contentId': 'oliviaDean1',
                        'metadata': {
                            'lockupMetadataViewModel': {
                                'title': {'content': 'Olivia Dean: Tiny Desk Concert'},
                                'metadata': {
                                    'contentMetadataViewModel': {
                                        'metadataRows': [
                                            {'metadataParts': [{'text': {'content': '2.1M', 'accessibilityLabel': '2.1 million views'}}, {'text': {'content': '10h ago', 'accessibilityLabel': '10 hours ago'}}]}
                                        ]
                                    }
                                },
                            }
                        },
                        'contentImage': {'thumbnailBadgeViewModel': {'text': '21:35'}},
                    }
                }
            ]
        }
        videos = parse_uploaded_videos(payload)
        self.assertEqual(len(videos), 1)
        self.assertEqual(videos[0]['views'], 2_100_000)
        self.assertEqual(videos[0]['published_text'], '10 hours ago')

    def test_is_music_mv_or_live_filters_promos_sketches_and_non_concert_long_videos(self):
        rejected = [
            {'title': 'HKT48 20thシングル リリース決定！／HKT48[公式]', 'duration_seconds': 140, 'is_song': True},
            {'title': 'BTS WORLD TOUR Part 2 Sketch', 'duration_seconds': 2500, 'is_song': True},
            {'title': '「夏の後には」学生メイキング', 'duration_seconds': 271, 'is_song': True},
            {'title': 'HKT48と巡るツアー開催地ガイドin愛知！', 'duration_seconds': 991, 'is_song': True},
            {'title': 'Lorde - Shapeshifter (Visualiser)', 'duration_seconds': 258, 'is_song': True},
            {'title': 'Katy Perry - Cozy Little Christmas (Karaoke Version)', 'duration_seconds': 185, 'is_song': True},
            {'title': 'Loop Tour Diaries - Latin America (November & December 2026)', 'duration_seconds': 640, 'is_song': True},
            {'title': 'Taylor Swift - Song Name (Official Lyric Video)', 'duration_seconds': 215, 'is_song': True},
            {'title': 'Ariana Grande - Song Name (Official Audio)', 'duration_seconds': 205, 'is_song': True},
            {'title': 'Artist - Studio Diary Episode 1', 'duration_seconds': 240, 'is_song': True},
            {'title': 'Artist - Song (Sped Up)', 'duration_seconds': 180, 'is_song': True},
            {'title': 'Artist - Tour Rehearsal Soundcheck', 'duration_seconds': 240, 'is_song': True},
            {'title': 'FOMO', 'duration_seconds': 3596, 'is_song': True},
        ]
        for row in rejected:
            self.assertFalse(is_music_mv_or_live(row), row['title'])

        accepted = [
            {'title': 'Taylor Swift - Patient Zero (Official Music Video)', 'duration_seconds': 313, 'is_song': True},
            {'title': '【LIVE】「最高かよ」(Boosty ファンまつり2026)／HKT48[公式]', 'duration_seconds': 282, 'is_song': True},
            {'title': "BTS 'SWIM' Stage CAM @ iHeartRadio Music Festival 2026", 'duration_seconds': 190, 'is_song': True},
            {'title': 'Artist - Full Concert Live in London 2026', 'duration_seconds': 4800, 'is_song': True},
        ]
        for row in accepted:
            self.assertTrue(is_music_mv_or_live(row), row['title'])

    def test_third_party_performance_filter_and_artist_extraction(self):
        self.assertTrue(is_third_party_music_performance(
            {'title': 'Don Toliver: E85 (Live) - SNL', 'duration_seconds': 181, 'is_song': True},
            'late_night',
            handle='SaturdayNightLive',
        ))
        self.assertFalse(is_third_party_music_performance(
            {'title': 'Market Talk - SNL', 'duration_seconds': 260, 'is_song': True},
            'late_night',
            handle='SaturdayNightLive',
        ))
        self.assertFalse(is_third_party_music_performance(
            {'title': 'Weekend Update ft. Mikey Day - SNL', 'duration_seconds': 700, 'is_song': True},
            'late_night',
            handle='SaturdayNightLive',
        ))
        self.assertFalse(is_third_party_music_performance(
            {'title': 'Cynthia Erivo Talks Wicked | The Tonight Show', 'duration_seconds': 1346, 'is_song': True},
            'late_night',
        ))
        self.assertFalse(is_third_party_music_performance(
            {
                'title': "Colin Farrell's Friend Emma Was Upset That He Kept His Taylor Swift Music Video Cameo a Secret",
                'duration_seconds': 613,
                'is_song': True,
            },
            'late_night',
            handle='LateNightSeth',
        ))
        self.assertFalse(is_third_party_music_performance(
            {'title': 'Artist Performs "Song" | Late Night', 'duration_seconds': 620, 'is_song': True},
            'late_night',
            handle='LateNightSeth',
        ))
        self.assertTrue(is_third_party_music_performance(
            {'title': 'Olivia Rodrigo Performs "vampire" | The Tonight Show', 'duration_seconds': 245, 'is_song': True},
            'late_night',
            handle='fallontonight',
        ))
        self.assertFalse(is_third_party_music_performance(
            {'title': 'Legend of Live: Weezer | Billboard Live Music Summit 2026', 'duration_seconds': 900, 'is_song': True},
            'award',
        ))
        self.assertTrue(is_third_party_music_performance(
            {'title': 'LISA Performs "SaWaDiKa" | 2026 VMAs', 'duration_seconds': 228, 'is_song': True},
            'award',
        ))
        self.assertTrue(is_third_party_music_performance(
            {'title': '&TEAM Perform "Deer Hunter" Live At The Grammy Museum | Global Spin Live', 'duration_seconds': 202, 'is_song': True},
            'award',
        ))
        self.assertFalse(is_third_party_music_performance(
            {'title': 'Taylor Swift Wins Video of the Year | 2026 VMAs', 'duration_seconds': 159, 'is_song': True},
            'award',
        ))
        self.assertTrue(is_third_party_music_performance(
            {'title': 'Olivia Dean: Tiny Desk Concert', 'duration_seconds': 1295, 'is_song': True},
            'live_session',
        ))
        self.assertTrue(is_third_party_music_performance(
            {'title': 'Coldplay - Christmas Lights in the Radio 1 Live Lounge', 'duration_seconds': 249, 'is_song': True},
            'radio_live',
        ))
        self.assertEqual(extract_third_party_artist('Olivia Dean: Tiny Desk Concert', 'NPR Tiny Desk'), 'Olivia Dean')
        self.assertEqual(extract_third_party_artist('LISA Performs "SaWaDiKa" | 2026 VMAs', 'MTV'), 'LISA')
        self.assertEqual(extract_third_party_artist('&TEAM Perform "Deer Hunter" Live At The Grammy Museum', '格莱美'), '&TEAM')
        self.assertEqual(extract_third_party_artist('Paris Paloma Covers Bon Iver\'s "Hey, Ma" (Live)', '格莱美'), 'Paris Paloma')
        self.assertEqual(extract_third_party_artist('Madonna “Bring Your Love” ft. Sabrina Carpenter', 'MTV'), 'Madonna')
        self.assertEqual(extract_third_party_artist('T.I. – Let ‘Em Know', '鸡毛秀'), 'T.I.')
        self.assertEqual(artist_popularity_tier('Taylor Swift'), 3)
        self.assertEqual(artist_popularity_tier('Madonna', 'Madonna ft. Sabrina Carpenter'), 3)
        self.assertEqual(artist_popularity_tier('Olivia Dean'), 2)
        self.assertEqual(artist_popularity_tier('Jamie Miller'), 1)
        self.assertEqual(parse_views_count('240492'), 240492)
        self.assertEqual(parse_views_count('1.5M views'), 1_500_000)
        self.assertEqual(parse_views_count('48K views'), 48_000)
        self.assertIsNone(parse_views_count('feat. views'))
        self.assertIsNone(parse_views_count('... views'))
        self.assertEqual(virality_tier(240_492, '2026-12-10', reference_date='2026-12-11'), 3)
        self.assertEqual(virality_tier(200_000, '2026-11-15', reference_date='2026-12-11'), 2)
        self.assertEqual(virality_tier(12_000, '2026-11-15', reference_date='2026-12-11'), 1)

    def test_estimate_song_count_converts_concerts(self):
        single = {'title': 'Artist - Song (Official Music Video)', 'duration_seconds': 240}
        self.assertEqual(estimate_song_count(single), 1)
        concert = {'title': 'Artist - Full Concert Live 2026', 'duration_seconds': 4800}
        self.assertEqual(estimate_song_count(concert), 20)

        html = 'var ytInitialData = {"markers": [{"chapterRenderer": {}}, {"chapterRenderer": {}}, {"chapterRenderer": {}}, {"chapterRenderer": {}}]};'
        self.assertEqual(count_chapters_from_html(html), 4)

    def test_known_production_state_collects_queues_and_concerts(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ext = base / 'ext'
            (ext / 'selection-downloads' / '_queue').mkdir(parents=True)
            (ext / 'selection-downloads' / '_queue' / 'queue.json').write_text(
                json.dumps({'items': [{'video_id': 'queueVid001', 'artist': 'Adele', 'title': 'Hello'}]})
            )
            (ext / 'concert-downloads' / 'show' / '_queue').mkdir(parents=True)
            (ext / 'concert-downloads' / 'show' / '_queue' / 'queue.json').write_text(
                json.dumps({'items': [{'video_id': 'concertQ002', 'artist': 'Adele', 'title': 'Set Fire'}]})
            )
            (base / 'external_storage.json').write_text(json.dumps({'root': str(ext)}))
            (base / 'web').mkdir()
            (base / 'web' / 'selection-library.json').write_text(json.dumps({'artists': []}))
            concerts = base / 'concerts'
            sdir = concerts / 'my_show' / 'songs' / '01_song'
            sdir.mkdir(parents=True)
            (sdir / 'song.json').write_text(
                json.dumps({'artist': 'Adele', 'title': 'Rolling in the Deep', 'url': 'https://youtu.be/prodVid0003'})
            )
            (concerts / 'my_show' / 'concert.json').write_text(
                json.dumps({'artist': 'Shakira', 'date': '2026-10-03'})
            )
            (concerts / 'my_show' / 'setlist.json').write_text(
                json.dumps({'items': [{'name': '29_te_dejo_madrid', 'title': 'Te dejo Madrid', 'kind': 'song'}]})
            )
            finished_dir = concerts / 'my_show' / 'songs' / '29_te_dejo_madrid' / 'products'
            finished_dir.mkdir(parents=True)
            (finished_dir / 'bilibili-4k60.mp4').write_bytes(b'ok')

            ids, keys, concert_keys = known_production_state(
                root=base,
                concerts_dir=concerts,
                cache_path=base / 'cache.json',
            )
            self.assertIn('queueVid001', ids)
            self.assertIn('concertQ002', ids)
            self.assertIn('prodVid0003', ids)
            self.assertIn(('adele', 'rolling in the deep'), keys)
            self.assertIn(('shakira', 'te dejo madrid', '2026'), concert_keys)

    def test_merge_discovery_snapshot_deduplicates_seen_ids_and_counts_concerts(self):
        existing = {
            'seen_video_ids': ['archived001', 'prev1111111'],
            'days': [
                {
                    'date': '2026-12-10',
                    'count': 1,
                    'items': [
                        {
                            'video_id': 'prev1111111',
                            'artist': 'Adele',
                            'artist_id': 'adele',
                            'title': 'Old Discovery',
                            'url': 'https://www.youtube.com/watch?v=prev1111111',
                            'duration': '4:00',
                            'duration_seconds': 240,
                            'song_count': 1,
                            'published_date': '2026-12-09',
                        }
                    ],
                }
            ],
        }
        new_items = [
            {
                'video_id': 'archived001',
                'artist': 'Adele',
                'artist_id': 'adele',
                'title': 'Archived Discovery',
                'url': 'https://www.youtube.com/watch?v=archived001',
                'duration': '4:00',
                'duration_seconds': 240,
                'song_count': 1,
                'published_date': '2026-12-10',
            },
            {
                'video_id': 'known111111',
                'artist': 'Taylor Swift',
                'artist_id': 'TaylorSwift',
                'title': 'Already Known',
                'url': 'https://www.youtube.com/watch?v=known111111',
                'duration': '3:30',
                'duration_seconds': 210,
                'song_count': 1,
                'published_date': '2026-12-10',
            },
            {
                'video_id': 'concert2222',
                'artist': 'Ariana Grande',
                'artist_id': 'ArianaGrande',
                'title': 'Ariana Grande - Full Concert Live 2026',
                'url': 'https://www.youtube.com/watch?v=concert2222',
                'duration': '1:20:00',
                'duration_seconds': 4800,
                'song_count': 20,
                'published_date': '2026-12-11',
            },
        ]
        merged = merge_discovery_snapshot(
            existing,
            new_items + [
                {
                    'video_id': 'shakiraDup1',
                    'artist': 'Shakira',
                    'artist_id': 'Shakira',
                    'source': '官方频道',
                    'title': 'Shakira & Dani Martin - Te Dejo Madrid (Live from LMYNL World Tour)',
                    'url': 'https://www.youtube.com/watch?v=shakiraDup1',
                    'duration': '4:01',
                    'duration_seconds': 241,
                    'song_count': 1,
                    'published_date': '2026-10-14',
                }
            ],
            discovery_date='2026-12-11',
            known_ids={'known111111'},
            concert_song_keys={('shakira', 'te dejo madrid', '2026')},
            updated_at='2026-12-11T10:15:00+08:00',
        )
        self.assertEqual([d['date'] for d in merged['days']], ['2026-12-11', '2026-12-10'])
        self.assertEqual([i['video_id'] for i in merged['days'][0]['items']], ['concert2222'])
        self.assertEqual(merged['days'][0]['count'], 20)
        self.assertEqual(day_converted_count(merged['days'][0]['items']), 20)
        self.assertIn('archived001', merged['seen_video_ids'])
        self.assertIn('concert2222', merged['seen_video_ids'])

        # Rolling update: an already-discovered 1-star item surges to 3-star viral without duplicating.
        rolled = merge_discovery_snapshot(
            {
                'seen_video_ids': ['surge000001'],
                'days': [
                    {
                        'date': '2026-12-11 11:05',
                        'count': 1,
                        'items': [
                            {
                                'video_id': 'surge000001',
                                'artist': 'Taylor Swift',
                                'artist_id': 'TaylorSwift',
                                'source': '官方频道',
                                'popularity': 3,
                                'virality': 1,
                                'views': 8_000,
                                'title': 'Taylor Swift - New Song',
                                'url': 'https://www.youtube.com/watch?v=surge000001',
                                'duration': '3:30',
                                'duration_seconds': 210,
                                'song_count': 1,
                                'published_date': '2026-12-11',
                            }
                        ],
                    }
                ],
            },
            [],
            discovery_date='2026-12-11 16:15',
            known_ids=set(),
            refresh_stats={'surge000001': 350_000},
            updated_at='2026-12-11T16:15:00+08:00',
        )
        self.assertEqual(len(rolled['days']), 1)
        self.assertEqual(rolled['days'][0]['date'], '2026-12-11 16:15')
        item = rolled['days'][0]['items'][0]
        self.assertEqual(item['views'], 350_000)
        self.assertEqual(item['virality'], 3)
        self.assertEqual(item['virality_prev'], 1)
        self.assertEqual(item['virality_upgraded_at'], '2026-12-11T16:15:00+08:00')

    def test_compute_next_run_stays_within_2_to_3_hours_and_8_per_day_with_backoff(self):
        rng = random.Random(42)
        now = datetime(2026, 12, 11, 10, 0, 0, tzinfo=SHANGHAI)
        nxt = compute_next_run(now, {'2026-12-11': ['a']}, rng=rng)
        hours = (nxt - now).total_seconds() / 3600
        self.assertGreaterEqual(hours, 2.0)
        self.assertLessEqual(hours, 3.0)

        nxt_capped = compute_next_run(now, {'2026-12-11': [str(i) for i in range(8)]}, rng=rng)
        self.assertEqual(nxt_capped.date().isoformat(), '2026-12-12')

        # Rate-limit backoff escalates 6h -> 12h -> 24h
        nxt_b1 = compute_next_run(now, {}, rng=rng, backoff_level=1)
        self.assertGreaterEqual((nxt_b1 - now).total_seconds() / 3600, 6.0)
        nxt_b2 = compute_next_run(now, {}, rng=rng, backoff_level=2)
        self.assertGreaterEqual((nxt_b2 - now).total_seconds() / 3600, 12.0)
        nxt_b3 = compute_next_run(now, {}, rng=rng, backoff_level=3)
        self.assertGreaterEqual((nxt_b3 - now).total_seconds() / 3600, 24.0)

        self.assertEqual(approx_date_from_text('3 days ago', now=now), '2026-12-08')
        self.assertEqual(approx_date_from_text('2 weeks ago', now=now), '2026-11-27')

    def test_rss_first_skips_channel_page_on_304_or_seen_only(self):
        session = Mock()
        session.get.return_value = Mock(status_code=304, ok=False, headers={})
        cache = {'adele': {'channel_id': 'UCsRM0YB_dabtEPGPTKo-gcw', 'etag': '"abc"'}}
        items, stats = fetch_channel_rss_first(
            session,
            ('adele', 'Adele'),
            channel_cache=cache,
            source_label='官方频道',
            channel_kind='official',
            cached_dates={},
            cutoff_date='2026-09-01',
            days=90,
            known_ids=set(),
            seen_ids=set(),
        )
        self.assertEqual(items, [])
        self.assertEqual(stats, {})
        self.assertEqual(session.get.call_count, 1)
        self.assertEqual(session.get.call_args.kwargs['headers']['If-None-Match'], '"abc"')

        # 429 triggers RateLimitTriggered immediately without retrying
        session.get.return_value = Mock(status_code=429, ok=False, headers={})
        with self.assertRaises(RateLimitTriggered):
            fetch_channel_rss_first(
                session,
                ('adele', 'Adele'),
                channel_cache=cache,
                source_label='官方频道',
                channel_kind='official',
                cached_dates={},
                cutoff_date='2026-09-01',
                days=90,
                known_ids=set(),
                seen_ids=set(),
            )

    def test_official_youtube_api_path_and_iso_duration(self):
        self.assertEqual(parse_iso_duration('PT4M33S'), ('4:33', 273))
        self.assertEqual(parse_iso_duration('PT1H02M05S'), ('1:02:05', 3725))

        session = Mock()
        session.get.side_effect = [
            Mock(
                status_code=200,
                json=lambda: {
                    'items': [
                        {
                            'contentDetails': {'videoId': 'newApiVid01', 'videoPublishedAt': '2026-12-10T12:00:00Z'},
                            'snippet': {'title': 'Adele - Hello (Live 2026)'},
                        }
                    ]
                },
            ),
            Mock(
                status_code=200,
                json=lambda: {
                    'items': [
                        {
                            'id': 'newApiVid01',
                            'contentDetails': {'duration': 'PT5M10S'},
                            'snippet': {'title': 'Adele - Hello (Live 2026)'},
                        }
                    ]
                },
            ),
        ]
        found = fetch_channel_via_api(
            session,
            'fake-key',
            ('adele', 'Adele'),
            channel_id='UCsRM0YB_dabtEPGPTKo-gcw',
            source_label='官方频道',
            channel_kind='official',
            cutoff_date='2026-09-01',
        )
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]['duration'], '5:10')
        self.assertEqual(found[0]['published_date'], '2026-12-10')

    def test_web_index_exposes_discovery_tab_and_script(self):
        html = (ROOT / 'web' / 'index.html').read_text()
        self.assertIn('data-flow="discovery"', html)
        self.assertIn('新品发现流', html)
        self.assertIn('id="discovery-flow"', html)
        self.assertIn('discovery-flow.js', html)

    def test_rss_description_and_session_artist_extraction(self):
        atom_xml = """<?xml version="1.0" encoding="UTF-8"?>
        <feed xmlns:yt="http://www.youtube.com/xml/schemas/2015"
              xmlns:media="http://search.yahoo.com/mrss/"
              xmlns="http://www.w3.org/2005/Atom">
          <entry>
            <yt:videoId>fallonMusic1</yt:videoId>
            <title>Chappell Roan: Good Luck, Babe!</title>
            <link rel="alternate" href="https://www.youtube.com/watch?v=fallonMusic1"/>
            <published>2026-12-12T05:00:00+00:00</published>
            <media:group>
              <media:description>Musical guest Chappell Roan performs "Good Luck, Babe!" for The Tonight Show.</media:description>
              <media:community><media:statistics views="420000"/></media:community>
            </media:group>
          </entry>
          <entry>
            <yt:videoId>fallonTalk1</yt:videoId>
            <title>Chappell Roan Talks Tour Logistics</title>
            <link rel="alternate" href="https://www.youtube.com/watch?v=fallonTalk1"/>
            <published>2026-12-12T04:00:00+00:00</published>
            <media:group>
              <media:description>Chappell Roan talks about her new album and opening monologue jokes.</media:description>
            </media:group>
          </entry>
        </feed>
        """
        entries = parse_rss_entries(atom_xml)
        self.assertEqual(len(entries), 2)
        self.assertIn('Musical guest Chappell Roan', entries[0]['description'])

        music_video = {'title': 'Chappell Roan: Good Luck, Babe!', 'duration_seconds': 230, 'is_song': True}
        talk_video = {'title': 'Chappell Roan: New Tour', 'duration_seconds': 240, 'is_song': True}
        self.assertTrue(
            is_third_party_music_performance(
                music_video,
                'late_night',
                handle='fallontonight',
                description=entries[0]['description'],
            )
        )
        self.assertFalse(
            is_third_party_music_performance(
                talk_video,
                'late_night',
                handle='fallontonight',
                description=entries[1]['description'],
            )
        )

        self.assertEqual(extract_third_party_artist('Ado - 唱 / THE FIRST TAKE', 'THE FIRST TAKE'), 'Ado')
        self.assertEqual(extract_third_party_artist('Billie Eilish - BIRDS OF A FEATHER | A COLORS SHOW', 'COLORS'), 'Billie Eilish')
        self.assertEqual(extract_third_party_artist('Fontaines D.C. - Starburster (Live on KEXP)', 'KEXP'), 'Fontaines D.C.')

    def test_fetch_playlist_rss_filters_known_and_cutoff(self):
        playlist_xml = """<?xml version="1.0" encoding="UTF-8"?>
        <feed xmlns:yt="http://www.youtube.com/xml/schemas/2015"
              xmlns:media="http://search.yahoo.com/mrss/"
              xmlns="http://www.w3.org/2005/Atom">
          <entry>
            <yt:videoId>kellyNew1234</yt:videoId>
            <title>Kelly Clarkson Covers 'Cruel Summer' | Kellyoke</title>
            <link rel="alternate" href="https://www.youtube.com/watch?v=kellyNew1234"/>
            <published>2026-12-12T15:00:00+00:00</published>
            <media:group>
              <media:community><media:statistics views="85000"/></media:community>
            </media:group>
          </entry>
          <entry>
            <yt:videoId>kellyKnown12</yt:videoId>
            <title>Kelly Clarkson Covers 'Flowers' | Kellyoke</title>
            <link rel="alternate" href="https://www.youtube.com/watch?v=kellyKnown12"/>
            <published>2026-12-11T15:00:00+00:00</published>
          </entry>
        </feed>
        """
        resp = Mock(status_code=200, ok=True, text=playlist_xml, headers={'ETag': '"pl-1"'})
        session = Mock()
        session.get.return_value = resp
        cache = {}
        items, stats = fetch_playlist_rss(
            session,
            'PLxLsLcpMLqyS2aB60aeg64rW580tASOof',
            handle='kellyclarksonshow',
            source_label='Kellyoke',
            channel_kind='music',
            channel_cache=cache,
            cutoff_date='2026-12-01',
            known_ids={'kellyKnown12'},
            seen_ids=set(),
        )
        self.assertEqual([i['video_id'] for i in items], ['kellyNew1234'])
        self.assertEqual(items[0]['source'], 'Kellyoke')
        self.assertEqual(stats.get('kellyNew1234'), 85000)
        self.assertEqual(cache['playlist:PLxLsLcpMLqyS2aB60aeg64rW580tASOof']['etag'], '"pl-1"')

    def test_static_image_video_detection_rejects_frozen_frames_and_keeps_motion(self):
        import io
        from PIL import Image

        def jpeg_bytes(color):
            buf = io.BytesIO()
            Image.new('RGB', (120, 90), color).save(buf, format='JPEG')
            return buf.getvalue()

        static_payload = jpeg_bytes((20, 20, 20))
        static_session = Mock()
        static_session.get.return_value = Mock(ok=True, content=static_payload)
        self.assertLess(frame_motion_score(static_session, 'staticVid01'), 1.0)
        self.assertTrue(is_static_image_video(static_session, 'staticVid01'))

        dynamic_session = Mock()
        dynamic_session.get.side_effect = [
            Mock(ok=True, content=jpeg_bytes((10, 10, 10))),
            Mock(ok=True, content=jpeg_bytes((180, 120, 60))),
            Mock(ok=True, content=jpeg_bytes((40, 200, 150))),
        ]
        self.assertFalse(is_static_image_video(dynamic_session, 'dynamicVid1'))

        broken_session = Mock()
        broken_session.get.return_value = Mock(ok=False, content=b'')
        self.assertFalse(is_static_image_video(broken_session, 'brokenVid01'))


@unittest.skipUnless(importlib.util.find_spec('playwright'), 'Playwright is required for browser regression checks')
class DiscoveryBrowserTests(unittest.TestCase):
    def test_discovery_tab_renders_two_sidebars_duration_and_converted_count(self):
        from playwright.sync_api import sync_playwright

        sample = {
            'updated_at': '2026-12-11T10:15:00+08:00',
            'days': [
                {
                    'date': '2026-12-11 10:15',
                    'updated_at': '2026-12-11T10:15:00+08:00',
                    'count': 6,
                    'tier_counts': {'3': 1, '2': 5, '1': 0},
                    'items': [
                        {
                            'video_id': '9Fnn91hjFQE',
                            'artist': 'Olivia Rodrigo',
                            'artist_id': 'OliviaRodrigo',
                            'source': '官方频道',
                            'popularity': 3,
                            'virality': 3,
                            'views': 240492,
                            'title': 'Olivia Rodrigo - the cure (Live)',
                            'url': 'https://www.youtube.com/watch?v=9Fnn91hjFQE',
                            'duration': '5:07',
                            'duration_seconds': 307,
                            'song_count': 1,
                            'published_date': '2026-12-10',
                        },
                        {
                            'video_id': 'mw3kSNIxjqo',
                            'artist': 'Olivia Dean',
                            'artist_id': 'nprmusic',
                            'source': 'NPR Tiny Desk',
                            'popularity': 2,
                            'virality': 2,
                            'views': 180000,
                            'title': 'Olivia Dean: Tiny Desk Concert',
                            'url': 'https://www.youtube.com/watch?v=mw3kSNIxjqo',
                            'duration': '21:35',
                            'duration_seconds': 1295,
                            'song_count': 5,
                            'published_date': '2026-12-10',
                        },
                    ],
                },
                {
                    'date': '2026-12-10',
                    'count': 1,
                    'items': [
                        {
                            'video_id': 'hX9S94XsySk',
                            'artist': 'The Weeknd',
                            'artist_id': 'TheWeeknd',
                            'title': 'The Weeknd - Hong Kong',
                            'url': 'https://www.youtube.com/watch?v=hX9S94XsySk',
                            'duration': '3:43',
                            'duration_seconds': 223,
                            'song_count': 1,
                            'published_date': '2026-11-12',
                        }
                    ],
                },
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
                    if url.path == '/selection-discovery.json':
                        route.fulfill(body=json.dumps(sample), content_type='application/json')
                        return
                    if url.path.startswith('/api/'):
                        route.fulfill(json={})
                        return
                    if url.hostname in {'www.youtube.com', 'i.ytimg.com'}:
                        route.fulfill(status=200, body='', content_type='text/html')
                        return
                    path = ROOT / 'web' / (url.path.lstrip('/') or 'index.html')
                    if path.is_file():
                        route.fulfill(path=str(path))
                    else:
                        route.abort()

                page.route('**/*', respond)
                try:
                    page.goto('http://discovery.test/?flow=discovery', wait_until='domcontentloaded')
                    page.wait_for_selector('.discovery-date-btn', timeout=5000)
                    self.assertEqual(page.locator('.discovery-date-btn').count(), 2)
                    self.assertIn('2026-12-11 10:15', page.locator('.discovery-date-btn').nth(0).inner_text())
                    self.assertIn('6 条', page.locator('.discovery-date-btn').nth(0).inner_text())
                    self.assertEqual(page.locator('.discovery-filter-row .discovery-tier-filter').count(), 2)
                    self.assertIn('★★★ 1', page.locator('.discovery-date-tiers').nth(0).inner_text())
                    self.assertIn('★★ 5', page.locator('.discovery-date-tiers').nth(0).inner_text())
                    # Defaults to 3-star popularity filter on initial open.
                    self.assertEqual(page.locator('.discovery-tier-btn[data-tier="3"]').get_attribute('aria-pressed'), 'true')
                    self.assertEqual(page.locator('.discovery-item').count(), 1)
                    page.locator('.discovery-tier-btn[data-tier="all"]').click()
                    self.assertEqual(page.locator('.discovery-item').count(), 2)
                    cols = page.evaluate('getComputedStyle(document.querySelector(".discovery-items")).gridTemplateColumns.split(" ").length')
                    self.assertEqual(cols, 8)
                    self.assertEqual(page.locator('.discovery-item-duration').nth(0).inner_text(), '5:07')
                    self.assertIn('5首', page.locator('.discovery-item-duration').nth(1).inner_text())
                    self.assertEqual(page.locator('.discovery-item-source').nth(0).inner_text(), '官方频道')
                    self.assertEqual(page.locator('.discovery-item-source').nth(1).inner_text(), 'NPR Tiny Desk')
                    self.assertIn('★★★', page.locator('.discovery-item .discovery-stars').nth(0).inner_text())
                    self.assertIn('★★★', page.locator('.discovery-item .discovery-viral').nth(0).inner_text())

                    page.locator('.discovery-viral-btn[data-viral="2"]').click()
                    self.assertEqual(page.locator('.discovery-item').count(), 1)
                    page.locator('.discovery-viral-btn[data-viral="all"]').click()
                    self.assertEqual(page.locator('.discovery-item').count(), 2)

                    self.assertEqual(page.locator('.discovery-item').nth(0).locator('.discovery-copy-btn').count(), 2)
                    self.assertIn('复制标题', page.locator('.discovery-item').nth(0).inner_text())
                    self.assertIn('复制 YouTube Link', page.locator('.discovery-item').nth(0).inner_text())
                    self.assertIn('Olivia Rodrigo', page.locator('.discovery-item').nth(0).inner_text())
                    self.assertIn('2026-12-10', page.locator('.discovery-item').nth(0).inner_text())
                    self.assertEqual(
                        page.locator('.discovery-item-link').nth(0).get_attribute('href'),
                        'https://www.youtube.com/watch?v=9Fnn91hjFQE',
                    )
                    page.locator('.discovery-item-play').nth(0).click()
                    self.assertIn('9Fnn91hjFQE', page.locator('.discovery-preview-frame').get_attribute('src'))
                    page.locator('.discovery-preview-dialog button:has-text("关闭")').click()

                    page.locator('.discovery-date-btn').nth(1).click()
                    self.assertEqual(page.locator('.discovery-item').count(), 1)
                    self.assertIn('The Weeknd', page.locator('.discovery-item').nth(0).inner_text())
                finally:
                    context.close()
            finally:
                browser.close()


    def test_matches_covered_concert_live_dedups_published_concerts_and_grammys(self):
        from workflow.selection_discovery import matches_covered_concert_live

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            concerts = root / 'concerts'
            # 1. Ariana Grande 2026 published full concert
            ari = concerts / 'ariana_eternal_sunshine_tour_2026'
            (ari / 'songs' / '21_hate_that_i_made_you_love_me' / 'post').mkdir(parents=True)
            (ari / 'concert.json').write_text(json.dumps({
                'artist': 'Ariana Grande', 'date': '2026-12-12', 'title': '永恒阳光巡演'
            }))
            (ari / 'setlist.json').write_text(json.dumps({
                'items': [
                    {'name': '01_yes_and', 'title': 'yes, and?', 'kind': 'song'},
                    {'name': '21_hate_that_i_made_you_love_me', 'title': 'hate that i made you love me', 'kind': 'song'},
                ]
            }))
            (ari / 'songs' / '21_hate_that_i_made_you_love_me' / 'post' / 'publish.json').write_text(
                json.dumps({'bvid': 'BV1TEST0001'})
            )

            # 2. Grammys 2025 Various Artists published concert
            g25 = concerts / 'grammys_2025'
            (g25 / 'songs' / '10_oscar_winning_tears' / 'post').mkdir(parents=True)
            (g25 / 'concert.json').write_text(json.dumps({
                'artist': 'Various Artists', 'date': '2025-02-02', 'title': '2025第67届格莱美'
            }))
            (g25 / 'setlist.json').write_text(json.dumps({
                'items': [
                    {'name': '03_espresso', 'artist': 'Sabrina Carpenter', 'title': 'Espresso / Please Please Please', 'kind': 'song'},
                    {'name': '10_oscar_winning_tears', 'artist': 'RAYE', 'title': 'Oscar Winning Tears', 'kind': 'song'},
                ]
            }))
            (g25 / 'songs' / '10_oscar_winning_tears' / 'post' / 'publish.json').write_text(
                json.dumps({'bvid': 'BV1TEST0002'})
            )

            _, _, concert_song_keys = known_production_state(
                root=root, concerts_dir=concerts, cache_path=root / 'cache.json'
            )

            # Covered concert live clip -> DEDUPED
            self.assertTrue(matches_covered_concert_live({
                'artist': 'Ariana Grande',
                'title': 'Ariana Grande - hate that i made you love me (live from the eternal sunshine tour)',
                'published_date': '2026-12-12',
            }, concert_song_keys))
            # Even another track from same already-covered concert (01_yes_and) -> DEDUPED
            self.assertTrue(matches_covered_concert_live({
                'artist': 'Ariana Grande',
                'title': 'Ariana Grande - yes, and? (live from the eternal sunshine tour)',
                'published_date': '2026-12-12',
            }, concert_song_keys))
            # Grammys 2025 Various Artists track + medley split -> DEDUPED
            self.assertTrue(matches_covered_concert_live({
                'artist': 'RAYE',
                'title': 'RAYE - Oscar Winning Tears. (Live at the 2025 GRAMMY Awards)',
                'published_date': '2025-02-05',
            }, concert_song_keys))
            self.assertTrue(matches_covered_concert_live({
                'artist': 'Sabrina Carpenter',
                'title': 'Sabrina Carpenter Performs "Please Please Please" | 2025 GRAMMYs',
                'published_date': '2025-02-04',
            }, concert_song_keys))
            # Studio MV of same song -> NOT deduped
            self.assertFalse(matches_covered_concert_live({
                'artist': 'Ariana Grande',
                'title': 'Ariana Grande - hate that i made you love me (Official Music Video)',
                'published_date': '2026-12-12',
            }, concert_song_keys))
            # Different year live -> NOT deduped
            self.assertFalse(matches_covered_concert_live({
                'artist': 'RAYE',
                'title': 'RAYE - Oscar Winning Tears (Live at Royal Albert Hall 2023)',
                'published_date': '2023-10-10',
            }, concert_song_keys))

            # merge_discovery_snapshot prunes stale covered live items too
            existing = {
                'days': [{
                    'date': '2026-12-12',
                    'items': [
                        {'video_id': 'y5gs4QjmWYg', 'artist': 'Ariana Grande', 'title': 'Ariana Grande - hate that i made you love me (live from the eternal sunshine tour)', 'published_date': '2026-12-12'},
                        {'video_id': 'keepMV12345', 'artist': 'Ariana Grande', 'title': 'Ariana Grande - supernatural (Official Music Video)', 'published_date': '2026-12-12'},
                    ],
                }],
                'seen_video_ids': ['y5gs4QjmWYg', 'keepMV12345'],
            }
            merged = merge_discovery_snapshot(
                existing, [], discovery_date='2026-12-20 10:00',
                known_ids=set(), concert_song_keys=concert_song_keys,
                updated_at='2026-12-20T10:00:00+08:00',
            )
            remaining_ids = [it['video_id'] for d in merged['days'] for it in d['items']]
            self.assertEqual(remaining_ids, ['keepMV12345'])


if __name__ == '__main__':
    unittest.main()
