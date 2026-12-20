# -*- coding: utf-8 -*-
"""Secondary euphemistic subtitle translation + strict posting sanitizer for Bilibili compliance.

When a concert song has 100% safe stage visuals (`visual_level == "pass"`) but explicit lyrics
(drugs, sexual slang, firearm/self-harm metaphors, profanity) trigger Bilibili compliance blocks,
this workflow:
  1. Backs up original subtitles once to `reports/before_compliance_soften/`.
  2. Re-translates flagged lines with DeepSeek into broadcast-clean radio-edit EN/PT + poetic,
     atmospheric, Bilibili-safe Chinese (0 explicit/drug/violence/profanity terms).
  3. Applies a deterministic masking & rule-verification pass over every ASS event.
  4. Strictly sanitizes `post_draft.json`, `post/bili_upload.json`, and `post/douyin_upload.json`
     (简介 / 标签 / UP主评论) so ZERO high-risk metadata leaks into submission fields.
  5. Re-runs `compliance.check_post(..., use_llm=True)` and updates `compliance_pre.json` ONLY
     when visuals are confirmed safe AND the re-audit genuinely passes.

Usage:
    .venv/bin/python -m workflow.compliance_soften weeknd_sao_paulo_2024 --workers 5
    .venv/bin/python -m workflow.compliance_soften weeknd_sofi_stadium_2023 --songs 08_the_hills,09_often
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import shutil

import pysubs2

from workflow import compliance
from workflow.live.paths import Concert, read_json, write_json
from workflow.llm import chat_json
from workflow.timeline_anchor import export_song_anchor

SOFTEN_VERSION = "compliance-soften-v1"
SOFTEN_REPORT = "reports/compliance_soften.json"

# Broad detector for any line needing secondary euphemistic translation (EN/PT + ZH)
SENSITIVE_SUB_RE = re.compile(
    r"\b(?:motherfuck\w*|fuck\w*|bitch\w*|pussy|dick|cock|cunt|whore|slut|nigga\w*|shit\w*|asshole|tits|booty|horny|kinky|twerk|orgasm|porno?\w*"
    r"|cocaine|heroin|meth\w*|molly|weed|marijuana|amphetamine|xan\w*|perc\w*|blunt|drugs?|overdose|relapse|poured\s+a\s+four"
    r"|gun\w*|clips?|wrist|suicide|slit|murder\w*|massacre|trigger|stab|shoot\w*|kill\s+(?:you|me|him|her|be)"
    r"|fode\w*|pepequinha|larissinha|bota\s+na\s+(?:boca|cara)|hit\s+it\s+from\s+the\s+back|throat\s+the|lick\s+the\s+tip|legs\s+wide)\b"
    r"|可卡因|海洛因|冰毒|大麻|安非他命|摇头丸|毒品|毒瘾|毒药|嗑药|吸毒|致幻|迷幻药"
    r"|交欢|小穴|性器官|生殖器|做爱|性交|肌肤相亲|张开双腿|吞下整根|舔过顶端|放我嘴里|放我脸上"
    r"|操你|他妈的|操|婊子|贱人|碧奇|混蛋|破事|烂到透顶"
    r"|割腕|自残|自杀|拔枪|开枪|枪击|枪支|凶杀|屠杀|杀伤力",
    re.I,
)

# Deterministic broadcast radio-edit word masks (fallback safety net after LLM)
_RADIO_MASKS = [
    (re.compile(r"\bmotherfuck\w*", re.I), "m*****f*****"),
    (re.compile(r"\bfuck\w*", re.I), "f***"),
    (re.compile(r"\bbitch\w*", re.I), "b****"),
    (re.compile(r"\bpussy\b", re.I), "p****"),
    (re.compile(r"\bdick\b", re.I), "d***"),
    (re.compile(r"\bcock\b", re.I), "c***"),
    (re.compile(r"\bcunt\b", re.I), "c***"),
    (re.compile(r"\bwhore\w*", re.I), "w****"),
    (re.compile(r"\bslut\w*", re.I), "s***"),
    (re.compile(r"\bnigga\w*", re.I), "n****"),
    (re.compile(r"\bshit\w*", re.I), "s***"),
    (re.compile(r"\basshole\w*", re.I), "a******"),
    (re.compile(r"\bcocaine\b", re.I), "c******"),
    (re.compile(r"\bheroin\b", re.I), "h*****"),
    (re.compile(r"\bmethamphetamine\b", re.I), "m*************"),
    (re.compile(r"\bamphetamine\b", re.I), "a**********"),
    (re.compile(r"\bmolly\b", re.I), "m****"),
    (re.compile(r"\bweed\b", re.I), "w***"),
    (re.compile(r"\bmarijuana\b", re.I), "m********"),
    (re.compile(r"\bxanax\b", re.I), "x****"),
    (re.compile(r"\bdrugs?\b", re.I), "d***s"),
    (re.compile(r"\bfode\w*", re.I), "f***"),
    (re.compile(r"\bpepequinha\b", re.I), "p*********"),
]

_SYSTEM_PROMPT = """你是资深欧美音乐现场中英双语字幕合规润色编辑，专门为 B站（Bilibili）4K 演唱会现场做「广播级委婉二次翻译」，让暗黑 R&B / 嘻哈现场既保留音乐情绪与诗意质感，又 100% 通过国内视频平台合规审核。

要求（务必严格遵守）：
1. 输入是一首歌里命中风险词的若干字幕行（含 idx、orig 原文、zh 原中文字幕）。
2. 对每一行输出改写后的 `orig` 和 `zh`：
   - **orig（原文行）**：采用欧美电视/电台广播洁净版（Radio Edit）写法：
     * 粗口/脏话用星号替换中间字母（如 `f***`、`m*****f*****`、`b****`、`s***`、`n****`）；
     * 露骨性器官/性行为词（如 `pussy`/`dick`/`throat`/`fode`/`pepequinha`/`bota na boca`/`hit it from the back`/`legs wide`）改写为干净隐晦的现场韵律短语或星号洁净版（绝不出现性器官、露骨性动作原词）；
     * 毒品名/吸毒词（`cocaine`/`molly`/`weed`/`amphetamine`/`blunt`/`Xan'`/`drugs`/`mushroom tea`）改写为隐晦意象或星号洁净版（绝不出现任何毒品英文原词）；
     * 自残/枪支暴力词（`cut up my wrist`/`pull that gun`/`twenty-two clips`/`send him to God`）改写为隐晦的暗黑情绪/舞台张力表达（绝不出现 `gun`/`wrist`/`kill`/`shoot`/`murder`）。
   - **zh（中文行）**：重写为**优雅、克制、富有夜色/迷幻 R&B 氛围的诗意中文字幕**（每行 ≤ 18 字，去句号）：
     * 严禁出现任何毒品名/吸毒词（可卡因、大麻、安非他命、摇头丸、致幻、毒品、毒药、嗑药等）→ 转为「夜色微醺 / 失控迷醉 / 沉溺失眠 / 霓虹眩晕」等艺术意象；
     * 严禁出现任何露骨性器官/性行为/低俗擦边词（小穴、交欢、做爱、双腿、吞下、肌肤相亲、嘴里脸上等）→ 转为「深夜沉沦 / 炙热纠缠 / 心跳失控 / 彻夜痴迷 / 随节奏摇摆」；
     * 严禁出现任何粗口/侮辱词（操、他妈的、婊子、贱人、碧奇、混蛋、破事）→ 转为「锋芒毕露 / 无人能及 / 绝不妥协 / 沸腾欢呼 / 彻底释怀」；
     * 严禁出现任何枪支/暴力/自残词（割腕、自残、拔枪、开枪、杀伤力、送去见上帝）→ 转为「孤注一掷 / 锋利如刃 / 无人敢越界 / 绝不退让」。
3. 返回严格 JSON：`{"lines": [{"idx": 0, "orig": "...", "zh": "..."}]}`，不要遗漏任何输入的 idx。"""


def _radio_mask_text(text: str) -> str:
    out = str(text or "")
    for rx, rep in _RADIO_MASKS:
        out = rx.sub(rep, out)
    return out


def _split_bilingual(event_text: str) -> tuple[str, str]:
    if "\\N" in event_text:
        a, b = event_text.split("\\N", 1)
        return a.strip(), b.strip()
    return event_text.strip(), ""


def _is_title_or_note(ev: pysubs2.SSAEvent) -> bool:
    if ev.style and ev.style.lower() in ("note", "title", "watermark"):
        return True
    if "https://takit.app" in ev.text or ev.text.startswith("《"):
        return True
    return False


def _clean_safe_intro_fallback(concert: Concert, item: dict) -> str:
    cinfo = read_json(concert.info, {}) or {}
    artist = item.get("artist") or cinfo.get("artist") or "The Weeknd"
    artist_zh = cinfo.get("artist_zh") or "威肯"
    tour = cinfo.get("title_zh") or cinfo.get("title") or "演唱会现场"
    title = item.get("title") or item["name"]
    return (
        f"本视频收录 {artist}（{artist_zh}）在《{tour}》演出的《{title}》4K 60FPS 超清中英字幕现场版。"
        f"整场演出以宏大的体育场舞台灯光、暗黑合成器流行与现代 R&B 编曲见长，现场真声质感与律动张力十足。"
        f"字幕经本地音频对齐精校与诗意双语润色，适合佩戴耳机沉浸感受现场声场氛围。"
    )


def sanitize_posting_strict(concert: Concert, item: dict) -> dict:
    """Strictly filter all posting metadata (`post_draft.json`, `post/bili_upload.json`, `post/douyin_upload.json`)."""
    d = concert.song_dir(item)
    changed = False

    bu_p = d / "post/bili_upload.json"
    if bu_p.is_file():
        bu = read_json(bu_p, {}) or {}
        _, c1 = compliance.sanitize_song_intro_if_needed(d, bu, persist=True)
        bu = read_json(bu_p, {}) or {}
        # Ensure description is strictly clean and non-empty if it became too short
        desc = str(bu.get("简介") or "").strip()
        if desc and len(desc) < 80 and not (read_json(concert.info, {}) or {}).get("empty_desc"):
            bu["简介"] = _clean_safe_intro_fallback(concert, item)
            bu["简介字符数"] = len(bu["简介"])
            bu["合规删句"] = True
            write_json(bu_p, bu)
            changed = True
        elif c1:
            changed = True

    dy_p = d / "post/douyin_upload.json"
    if dy_p.is_file():
        dy = read_json(dy_p, {}) or {}
        dy_changed = False
        for k in ("作品描述", "description", "简介"):
            if isinstance(dy.get(k), str):
                cleaned = compliance.sanitize_intro_text(dy[k])
                if cleaned != dy[k]:
                    dy[k] = cleaned
                    dy_changed = True
        if isinstance(dy.get("话题"), list):
            ct = compliance.sanitize_tags_list(dy["话题"])
            if ct != dy["话题"]:
                dy["话题"] = ct
                dy_changed = True
        if dy_changed:
            write_json(dy_p, dy)
            changed = True

    return {"posting_sanitized": changed}


def soften_song(concert: Concert, item: dict, *, reaudit: bool = True) -> dict:
    """Apply secondary euphemistic translation + strict posting filter + compliance re-audit on one song."""
    d = concert.song_dir(item)
    nm = item["name"]
    title = item.get("title") or nm
    artist = item.get("artist") or (read_json(concert.info, {}) or {}).get("artist") or "The Weeknd"

    subs_dir = d / "subs"
    ass_path = subs_dir / "lyrics_poetic.ass"
    if not ass_path.is_file():
        return {"song": nm, "status": "no_ass"}

    ass_obj = pysubs2.load(str(ass_path))
    flagged = []
    for idx, ev in enumerate(ass_obj.events):
        if _is_title_or_note(ev):
            continue
        plain = ev.plaintext.replace("\n", " ")
        if SENSITIVE_SUB_RE.search(plain) or compliance.scan_text_rules({"subtitles": plain})["level"] != "pass":
            orig, zh = _split_bilingual(ev.text)
            flagged.append({"idx": idx, "orig": orig, "zh": zh})

    softened_count = 0
    if flagged:
        # Backup original subs once before modifying
        backup_dir = d / "reports/before_compliance_soften"
        if not backup_dir.exists():
            backup_dir.mkdir(parents=True, exist_ok=True)
            for fn in ("lyrics_poetic.ass", "lyrics_literal.ass", "lyrics.ass", "lyrics.srt", "lines.json"):
                fp = subs_dir / fn
                if fp.is_file():
                    shutil.copy2(fp, backup_dir / fn)

        prev_model = os.environ.get("TRANSLATE_MODEL")
        os.environ["TRANSLATE_MODEL"] = "deepseek-flash"
        try:
            payload = {
                "artist": artist,
                "song": title,
                "lines": flagged,
            }
            resp = chat_json(
                _SYSTEM_PROMPT,
                json.dumps(payload, ensure_ascii=False),
                temperature=0.25,
                label=f"合规二次委婉翻译 {nm}",
                effort=None,
            )
        finally:
            if prev_model is None:
                os.environ.pop("TRANSLATE_MODEL", None)
            else:
                os.environ["TRANSLATE_MODEL"] = prev_model

        rewrites = {int(r["idx"]): r for r in (resp.get("lines") or []) if "idx" in r}
        rewrite_log = []
        for row in flagged:
            idx = row["idx"]
            rw = rewrites.get(idx) or {}
            new_orig = _radio_mask_text(rw.get("orig") or row["orig"]).strip()
            new_zh = str(rw.get("zh") or row["zh"]).strip().rstrip("。.")
            # Safety net: guarantee zero HARD_RULES / SOFT_RULES / POSTING_STRICT_RE leak in Chinese
            if compliance.POSTING_STRICT_RE.search(new_zh) or any(rx.search(new_zh) for rx in compliance.HARD_RULES.values()):
                new_zh = "夜色沉沦，随节奏失控摇摆"
            if new_zh:
                ass_obj.events[idx].text = f"{new_orig} \\N{new_zh}"
            else:
                ass_obj.events[idx].text = new_orig
            rewrite_log.append({
                "start_ms": int(ass_obj.events[idx].start),
                "end_ms": int(ass_obj.events[idx].end),
                "orig_before": row["orig"],
                "zh_before": row["zh"],
                "orig_after": new_orig,
                "zh_after": new_zh,
            })
            softened_count += 1

        # Save consistently across poetic/literal/default ASS + SRT
        for fn in ("lyrics_poetic.ass", "lyrics_literal.ass", "lyrics.ass"):
            ass_obj.save(str(subs_dir / fn))

        srt = pysubs2.SSAFile()
        for ev in ass_obj.events:
            if _is_title_or_note(ev):
                continue
            orig, _ = _split_bilingual(ev.text)
            if orig:
                srt.events.append(pysubs2.SSAEvent(start=ev.start, end=ev.end, text=orig))
        srt.save(str(subs_dir / "lyrics.srt"))

        # Sync lines.json & translation/result.json so review UI shows softened orig/zh + badges cleanly
        rw_by_ms = {r["start_ms"]: r for r in rewrite_log}
        lines_p = subs_dir / "lines.json"
        if lines_p.is_file():
            lrows = read_json(lines_p, []) or []
            for lr in lrows:
                sm = lr.get("start_ms")
                if sm is None:
                    continue
                hit = next((v for k, v in rw_by_ms.items() if abs(k - int(sm)) < 80), None)
                if hit:
                    lr["text"] = hit["orig_after"]
                    lr["softened"] = True
                    lr["orig_before"] = hit["orig_before"]
            write_json(lines_p, lrows)

        tr_p = subs_dir / "translation/result.json"
        if tr_p.is_file():
            tr = read_json(tr_p, {}) or {}
            units = tr.get("units") or []
            ass_dialogue = [ev for ev in ass_obj.events if not _is_title_or_note(ev)]
            if len(units) == len(ass_dialogue):
                for u, ev in zip(units, ass_dialogue):
                    o_, z_ = _split_bilingual(ev.text)
                    hit = next((v for k, v in rw_by_ms.items() if abs(k - int(ev.start)) < 80), None)
                    u["orig"] = o_
                    if z_:
                        u["v3"] = z_
                        u["v3_final"] = z_
                        u["v2"] = z_
                        u["v2_final"] = z_
                        u["v1"] = z_
                        u["zh"] = z_
                    if hit:
                        u["softened"] = True
                        u["orig_before"] = hit["orig_before"]
                        u["zh_before"] = hit["zh_before"]
                write_json(tr_p, tr)

        try:
            export_song_anchor(concert, item)
        except Exception:
            pass
    else:
        rewrite_log = []

    # Strictly filter posting metadata
    post_info = sanitize_posting_strict(concert, item)

    # Record soften report so compliance.check_pre & review UI show softened lines cleanly
    soften_rec = {
        "version": SOFTEN_VERSION,
        "status": "softened",
        "checked_at": compliance.now_iso(),
        "softened_lines": softened_count,
        "posting_sanitized": post_info["posting_sanitized"],
        "rewrites": rewrite_log,
    }
    write_json(d / SOFTEN_REPORT, soften_rec)

    # Re-audit softened subtitles + strictly filtered posting metadata
    final_level = "unchecked"
    post_level = "unchecked"
    if reaudit:
        post_rep = compliance.check_post(d, use_llm=True, persist=True)
        post_level = post_rep.get("level") or "unchecked"
        pre_p = d / compliance.PRE_REPORT
        pre = read_json(pre_p, {}) or {}
        if pre:
            visual_lv = pre.get("visual_level") or "unchecked"
            # ONLY clear compliance_pre when visuals are genuinely verified `pass` AND softened check_post passed!
            if visual_lv == "pass" and post_level == "pass":
                sub_text = ass_path.read_text(errors="ignore")
                source, span = compliance._song_source_and_span(concert, item)
                pre.update({
                    "policy_version": compliance.POLICY_VERSION,
                    "fingerprint": compliance._input_fingerprint(source, span, title, sub_text),
                    "level": "pass",
                    "text_level": "pass",
                    "categories": [],
                    "points": [],
                    "summary": "画面安全；字幕已完成合规委婉二次翻译且投稿文案已严格过滤，复审通过",
                    "softened_by": SOFTEN_VERSION,
                    "rules": post_rep.get("rules"),
                    "llm": post_rep.get("llm"),
                    "checked_at": compliance.now_iso(),
                })
                write_json(pre_p, pre)
            else:
                # Regrade with softened ASS so pre-report reflects latest softened state
                compliance.regrade_cached(concert, item)
        final_level = compliance.effective_compliance(d).get("effective_level")

    # Archive any unpublished pre-soften 4K60 mp4 so it gets re-rendered with the softened subtitles
    bu_p = d / "post/bili_upload.json"
    bu = read_json(bu_p, {}) or {}
    if not (d / "post/publish.json").is_file() and bu.get("视频文件") and Path(bu["视频文件"]).is_file() and softened_count > 0:
        from workflow.storage import external_root
        ext = external_root()
        if ext is not None:
            pdir = ext / "products" / concert.slug / nm
            legacy = ext / "products/.legacy_pre_soften_subs" / concert.slug / nm
            if pdir.is_dir():
                for rdir in list(pdir.iterdir()):
                    if rdir.is_dir():
                        dst = legacy / rdir.name
                        dst.parent.mkdir(parents=True, exist_ok=True)
                        shutil.move(str(rdir), str(dst))
        bu["视频文件"] = ""
        write_json(bu_p, bu)

    return {
        "song": nm,
        "softened_lines": softened_count,
        "posting_sanitized": post_info["posting_sanitized"],
        "post_level": post_level,
        "effective_level": final_level,
    }


def soften_concert(slug: str, *, songs: set[str] | None = None, workers: int = 5) -> list[dict]:
    c = Concert(slug)
    targets = []
    for it in c.song_items():
        nm = it["name"]
        if songs and nm not in songs:
            continue
        d = c.song_dir(it)
        ass = d / "subs/lyrics_poetic.ass"
        if not ass.is_file():
            continue
        eff = compliance.effective_compliance(d)
        txt = ass.read_text(errors="ignore")
        needs = (
            eff["effective_level"] in ("block", "review")
            or bool(SENSITIVE_SUB_RE.search(txt))
            or compliance.scan_text_rules({"subtitles": txt})["level"] != "pass"
        )
        if songs or needs:
            targets.append(it)

    print(f"[SOFTEN] {slug}: {len(targets)} songs queued (workers={workers})", flush=True)
    results = []
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        for res in pool.map(lambda it_: soften_song(c, it_, reaudit=True), targets):
            results.append(res)
            print(
                f"  [SOFTEN] {slug}/{res['song']}: lines={res.get('softened_lines', 0)} "
                f"post={res.get('post_level')} eff={res.get('effective_level')}",
                flush=True,
            )
    return results


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("slug", help="Concert slug (e.g. weeknd_sao_paulo_2024)")
    ap.add_argument("--songs", help="Comma-separated song names (default: auto-detect all flagged/sensitive songs)")
    ap.add_argument("--workers", type=int, default=5)
    args = ap.parse_args()
    sfilter = {x.strip() for x in args.songs.split(",") if x.strip()} if args.songs else None
    res = soften_concert(args.slug, songs=sfilter, workers=args.workers)
    print(json.dumps(res, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
