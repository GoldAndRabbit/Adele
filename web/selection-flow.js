/* 选品流：按 YouTube Popular 原始顺序展示频道视频快照。 */
(() => {
  "use strict";
  const root = document.querySelector("#selection-flow");
  const node = (tag, className, text) => {
    const element = document.createElement(tag);
    if (className) element.className = className;
    if (text != null) element.textContent = text;
    return element;
  };
  const link = (text, url) => {
    const element = node("a", "", text);
    element.href = url;
    element.target = "_blank";
    element.rel = "noopener noreferrer";
    return element;
  };
  const previewDialog = node("dialog", "selection-preview-dialog");
  previewDialog.setAttribute("aria-label", "本地视频预览");
  const previewTitle = node("h2", "", "本地视频预览");
  const closePreview = node("button", "btn mini", "关闭");
  closePreview.type = "button";
  closePreview.setAttribute("aria-label", "关闭本地预览");
  const previewHeader = node("div", "selection-preview-heading");
  previewHeader.append(previewTitle, closePreview);
  const previewStatus = node("p", "hint");
  previewStatus.setAttribute("role", "status");
  const previewVideo = node("video", "selection-preview-player");
  previewVideo.controls = true;
  previewVideo.playsInline = true;
  previewVideo.preload = "none";
  previewVideo.hidden = true;
  const previewSurface = node("div", "selection-caption-surface");
  previewSurface.append(previewVideo);
  let disposePreviewCaptions;
  const retryPreview = node("button", "btn", "重试");
  retryPreview.type = "button";
  retryPreview.hidden = true;
  previewDialog.append(previewHeader, previewStatus, previewSurface, retryPreview);
  document.body.append(previewDialog);
  let previewSession = 0, previewTimer, previewRequest, previewId, previewCompatible = false, retryCompatible = false;
  function stopPreview() {
    previewSession++;
    clearTimeout(previewTimer);
    previewRequest?.abort();
    disposePreviewCaptions?.();
    disposePreviewCaptions = null;
    previewVideo.pause();
    previewVideo.removeAttribute("src");
    previewVideo.load();
    previewVideo.hidden = true;
  }
  async function preparePreview(id, session, start = true) {
    retryPreview.hidden = true;
    previewRequest = new AbortController();
    try {
      const response = await fetch(`/api/selection-downloads/${encodeURIComponent(id)}/preview${previewCompatible ? "?compatible=true" : ""}`, {
        method:start ? "POST" : "GET", signal:previewRequest.signal
      });
      const data = await response.json();
      if (session !== previewSession || !previewDialog.open) return;
      if (!response.ok) throw new Error(data.detail || "预览暂不可用");
      previewTitle.textContent = [data.artist, data.title].filter(Boolean).join(" · ") || "本地视频预览";
      if (data.status === "ready") {
        previewStatus.textContent = data.mode === "refined" ? "精校字幕预览" : "";
        previewVideo.hidden = false;
        previewVideo.src = data.media_url;
        disposePreviewCaptions?.();
        disposePreviewCaptions = selectionCaptions(previewSurface, previewVideo, data,
          message => { previewStatus.textContent = message; });
        previewVideo.play().catch(error => {
          if (session === previewSession && error.name !== "AbortError") previewStatus.textContent = "点击视频播放按钮开始预览。";
        });
      } else if (data.status === "building") {
        previewStatus.textContent = "正在准备兼容播放版本…";
        previewTimer = setTimeout(() => preparePreview(id, session, false), 2000);
      } else throw new Error("预览准备失败，请重试。");
    } catch (error) {
      if (session !== previewSession || error.name === "AbortError") return;
      previewStatus.textContent = error.message;
      retryPreview.hidden = false;
    }
  }
  function openPreview(id, compatible = false) {
    pauseInlinePreviews();
    stopPreview();
    previewCompatible = retryCompatible = compatible;
    retryPreview.textContent = "重试";
    previewId = id;
    previewTitle.textContent = "本地视频预览";
    previewStatus.textContent = "正在加载本地视频…";
    previewDialog.showModal();
    preparePreview(id, previewSession);
  }
  window.addEventListener("selection-preview:open", event => openPreview(event.detail));
  closePreview.addEventListener("click", () => previewDialog.close());
  previewDialog.addEventListener("close", stopPreview);
  previewDialog.addEventListener("click", event => { if (event.target === previewDialog) previewDialog.close(); });
  previewVideo.addEventListener("error", () => {
    if (!previewDialog.open || !previewVideo.hasAttribute("src")) return;
    retryCompatible = true;
    previewStatus.textContent = previewCompatible ? "视频加载失败，请重试。" : "浏览器无法直接播放这份原片，可使用兼容播放。";
    retryPreview.textContent = previewCompatible ? "重试" : "兼容播放";
    retryPreview.hidden = false;
  });
  retryPreview.addEventListener("click", () => openPreview(previewId, retryCompatible));
  function pauseInlinePreviews(except, unload = false) {
    for (const video of root.querySelectorAll(".selection-inline-video")) {
      if (video === except) continue;
      video.pause();
      if (unload) { video.disposeSelectionCaptions?.(); video.removeAttribute("src"); video.load(); }
    }
  }
  function inlinePreview(id, title, playback) {
    const box = node("div", "selection-inline-preview");
    const video = node("video", "selection-inline-video");
    video.controls = true;
    video.playsInline = true;
    video.preload = "none";
    video.poster = `https://i.ytimg.com/vi/${encodeURIComponent(id)}/hqdefault.jpg`;
    video.setAttribute("aria-label", "本地视频预览 " + title);
    const surface = node("div", "selection-inline-surface");
    let pendingPlayback, playbackKey, sourceStart = 0;
    video.updateSelectionPlayback = data => {
      // The download inventory arrives before the slower subtitle inventory.
      // A click resolves the preferred source if that inventory is still pending.
      if (!data?.media_url) return;
      const next = data;
      const key = JSON.stringify(next);
      if (key === playbackKey) return;
      // Let an active preview finish; status refreshes must never reset playback.
      if (!video.paused) { pendingPlayback = next; return; }
      pendingPlayback = null;
      const position = video.currentTime + sourceStart - (next.source_start || 0);
      playbackKey = key;
      sourceStart = next.source_start || 0;
      video.disposeSelectionCaptions?.();
      video.src = next.media_url;
      if (position > 0) video.addEventListener("loadedmetadata", () => {
        if (position < video.duration) video.currentTime = position;
      }, {once:true});
      video.disposeSelectionCaptions = selectionCaptions(surface, video, next,
        message => { error.textContent = message; });
    };
    const play = node("button", "selection-inline-play", "▶");
    play.type = "button";
    play.setAttribute("aria-label", "播放本地视频 " + title);
    play.addEventListener("click", async () => {
      play.disabled = true;
      try {
        if (!video.hasAttribute("src")) {
          const response = await fetch(`/api/selection-downloads/${encodeURIComponent(id)}/preview`);
          const data = await response.json();
          if (!response.ok) throw new Error(data.detail || "预览暂不可用");
          if (!box.isConnected) return;
          video.updateSelectionPlayback(data);
        }
        await video.play();
      } catch (failure) {
        if (!video.error && failure.name !== "AbortError") error.textContent = failure.message || "请点击播放器控件重试。";
      } finally { play.disabled = false; }
    });
    video.addEventListener("pause", () => {
      play.hidden = false;
      if (pendingPlayback) video.updateSelectionPlayback(pendingPlayback);
    });
    video.addEventListener("ended", () => { play.hidden = false; });
    video.addEventListener("play", () => {
      play.hidden = true;
      pauseInlinePreviews(video);
      if (previewDialog.open) previewDialog.close();
    });
    const actions = node("div", "selection-inline-actions");
    const enlarge = node("button", "btn mini", "放大预览");
    enlarge.type = "button";
    enlarge.addEventListener("click", () => openPreview(id));
    const compatible = node("button", "btn mini", "兼容播放");
    compatible.type = "button";
    compatible.hidden = true;
    compatible.addEventListener("click", () => openPreview(id, true));
    const error = node("span", "hint");
    error.setAttribute("role", "status");
    video.addEventListener("error", () => {
      if (!video.hasAttribute("src")) return;
      error.textContent = "原片暂无法播放";
      compatible.hidden = false;
    });
    actions.append(enlarge, compatible, error);
    surface.append(video, play);
    box.append(surface, actions);
    video.updateSelectionPlayback(playback);
    return box;
  }
  new MutationObserver(() => {
    if (!root.hidden) return;
    pauseInlinePreviews();
    if (previewDialog.open) previewDialog.close();
  }).observe(root, {attributes:true, attributeFilter:["hidden"]});
  window.addEventListener("pagehide", () => { stopPreview(); pauseInlinePreviews(null, true); });
  document.addEventListener("visibilitychange", () => { if (document.hidden) pauseInlinePreviews(); });
  async function load() {
    root.replaceChildren(node("div", "empty", "正在加载选品资料…"));
    try {
      const [response, socialData] = await Promise.all([
        fetch("selection-library.json"),
        fetch("selection-social.json", {cache:"no-cache"}).then(r => r.ok ? r.json() : null).catch(() => null)
      ]);
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const data = await response.json();
      const social = socialData?.artists || {};
      const countLabel = row => row?.count != null
        ? (row.approximate ? "约 " : "") + new Intl.NumberFormat("zh-CN", {notation:"compact", maximumFractionDigits:2}).format(row.count)
        : "暂无数据";
      const countHint = (row, label) => row?.count != null
        ? `${label}：${row.count.toLocaleString("zh-CN")} · 采集于 ${row.checked_at?.slice(0,10) || "未知"} · ${row.source_url}`
        : `${label}：暂未获取到公开数据`;
      const statusCacheKey = "adele.selection-status.v1";
      let downloads = {}, publishedDates = {}, hasStatus = false, hasRefinedStatus = false, refreshing = false;
      try {
        const cached = JSON.parse(localStorage.getItem(statusCacheKey));
        if (cached?.videos && typeof cached.videos === "object" && Number.isFinite(cached.saved_at)) {
          downloads = cached.videos;
          hasStatus = true;
          hasRefinedStatus = true;
        }
      } catch { /* 浏览器缓存不可用时正常读取接口。 */ }
      async function refreshDownloads() {
        if (refreshing) return;
        refreshing = true;
        try {
          const quick = await fetch("/api/selection-downloads?details=false");
          if (quick.ok) {
            const inventory = (await quick.json()).videos;
            const merged = {};
            for (const [id, row] of Object.entries(inventory)) {
              const previous = downloads[id];
              merged[id] = row.status === "completed" && previous?.status === "completed"
                ? {...row, workflow_single:previous.workflow_single, in_workflow_single:previous.in_workflow_single,
                   refined_subtitles:previous.refined_subtitles, playback:previous.playback}
                : row;
            }
            downloads = merged;
            hasStatus = true;
            renderArtistProgress(true);
            for (const cell of main.querySelectorAll("[data-download-id]")) renderDownload(cell);
          }
          const response = await fetch("/api/selection-downloads");
          if (!response.ok) throw new Error();
          downloads = (await response.json()).videos;
          hasStatus = true;
          hasRefinedStatus = true;
          try { localStorage.setItem(statusCacheKey, JSON.stringify({saved_at:Date.now(), videos:downloads})); } catch { /* 不影响显示。 */ }
          renderArtistProgress(true);
          for (const cell of main.querySelectorAll("[data-download-id]")) renderDownload(cell);
        } catch {
          renderArtistProgress(hasStatus);
          for (const cell of main.querySelectorAll("[data-download-id]")) {
            if (!hasStatus && !cell.querySelector("video")) cell.textContent = "—";
            const status = cell.closest(".selection-video-card")?.querySelector(".selection-download-status");
            if (status && !hasStatus) { status.textContent = "状态暂不可用"; status.className = "selection-download-status"; }
          }
        } finally { refreshing = false; }
      }
      async function refreshDates() {
        try {
          const response = await fetch("selection-dates.json", {cache:"no-cache"});
          if (!response.ok) return;
          publishedDates = (await response.json()).videos || {};
          for (const cell of main.querySelectorAll("[data-download-id]")) {
            cell.closest(".selection-video-card").querySelector(".selection-published-date").textContent = publishedDates[cell.dataset.downloadId]?.date || "—";
          }
        } catch { /* 发布时间不阻塞下载及字幕状态。 */ }
      }
      function renderDownload(cell) {
        const row = downloads[cell.dataset.downloadId];
        const card = cell.closest(".selection-video-card");
        if (card) {
          card.querySelector(".selection-published-date").textContent = publishedDates[cell.dataset.downloadId]?.date || "—";
          const status = card.querySelector(".selection-download-status");
          const labels = {completed:"已下载", downloading:"下载中", failed:"下载失败"};
          status.textContent = labels[row?.status] || (hasStatus ? "待下载" : "读取中…");
          status.className = "selection-download-status " + (labels[row?.status] ? "download-" + row.status : "download-pending");
          card.querySelector(".selection-fps").textContent = row?.fps > 0 ? row.fps + " fps" : "—";
          card.querySelector(".selection-resolution").textContent = row?.resolution || "—";
          const workflow = card.querySelector(".selection-workflow-status");
          const subtitles = card.querySelector(".selection-subtitle-status");
          const refined = row?.refined_subtitles?.status === "completed";
          const known = row?.refined_subtitles?.status && row.refined_subtitles.status !== "unknown";
          subtitles.textContent = refined ? "已完成" : known ? "未开始" : "—";
          subtitles.className = "selection-subtitle-status subtitle-" + (refined ? "completed" : known ? "not_started" : "unknown");
          workflow.replaceChildren();
          workflow.className = "selection-workflow-status";
          if (row?.status !== "completed") workflow.textContent = "—";
          else if (row.in_workflow_single === true) {
            const match = row.workflow_single;
            workflow.classList.add("in-workflow");
            if (match?.href) {
              const target = node("a", "", "已有 ↗");
              target.href = match.href;
              target.title = match.title;
              target.addEventListener("click", () => document.querySelector("#workflow-tab").click());
              workflow.append(target);
            } else workflow.textContent = match?.hidden ? "已有（已隐藏）" : "已有";
          } else workflow.textContent = row.in_workflow_single === false ? "未加入" : "待核对";
        }
        if (row?.status === "completed") {
          // A status refresh must not replace a playing video or reset its position.
          if (!cell.querySelector(".selection-inline-video")) {
            cell.replaceChildren(inlinePreview(cell.dataset.downloadId, card?.querySelector(".selection-song")?.textContent || "", row.playback));
            card.querySelector(".selection-card-actions").append(cell.querySelector(".selection-inline-actions"));
          } else cell.querySelector("video").updateSelectionPlayback?.(row.playback);
        }
        else {
          const video = cell.querySelector("video");
          if (video) { video.pause(); video.disposeSelectionCaptions?.(); video.removeAttribute("src"); video.load(); }
          card?.querySelector(".selection-card-actions")?.replaceChildren();
          cell.textContent = "—";
        }
      }
      const sidebar = node("aside", "selection-sidebar");
      sidebar.setAttribute("aria-label", "选品歌手");
      const nav = node("nav", "selection-artists");
      nav.setAttribute("aria-label", "选择歌手");
      const columns = node("div", "selection-progress-heading");
      columns.append(...["歌手", "下载", "精校字幕"].map(label => node("span", "", label)));
      nav.append(columns);
      sidebar.append(nav);
      const main = node("div", "selection-main");
      const buttons = [];
      function renderArtistProgress(available) {
        for (const {artist, downloaded, refined} of buttons) {
          const ids = [...new Set(artist.videos.map(video => video.video_id))];
          const counts = [ids.filter(id => downloads[id]?.status === "completed").length,
            ids.filter(id => downloads[id]?.refined_subtitles?.status === "completed").length];
          [downloaded, refined].forEach((cell, index) => {
            const count = counts[index], total = ids.length;
            const known = available && (index === 0 || hasRefinedStatus);
            const state = !known ? "unknown" : count === 0 ? "empty" : count === total ? "complete" : "partial";
            cell.className = "selection-artist-count group-value progress-" + state;
            cell.textContent = `${known ? count : "—"}/${total}`;
            cell.title = `${cell.dataset.label}：${known ? `${count}/${total} 首` : "状态暂不可用"}`;
            cell.setAttribute("aria-label", cell.title);
          });
        }
      }
      function select(artist) {
        pauseInlinePreviews(null, true);
        if (previewDialog.open) previewDialog.close();
        for (const {button, id} of buttons) {
          if (id === artist.id) button.setAttribute("aria-current", "true");
          else button.removeAttribute("aria-current");
        }
        const header = node("div", "selection-heading");
        const title = node("div");
        title.append(node("h1", "", artist.name), node("p", "hint", `Popular 前 ${artist.popular_limit} 条 筛选 · 保留 ${artist.videos.length} 首歌曲 · 更新于 ${data.fetched_date}`));
        const socialSources = node("div", "selection-social-sources");
        for (const [platform, label] of [["youtube", "YouTube 订阅"], ["instagram", "Instagram 粉丝"]]) {
          const row = social[artist.id]?.[platform];
          if (row?.source_url) {
            const source = link(label + " " + countLabel(row), row.source_url);
            source.title = countHint(row, label);
            socialSources.append(source);
          }
        }
        const checked = Object.values(social[artist.id] || {}).map(row => row.checked_at).filter(Boolean).sort().pop();
        if (checked) socialSources.append(node("span", "hint", "采集于 " + new Date(checked).toLocaleDateString("zh-CN")));
        title.append(socialSources);
        header.append(title, link("YouTube 频道 ↗", artist.channel_url));
        const grid = node("div", "selection-video-grid");
        grid.setAttribute("aria-label", artist.name + " Popular 歌曲视频");
        for (const video of artist.videos) {
          const card = node("article", "selection-video-card");
          const heading = node("div", "selection-card-heading");
          heading.append(node("span", "selection-rank", String(video.rank).padStart(2, "0")),
            node("h2", "selection-song", video.title));
          const preview = node("div", "selection-preview-cell");
          preview.dataset.downloadId = video.video_id;
          const details = node("div", "selection-card-details");
          const field = (label, value) => {
            const line = node("div", "selection-card-field");
            line.append(node("span", "selection-field-label", label), value);
            return line;
          };
          const specs = node("div", "selection-card-specs");
          specs.append(field("时长", node("span", "selection-duration", video.duration)),
            field("分辨率", node("span", "selection-resolution", "—")),
            field("帧率", node("span", "selection-fps", "—")));
          const source = link("youtube link", video.url);
          source.className = "selection-source-link";
          source.title = video.url;
          details.append(heading, field("下载状态", node("span", "selection-download-status", "待下载")),
            field("工作流单曲", node("span", "selection-workflow-status", "—")),
            field("精校字幕", node("span", "selection-subtitle-status", "未开始")),
            field("YouTube ID", node("code", "selection-youtube-id", video.video_id)), specs,
            field("播放量", node("span", "selection-views", formatYoutubeViews(video.views))),
            field("YouTube 发布时间", node("span", "selection-published-date", publishedDates[video.video_id]?.date || "—")),
            field("是否为歌曲", node("span", "selection-is-song", "是")), source,
            node("div", "selection-card-actions"));
          const body = node("div", "selection-card-body");
          body.append(preview, details);
          card.append(body);
          renderDownload(preview);
          grid.append(card);
        }
        const note = node("p", "hint selection-note", "保留 YouTube Popular 原始排名；仅保留至少 2 分钟的歌曲视频，Lyric Video、纯 Audio、采访、幕后花絮等不列入。播放量按频道显示值记录。");
        if (artist.excluded_videos.length) note.textContent += ` 本频道已排除 ${artist.excluded_videos.length} 条不符合条件的视频。`;
        main.replaceChildren(header, grid, note);
      }
      for (const artist of data.artists) {
        const button = node("button", "selection-artist");
        button.type = "button";
        const name = node("div", "selection-artist-name");
        name.append(node("span", "", artist.name));
        const stats = node("div", "selection-artist-social");
        for (const [platform, short, label] of [["youtube", "YT", "YouTube 订阅数"], ["instagram", "INS", "Instagram 粉丝数"]]) {
          const row = social[artist.id]?.[platform];
          const metric = node("span", "", short + " " + countLabel(row));
          metric.title = countHint(row, label);
          stats.append(metric);
        }
        const summary = node("div", "selection-artist-summary");
        summary.append(name, stats);
        const downloaded = node("span", "selection-artist-count group-value progress-unknown", `—/${artist.videos.length}`);
        const refined = node("span", "selection-artist-count group-value progress-unknown", `—/${artist.videos.length}`);
        downloaded.dataset.label = "下载";
        refined.dataset.label = "精校字幕";
        button.append(summary, downloaded, refined);
        button.addEventListener("click", () => select(artist));
        buttons.push({button, id: artist.id, artist, downloaded, refined});
        nav.append(button);
      }
      root.replaceChildren(sidebar, main);
      renderArtistProgress(hasStatus);
      select(data.artists[0]);
      refreshDownloads();
      refreshDates();
      document.querySelector("#selection-tab").addEventListener("click", refreshDownloads);
      setInterval(() => { if (!root.hidden && !document.hidden) refreshDownloads(); }, 30000);
    } catch (error) {
      const retry = node("button", "btn", "重新加载");
      retry.type = "button";
      retry.addEventListener("click", load);
      const message = node("div", "empty", `选品资料加载失败：${error.message} `);
      message.append(retry);
      root.replaceChildren(message);
    }
  }
  load();
})();
