"""Delete rejected (-2) seasons and rebuild/create all collections under the minimal naming rule.

Usage:
    .venv/bin/python -m post_bili.rebuild_collections --plan
    .venv/bin/python -m post_bili.rebuild_collections --smoke-one
    .venv/bin/python -m post_bili.rebuild_collections --run
"""
import argparse
from collections import defaultdict
import json
from pathlib import Path
import re
import time

import requests

from post_bili import batch
from post_bili.finalize_collection import grouped_season, season_edit, section_state
from post_bili.upload import bili_cookies, upload_cover
from workflow.bili_collection import default_collection_title, defaults, render_cover
from workflow.live.paths import CONCERTS, ROOT, Concert, read_json, write_json

BACKUP_PATH = ROOT / "work/seasons_backup_20261209.json"
PLAN_PATH = ROOT / "work/seasons_rebuild_plan_20261209.json"
STATE_PATH = ROOT / "work/seasons_rebuild_state_20261209.json"
COVER_DIR = ROOT / "work/rebuilt_collection_covers_20261209"

# Seasons explicitly preserved untouched (The Weeknd new season + 4 legacy 2025 seasons)
PROTECTED_SEASON_IDS = {9759839, 5664860, 5706182, 5959741, 5706147}
SKIP_ARTISTS = {"The Weeknd"}

# Rejected/self-only BVIDs that must not be inserted into public collections
REJECTED_BVIDS = {
    "BV1aMC8zhEUc",  # Rihanna S&M
    "BV1H8C8zjEy8",  # Rihanna Work
    "BV1bMk9zREQK",  # Eminem Ass Like That
    "BV1Q2CNztEwT",  # Bruno Mars Chunky
    "BV1WT1ezvExp",  # Kendrick Lamar LOVE.
    "BV1PT13zTEDQ",  # Chappell Roan Super Graphic Ultra Modern Girl
    "BV1Nc1uzYEaX",  # The Weeknd Starboy VSFS
}

# Explicit mapping from old -2 concert season titles to local concert slugs (for cover & extra episodes)
OLD_TITLE_TO_CONCERT_SLUG = {
    "Lorde-2026-奥斯汀城市极限音乐节": "lorde_acl_2026",
    "Olivia Rodrigo-2026-奥斯汀城市极限音乐现场": "olivia_acl_2026",
    "Adele-2021-阿黛尔伦敦帕拉迪姆剧院现场": "adele_palladium_2021",
    "Adele-2021-阿黛尔一夜限定演唱会": "adele_one_night_only_2021",
    "Shakira-2026-夏奇拉马德里演唱会": "shakira_madrid_2026",
    "Shakira-2019-黄金国世界巡演电影": "shakira_el_dorado_2019",
    "Olivia Rodrigo-2025-格拉斯顿伯里音乐节": "olivia_glastonbury_2025",
    "Olivia Rodrigo-2025-巴西Lollapalooza音乐节": "olivia_lollapalooza_brazil_2025",
    "Dua Lipa-2025-墨西哥城演唱会": "dua_lipa_mexico_2025",
    "Dua Lipa-2024-杜阿·利帕皇家阿尔伯特音乐厅演唱会": "dua_lipa_royal_albert_hall_2024",
    "Lorde-2025-格拉斯顿伯里音乐节": "lorde_glastonbury_2025",
    "Lorde-2026-智利Lollapalooza音乐节": "lorde_lollapalooza_chile_2026",
    "Lorde-2017-iHeartRadio音乐节": "lorde_iheartradio_2017",
    "Eminem-2002-愤怒管理巡演第二季·底特律站": "eminem_detroit_anger_management",
    "Lady Gaga-2025-科切拉音乐节": "lady_gaga_coachella_2025",
    "Lady Gaga-2011-纽约麦迪逊广场花园 · The Monster Ball Tour": "lady_gaga_monster_ball_2011",
    "Lady Gaga-2025-MAYHEM on the Beach · 里约科帕卡巴纳海滩": "lady_gaga_rio_2025",
    "Lady Gaga-2022-洛杉矶道奇体育场 · Gaga Chromatica Ball": "lady_gaga_chromatica_ball_2022",
    "Chappell Roan-2025-英国Reading音乐节": "chappell_roan_reading_2025",
    "Chappell Roan-2025-荷兰Lowlands音乐节": "chappell_roan_lowlands_2025",
    "Chappell Roan-2026-巴西Lollapalooza音乐节": "chappell_roan_lollapalooza_brazil_2026",
    "Taylor Swift-2024-时代巡演温哥华": "taylor_eras_final_show_2025",
    "Taylor Swift-2023-时代巡演洛杉矶": "taylor_eras_la_2023",
    "OneRepublic-2022-One Night in Malibu · 马里布之夜": "onerepublic_one_night_in_malibu",
    "2013-格莱美-第55届": "grammys_2013",
    "2014-格莱美-第56届": "grammys_2014",
    "2023-格莱美-第65届": "grammys_2023",
    "2024-格莱美-第66届": "grammys_2024",
    "2025-格莱美-第67届": "grammys_2025",
    "2026-格莱美-第68届": "grammys_2026",
    "历届超级碗中场秀 Super Bowl Halftime Show": "super_bowl_halftime",
    "历届超级碗中场秀": "super_bowl_halftime",
}


def _clean_ep_title(title):
    t = str(title or "").strip()
    t = re.sub(r"\s*\(NSFW\)", "", t, flags=re.I)
    t = t.replace("ft. Daft Punk ft. Daft Punk", "ft. Daft Punk")
    return t[:80]


def _is_concert_old_title(title):
    return (
        title in OLD_TITLE_TO_CONCERT_SLUG
        or bool(re.search(r"20\d{2}|格莱美|超级碗|音乐节|演唱会|现场|巡演|Malibu", title))
    )


_ARTIST_MASTER_CACHE = {}
_CONCERT_MASTER_CACHE = {}


def _find_master_for_concert(concert_slug):
    if not concert_slug:
        return None
    if concert_slug in _CONCERT_MASTER_CACHE:
        return _CONCERT_MASTER_CACHE[concert_slug]
    found = None
    if (CONCERTS / concert_slug / "setlist.json").is_file():
        c = Concert(concert_slug)
        for it in c.song_items():
            ai = c.song_dir(it) / "covers/ai"
            masters = read_json(ai / "masters.json", [])
            if masters and (ai / masters[0].get("file", "")).is_file():
                found = str((ai / masters[0]["file"]).resolve())
                break
    _CONCERT_MASTER_CACHE[concert_slug] = found
    return found


def _find_master_for_artist(artist):
    key = (artist or "").casefold()
    if not key:
        return None
    if key in _ARTIST_MASTER_CACHE:
        return _ARTIST_MASTER_CACHE[key]
    found = None
    search_concerts = ["selection_singles", "singles"] + [
        p.name for p in sorted(CONCERTS.iterdir())
        if p.is_dir() and (p / "setlist.json").is_file() and p.name not in ("selection_singles", "singles")
    ]
    for slug in search_concerts:
        c = Concert(slug)
        cinfo = read_json(c.info, {})
        for it in c.song_items():
            it_artist = (it.get("artist") or cinfo.get("artist") or "").strip()
            if it_artist.casefold() != key:
                continue
            d = c.song_dir(it)
            ai = d / "covers/ai"
            masters = read_json(ai / "masters.json", [])
            if masters and (ai / masters[0].get("file", "")).is_file():
                found = str((ai / masters[0]["file"]).resolve())
                break
            # Fallback to current Bilibili 16:9 cover if no legacy AI master exists
            up = read_json(d / "post/bili_upload.json", {})
            pub = read_json(d / "post/publish.json", {})
            for cov16 in (up.get("封面16:9"), up.get("bili 16x9封面路径"), pub.get("cover")):
                if not cov16:
                    continue
                p_cov = Path(cov16)
                if not p_cov.is_absolute():
                    p_cov = ROOT / p_cov
                if p_cov.is_file():
                    found = str(p_cov.resolve())
                    break
            if found:
                break
        if found:
            break
    _ARTIST_MASTER_CACHE[key] = found
    return found


def _slug_match_for_old_title(old_title):
    hint = OLD_TITLE_TO_CONCERT_SLUG.get(old_title)
    if hint and (CONCERTS / hint / "setlist.json").is_file():
        return hint
    # Match against actual concert directories by title/artist/date
    for cdir in sorted(CONCERTS.iterdir()):
        if cdir.name in ("selection_singles", "singles") or not (cdir / "concert.json").is_file():
            continue
        info = read_json(cdir / "concert.json", {})
        if default_collection_title(info, cdir.name) == default_collection_title({}, "", old_title):
            return cdir.name
    return None


def _retry(fn, tries=4, delay=2.0):
    for i in range(tries):
        try:
            return fn()
        except Exception:
            if i == tries - 1:
                raise
            time.sleep(delay * (i + 1))


def build_plan():
    backup = json.loads(BACKUP_PATH.read_text())
    delete_ids = []
    kept_aids = set()
    for b in backup:
        s = b["season"]
        if s["id"] in PROTECTED_SEASON_IDS or s["state"] != -2:
            for sec in b["sections"]:
                for ep in sec["episodes"]:
                    kept_aids.add(ep["aid"])
        else:
            delete_ids.append({"id": s["id"], "title": s["title"], "episodes": sum(len(sec["episodes"]) for sec in b["sections"])})

    # Target collections keyed by new title
    targets = {}

    def ensure_target(new_title, kind, *, desc="", cover_url="", master_path=None, old_ids=()):
        entry = targets.setdefault(new_title, {
            "title": new_title,
            "kind": kind,
            "description": desc,
            "fallback_cover_url": cover_url,
            "master_path": master_path,
            "old_season_ids": [],
            "episodes": [],
            "_seen_aids": set(),
        })
        if desc and not entry["description"]:
            entry["description"] = desc
        if cover_url and not entry["fallback_cover_url"]:
            entry["fallback_cover_url"] = cover_url
        if master_path and not entry["master_path"]:
            entry["master_path"] = master_path
        for oid in old_ids:
            if oid not in entry["old_season_ids"]:
                entry["old_season_ids"].append(oid)
        return entry

    def add_ep(entry, aid, cid, title, bvid=""):
        if not aid or aid in entry["_seen_aids"] or bvid in REJECTED_BVIDS:
            return
        entry["_seen_aids"].add(aid)
        entry["episodes"].append({"aid": int(aid), "cid": int(cid) if cid else 0, "title": _clean_ep_title(title), "bvid": bvid})

    # 1. Import all 55 old -2 seasons mapped to new minimal names
    for b in backup:
        s = b["season"]
        if s["id"] in PROTECTED_SEASON_IDS or s["state"] != -2:
            continue
        old_title = s["title"]
        is_concert = _is_concert_old_title(old_title)
        if is_concert:
            cslug = _slug_match_for_old_title(old_title)
            cinfo = read_json(CONCERTS / cslug / "concert.json", {}) if cslug else {}
            new_title = default_collection_title(cinfo, cslug or "", old_title)
            master = _find_master_for_concert(cslug)
            desc = (s.get("desc") or "").strip() or defaults(new_title, [{"title": "x"}])["description"]
            entry = ensure_target(new_title, "concert", desc=desc, cover_url=s.get("cover", ""), master_path=master, old_ids=[s["id"]])
        else:
            artist = old_title.strip()
            if artist in SKIP_ARTISTS:
                continue
            new_title = default_collection_title({"selection_only": True}, "artist_x", artist)
            master = _find_master_for_artist(artist)
            desc = defaults(new_title, [{"title": "x"}])["description"]
            entry = ensure_target(new_title, "artist", desc=desc, cover_url=s.get("cover", ""), master_path=master, old_ids=[s["id"]])

        for sec in b["sections"]:
            for ep in sec["episodes"]:
                add_ep(entry, ep["aid"], ep.get("cid"), ep.get("title") or ep.get("arc", {}).get("title", ""), ep.get("bvid", ""))

    # 2. Merge newly published local concert songs (including new eminem_nyc_2005 + extra Taylor Vancouver / Eminem Detroit)
    for cdir in sorted(CONCERTS.iterdir()):
        if cdir.name in ("selection_singles", "singles") or not (cdir / "setlist.json").is_file():
            continue
        c = Concert(cdir.name)
        info = read_json(c.info, {})
        pub_items = []
        for it in c.song_items():
            d = c.song_dir(it)
            pub = read_json(d / "post/publish.json", {})
            if pub.get("bvid") and pub.get("aid") and pub["bvid"] not in REJECTED_BVIDS:
                bu = read_json(d / "post/bili_upload.json", {})
                pub_items.append((it, pub, bu))
        if len(pub_items) < 2:
            # Skip standalone 1-song test/OST concerts unless already represented in an old season
            cand_title = default_collection_title(info, cdir.name)
            if cand_title not in targets:
                continue
        new_title = default_collection_title(info, cdir.name)
        master = _find_master_for_concert(cdir.name)
        desc = defaults(new_title, [{"title": "x"}])["description"]
        entry = ensure_target(new_title, "concert", desc=desc, master_path=master)
        for it, pub, bu in pub_items:
            if pub["aid"] in kept_aids:
                continue
            add_ep(entry, pub["aid"], pub.get("cid"), bu.get("合集显示名称") or it.get("title") or it["name"], pub["bvid"])

    # 3. Merge ALL published selection_singles songs into `{Artist}-精选&MV` (skipping The Weeknd)
    sc = Concert("selection_singles")
    for it in sc.song_items():
        artist = (it.get("artist") or "").strip()
        if not artist or artist in SKIP_ARTISTS:
            continue
        d = sc.song_dir(it)
        pub = read_json(d / "post/publish.json", {})
        if not pub.get("bvid") or not pub.get("aid") or pub["bvid"] in REJECTED_BVIDS:
            continue
        if pub["aid"] in kept_aids:
            continue
        bu = read_json(d / "post/bili_upload.json", {})
        new_title = default_collection_title({"selection_only": True}, "artist_x", artist)
        master = _find_master_for_artist(artist)
        desc = defaults(new_title, [{"title": "x"}])["description"]
        entry = ensure_target(new_title, "artist", desc=desc, master_path=master)
        add_ep(entry, pub["aid"], pub.get("cid"), bu.get("合集显示名称") or it.get("title") or it["name"], pub["bvid"])

    # Drop internal helper sets and sort cleanly (concerts first, then artists by episode count desc)
    plan_targets = []
    for entry in targets.values():
        entry.pop("_seen_aids", None)
        if not entry["episodes"]:
            continue
        plan_targets.append(entry)
    plan_targets.sort(key=lambda e: (0 if e["kind"] == "concert" else 1, -len(e["episodes"]), e["title"]))

    plan = {
        "delete_seasons": delete_ids,
        "create_collections": plan_targets,
    }
    write_json(PLAN_PATH, plan)
    return plan


def _ensure_cover_url(entry):
    if entry.get("master_path") and Path(entry["master_path"]).is_file():
        COVER_DIR.mkdir(parents=True, exist_ok=True)
        safe = re.sub(r"[^A-Za-z0-9\u4e00-\u9fff_-]+", "_", entry["title"]).strip("_")[:60]
        out = COVER_DIR / f"{safe}.jpg"
        render_cover(Path(entry["master_path"]), entry["title"], out)
        return _retry(lambda: upload_cover(out))
    if entry.get("fallback_cover_url"):
        return entry["fallback_cover_url"]
    raise ValueError(f"合集缺少封面：{entry['title']}")


def _resolve_missing_cids(episodes):
    need = [ep for ep in episodes if not ep.get("cid")]
    if not need:
        return episodes
    sess = requests.Session()
    sess.cookies.update(bili_cookies())
    sess.headers.update({"User-Agent": "adele-workflow/1.0", "Referer": "https://www.bilibili.com/"})
    resolved = []
    for ep in episodes:
        if ep.get("cid"):
            resolved.append(ep)
            continue
        params = {"bvid": ep["bvid"]} if ep.get("bvid") else {"aid": ep["aid"]}
        r = _retry(lambda p=params: sess.get("https://api.bilibili.com/x/web-interface/view", params=p, timeout=20).json())
        if r.get("code") == 0 and (r.get("data") or {}).get("cid"):
            resolved.append({**ep, "cid": r["data"]["cid"]})
        else:
            print(f"  ⚠ 跳过无法获取 cid 的稿件 aid={ep['aid']} bvid={ep.get('bvid')} code={r.get('code')}", flush=True)
    return resolved


def fetch_live_pubed_archives():
    """Fetch all currently public (`state == 0`) archives with `aid` and `cid` in one fast pass."""
    sess = requests.Session()
    sess.cookies.update(bili_cookies())
    sess.headers.update({"User-Agent": "adele-workflow/1.0", "Referer": "https://member.bilibili.com/"})
    pubed = {}
    pn = 1
    while True:
        r = _retry(lambda p=pn: sess.get(
            "https://member.bilibili.com/x/web/archives",
            params={"status": "pubed", "pn": p, "ps": 50, "coop": 1, "interactive": 1},
            timeout=20,
        ).json())
        if r.get("code") != 0:
            raise RuntimeError(f"查询公开稿件列表失败: {r}")
        data = r["data"]
        arcs = data.get("arc_audits") or []
        for row in arcs:
            arc = row.get("Archive") or {}
            cids = row.get("cid_list") or []
            vids = row.get("Videos") or []
            aid = arc.get("aid")
            cid = cids[0] if cids else (vids[0].get("cid") if vids else 0)
            if aid and arc.get("state") == 0:
                pubed[int(aid)] = {
                    "bvid": arc.get("bvid", ""),
                    "cid": int(cid or 0),
                    "title": arc.get("title", ""),
                }
        total = (data.get("page") or {}).get("count", 0)
        if len(arcs) < 50 or pn * 50 >= total:
            break
        pn += 1
    return pubed


def _add_episodes_chunk(section_id, chunk):
    cookies = bili_cookies()
    resp = requests.post(
        "https://member.bilibili.com/x2/creative/web/season/section/episodes/add",
        cookies=cookies,
        params={"csrf": cookies["bili_jct"]},
        headers={"User-Agent": "adele-workflow/1.0",
                 "Referer": "https://member.bilibili.com/platform/upload-manager/ep"},
        json={"sectionId": section_id, "episodes": chunk},
        timeout=40,
    )
    resp.raise_for_status()
    return resp.json()


def _add_episodes_resilient(section_id, episodes):
    """Add episodes in batches of 30; on code 20087 (locked/deleted video in batch),
    bisect down to skip only the invalid episode(s) while adding every valid one."""
    skipped = []

    def add_slice(items):
        if not items:
            return
        res = _retry(lambda: _add_episodes_chunk(section_id, items))
        code = res.get("code")
        if code == 0:
            return
        if code in (256000, 20111):
            print(f"  ⏳ 触发限频 code={code}，等待 60 秒后重试...", flush=True)
            time.sleep(60)
            res = _retry(lambda: _add_episodes_chunk(section_id, items))
            if res.get("code") == 0:
                return
            code = res.get("code")
        if code in (20080, 20087, 20055, 20092, 20001):
            if len(items) == 1:
                ep = items[0]
                print(f"  ⚠ 跳过不可加入稿件 aid={ep['aid']} ({ep['title'][:30]}): code={code} {res.get('message')}", flush=True)
                skipped.append({"aid": ep["aid"], "title": ep["title"], "code": code, "message": res.get("message")})
                return
            mid = len(items) // 2
            add_slice(items[:mid])
            add_slice(items[mid:])
            return
        raise ValueError(f"合集加稿件失败 section={section_id} code={code} {res.get('message')}")

    for i in range(0, len(episodes), 30):
        add_slice(episodes[i:i + 30])
        if i + 30 < len(episodes):
            time.sleep(1.0)
    return skipped


def create_one_collection(entry, existing_by_title, pubed_map=None):
    title = entry["title"]
    desc = entry["description"][:500]
    raw_eps = entry["episodes"]
    if pubed_map is not None:
        episodes = []
        filtered_out = 0
        for ep in raw_eps:
            live = pubed_map.get(int(ep["aid"]))
            if not live or not live.get("cid"):
                filtered_out += 1
                continue
            episodes.append({**ep, "cid": live["cid"], "bvid": live.get("bvid") or ep.get("bvid", "")})
        if filtered_out:
            print(f"  ℹ {title}: 已过滤 {filtered_out} 个非公开/锁定旧稿，保留 {len(episodes)} 个正常公开稿件", flush=True)
    else:
        episodes = _resolve_missing_cids(raw_eps)
    if not episodes:
        return {"title": title, "status": "empty_skipped", "episodes_online": 0, "episodes_planned": 0}

    if title in existing_by_title:
        season_id = existing_by_title[title]["id"]
    else:
        cover = _ensure_cover_url(entry)
        cookies = bili_cookies()

        def _add():
            resp = requests.post(
                "https://member.bilibili.com/x2/creative/web/season/add",
                cookies=cookies, timeout=40,
                headers={"User-Agent": "adele-workflow/1.0",
                         "Referer": "https://member.bilibili.com/platform/upload-manager/ep"},
                data={"title": title, "desc": desc, "cover": cover,
                      "csrf": cookies["bili_jct"], "season_price": 0, "no_section": 0},
            )
            resp.raise_for_status()
            res = resp.json()
            if res.get("code") != 0:
                raise ValueError(f"创建合集失败 {title}: {res}")
            return int(res["data"])

        season_id = _retry(_add)
        time.sleep(1.0)

    row = _retry(lambda: grouped_season(season_id))
    section = next(s for s in row["sections"]["sections"] if s["title"] == "正片")
    section_id = section["id"]

    existing_aids = {e["aid"] for e in (_retry(lambda: section_state(section_id)).get("episodes") or [])}
    missing = [{"aid": ep["aid"], "cid": ep["cid"], "title": ep["title"]}
               for ep in episodes if ep["aid"] not in existing_aids]
    skipped = _add_episodes_resilient(section_id, missing) if missing else []

    final_eps = _retry(lambda: section_state(section_id)).get("episodes") or []
    return {
        "title": title,
        "season_id": season_id,
        "section_id": section_id,
        "state": row["season"]["state"],
        "episodes_online": len(final_eps),
        "episodes_planned": len(episodes),
        "skipped": skipped,
    }


PENDING_COLLECTION_PATH = ROOT / "work/pending_collection_joins.json"


def _resolve_collection_target(song_dir, receipt):
    """Determine `(kind, season_title, ep_title, artist, cover_path)` for a newly submitted song."""
    from workflow.bili_title import split_artist_names
    d = Path(song_dir).resolve()
    # Derive concert slug from either `concerts/<slug>/songs/<name>` or `posts/<slug>/<name>`
    slug = d.parent.parent.name if d.parent.name == "songs" else d.parent.name
    cdir = CONCERTS / slug
    cinfo = read_json(cdir / "concert.json", {}) if (cdir / "concert.json").is_file() else {}
    setlist = read_json(cdir / "setlist.json", {}) if (cdir / "setlist.json").is_file() else {}
    items = setlist.get("items") or []
    it = next((x for x in items if x.get("name") == d.name), {})
    is_full = (d.name == "00_full_concert")
    bu = read_json(d / "post/bili_upload.json", {}) or {}
    raw_artist = str(it.get("artist") or cinfo.get("artist") or "").strip()
    parts = split_artist_names(raw_artist)
    artist = parts[0] if parts else raw_artist

    cov_path = None
    for cp_raw in (bu.get("封面16:9"), receipt.get("cover")):
        if cp_raw:
            cp = Path(cp_raw)
            if not cp.is_absolute():
                cp = ROOT / cp
            if cp.is_file():
                cov_path = cp
                break

    # Multi-song concert -> dedicated concert collection; singles / disc_* / 1-song -> `{Artist}-精选&MV`
    is_single_bucket = (
        slug in ("selection_singles", "singles")
        or slug.startswith("disc_")
        or (not is_full and len(items) <= 1)
    )
    if not is_single_bucket and cinfo:
        c_title = (cinfo.get("title_short") or cinfo.get("title_zh") or cinfo.get("title") or slug).strip()
        explicit_name = str(cinfo.get("bili_collection_name") or "").strip()
        if explicit_name:
            season_title = explicit_name
        else:
            season_title = f"{artist} {c_title}".strip() if (artist and artist.lower() not in c_title.lower()) else c_title
        ep_title = (
            f"【完整全场】{c_title}" if is_full
            else _clean_ep_title(bu.get("合集显示名称") or it.get("title") or receipt.get("title") or d.name)
        )
        return "concert", season_title, ep_title, artist, cov_path or _find_master_for_concert(slug), is_full

    if not artist:
        return None, None, None, None, None, False
    from workflow.bili_collection import format_collection_episode_title
    sj = read_json(d / "song.json", {}) or {}
    draft = read_json(d / "post_draft.json", {}) or {}
    trans = read_json(d / "title_translation.json", {}) or {}
    perf = draft.get("performance") or {}
    computed_ep = format_collection_episode_title(
        kind="artist_singles",
        title=(draft.get("song") or {}).get("title") or it.get("title") or d.name,
        title_zh=trans.get("title_zh") or (draft.get("song") or {}).get("title_zh") or "",
        artist_en=raw_artist,
        lang=sj.get("lang") or "",
        langs=sj.get("langs") or (),
        tags=bu.get("标签") or (),
        event_zh=perf.get("event_zh") or "",
        event_en=perf.get("event_en") or "",
        event=perf.get("event") or "",
        source_file=sj.get("source_file") or "",
        arc_title=bu.get("标题") or receipt.get("title") or "",
        intro_perf=((draft.get("intro") or {}).get("performance") if isinstance(draft.get("intro"), dict) else "") or "",
        year=perf.get("date") or "",
        manual_display_name=sj.get("collection_display_name") or "",
    )
    ep_title = _clean_ep_title(computed_ep or bu.get("合集显示名称") or it.get("title") or receipt.get("title") or d.name)
    return "artist", f"{artist}-精选&MV", ep_title, artist, cov_path or _find_master_for_artist(artist), False


def _queue_pending_collection_join(song_dir, receipt, reason=""):
    items = read_json(PENDING_COLLECTION_PATH, []) or []
    aid = int(receipt.get("aid") or 0)
    bvid = str(receipt.get("bvid") or "")
    if any(int(x.get("aid") or 0) == aid for x in items):
        return
    items.append({
        "song_dir": str(Path(song_dir).resolve()),
        "aid": aid,
        "bvid": bvid,
        "title": receipt.get("title") or "",
        "queued_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "reason": str(reason)[:160],
    })
    PENDING_COLLECTION_PATH.parent.mkdir(parents=True, exist_ok=True)
    write_json(PENDING_COLLECTION_PATH, items)


def assign_receipt_to_collection(song_dir, receipt):
    """Step #1 immediately after receiving a Bilibili upload receipt: add the archive to its collection!

    Fetches `cid` directly via `editor_view(aid)` (works even while `is_pubing`), creates the season if
    missing, adds the episode, and pins `00_full_concert` at #1. On transient `is_pubing`/network errors,
    enqueues into `work/pending_collection_joins.json` for automatic retry without losing the receipt.
    """
    from post_bili.edit_cover import editor_view
    aid = int(receipt.get("aid") or 0)
    bvid = str(receipt.get("bvid") or "")
    if not aid or bvid in REJECTED_BVIDS:
        return {"status": "skipped", "reason": "no_aid_or_rejected"}

    kind, season_title, ep_title, artist, cover_path, is_full = _resolve_collection_target(song_dir, receipt)
    if not season_title:
        return {"status": "skipped", "reason": "unresolved_target"}

    try:
        ev = _retry(lambda: editor_view(aid))
        vids = ev.get("videos") or []
        cid = int(vids[0].get("cid") or 0) if vids else 0
        if not cid:
            raise ValueError("editor_view 尚未返回 cid")

        rows = json.loads(_retry(lambda: batch.season("list", "--json")))
        active_rows = {
            r["season"]["title"]: r
            for r in rows
            if r["season"]["state"] == 0 or r["season"]["id"] in PROTECTED_SEASON_IDS
        }
        # Preserve existing 'The Weeknd' season title without creating a duplicate
        if kind == "artist" and artist == "The Weeknd" and "The Weeknd" in active_rows:
            season_title = "The Weeknd"

        if season_title in active_rows:
            row = active_rows[season_title]
            season_id = row["season"]["id"]
            if row["season"].get("no_section"):
                row = _retry(lambda sid=season_id: grouped_season(sid))
            secs = (row.get("sections") or {}).get("sections") or []
            sec = next((x for x in secs if x["title"] == "正片"), None) or (secs[0] if secs else None)
            if not sec:
                row = _retry(lambda sid=season_id: grouped_season(sid))
                secs = (row.get("sections") or {}).get("sections") or []
                sec = next((x for x in secs if x["title"] == "正片"), None) or secs[0]
            sec_id = sec["id"]
            existing = _retry(lambda s=sec_id: section_state(s)).get("episodes") or []
            if any(int(e["aid"]) == aid for e in existing):
                write_json(Path(song_dir) / "post/collection_added.json", {
                    "bvid": bvid, "aid": aid, "season_id": season_id, "season_title": season_title,
                    "status": "already_in_season", "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                })
                return {"status": "already_in_season", "season_id": season_id, "season_title": season_title}

            res = _retry(lambda: _add_episodes_chunk(sec_id, [{"aid": aid, "cid": cid, "title": ep_title}]))
            code = res.get("code")
            if code != 0:
                _queue_pending_collection_join(song_dir, receipt, f"code={code} {res.get('message', '')}")
                return {"status": "queued_retry", "code": code, "season_title": season_title}

            # If full concert, pin to #1 immediately
            if is_full:
                live_sec = _retry(lambda s=sec_id: section_state(s))
                live_eps = live_sec.get("episodes") or []
                fc_ep = next((e for e in live_eps if int(e["aid"]) == aid), None)
                if fc_ep and live_eps and live_eps[0]["id"] != fc_ep["id"]:
                    order = [fc_ep["id"]] + [e["id"] for e in live_eps if e["id"] != fc_ep["id"]]
                    _retry(lambda: season_edit("section/edit", {
                        "section": {"id": sec_id, "seasonId": season_id, "title": live_sec.get("section", {}).get("title") or "正片"},
                        "sorts": [{"id": eid, "sort": i} for i, eid in enumerate(order, 1)],
                    }))
            write_json(Path(song_dir) / "post/collection_added.json", {
                "bvid": bvid, "aid": aid, "cid": cid, "season_id": season_id, "season_title": season_title,
                "status": "added", "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            })
            print(f"已加入合集「{season_title}」(id={season_id}): {bvid} ({ep_title})", flush=True)
            return {"status": "added", "season_id": season_id, "season_title": season_title}
        else:
            desc = (
                f"{artist} 4K60高清修复精选与官方MV合集（中英字幕）。" if kind == "artist"
                else f"{season_title} 4K60高清修复全场演唱会合集（中英字幕）。"
            )
            entry = {
                "kind": kind,
                "title": season_title,
                "description": desc,
                "episodes": [{"aid": aid, "bvid": bvid, "cid": cid, "title": ep_title}],
                "master_path": str(cover_path) if cover_path else None,
            }
            active_by_title = {t: r["season"] for t, r in active_rows.items()}
            res = create_one_collection(entry, active_by_title, pubed_map=None)
            if res.get("episodes_online", 0) >= 1:
                write_json(Path(song_dir) / "post/collection_added.json", {
                    "bvid": bvid, "aid": aid, "cid": cid,
                    "season_id": res.get("season_id"), "season_title": season_title,
                    "status": "created_and_added", "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                })
                print(f"已新建并加入合集「{season_title}」(id={res.get('season_id')}): {bvid}", flush=True)
                return {"status": "created_and_added", "season_id": res.get("season_id"), "season_title": season_title}
            _queue_pending_collection_join(song_dir, receipt, f"create_skipped:{res.get('skipped')}")
            return {"status": "queued_retry", "season_title": season_title}
    except Exception as exc:
        _queue_pending_collection_join(song_dir, receipt, str(exc))
        return {"status": "queued_retry", "error": str(exc)[:160]}


def retry_pending_collection_joins():
    """Retry any newly uploaded archives that were still `is_pubing` during immediate join."""
    items = read_json(PENDING_COLLECTION_PATH, []) or []
    if not items:
        return []
    remaining = []
    done = []
    for item in items:
        sd = Path(item["song_dir"])
        rec = {"aid": item["aid"], "bvid": item["bvid"], "title": item.get("title", "")}
        res = assign_receipt_to_collection(sd, rec)
        if res.get("status") in ("added", "created_and_added", "already_in_season", "skipped"):
            done.append((item["bvid"], res.get("season_title"), res.get("status")))
        else:
            remaining.append(item)
        time.sleep(3.5)
    write_json(PENDING_COLLECTION_PATH, remaining)
    return done


def sync_new_singles_to_collections(delay=1.5):
    """Append all newly published singles (selection_singles, disc_*, singles, and 1-song standalone concerts)
    into their `{Artist}-精选&MV` collections (creating missing collections automatically)."""
    raw_rows = json.loads(_retry(lambda: batch.season("list", "--json")))
    active_rows = {
        r["season"]["title"]: r
        for r in raw_rows
        if r["season"]["state"] == 0 or r["season"]["id"] in PROTECTED_SEASON_IDS
    }
    active = {t: r["season"] for t, r in active_rows.items()}
    pubed_map = fetch_live_pubed_archives()
    bvid_to_aid = {v["bvid"]: aid for aid, v in pubed_map.items() if v.get("bvid")}
    print(f"SYNC_NEW: {len(active)} active seasons, {len(pubed_map)} live public archives.", flush=True)

    # Track all AIDs already inside ANY active season (single pass — zero redundant `season list` calls!)
    all_existing_aids = set()
    season_sections = {}
    for title, r in active_rows.items():
        s = r["season"]
        secs = (r.get("sections") or {}).get("sections") or []
        sec = next((x for x in secs if x["title"] == "正片"), None) or (secs[0] if secs else None)
        if not sec:
            row = _retry(lambda sid=s["id"]: grouped_season(sid))
            secs = (row.get("sections") or {}).get("sections") or []
            sec = next((x for x in secs if x["title"] == "正片"), None) or (secs[0] if secs else None)
        if sec:
            eps = _retry(lambda sec_id=sec["id"]: section_state(sec_id)).get("episodes") or []
            ep_aids = {e["aid"] for e in eps}
            all_existing_aids.update(ep_aids)
            season_sections[title] = (s["id"], sec["id"], ep_aids)

    by_artist = defaultdict(list)
    seen_aids = set()

    def _primary_artist_name(raw_artist):
        from workflow.bili_title import split_artist_names
        parts = split_artist_names(raw_artist)
        return parts[0] if parts else str(raw_artist or "").strip()

    def _collect_song(concert_obj, it):
        cinfo = read_json(concert_obj.info, {})
        artist = _primary_artist_name(it.get("artist") or cinfo.get("artist") or "")
        if not artist:
            return
        d = concert_obj.song_dir(it)
        pub = read_json(d / "post/publish.json", {})
        bvid = pub.get("bvid") or (pub.get("bilibili") or {}).get("bvid")
        if not bvid:
            bp = read_json(d / "post/bili_published.json", {})
            bvid = bp.get("bvid") if isinstance(bp, dict) else None
        if not bvid or bvid in REJECTED_BVIDS:
            return
        aid = bvid_to_aid.get(bvid)
        if not aid or aid in seen_aids or aid in all_existing_aids:
            return
        seen_aids.add(aid)
        live = pubed_map[aid]
        from workflow.bili_collection import format_collection_episode_title
        sj = read_json(d / "song.json", {}) or {}
        draft = read_json(d / "post_draft.json", {}) or {}
        trans = read_json(d / "title_translation.json", {}) or {}
        bu = read_json(d / "post/bili_upload.json", {}) or {}
        perf = draft.get("performance") or {}
        ep_label = format_collection_episode_title(
            kind="artist_singles",
            title=(draft.get("song") or {}).get("title") or it.get("title") or it["name"],
            title_zh=trans.get("title_zh") or (draft.get("song") or {}).get("title_zh") or "",
            artist_en=it.get("artist") or cinfo.get("artist") or artist,
            lang=sj.get("lang") or "",
            langs=sj.get("langs") or (),
            tags=bu.get("标签") or (),
            event_zh=perf.get("event_zh") or "",
            event_en=perf.get("event_en") or "",
            event=perf.get("event") or "",
            source_file=sj.get("source_file") or "",
            arc_title=bu.get("标题") or live.get("title") or "",
            intro_perf=((draft.get("intro") or {}).get("performance") if isinstance(draft.get("intro"), dict) else "") or "",
            year=perf.get("date") or "",
            manual_display_name=sj.get("collection_display_name") or "",
        )
        by_artist[artist].append({
            "aid": aid,
            "bvid": bvid,
            "cid": live["cid"],
            "title": _clean_ep_title(ep_label or it.get("title") or live.get("title") or it["name"]),
        })

    for slug in ("selection_singles", "singles"):
        if (CONCERTS / slug / "setlist.json").is_file():
            sc = Concert(slug)
            for it in sc.song_items():
                _collect_song(sc, it)
    for p in sorted(CONCERTS.iterdir()):
        if not p.is_dir() or p.name in ("selection_singles", "singles") or not (p / "setlist.json").is_file():
            continue
        dc = Concert(p.name)
        items = dc.song_items()
        if p.name.startswith("disc_") or len(items) == 1:
            for it in items:
                _collect_song(dc, it)

    # Include known online Shape of You (BV1rvCazDERQ) if live and not in any season
    if "BV1rvCazDERQ" in bvid_to_aid:
        aid_soy = bvid_to_aid["BV1rvCazDERQ"]
        if aid_soy not in all_existing_aids and all(ep["aid"] != aid_soy for ep in by_artist["Ed Sheeran"]):
            by_artist["Ed Sheeran"].append({
                "aid": aid_soy,
                "bvid": "BV1rvCazDERQ",
                "cid": pubed_map[aid_soy]["cid"],
                "title": "Shape of You",
            })

    updated = []
    for artist, eps in sorted(by_artist.items()):
        if not eps:
            continue
        # Preserve existing 'The Weeknd' season title without renaming or duplicating
        title = "The Weeknd" if (artist == "The Weeknd" and "The Weeknd" in season_sections) else f"{artist}-精选&MV"
        if title in season_sections:
            season_id, sec_id, existing_aids = season_sections[title]
            missing = [ep for ep in eps if ep["aid"] not in existing_aids]
            if not missing:
                continue
            print(f"[SYNC] {title} (id={season_id}): adding {len(missing)} new episodes (had {len(existing_aids)})...", flush=True)
            skipped = _add_episodes_resilient(sec_id, [{"aid": e["aid"], "cid": e["cid"], "title": e["title"]} for e in missing])
            final_eps = _retry(lambda sec=sec_id: section_state(sec)).get("episodes") or []
            print(f"   -> now {len(final_eps)} episodes (skipped={len(skipped)})", flush=True)
            updated.append((title, len(missing) - len(skipped), len(final_eps)))
            time.sleep(delay)
        else:
            entry = {
                "kind": "artist",
                "title": title,
                "description": f"{artist} 4K60高清修复精选与官方MV合集（中英字幕）。",
                "episodes": eps,
                "master_path": _find_master_for_artist(artist),
            }
            print(f"[CREATE] {title}: creating new artist collection with {len(eps)} episodes...", flush=True)
            res = create_one_collection(entry, active, pubed_map=pubed_map)
            print(f"   -> created season_id={res.get('season_id')} eps={res.get('episodes_online')}/{res.get('episodes_planned')}", flush=True)
            updated.append((title, res.get("episodes_online", 0), res.get("episodes_online", 0)))
            time.sleep(delay)

    # Also auto-create / sync dedicated concert seasons for multi-song concerts in `priority_concerts.json`
    prio_concerts = read_json(ROOT / "work/continuous_pipeline/priority_concerts.json", []) or []
    for entry_p in prio_concerts:
        pslug = entry_p.get("slug") if isinstance(entry_p, dict) else entry_p
        if not pslug:
            continue
        pc_dir = CONCERTS / str(pslug)
        if not (pc_dir / "setlist.json").is_file():
            continue
        pc = Concert(str(pslug))
        if len(pc.song_items()) <= 1 and pc.full_concert_item() is None:
            continue
        cinfo = read_json(pc.info, {})
        c_title = (cinfo.get("title_short") or cinfo.get("title_zh") or cinfo.get("title") or str(pslug)).strip()
        c_artist = (cinfo.get("artist") or "").strip()
        explicit_cname = str(cinfo.get("bili_collection_name") or "").strip()
        season_name = explicit_cname or (f"{c_artist} {c_title}".strip() if (c_artist and c_artist.lower() not in c_title.lower()) else c_title)
        c_eps = []
        cover_cand = None
        fc_it = pc.full_concert_item()
        ordered_items = ([fc_it] if fc_it is not None else []) + list(pc.song_items())
        for it in ordered_items:
            d = pc.song_dir(it)
            pub = read_json(d / "post/publish.json", {})
            bvid = pub.get("bvid") or (pub.get("bilibili") or {}).get("bvid")
            if not bvid or bvid in REJECTED_BVIDS:
                continue
            aid = bvid_to_aid.get(bvid)
            if not aid or aid not in pubed_map:
                continue
            if cover_cand is None:
                bu = read_json(d / "post/bili_upload.json", {})
                cp = Path(bu.get("封面16:9") or pub.get("cover") or "")
                if cp.is_file():
                    cover_cand = cp
            live = pubed_map[aid]
            ep_title = (
                f"【完整全场】{c_title}" if it.get("kind") == "full_concert"
                else _clean_ep_title(it.get("title") or live.get("title") or it["name"])
            )
            c_eps.append({
                "aid": aid,
                "bvid": bvid,
                "cid": live["cid"],
                "title": ep_title,
            })
        if not c_eps:
            continue
        if season_name in season_sections:
            season_id, sec_id, existing_aids = season_sections[season_name]
            missing = [ep for ep in c_eps if ep["aid"] not in existing_aids]
            added_n = 0
            if missing:
                print(f"[SYNC CONCERT] {season_name} (id={season_id}): adding {len(missing)} new episodes...", flush=True)
                skipped = _add_episodes_resilient(sec_id, [{"aid": e["aid"], "cid": e["cid"], "title": e["title"]} for e in missing])
                added_n = len(missing) - len(skipped)
            # Enforce exact concert order: 00_full_concert pinned at Position #1, followed by setlist 01..N
            live_sec = _retry(lambda sec=sec_id: section_state(sec))
            live_eps = live_sec.get("episodes") or []
            aid_to_eid = {e["aid"]: e["id"] for e in live_eps}
            desired_order = [aid_to_eid[ep["aid"]] for ep in c_eps if ep["aid"] in aid_to_eid]
            # Append any extra manual episodes at the end so nothing is lost
            for e in live_eps:
                if e["id"] not in desired_order:
                    desired_order.append(e["id"])
            current_order = [e["id"] for e in live_eps]
            if desired_order and current_order != desired_order:
                print(f"[SORT CONCERT] {season_name} (id={season_id}): pinning exact order ({len(desired_order)} eps, full_concert first if present)...", flush=True)
                _retry(lambda: season_edit("section/edit", {
                    "section": {"id": sec_id, "seasonId": season_id, "title": live_sec.get("section", {}).get("title") or "正片"},
                    "sorts": [{"id": eid, "sort": i} for i, eid in enumerate(desired_order, 1)],
                }))
                updated.append((season_name, added_n, len(desired_order)))
                time.sleep(delay)
            elif added_n:
                updated.append((season_name, added_n, len(live_eps)))
                time.sleep(delay)
        elif cover_cand:
            entry = {
                "kind": "concert",
                "title": season_name,
                "description": f"{c_artist}《{c_title}》4K60高清修复全场演唱会合集（中英字幕）。",
                "episodes": c_eps,
                "master_path": cover_cand,
            }
            print(f"[CREATE CONCERT] {season_name}: creating new concert collection with {len(c_eps)} episodes...", flush=True)
            res = create_one_collection(entry, active, pubed_map=pubed_map)
            updated.append((season_name, res.get("episodes_online", 0), res.get("episodes_online", 0)))
            time.sleep(delay)

    print(f"SYNC_NEW_DONE: updated {len(updated)} collections: {updated}", flush=True)


def _switch_episode_title(season_id, section_id, aid, title, retries=5):
    """Update a single collection episode's display title with rate-limit backoff (non-fatal on locked/removed archives)."""
    cookies = bili_cookies()
    resp = requests.post(
        "https://member.bilibili.com/x2/creative/web/season/switch",
        cookies=cookies,
        params={"csrf": cookies["bili_jct"]},
        headers={"User-Agent": "adele-workflow/1.0",
                 "Referer": "https://member.bilibili.com/platform/upload-manager/ep"},
        json={"season_id": int(season_id), "section_id": int(section_id), "aid": int(aid), "title": title},
        timeout=40,
    )
    resp.raise_for_status()
    res = resp.json()
    code = res.get("code")
    if code in (256000, 20111) and retries > 0:
        print(f"  ⏳ 触发限频 code={code}，等待 60 秒后重试...", flush=True)
        time.sleep(60)
        return _switch_episode_title(season_id, section_id, aid, title, retries - 1)
    return res


def rename_collection_episodes(plan_path, delay=2.5):
    """Apply a verified episode-rename plan to live Bilibili collections, preserving original order and verifying readback."""
    plan = read_json(Path(plan_path), []) or []
    total_renamed = 0
    total_already = 0
    total_failed = []
    cur_delay = max(1.0, float(delay))

    for idx, col in enumerate(plan, 1):
        season_id = int(col["season_id"])
        col_title = col["title"]
        eps = col.get("episodes") or []
        if not eps:
            continue
        sec_ids = sorted({int(e["section_id"]) for e in eps})
        col_renamed = 0
        col_already = 0
        col_failed = 0

        for sec_id in sec_ids:
            sec_eps = [e for e in eps if int(e["section_id"]) == sec_id]
            desired_order = [int(e["aid"]) for e in sec_eps]
            live_state = _retry(lambda s=sec_id: section_state(s))
            sec_title = (live_state.get("section") or {}).get("title") or "正片"
            live_by_aid = {int(e["aid"]): e for e in (live_state.get("episodes") or [])}

            for e in sec_eps:
                aid = int(e["aid"])
                target_title = e["new_title"]
                cur = live_by_aid.get(aid)
                if not cur:
                    continue
                if cur.get("title") == target_title:
                    col_already += 1
                    total_already += 1
                    continue
                t0 = time.time()
                try:
                    res = _retry(lambda a=aid, t=target_title: _switch_episode_title(season_id, sec_id, a, t))
                    if time.time() - t0 > 30:
                        cur_delay = min(6.0, cur_delay + 0.5)
                        print(f"  ℹ 自适应调整间隔 -> {cur_delay:.1f}s", flush=True)
                    if res.get("code") == 0:
                        col_renamed += 1
                        total_renamed += 1
                    else:
                        col_failed += 1
                        total_failed.append((col_title, e.get("bvid"), aid, target_title, res.get("code"), res.get("message")))
                        print(f"  ⚠ [{col_title}] {e.get('bvid')} 改名失败 code={res.get('code')} {res.get('message')}", flush=True)
                except Exception as exc:
                    col_failed += 1
                    total_failed.append((col_title, e.get("bvid"), aid, target_title, "exc", str(exc)[:120]))
                    print(f"  ⚠ [{col_title}] {e.get('bvid')} 异常: {exc}", flush=True)
                time.sleep(cur_delay)

            # Restore exact original episode order if changed by `switch`
            after_state = _retry(lambda s=sec_id: section_state(s))
            after_eps = after_state.get("episodes") or []
            after_by_aid = {int(e["aid"]): e for e in after_eps}
            order_ids = [after_by_aid[aid]["id"] for aid in desired_order if aid in after_by_aid]
            extras = [e["id"] for e in after_eps if int(e["aid"]) not in set(desired_order)]
            full_order = order_ids + extras
            if full_order and full_order != [e["id"] for e in after_eps]:
                _retry(lambda fo=full_order: season_edit("section/edit", {
                    "section": {"id": sec_id, "seasonId": season_id, "title": sec_title, "type": 1},
                    "sorts": [{"id": eid, "sort": i} for i, eid in enumerate(fo, 1)],
                }))
                time.sleep(cur_delay)

        print(f"[{idx}/{len(plan)}] {col_title}: renamed={col_renamed}, already={col_already}, failed={col_failed} (delay={cur_delay:.1f}s)", flush=True)

    print(
        f"RENAME_DONE: renamed={total_renamed}, already={total_already}, failed={len(total_failed)}",
        flush=True,
    )
    if total_failed:
        for f in total_failed:
            print("  FAILED:", f, flush=True)
    return {"renamed": total_renamed, "already": total_already, "failed": total_failed}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", action="store_true", help="生成并打印重建计划，不动线上")
    parser.add_argument("--smoke-one", action="store_true", help="仅测试删除 1 个旧合集并重建 1 个新合集")
    parser.add_argument("--run", action="store_true", help="按安全节奏执行全部删除与重建")
    parser.add_argument("--sync-new", action="store_true", help="将最新投稿的单曲增量补入对应「歌手-精选&MV」合集（不存在则新建）")
    parser.add_argument("--rename-episodes", type=str, default="", help="按计划 JSON 批量更新线上合集单集显示名称并保持原顺序")
    parser.add_argument("--rename-delay", type=float, default=0.35)
    parser.add_argument("--delete-delay", type=float, default=1.5)
    parser.add_argument("--create-delay", type=float, default=2.5)
    args = parser.parse_args()

    if args.rename_episodes:
        rename_collection_episodes(args.rename_episodes, delay=args.rename_delay)
        return

    if args.sync_new:
        sync_new_singles_to_collections(delay=args.delete_delay)
        return

    plan = build_plan() if (args.plan or not PLAN_PATH.is_file()) else read_json(PLAN_PATH)
    if args.plan:
        concerts = [c for c in plan["create_collections"] if c["kind"] == "concert"]
        artists = [c for c in plan["create_collections"] if c["kind"] == "artist"]
        print(f"Delete old -2 seasons: {len(plan['delete_seasons'])}")
        print(f"Create/rebuild collections: {len(plan['create_collections'])} ({len(concerts)} concerts + {len(artists)} artists)")
        print("\n=== Concerts ===")
        for c in concerts:
            print(f"  {c['title']:<32} | eps={len(c['episodes']):2d} | master={'Y' if c.get('master_path') else 'N'} | old={c['old_season_ids']}")
        print("\n=== Artists (-精选&MV) ===")
        for a in artists:
            print(f"  {a['title']:<32} | eps={len(a['episodes']):2d} | master={'Y' if a.get('master_path') else 'N'} | old={a['old_season_ids']}")
        return

    state = read_json(STATE_PATH, {"deleted": [], "created": {}})
    current_seasons = {r["season"]["id"]: r["season"] for r in json.loads(_retry(lambda: batch.season("list", "--json")))}
    by_title = {s["title"]: s for s in current_seasons.values() if s["state"] == 0}

    if args.smoke_one:
        target_del = next((d for d in plan["delete_seasons"] if d["id"] == 9570566), plan["delete_seasons"][0])
        if target_del["id"] in current_seasons:
            batch.season_delete(target_del["id"])
            state["deleted"].append(target_del["id"])
            write_json(STATE_PATH, state)
            print(f"Deleted smoke season {target_del['id']} ({target_del['title']})", flush=True)
            time.sleep(2.0)
        target_new = next(c for c in plan["create_collections"] if c["title"] == "Lorde-Austin-26")
        res = create_one_collection(target_new, by_title)
        state["created"][target_new["title"]] = res
        write_json(STATE_PATH, state)
        print("Smoke created:", json.dumps(res, ensure_ascii=False), flush=True)
        return

    if args.run:
        # Phase 1: delete all remaining old -2 seasons (never touch protected IDs)
        for idx, d in enumerate(plan["delete_seasons"], 1):
            sid = d["id"]
            if sid in PROTECTED_SEASON_IDS or sid not in current_seasons:
                continue
            print(f"[DEL {idx:2d}/{len(plan['delete_seasons'])}] id={sid} ({d['title']})", flush=True)
            try:
                _retry(lambda s=sid: batch.season_delete(s))
            except ValueError as exc:
                # If an earlier attempt deleted it before RemoteDisconnected, check online state
                refreshed = {r["season"]["id"] for r in json.loads(_retry(lambda: batch.season("list", "--json")))}
                if sid in refreshed:
                    raise
            state["deleted"].append(sid)
            write_json(STATE_PATH, state)
            time.sleep(args.delete_delay)

        # Refresh active seasons list and live public archives before Phase 2
        active = {r["season"]["title"]: r["season"] for r in json.loads(_retry(lambda: batch.season("list", "--json"))) if r["season"]["state"] == 0}
        pubed_map = fetch_live_pubed_archives()
        print(f"Loaded {len(pubed_map)} live public archives for pre-filtering.", flush=True)

        # Phase 2: create & populate all new concert & artist collections
        for idx, entry in enumerate(plan["create_collections"], 1):
            t = entry["title"]
            prev = state["created"].get(t)
            if prev and prev.get("status") != "failed" and (prev.get("episodes_online", 0) >= prev.get("episodes_planned", 1) or prev.get("status") == "empty_skipped"):
                print(f"[SKIP {idx:2d}/{len(plan['create_collections'])}] {t} already done ({prev.get('episodes_online', 0)} eps)", flush=True)
                continue
            print(f"[ADD {idx:2d}/{len(plan['create_collections'])}] {t} ({len(entry['episodes'])} planned)...", flush=True)
            res = create_one_collection(entry, active, pubed_map=pubed_map)
            state["created"][t] = res
            write_json(STATE_PATH, state)
            print(f"   -> season_id={res.get('season_id')} state={res.get('state')} eps={res.get('episodes_online')}/{res.get('episodes_planned')}", flush=True)
            time.sleep(args.create_delay)

        print("ALL DONE!", flush=True)


if __name__ == "__main__":
    main()
