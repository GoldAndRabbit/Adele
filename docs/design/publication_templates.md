# 投稿文案与封面文字模板

本文件规定自动生成、审稿页、完整投稿 JSON 和导出共用的文案模板。模板字段与限制在 [workflow/templates.py](/Users/gold/repos/adele/workflow/templates.py)；B站标题预算、正文生成和封面排版分别由下列正式模块实现。人工定稿优先，模板更新不会直接改线上稿件或批量重做已有封面。

## 1. B站投稿标题（CTR 优先 v1.0 Final，2026-12-13 起正式生效）

> 完整策略背景与增长数据依据见 [growth_and_title_optimization.md](file:///Users/gold/repos/adele/docs/design/growth_and_title_optimization.md)。

标题 100% 服务信息流点击率（CTR）；所有歌手中文全名、英文巡演全称、歌曲中文译名等搜索词全部下沉至 10–12 个标签（Tag）与简介首段。核心硬规则：
- **标题省略 `4K60`**（由封面左上角 `4K 60 FPS` 金标承担），黄金位留给 `超清现场 / 高能现场 / 神级现场 / 超清修复MV / 完整全场`；
- **歌名统一加中文书名号 `《》`**，全标题最多 **1 个中文全角竖线 `｜`**；
- **严禁硬塞无关词**：非格莱美不写 `Grammy`，非榜单不写 `Billboard`，非欧美内容（K-Pop / J-Pop / 游戏原声）严禁出现 `欧美现场 / Billboard / Grammy`。

### 五大场景标准公式
1. **强事件 / 顶级巡演现场单曲**（永恒阳光、时代巡演、超级碗、格莱美、科切拉、TGA 等）：
   `【{年份}{事件/巡演短名}】{昵称/合作}《{歌名}》超清现场｜{英文名} 中英字幕`
2. **常规演唱会 / 音乐节 / 电视节目现场单曲**：
   `{昵称/合作}《{歌名}》{场次/城市站}超清现场｜{英文名} {年份} 中英字幕`
3. **【完整全场】演唱会**（自动置顶合集第 1 位）：
   `【完整全场】{昵称} {年份}{巡演短名}（{总分}分/{曲数}首含全部讲话字幕）｜{英文名}`
4. **官方 MV 与非欧美语种隔离**：
   - 欧美 MV：`{昵称/合作}《{歌名}》超清修复MV｜{英文名} 中英字幕`
   - K-Pop：`{艺人/组合}《{歌名}》超清修复{MV/现场}｜中字无损音质`
   - J-Pop：`{组合}《{歌名}》{场次}超清修复现场｜中文字幕`
   - 游戏/交响原声：`【交响现场】《{曲目中文名}》神级原声演奏｜{英文名} Hi-Res无损`
5. **定制极简模式**（`concert.json` 配置 `"title_mode": "minimalist"`，如泰勒洛杉矶场）：`{昵称}《{歌名}》`（如 `霉霉《Cruel Summer》`）。

### 多人合作规则（1 / 2 / 3 / 4 / 5+ / 固定组合）
- **1 人独唱**：单昵称；尾段写英文原名。
- **2 人合作**：**必全列 `{昵称A}&{昵称B}`**（严禁用 `等`）；尾段 `{英文A} & {英文B}`（MV 为 `ft.`）；封面二行 `{昵称A}&{昵称B} {场次短名}`。
- **3 人合作**：**必全列 `{昵称A}&{昵称B}&{昵称C}`**（严禁用 `等`）；尾段省略单个英文名改写事件英文名或 `中英字幕`（英文人名写入 Tag + 简介）；封面二行 `{昵称A}&{昵称B}&{昵称C} {场次短名}`。
- **4 人合作**：总昵称 `≤14` 字全列 `{A}&{B}&{C}&{D}`，超 14 字缩为 `{A}&{B}&{C}等`；封面二行 `≤12` 字全列，否则前 3 名+`等`。
- **5 人及以上（非固定组合）**：头牌 2–3 名+`等`。
- **固定组合 / 乐队**（`BTS`、`BLACKPINK`、`HKT48`、`OneRepublic`、`Coldplay`、`Mumford & Sons` 等）：整体视为 1 个主体，绝不拆成员、不加 `等`。

### 长度预算（80 字符硬上限）与搜索全拼后缀
- 优先保证前段核心（事件 + 歌手 + `《歌名》`）完整展示在手机端前 28–36 字内；
- **多词歌名全拼**：歌名含空格/连字符时在字幕标签前追加小写无空格全拼（如 `Galway Girl -> galwaygirl`、`Broken-Hearted Girl -> brokenheartedgirl`）；
- **多词歌手英文名全拼**：歌手英文名由 **2 个及以上单词**构成时，在标题**最末尾**追加小写无空格全拼（如 `Chappell Roan -> chappellroan`、`Olivia Rodrigo -> oliviarodrigo`、`Dua Lipa -> dualipa`、`Ariana Grande -> arianagrande`；单词歌手如 `Adele`、`Beyoncé`、`Drake`、`OneRepublic` 不重复追加）；
- 超过 80 字时优先裁减可选字幕标签（`中英字幕` 等），其次裁减副合作歌手全拼、歌名全拼及末尾辅助锚点，绝不截断歌名或歌手。

英文歌名、歌手英文名、至少一个演出信息、至少一个中文歌手称呼永远保留；去完仍超长则报错，要求提供经核对的演出简称或人工标题，不硬截单词，也不为凑满 80 字补词。顺序常量是 `templates.BILI_TITLE_DROP_ORDER`。

### 演出信息的来源（`bili_title.title_events`）

- 英文演出信息：`concert.json` 的 `bili_title_event_en`，其次 `title_en_short`、`title_en`。英文名很长时请登记 `title_en_short`，否则超长时它会整项被去掉。
- 中文演出信息：`bili_title_event_zh`，其次封面确认的演出简称（`cover_copy.event_short`、`cover_event_short`）。
- 旧的单个 `bili_title_event` 仍可用：含汉字的算中文演出信息，否则算英文；`bili_title_use_cover_event` 为真时中文演出信息必须来自 `cover_copy.event_short`。
- 两边都没有时才退回 `title_zh`。已在歌名中完整表达的演出身份（如超级碗中场秀）不再追加。

串烧把歌名字段压缩为 `{第一首完整原文歌名}等串烧`；2–5 人非组合合作完整列出全部歌手名（不使用「等」），仅 >5 人非组合演出使用首位歌手加「等」。组合/乐队名（如 `BTS`、`HKT48`、`BLACKPINK`、`Mumford & Sons`）保持整体不变，不据此拆成多人。

人工定稿的标题（`review.json`）优先，模板更新不会改它们，也不会直接改线上稿件。

| 规则 | 代码位置 |
| --- | --- |
| 固定字段顺序、默认关键词、字符限制、去字段顺序 | `templates.BILI_TITLE_FIELDS / BILI_KEYWORDS / TITLE_MAX / BILI_TITLE_DROP_ORDER` |
| 多人、串烧、演出身份与整字段缩减 | [bili_title.build_title](/Users/gold/repos/adele/workflow/bili_title.py) |
| 中英文演出信息的取值 | [bili_title.title_events](/Users/gold/repos/adele/workflow/bili_title.py) |
| 从曲目资料、演出资料和中文译名取值 | `bili_title.for_post` |
| 人工标题优先、最终标题及合集歌名 | `bili_title.reviewed_title / apply_submission_names` |
| B 站合集命名与封面填字 | `bili_collection.default_collection_title / render_cover` |

### B 站合集极简命名规则（2026-12-09）
- **演唱会 / 音乐节合集**：`{歌手英文名}-{地名或演出简写一词}-{两位年份}`，例如 `Lorde-Austin-26`、`Olivia Rodrigo-Austin-26`、`Adele-London-21`、`Lorde-iHeartRadio-17`、`OneRepublic-Malibu-22`、`Eminem-NYC-05`。
- **格莱美合集**：`Grammy-{届数序数}-{两位年份}`，例如 `Grammy-65th-23`、`Grammy-68th-26`。
- **超级碗合集**：`历届超级碗中场秀`。
- **歌手个人单曲 / MV 合集**：`{歌手名称}-精选&MV`，例如 `Chappell Roan-精选&MV`、`Ed Sheeran-精选&MV`。

### B 站合集内单集显示名称规则（`合集显示名称`，2026-12-17）
由 [bili_collection.format_collection_episode_title](/Users/gold/repos/adele/workflow/bili_collection.py) 统一生成（仅影响合集列表单集名，不改变稿件主标题），人工 `song.json["collection_display_name"]` 优先，严格 `≤80` 字符：
- **语种中文歌名规则**：纯英语歌在多版本合集中不带中文译名，确保窄栏完整露出末尾说明；**日语、韩语、西语、法语、意大利语、葡萄牙语及其他非英语小语种**（及游戏交响原声）一律保留中文歌名 `{原歌名} {中文歌名}`。
- **歌手精选&MV 合集**：`{歌名} · {极简说明}`（说明 2–8 字，如 `Save Your Tears · MV`、`Save Your Tears · 2021全英`、`Save Your Tears · 2021公告牌`、`뚜두뚜두 (DDU-DU DDU-DU) 砰砰 · 舞蹈练习版`、`On Verra 到时候再说 · COLORS`、`Sarà perché ti amo 因为爱你 · 2020圣雷莫`）。
- **格莱美合集**：`{歌名} · {歌手短名}`（如 `Royals · 洛德`、`Ojos Así 等串烧 这样的眼睛 · 狼姐`）。
- **历届超级碗中场秀**：`{年份}超级碗 · {歌手短名}`（如 `2013超级碗 · Bee姐&真命天女`）。
- **单场演唱会合集**：直接显示 `{歌名}`（非英语曲带中文歌名），同场不重复追加场次后缀；全场置顶集保留 `【完整全场】...`。
| 投稿草稿调用标题模板 | [live.package.post_title](/Users/gold/repos/adele/workflow/live/package.py) |

人工填写的 `review.json.songs[歌名].title` 优先。`title_translation.json` 保存正式中文歌名，`zh_fixed.json.__title__` 是中文歌名人工定稿来源。生成器不各自另起一个译名。

## 2. B站简介正文

结构化存储模板：

```json
{
  "intro": {
    "song": "歌曲背景、发行与音乐风格、主题；只使用已核对材料。",
    "performance": "本次演出或MV的来源、日期、场地、形式，以及实际画面支持的造型和舞台表现。",
    "lyrics": "用中文解释歌词的故事、情绪推进、主副歌与桥段、意象、双关及文化背景。"
  }
}
```

导出为三部分之间空一行的连续正文：

```text
{intro.song}

{intro.performance}

{intro.lyrics}
```

这三句示意文字不是可交付简介。正式生成时总长含空行 **1800–2000 字符**，目标约 1900–1980。常见篇幅是歌曲与演出各约 500–600 字，歌词解读约 750–850 字，按材料实际分配。三部分均须完整，不用一句「某某演唱了某歌」占位。

生成器先写约 2300–2700 字符的完整初稿，再删除中间或末尾的完整句子；不足时补充材料支持的内容并去重，再按完整句子删减。删减保留歌曲、演出与歌词三部分，不截半句话。

文案只写歌曲和本次演出／MV。画质处理、字幕制作流程不写进正文；缺乏依据的成绩、嘉宾、制作人和日期不编写，视频发布日期与歌曲发行日期分别保存。歌词解读使用自己的话，不大段引用原词。

单曲项目的正式生成器会读取该视频的来源标题、频道、说明和视频发布日期，按实际画面分别写MV或单次现场；不套用“整场第几首”、巡演衔接或安可位置。同一歌曲的现场版与MV分别生成本视频的演出部分，不混用画面观察；视频发布日期也不作为歌曲发行或演出日期。

| 规则 | 代码位置 |
| --- | --- |
| 正文三部分、总字数与最低保留篇幅 | `templates.INTRO_SECTIONS / DESC_MIN / DESC_MIN_ACCEPTED / DESC_MAX / INTRO_FLOORS` |
| 内容提示词与结构化模型返回值 | [make_meta.SYSTEM_PROMPT](/Users/gold/repos/adele/workflow/make_meta.py) |
| 生成、补写、去重、按整句删减 | `make_meta.generate_intro / unique_intro / fit_intro` |
| 将歌曲事实、参考歌词、实际画面与本场信息填入 | `live.package.draft_meta` |
| 正文拼接、旧字段兼容 | [post_bili.upload.description](/Users/gold/repos/adele/post_bili/upload.py) |
| 人工简介优先，并同步两平台 | [delivery_bundle.submission_records](/Users/gold/repos/adele/workflow/delivery_bundle.py) |

三部分齐全时它们是正文来源；`intro_text` 只是旧格式兼容字段。人工审稿简介 `review.json...intro` 优先。已有 `bili_upload.json` 等导出文件不能反过来锁住旧占位正文。`templates.posting_issues` 检查实际导出的最终文案；人工修改不合规范时保留原文并标记待审，继续准备预览和封面，不把合格草稿冒认成合格投稿结果。已确认的成品制作不会重复执行这项文案检查。

### 2.1 UP主置顶评论（`up_comment` / `UP主评论`）

每首作品同步生成一条精炼的 UP 主置顶评论，基于已核对的简介内容按视频类型分流浓缩（不编造未核对事实、不提画质或字幕制作）：

- **现场版（120–160 字符）**：歌曲背景（第一部分）+ 舞台/现场氛围亮点（第二部分）+ 一句自然轻互动收尾。
- **官方 MV（150–195 字符）**：歌曲背景（第一部分）+ MV 视觉美学（第二部分）+ 1–2 句核心歌词意象解读（第三部分）+ 一句自然轻互动收尾。
- 长度边界常量 `templates.UP_COMMENT_MIN / UP_COMMENT_MAX`（80–220 字符），生成器在 `make_meta.generate_up_comment / ensure_up_comment`，随 `live.package.draft_meta` 写入 `post_draft.json` 并由 `delivery_bundle.submission_records` 导出为 `bili_upload.json["UP主评论"]`（人工 `review.json...up_comment` 优先）。投稿后由统一互动队列 `post_bili.rating_danmaku_queue` 与评分弹幕、投票弹幕、互动引导一并发布并置顶。

## 3. 标签与抖音派生文案

B站标签最多 12 个，每个最多 20 字符，去重后由歌手、歌曲、演出、音乐类型和既定活动／字幕标签组成。填写真实相关词，不用不相关关键词凑数量。自动生成保留 1–12 个有效标签；代码清理空值、超长词及大小写重复项，按优先顺序取前 12 个。缺少可用候选时从歌曲资料及活动名补充，不为凑数重写简介或请求模型。人工标签优先。

抖音有独立的 30 个 UTF-16 单元标题预算，不能直接复制 B站 80 字标题。其候选从原文歌名、中文歌手／昵称及演出信息组合并按完整字段缩减；具体短标题策略在 [vertical_post.submission](/Users/gold/repos/adele/workflow/vertical_post.py)。描述正文来自同一份最终 B站简介的首段，再附上最多 5 个完整话题，整体不超过 1000 个 UTF-16 单元。

两平台共用事实、中文译名和最终简介来源，按各自字段限制派生。B站单渠道制作不会因此多做一份抖音视频。

## 4. 封面填字来源与版式

封面文字通过确定性排版填入 AI 母图；图像模型生成无文字母图，不能让模型在画面里自由写歌名。封面文案不使用 B站长标题中的昵称和搜索关键词。

无文字母图按原帧画幅生成，再进入平台排版，不能把4:3原片强制变成16:9而要求模型补出原片以外的人物或道具。主副机共用 `fibo_geometry.output_size`，在各自原有像素预算内保持比例，输出尺寸为16的倍数；平台封面随后从已通过复核的母图排版和裁切。

### 4.1 当前正式 AI 封面：四个比例共用紧凑文字模板

B站 16:9、B站 4:3、抖音 3:4 和抖音 4:3 **都调用 `ai_cover.branded_cover`**，包括竖版 3:4。当前填字顺序是：

```text
{本曲原文歌名；长串烧使用已确认的简写}
{歌手中文名 歌手英文名} · {中文演出简称／专辑名}
```

例如结构可以填为：

```text
Royals
洛德 Lorde · ACL音乐节2026
```

这两个例子只展示字段组合；演出名必须来自对应曲目的正式资料。左上角的品牌与4K徽章由固定图形资产叠加，不由图像模型写字。紧凑模板使用白字、深色描边、正常字距和安全边距；不同画幅改变裁切和排版尺寸，不另写一套文案。

`song.json.cover_subtitle` 明确指定时优先使用该副标题。一般演唱会署名保留本曲嘉宾；单曲的场次／专辑名读取正式 `header_labels`，不能继承虚拟场次的“单曲”二字。紧凑版不在署名行末重复添加字幕语言，不填投稿搜索关键词和昵称。

中文歌手署名优先保留已登记或人工中文名；全局规范译名表 `artist_credit.CANONICAL_ARTIST_ZH`（如 `OneRepublic → 共和时代`）在单曲合集和多场次中统一生效，避免模型漂移为「一体共和」等别称。缺少中文署名而 `title_translation.json.artist_zh` 已为本曲正式歌手生成时，投稿资料、标题和封面共用 `artist_credit.resolved_chinese_artist` 读取该记录，不重复生成译名，也不把主唱的译名套给另一位嘉宾。

当前紧凑模板没有额外的中文歌名行。中文歌名仍统一存于译名记录，供投稿标题和预览使用；如要改为中英双歌名封面，应修改这一个模板与排版器，再按用户范围重新生成，不能在批次脚本里另拼一行。

模板代码为 `templates.compact_cover_text`；`ai_cover.branded_cover` 负责从正式资料取值，`make_cover.compact_credit_layout` 负责字号、换行、居中与底部安全区。

#### 固定署名字号与按需下移（2026-11-18）

含韩文的歌名用 Apple SD Gothic Neo Heavy 排第一行，混排的英文同样走这套字形。

第二行用宋体 Black。Black 缺少的个别字形用同字族宋体 Bold 补齐，例如「田柾国」的「柾」。第二行不再按第一行字号的百分比缩放。1920×1080 横版的目标字号固定110px；横版按输出宽度等比换算，1440×1080为82px；1080×1440竖版目标为110px。仅在署名本身超宽时按可用宽度缩小，并记录实际字号、目标字号及待视觉复核状态。长歌名自行换行，不能牵动署名字号。三种画布仍须分别试排确认，不因横版通过而视为竖版通过。规则常量集中在 `templates.cover_credit_font_size / COVER_CREDIT_SHIFTS / COVER_CREDIT_SAFE_BOTTOM`。

默认文字墨迹下沿为横版画高80%、竖版83%。一行歌名加署名保持默认位置；两行歌名加署名只触发检查，不机械下移。排版器在最终裁切坐标中检查人脸，以及已标注的话筒、关键动作保护框；有遮挡时试比较下移20px、40px（以1080px画高计，其他高度等比换算），只采用能降低遮挡的最小安全位移。没有改善则不移动，保留待复核标记。底部15%为播放量、弹幕和时长安全区，包含描边与可见阴影的文字边界不得进入；可用空间不足时限制位移。不能通过下移解决的遮挡退回调整取景或排版。

所有比例必须用画面满版铺满。标题和署名直接叠在画面上，禁止纯色文字底板或补边。取景放不下已标注的人物范围时重选构图或原片帧。旧底板试排无法重新发布。

视觉审核发现“偏高”而人脸检测没有覆盖到时，可在该曲正式复核请求的 `framing.credit_offset_by_ratio` 中记录按1080画高计的下移量；保护框用 `framing.credit_protected_boxes_by_ratio`，按比例分别记录最终画布像素坐标 `[x,y,w,h]`。排版器仍限制最大40px、安全区，并拒绝让已有遮挡加重的位移。`credit_bottom_by_ratio` 兼容已存下沿设定，但不能越过安全区。

静态原片封面可登记每个比例的 `credit_bottom_by_ratio` 与 `credit_center_offset_by_ratio`，为原片内已有的设计留出空间。横移按该比例成品的像素计算，最多为画布宽度的8%。字块实际边界仍参与保护区检测和成品复核。

每个导出版本的 `variants.json` / 复核 `stage.json` 保存 `credit_position`，包括目标及实际字号、标题行数、实际位移、原因和保护区重叠量。`cover_visual_review` 继续逐图检查眼口、话筒与关键动作、底部安全区；排版坐标不是视觉通过证据。规则版本为 `fixed-credit-conditional-position-v6`，统一导出与正式封面阶段共用同一排版器。仅更新封面文字时从旧母图按原取景排字，只复核本次文字变化。既有人工定稿和已发布封面保留，须重新试排并绑定新图审核后才可替换；发布仍经 `delivery_bundle.write_bundle` 同步资料，不自动重新生图、生成文案或上传。

文字遮挡退回的封面可重用已核对的人物与母图，单行试排并比较不同字号和位置的遮挡量。署名字号和85%安全线继续生效，复核时同时提供描边与投影下沿的实测坐标。纯音频画面或无歌手出镜的MV可登记已核实的原片图和时间码，由同一复核流程确认两种尺寸的主体和排字。

本条固化的是字号及位置规则。此前昵称、7字符演出简称、队歌和MV的逐曲候选清单是文案盘点，不能据此自动覆盖正式署名或人工副标题。

批量重排通过 `workflow.live plan-cover-relayout` 建立显式试排计划后，第一行歌名严禁保留 `ft./feat./with` 合作人（统一由 `bili_title.strip_featured_from_title` 移出），第二行使用 `templates.relayout_cover_text` 校验：单人“中文昵称 英文名 中文演出简称”（简称1–7字符），第一行已含演出时不重复；两人合作不出英文歌手名，采用 `昵称A&昵称B 演出简称`（如 `盆栽&A妹 MV`、`日日&公鸭 MV`）；三人及以上取前2或3位昵称加“等”接演出简称（如 `昵称A&昵称B等 演出简称`）；明确的队歌文案为“球队名队歌 英文歌手名”。离线交付文件（`song.json` / `post/bili_upload.json`）统一写入结构化多人字段 `artists`/`合作艺人列表`、`artist_count`/`合作艺人数量` 与 `artists_nicknames`/`歌手中文昵称`。未定昵称、MV、队歌或合作署名必须先补盘点状态，不能自动套用默认字串。发布后结构化文案存于活动母图的 `cover_copy`，`ai_cover.branded_cover` 和统一导出共用该配置；明确启用此重排计划才替换旧的第二行人工覆盖，旧定稿随发布备份保留。单独更改文案配置不会自动重新生图或上传。

新曲试排和重新导出共用 `ai_cover.confirmed_cover_copy`。优先读取活动母图、其次读取歌曲的 `cover_copy`；与整场署名一致的曲目也可继承场次已确认的 `cover_copy`。新改的人工副标题优先。正式试排把实际采用的结构化文案写入母图记录。无已确认文案时，使用正式歌手署名、昵称库与中文演出简称构建同一模板。缺少必要字段时报告到具体歌曲；已发布的旧版进入复用母图和取景的重排流程，通过复核后再替换。所有投稿比例遵循此规则。

只修改整场演出简称时，更新场次 `concert.json` 的 `cover_event_short`。例如「时代巡演温哥华」填入简称字段后，单人封面生成「霉霉 Taylor Swift 时代巡演温哥华」。曲目的 `song.json.cover_subtitle` 用于明确指定完整第二行。

投稿信息的「封面第二行文案」直接展示上述模板的最终文字。B站完整 JSON 使用同名键，抖音使用 `cover_subtitle`。两者由 `delivery_bundle.submission_records` 统一生成；缺少文案时导出 null，页面显示「待补文案」。



### 4.2 预览片头及保留的旧版封面布局

预览／片头按 `原文歌名 → 中文歌名 → 歌手署名 → 演出信息` 填入，署名读取预览的正式显示字段，可能包含已核对的中英文署名；样式参数在 `portrait_style.json`。它与投稿标题的字段顺序不同。

`vertical_cover.cover_image / wide_cover` 还保留了五行布局的绘制能力：原文歌名、中文歌名、英文歌手名、演出名、字幕标签，其中页脚为金色。这是保留的版式工具，**不是当前 FIBO 四比例封面的默认模板**。不能把这套旧布局的说明当作新 AI 封面已经填入中文歌名的证据。

### 4.3 对应代码

| 填充内容／排版 | 代码位置 |
| --- | --- |
| 当前四比例 AI 封面的标题与署名块 | [templates.compact_cover_text](/Users/gold/repos/adele/workflow/templates.py) |
| 演出名、歌手中文名与英文名的正式取值、人工覆盖 | [vertical_cover.header_labels / event_label](/Users/gold/repos/adele/workflow/vertical_cover.py) |
| 正式中文歌名、人工定稿优先级 | [song.title_translation.header_translation / resolved](/Users/gold/repos/adele/workflow/song/title_translation.py) |
| 原文歌名及多人／串烧简写、演唱会署名行 | `live.package.cover_title / compact_cover_title / subtitle_line` |
| 四比例 AI 封面将上述字段交给排版器 | [ai_cover.branded_cover](/Users/gold/repos/adele/workflow/ai_cover.py) |
| 四比例文字字号、换行、描边、居中与安全边距 | [make_cover.compact_credit_layout / compose](/Users/gold/repos/adele/workflow/make_cover.py) |
| 竖版填字及金色页脚；4:3 配套版式 | `vertical_cover.cover_image / wide_cover` |
| 视频片头文字顺序与参数；与封面长标题分开 | [portrait_header.draw_portrait_header](/Users/gold/repos/adele/workflow/portrait_header.py)、[portrait_style.json](/Users/gold/repos/adele/workflow/portrait_style.json) |

## 5. 封面路径命名与自动同步

页面名称固定为 `douyin 3x4封面路径`、`douyin 4x3封面路径`、`bili 4x3封面路径`、`bili 16x9封面路径`。对外文件名固定为：

```text
douyin_ai_3x4_yymmddhhmm.jpg
douyin_ai_4x3_yymmddhhmm.jpg
bili_ai_4x3_yymmddhhmm.jpg
bili_ai_16x9_yymmddhhmm.jpg
```

扩展名沿用实际文件格式，时间按上海时区；同一分钟的不同版本用父目录区分。实现位于 `templates.cover_filename / COVER_PATH_LABELS` 和 [posting_cover.cover_path](/Users/gold/repos/adele/workflow/posting_cover.py)。

新封面经 `reviewed_cover.publish` 发布后，通过 `sync_cover_release → write_bundle` 更新正式投稿路径；成品交付也调用 `write_bundle`。页面展示、完整投稿 JSON、复制内容和两平台导出通过 `submission_records` 读取同一份最终资料。

### 当前制作范围（2026-11-19；2026-12-11 更新多人同框优先；2026-12-12 严禁跨曲借图 + 三段审美漏斗）

新封面只生成并复核 B站 16:9 和 4:3（4:3 必须为真满版裁切，禁止上下模糊黑边）；历史四版文件可继续读取。**本视频原帧铁律**：每一首作品的封面必须 100% 源自本视频自身原片帧，**严禁跨 MV / 跨场次借用其他视频画面，也严禁拉取维基百科等外部随机艺人图**，且默认不混入容易自带唱片公司大角标的 YouTube 官方缩略图，彻底杜绝曲目与画面张冠李戴（如 *Last Friday Night* 用了 *Roar*、Beyoncé *XO* 用了 Shakira、*Don't Start Now* 带 Warner 大角标等）。

**三段无冲突审美漏斗（Cover v3，[cover_v2.py](/Users/gold/repos/adele/workflow/cover_v2.py)）**：
1. **Stage 1 全曲无偏海选**：均匀抽取 32 帧干净原片画面（仅过滤纯黑/纯白/黑白/左右黑边/极度糊片，**不做** YuNet 侧脸/小脸/眼态/SFace 提前误杀），由 `qwen3.8-flash` 看完整首歌挑出前 6 个黄金时刻；
2. **Stage 2 黄金时刻 ±0.9s 微步精抓**：围绕前 3 个时刻做微步表情抓拍，合成高清晰 3×3（640×360/格）大图，由 `qwen3.8-max` 细查眼神、嘴型、头顶留白、边缘切脸、左上角台标避让与主体颜值排出前 5 名；
3. **Stage 3 排版服从画面 + 终检**：优先 `bottom_center`（含自动微抬头构图），仅在必需时退回 `side_left` / `side_right`（`side_right` 严格位于 B站右下角时长角标上方 `y<=0.70`），再经 `qwen3.8-max` 终检放行，并同步生成真满版 4:3。

**MV 与现场主角策略**：
- **现场演出**：高优清晰主唱本人（或多位完整入镜、不贴边切半的合作主唱同框），严禁无头乐器特写、伴奏乐手独照与空观众席；
- **官方 MV**：**高优主唱本尊清晰电影感镜头，但不强求一定要有主唱**——若 MV 本身无主唱（如动画/视觉概念/艺术装置/电影剧情片）或存在极高审美的标志性艺术设计画面，完全允许入选并作为封面主体。
- 对于 **2 人或 3 人以上合作作品**（含多人同台、合唱 MV、组合），只要存在双方脸部完整入镜、不贴边切半且好看的同框画面优先采用（但绝不为了硬凑同框去选边缘切半脸或模糊废片），并在 4:3 裁切时以多位主唱人脸并集中心为锚点；**若无优质同框而采用单人独照时，必须优先选择最具全球知名度与流量影响力的一番/顶流主唱（如 The Weeknd 盆栽等首位顶流），严禁选知名度较低的客串乐手/伴奏独照**。以这两个比例统计封面进度，复核只依据原帧、母图和本次交付图。自然闭眼/弹唱低眸可用于突出造型或表演氛围的画面；生成图擅改眼态、话筒、道具或手势须退回母图阶段；单纯标题遮挡或安全区问题优先复用母图重排。单行标题也要避开已标记的嘴部和话筒保护区。新图和重排都逐图复核 B站 16:9、4:3 的文字、描边和阴影与嘴唇、话筒间是否有可见空隙；仅字号和坐标合规不能自动放行。

B站演唱会单曲可在 concert.json 用 `bili_title_event` 指定必须保留的演出名称（含地点）。启用 `bili_title_use_cover_event` 时，从同场 `cover_copy.event_short` 追加已确认的中文演出简称。里约场使用「MAYHEM on the Beach 巴西里约海滩」；通用关键词按剩余字数添加。人工定稿优先。

### 5.1 场次级极简发布模式（2026-12-14）

部分指定巡演（如泰勒·斯威夫特《时代巡演洛杉矶》`taylor_eras_extended_2023`）可在 `concert.json` 中启用极简发布配置，由正式生成器、统一导出、封面排版器与投稿校验共同生效：

- `title_mode: "minimalist"`：投稿标题采用极简形式 `中文昵称《歌名》`（如 `霉霉《Cruel Summer》`），不追加演出名、年份或后缀；
- `empty_desc: true`：投稿简介完全置空（`""`，`简介字符数: 0`，导出标记 `"极简模式": true`），`templates.posting_issues` 与 `post_bili.upload.check` 在该模式下放行空简介；
- `cover_subtitle_override: ""`：封面第二行不绘制任何文字，仅保留主标题（歌名），由 `workflow/cover_v2.py` 自动单行居中安全排版，仍同步输出满版 16:9 与真满版 4:3。

### 5.2 B站标题 v1.1 补充规则与全场置顶时间轴（2026-12-14）

在 `ctr-first-v1.1-20261214`（[workflow/bili_title.py](/Users/gold/repos/adele/workflow/bili_title.py)、[workflow/full_concert.py](/Users/gold/repos/adele/workflow/full_concert.py)）中固化以下规则：

1. **所有演唱会 / 音乐节 / 颁奖礼 / 专场一律前置 `【年份+演出名】`**：不再区分强弱场次，例如 `【2026奥斯汀ACL音乐节】娅娅《Purple》超清现场｜Olivia Rodrigo 奥利维亚·罗德里戈 中英字幕`、`【2021与阿黛尔共度夜晚】阿呆《Hello》超清现场｜Adele 阿黛尔 中英字幕`。
2. **完整全场标题去重复、不加冗余时长/首数且保留英文演出名**：统一采用 `【{年份}{巡演简称}完整全场】{昵称}｜{英文巡演/演出名} {英文歌手名} {中文正式名} {语种字幕}`（B站封面角标已自带时长，标题不再加 `（103分/23首）`），如 `【2026永恒阳光巡演完整全场】A妹｜The Eternal Sunshine Tour Ariana Grande 爱莉安娜·格兰德 中英字幕`。
3. **搜索词增强（正式中文歌手名 + 英文歌名紧凑全拼）**：在 `｜` 后依次补充正式中文译名（如 `碧昂丝`、`爱莉安娜·格兰德`、`阿黛尔`）以及去空格/去标点的小写歌名全拼（放在倒数第二项、紧邻 `中英字幕` 前，如 `Galway Girl -> galwaygirl`、`Broken-Hearted Girl -> brokenheartedgirl`、`Dance for You -> danceforyou`）。完整示例：`Bee姐《Dance for You》超清修复MV｜Beyoncé 碧昂丝 danceforyou 中英字幕`。
4. **完整全场专属海报封面与置顶歌单时间轴已固化为正式步骤**：
   - **封面**：优先使用去字高清修复后的专场官方海报（`concerts/<slug>/full_concert_poster.*`），次优为全曲已精挑 Cover v3 候选帧的 VLM 优中选优锦标赛（`select_best_full_concert_cover`），绝不随机抽单曲帧；无论哪种来源，**一律经 `cover_v2.render_v2_cover` 走统一 6 步高清化 + 真满屏裁切（严禁任何补边/黑边） + 标准两行大字模板（第一行演出英文名，第二行 `昵称 英文名 完整全场`） + 标准左上角徽章**，同步输出 16:9 与真满版 4:3；
   - **目录评论**：B站简介内时间码无法点击跳转，全场简介改写为精炼曲目亮点并引导至评论区；完整时间轴（`00:00 开场 / Intro` 起逐首按 `MM:SS` / `H:MM:SS` 排版）由 `UP主评论` 落盘，发布后通过 `workflow.live full-concert <slug> --pin-comment` 与 `continuous_pipeline` 自动发送至第 1 条评论并置顶（幂等回执 `post/pinned_comment.json`）。
5. **字幕语种自动按实测歌词匹配（严禁非英语歌曲误标“中英字幕”）**：`bili_title.subtitle_label_for_dir` 直接读取本曲实测歌词（`subs/translation/result.json` / `.ass`）自动识别语种，标题尾部与标签（`templates.tags_for_genre`）同步匹配精确语种标签——法语→`中法字幕`、西班牙语→`中西字幕`、日语→`中日字幕`、韩语→`中韩字幕`、葡语→`中葡字幕`、意语→`中意字幕`、德语→`中德字幕`，英语→`中英字幕`，并自动剔除冲突语种标签。

### 5.3 Cover v3.1 选帧硬门槛与字形安全规则（2026-12-15）

针对实测线上封面反馈，在 [workflow/cover_v2.py](/Users/gold/repos/adele/workflow/cover_v2.py) 固化以下规则并配有回归测试（[tests/test_cover_v2_quality.py](/Users/gold/repos/adele/tests/test_cover_v2_quality.py)）：

1. **特殊符号与字形安全（零缺字方块）**：`sanitize_cover_text` 在测量与绘制前统一清洗 `\xa0`/`\ufffd`/不可见变体选择符，将爱心 emoji（`🩷❤️♡` 等）映射为全字库支持的 `♥`（由 `STHeiti Medium` 清晰渲染），并用纯 Pillow `.notdef` 位图比对剔除任何字体缺失字形，彻底杜绝 `u + me = [?]` 类豆腐块。
2. **对称暗色胶片边框 / 4:3 暗边自动裁剪**：`_crop_letterbox_bgr` 在严格纯色黑边检测之外，新增对称暗色胶片边框检测（如 HKT48 等 MV 内嵌 4:3 暗棕胶片画框），自动裁为真满幅 16:9 / 4:3。
3. **Stage 2/3 人脸景别、居中安全区、人脸局部锐度与角度硬闸门**：
   - Stage 2 微步候选改按**人脸区域锐度（`_face_sharpness_160`）**择优，防止背景乐器清晰但人脸运动模糊的废片胜出；
   - Stage 3 新增 `_geom_defects` 硬核验（现场人脸高度 `>= 12%` / MV `>= 10%`、人脸水平居中 `0.22 <= cx <= 0.78` 且避开 B站右下角时长标区 `cx > 0.62 & cy > 0.65`、人脸锐度 `>= 38`、非极端侧脸），命中任意缺陷禁止早退并继续遍历最多 8 个决赛候选；
   - Stage 1/2/3 与终检 Prompt 明确拦截**远景小人、极偏构图、仰头大侧脸 / 90°纯侧脸 / 闭眼低头 / 手臂或大话筒挡嘴、舞台 LED 大屏画中画二次人脸、左右深色相框**，并在个人巡演含客串/组合曲目时以巡演主唱作为头号一番（如 Eminem 底特律场含 D12 曲目优先 Eminem 本尊或清晰同框）。
   - 源片为大型 4K MKV 抽帧失败时，自动回退读取该曲 `vertical/original-selected.mp4` 抽帧，避免退回模糊旧原帧。
   - `selection_singles` 内真实单场现场（如 `Amazon Music's Songline`）正确识别演出简称而非误标 `MV`。
