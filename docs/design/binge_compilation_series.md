# 旗舰合辑与专题/年度盘点完整设计方案（v2.0）

> **适用账号**：朝阳Adele（4K60FPS + Hi-Res 无损欧美/全球音乐现场与 MV 精校中英字幕）  
> **文档状态**：设计草案（v2.0 — 纳入单歌手、2026 年度盘点三部曲、历届格莱美/超级碗、欧洲足球队歌、健身房无间断专场，以及“防遗漏检索 → 缺口补齐”标准机制）  
> **关联规范**：[growth_and_title_optimization.md](file:///Users/gold/repos/adele/docs/design/growth_and_title_optimization.md)、[publication_templates.md](file:///Users/gold/repos/adele/docs/design/publication_templates.md)、[full_concert_edition.md](file:///Users/gold/repos/adele/docs/design/full_concert_edition.md)

---

## 一、背景、市场验证与核心目标

### 1.1 解决的核心痛点
当前账号单曲生产规模、4K60+Hi-Res 画音质、精校双语字幕及活跃粉丝互动率（48.5%）均已具备显著壁垒，但存在**“高公域播放、低关注转化”**（非粉播放 98.4%，播转粉率 0.082%，主页涨粉仅 1.6%）。根本原因在于：单曲切片让观众记住的是“歌手”，而非“这个 UP 主值得长期关注”。

### 1.2 B 站同类市场验证（对标拆解）
站内已验证的同品类合集（如 `合集·4K欧美`，33 条视频）表现如下：
- **单条播放量级**：5 万–62 万（霉霉 9 首现场 62.4 万、阿黛尔 5 首现场 47.3 万、霉霉维密 4 场 38.2 万、艾薇儿 6 首 28.1 万、火星哥 8 首 17 万、姆爷 5 首 7.4 万、盆栽 8 首 6.4 万）；
- **核心结构共性**：集中在 **5–9 首 / 17–30 分钟**，动词统一使用 **`一口气听`**（触发后台循环/学习陪伴/一键收藏心智），封面极简干净（高颜值正脸特写或造型竖切拼图，不糊大字），标题尾句配**网感情绪钩子**，全部收进同一个高播总合集形成“满屏大数字”的转粉压迫感。

### 1.3 我们的差异化降维打击点
1. **画音与字幕代差**：真 4K60 插帧 + Hi-Res 无损 + 逐句精校诗意双语字幕（含现场讲话翻译），正面碾压旧源拉高/无字幕搬运拼盘；
2. **新片源时间差**：除经典名场面外，独家覆盖 **2025–2026 最新顶级巡演与音乐节母带**（A 妹永恒阳光 2026、Gaga 2025–2026、霉霉 2025 收官、啪姐 2025、娅娅/Lorde/Chappell Roan 2025–2026）；
3. **双线并进补齐蓝海**：对标账号几乎只做老现场与杂烩主题，尚未系统铺开 **`4K 修复神级 MV`** 合集，我们现场 + MV 双线并行；
4. **结构化视听体验**：每首配轻量定调卡片 + 分段响度统一（`-14 LUFS`）+ 置顶可点击时间轴 + 投票弹幕互动。

### 1.4 阶段目标指标
- **播转粉率**：从大盘 `0.082%` 提升至 `>= 0.30%`；
- **收藏率**：达到单曲平均收藏率的 `2.5x–4x`；
- **主页转化**：通过独立旗舰总合集形成系列追更，拉升主页新增粉丝占比。

---

## 二、五大旗舰栏目矩阵（一套引擎全通吃）

将系列化合辑收拢为 **5 条高复用主线**，底层共用同一套声明式合辑引擎，仅按栏目切换 **3 种转场/剪辑模式**：

| 栏目线 | 核心句式 / 定位 | 首数与时长甜区 | 转场/剪辑模式 | 核心作用 |
| --- | --- | --- | --- | --- |
| **A. 单歌手·神级现场** | `一口气听 {昵称} {X} 大神级现场` | 5–8 首 / 20–30 分钟（完整唱段，收紧前导空镜） | `standard_card`（2.5 秒定调卡片） | 稳定周更主力、吃粉丝长尾与高收藏 |
| **B. 单歌手·神级 MV** | `一口气看 {昵称} {X} 大神级MV` | 5–7 首 / 18–28 分钟（完整版不剪断） | `standard_card`（2.5 秒美学卡片） | 抢占竞品空白蓝海、强视觉回忆杀 |
| **C. 殿堂大事件 & 公共主题** | `历届超级碗 / 历届格莱美 / 欧洲足球队歌 / 世界杯战歌` | 6–10 首 / 22–35 分钟（超级碗长秀取核心高光 2.5–3.5 分/届） | `standard_card` 或 `countdown_rank` | 打破单一饭圈天花板、冲 10 万+ 大爆款 |
| **D. 2026 年度盘点三部曲** | `2026 十大神级现场 / 2026 十大神级MV / 2026 上升期最快十大歌手` | 10 首 / 25–32 分钟（每首 2.5–3 分钟精华 + 倒数揭晓） | `countdown_rank`（TOP 10 → TOP 1 倒数卡片） | 抢 **12 月下旬–元旦** 年终搜索爆发流量、立专业权威 |
| **E. 健身房 / 有氧无间断专场** | `健身房狂飙 40 分钟｜欧美高燃炸场现场无间断连播`（+ 夏奇拉 2026 完整全场） | 10–12 首高 BPM 现场 / 35–45 分钟 | `seamless_workout`（0 黑屏、去讲话、1.5 秒交叉淡化 + 角落轻歌名） | 真实粉丝刚需、极高单次观看时长与复播率 |

---

## 三、盘点选题的“防遗漏检索 → 缺口补齐”标准机制

**核心原则**：做“十大盘点 / 历届经典”绝不能只从手头现有目录凑数——一旦漏掉公认的头号经典（例如历届超级碗漏了 MJ 1993 / Prince 2007，或 2026 年度 MV 漏了 VMA 年度最佳），评论区会被刷屏质疑“专业度”。必须先做**外部权威检索定终极名单**，再对照本地库生成**缺口补采清单**：

### 3.1 四步标准盘点流程
1. **多源权威交叉检索（防遗漏）**：
   - **年度盘点**：交叉核对当年 **Grammy（第 68 届）+ MTV VMA 2026 + Billboard 年终榜 + Rolling Stone / Pitchfork 年终盘点 + Coachella / Glastonbury / Super Bowl LX**，列出 15–20 项候选池；
   - **历史经典（超级碗 / 格莱美 / 足球队歌）**：交叉核对权威媒体历史总榜（Rolling Stone / Billboard / 官方播放热度）+ 中文乐迷/B 站讨论度最高的名场面，兼顾“国际权威性”与“中文观众记忆点”；
2. **本地库存精准比对（区分三档状态）**：
   - `✅ 已有4K成品/已过审`：直接复用；
   - `🟡 已有原片/选品未交付`：走标准 `workflow.live` 补齐字幕、封面与 4K 成品；
   - `🔴 缺口待补采`：汇总成规范的 `gap_fill_urls.json` 清单；
3. **统一走项目现有下载队列补齐素材**：
   - **严禁使用临时 `yt-dlp` 命令零散下载**；所有缺口原片统一录入项目现有下载队列（沿用断点续传、分批间隔、PO Token 与校验），补齐后按标准 `workflow.live` 跑完精校字幕与 4K60 交付；
   - 补回来的每一首高质量缺口曲目，**先作为单曲/专场资产沉淀入库，再编入盘点合辑**——做到“一材两用”（单曲赚公域，盘点赚转粉）；
4. **合理划分“范围口径”（防被挑刺）**：
   - 如果某期因极早期片源画质太糊（如 1980s 标清）确实无法做真 4K 修复，标题直接诚实限定范围（例如 **`近 15 年格莱美十大神级现场`** 或 **`21 世纪超级碗封神名场面`**），既保 4K60 画质招牌，又不留评论区口实。

---

## 四、重点专题与年度盘点：本地存货 vs 必补缺口明细（截至 2026-12-17）

### 4.1 历届超级碗中场秀专题（本地覆盖率极高，最快可成型！）
> **剪辑形态**：单届中场秀约 13–14 分钟，盘点合辑不可直接硬拼 10 届完整版（会超 2 小时）。建议做 **《一口气听历届超级碗中场秀最封神的 10 个名场面》**（每届精剪最炸 2.5–3.5 分钟核心高潮，总长 **28–32 分钟**），同时将每届 13 分钟完整版独立收进 `历届超级碗中场秀` 合集互相导流！

- **✅ 库里已有（12 届，`concerts/singles/songs/next_20261031_*`）**：
  - `2013` Beyoncé & Destiny's Child、`2014` Bruno Mars & RHCP、`2015` Katy Perry & Missy Elliott、`2016` Coldplay & Beyoncé & Bruno Mars、`2017` Lady Gaga、`2018` Justin Timberlake、`2019` Maroon 5、`2020` Shakira & J.Lo、`2022` Dr. Dre / Snoop / Eminem / Kendrick / 50 Cent / Mary J. Blige、`2023` Rihanna、`2025` Kendrick Lamar & SZA、`2026` Bad Bunny & Lady Gaga & Ricky Martin。
- **🔴 必补殿堂级缺口（按优先度，仅缺 4 届就能凑齐历史最强阵容）**：
  1. **`2007` Prince（《Purple Rain》迈阿密暴雨封神）** — 几乎所有权威榜单公认的历史第 1，必补！
  2. **`1993` Michael Jackson（《Billie Jean / Black or White》）** — 现代超级碗中场秀开山鼻祖，必补！
  3. **`2021` The Weeknd（《Blinding Lights》镜面迷宫名场面）** — 与账号盆栽基本盘高度契合，必补！
  4. **`2024` Usher（《Yeah!》群星齐聚）** — 补齐 2013–2026 连续 14 年完整档案；
  5. *(加分项)* **`2002` U2（9·11 致敬）** / **`2012` Madonna（《Vogue / Like a Prayer》）**。

---

### 4.2 历届格莱美神级现场专题（适合拆成两档：历史封神 + 近十年）
- **✅ 库里已有（6 届完整场共 99 首 + 单曲）**：
  - 完整届次：`grammys_2013`（20 首，含 Taylor Swift / Bruno Mars / Rihanna / Justin Timberlake / Ed Sheeran）、`grammys_2014`（21 首，含 Beyoncé《Drunk in Love》、Daft Punk & Stevie Wonder《Get Lucky》、Kendrick & Imagine Dragons《m.A.A.d city / Radioactive》、Taylor Swift《All Too Well》、Lorde《Royals》、P!nk）、`grammys_2023`（12 首）、`grammys_2024`（12 首，含 Dua Lipa / Billie Eilish / Miley Cyrus / SZA / Olivia Rodrigo / Luke Combs & Tracy Chapman）、`grammys_2025`（16 首，含 Billie / Sabrina / Chappell Roan / Benson Boone / RAYE / The Weeknd / Shakira / Charli XCX）、`grammys_2026`（18 首，含 Rosé & Bruno Mars《APT.》、Lady Gaga《Abracadabra》、Sabrina《Manchild》、Lola Young《Messy》、Olivia Dean《Man I Need》、Post Malone 致敬《War Pigs》）；
  - 另有单曲：`2017` Ed Sheeran《Shape of You》、《2020` BTS & Lil Nas X《Old Town Road》。
- **🔴 必补殿堂级缺口（若做“全历史十大格莱美现场”绝不能漏）**：
  1. **`2016` Kendrick Lamar** —《The Blacker the Berry / Alright》（权威媒体普遍评为历史第 1）；
  2. **`2001` Eminem & Elton John** —《Stan》（历史级破圈合作，极契合你账号姆爷盘）；
  3. **`2012` Adele** —《Rolling in the Deep》（声带手术后复出横扫 6 奖，贴合 `朝阳Adele`！）；
  4. **`2017` Beyoncé** —《Love Drought / Sandcastles》（金色女神艺术舞台）；
  5. **`2010` P!nk** —《Glitter in the Air》（高空吊环水幕真唱天花板）；
  6. **`2004` Prince & Beyoncé** —《Purple Rain / Crazy in Love》开场串烧；
  7. **`1988` Michael Jackson** —《Man in the Mirror》 / **`1998` Aretha Franklin** —《Nessun Dorma》救场传奇；
  8. **`2019–2022` 补强**：`2019` Lady Gaga《Shallow》、`2021` Dua Lipa《Levitating》/ Taylor Swift 森林串烧、`2022` Silk Sonic / BTS《Butter》/ Olivia Rodrigo《drivers license》。
- **实操分期建议**：
  - **立刻可出（0 缺口）**：《一口气听近年格莱美最炸的 8 大神级现场（2023–2026）》；
  - **补齐上述 6–8 首缺口后出终极王炸**：《一口气听格莱美历史公认的 10 大封神现场！》。

---

### 4.3 2026 年度盘点三部曲（抢 12 月下旬～元旦黄金窗口）

#### ①《2026 欧美乐坛十大神级现场》
- **✅ 已有硬核候选**：
  - Rosé & Bruno Mars《APT.》（第 68 届格莱美开场摇滚版，`grammys_2026`）
  - Lady Gaga《Abracadabra》（第 68 届格莱美 + `gaga_mayhem_requiem_2026`）
  - Sabrina Carpenter《Manchild》（第 68 届格莱美机场主题舞台，`grammys_2026`）
  - Bad Bunny（& Lady Gaga / Ricky Martin）Super Bowl LX 中场秀（`next_20261031_g6fuwd4wnd8`）
  - Ariana Grande《永恒阳光巡演 2026》代表作（`ariana_eternal_sunshine_tour_2026`）
  - Shakira 2026 马德里演唱会代表作（`shakira_madrid_2026`）
  - Post Malone 摇滚全明星致敬《War Pigs》（`grammys_2026`）
  - Chappell Roan（`chappell_lolla_brasil_2026`）/ Lorde（`lorde_acl2026`）/ Olivia Rodrigo（`olivia_acl_lclxvyamuce`）/ The Weeknd（`TGA 2026`）
- **🔴 建议核查补齐的 2026 大事件缺口**：
  - **Coachella 2026**：Sabrina Carpenter & Madonna《Vogue / Like a Prayer》、Justin Bieber & Billie Eilish 惊喜合体、Karol G 压轴舞台；
  - **2026 全英音乐奖（BRITs 2026） / MTV VMA 2026** 封神单场（如 Olivia Dean、Lola Young、Tinashe 或其他年度焦点现场）。

#### ②《2026 欧美乐坛十大神级 MV》
- **✅ 已有候选（需核验 4K 成片与 B 站过审状态）**：
  - Taylor Swift《The Fate of Ophelia》（2026 MTV VMA 年度最佳录影带！`singles/fate_of_ophelia_mv`）
  - Ariana Grande《hate that i made you love me》（2026 VMA 最佳视觉特效，`selection_singles`）
  - Sabrina Carpenter《Manchild》（格莱美最佳 MV 提名，`selection_singles`）
  - Lady Gaga《Abracadabra》（`selection_singles`）
  - Olivia Rodrigo / The Weeknd / RAYE 2026 新 MV（`disc_*`）
- **🔴 必核查并补采的 2026 高口碑 MV 缺口**：
  - Taylor Swift《Opalite》（2026 VMA 最佳导演）；
  - Madonna《Confessions II – The Film》（2026 VMA 横扫 7 奖，可截取最炸段落）；
  - Lady Gaga & Doechii《Runway》（Parris Goebel 执导，2026 视觉高口碑）；
  - Doechii《Anxiety》（格莱美最佳 MV 焦点）；
  - LISA feat. 坂口健太郎《Dream》（2026 VMA 最佳流行）；
  - Bad Bunny（2026 格莱美年度专辑 *DeBÍ TiRAR MáS FOToS* 主打 MV）与 Ella Langley《Choosin' Texas》/ Olivia Dean《Man I Need》官方 MV。

#### ③《2026 欧美乐坛上升期最快的十大歌手（神级现场盘点）》
- **✅ 库里已有大量 2026 新生代王牌素材**：
  - **Olivia Dean**（2026 格莱美最佳新人！库里有 `grammys_2026`《Man I Need》+ `selection_singles` 20+ 首）
  - **Lola Young**（2026 格莱美爆冷击败群星夺最佳流行独唱！库里有 `grammys_2026`《Messy》+ `selection_singles`）
  - **RAYE**（2025/2026 顶流现场大爆发，库里有 `selection_singles` + `disc_Ca2Kut-H900`）
  - **KATSEYE**（`grammys_2026`《Gnarly》）、**Sombr**（`grammys_2026`《12 to 12》）、**Addison Rae**（`grammys_2026`《Fame Is a Gun》）、**Leon Thomas**（`grammys_2026`《Mutt》）、**The Marías**（`grammys_2026`《No One Noticed》）、**Chappell Roan**（持续登顶一线音乐节压轴）
- **🔴 必补的 2026 现象级新人缺口**：
  - **Ella Langley**（Billboard 2026 年度最佳新人，《Choosin' Texas》制霸 Hot 100 30+ 周，必补现场版！）；
  - **Malcolm Todd / Gigi Perez / Sienna Spiro / CORTIS**（补齐 2–3 位最具代表性的 2026 爆火现场，凑足最有说服力的 Top 10）。

---

### 4.4 欧洲足球队歌 & 世界杯经典战歌专题（跨圈爆款）
- **✅ 库里已有**：
  - **俱乐部队歌**：阿森纳《The Angel (North London Forever)》（含 2026 夺冠庆典现场）、拜仁慕尼黑《Forever Number One》、AC 米兰《Sarà perché ti amo》；
  - **欧冠 / 球星 / 世界杯**：2021 欧冠决赛开幕式（Marshmello）、世界杯《Waka Waka》《La La La (Brazil 2014)》《Dreamers》。
- **🔴 必补欧洲豪门队歌缺口（补齐 5–7 首即可成“全欧豪门终极版”，引爆球迷弹幕）**：
  1. **利物浦**：《You'll Never Walk Alone》（安菲尔德全场大合唱现场，足球队歌绝对头牌，必补！）；
  2. **皇家马德里**：《Hala Madrid... y nada más》（伯纳乌夺冠庆典/全场合唱版，必补！）；
  3. **巴塞罗那**：《Cant del Barça》（诺坎普万人合唱版）；
  4. **欧冠官方主题曲**：《UEFA Champions League Anthem》（欧冠决赛现场交响合唱版，必补！）；
  5. **曼联**：《Glory Glory Man United》 / **曼城**：《Blue Moon》（伊蒂哈德球场版）；
  6. **国际米兰**：《Pazza Inter Amala》 / **切尔西**：《Blue Is the Colour》 / **多特蒙德 / 尤文图斯**（按需补强）。
- **建议拆成两期**：
  - 第一期：**《【4K60珍藏】一口气听欧洲豪门最燃的 8 大神级队歌！听完直接梦回欧冠之夜！》**
  - 第二期：**《【4K60珍藏】一口气听历届世界杯最燃的 6 大神级主题曲！重温那些夏天的青春热血！》**（补齐 Ricky Martin《生命之杯》、K'naan《Wavin' Flag》、Pitbull《We Are One》即可，对标截图 34.4 万播放！）

---

### 4.5 健身房 / 有氧无间断专场（真实粉丝刚需）
1. **立刻宠粉交付**：优先推进 `shakira_madrid_2026`【完整全场】，上线后直接私信回复点播粉丝，并在置顶评论标注“应粉丝健身点播制作”；
2. **固定专场第一期**：《健身房/跑步狂飙 40 分钟！欧美高燃炸场现场无间断连播｜4K60 无损中英字幕》
   - **选曲门槛**：全曲高 BPM（115–140）、强律动无慢歌断档（从现有库挑夏奇拉、啪姐、Gaga、姆爷、盆栽、A 妹、蕾哈娜、霉霉快歌 10–12 首，**0 缺口，随时可出**）；
   - **剪辑模式**：`seamless_workout`（去全部讲话与冷场、0 黑屏、1.5 秒音频交叉淡化、`-14 LUFS` 严格响度统一）。

---

## 五、选曲、排序与版权安全规则（通用底线）

1. **已过审安全池优先**：合辑具版权连坐风险，单歌手与 MV 合辑**优先只选已上架 B 站稳定存活的单曲/MV**；
2. **情绪曲线排序法则**：
   - `standard_card`：第 1 首放路人认知度最高的大爆单锁住前 30 秒，中段高低起伏，最后一首放万人大合唱/巅峰名场面收尾；
   - `countdown_rank`（十大盘点）：`TOP 10 → TOP 1` 逐级拉高期待，**开场前 15 秒加一个“高燃 10 秒快剪预告（Teaser）”**展示后面会出现哪些顶流，防止观众看到第 10 名不熟直接划走；
   - `seamless_workout`：按心率曲线编排（前 5 分钟热身律动 115 BPM → 中段 25 分钟冲刺炸场 125–140 BPM → 最后 5 分钟爽感大合唱收尾）。

---

## 六、轻策展包装与视觉规范

### 6.1 三种转场模式（程序化生成，零口播）
- **`standard_card`**：2.5 秒极简定调卡片（序号 + 歌名 / 年份·场次 / 15–25 字策展锐评）+ 画面内前 6 秒轻量角标；
- **`countdown_rank`**：3.0 秒大字倒数排名卡（`TOP 03` + 歌手/歌名 + 年度入选理由）+ 右上角常驻排名角标；
- **`seamless_workout`**：无黑屏转场卡，曲间 1.5 秒平滑交叉淡化，新歌前 6 秒在画面角落轻滑出 `04/12 · Hips Don't Lie · Shakira`。

### 6.2 标题与极简封面规范
- **标题公式**（严守前 28 字 CTR + 情绪短句，歌名下沉到置顶时间轴、简介首段与 Tag）：
  - 单歌手现场：`【4K60珍藏】一口气听{昵称}{X}大神级现场！{情绪短句}｜{英文名} 中英字幕`
  - 单歌手 MV：`【4K60珍藏】一口气看{昵称}{X}大神级MV！{视觉短句}｜{英文名} 中英字幕`
  - 年度盘点：`【2026年度盘点】一口气听 2026 欧美乐坛十大神级现场！{情绪短句}｜4K60无损中英字幕`
  - 历史大事件：`【4K60珍藏】一口气听历届超级碗最封神的 10 大名场面！{情绪短句}｜中英字幕`
  - 欧洲队歌：`【4K60珍藏】一口气听欧洲豪门最燃的 8 大神级队歌！听完梦回欧冠之夜｜中英字幕`
  - 健身无间断：`【健身无间断】跑步狂飙 40 分钟！欧美高燃炸场现场连播（零停顿）｜4K60无损`
- **封面策略**（严禁大字糊脸，统一左上角 `朝阳Adele 4K 60 FPS` 金标）：
  - 单歌手：默认**绝美正脸/半身特写单图**（多造型才用 3–4 格竖切拼图）；
  - 年度盘点 / 超级碗 / 格莱美 / 欧洲队歌：**3–4 格高燃人物/球场竖切拼图**（一眼传达“群星云集 / 多场精选”）。

### 6.3 独立旗舰合集与置顶互动
- 独立建旗舰总合集 **`4K60欧美珍藏·一口气听`**（后期可按体量拆分），绝不散落进单场巡演小合集；
- 沿用 [workflow/full_concert.py](file:///Users/gold/repos/adele/workflow/full_concert.py) 与 [post_bili/rating_danmaku_queue.py](file:///Users/gold/repos/adele/post_bili/rating_danmaku_queue.py)，自动置顶**完整可点击 `MM:SS` 时间轴 + 站队/主队/下期点歌 CTA + 投票弹幕**。

---

## 七、声明式工程复用方案（零重复 ASR / 翻译 / 插帧）

遵循项目约定（`AGENTS.md`）：可复用编排逻辑写入 `workflow/compilation.py`，经 `.venv/bin/python -m workflow.live` 统一调用，投稿包经 [workflow/delivery_bundle.py](file:///Users/gold/repos/adele/workflow/delivery_bundle.py) 输出，缺口原片走项目统一队列下载。

### 7.1 声明式清单结构（`compilation.json`）
```json
{
  "slug": "annual_2026_top10_live",
  "series_kind": "annual_live",
  "transition_mode": "countdown_rank",
  "teaser_enabled": true,
  "title_override": "【2026年度盘点】一口气听2026欧美乐坛十大神级现场！每一场都封神｜4K60无损中英字幕",
  "cover_style": "vertical_split_4",
  "collection_name": "4K60欧美珍藏·一口气听",
  "loudness_target_lufs": -14.0,
  "items": [
    {
      "rank": 10,
      "concert": "grammys_2026",
      "song": "02_manchild",
      "trim_start": 15.0,
      "trim_end": 185.0,
      "label": "第68届格莱美 · Sabrina Carpenter",
      "commentary": "把格莱美舞台直接改造成机场行李区，唱跳演全能名场面"
    }
  ]
}
```

### 7.2 流水线关键校验
1. **缺口检查器（`plan-compilation`）**：读取 `compilation.json`，自动报告每首处于 `ready_4k / need_delivery / missing_source` 哪种状态，生成待补采清单供统一队列接入；
2. **双遍 EBU R128 分段响度对齐**：强制将跨年份/跨场次曲目统一至 `-14 LUFS / -1.0 dBTP`；
3. **统一 4K60 HEVC 编码 + 精确时间轴自动导出**：复用 `workflow/encoding.py` 苹果硬件编码预设，精确累加每首起始时间码写入 `UP主评论`。

---

## 八、未来 3 周黄金窗口执行排期（2026-12-17 起）

按**窗口期紧迫度 × 现有库存完整度**排优先级：

1. **本周最优先（0 缺口立刻开跑 + 抢跨年预热）**：
   - **《夏奇拉 2026 马德里完整全场》**（宠粉响应私信）+ **《健身房狂飙 40 分钟｜欧美高燃无间断现场》**（0 缺口直接拼）；
   - **《一口气听阿黛尔 6 大神级现场》**（0 缺口，首炮验证单歌手模型，对标 47.3 万）。
2. **12 月 22 日 – 1 月 5 日（全力抢 2026 跨年流量窗口）**：
   - 同步通过现有下载队列补齐 2026 年度盘点少量缺口（Coachella 2026 重点场、VMA 2026 几支缺口 MV、Ella Langley 等 2–3 位新人）；
   - 依次连发 **2026 年度盘点三部曲**：`十大现场` → `十大 MV` → `十大上升期最快歌手`。
3. **1 月中旬（大事件跨圈王炸接力）**：
   - 补齐 4 届超级碗缺口（MJ 1993 / Prince 2007 / 盆栽 2021 / Usher 2024）→ 上线 **《历届超级碗最封神 10 大名场面》**；
   - 补齐 5–6 首豪门队歌（利物浦/皇马/巴萨/欧冠主题曲/曼联/曼城）→ 上线 **《欧洲豪门最燃 8 大神级队歌》**；
   - 补齐 6–8 首格莱美历史缺口 → 上线 **《格莱美历史公认 10 大封神现场》**。
