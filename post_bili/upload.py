#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
B 站投稿，两步，中间只看一个完整的投稿 JSON（post/bili_upload.json）：

  1) 生成  python post_bili/upload.py posts/lorde_acl2026/01_royals
     从投稿草稿 + 成品 + 审核页选的封面 + DEFAULTS 拼出要提交的全部字段，写 post/bili_upload.json 并检查。
     已经有这个文件就不覆盖（你可能手改过），要按草稿重新生成加 --rebuild。
  2) 上传  python post_bili/upload.py posts/lorde_acl2026/01_royals --submit
     只读 post/bili_upload.json，原样提交；先检查，有一项不过就不投。

bili_upload.json 的 key 是 B 站投稿页上的名称（视频文件、封面、标题、类型、转载来源、分区、标签、简介、定时发布、
可见范围、Hi-Res无损、杜比音效、UP主水印、禁止转载、充电），值也是投稿页上的说法；要改哪项直接改这个文件。

读（生成时）：
  单曲   post/<name>.json（make_meta.py）           演唱会 post_draft.json（live/package.py）
  成品   post/<name> 4K60FPS Sub-WaterMark.mp4      封面 = post/<name>_cover_picked_<时间>.png 里最新的一张
写：
  post/bili_upload.json   要提交的全部字段
  post/publish.json       稿件号、提交时间、提交的全部字段；有这个文件就不再重复投（--again 才投）
  logs/publish_<时间>.log biliup 的完整输出
"""

import argparse
import os
import json
import re
import random
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
BILIUP = ROOT / "bin" / "biliup"
COOKIES = ROOT / "post_bili" / "cookies.json"
POSTING_STATE = ROOT / "work" / "bili-posting" / "pacing.json"
POSTING_INTERVAL = (480, 600)
POSTING_GROUP_SIZE = 6
POSTING_GROUP_REST = (780, 900)  # 每第 6 首之后，在组内间隔之上再多 5 分钟
# 三次实测都在连续投满约 51 首后被限，之后 30 多小时内的提交都被拒；半小时后再试只会白白多被拒几次。
POSTING_RATE_LIMIT_REST = 24 * 3600
POSTING_RATE_LIMIT_EXIT = 75

# 每次投稿固定的选项（对应 B 站投稿页上的勾选项），要改默认就改这里；字段名是 B 站投稿接口的
DEFAULTS = {
    "tid": 29,              # 分区：音乐 > 音乐现场（旧版分区号）
    "tid_v2": None,         # 新版分区号：登录后 --types 查出「音乐」对应的再填；None 不提交
    "copyright": 1,         # 1 自制 / 2 转载（转载必须有来源）
    "lossless_music": 1,    # Hi-Res 无损：开（成品音轨必须是 FLAC）
    "dolby": 1,             # 杜比音效：开
    "watermark": 0,         # B 站自动加的「UP 主水印」：不加（成品里已经有自己的 logo / 水印）
    "no_reprint": 0,        # 禁止转载声明：只对自制稿有意义，转载稿不开
    "charging_pay": 0,      # 充电：不开
    "is_only_self": 0,      # 仅自己可见：不开（公开）
    # 参与话题（投稿页上带 # 的蓝色标签，只能点选，不能打字）：音乐区年度活动「音乐分享官」。
    # 话题号 / 活动号从投稿页推荐话题的接口查（topics()）；话题名也要放进标签里
    "topic": "音乐分享官", "topic_id": 3878, "mission_id": 4072303,
}
# bili_upload.json 的字段：key 是 B 站投稿页上的名称，值也写成投稿页上的说法；上传前换成接口字段（API）
COPYRIGHT = {"自制": 1, "转载": 2}
VISIBLE = {"公开": 0, "仅自己可见": 1}
SWITCHES = [("Hi-Res无损", "lossless_music"), ("杜比音效", "dolby"), ("UP主水印", "watermark"), ("禁止转载", "no_reprint"),
            ("充电", "charging_pay")]
TID_NAMES = {29: "音乐 > 音乐现场"}   # 分区号 -> 投稿页上的名称（只给人看，提交用分区号）
KEYS = ["视频文件", "封面16:9", "封面4:3", "标题", "类型", "转载来源", "分区", "分区名称", "新版分区", "话题", "话题ID", "活动ID",
        "标签", "简介", "定时发布", "可见范围"] + [k for k, _ in SWITCHES]


def to_page(f):
    """接口字段 -> bili_upload.json（中文 key）。"""
    out = {"视频文件": f["video"], "封面16:9": f["cover"], "封面4:3": f["cover43"], "标题": f["title"], "标题字符数": len(f["title"]),
           "类型": {v: k for k, v in COPYRIGHT.items()}[f["copyright"]], "转载来源": f["source"],
           "分区": f["tid"], "分区名称": TID_NAMES.get(f["tid"], ""), "新版分区": f["tid_v2"],
           "话题": f["topic"], "话题ID": f["topic_id"], "活动ID": f["mission_id"], "标签": f["tag"], "简介": f["desc"],
           "定时发布": datetime.fromtimestamp(f["dtime"]).strftime("%Y-%m-%d %H:%M") if f["dtime"] else "",
           "可见范围": {v: k for k, v in VISIBLE.items()}[f["is_only_self"]]}
    out.update({k: bool(f[api]) for k, api in SWITCHES})
    return out


def dump(j):
    """bili_upload.json 的写法：每项一行（标签也横着放一行），行首空一格。"""
    # 派生展示字段，每次序列化重算；from_page 不向投稿接口传递此字段。
    j = {k: v for k, v in j.items() if k != "标题字符数"}
    if "简介" in j:
        j["简介字符数"] = len(j["简介"])
    if "标题" in j:
        j = {key: value for k, v in j.items()
             for key, value in ([(k, v), ("标题字符数", len(v))] if k == "标题" else [(k, v)])}
    return "{\n" + ",\n".join(f" {json.dumps(k, ensure_ascii=False)}: {json.dumps(v, ensure_ascii=False)}"
                               for k, v in j.items()) + "\n}\n"


def from_page(j):
    """bili_upload.json（中文 key）-> 接口字段；写错的值直接报错退出。"""
    # Older reviewed exports predate the optional activity fields.
    missing = [k for k in KEYS if k not in j and k not in ("话题", "话题ID", "活动ID")]
    if missing:
        sys.exit(f"bili_upload.json 缺：{missing}")
    if j["类型"] not in COPYRIGHT or j["可见范围"] not in VISIBLE:
        sys.exit(f"类型只能是 {'/'.join(COPYRIGHT)}，可见范围只能是 {'/'.join(VISIBLE)}")
    f = {"video": j["视频文件"], "cover": j["封面16:9"], "cover43": j["封面4:3"], "title": j["标题"], "copyright": COPYRIGHT[j["类型"]],
         "source": j["转载来源"] or "", "tid": int(j["分区"]), "tid_v2": j["新版分区"] or None, "tag": list(j["标签"]),
         "topic": j.get("话题") or "", "topic_id": j.get("话题ID") or None, "mission_id": j.get("活动ID") or None,
         "desc": j["简介"], "dtime": dtime_of(j["定时发布"]) if j["定时发布"] else None, "is_only_self": VISIBLE[j["可见范围"]],
         "minimalist": bool(j.get("极简模式")),
         "compliance_sanitized": bool(j.get("合规删句"))}
    f.update({api: int(bool(j[k])) for k, api in SWITCHES})
    return f


# 标签固定格式：{歌手中文名} {歌手英文名} {演唱会名} + 下面这几个
TAGS_FIXED = ["音乐分享官", "中英字幕", "高清修复"]
from workflow.templates import TITLE_MAX, DESC_MIN, DESC_MIN_ACCEPTED, DESC_MAX, TAG_MAX, TAG_LEN, INTRO_SECTIONS, normalize_tags, tags_for_genre
DTIME_MIN = 4 * 3600        # 定时发布至少在提交后 4 小时


def read_json(p, default=None):
    p = Path(p)
    return json.loads(p.read_text()) if p.exists() else default


def song_dir(arg):
    """posts/<名> 或 posts/<场次>/<歌>，也接受省掉 posts/ 的写法。"""
    for d in (Path(arg), ROOT / arg, ROOT / "posts" / arg):
        if d.is_dir():
            return d.resolve()
    sys.exit(f"找不到歌曲目录：{arg}")


def load_post(d):
    """返回 (投稿 JSON, 转载来源, (歌手中文名, 歌手英文名, 演唱会名))。
    单曲用 post/<name>.json，演唱会里的一首用 post_draft.json（歌手、演唱会名看 concert.json）。"""
    single = read_json(d / "post" / f"{d.name}.json")
    if single:
        song = single.get("song") or {}
        names = (song.get("artist_zh"), song.get("artist"), (single.get("performance") or {}).get("event"))
        return single, (single.get("source") or {}).get("url") or "", names
    draft = read_json(d / "post_draft.json")
    if draft:
        concert = read_json(ROOT / "concerts" / d.parent.name / "concert.json", {})
        names = (concert.get("artist_zh"), concert.get("artist"), concert.get("title_zh") or concert.get("title"))
        return draft, concert.get("source_url") or "", names
    sys.exit(f"{d} 下没有投稿 JSON（单曲 post/{d.name}.json，演唱会 post_draft.json）")


def description(post):
    """Use the three canonical sections; intro_text is a legacy fallback only."""
    intro = post.get("intro") or {}
    sections = [intro.get(k) for k in INTRO_SECTIONS]
    if all(isinstance(x, str) and x.strip() for x in sections):
        return "\n\n".join(x.strip() for x in sections)
    if post.get("intro_text"):
        return post["intro_text"].strip()
    return "\n\n".join(x.strip() for x in sections if isinstance(x, str) and x.strip())


def picked_cover(d, post, r43=False):
    """审核页选定的封面（16:9：post/<name>_cover_picked_<日时分>.png，4:3：..._cover_picked_4x3_<日时分>.png，取最新）；
    没有再用投稿 JSON 里的 files.cover / files.cover_4x3。"""
    picks = sorted(p for p in (d / "post").glob(f"{d.name}_cover_picked_*.png") if ("_4x3_" in p.name) == r43)
    if picks:
        return picks[-1]
    cover = (post.get("files") or {}).get("cover_4x3" if r43 else "cover")
    return ROOT / cover if cover and (ROOT / cover).exists() else None


def probe(video):
    """成品规格：分辨率、帧率、音频编码和采样参数。"""
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                        "stream=codec_type,codec_name,width,height,r_frame_rate,sample_rate,bits_per_raw_sample,sample_fmt",
                        "-of", "json", str(video)], capture_output=True, text=True)
    streams = json.loads(r.stdout or "{}").get("streams", [])
    v = next((s for s in streams if s["codec_type"] == "video"), {})
    a = next((s for s in streams if s["codec_type"] == "audio"), {})
    return v, a


def check_spec(video):
    """4K60 + FLAC 48kHz/24bit（Hi-Res 必须 FLAC）。不对就报错，不投。"""
    v, a = probe(video)
    num, den = (v.get("r_frame_rate") or "0/1").split("/")
    fps = float(num) / float(den or 1)
    bits = a.get("bits_per_raw_sample") or ("24" if a.get("sample_fmt") == "s32" else "")
    problems = []
    if (v.get("width"), v.get("height")) != (3840, 2160):
        problems.append(f"分辨率 {v.get('width')}x{v.get('height')}，不是 3840x2160")
    if abs(fps - 60) > 0.1:
        problems.append(f"帧率 {fps:.2f}，不是 60")
    if a.get("codec_name") != "flac":
        problems.append(f"音频 {a.get('codec_name')}，不是 FLAC（Hi-Res 必须 FLAC）")
    if a.get("sample_rate") != "48000" or str(bits) != "24":
        problems.append(f"音频 {a.get('sample_rate')}Hz / {bits or '?'}bit，不是 48kHz/24bit")
    return f"{v.get('width')}x{v.get('height')} {fps:.0f}fps · {a.get('codec_name')} {a.get('sample_rate')}Hz/{bits}bit", problems


def tags_of(names, *, genre=None, event_en="", event_zh="", subtitle_label=None):
    if genre:
        return tags_for_genre(genre, names, event_en=event_en, event_zh=event_zh, subtitle_label=subtitle_label)
    return normalize_tags([*names, *TAGS_FIXED])


def dtime_of(at):
    """--at "2026-10-25 20:00"（本机时区）-> 10 位时间戳；必须晚于现在 4 小时。"""
    return int(datetime.strptime(at, "%Y-%m-%d %H:%M").timestamp())


def generate(d, a):
    """从投稿草稿、成品、封面和 DEFAULTS 拼出完整的投稿内容（bili_upload.json 的格式）。"""
    post, source, names = load_post(d)
    from workflow.bili_title import detect_content_genre, for_post, split_artist_names, subtitle_label_for_dir
    from workflow.artist_nicknames import artist_nicknames
    post = {**post, "title": for_post(d, post)}
    video = d / "post" / f"{d.name} 4K60FPS Sub-WaterMark.mp4"
    cover = Path(a.cover).resolve() if a.cover else picked_cover(d, post)
    rel = lambda p: path_label(p) if p else None
    song_meta = post.get("song") or {}
    perf_meta = post.get("performance") or {}
    artist_en_raw = song_meta.get("artist") or (names[1] or "")
    artist_zh_raw = song_meta.get("artist_zh") or (names[0] or "")
    ev_en_raw = perf_meta.get("event_en") or ""
    ev_zh_raw = perf_meta.get("event_zh") or perf_meta.get("event") or (names[2] or "")
    genre = detect_content_genre(artist_en_raw, artist_zh_raw, ev_en_raw, ev_zh_raw, song_meta.get("title") or "", d.parent.name)
    sub_lbl = subtitle_label_for_dir(d, genre=genre)
    # Search keywords removed from title live cleanly in Tags (all artists, nicknames, song translation, event names)
    en_artists = split_artist_names(artist_en_raw)
    nick_tags = [artist_nicknames(en)[0] for en in en_artists if artist_nicknames(en)]
    default_tag_pool = [
        *names, *en_artists, *nick_tags,
        song_meta.get("title_zh"), ev_en_raw, ev_zh_raw,
        DEFAULTS["topic"], *post.get("tags", []),
    ]
    saved_prefs_tags = read_json(d / "presentation_preferences.json", {}).get("tags")
    c_info = read_json(ROOT / "concerts" / d.parent.name / "concert.json", {}) or {}
    sj_info = read_json(d / "song.json", {}) or {}
    empty_desc = bool(c_info.get("empty_desc") or sj_info.get("empty_desc"))
    f = {**DEFAULTS, "video": rel(video), "cover": rel(cover), "cover43": rel(picked_cover(d, post, r43=True)), "title": post.get("title") or "",
         "desc": "" if empty_desc else description(post),
         "tag": tags_of(saved_prefs_tags or default_tag_pool, genre=genre, event_en=ev_en_raw, event_zh=ev_zh_raw, subtitle_label=sub_lbl), "source": a.source if a.source is not None else source,
         "dtime": int(datetime.strptime(a.at, "%Y-%m-%d %H:%M").timestamp()) if a.at else None}
    if empty_desc:
        f["minimalist"] = True
    if a.tid:
        f["tid"] = a.tid
    if a.tid_v2:
        f["tid_v2"] = a.tid_v2
    if a.only_self:
        f["is_only_self"] = 1
    from workflow.delivery_bundle import posting_paths
    paths = posting_paths(d)["bilibili"]
    page = to_page(f)
    if f.get("minimalist"):
        page["极简模式"] = True
    from workflow.bili_title import apply_submission_names
    apply_submission_names(page, d, post)
    if paths["input_video_path"]:
        page["视频文件"] = paths["input_video_path"]
    if paths["generated_cover_paths"]:
        page["已生成封面路径"] = paths["generated_cover_paths"]
    if paths.get("render_host"):
        page["制作机器"] = paths["render_host"]
    from workflow.posting_cover import active_cover_set, cover_path
    released = active_cover_set(d)
    for field, ratio in (("封面16:9", "16x9"), ("封面4:3", "4x3")):
        source = released.get(("bili-ai", ratio), page[field])
        if ratio == "16x9" and a.cover:
            source = cover
        page[field] = cover_path(d, source, "bili", ratio)
    return page


def _allows_empty_desc(f, directory=None):
    if f.get("minimalist"):
        return True
    if directory is not None:
        c_info = read_json(ROOT / "concerts" / Path(directory).parent.name / "concert.json", {}) or {}
        sj_info = read_json(Path(directory) / "song.json", {}) or {}
        if c_info.get("empty_desc") or sj_info.get("empty_desc"):
            return True
    return False


def check(f, directory=None):
    """提交前检查：有一项不过就不投。返回 (成品规格, 问题列表)。"""
    errors, spec = [], ""
    title, desc, tags = f.get("title") or "", f.get("desc") or "", f.get("tag") or []
    if not title or len(title) > TITLE_MAX:
        errors.append(f"标题 {len(title)} 字（要 1~{TITLE_MAX} 字）")
    if _allows_empty_desc(f, directory):
        if len(desc) > DESC_MAX:
            errors.append(f"简介 {len(desc)} 字（极简模式不可超过 {DESC_MAX} 字）")
    elif f.get("compliance_sanitized"):
        if not 1 <= len(desc) <= DESC_MAX:
            errors.append(f"简介 {len(desc)} 字（合规删句后须为 1~{DESC_MAX} 字）")
    elif not DESC_MIN_ACCEPTED <= len(desc) <= DESC_MAX:
        errors.append(f"简介 {len(desc)} 字（要 {DESC_MIN_ACCEPTED}~{DESC_MAX} 字）")
    if f.get("topic") and f["topic"] not in tags:
        errors.append(f"参与了话题「{f['topic']}」，标签里也要有它")
    if len(tags) > TAG_MAX or any(len(t) > TAG_LEN for t in tags):
        errors.append(f"标签最多 {TAG_MAX} 个、每个不超过 {TAG_LEN} 字")
    if any("," in t or "，" in t for t in tags):
        errors.append("标签不能包含逗号（B站会按逗号拆成多个标签）")
    from workflow.compliance import upload_compliance_errors, scan_text_rules
    if directory is not None:
        errors.extend(upload_compliance_errors(directory, f))
    else:
        quick = scan_text_rules({"title": title, "tags": " ".join(tags), "desc": desc})
        if quick["level"] == "block":
            errors.append(f"投稿文案命中高危红线（🔴 BLOCK）：{'；'.join(quick['points'][:2])}")
    if f.get("copyright") == 2 and not f.get("source"):
        errors.append("类型是「转载」必须填「转载来源」；不填来源就把类型改成「自制」")
    if not f.get("cover") or not (ROOT / f["cover"]).exists():
        errors.append("没有 16:9 封面：先在审核页选封面，或在 bili_upload.json 里填「封面16:9」")
    if not f.get("cover43") or not (ROOT / f["cover43"]).exists():
        errors.append("没有 4:3 封面：先在审核页选封面，或在 bili_upload.json 里填「封面4:3」")
    if f.get("dtime") and f["dtime"] - time.time() < DTIME_MIN:
        errors.append("定时发布离现在不到 4 小时，B 站不收")
    video = ROOT / (f.get("video") or "")
    if not f.get("video") or not video.exists():
        errors.append(f"成品不存在：{f.get('video')}")
    else:
        spec, problems = check_spec(video)
        errors += problems
    return spec, errors


def bili_cookies():
    if not COOKIES.exists():
        sys.exit("还没登录：在终端跑 bin/biliup -u post_bili/cookies.json login")
    return {c["name"]: c["value"] for c in read_json(COOKIES)["cookie_info"]["cookies"]}


def upload_cover(path):
    """封面图传到 B 站（网页投稿页传封面的接口），返回图片地址。biliup 只管 16:9 封面，4:3 封面靠这个先传上去，
    再把地址作为 cover43 塞进投稿字段。图转成 JPEG 再传（PNG 太大）。"""
    import base64
    import io
    import requests
    from PIL import Image
    buf = io.BytesIO()
    Image.open(ROOT / path).convert("RGB").save(buf, "JPEG", quality=95)
    import time
    jar = bili_cookies()
    payload = {"cover": "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode(), "csrf": jar.get("bili_jct", "")}
    headers = {"User-Agent": "Mozilla/5.0", "Referer": "https://member.bilibili.com/platform/upload/video/frame"}
    r = None
    for attempt in range(3):
        try:
            r = requests.post("https://member.bilibili.com/x/vu/web/cover/up", cookies=jar, timeout=60,
                              headers=headers, data=payload)
            break
        except (requests.exceptions.ConnectionError, requests.exceptions.Timeout):
            if attempt < 2:
                time.sleep(3.0 * (attempt + 1))
                continue
            raise
    j = r.json()
    if j.get("code") != 0 or not (j.get("data") or {}).get("url"):
        sys.exit(f"4:3 封面上传失败：B 站返回 {j.get('code')} {j.get('message')}（登录过期就 renew 或重新 login）")
    return j["data"]["url"]


def command(f, line=None, cover43_url=None):
    """bili_upload.json -> biliup upload 命令。走网页投稿接口（--submit web）：4:3 封面（cover43）和
    UP 主水印（watermark）都是网页投稿页的字段，客户端接口不认；biliup 没有这两项的参数，走 --extra-fields。"""
    extra = {"watermark": {"state": f["watermark"]}}
    if f.get("topic_id"):   # 参与话题：网页投稿页点选话题时提交的就是这两项
        extra.update({"topic_id": f["topic_id"], "topic_detail": {"from_topic_id": f["topic_id"], "from_source": "arc.web.recommend"}})
    if cover43_url:
        extra["cover43"] = cover43_url
    cmd = [str(BILIUP), "-u", str(COOKIES), "upload", "--submit", "web",
           "--title", f["title"], "--desc", f["desc"], "--tag", ",".join(f["tag"]), "--cover", str(ROOT / f["cover"]),
           "--tid", str(f["tid"]), "--copyright", str(f["copyright"]),
           "--hires", str(f["lossless_music"]), "--dolby", str(f["dolby"]),
           "--no-reprint", str(f["no_reprint"]), "--charging-pay", str(f["charging_pay"]),
           "--extra-fields", json.dumps(extra)]
    if f.get("source"):
        cmd += ["--source", f["source"]]
    if f.get("mission_id"):
        cmd += ["--mission-id", str(f["mission_id"])]
    if f.get("tid_v2"):
        cmd += ["--tid-v2", str(f["tid_v2"])]
    if f.get("is_only_self"):
        cmd += ["--is-only-self", "1"]
    if f.get("dtime"):
        cmd += ["--dtime", str(f["dtime"])]
    if line:
        cmd += ["--line", line]
    return cmd + [str(ROOT / f["video"])]


def path_label(path):
    """Keep project-relative labels, allowing external storage paths too."""
    path = Path(path)
    try:
        return str(path.relative_to(ROOT))
    except ValueError:
        return str(path)


def show(d, f, spec, errors):
    print(f"投稿 JSON  {path_label(d / 'post' / 'bili_upload.json')}")
    print(f"成品      {f['video']}  {spec}")
    print(f"封面      16:9 {f['cover']}\n          4:3  {f['cover43']}")
    print(f"标题      ({len(f['title'])} 字) {f['title']}")
    print(f"标签      ({len(f['tag'])} 个) {'，'.join(f['tag'])}")
    print(f"话题      {f['topic'] or '不参与'}" + (f"（话题号 {f['topic_id']}，活动号 {f['mission_id']}）" if f.get("topic_id") else ""))
    on = lambda x: "开" if x else "关"
    print(f"分区      {f['tid']} {TID_NAMES.get(f['tid'], '')}" + (f" tid_v2={f['tid_v2']}" if f["tid_v2"] else "")
          + f"   类型 {'转载' if f['copyright'] == 2 else '自制'}   来源 {f['source'] or '（空）'}")
    print(f"选项      Hi-Res {on(f['lossless_music'])}   杜比 {on(f['dolby'])}   B 站水印 {on(f['watermark'])}"
          f"   禁止转载 {on(f['no_reprint'])}   充电 {on(f['charging_pay'])}")
    when = datetime.fromtimestamp(f["dtime"]).strftime("%Y-%m-%d %H:%M") if f["dtime"] else "审核通过后立即"
    print(f"可见      {'仅自己可见' if f['is_only_self'] else '公开'}   发布时间 {when}")
    print(f"简介      ({len(f['desc'])} 字)\n" + "\n".join("  │ " + x for x in f["desc"].splitlines()))
    for e in errors:
        print(f"✗ {e}")


def paced(action):
    """Run one outward Bilibili write under the shared posting cadence.

    Uploads, video replacements, title and cover edits all draw from the same
    pacing state, so a mix of them can never exceed the agreed rate.
    """
    from workflow.live.paths import read_json, write_json
    from workflow.runtime import locked

    with locked(POSTING_STATE.with_suffix(".lock"), blocking=True):
        state = read_json(POSTING_STATE, {})
        if state.get("cooldown_until", 0) > time.time():
            resume = datetime.fromtimestamp(state["cooldown_until"]).strftime("%m-%d %H:%M")
            print(f"B 站投稿频率限制仍在冷却，{resume} 之前不提交，保留队列。", file=sys.stderr, flush=True)
            raise SystemExit(POSTING_RATE_LIMIT_EXIT)
        while (wait := state.get("next_at", 0) - time.time()) > 0:
            time.sleep(wait)

        count = (state.get("group_progress", 0) + 1) % POSTING_GROUP_SIZE
        interval = POSTING_INTERVAL if count else POSTING_GROUP_REST
        gap = random.randint(*interval)
        state = {"group_progress": count, "next_at": time.time() + gap}
        write_json(POSTING_STATE, state)
        try:
            return action()
        except SystemExit as error:
            if error.code == POSTING_RATE_LIMIT_EXIT:
                state["cooldown_until"] = time.time() + POSTING_RATE_LIMIT_REST
            raise
        finally:
            state["next_at"] = time.time() + gap
            write_json(POSTING_STATE, state)


def submit(d, fields, cmd):
    """Serialize submissions and preserve the posting cadence across restarts."""
    return paced(lambda: submit_video(d, fields, cmd))


def submit_video(d, fields, cmd):
    """跑 biliup，输出同时打到终端和 logs/publish_<时间>.log，抓稿件号写 post/publish.json。"""
    from post_bili.receipt import save_new_receipt, video_identity
    identity = video_identity(d, fields["video"])
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    log = d / "logs" / f"publish_{stamp}.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    out = []
    with log.open("w") as fh, subprocess.Popen(cmd, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                               text=True, bufsize=1, env={**os.environ, "RUST_LOG": "info"}) as p:
        for line in p.stdout:
            sys.stdout.write(line)
            sys.stdout.flush()
            fh.write(line)
            fh.flush()
            out.append(line)
    text = "".join(out)
    bvid = (re.findall(r"BV[0-9A-Za-z]{10}", text) or [None])[-1]
    aid = (re.findall(r"\baid\W{0,3}(?:Number\()?(\d+)", text) or [None])[-1]   # biliup 输出 "aid": Number(117493410567800)
    if p.returncode != 0 or not (bvid or aid):
        if "投稿过于频繁" in text or re.search(r"ResponseData\s*\{\s*code:\s*(?:137022|601)\b", text):
            print("B 站提示投稿过于频繁，暂停后续派工。", file=sys.stderr, flush=True)
            raise SystemExit(POSTING_RATE_LIMIT_EXIT)
        sys.exit(f"未取得投稿回执，需核对平台后再决定重试（退出码 {p.returncode}），完整输出见 {path_label(log)}")
    rec = {"bvid": bvid, "aid": int(aid) if aid else None, "submitted_at": datetime.now().isoformat(timespec="seconds"),
           "log": path_label(log), **fields, "video_identity": identity}
    save_new_receipt(d, rec)
    print(f"已提交 {bvid or 'av' + str(aid)}，记录在 {path_label(d / 'post' / 'publish.json')}")


def topics(keyword):
    """按关键词查投稿页的话题（话题号 topic_id、挂着的活动号 mission_id），填进 bili_upload.json 的话题 / 话题ID / 活动ID。"""
    import requests
    jar = bili_cookies()
    r = requests.get("https://member.bilibili.com/x/vupre/web/topic/search", cookies=jar, timeout=20,
                     params={"keywords": keyword, "page_size": 20, "offset": 0},
                     headers={"User-Agent": "Mozilla/5.0", "Referer": "https://member.bilibili.com/platform/upload/video/frame"}).json()
    if r.get("code") != 0:
        sys.exit(f"B 站返回 {r.get('code')}：{r.get('message')}（登录过期就 renew 或重新 login）")
    for t in ((r.get("data") or {}).get("result") or {}).get("topics") or []:
        print(f"{t.get('topic_name') or t.get('name')}  话题ID {t.get('topic_id') or t.get('id')}  活动ID {t.get('mission_id') or '-'}"
              f"  {(t.get('description') or '')[:40]}")


def types():
    """用登录凭证向 B 站要投稿分区表（投稿页用的同一个接口），打印各分区的 id；新版分区（tid_v2）如果返回了也一起打。"""
    import requests
    jar = bili_cookies()
    r = requests.get("https://member.bilibili.com/x/vupre/web/archive/pre", cookies=jar,
                     headers={"User-Agent": "Mozilla/5.0", "Referer": "https://member.bilibili.com/"}, timeout=20).json()
    if r.get("code") != 0:
        sys.exit(f"B 站返回 {r.get('code')}：{r.get('message')}（登录过期就 renew 或重新 login）")
    data = r.get("data") or {}
    for key in [k for k in data if "type" in k.lower()]:   # typelist 是旧版；新版分区的键名以返回为准
        print(f"== {key}")
        for t in data[key] if isinstance(data[key], list) else []:
            print(f"{t.get('id')}  {t.get('name')}")
            for c in t.get("children") or []:
                print(f"    {c.get('id')}  {c.get('name')}  {(c.get('desc') or '')[:40]}")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("song", nargs="?", help="歌曲目录：posts/<名> 或 posts/<场次>/<歌>")
    p.add_argument("--types", action="store_true", help="查 B 站投稿分区表（要先登录），用来确认 tid / tid_v2")
    p.add_argument("--topics", metavar="关键词", help="查投稿话题的话题ID / 活动ID（如 --topics 音乐4K）")
    p.add_argument("--submit", action="store_true", help="读 post/bili_upload.json 上传；不加只生成 / 检查")
    p.add_argument("--rebuild", action="store_true", help="已有 bili_upload.json 也按草稿重新生成（手改的会被覆盖）")
    p.add_argument("--only-self", action="store_true", help="生成时：仅自己可见")
    p.add_argument("--at", help='生成时：定时发布，本机时间 "YYYY-MM-DD HH:MM"，至少晚于提交 4 小时')
    p.add_argument("--source", help="生成时：转载来源，覆盖投稿 JSON / concert.json 里的")
    p.add_argument("--cover", help="生成时：封面图，覆盖审核页选定的")
    p.add_argument("--tid", type=int, help=f"生成时：投稿分区，默认 {DEFAULTS['tid']}（音乐 > 音乐现场）")
    p.add_argument("--tid-v2", type=int, help="生成时：新版投稿分区号")
    p.add_argument("--line", help="上传线路（biliup upload --help 里列的），默认自动选")
    p.add_argument("--again", action="store_true", help="已经有 post/publish.json 也再投一次")
    a = p.parse_args()
    if a.types:
        return types()
    if a.topics:
        return topics(a.topics)
    if not a.song:
        p.error("要给歌曲目录")

    d = song_dir(a.song)
    from post_bili.receipt import receipt_matches, archive_stale_receipt, video_identity
    done = read_json(d / "post" / "publish.json")
    if done and receipt_matches(d, done) and not a.again:
        sys.exit(f"已经投过：{done.get('bvid') or done.get('aid')}（{done.get('submitted_at')}），要再投加 --again")
    if done and not receipt_matches(d, done):
        archive_stale_receipt(d)
        print("旧成片回执已保留到 publish-history，本次新成品需要独立投稿")
    jf = d / "post" / "bili_upload.json"
    if a.submit:
        if not jf.exists():
            sys.exit(f"没有 {path_label(jf)}：先不加 --submit 跑一次生成，看过再上传")
    elif not jf.exists() or a.rebuild:
        jf.write_text(dump(generate(d, a)))
        print(f"已生成 {path_label(jf)}")
    else:
        print(f"已有 {path_label(jf)}，按它检查（要按草稿重新生成加 --rebuild）")
    page = read_json(jf)
    from workflow.bili_title import apply_submission_names
    apply_submission_names(page, d, load_post(d)[0])
    f = from_page(page)
    video_identity(d, f["video"])
    spec, errors = check(f, directory=d)
    policy = read_json(d / "metadata_policy.json")
    if policy is not None:
        if __package__:
            from .metadata_quality import issues
        else:
            from metadata_quality import issues
        errors.extend(issues(f, policy))
    show(d, f, spec, errors)
    if errors:
        sys.exit(1)
    if not a.submit:
        print("\n检查通过。确认 bili_upload.json 无误后加 --submit 上传。")
        return
    if not BILIUP.exists():
        sys.exit("没有 bin/biliup，先跑 post_bili/install.sh")
    bili_cookies()   # 没登录就退出
    url43 = upload_cover(f["cover43"])
    print(f"4:3 封面已上传：{url43}")
    submit(d, {**f, "cover43_url": url43}, command(f, a.line, url43))


if __name__ == "__main__":
    main()
