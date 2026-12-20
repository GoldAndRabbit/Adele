# 标准工作流

所有项目使用 `.venv/bin/python -m workflow.live`。单曲和演唱会进入相同的七个模块；批次只保存 JSON 任务、状态与日志。底层媒体、字幕及封面工具保留为实现和诊断接口，不再组合另一套总流程。

## 模块与代码

| 模块 | 功能 | 实现 |
| --- | --- | --- |
| `source` | 视频下载或本地原片登记、轨道与音频准备 | `download`、`youtube_download`、`live.ingest` |
| `split` | 演唱会歌单与拆分；单曲登记指定区间 | `live.stages.split`、`live.setlist / lyrics / segment` |
| `subtitles` | 搜索参考歌词、现场识别匹配、讲话、翻译、水印计划 | `preparation`、`song.run / song_translation_workflow` |
| `posting` | 标题、简介、标签与审稿资料，统一导出 | `live.package`、`make_meta`、`bili_title`、`delivery_bundle` |
| `preview` | 浏览器预览及时间轴 | `preview`、`browser_library`、`portrait_browser` |
| `covers` | 本曲选帧、FIBO 母图、排版、复核发布与资料同步 | `covers`、`fibo_reference / fibo_concert`、`reviewed_cover` |
| `delivery` | 已确认版本的苹果插帧、合成编码及回传 | `delivery`、`dual_platform.encode_job`、`stream_delivery`、`dual_render` |

总编排仅在 `live.pipeline`。所有逐首重型任务共用 `runtime.HostPool`，每台一首，完成后领取下一首，允许跨场；同曲已确认制作时，封面和成品可各占一台空闲 Mac 并行执行；另一台已有任务时沿用顺序派工。字幕副机执行分离与对齐后回传，成品副机执行相同编码引擎后回传。整场粗定位复用字幕轨或按窗口识别原音频，不先加载整场分离模型；分离在逐曲阶段执行。

## 登记输入

演唱会本地文件：

```bash
.venv/bin/python -m workflow.live new my_concert --source '/Volumes/harddisk_5T/source.mkv' --artist 'Artist' --artist-zh '歌手中文名' --title '2026年中文演出名' --title-en 'Event 2026' --date 2026-01-01
```

歌单使用 `concerts/my_concert/setlist.txt`，或登记 `--setlist-url` 后使用既有 setlist.fm API 配置。文件格式沿用 `歌名 | 参考原唱 | 备注`，过场标记和串烧规则不变。

单曲视频链接使用同一入口：

```bash
.venv/bin/python -m workflow.live new my_single --kind single --url 'https://www.youtube.com/watch?v=VIDEO_ID' --song-title 'Song Name' --artist 'Artist' --artist-zh '歌手中文名' --title '专辑名或中文节目名' --title-en 'Album or Event'
```

单曲也可用 `--source`；需要截取时登记 `--start 2 --end 240`，单位为秒。新单曲项目和演唱会项目共用曲目结构，历史 `singles` 虚拟场次继续可读，不强制搬动既有数据。

## 准备到审稿页

```bash
.venv/bin/python -m workflow.live run my_concert
.venv/bin/python -m workflow.live serve
```

`run` 默认执行 `source → split → subtitles → posting → preview → covers`，不自动进入成品或投稿。新封面完成视觉复核并发布后同步投稿信息；没有复核的版本停在待审状态，保留已有发布封面。`--auto-review` 运行既有视觉复核模块，不代表人工审稿通过。

演唱会封面召回默认每两秒抽取一帧，按时间分段覆盖全曲，再按缩略图的空间色彩差异补足最多 48 个候选。相似画面去重，舞台全景和侧脸同样可入围。少于三种候选时用半秒步长再扫一遍，最终选帧由视觉复核决定。

封面续跑时，若某张母图的人物、姿态、物件和台标检查都通过、仅文字排版被退回，`covers` 优先逐字节复用该母图，试排单行长标题并重新复核四比例，不重新选帧生图。该替代排版写入审核stage的framing配置；署名的字号规则和底部安全区继续执行。原图或审核绑定变化则不复用，替代排版仍未通过时不自动发布；存在人物、物件或残留台标问题的母图不会进入这一修复分支。

只重跑指定模块和歌曲：

```bash
.venv/bin/python -m workflow.live run my_concert --from posting --to preview --songs 1,2
.venv/bin/python -m workflow.live run my_concert --from covers --to covers --songs 1 --replace-covers --auto-review
```

已有精校的单首可以按原片时钟向内裁剪，例如 `run my_single --from preview --to preview --start 11 --end 210`。该操作备份原字幕、音频与范围配置，复用精校文字和人工定稿，裁剪并重排字幕、注释、音频和水印，再生成199秒预览，不调用ASR或翻译模型；重复执行同一范围不会再次平移。需要同步改写画面介绍时从 `posting` 开始并加 `--force`。向外扩展或整批裁剪不走这种复用方式。已发布的封面被直接复用；封面候选先前被拒绝时，常规 `covers` 接续会结合缺陷重新选帧。

### 现有封面批量重新排字

复用母图的排版修改与 `--replace-covers`（重新选帧、生图）是不同操作。先建立声明式批次：

```bash
.venv/bin/python -m workflow.live plan-cover-relayout --batch work/cover-relayout-20261118 --copy-inventory work/cover-text-audit-20261118/inventory.json
.venv/bin/python -m workflow.live run --batch work/cover-relayout-20261118 --from covers --to covers --local --dry-run
.venv/bin/python -m workflow.live run --batch work/cover-relayout-20261118 --from covers --to covers --local
```

文案盘点为逐曲JSON列表，使用 `slug / name / names / nickname / event_short / proposed_subtitle / status`，只有 `status=可先试排` 的记录进入队列。计划器重新扫描正式可见曲目并按真实目录去重，排除选品池、隐藏项；再次核验完整四版成品、母图、已有参考图、已记录时间及裁切记录。`summary.json / inventory.json` 列出总数、待试排数量与缺失原因；缺昵称、MV、队歌、合作署名等未定文案保留待处理，不猜测填写。新批次目录不可覆盖已有队列。

任务继续由 `live.pipeline` 和共享 `runtime.HostPool` 派发，每台一次一首；此模式只在本机做CPU排版。它使用独立的 `cover-layout-dispatch.lock` 和内置盘 `cover-layout` 槽位，不占用两台Mac的重型任务槽，避免整批排字阻塞成品编码。ASR、FIBO生图、原片准备和编码仍共用原重型槽位，每台至多一首。存活任务按资源类型接管，暂停、续跑沿用标准批次行为，不能另启一套批次Python脚本。排版批次只允许 `covers` 阶段，禁止同时启用 `--replace-covers`，也不运行ASR、翻译、视频预览、视频编码或AI生图。

`cover-relayout.json` 锁定每首的母图字节哈希、活动审核版本、结构化第二行及各比例取景。已审核的裁切须找到对应记录，缺失时退回待处理；旧版未审核母图的窗口从正式 `framing.json` 按原有 `ImageOps.fit` 语义换算，不按新人脸检测擅自重裁。完整PNG母图逐字节复用，原有生成模型与耗时元数据保留。只新生成四张加字封面，试排放在本曲 `workflow/covers/relayout/`。源版本变化或试排文件被修改时停止该项，不覆盖后来人工定稿。

默认停在待视觉复核；给同一批次加 `--auto-review` 核对母图哈希、四种固定裁切、署名、输出尺寸、目标与实际字号，并绑定四张排字成品的文件哈希。此模式直接复用原有母图及取景，不打开视频或补抽原片帧，只有绑定当前 `stage.json` 哈希的通过记录才能替换。失败保留旧封面与原因，不自动重新生成母图。发布复用 `reviewed_cover.publish → delivery_bundle.write_bundle`，同步B站、抖音及交付JSON，再核对审稿服务四版图片字节；不会上传到外部平台。断点接续复用相同试排，不重新抽取候选或重新生图。新文案随活动母图保存在 `masters.json.cover_copy`，后续正式生成器和统一导出继续使用该结构化配置，人工第一行标题保持原来源。

默认第二台 Mac、密钥路径、本机 FIBO 模型与副机 FIBO 配置路径读取 `delivery_defaults.json.worker`。`--local` 只用本机；`--remote user@host --key ~/.ssh/key` 显式指定副机。副机须已安装相应 GPU 环境与模型，失败不会静默改用 CPU。YouTube 原片与选品下载默认使用 Chrome Default 会话、本机 bgutil PO Token 和 yt-dlp 原生传输。无需手填浏览器参数；需要覆盖浏览器或代理时可使用 `--browser chrome --proxy http://127.0.0.1:7890`；Cookie 与 PO Token 沿用共享下载模块，不写进项目文案。

## 已确认预览的成品制作

现有字幕的语气词规则可独立检查，不触发制作或模型任务：

```bash
.venv/bin/python -m workflow.live audit-subtitles
.venv/bin/python -m workflow.live audit-subtitles --apply --report-dir posts/subtitle_rule_audit/my_run
```

默认只生成全库报告，`--apply` 备份后通过标准字幕导出修复确定的问题；人工定稿、讲话和无法确定语义的行保留，已编码成片与投稿回执不改。详见 `docs/design/song_translation_workflow.md`。

```bash
.venv/bin/python -m workflow.live run my_concert --from delivery --to delivery --confirmed
```

`--confirmed` 表示用户已经确认这一批预览，直接复用字幕、封面和投稿资料。未指定时按正式审稿状态筛选。不会在成品阶段重新识别、重新翻译或自动做内容修复。

用户要求因字幕修改重出已有成片时，在同一 `delivery` 命令加 `--force`。它跳过调度层的“文件存在即复用”，进入正式制作器核对完整输入指纹；字幕等输入变化才重编码，相同指纹仍复用，重启接续不重复编码。新成片安装成功前旧成片继续保留，完成后经 `delivery_bundle.write_bundle` 同步投稿路径，不自动替换平台视频。

### 字幕修订后重出已发布成品并在原稿替换

识别或对齐规则修订后，已发布的歌按下面固定顺序更新。每一步都可单独重跑；任何一步失败都停在原地，已有成品、回执和线上稿件保持原样。

1. **重跑单首字幕**：`.venv/bin/python -m workflow.song.run song <场次> <歌曲目录>`。识别走 `reports/asr31_cache.json` 缓存，不重新人声分离，只重做对齐、校准和翻译。先把 `subs/` 和缓存复制到该曲 `reports/before-<原因>-<时间>/`；场次 `workflow/speech-review-plan.json` 里有该曲已复核讲话时，随后运行 `revise-speech <slug>`。人工定稿不覆盖。
2. **人工看预览**：审核页刷新即可。以 `subs/lyrics_poetic.ass` 的新旧差异为准，未确认的不进入下一步。
3. **重出 4K**：`.venv/bin/python -m workflow.live run <场次> --from delivery --to delivery --confirmed --songs <序号,...> --force [--wait-for-dispatch]`。只出 B站单渠道，字幕输入变化才重编码；旧成片在新成片安装前保留。本机内置盘需保留 12 GiB 以上加输出空间（`render_space.RESERVE`），不足时本机任务立即失败，副机不受影响，重跑即可。
4. **绑定替换目标**：`.venv/bin/python -m post_bili.replace_targets posts/<批次名> <场次>/<歌曲目录> ...`。只写计划：逐首绑定原 BV、aid 和旧回执，旧回执备份在 `receipt-backup/`，成品尚未重出时记下当前 `products.json` 作为「等它变化」的基线。不访问 B站。
5. **在原稿替换视频**：`.venv/bin/python -m post_bili.replace_video posts/<批次名>/targets.json --submit --watch`。必须有用户的明确授权。每首的编辑写入都经 `post_bili.upload.paced`，和投稿、改标题、换封面共用同一节奏（间隔 8–10 分钟，每第 6 次再多 5 分钟），遇 412／429 停下冷却；已提交的编辑只回读，不重发。
6. **核对**：`status.json` 全部 `verified` 后，线上标题、简介、封面、标签、合集归属保持原样，只有视频 CID 变化；合集用 `post_bili.finalize_collection` 重新核对。

默认只出 B站 4K60，使用苹果流式路径：解码／插帧后的帧直接进入字幕水印合成与 HEVC 编码，不落地帧图片或 60fps 中间视频。原生 60fps 跳过插帧。明确需要双渠道时使用 `--platforms bilibili douyin`，才进入共享母版策略。编码预设唯一位于 `workflow/encoding.py`。

横版画面铺满 3840×2054，下方只留 106px 磨砂条放中文一行；英文是画面最后一行，中文紧贴其下。原片自带黑边（如 2:1 的 1920×960 宽银幕）时，交付入口在本机测出真实画面区域写入 `policy.json` 的 `picture_box`，副机只读该记录；画面按填满裁切，宽银幕裁左右而不缩小，水印坐标随之换算，磨砂条取自真实画面底边。`picture_box` 参与输入摘要，改动后不会复用旧成品。成品验收 `media.check_no_letterbox` 在多个时间点抽样顶部与字幕条上方，每个点都是纯黑即判失败，不交付。预览中文条高度与成品一致（1920×53）。

输入、最终产物在外盘；插帧及工作缓存位于执行 Mac 内置盘。副机编码在副机本地完成，回传及摘要核对后安装到主机外盘。日志记录执行机器、起止时间、准备、编码、传输等阶段耗时。

## 全量批次与暂停续跑

正式批次目录的 `queue.json` 示例：

```json
{
  "projects": [
    {"concert": "first_concert", "songs": ["01_first_song", "02_second_song"]},
    {"concert": "singles", "songs": ["existing_single_name"]}
  ],
  "remote": "user@second-mac",
  "render_platforms": ["bilibili"],
  "options": {"confirmed": true},
  "awaiting_user_review": [],
  "blocked_jobs": {}
}
```

历史 `concerts + priority_status.json` 队列由输入适配器读取，既有成品继续复用，无需跑旧脚本。

```bash
.venv/bin/python -m workflow.live run --batch posts/my_batch --from delivery --to delivery --dry-run
.venv/bin/python -u -m workflow.live run --batch posts/my_batch --from delivery --to delivery --confirmed
.venv/bin/python -m workflow.live pause posts/my_batch
.venv/bin/python -m workflow.live run --batch posts/my_batch --from delivery --to delivery --confirmed --resume
```

需要等前一批全部完成后再开始新项目时，仍使用同一入口，例如 `run my_single --from source --to preview --after-batch posts/my_batch`。等待期间不领取机器槽位、不暂停前批次；只有前批次正式结果为全部成功完成才开始，暂停、失败或进程退出都不算完成。

暂停停止领取新任务，当前一至两首收尾。恢复只处理剩余任务。调度器重启会接管存活的标准工作进程，单曲锁和机器锁防止重复运行；单首失败记录原因并让其他歌曲继续。失败不无限重试，修复后明确接续。

远端标准工作进程开始业务阶段前先确认 SSH 可用。副机重启或暂时断线时，保留当前歌曲和机器槽位，每30秒重试连接，主机继续工作；不因离线连续领取并消耗其他歌曲的失败次数。恢复连接后继续当前歌曲，等待期间收到批次暂停则退出等待。已经运行到中途才断线的歌曲仍保留失败记录，按原有队尾补跑策略接续。

`workflow_status.json` 是批次当前状态，`jobs/<任务ID>/worker.log` 和 `result.json` 是逐首日志与耗时；`render_status.json / products.json` 是实际成品记录。导出及页面统一使用 `delivery_bundle`。

精校完成后，歌词和讲话的显示时间统一前移 0.8 秒，直接写入逐句表、SRT 和各版 ASS。预览和成品按文件时间显示。精校记录在 `subs/profile.json` 中保存已应用的提前量 `subtitle_lead_ms`。已有定稿只调整提前量时，按新旧差值同步平移显示时间戳，保留词句、译文和识别结果；已使用目标提前量的曲目直接复用。

讲话字幕以 `Speech` 样式标记。动态预览与 4K 成品的中文和原文统一显示黄色 `#FFD666`。成品把字幕烧入画面，样式改动在重新编码时写入。

口头填充词 `you know` 保留在讲话原文中，中文只译有实义的部分。场次开启 `subtitle_trim_trailing_punctuation` 后，所有正文字幕的原文和译文去掉行末标点。已有预览通过 `.venv/bin/python -m workflow.live refresh-subtitle-style <slug>` 重导出显示效果。

有已复核的现场讲话时，场次 `workflow/speech-review-plan.json` 记录原片字幕时间和译文。用 `.venv/bin/python -m workflow.live revise-speech <slug>` 更新已生成的预览字幕。精校重跑也会应用同一份复核记录。详见 [现场讲话与唱段分流](design/unified_alignment.md#现场讲话与唱段分流2026-11-23)。

## 选品流精校字幕

```bash
.venv/bin/python -m workflow.live selection --dry-run
.venv/bin/python -u -m workflow.live selection
.venv/bin/python -m workflow.live pause posts/selection_subtitles
.venv/bin/python -u -m workflow.live selection --resume
```

输入适配器 `selection_subtitles` 读取外盘选品下载队列的已完成快照，只登记有真实原片和下载校验时长的视频。按 `youtube_identity.singles_index` 的YouTube ID关联工作流单曲；已有单曲继续使用原目录、人工边界和定稿，不能按同名歌曲认领。不同ID保留为不同版本，重复ID只派工一次。新单曲登记在 `selection_singles`，标记 `selection_only`，不冒认成已加入完整工作流的单曲，也不在工作流侧边栏混入缺投稿资料的条目；运行仍使用唯一 `live.pipeline → runtime.HostPool`，双Mac各一首。

取词错误保留具体服务原因。自最近一次成功任务起，三个不同曲目因备用歌词服务请求异常取词失败时，调度器自动写入 `PAUSED`，停止新派工、当前歌曲收尾。同一首重试不重复计数。歌名或歌手未匹配时记录到单曲并继续派工。公共服务恢复后用 `--resume` 续跑，副机下线时加 `--local`。

选品下载队列也识别其 `_queue/PAUSED` 标记，可用同一 `workflow.live pause <队列目录>` 发出暂停。当前文件下载和校验完成后停止，不继续领取下一个；启动时保留人工暂停，只有下载器明确传入 `--resume` 才清除。字幕批次与下载队列的暂停标记分别保留。

副机字幕环境一次安装 `requirements-subtitles.txt`，逐曲执行前检查所需模块和配置，缺依赖不先浪费一轮人声分离。仅字幕供应商所需配置通过加密SSH标准输入进入单曲进程内存，不进入命令行、日志或远端配置文件。普通横屏字幕预览不依赖封面或投稿片头文案，竖屏排版在实际请求时校验其标题署名。

分离人声的各遍识别全无有效词时，精校从原片混合音轨再识别两遍。识别结果仍按现有对齐和复核流程处理。没有可显示字幕行时保留诊断并报出具体原因；只有现场讲话且歌词 SRT 为空时可以继续翻译讲话。

仅执行 `subtitles → preview`：缺参考歌词时走正式获取与本地歌词库，随后执行现有分离、ASR对齐和翻译；既有精校字幕直接复用，不重做人工定稿。该模式跳过投稿文案和封面，不出4K成品、不上传。副机结果回传后清理本次内置临时目录，保留安装的模型和环境。某首失败写入标准任务日志，继续下一首。

已选定制作封面和投稿信息的选品单曲可以用声明式批次运行 `workflow.live run --batch <目录> --from subtitles --to covers`。封面和投稿标题按该视频的歌手及演出信息生成，素材库中的“选品流单曲”只是目录名。

封面初筛最多保留六帧，先复核前三帧。如三帧都不合适，复核其余入围帧。已确认位置固定的原片台标可逐曲登记在 `song.json.cover_logo_boxes`，坐标为原片宽高归一化后的 `[左, 上, 右, 下]`。换帧继续沿用同一范围，出图仍须经过两种封面的视觉复核。

取词统一由 `live.lyrics.fetch_part` 执行：优先复用已有 Genius 或 LRCLIB 缓存，再尝试 Genius；访问异常或无法确认版本时切换到 LRCLIB 的正式公开API。Genius 网络异常会共享退避10分钟，避免两台任务重复请求已经不可用的服务。LRCLIB 请求在主机串行且间隔至少500ms，沿用请求重试对429/503和 Retry-After 的处理。只接受歌手、歌名和明确客串艺人一致、非纯伴奏且有实际歌词的记录。M/V、舞蹈练习视频和表演视频等明确的上传格式先从查询名去掉，韩英双语歌名允许查询英文别名。其他演出后缀在原名匹配失败后再尝试基础歌名。用户明确指定的 Genius 链接不自动替换为另一来源。

备用源文本仅作参考，不采用其时间轴；实际字幕仍经本视频人声分离、ASR、校准和翻译。来源写入 `song.json` 的 `lyrics_urls`、`reference_sources` 并存入共享歌词库；LRCLIB 来源不冒充 `genius_urls` 或 Genius 歌曲资料。选品批次每次从唯一入口接续时优先派发先前失败歌曲，其余保留原队列顺序，完成项跳过；运行中仍沿用单次队尾补跑。

核实原唱的翻唱曲目可在歌单逐曲设置 `reference_artist`，用于在 Genius 与 LRCLIB 查找原版歌词。视频演唱者继续取该曲目的 `artist`，并在投稿资料中分别标注本视频演唱者和原唱。

日语单曲可登记已核实的 `utaten_url`，串烧可在 `part_references` 按曲名分别登记 `artist` 和 `utaten_url`。取词阶段核对网页的歌手与曲名，保留正文并去掉注音，来源按 `utaten` 记录。日语、韩语和中文的参考歌词可按字检查文本长度。经人工核实的其他来源可以按原唱、歌名及来源链接登记到共享歌词库的 `verified` 类别，作为缓存参考。

选品页“精校字幕”只有“已完成 / 未开始”，以正式诗意版或直译版ASS与实际工作流预览文件共同判定，不能拿下载完成或初译版充数。播放自动优先使用对应工作流预览，通过审核页同一ASS渲染器叠加字幕；已有已下载原片仍可在尚未生成字幕时播放。列表读取不会触发ASR或转码，状态更新不会打断正在播放的视频。`selection.json` 保留ID映射及未纳入原因，重新运行命令会接入当时新增的已下载歌曲。

选品任务在每首收尾后检查新增的已完成下载，只有新ID才扩展声明式队列；共用 `HostPool` 的任务身份集合，当前运行和已经完成的歌曲不会重复派工。失败项在队尾最多补跑一次，成功结果覆盖该项本轮失败统计，持续失败的保留明确错误。恢复时已有字幕和预览的歌曲直接跳过。该续入只发生在取下一首时，不增加后台轮询服务。

选品状态先读取轻量下载清单（`/api/selection-downloads?details=false`），只读队列，不扫描工作流和字幕文件；下载数量、分辨率、帧率和播放按钮先显示，随后完整状态补齐精校和工作流关联。尚未核对的精校状态不记为“未开始”，此时点击播放仍查询正式优先片源，保证已有精校预览优先。浏览器先显示上次状态快照再立即更新，不因快照超过五分钟而清空页面；状态更新保留播放器节点和播放进度。完整接口按一次请求固定ID索引，用已解析的目录身份读取字幕状态，不逐行重读整份歌单；发布时间另行读取，不阻塞下载或字幕状态。

## 投稿与封面模板

具体字段、正文示例、优先级和代码位置见 [投稿文案与封面文字模板](/Users/gold/repos/adele/docs/design/publication_templates.md)。新封面发布或成品交付都更新投稿资料。B站和抖音资料按同一事实来源派生；制作不等于上传，发布仍由明确授权的投稿工具执行。

登记资料（`concert.json` 的 `artist_zh`、`title_en_short`、`cover_event_short`、`bili_title_event_zh` 等）或标题模板变了之后，用下面的命令让整场已有的投稿资料跟上：

```bash
.venv/bin/python -m workflow.live refresh-posting <slug> [--songs 目录名 ...]
```

每首歌：歌手中文名按登记统一（整场登记的名字用于这场的主唱本人，人工署名 `vertical_preview.json.cover_artist_zh` 优先，嘉宾不继承），草稿标签、歌名记录、字幕片头里的歌手名一起换；再走一遍投稿阶段，刷新草稿标题和简介、核验并重写投稿打包文件。不调模型、不占机器槽位，长时间制作在跑时也能用；正在制作的歌（`.workflow-job.lock` 被占用）跳过并在结果里标 `running`，做完后再运行一次。封面文案里还留着旧歌手名的只报告（`warnings`），封面按「母图重排」流程重排，不在这里自动改。实现在 `workflow/live/posting_sync.py`。

审核服务（`uvicorn server.app:app`）是常驻进程，投稿标题由它按当前代码现算：改了标题模板或生成器代码后要重启它才会显示新标题；只改数据文件（`concert.json`、各曲草稿）不需要重启，刷新页面即可。

## 验证与历史代码

```bash
.venv/bin/python -m unittest discover -s tests
ADELE_MEDIA_SMOKE=1 ADELE_REMOTE_SMOKE=user@second-mac .venv/bin/python -m unittest tests.test_media_smoke
```

第二条仅使用合成的两秒素材，验证原生 60fps、30→60 插帧及 SSH 回传，不改变实际曲目。需真实 Mac GPU 和已配置 SSH 环境。

重构前源码保存在 `main` 的 `5c380b3`。旧批次脚本删除清单及摘要见 `docs/design/removed_legacy_scripts.json`，可用 `git show 5c380b3:legacy_batch_sources/<原路径>` 查阅。素材、人工定稿和历史回执不在删除范围。

独立演唱会按顺序启动时，后场使用 `run <slug> --wait-for-dispatch`。它等待前场释放调度锁，即使个别歌曲待复核也能接续。确需前一批全部通过时才用 `--after-batch`。启用自动复核的封面对选帧或闭眼错误会重选，对视觉退回会再试，仍有缺陷则保留失败记录。

### 完整全篇演唱会预览版

在拆分单曲流程之外，可为整场演唱会生成与单曲共享离线字幕锚点的完整全篇预览版（设计见 [完整全篇演唱会方案](design/full_concert_edition.md)）：

```bash
.venv/bin/python -m workflow.live full-concert <slug> --preview       # 曲外讲话全量识别翻译 + 全场合轨 ASS + 外盘 1080p 浏览器预览代理
.venv/bin/python -m workflow.live full-concert <slug> --rebuild-subs  # 单曲或讲话修改后秒级重拼全场字幕与章节
.venv/bin/python -m workflow.live full-concert <slug> --gap-speech [--gaps 0,4 --force]
```

每首单曲在 `subs/timeline_anchor.json` 沉淀双坐标系（单曲相对时间 + 整场绝对时间）与指纹；歌曲之外的开场白、曲间 MC、ACT 过场独白与谢幕讲话由 `workflow/full_concert.py` 经双轨（`vocals.wav` + `audio.flac`）AudioSet 门控、上下文 ASR 与批翻译后存入 `concerts/<slug>/gap_speech.json`。全场预览条目 `00_full_concert` 独立标记 `kind="full_concert"`，不混入 `Concert.song_items()`，但在审稿服务 `:8160` 中自动置顶排在该场次第 1 位，支持按「全部章节 / 仅看曲外讲话」快速跳转与双向编辑回写。

### 演唱会切分与原稿替换

已有切点直接用于对应歌曲的字幕、预览和成品。需要修订时，通过标准入口的 `--cut-plan PLAN.json` 导入绑定原片的区间表，保存旧版本后更新选区。

投稿沿用原回执绑定的 BV，替换计划中填 expected_duration，让发布工具校验实际 4K 文件时长。已有稿件按 post_bili.replace_video 替换并回读。
