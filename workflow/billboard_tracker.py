"""Track Billboard Hot 100 dynamically across weekly, monthly, and yearly units.

Run: .venv/bin/python -m workflow.billboard_tracker
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime
import json
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

from workflow.live.paths import ROOT, read_json
from workflow.selection_discovery import (
    artist_popularity_tier,
    known_production_state,
    normalize_live_song_key,
    normalize_work_key,
)

SHANGHAI = ZoneInfo('Asia/Shanghai')
RECENT_URL = 'https://raw.githubusercontent.com/mhollingshead/billboard-hot-100/main/recent.json'
ALL_URL = 'https://raw.githubusercontent.com/mhollingshead/billboard-hot-100/main/all.json'
OUTPUT = ROOT / 'web' / 'billboard-tracker.json'
CACHE_PATH = ROOT / 'work' / 'billboard_tracker' / 'weeks_cache.json'
MIN_HISTORY_DATE = '2024-01-01'


def _save_json(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + '\n')
    tmp.replace(path)


def fetch_weeks(*, cache_path=CACHE_PATH, min_date=MIN_HISTORY_DATE, session=None):
    """Fetch recent Billboard Hot 100 weeks using incremental local caching."""
    session = session or requests.Session()
    cached = read_json(cache_path, {})
    weeks_by_date = dict(cached.get('weeks', {})) if isinstance(cached, dict) else {}

    recent_resp = session.get(RECENT_URL, timeout=20)
    recent_resp.raise_for_status()
    recent = recent_resp.json()
    latest_date = recent.get('date') or ''
    if latest_date and latest_date >= min_date and isinstance(recent.get('data'), list):
        weeks_by_date[latest_date] = recent['data']

    # Backfill full window from all.json when local history is sparse.
    if len(weeks_by_date) < 12 or (latest_date and any(d not in weeks_by_date for d in [latest_date])):
        all_resp = session.get(ALL_URL, timeout=45)
        all_resp.raise_for_status()
        for entry in all_resp.json():
            date = entry.get('date') or ''
            if date >= min_date and isinstance(entry.get('data'), list):
                weeks_by_date[date] = entry['data']

    if cache_path is not None:
        _save_json(cache_path, {'updated_at': datetime.now(SHANGHAI).isoformat(timespec='seconds'), 'weeks': weeks_by_date})

    return [
        {'date': date, 'data': weeks_by_date[date]}
        for date in sorted(weeks_by_date, reverse=True)
        if date >= min_date
    ]


def _discovery_lookup(discovery_path):
    data = read_json(discovery_path, {'days': []})
    by_work = {}
    by_song = {}
    for day in data.get('days', []):
        for item in day.get('items', []):
            work = normalize_work_key(item.get('artist'), item.get('title'))
            if work and work not in by_work:
                by_work[work] = item
            live_key = normalize_live_song_key(item.get('artist'), item.get('title'), '')
            if live_key and (live_key[0], live_key[1]) not in by_song:
                by_song[(live_key[0], live_key[1])] = item
    return by_work, by_song


def _match_status(artist, song, *, known_keys, concert_keys, disc_by_work, disc_by_song):
    work = normalize_work_key(artist, song)
    if work and work in known_keys:
        return 'in_library', None
    if work and any((work[0], work[1], yr) in concert_keys for yr in ('2026', '2025', '2024', '2023')):
        return 'in_library', None
    if work and work in disc_by_work:
        return 'discovered', disc_by_work[work]
    if work and work in disc_by_song:
        return 'discovered', disc_by_song[work]
    return 'missing', None


def _enrich_row(base, *, artist, song, popularity, status_info):
    status, disc_item = status_info
    row = {
        **base,
        'song': song,
        'artist': artist,
        'popularity': popularity,
        'library_status': status,
    }
    if disc_item:
        row['video_id'] = disc_item.get('video_id')
        row['url'] = disc_item.get('url')
    return row


def build_weekly_charts(weeks, *, enrich_fn, limit_periods=24):
    periods = []
    for week in weeks[:limit_periods]:
        date = week['date']
        items = []
        tier_counts = {'3': 0, '2': 0, '1': 0}
        for row in week.get('data', []):
            rank = int(row['this_week'])
            last_week = row.get('last_week')
            delta = (int(last_week) - rank) if last_week is not None else None
            is_new = last_week is None and int(row.get('weeks_on_chart') or 1) == 1
            pop, status_info = enrich_fn(row['artist'], row['song'])
            tier_counts[str(pop)] += 1
            items.append(
                _enrich_row(
                    {
                        'rank': rank,
                        'last_week': last_week,
                        'delta': delta,
                        'is_new': is_new,
                        'peak_position': int(row.get('peak_position') or rank),
                        'weeks_on_chart': int(row.get('weeks_on_chart') or 1),
                    },
                    artist=row['artist'],
                    song=row['song'],
                    popularity=pop,
                    status_info=status_info,
                )
            )
        periods.append({
            'id': date,
            'label': date,
            'weeks_count': 1,
            'count': len(items),
            'tier_counts': tier_counts,
            'items': items,
        })
    return periods


def aggregate_periods(weeks, *, key_fn, label_fn, enrich_fn, limit_periods=18, top_n=100):
    """Aggregate weekly charts into monthly or yearly rankings using inverse-rank points."""
    grouped = defaultdict(list)
    for week in weeks:
        grouped[key_fn(week['date'])].append(week)

    ordered_keys = sorted(grouped.keys(), reverse=True)
    # Build chronological rank maps first so each period knows previous period's rank.
    raw_rankings = {}
    for period_key in sorted(grouped.keys()):
        buckets = {}
        period_weeks = sorted(grouped[period_key], key=lambda w: w['date'])
        for week in period_weeks:
            for row in week.get('data', []):
                work = normalize_work_key(row['artist'], row['song']) or (row['artist'].casefold(), row['song'].casefold())
                rank = int(row['this_week'])
                points = max(1, 101 - rank)
                slot = buckets.setdefault(
                    work,
                    {
                        'song': row['song'],
                        'artist': row['artist'],
                        'score': 0,
                        'peak_position': rank,
                        'weeks_in_period': 0,
                        'weeks_on_chart': int(row.get('weeks_on_chart') or 1),
                    },
                )
                slot['song'] = row['song']
                slot['artist'] = row['artist']
                slot['score'] += points
                slot['peak_position'] = min(slot['peak_position'], rank)
                slot['weeks_in_period'] += 1
                slot['weeks_on_chart'] = max(slot['weeks_on_chart'], int(row.get('weeks_on_chart') or 1))
        ranked = sorted(
            buckets.items(),
            key=lambda pair: (-pair[1]['score'], pair[1]['peak_position'], -pair[1]['weeks_in_period'], pair[1]['song']),
        )[:top_n]
        raw_rankings[period_key] = (len(period_weeks), [w['date'] for w in period_weeks], ranked)

    chronological = sorted(grouped.keys())
    periods = []
    for period_key in ordered_keys[:limit_periods]:
        idx = chronological.index(period_key)
        prev_ranks = {}
        if idx > 0:
            prev_key = chronological[idx - 1]
            prev_ranks = {work: pos for pos, (work, _) in enumerate(raw_rankings[prev_key][2], 1)}

        weeks_count, week_dates, ranked = raw_rankings[period_key]
        items = []
        tier_counts = {'3': 0, '2': 0, '1': 0}
        for rank, (work, stats) in enumerate(ranked, 1):
            last_rank = prev_ranks.get(work)
            delta = (last_rank - rank) if last_rank is not None else None
            pop, status_info = enrich_fn(stats['artist'], stats['song'])
            tier_counts[str(pop)] += 1
            items.append(
                _enrich_row(
                    {
                        'rank': rank,
                        'last_week': last_rank,
                        'delta': delta,
                        'is_new': last_rank is None and idx > 0,
                        'score': stats['score'],
                        'peak_position': stats['peak_position'],
                        'weeks_in_period': stats['weeks_in_period'],
                        'weeks_on_chart': stats['weeks_on_chart'],
                    },
                    artist=stats['artist'],
                    song=stats['song'],
                    popularity=pop,
                    status_info=status_info,
                )
            )
        periods.append({
            'id': period_key,
            'label': label_fn(period_key, week_dates),
            'weeks_count': weeks_count,
            'latest_week': week_dates[-1] if week_dates else '',
            'count': len(items),
            'tier_counts': tier_counts,
            'items': items,
        })
    return periods


def track_billboard(*, output=OUTPUT, cache_path=CACHE_PATH, discovery_path=ROOT / 'web' / 'selection-discovery.json', dry_run=False, weeks=None):
    now = datetime.now(SHANGHAI)
    weeks = weeks if weeks is not None else fetch_weeks(cache_path=cache_path)
    _, known_keys, concert_keys = known_production_state()
    disc_by_work, disc_by_song = _discovery_lookup(discovery_path)

    def enrich(artist, song):
        pop = artist_popularity_tier(artist, song)
        status_info = _match_status(
            artist,
            song,
            known_keys=known_keys,
            concert_keys=concert_keys,
            disc_by_work=disc_by_work,
            disc_by_song=disc_by_song,
        )
        return pop, status_info

    current_year = str(now.year)
    weekly = build_weekly_charts(weeks, enrich_fn=enrich, limit_periods=24)
    monthly = aggregate_periods(
        weeks,
        key_fn=lambda d: d[:7],
        label_fn=lambda k, wd: f'{k}（{len(wd)}周）',
        enrich_fn=enrich,
        limit_periods=18,
    )
    yearly = aggregate_periods(
        weeks,
        key_fn=lambda d: d[:4],
        label_fn=lambda k, wd: f'{k} 实时累计（截至 {wd[-1]}）' if k == current_year else f'{k} 年度（{len(wd)}周）',
        enrich_fn=enrich,
        limit_periods=6,
    )

    payload = {
        'updated_at': now.isoformat(timespec='seconds'),
        'chart': 'Billboard Hot 100',
        'latest_week': weeks[0]['date'] if weeks else '',
        'weekly': weekly,
        'monthly': monthly,
        'yearly': yearly,
    }
    if not dry_run:
        _save_json(output, payload)
    return payload


def main(argv=None):
    parser = argparse.ArgumentParser(description='Track Billboard Hot 100 across weekly, monthly, and yearly views.')
    parser.add_argument('--output', type=Path, default=OUTPUT)
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args(argv)
    payload = track_billboard(output=args.output, dry_run=args.dry_run)
    print(
        f"Billboard Hot 100 latest {payload['latest_week']}: "
        f"{len(payload['weekly'])} weeks, {len(payload['monthly'])} months, {len(payload['yearly'])} years"
    )


if __name__ == '__main__':
    main()
