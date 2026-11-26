# 投稿文案与封面文字模板

本文件规定自动生成、审稿页、完整投稿 JSON 和导出共用的文案模板。模板字段与限制在 [workflow/templates.py](/Users/gold/repos/adele/workflow/templates.py)；B站标题预算、正文生成和封面排版分别由下列正式模块实现。人工定稿优先，模板更新不会直接改线上稿件或批量重做已有封面。

## 1. B站投稿标题

完整字段顺序（2026-11-25 起）：

```text
{歌手中文昵称} {歌手英文名} {歌手中文名} {英文歌名} {中文歌名} {英文演出信息} {中文演出信息} {关键词}
```

字段之间使用一个空格，空字段直接省略。不会自动添加 `[4K60帧/Hi-Res]` 前缀、书名号或中间点。歌名、艺名本身的标点保留。

昵称和歌手中文名是两个独立字段：Lady Gaga 的昵称「嘎嘎」与中文名「嘎嘎小姐」同时出现，只有两者完全相同才算重复。多人署名时昵称只属于排第一的歌手，歌手中文名写成「首位歌手＋等」，昵称与它去掉「等」后相同则不重复。

例如：

```text
嘎嘎 Lady Gaga 嘎嘎小姐 Alice 爱丽丝 Chromatica Ball 洛杉矶道奇球场 欧美现场 Billboard Grammy 中英字幕
神婆 洛奶 Lorde 洛德 Royals 皇室 ACL Festival 2026 欧美现场 Billboard Grammy 中英字幕
```

### 长度预算（80 字符）

关键词优先级最低：所有字段加起来放得下，就保留全部字段，关键词只用剩下的空间，按 `欧美现场 → Billboard → Grammy → 中英字幕` 的顺序，超长时从末尾整项移除。字段本身超过 80 字符时，按下面的顺序整项去掉，每一步只在条件成立时才做：

| 顺序 | 去掉 | 条件 |
| --- | --- | --- |
| 1 | 歌手中文名 | 还有昵称（昵称不会再被去掉） |
| 2 | 英文演出信息 | 还有中文演出信息 |
| 3 | 中文歌名 | 无 |
| 4 | 昵称 | 还保留着歌手中文名 |

英文歌名、歌手英文名、至少一个演出信息、至少一个中文歌手称呼永远保留；去完仍超长则报错，要求提供经核对的演出简称或人工标题，不硬截单词，也不为凑满 80 字补词。顺序常量是 `templates.BILI_TITLE_DROP_ORDER`。

### 演出信息的来源（`bili_title.title_events`）

- 英文演出信息：`concert.json` 的 `bili_title_event_en`，其次 `title_en_short`、`title_en`。英文名很长时请登记 `title_en_short`，否则超长时它会整项被去掉。
- 中文演出信息：`bili_title_event_zh`，其次封面确认的演出简称（`cover_copy.event_short`、`cover_event_short`）。
- 旧的单个 `bili_title_event` 仍可用：含汉字的算中文演出信息，否则算英文；`bili_title_use_cover_event` 为真时中文演出信息必须来自 `cover_copy.event_short`。
- 两边都没有时才退回 `title_zh`。已在歌名中完整表达的演出身份（如超级碗中场秀）不再追加。

串烧把歌名字段压缩为 `{第一首完整原文歌名}等串烧`；多位歌手依照正式署名规则使用首位歌手加「等」。乐队名中的 `&` 不据此拆成多人。

人工定稿的标题（`review.json`）优先，模板更新不会改它们，也不会直接改线上稿件。

| 规则 | 代码位置 |
| --- | --- |
| 固定字段顺序、默认关键词、字符限制、去字段顺序 | `templates.BILI_TITLE_FIELDS / BILI_KEYWORDS / TITLE_MAX / BILI_TITLE_DROP_ORDER` |
| 多人、串烧、演出身份与整字段缩减 | [bili_title.build_title](/Users/gold/repos/adele/workflow/bili_title.py) |
| 中英文演出信息的取值 | [bili_title.title_events](/Users/gold/repos/adele/workflow/bili_title.py) |
| 从曲目资料、演出资料和中文译名取值 | `bili_title.for_post` |
| 人工标题优先、最终标题及合集歌名 | `bili_title.reviewed_title / apply_submission_names` |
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
| 正文三部分、总字数与最低保留篇幅 | `templates.INTRO_SECTIONS / DESC_MIN / DESC_MAX / INTRO_FLOORS` |
| 内容提示词与结构化模型返回值 | [make_meta.SYSTEM_PROMPT](/Users/gold/repos/adele/workflow/make_meta.py) |
| 生成、补写、去重、按整句删减 | `make_meta.generate_intro / unique_intro / fit_intro` |
| 将歌曲事实、参考歌词、实际画面与本场信息填入 | `live.package.draft_meta` |
| 正文拼接、旧字段兼容 | [post_bili.upload.description](/Users/gold/repos/adele/post_bili/upload.py) |
| 人工简介优先，并同步两平台 | [delivery_bundle.submission_records](/Users/gold/repos/adele/workflow/delivery_bundle.py) |

三部分齐全时它们是正文来源；`intro_text` 只是旧格式兼容字段。人工审稿简介 `review.json...intro` 优先。已有 `bili_upload.json` 等导出文件不能反过来锁住旧占位正文。`templates.posting_issues` 检查实际导出的最终文案；人工修改不合规范时保留原文并标记待审，继续准备预览和封面，不把合格草稿冒认成合格投稿结果。已确认的成品制作不会重复执行这项文案检查。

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

中文歌手署名优先保留已登记或人工中文名；缺少中文署名而 `title_translation.json.artist_zh` 已为本曲正式歌手生成时，投稿资料、标题和封面共用 `artist_credit.resolved_chinese_artist` 读取该记录，不重复生成译名，也不把主唱的译名套给另一位嘉宾。

当前紧凑模板没有额外的中文歌名行。中文歌名仍统一存于译名记录，供投稿标题和预览使用；如要改为中英双歌名封面，应修改这一个模板与排版器，再按用户范围重新生成，不能在批次脚本里另拼一行。

模板代码为 `templates.compact_cover_text`；`ai_cover.branded_cover` 负责从正式资料取值，`make_cover.compact_credit_layout` 负责字号、换行、居中与底部安全区。

#### 固定署名字号与按需下移（2026-11-18）

第二行不再按第一行字号的百分比缩放。1920×1080 横版的目标字号固定110px；横版按输出宽度等比换算，1440×1080为82px；1080×1440竖版目标为110px。仅在署名本身超宽时按可用宽度缩小，并记录实际字号、目标字号及待视觉复核状态。长歌名自行换行，不能牵动署名字号。三种画布仍须分别试排确认，不因横版通过而视为竖版通过。规则常量集中在 `templates.cover_credit_font_size / COVER_CREDIT_SHIFTS / COVER_CREDIT_SAFE_BOTTOM`。

默认文字墨迹下沿为横版画高80%、竖版83%。一行歌名加署名保持默认位置；两行歌名加署名只触发检查，不机械下移。排版器在最终裁切坐标中检查人脸，以及已标注的话筒、关键动作保护框；有遮挡时试比较下移20px、40px（以1080px画高计，其他高度等比换算），只采用能降低遮挡的最小安全位移。没有改善则不移动，保留待复核标记。底部15%为播放量、弹幕和时长安全区，包含描边与可见阴影的文字边界不得进入；可用空间不足时限制位移。不能通过下移解决的遮挡退回调整取景或排版。

所有比例必须用画面满版铺满。标题和署名直接叠在画面上，禁止纯色文字底板或补边。取景放不下已标注的人物范围时重选构图或原片帧。旧底板试排无法重新发布。

视觉审核发现“偏高”而人脸检测没有覆盖到时，可在该曲正式复核请求的 `framing.credit_offset_by_ratio` 中记录按1080画高计的下移量；保护框用 `framing.credit_protected_boxes_by_ratio`，按比例分别记录最终画布像素坐标 `[x,y,w,h]`。排版器仍限制最大40px、安全区，并拒绝让已有遮挡加重的位移。`credit_bottom_by_ratio` 兼容已存下沿设定，但不能越过安全区。

每个导出版本的 `variants.json` / 复核 `stage.json` 保存 `credit_position`，包括目标及实际字号、标题行数、实际位移、原因和保护区重叠量。`cover_visual_review` 继续逐图检查眼口、话筒与关键动作、底部安全区；排版坐标不是视觉通过证据。规则版本为 `fixed-credit-conditional-position-v4`，统一导出与正式封面阶段共用同一排版器。仅更新封面文字时从旧母图按原取景排字，只复核本次文字变化。既有人工定稿和已发布封面保留，须重新试排并绑定新图审核后才可替换；发布仍经 `delivery_bundle.write_bundle` 同步资料，不自动重新生图、生成文案或上传。

本条固化的是字号及位置规则。此前昵称、7字符演出简称、队歌和MV的逐曲候选清单是文案盘点，不能据此自动覆盖正式署名或人工副标题。

批量重排通过 `workflow.live plan-cover-relayout` 建立显式试排计划后，第二行使用 `templates.relayout_cover_text` 校验：单人“中文昵称 英文名 中文演出简称”（简称1–7字符），第一行已含演出时不重复；两人只列英文名以 ` & ` 相连，三人及以上取前两位加“等”；明确的队歌文案为“球队名队歌 英文歌手名”。未定昵称、MV、队歌或合作署名必须先补盘点状态，不能自动套用默认字串。发布后结构化文案存于活动母图的 `cover_copy`，`ai_cover.branded_cover` 和统一导出共用该配置；明确启用此重排计划才替换旧的第二行人工覆盖，旧定稿随发布备份保留。单独更改文案配置不会自动重新生图或上传。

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

### 当前制作范围（2026-11-19）

新封面只生成并复核 B站 16:9 和 4:3；历史四版文件可继续读取。以这两个比例统计封面进度，复核只依据原帧、母图和本次交付图。自然闭眼可用于突出造型或表演动作的画面；疑似闭眼进入视觉复核，核对主唱身份、原帧眼态、清晰度与造型。生成图擅改眼态、话筒、道具或手势须退回母图阶段；单纯标题遮挡或安全区问题优先复用母图重排。单行标题也要避开已标记的嘴部和话筒保护区。新图和重排都逐图复核 B站 16:9、4:3 的文字、描边和阴影与嘴唇、话筒间是否有可见空隙；仅字号和坐标合规不能自动放行。

B站演唱会单曲可在 concert.json 用 `bili_title_event` 指定必须保留的演出名称（含地点）。启用 `bili_title_use_cover_event` 时，从同场 `cover_copy.event_short` 追加已确认的中文演出简称。里约场使用「MAYHEM on the Beach 巴西里约海滩」；通用关键词按剩余字数添加。人工定稿优先。
