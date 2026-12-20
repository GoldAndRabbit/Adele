# music_gen 原创歌曲工作台

填词、故事底稿、城市素材和 Suno 试听版本的本地工作台，独立于演唱会成品流程。

已合并挂载到主审稿服务（http://127.0.0.1:8160/），无需另起独立端口：

- 在 http://127.0.0.1:8160/ 顶部点击「歌曲创作」即可打开，每首歌的同源直达地址为 `/songs/<slug>/`。
- 页面里「人工编辑」保存的歌词稿经 `POST /songs/<slug>/api/lyric-edits` 写入歌曲目录的 `lyric-edits.json`，我在对话里能直接读到；以前存在浏览器 localStorage 的编辑稿，打开页面时会自动迁移过去。提交 Suno 前，后端 `creation.submission_lyrics` 会去掉（ang）（shuō）这类押韵或拼音批注，只保留纯歌词和段落标签；页面上的「预览提交歌词」用的是同一份规则。点「提交 Suno 音乐创作」后，生成的各版录音会进入版本列表，点击「在 Suno 试听」即可比较；提交创作不会触发下载或缓存，不再单独确认。

## 目录

- `music_gen/server.py`：服务。`/songs/<slug>/` 下的文件先在歌曲数据目录找 `.js`/`.json`，找不到再用通用页面。
- `music_gen/web/`：通用页面，不写具体歌曲的文字与数据。
- `posts/music_gen/<slug>/`：每首歌一个目录（外盘，不入 Git）。

## 每首歌的数据

| 文件 | 内容 |
| --- | --- |
| `song.json` | 标题、localStorage 前缀 `storage`、参考原词 `reference_lyrics`、段落名 `sections`、导出名 `export`、页面文字 `texts` |
| `recordings.json` | 试听版本：标题、`audio/` 下的音频、Suno 链接、生成参数、歌词时间轴 |
| `songs.json` | 尚无音频的歌词稿 |
| `lyric-edits.json` | 页面「人工编辑」保存的歌词稿，版本号 `version_stamp` 为北京时间 yymmddhhmmss，按它排序，`parent` 指向上一版 |
| `materials-data.json` | 素材簿条目 |
| `data.js`、`rhymes.js`、`versions-data.js`、`rhyme-labels.js` | 填词对照：逐行字数格、原词韵脚、四版歌词、韵尾读音 |
| `story-data.js` | 故事底稿各阶段 |
| `audio/` | 试听音频（m4a/mp3/wav） |

`storage` 一经使用不要改：它是浏览器里已保存草稿的键名前缀。第一首歌 `taiyuan_city_song` 沿用 `taiyuan`。

新版本音频放进 `audio/`，在 `recordings.json` 登记后刷新页面即可试听。

录音和歌词稿用 `version_stamp` 登记版本建立时的北京时间，格式为十位 `yymmddhhmm`。侧栏显示此编号，悬停可查看版本说明。
