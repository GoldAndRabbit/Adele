"""Derive platform previews from one approved text-free AI master.

Run: python -m workflow.ai_cover concert_slug song_name /path/to/master.png
"""
import argparse
import hashlib
import shutil
import tempfile
import textwrap
from pathlib import Path

from PIL import Image, ImageOps
from workflow.templates import BILI_COVER_SIZES
from workflow.delivery_bundle import sync_cover_release
from workflow.cover_brand import BRAND_LAYOUT, has_left_brand
from workflow import make_cover
from workflow.live.package import compact_cover_title, cover_title, subtitle_line
from workflow.live.paths import Concert, read_json, write_json
from workflow.vertical_cover import cover_image, wide_cover, header_labels
from workflow.templates import COVER_CREDIT_LAYOUT_VERSION


CREDIT_LAYOUT_VERSION = COVER_CREDIT_LAYOUT_VERSION


def credit_layout_version(ratio):
    return CREDIT_LAYOUT_VERSION


def reviewed_revision(directory):
    """The active release owns its four individually reviewed crops."""
    masters = read_json(directory / 'masters.json', [])
    if not masters or not masters[0].get('review_hash'):
        return None
    master = masters[0]
    rows = [r for r in read_json(directory / 'variants.json', []) if r['master'] == master['file'] and (r['platform'], r['ratio']) in BILI_COVER_SIZES]
    formats = set(BILI_COVER_SIZES)
    if (len(rows) != len(formats) or {(r['platform'], r['ratio']) for r in rows} != formats
            or not all((directory / r['file']).is_file() for r in [master, *rows])):
        raise ValueError(f'视觉复核版本文件缺失，请从该曲复核记录重新发布：{directory}')
    if any(row.get('brand_layout') != BRAND_LAYOUT for row in rows):
        for row in rows:
            with Image.open(directory / row['file']) as rendered:
                if not has_left_brand(rendered):
                    raise ValueError(f'已复核封面的台标位置需要修复：{row["file"]}')
    return master, rows


def artwork_cover(concert, item, master, size):
    """Full-bleed artwork with title, bilingual artist and event credit."""
    canvas = ImageOps.fit(Image.open(master).convert('RGB'), size,
                          method=Image.Resampling.LANCZOS).convert('RGBA')
    width, height = size
    title = cover_title(concert, item)
    labels = header_labels(concert, item)
    artist = labels['zh'] + ' / ' + labels['en']
    title_lines = textwrap.wrap(title, width=30, break_long_words=False) if len(title) > 35 else [title]
    title_key = make_cover.cover_title_font_key(title,
        'cjk_sc' if any('\u3400' <= char <= '\u9fff' for char in title) else 'cjk')
    title_font = min((make_cover.fit_width(line, title_key, int(width * .87), int(width * (.085 if len(title_lines)>1 else .12)))
                      for line in title_lines), key=lambda font: font.size)
    artist_font = make_cover.fit_width(artist, 'sub', int(width * .88), int(width * .04))
    event_font = make_cover.fit_width(labels['event'], 'sub', int(width * .88), int(width * .037))
    for index, line in enumerate(title_lines):
        baseline = height * .82 - (len(title_lines) - 1 - index) * title_font.size * 1.25
        make_cover.draw_text(canvas, (width / 2, baseline), line, title_font, stroke=.025)
    make_cover.draw_text(canvas, (width / 2, height * .89), artist, artist_font, stroke=.035)
    make_cover.draw_text(canvas, (width / 2, height * .945), labels['event'], event_font, stroke=.035)
    return canvas.convert('RGB')


def confirmed_cover_copy(concert, item):
    """Resolve approved copy before staging and re-exporting all four ratios."""
    directory = concert.song_dir(item)
    song = read_json(directory / 'song.json', {})
    masters = read_json(directory / 'covers/ai/masters.json', [])
    saved = (masters[0].get('cover_copy') if masters else None) or song.get('cover_copy')
    if not saved:
        info = concert.load('info') or {}
        if item.get('artist') == info.get('artist'):
            saved = info.get('cover_copy')
    manual = song.get('cover_subtitle')
    from workflow.templates import COVER_COPY_VERSION, relayout_cover_text
    if manual and (not saved or manual != saved.get('replaced_manual_subtitle')):
        return dict(version=COVER_COPY_VERSION, manual_subtitle=manual)
    if saved and saved.get('manual_subtitle') and not manual:
        saved = None
    if not saved:
        from workflow.artist_nicknames import artist_nicknames
        labels = header_labels(concert, item)
        draft = read_json(directory / 'post_draft.json', {})
        info = concert.load('info') or {}
        import re
        artists = re.split(r'\s+(?:&|feat\.?|ft\.?)\s+', labels['en'], flags=re.I)
        nickname = next(iter(artist_nicknames(artists[0])), labels['zh'])
        event = next((e for e in (draft.get('event_short'), info.get('douyin_event_short'),
                     info.get('title_short'), labels['event']) if e and len(e) <= 7
                     and (e == 'MV' or re.search(r'[㐀-鿿]', e))), '')
        if '队歌' in (item.get('title') or '') and not song.get('team'):
            raise ValueError('队歌封面缺少球队署名，请填写 cover_copy.team')
        saved = dict(artists=artists, nickname=nickname, event_short=event)
        if song.get('team'):
            saved['team'] = song['team']
    event_override = (concert.load('info') or {}).get('cover_event_short')
    if event_override and not saved.get('manual_subtitle'):
        saved = {**saved, 'event_short': event_override}
    relayout_cover_text(saved)
    return {**saved, 'version': COVER_COPY_VERSION}


def branded_cover(concert, item, frame, compact=True, size=(1920, 1080), crop_x=.5, brand_scale=1.0,
                  credit_bottom=None, credit_offset=None, protected_boxes=(), layout_review=None,
                  replacement_copy=None, single_line_title=False, repair_credit_layout=False, credit_center_offset=0):
    """Render a landscape cover using the song credits and the channel artwork."""
    frame = ImageOps.fit(frame, size, method=Image.Resampling.LANCZOS, centering=(crop_x, .5))
    from workflow.templates import relayout_cover_text
    if replacement_copy is None:
        replacement_copy = confirmed_cover_copy(concert, item)
    subtitle = relayout_cover_text(replacement_copy)
    title = compact_cover_title(concert, item) if compact else cover_title(concert, item)
    args = make_cover.build_parser().parse_args([
        '--preserve-artwork', '--sub-fit', 'natural', '--name', item['name'],
        '--title', title, '--subtitle', subtitle,
    ])
    args.compact_credits = compact
    args.exact_subtitle = True
    args.brand_scale = brand_scale
    args.credit_bottom_fraction = credit_bottom
    args.credit_offset_px = credit_offset
    args.credit_center_offset = credit_center_offset
    args.credit_protected_boxes = protected_boxes
    args.single_line_title = single_line_title
    args.repair_credit_layout = repair_credit_layout
    result = make_cover.compose(frame, args)
    if layout_review is not None:
        layout_review.update(getattr(args, 'credit_layout_review', {}))
    return result


def render_variants(concert, item, master, label='AI 母图试排', *, compact=True):
    compact = True  # All export callers use the four current posting layouts.
    positions = {}
    digest = hashlib.sha256(master.read_bytes()).hexdigest()[:12]
    directory = concert.song_dir(item) / 'covers/ai'
    directory.mkdir(parents=True, exist_ok=True)
    stored = directory / ('master-' + digest + master.suffix)
    reviewed = reviewed_revision(directory)
    if reviewed:
        if stored.name == reviewed[0]['file'] and reviewed[0].get('cover_copy') == confirmed_cover_copy(concert, item):
            return reviewed[1]
        raise ValueError('已有复核封面，请在 reviewed_cover 中试排并提交新版本')
    if not stored.exists():
        shutil.copyfile(master, stored)
    frame = Image.open(stored).convert('RGB')
    rows = []
    with tempfile.TemporaryDirectory(dir=directory) as temporary:
        temp = Path(temporary)
        sizes = [(platform, ratio, size) for (platform, ratio), size in BILI_COVER_SIZES.items()]
        framing = read_json(directory / 'framing.json', {}).get(stored.name, {})
        portrait = framing.get('reviewed_portrait')
        if portrait:
            from workflow.reviewed_cover import compose_crop
            portrait_frame = compose_crop(frame, (1080, 1440), portrait)
        if 'crop_box' in framing:
            box = framing['crop_box']
            frame = frame.crop(tuple(round(v * (frame.width if i % 2 == 0 else frame.height))
                                     for i, v in enumerate(box)))
        outputs = []
        for platform, ratio, size in sizes:
            position = {}
            position_args = dict(
                credit_bottom=framing.get('credit_bottom_by_ratio', {}).get(ratio),
                credit_offset=framing.get('credit_offset_by_ratio', {}).get(ratio),
                credit_center_offset=framing.get('credit_center_offset_by_ratio', {}).get(ratio, 0),
                protected_boxes=framing.get('credit_protected_boxes_by_ratio', {}).get(ratio, ()),
                layout_review=position)
            if ratio == '3x4' and portrait:
                image = branded_cover(concert, item, portrait_frame, size=size,
                                      brand_scale=portrait.get('brand_scale', .70), **position_args)
            else:
                image = branded_cover(concert, item, frame, compact=True, size=size,
                                      crop_x=framing.get(ratio, .5), brand_scale=framing.get('brand_scale', 1.0),
                                      **position_args)
            positions[platform, ratio] = position
            outputs.append((platform, ratio, image))
        for platform, ratio, image in outputs:
            pending = temp / 'render.jpg'
            image.save(pending, quality=96, subsampling=0)
            if compact and not has_left_brand(image):
                raise ValueError(f"封面左上角缺少完整台标：{platform} {ratio}")
            content = hashlib.sha256(pending.read_bytes()).hexdigest()[:12]
            filename = f'{platform}-{ratio}-{content}.jpg'
            pending.replace(directory / filename)
            rows.append(dict(platform=platform, ratio=ratio, dimensions=list(image.size), master=stored.name,
                             brand_layout=BRAND_LAYOUT if compact else None,
                             credit_position=positions.get((platform, ratio)),
                             credit_layout=credit_layout_version(ratio) if compact else None, file=filename, label=label + ' · ' + {'bili':'B站旧模板', 'bili-ai':'B站 AI', 'douyin':'抖音旧模板', 'douyin-ai':'抖音 AI'}[platform] + ' ' + ratio.replace('x', ':')))
        manifest = temp / 'variants.json'
        previous = read_json(directory / 'variants.json', [])
        write_json(manifest, [row for row in previous if row['master'] != stored.name] + rows)
        manifest.replace(directory / 'variants.json')
    if any(row["file"] == stored.name for row in read_json(directory / "masters.json", [])):
        sync_cover_release(concert, item)
    return rows


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('concert')
    parser.add_argument('song')
    parser.add_argument('master', type=Path)
    parser.add_argument('--branded-output', type=Path, help='Render one branded 16:9 JPEG locally')
    parser.add_argument('--compact-credits', action='store_true', default=True, help=argparse.SUPPRESS)
    args = parser.parse_args()
    concert = Concert(args.concert)
    item = concert.item(args.song)
    if args.branded_output:
        with Image.open(args.master) as source:
            cover = branded_cover(concert, item, source.convert('RGB'), compact=args.compact_credits)
        args.branded_output.parent.mkdir(parents=True, exist_ok=True)
        cover.save(args.branded_output, format='JPEG', quality=96, subsampling=0)
    else:
        for row in render_variants(concert, item, args.master):
            print(row['label'], row['file'])
