# 工作流审核 UI 三级侧边栏架构重构方案

> 状态：方案待确认（仅设计，未改动线上代码）  
> 适用模块：`server/`（审核接口与索引）、`web/`（工作流前端）  
> 目标：将现有「演唱会 / 歌手单曲」割裂的两级导航 + 四处分散的投稿/封面面板，重构为 **「三级侧边栏（歌手星级 → 场次 / MV&精选 → 单曲）+ 三 Tab 主体工作区（预览精校 / 投稿成品 / 投稿信息含封面）」** 的统一工作台。

---

## 1. 现状痛点与重构目标

### 1.1 现状问题
1. **同一歌手被拆散在两个入口**：现有侧边栏顶部有「演唱会 / 歌手单曲」两栏切换（`[data-library]`），同一歌手的演唱会、`selection_singles` 选品 MV、`singles` 与独立单曲目录（`disc_*`、`weeknd_bbma_2021_*` 等）分散在不同列表，无法按歌手全局管理进度。
2. **缺乏艺人热度分层**：现有列表按年份或字母排序，顶流艺人（Taylor Swift、The Weeknd、Ariana Grande、Lady Gaga 等）与小众/尝鲜艺人混排，高优复核寻找成本高。
3. **单曲工作区 Tab 割裂且排版拥挤**：
   - `selection_preview` 与演唱会单曲两套渲染分支不统一；
   - `postingPane` 被硬塞在「字幕」和「投稿」两个 Tab 的右侧窄列中，既挤占视频与字幕表宽度，又造成信息重复；
   - 「封面」单独占一个 Tab，核对投稿标题/文案/封面时需来回切换。

### 1.2 目标形态（总览）

```mermaid
flowchart LR
  subgraph L1["一级侧边栏：歌手/组合（3★→2★→1★）"]
    A1["★★★ Taylor Swift"]
    A2["★★★ The Weeknd"]
    A3["★★★ Lady Gaga"]
    A4["★★ Chappell Roan"]
    A5["★ 垂类 / 群星合集"]
  end

  subgraph L2["二级侧边栏：场次 / MV&精选"]
    C1["2026-Apple Music Live: MAYHEM Requiem"]
    C2["2025-MAYHEM on the Beach"]
    C3["2025-科切拉音乐节"]
    C4["MV&精选"]
  end

  subgraph L3["三级侧边栏：歌曲列表"]
    S0["★ 合集信息和全部封面信息（固定第1位）"]
    S1["00 全场预览（若有）"]
    S2["01 Disease"]
    S3["02 Abracadabra"]
  end

  subgraph MAIN["主体工作区（单曲 3 Tab / 合集总览）"]
    T1["Tab 1：预览精校"]
    T2["Tab 2：投稿成品"]
    T3["Tab 3：投稿信息（内置封面区）"]
  end

  A3 --> C1
  C1 --> S0
  C1 --> S2
  S2 --> T1
  S2 --> T2
  S2 --> T3
```

---

## 2. 信息架构与三级侧边栏详细设计

### 2.1 第一级：歌手 / 组合列（Artist Column，宽 `176px`）

#### 归并规则（消除重名与拆散）
- **统一主键归并**：所有整场演唱会（`concert`）、独立单曲（`input_kind == "single"`，含 `disc_*`、颁奖礼单曲）、`selection_singles` 与 `singles` 均按**主艺人（Lead Artist）**归并到同一位歌手下。
- **合作署名归一化**：复用 `workflow/bili_title.py::split_artist_names` 与别名表（扩展现有 `GROUP_ARTIST_ALIASES`），将合作单曲默认归入一番主唱，避免产生孤立条目：
  - `The Weeknd & Michael McDonald & Justice` → `The Weeknd`
  - `Phoebe Bridgers with Punch Brothers` → `Phoebe Bridgers`
  - `Mitsuki Takahata feat. Nisshoku Natsuko` → `Mitsuki Takahata`
  - `Giovanni Zarrella & Ricchi e Poveri` → `Ricchi e Poveri`
  - 固定乐队/组合（`BTS`、`BLACKPINK`、`OneRepublic`、`Coldplay`、`Linkin Park`、`HKT48`、`Mumford & Sons` 等）保持独立组合条目，不拆成员。
- **非单艺人拼盘特殊分组**：`Various Artists`（如历届格莱美 `grammys_2013/2014/2023/2024`、历届超级碗中场秀 `super_bowl_halftime`）统一归为独立项 **`群星 / 颁奖礼`**，固定置于列表底部（或 `★` 分组下方），不混入个人艺人星级榜。

#### 世界知名度排序与 3星 / 2星 / 1星 分级
- **数据来源（全离线、零接口开销）**：
  1. 复用现有 [web/selection-social.json](file:///Users/gold/repos/adele/web/selection-social.json)（已收录 29 位核心艺人的 YouTube 订阅数与 Instagram 关注数）；
  2. 新增统一配置文件 **`server/artist_tiers.json`**（由 `server/artist_tiers.py` 读取），补齐库内其余艺人的 YouTube 订阅 / 频道播放量参考 / Instagram 关注数与人工微调星级，保证**新增歌手自动算星、历史歌手随时可手动覆写星级**。
- **综合知名度分与星级阈值**：
  - 综合指标：`fame_score = youtube_subs_M * 1.5 + instagram_followers_M * 0.5 + youtube_total_views_B * 2.0`（或当某平台缺失如 Justin Bieber IG 抓空时自动取高分维度兜底，避免失真）。
  - **分级标准**：
    - **`★★★`（3星 · 全球顶流 / 超级巨星）**：`IG ≥ 50M` 或 `YT 订阅 ≥ 28M` 或 `YT 总播放 ≥ 15B` 或人工标定全球一线顶流  
      *代表艺人*：Taylor Swift、Ariana Grande、Beyoncé、Justin Bieber、Rihanna、Katy Perry、Shakira、Billie Eilish、BLACKPINK、BTS、The Weeknd、Eminem、Drake、Ed Sheeran、Bad Bunny、Dua Lipa、Lady Gaga、Bruno Mars、Adele、Coldplay、Sabrina Carpenter、Olivia Rodrigo、Kendrick Lamar。
    - **`★★`（2星 · 国际知名 / 热门人气）**：`IG 5M–50M` 或 `YT 订阅 3M–28M` 或 `YT 总播放 2B–15B`  
      *代表艺人*：Linkin Park、SZA、OneRepublic、Lorde、Chappell Roan、P!nk、Jason Derulo、Leona Lewis、Dr. Dre、RAYE、Milo J、Gusttavo Lima。
    - **`★`（1星 · 新锐 / 垂类 / 日韩地区 / 原声）**：低于上述阈值或单曲尝鲜/原声作曲家  
      *代表艺人*：HKT48、Olivia Dean、Phoebe Bridgers、Slayyyter、Ashe、Teddy Swims、Ayumu Imazu、SiM、Hoshimachi Suisei、Ricchi e Poveri、Tsukasa Saitoh、Yuka Kitamura 等。
- **星级内排序**：同星级内部默认按 `fame_score` 降序排列（也可一键切换「按最近更新」或按星级筛选 `全部 / ★★★ / ★★ / ★`）。
- **一级列表项信息密度（极简清爽）**：
  - 仅显示：星级图标（金色 `★★★` / 银蓝 `★★` / 灰 `★`）+ 歌手名（英文名，悬停提示中文昵称如 `盆栽`、`霉霉`、`嘎嘎`）；
  - **彻底移除** `预览/封面/成片` 进度列与 `待精校 X` 统计数字，保留极简清爽的视觉密度。
- **顶部全局搜索框**：位于一级栏顶部，输入关键词同时匹配**歌手名（含中文昵称）、演唱会名、歌曲名**，一键直达目标单曲。

---

### 2.2 第二级：场次 / 合集列（Collection Column，宽 `216px`）

选中第一位歌手后，第二级列展示该歌手名下的全部集合：

1. **整场演唱会项**：
   - 命名格式严格统一为 **`{yyyy}-{演唱会名称}`**（去掉冗余歌手名前缀与重复年份，例如选中 `Lady Gaga` 后显示）：
     - `2026-Apple Music Live: MAYHEM Requiem`
     - `2025-MAYHEM on the Beach`
     - `2025-科切拉音乐节`
     - `2022-Chromatica Ball 洛杉矶`
     - `2011-Monster Ball 麦迪逊广场花园`
   - 若某场次缺少 `date`，回退从 `slug` / `title` 提取 4 位年份，仍缺失则仅显示 `{演唱会名称}`。
   - 排序：整场演唱会默认按 **`yyyy` 降序**（最新场次在最前）。
2. **非整场演唱会项（统一聚合）**：
   - 该歌手名下所有 **MV、单曲现场、颁奖礼单曲切片、`selection_singles` 选品曲、`singles` 曲目、独立 `disc_*` 单曲**，全部收口为唯一一个固定项：**`MV&精选`**。
   - 若该歌手仅有单曲/MV、无整场演唱会，则第二级只展示 `MV&精选` 一项并自动选中。
   - **位置约定**：整场演唱会（`{yyyy}-{演唱会名称}`，新→旧）排在上方，`MV&精选` 固定排在最后（或固定排在第 1 位——见第 6 节待确认项，默认建议放**整场演唱会之后、固定底部高亮分隔**，有全场先看全场，无全场直进 `MV&精选`）。
3. **二级列表项信息（极简清爽）**：
   - 仅显示标题（`{yyyy}-{演唱会名称}` 或 `MV&精选`）+ 可选曲目数小角标（如 `14`）；
   - **彻底移除**旧版右侧的 `预览 / 封面 / 成片` 三列数字进度（`26/26`、`待精校 X`）与 `fps` 杂项，大幅收窄列宽并避免截断歌单名。

---

### 2.3 第三级：歌曲单曲列（Track Column，宽 `248px`）

选中第二级任一场次或 `MV&精选` 后，第三级列展示曲目列表：

1. **固定第 1 项：`合集信息和全部封面信息`**
   - 无论选中整场演唱会还是 `MV&精选`，顶部第 1 项**永远固定**为 **`合集信息和全部封面信息`**（路由 `#/<collection_slug>/~album-covers`），点击后右侧主体工作区直接呈现合集元数据编辑 + 全曲封面墙 +（若有封面池时内嵌）「打开整场封面池」入口按钮，不再占用列表独立行。
2. **第 2 项（如有完整全场版）**：`【全场】完整演唱会预览`（`00_full_concert`），保持「全场预览在歌曲首位」的既定约定。
3. **排序控件（仅在 `MV&精选` 时展示）**：保留现有的 `默认顺序 / 歌曲发布时间 ↓ / 进入列表时间 ↓` 排序下拉框与批次分隔条（如 `新品批次` / `首批选品` / `历史曲目`）。
4. **单曲行内容（极简清爽）**：
   - 仅保留：**序号 + 完整歌名 + 切片时长**（以及高危/中风险合规时才显示的极简状态标识，常规安全曲目无多余图标）；
   - **彻底移除**每行右侧的 **`封 / 字 / 详 / 成` 四枚状态徽章**，彻底解决歌名被挤压截断成 `...` 的问题。

---

## 3. 主体工作区重构设计（统一 3 Tab，移除独立封面 Tab）

当第三级选中任一单曲（含 `00_full_concert` 与 `MV&精选` 单曲）时，顶部统一呈现 **3 个 Tab**，彻底合并此前 `selection_preview` 与演唱会单曲两套分叉代码：

| Tab 顺序 | Tab 名称 | 核心内容 | 相对旧版改动 |
|---|---|---|---|
| **Tab 1** | **预览精校** | 横屏预览播放器（含外挂 ASS 诗意字幕叠加）+ 可选竖屏预览开关 + 逐句时间轴/Genius/ASR/校准/诗意/直译对照表（`expTable`，支持点击跳转与自动高亮）+ 顶部合规横幅 | **移除原右侧挤压排版的 `postingPane`**，让预览视频与逐句字幕表独享宽屏空间 |
| **Tab 2** | **投稿成品** | 最终压制的 B站 4K60 横屏成品播放器 +（如有）抖音竖屏成品播放器 + **已上线 B站线上嵌入对照区（`biliEmbedPane`）** + 成品同步字幕表 + 成片文件规格/路径/压制耗时时间线 | 保留现有成品审核核心框架，视觉与 Tab 1 对齐 |
| **Tab 3** | **投稿信息** | **上半区/左区（投稿文案与回执）**：B站 / 抖音平台切换、标题（带字数计数与一键复制）、简介、标签、合集名、UP主置顶评论、互动弹幕、发布状态与 BV 回执；<br>**下半区/右区（内置封面区）**：直接内嵌原封面模块——**当前选用 B站 16:9 & 4:3 成品封面大图预览（可点击放大/下载）+ 封面第二行文案 + AI 母图/选帧候选表（`coverDesignPane`）+ 整场封面池跳转入口** | **删除原独立「封面」Tab**；将封面与投稿标题/文案合二为一，审核投稿信息时一眼对照标题与封面是否一致（符合“单首封面和标题一起改”的工作习惯） |

### 3.1 `投稿信息` Tab 内封面与文案的布局结构
- **宽屏（工作区 `≥ 1080px`）**：左右双栏布局
  - 左栏（`~56%`）：B站 / 抖音投稿字段卡片（标题、简介、标签、合规提示、互动弹幕、发布回执、一键复制）。
  - 右栏（`~44%`）：封面审核卡片
    1. **成品封面速览**：B站 16:9（空间）+ 4:3（首页推荐）并排大图预览 + 点击放大 + 文件路径复制；
    2. **折叠/切换详情**：`AI 选帧母图与候选对比`（复用 `coverDesignPane` 懒加载，仅打开 Tab 3 时拉取，不拖慢 Tab 1 字幕加载）+「打开整场封面池」快捷按钮。
- **窄屏（工作区 `< 1080px`）**：自动切换上下堆叠（先成品封面速览 + 标题，再详细文案与母图候选）。

---

## 4. 屏幕宽度预算与自适应收折策略

三级侧边栏在 14 寸 MacBook（`1440px`）到 4K 外接屏（`1920px+`）上都必须好用，避免挤压右侧视频与逐句字幕表：

| 视口宽度 | 侧边栏布局 | 侧边栏总宽 | 主体工作区可用宽 |
|---|---|---:|---:|
| `≥ 1560px`（大屏 / 16" Mac） | 三级全展开：`156px`（歌手）+ `188px`（场次）+ `204px`（单曲） | **`548px`** | `≥ 1012px` |
| `1200px – 1559px`（14" Mac） | 紧凑三列：`144px` + `176px` + `192px`；**顶部提供「收起前两级」一键切换按钮** | `512px`（收起前两级后仅 `192px`） | `688px–1047px`（收起后 `≥ 1008px`） |
| `< 1200px`（窄窗/分屏） | 默认自动收起一/二级为**顶部面包屑下拉条**（`★★★ The Weeknd ▾ › 2024-圣保罗演唱会 ▾`），左侧只保留第三级单曲列（可完全折叠为 `☰`） | `204px` / `0px` | `≥ 900px` |

> **附带性能收益**：移除侧边栏的 `预览 / 封面 / 成片` 进度列与 `封 / 字 / 详 / 成` 四徽章后，`/api/library/tree` 不再需要在每次加载时全盘遍历外接 5T 硬盘上千首歌的成品与封面文件，**首屏加载速度预计从数秒/后台慢扫直接降到 `< 100ms` 秒开**。

- **交互记忆**：用户手动收起/展开前两级的状态记入 `localStorage`；在「预览精校」看大字幕表时，按快捷键 `[` 可一键收折侧边栏专注校对，再按 `[` 恢复。

---

## 5. 后端接口与前端代码模块化改造方案

### 5.1 后端改动（`server/`，保持旧 API 100% 兼容）
1. **新增 `server/artist_tiers.py` + `server/artist_tiers.json`**：
   - 统一负责艺人名称规范化（合作曲归入一番主唱）、读取 `web/selection-social.json` + 扩展元数据表、计算 `fame_score` 与 `star (3 | 2 | 1)`、以及中文昵称/正式名展示字段。
   - **数据维护脚本/自补能力**：遇到库里新出现的歌手若不在表内，默认归为 `1★` 并按字母排在 1星末尾，同时支持在 `server/artist_tiers.json` 手动配置星级覆写。
2. **新增 `GET /api/library/tree`（位于 `server/app.py`）**：
   - 复用现有 `review_snapshot` 后台增量刷新 + `/api/library-events` SSE 推送机制（首屏毫秒级返回缓存，外盘忙时不阻塞页面）。
   - 返回三级树结构：`artists[]` → `collections[]`（含 `{yyyy}-{演唱会名}` 与 `MV&精选`）→ `tracks[]`（纯轻量导航元数据：歌名、序号、时长、发布/入库时间、合规风险等级，**不再扫描外盘 `预览/封面/成片` 与 `封/字/详/成` 状态**）。
   - 同步保留原 `GET /api/concerts`、`GET /api/concerts/{slug}`、`GET /api/concerts/{slug}/songs/{name}`、`GET /api/concerts/{slug}/album_covers`，确保 `selection-flow.js`、`discovery-flow.js`、`billboard-flow.js`、`cover-ab.js` 零回归。
3. **`concert_display_title` 精简支持**：
   - 新增 `concert_tier2_title(info, slug)`：严格输出 `{yyyy}-{演唱会名称}`（去除重复歌手名与重复年份，例如 `2026-Apple Music Live: MAYHEM Requiem`、`2024-圣保罗演唱会`、`2023-时代巡演洛杉矶`），`MV&精选` 统一输出 `"MV&精选"`。
4. **单曲集合归并一致性**：
   - 确认 `artist_<hex>` 路由同时涵盖该艺人的 `singles`、`selection_singles` 以及所有 `standalone_single`（`disc_*`、单曲场次），并确保 `album_covers` 接口在 `MV&精选` 下同样正常返回该艺人合集信息与全部封面墙。

### 5.2 前端改动（`web/`，拆分模块化、清理旧架构）
现有 `web/app.js` 已达 2,188 行，趁本次大重构拆清职责（继续保持纯原生 ES/JS、无构建工具、秒级刷新）：
1. **`web/index.html`**：
   - 将原两栏 `.sidebar` 改为三列容器：`.tier-artists`（一级）、`.tier-collections`（二级）、`.tier-songs`（三级）+ 窄屏/聚焦面包屑栏 `.tier-breadcrumb`。
   - 移除旧 `.library-tabs`（`演唱会` / `歌手单曲` 切换按钮）。
2. **`web/nav-tree.js`（新增模块）**：
   - 专责渲染一级歌手星级列表、星级筛选与全局搜索、二级 `{yyyy}-{演唱会}` / `MV&精选` 列表、三级曲目列表（固定第 1 项 `合集信息和全部封面信息`）、侧边栏收折与面包屑同步。
   - 路由完全兼容现有 hash：`#/<collection_slug>/~album-covers`、`#/<collection_slug>/<song_name>[@秒]`（自动反查并高亮对应的一级歌手与二级场次，旧书签/外链无缝打开）。
3. **`web/app.js`（瘦身并统一主体工作区）**：
   - 删除原 `renderNavigation` / `isSinglesRoute` / `[data-library]` 等两级旧导航代码；
   - 合并 `viewSong` 的 `selection_preview` 与普通场次双分支，统一为 **`["预览精校", "投稿成品", "投稿信息"]`** 三个 Tab；
   - Tab 3（`投稿信息`）内直接整合 `postingPane(song)` 与 `coverDesignPane(c, s)`，彻底删除独立「封面」Tab。
4. **`web/style.css`**：
   - 新增三级侧边栏 Flex/Grid 样式、星级徽章配色（3★ 金、2★ 冰蓝、1★ 中性灰）、`投稿信息` 双栏文案+封面布局、以及 `1680px / 1280px` 两档响应式收折样式。

---

## 6. 实施分期与验证计划

为避免影响当前后台正在运行的制作/投稿流水线（`continuous_pipeline` / `sync_collab_nicknames` 与审核服务 `:8160` 互相独立），按 4 步并行推进：

1. **阶段 1 · 后端树接口与星级索引**：新增 `server/artist_tiers.py` + `server/artist_tiers.json`，实现 `GET /api/library/tree` 与单元测试（覆盖：星级排序、合作艺人归并、`{yyyy}-{演唱会名}` 格式、`MV&精选` 合并、老路由兼容）。
2. **阶段 2 · 前端三级侧边栏**：更新 `web/index.html`、`web/nav-tree.js`、`web/style.css`，实现三列联动、星级筛选、全局搜歌、固定首位「合集信息和全部封面信息」与窄屏收折。
3. **阶段 3 · 主体工作区 3 Tab 统一**：重构 `web/app.js` 的 `viewSong`，合并单曲与选品分支为 `预览精校 / 投稿成品 / 投稿信息（含封面）`，删除旧独立封面 Tab 与两级旧导航残余代码。
4. **阶段 4 · 联调与回归验证**：平滑重启 `:8160` 审核服务，用浏览器实测验证：
   - 顶流歌手（Taylor Swift / The Weeknd / Lady Gaga / Ariana Grande / Sabrina Carpenter）在 3★ 区排序准确；
   - 同一歌手下同时展示 `{yyyy}-{演唱会名}` 与 `MV&精选`；
   - 第三级第 1 项为「合集信息和全部封面信息」，点击正常显示合集编辑与封面墙；
   - 单曲页仅有 `预览精校`、`投稿成品`、`投稿信息` 三个 Tab，封面预览/选帧完整呈现在 `投稿信息` 内；
   - 顶部其余流程 Tab（选品流 / 新品发现流 / 公告牌追踪 / 封面选帧优化 / 歌曲创作）零回归。

---

## 7. 开工前需你确认的 3 个小决策

1. **二级列表中 `MV&精选` 的默认位置**：放**整场演唱会列表的最后**（默认推荐：有整场先看最新演唱会，底部固定一项 `MV&精选`），还是固定置顶在第 1 位？
2. **「群星 / 颁奖礼」（格莱美、历届超级碗中场秀）的归属**：作为独立条目放在一级侧边栏最底部（推荐），还是把单场格莱美/超级碗拆到各自表演歌手名下？
3. **3★ / 2★ / 1★ 初始名单**：是否先按上述 `selection-social.json` + 全球订阅/IG 自动分级落地，之后你在 `server/artist_tiers.json`（或后续加 UI 星标微调）里随时调整个别歌手星级？
