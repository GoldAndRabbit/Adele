# 完整全篇演唱会版本（预览优先）方案设计

> 状态：设计草案（待人工确认后实施）
> 日期：2026-12-12
> 关联文档：[标准工作流](../workflow.md)、[整场切分方案](song_segmentation.md)、[统一对齐与讲话分流](unified_alignment.md)、[发布模板规范](publication_templates.md)

---

## 1. 目标与边界

在现有「整场演唱会 → 拆分单曲逐首制作」工作流之后，新增一条**完整全篇演唱会版本（Full Concert Edition）**流程。本阶段**先交付完整的预览版本（Phase 1）**，待人工审稿确认后再推进整场 4K60 成品编码与投稿（Phase 2）。

核心原则：
1. **单曲与全场共享离线数据，零重复劳动**：所有单曲已完成的人声分离、歌词起止点、ASR 词时间、翻译与人工定稿，全部沉淀为带「整场绝对时钟」的离线数据，全场版直接拼装复用，**绝不重跑单曲 ASR 或重复翻译**；反之，在全场预览里修好的歌内/边界字幕也能反向同步回单曲。
2. **完整覆盖歌曲之外的全部讲话与旁白**：重点攻克整场演唱会中「非歌曲区间」（开场白、曲间 MC/互动、ACT 过场独白/VCR 旁白、返场呼喊、谢幕感言）的识别、防幻觉过滤、上下文翻译与边界去重。
3. **预览版置顶进入工作流审稿 UI**：生成全场预览条目 `00_full_concert`，在工作流审稿页（`:8160`）该场次的曲目列表中**排在第一位（第一首歌位置）**，支持直接播放预览、动态挂载全场双语 ASS 字幕、并按曲目/讲话章节快速跳转审校。
4. **严格遵守单一入口与存储约定**：复用唯一入口 `.venv/bin/python -m workflow.live`，可复用业务代码放在 `workflow/`，审稿接口与界面扩展在 `server/`、`web/`；原片与 1080p 预览代理视频全部放 5T 外盘，不占用系统盘。

---

## 2. 整体流程架构

```mermaid
flowchart TD
    A["标准单曲流程完成 (01..N)<br/>source → split → subtitles → preview"] --> B["离线时间锚点沉淀<br/>每首 subs/timeline_anchor.json"]
    A --> C["整场未覆盖区间计算<br/>[0, duration] \\ ∪ song_slices"]
    C --> D["曲外讲话/旁白专精流水线<br/>双轨 VAD + AudioSet → 上下文 ASR → 防幻觉 → 批翻译"]
    D --> E["离线持久化<br/>concerts/&lt;slug&gt;/gap_speech.json"]
    B --> F["毫秒级无损合轨器 (0.5s)<br/>合并歌词 + 歌内讲话 + 曲外讲话 + 边界去重"]
    E --> F
    F --> G["00_full_concert 预览产物<br/>lyrics_poetic.ass / chapters.json / 外盘 1080p 代理"]
    G --> H["工作流审稿 UI (:8160)<br/>该场次曲目列表第 1 位展示与跳转审校"]
    H -.->|"人工修正反向回写"| B
    H -.->|"人工修正反向回写"| E
```

### 命令行入口（统一归口 `workflow.live`）

```bash
# Phase 1：生成/增量更新完整全篇演唱会预览版（可在单曲全部完成或部分完成后随时运行）
.venv/bin/python -m workflow.live full-concert <slug> --preview

# 仅在单曲字幕或曲外讲话被修改后，秒级重拼全场字幕（不重跑 ASR / 翻译 / 视频代理）
.venv/bin/python -m workflow.live full-concert <slug> --rebuild-subs

# 仅重跑指定区间的曲外讲话识别与翻译（如某段 ACT 独白）
.venv/bin/python -m workflow.live full-concert <slug> --gap-speech --gaps 3,7 --force
```

---

## 3. 单曲与全场共享离线数据设计

### 3.1 问题：为什么不能只靠最后临时读 `lyrics_poetic.ass`

目前每首歌在 `posts/<slug>/<nn>_<song>/` 下保存了：
- `audio_source.json`：`{"source": "...", "slice": [start_s, end_s]}`（相对整场原片的切点）
- `subs/profile.json`：`subtitle_lead_ms`（统一为 `800`）
- `subs/translation/result.json`：相对单曲切点 `0` 的字幕单元（`start/end`、`orig`、`v2_final`、`type`、`locked`）
- `subs/lines.json`：词/行对齐元数据

如果只靠全场拼接时临时读取 ASS，会出现三个隐患：
1. **切点漂移失效**：一旦某首单曲做了 `--cut-plan` 或向内裁剪，旧的 ASS 相对时间与最新 `slice` 可能不一致；
2. **起止边界无法互认**：全场拼接需要知道每首歌**真正第一句歌词到最后一句歌词的绝对时钟**（`lyrics_span_abs_ms`），才能判断曲间边界上的讲话到底归单曲还是归曲外空档；
3. **无法双向同步**：在全场预览发现某句歌词或开场白有问题，无法追溯回源单曲的 `unit` 编号。

### 3.2 新增共享离线文件一：单曲 `subs/timeline_anchor.json`

在单曲 `subtitles`、`revise-speech`、`revise-preview-edges` 以及审稿页手工保存字幕时，**自动顺手写出** `posts/<slug>/<nn>_<song>/subs/timeline_anchor.json`（轻量 JSON，约 20–50 KB，旧曲目缺失时首次运行 `full-concert` 自动按现有 `result.json + audio_source.json` 回填生成）：

```json
{
  "schema_version": 1,
  "concert": "ariana_eternal_sunshine_tour_2026",
  "song": "01_yes_and",
  "title": "yes, and?",
  "source_file": "/Volumes/harddisk_5T/.../source.mp4",
  "source_mtime_ns": 1797069800000000000,
  "slice_s": [140.0, 371.0],
  "origin_ms": 140000,
  "subtitle_lead_ms": 800,
  "lyrics_span_abs_ms": [200120, 338450],
  "speech_span_abs_ms": [154200, 178900],
  "result_sha256": "a1b2c3d4...",
  "units": [
    {
      "unit_id": "01_yes_and#0",
      "unit_idx": 0,
      "type": "讲话",
      "local_start_ms": 14200,
      "local_end_ms": 18500,
      "abs_start_ms": 154200,
      "abs_end_ms": 158500,
      "orig": "London, are you ready?",
      "zh": "伦敦，你们准备好了吗？",
      "locked": false
    },
    {
      "unit_id": "01_yes_and#1",
      "unit_idx": 1,
      "type": "歌词",
      "local_start_ms": 60120,
      "local_end_ms": 63800,
      "abs_start_ms": 200120,
      "abs_end_ms": 203800,
      "orig": "In case you haven't noticed",
      "zh": "以防你们还没发现",
      "locked": true
    }
  ]
}
```

**关键收益**：
- **坐标一一对应**：`abs_start_ms = origin_ms + local_start_ms`（已含统一的 `800ms` 提前量），任何单曲切点微调后只需更新 `origin_ms` 或重算差值，无需重跑 ASR；
- **指纹校验防脏读**：`result_sha256` 绑定该曲 `subs/translation/result.json` 与 `audio_source.json`，单曲一旦改动，全场秒级感知并只重拼受影响区间；
- **双向编辑闭环**：每条字幕携带 `unit_id`（如 `01_yes_and#1` 或 `gap_04#2`），在全场 UI 中编辑某一行时，可直接按前缀路由写回对应单曲的 `zh_fixed.json` / `result.json`（标记 `locked: true`）或 `concerts/<slug>/gap_speech.json`。

### 3.3 新增共享离线文件二：整场 `concerts/<slug>/gap_speech.json`

统一持久化所有**歌曲之外**的区间与识别/翻译结果：

```json
{
  "schema_version": 1,
  "concert": "ariana_eternal_sunshine_tour_2026",
  "source_file": "/Volumes/harddisk_5T/.../source.mp4",
  "source_size": 2048000000,
  "duration_s": 6175.936,
  "subtitle_lead_ms": 800,
  "gaps": [
    {
      "gap_id": "gap_00",
      "kind": "intro",
      "prev_song": null,
      "next_song": "01_yes_and",
      "abs_start_s": 0.0,
      "abs_end_s": 140.0,
      "speech_detected": true,
      "audio_source": "vocals+mix",
      "segments": [
        {
          "unit_id": "gap_00#0",
          "abs_start_ms": 48200,
          "abs_end_ms": 53100,
          "orig": "Welcome to the Eternal Sunshine Tour.",
          "zh": "欢迎来到《永恒阳光》巡回演唱会。",
          "speaker": "narration",
          "confidence": 0.92,
          "locked": false
        }
      ]
    },
    {
      "gap_id": "gap_04",
      "kind": "interlude_monologue",
      "prev_song": "04_the_boy_is_mine",
      "next_song": "05_eternal_sunshine",
      "abs_start_s": 1046.0,
      "abs_end_s": 1178.0,
      "speech_detected": true,
      "audio_source": "vocals+mix",
      "segments": []
    }
  ]
}
```

---

## 4. 核心难点攻克：歌曲之外讲话 / 独白 / 旁白全量识别流水线

整场演唱会非歌曲区间通常占总时长的 15%–30%（例如 A 妹《永恒阳光巡演》包含开场短片、ACT 1→5 四段换装视觉独白/串场、曲间 MC、以及片尾演职员表）。这部分最大的难点是：**既不能漏掉轻声讲话与 VCR 旁白，又绝不能把纯观众欢呼、混响噪音或纯音乐过场误识别成 Whisper 幻觉废话**。

设计四步流水线（实现于 `workflow/full_concert.py`，复用现有 `workflow/live/signals.py` 与 `workflow/song/` 组件）：

### Step 1：精确计算未覆盖区间 + 边界保护窗
1. 读取全部单曲的 `slice_s`（来自 `timeline_anchor.json` / `segments.json`），求并集后对 `[0, concert.duration]` 取补集，得到有序空档列表 `G_0, G_1, ..., G_m`。
2. 自动分类每个空档：
   - `intro`：首曲之前；
   - `mc_banter`：两首相邻曲目之间且时长 `<= 90s`；
   - `interlude_monologue`：ACT 换装/过场短片（时长 `> 90s` 或在 `setlist.txt` 标为 `[tape]`）；
   - `outro_credits`：末曲之后（识别演职员表期间的感言/告别，同时自动过滤片尾背景播放曲的版权幻觉或按背景音处理）。
3. **边界 `±3s` 重叠探测**：提取每段空档音频时向两侧各外扩 3 秒，防止一句跨切点的讲话在边界处被腰斩；后续合并阶段再按时间戳精确去重。

### Step 2：双轨语音活动检测（防幻觉门控）
- **优先复用已有整场音轨**：直接使用 `concerts/<slug>/vocals.wav`（整场分离人声，大幅削弱现场乐队垫音与观众尖叫）+ `concerts/<slug>/audio.flac`（原混合音轨，兜底被分离模型误削的电影感低频旁白/混响广播声）。
- 对每个空档跑 **AudioSet 声学事件分类（复用 `signals.sound_events`）+ Silero VAD**：
  - 仅保留存在明确人声活动（`Speech` 概率达标或 VAD 连续有效语音 `>= 0.6s`）的子窗口；
  - 纯欢呼、纯掌声、纯乐器转场、纯静音段直接标记 `speech_detected: false`，**根本不喂给 ASR**，从源头杜绝幻觉。

### Step 3：带演出上下文的精准 ASR + 三重过滤
1. **双源 ASR 识别**：对每个有效语音子窗：
   - 若原片自带 `captions.srt`（转播英文字幕），优先抽原片字幕作为高置信初稿，再用原音复核时间戳；
   - 若无内嵌字幕（如 B 站无字幕 4K 源），使用项目现有 ASR 引擎（Qwen-ASR / Whisper large-v3），并在 `initial_prompt` 注入本场上下文：**艺人名、巡演名、城市/场馆、前后相邻两首歌名**（大幅提升专有名词如 *Hampstead / Eternal Sunshine / Brighter Days* 的命中率）。
   - 对 `vocals.wav` 检出为空但 `audio.flac` 有明显语音能量的窗口（典型为 VCR 旁白），自动回退识别 `audio.flac`。
2. **幻觉与噪声过滤**：
   - 剔除已知 Whisper 典型幻觉短语（`Thank you for watching`、`Subscribe`、`MBC News`、单字无限重复等）；
   - 剔除低置信度且对应原音 RMS 接近背景底噪的伪句；
   - 合并过短碎片（`< 0.8s` 且间隔 `< 0.5s` 的同一句话），超长句子按自然语义停顿切分为屏幕可读双行（每条展示 `1.5s–6.5s`）。
3. **跨单曲边界去重**：
   - 将空档识别出的每条 `abs_start_ms..abs_end_ms` 与相邻单曲 `timeline_anchor.json` 中的已有字幕比对；
   - 若时间重叠 `>= 50%` 或文本规范化相似度 `>= 0.75`，**以已精校单曲的条目为准**，丢弃空档重复项，保证整场播放时绝不出现重影/叠字。

### Step 4：上下文连贯翻译 + 样式统一 + 合规检查
1. **整场语境批量翻译**：按时间顺序批量送入翻译模型（复用 `workflow/llm.py`），每段附带 `prev_song / next_song / tour / artist_zh / kind`，确保承上启下的串场台词译文自然连贯（例如介绍下一首歌、致谢乐队/伴舞/观众、讲述创作背景）。
2. **严格沿用项目字幕规范**：
   - 样式统一用 `Speech`（英文原文 + 中文译文均为 `#FFD666` 暖黄色），视觉上与歌曲歌词白字自然区分；
   - 统一应用 `subtitle_lead_ms = 800ms` 提前量（与单曲完全一致）；
   - 遵守 `you know` 原文保留/中文只译实义、场次 `subtitle_trim_trailing_punctuation` 规则；
   - 通过 `workflow/compliance` 词表与 `_NOTE_BANNED` 过滤，杜绝违禁词进入字幕。

---

## 5. 全场无缝合轨与预览产物（`00_full_concert`）

### 5.1 目录与数据隔离设计（不污染任何既有单曲流水线）

全场预览版存放在标准位置，与 `01..N` 同级但不混入 `kind == "song"`：

```text
posts/<slug>/00_full_concert/                 # 真实目录（concerts/<slug>/songs/00_full_concert 软链指向此）
├── song.json                                 # kind="full_concert", idx=0, preview_mode="browser", slice=[0, duration]
├── chapters.json                             # 全场章节导航表（全部单曲 + 含讲话的空档时间戳与状态）
├── full_manifest.json                        # 所依赖的 23 份 timeline_anchor 哈希 + gap_speech 哈希（判断是否需要重拼）
├── subs/
│   ├── lyrics_poetic.ass                     # 全场完整中英双语 ASS（歌词 + 歌内讲话 + 曲外讲话，已排序防重叠）
│   ├── lyrics_literal.ass                    # 直译版（可选）
│   ├── lyrics.srt / speech.srt               # 便于检索与导出
│   └── translation/result.json               # 统一格式，直接兼容现有审稿 UI 字幕时间轴编辑器！
├── vertical/
│   ├── original-selected.mp4 -> /Volumes/harddisk_5T/adele-workflow/vertical-reviews/<slug>/browser-sources/00_full_concert/source.mp4
│   └── preview_crop.json
└── post/                                     # Phase 2 投稿时再写入（含 B 站章节时间戳简介、Cover v3 全场主海报）
```

**关键隔离保障**：
- `Concert.song_items()` 维持只返回 `kind == "song"`（即 `01..23`），确保 `split`、`subtitles`、`delivery`、`cover_v2` 批处理、`rebuild_collections` 等**所有既有单曲代码 100% 不受影响**；
- 在 `concerts/<slug>/full_concert.json`（或 `setlist.json` 外独立元数据）登记全场预览条目状态，由 `Concert.full_concert_item()` 读取。

### 5.2 100+ 分钟 4K 演唱会预览视频零拷贝优先策略

整场演唱会动辄 90–150 分钟，绝对不做无谓重编码，也不占用本地系统盘，按三级优先级处理：
1. **Tier 1（默认首选：0 秒、0 额外空间，直接软链原片）**：只要原片本身是浏览器原生可播的 SDR 逐行 `.mp4`（`H.264 / HEVC / AV1` 视频 + `AAC` 音频，如本场 B 站 4K AV1 MP4），直接**零拷贝软链原片**到 `00_full_concert/vertical/original-selected.mp4`，浏览器直接原生硬解 4K 拖动秒开；
2. **Tier 2（~10 秒，仅无损换封装/转音频）**：若原片是 SDR 逐行 `.mkv / .ts` 或非 AAC 音轨（AC3/FLAC/DTS），仅做 `-c:v copy -c:a aac -movflags +faststart`，不重编码视频流；
3. **Tier 3（仅兜底转码）**：只有原片为 **HDR BT.2020**（浏览器不 tone-map 会发灰）或 **隔行扫描（Interlaced TS）** 时，才在外盘生成 1080p SDR 代理视频。
4. **动态外挂字幕预览**：完全复用现有 `web/subs.js` 与 `server/app.py` 的 browser preview 机制，浏览器实时叠加 `00_full_concert/subs/lyrics_poetic.ass`，**改一行字幕 0.5 秒生效，零重编码**。

### 5.3 合轨冲突与重叠防护规则
- 将全部 `timeline_anchor.json` 单元 + `gap_speech.json` 单元按 `abs_start_ms` 统一归并排序；
- 同样式（同为歌词或同为讲话）相邻两条若发生微弱时间重叠（`< 500ms`），自动截断前一条 `abs_end_ms = next.abs_start_ms - 40ms`；
- 歌词与讲话同时出现（如歌手前奏/间奏喊话）时保留双通道样式（`Speech` 黄色与歌词白色），在 ASS 轨道中分别置位不互相覆盖。

---

## 6. 工作流审稿 UI 接入方案（放第一首歌位置）

目标：打开 `http://127.0.0.1:8160` 进入任意支持全场版的演唱会时，**曲目列表第一项（置顶第 1 位）就是「完整全场预览」**，无需新建独立页面即可使用所有现有播放、字幕时间轴、快捷键微调、倍速审校功能。

### 6.1 后端接口改动（[server/app.py](file:///Users/gold/repos/adele/server/app.py)）
1. **`build_concert_index()` & 场次详情曲目列表**：
   - 当 `concerts/<slug>/songs/00_full_concert/` 存在时，构造 `full_concert` 轨道条目并**插入 `tracks` 数组索引 `0`（第一位）**：
     - `name`: `"00_full_concert"`
     - `title`: `"【完整全场】" + (info.get("title_short") or info.get("title_zh"))`
     - `is_full_concert`: `true`
     - `badge`: `"全场预览"`
     - `chapters_count`: 曲目数 + 含讲话空档数
   - 单曲计数 `songs` 仍只统计真实单曲数（如 `23` 首），不在侧边栏数字上混淆。
2. **新增只读章节与秒级重拼接口**：
   - `GET /api/concerts/{slug}/full_concert/chapters`：返回 `chapters.json`（每首歌起止时间、完成状态、以及每个曲外空档起止时间与讲话条数）；
   - `POST /api/concerts/{slug}/full_concert/rebuild`：当用户在单曲或全场里改完字幕后，一键触发 0.5 秒重拼并刷新 `lyrics_poetic.ass`。
3. **双向字幕保存钩子**：
   - 审稿页保存 `00_full_concert` 的字幕编辑时，后端按 `unit_id` 前缀（`gap_*` 写回 `gap_speech.json`；`01_*..23_*` 写回对应单曲 `subs/translation/result.json` + `timeline_anchor.json` 并置 `locked=true`），随后自动刷新全场 ASS；
   - 审稿页保存任意单曲字幕时，同步更新该曲 `timeline_anchor.json`，并自动增量重拼 `00_full_concert` 的 ASS。

### 6.2 前端界面增强（[web/app.js](file:///Users/gold/repos/adele/web/app.js) / [web/style.css](file:///Users/gold/repos/adele/web/style.css)）
1. **曲目列表第 1 位视觉区分**：为 `is_full_concert: true` 的第一项显示醒目的「`全场预览`」徽章与总时长，默认打开该场次即可一眼看到并点击预览。
2. **全场章节跳转条（仅在选中 `00_full_concert` 时显示）**：
   - 播放器下方渲染可横向滚动/筛选的章节胶囊条：
     - **全部章节** / **仅看曲外讲话（高频审校模式！）**：一键过滤只显示 `intro / mc_banter / interlude_monologue / outro`，点击任意胶囊直接 `video.currentTime = start_s`，让人工可以在 **3 分钟内把整场 100 分钟里所有曲外讲话逐段听审完**！
   - 实时高亮当前播放所在歌曲或空档区间。

---

## 7. 与现有单曲队列的协同方式（以当前 Ariana Grande 场为例）

1. **零阻塞协同**：
   - 单曲制作队列（`01_yes_and → 23_supernatural`）完全按当前最高优先级继续跑，无需停机等待；
   - `gap_speech`（曲外讲话识别与翻译）**只依赖 `source.mp4` + `audio.flac` + `vocals.wav` + `segments.json`**，在单曲制作期间甚至随时可以独立跑完并落盘 `gap_speech.json`；
   - 随着单曲逐首产出 `timeline_anchor.json`，`full-concert --rebuild-subs` 随时可拼出最新预览；待第 23 首完成后自动触发一次完整合轨，立刻在审稿 UI 第 1 位呈现出 **100% 完整的 103 分钟中英双语全场预览版**。
2. **Phase 2（预览确认后的全场 4K60 成品与投稿，后续按需开启）**：
   - 复用 `00_full_concert/subs/lyrics_poetic.ass` + 外盘原片，经标准苹果流式编码输出整场 4K60 成品（预估 ~10–15 GiB，直存 5T 外盘 `products/<slug>/00_full_concert/`）；
   - 自动按 `chapters.json` 生成带完整 23 首跳转时间戳的 B 站简介（B 站原生支持分段进度条！）；
   - 使用 Cover v3 从整场精华镜头生成「全场演唱会」专属 16:9 + 4:3 主海报；
   - 经人工明确授权后独立投稿，并排在对应演唱会合集的第 1 集。

---

## 8. 实施拆分清单（待确认后按步落地）

| 步骤 | 模块 / 文件 | 工作内容 | 验收标准 |
| :--- | :--- | :--- | :--- |
| **Step 1** | `workflow/timeline_anchor.py` + `workflow/live/stages.py` | 实现单曲 `subs/timeline_anchor.json` 导出/回填与 `result_sha256` 校验 | Ariana 已完成单曲均可无损生成带绝对时钟的 `timeline_anchor.json` |
| **Step 2** | `workflow/full_concert.py` | 实现非歌曲区间计算、双轨 VAD+AudioSet 门控、上下文 ASR、防幻觉过滤、边界去重与连贯翻译 -> `gap_speech.json` | Ariana 全场所有开场/ACT独白/曲间MC/谢幕讲话均准确检出且无幻觉废话 |
| **Step 3** | `workflow/full_concert.py` + `workflow/live/__main__.py` | 接入 `.venv/bin/python -m workflow.live full-concert <slug> --preview / --rebuild-subs`，生成 `00_full_concert` 外盘 1080p 代理、全场 ASS 与 `chapters.json` | 0.5 秒内可重拼整场双语 ASS；零占用本地系统盘 |
| **Step 4** | `server/app.py` + `web/app.js` + `web/style.css` | 审稿 UI 将 `00_full_concert` 置顶为该场次**第 1 首歌**，增加「仅看曲外讲话」章节跳转条与双向字幕编辑回写 | 打开 `:8160` 选中 Ariana 场，第 1 项即为全场预览，点击任意曲外讲话秒跳审校 |
| **Step 5** | 回归测试 + 文档更新 | 补齐单元测试（时间映射、边界去重、双向回写、单曲列表隔离）并同步更新 `docs/workflow.md` | 单测全绿，既有单曲制作/投稿/合集流程零回归 |
