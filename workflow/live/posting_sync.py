"""署名与投稿标题的标准刷新：登记资料（concert.json）或标题模板变了之后，让整场已有的投稿资料跟上。

    .venv/bin/python -m workflow.live refresh-posting <场次> [--songs 目录名 ...]

每首歌依次做（都不调模型，不占机器槽位，所以长时间制作任务在跑时也能用）：
  1. 歌手中文名按登记统一：整场登记的 artist_zh 用于这场的主唱本人；人工署名（vertical_preview.json 的
     cover_artist_zh）优先；嘉宾和合作者不继承。草稿里模型生成的不同写法会被改成登记的写法，标签里的旧写法一起换。
  2. 字幕片头卡里的歌手名（翻译记录的 title_zh）跟着改并重导字幕，复用 title_translation.sync。
  3. 走一遍投稿阶段（草稿标题和简介、核验、投稿打包文件），标题取当前模板。
  4. 封面文案里还留着旧歌手名的，只报告，不自动重排封面。
正在制作的歌（.workflow-job.lock 被占用）跳过并报告，等它做完再运行一次。
"""

import json
import re

from workflow.runtime import locked

from .paths import read_json, write_json

CJK = re.compile(r"[㐀-鿿]")


def _norm(value):
    return " ".join(str(value or "").casefold().split())


def registered_artist_zh(info, item, song, manual=None):
    """这首歌应该用的歌手中文名；没有可用的登记返回 None。
    人工署名优先；其次是整场登记的 artist_zh（只给主唱本人）；最后查全局规范译名表。"""
    if manual and CJK.search(manual):
        return manual
    registered = (info.get("artist_zh") or "").strip()
    english = song.get("artist") or item.get("artist") or info.get("artist")
    if CJK.search(registered) and _norm(english) == _norm(info.get("artist")):
        return registered
    from workflow.artist_credit import canonical_artist_zh
    return canonical_artist_zh(english)


def retag(tags, old, new):
    """标签里的旧写法换成新写法，保持顺序、去重。"""
    return list(dict.fromkeys(new if tag == old else tag for tag in tags or []))


def refresh_song(concert, item, *, posting_stage):
    directory = concert.song_dir(item)
    info = read_json(concert.info)
    draft_path = directory / "post_draft.json"
    draft = read_json(draft_path, {})
    song = draft.get("song") or {}
    manual = (read_json(concert.dir / "vertical_preview.json", {}).get("cover_artist_zh") or {}).get(item["name"])
    target = registered_artist_zh(info, item, song, manual)
    changes, warnings = [], []
    old = song.get("artist_zh")
    if draft and target and old != target:
        draft["song"] = {**song, "artist_zh": target}
        if old and draft.get("tags"):
            draft["tags"] = retag(draft["tags"], old, target)
        write_json(draft_path, draft)
        changes.append(f"歌手中文名 {old} → {target}")
        masters = read_json(directory / "covers/ai/masters.json", {})
        if old and old in json.dumps(masters, ensure_ascii=False):
            warnings.append(f"封面文案里还是「{old}」，需要重排封面")
    if target:
        title_file = directory / "title_translation.json"
        record = read_json(title_file, {})
        if record and CJK.search(record.get("artist_zh") or "") and record["artist_zh"] != target:
            record["artist_zh"] = target
            write_json(title_file, record)
            changes.append("歌名记录里的歌手中文名")
        result = read_json(directory / "subs/translation/result.json", {})
        card = result.get("title_zh") or ""
        if "》" in card and not card.endswith(target):
            from workflow.song.title_translation import sync
            sync(directory)
            changes.append("字幕片头歌手名")
    issues = posting_stage(concert, item, {}, "local")
    status = "needs_review" if issues else "ok"
    return {"status": status, "changes": changes, "warnings": warnings,
            **({"issues": issues.get("issues")} if issues else {})}


def refresh(concert, songs=None, *, posting_stage=None):
    if posting_stage is None:
        from .stages import posting as posting_stage
    result = {}
    for item in concert.song_items():
        if songs and item["name"] not in songs:
            continue
        try:
            with locked(concert.song_dir(item) / ".workflow-job.lock"):
                result[item["name"]] = refresh_song(concert, item, posting_stage=posting_stage)
        except BlockingIOError:
            result[item["name"]] = {"status": "running", "reason": "歌曲正在制作，等它完成后再运行一次"}
        except Exception as error:  # noqa: BLE001 - one song must not stop the rest of the concert
            result[item["name"]] = {"status": "failed", "reason": str(error)[:200]}
    return result
