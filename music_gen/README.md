# music_gen 原创歌曲工作台

填词、故事底稿、城市素材和 Suno 试听版本的本地工作台，独立于演唱会成品流程。

```bash
.venv/bin/python -m uvicorn music_gen.server:app --host 127.0.0.1 --port 8765
```

在 http://127.0.0.1:8160/ 顶部点击「歌曲创作」，可直接打开「太原市歌」。独立入口 http://127.0.0.1:8765/ 在只有一首歌时直接进入，多首时列出全部。每首歌的地址是 `/songs/<slug>/`。

标签页嵌入 8765 上的原工作台。歌词修改、故事草稿和素材收藏继续使用 8765 的浏览器 localStorage，与独立入口共用。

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
| `materials-data.json` | 素材簿条目 |
| `data.js`、`rhymes.js`、`versions-data.js`、`rhyme-labels.js` | 填词对照：逐行字数格、原词韵脚、四版歌词、韵尾读音 |
| `story-data.js` | 故事底稿各阶段 |
| `audio/` | 试听音频（m4a/mp3/wav） |

`storage` 一经使用不要改：它是浏览器里已保存草稿的键名前缀。第一首歌 `taiyuan_city_song` 沿用 `taiyuan`。

新版本音频放进 `audio/`，在 `recordings.json` 登记后刷新页面即可试听。

录音和歌词稿用 `version_stamp` 登记版本建立时的北京时间，格式为十位 `yymmddhhmm`。侧栏显示此编号，悬停可查看版本说明。
