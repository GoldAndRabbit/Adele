/* 新品发现流：左侧第一侧栏为发现日期时间，右侧为 5 列时间降序展示的 YouTube 卡片网格。 */
(() => {
  "use strict";
  const root = document.querySelector("#discovery-flow");
  if (!root) return;

  const node = (tag, className, text) => {
    const element = document.createElement(tag);
    if (className) element.className = className;
    if (text != null) element.textContent = text;
    return element;
  };
  const externalLink = (text, url, className = "") => {
    const anchor = node("a", className, text);
    anchor.href = url;
    anchor.target = "_blank";
    anchor.rel = "noopener noreferrer";
    return anchor;
  };

  const dateSide = node("aside", "discovery-date-side");
  dateSide.setAttribute("aria-label", "发现日期");
  dateSide.append(node("div", "discovery-side-title", "发现日期"));
  const dateNav = node("nav", "discovery-dates");
  dateNav.setAttribute("aria-label", "选择发现日期");
  dateSide.append(dateNav);

  const itemSide = node("main", "discovery-item-side");
  itemSide.setAttribute("aria-label", "YouTube 发现列表");
  const itemHead = node("div", "discovery-side-head");
  const itemHeadTop = node("div", "discovery-side-head-top");
  const itemSideTitle = node("div", "discovery-side-title", "YouTube 信息");
  const itemSideCount = node("span", "discovery-side-count hint");
  itemHeadTop.append(itemSideTitle, itemSideCount);
  const filterRow = node("div", "discovery-filter-row");
  const tierBar = node("div", "discovery-tier-filter");
  tierBar.setAttribute("role", "group");
  tierBar.setAttribute("aria-label", "按知名度筛选");
  const viralBar = node("div", "discovery-tier-filter");
  viralBar.setAttribute("role", "group");
  viralBar.setAttribute("aria-label", "按爆款度筛选");
  filterRow.append(tierBar, viralBar);
  itemHead.append(itemHeadTop, filterRow);
  const itemList = node("div", "discovery-items");
  itemList.setAttribute("role", "list");
  itemSide.append(itemHead, itemList);

  const previewDialog = node("dialog", "selection-preview-dialog discovery-preview-dialog");
  previewDialog.setAttribute("aria-label", "YouTube 视频预览");
  const dialogHead = node("div", "selection-preview-heading");
  const dialogTitle = node("h2", "", "视频预览");
  const dialogActions = node("div", "discovery-dialog-actions");
  const dialogLink = externalLink("在 YouTube 打开 ↗", "#", "btn mini");
  const dialogClose = node("button", "btn mini", "关闭");
  dialogClose.type = "button";
  dialogActions.append(dialogLink, dialogClose);
  dialogHead.append(dialogTitle, dialogActions);
  const dialogFrame = document.createElement("iframe");
  dialogFrame.className = "discovery-preview-frame";
  dialogFrame.allow = "accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture; web-share";
  dialogFrame.allowFullscreen = true;
  dialogFrame.referrerPolicy = "strict-origin-when-cross-origin";
  previewDialog.append(dialogHead, dialogFrame);
  document.body.append(previewDialog);

  function closeDialogPreview() {
    dialogFrame.removeAttribute("src");
  }
  dialogClose.addEventListener("click", () => previewDialog.close());
  previewDialog.addEventListener("close", closeDialogPreview);
  previewDialog.addEventListener("click", event => {
    if (event.target === previewDialog) previewDialog.close();
  });

  function openPreviewDialog(item) {
    dialogTitle.textContent = `${item.artist} · ${item.title}`;
    dialogLink.href = item.url;
    dialogFrame.title = item.title;
    dialogFrame.src = `https://www.youtube.com/embed/${encodeURIComponent(item.video_id)}?rel=0&autoplay=1`;
    previewDialog.showModal();
  }

  let days = [];
  let selectedDate = "";
  let selectedTier = "3";
  let selectedViral = "all";
  let loaded = false;
  let loading = false;

  const starText = tier => "★".repeat(Math.max(1, Math.min(3, Number(tier) || 1)));
  const clampTier = value => Math.max(1, Math.min(3, Number(value) || 1));

  const tierButtons = [];
  tierBar.append(node("span", "discovery-filter-label", "知名"));
  for (const [value, label] of [["all", "全"], ["3", "3★"], ["2", "2★"], ["1", "1★"]]) {
    const btn = node("button", "discovery-tier-btn", label);
    btn.type = "button";
    btn.dataset.tier = value;
    btn.setAttribute("aria-pressed", String(value === selectedTier));
    btn.addEventListener("click", () => {
      selectedTier = value;
      for (const b of tierButtons) b.setAttribute("aria-pressed", String(b.dataset.tier === selectedTier));
      renderItems(days.find(day => day.date === selectedDate) || days[0]);
    });
    tierButtons.push(btn);
    tierBar.append(btn);
  }

  const viralButtons = [];
  viralBar.append(node("span", "discovery-filter-label", "爆款"));
  for (const [value, label] of [["all", "全"], ["3", "3★"], ["2", "2★"], ["1", "1★"]]) {
    const btn = node("button", "discovery-tier-btn discovery-viral-btn", label);
    btn.type = "button";
    btn.dataset.viral = value;
    btn.setAttribute("aria-pressed", String(value === selectedViral));
    btn.addEventListener("click", () => {
      selectedViral = value;
      for (const b of viralButtons) b.setAttribute("aria-pressed", String(b.dataset.viral === selectedViral));
      renderItems(days.find(day => day.date === selectedDate) || days[0]);
    });
    viralButtons.push(btn);
    viralBar.append(btn);
  }

  const makeCopyButton = (label, value) => {
    const button = node("button", "btn mini posting-copy discovery-copy-btn", label);
    button.type = "button";
    button.addEventListener("click", async event => {
      event.stopPropagation();
      try {
        await navigator.clipboard.writeText(value);
        button.textContent = "已复制";
      } catch {
        button.textContent = "复制失败";
      }
      setTimeout(() => { button.textContent = label; }, 1500);
    });
    return button;
  };

  const dayLabel = day => {
    if (!day?.date) return "—";
    if (/\d{2}:\d{2}/.test(day.date)) return day.date;
    const stamp = day.updated_at || day.items?.[0]?.discovered_at || "";
    const hm = stamp.length >= 16 ? stamp.slice(11, 16) : "";
    return hm ? `${day.date} ${hm}` : day.date;
  };

  const dayCount = day => {
    if (!day) return 0;
    if (Number.isFinite(day.count)) return day.count;
    return (day.items || []).reduce((sum, item) => sum + Math.max(1, Number(item.song_count) || 1), 0);
  };

  const dayTierCounts = day => {
    const counts = { 3: 0, 2: 0, 1: 0 };
    if (day?.tier_counts) {
      for (const k of [3, 2, 1]) counts[k] = Number(day.tier_counts[String(k)] ?? day.tier_counts[k]) || 0;
      return counts;
    }
    for (const item of day?.items || []) {
      const t = clampTier(item.popularity);
      counts[t] += Math.max(1, Number(item.song_count) || 1);
    }
    return counts;
  };

  const formatViews = views => {
    if (!Number.isFinite(views) || views < 0) return "";
    return new Intl.NumberFormat("zh-CN", { notation: "compact", maximumFractionDigits: 1 }).format(views);
  };

  const compareItemsDesc = (a, b) => (
    String(b.published_date || "").localeCompare(String(a.published_date || ""))
    || clampTier(b.popularity) - clampTier(a.popularity)
    || clampTier(b.virality) - clampTier(a.virality)
    || String(b.artist || "").localeCompare(String(a.artist || ""))
  );

  function renderItems(day) {
    const allItems = day?.items || [];
    const items = allItems
      .filter(item => {
        if (selectedTier !== "all" && String(clampTier(item.popularity)) !== selectedTier) return false;
        if (selectedViral !== "all" && String(clampTier(item.virality)) !== selectedViral) return false;
        return true;
      })
      .sort(compareItemsDesc);

    const converted = dayCount(day);
    const filtered = selectedTier !== "all" || selectedViral !== "all";
    const label = dayLabel(day);
    itemSideCount.textContent = day
      ? (!filtered
        ? (converted === allItems.length ? `${label} · ${converted} 条` : `${label} · ${allItems.length} 个视频（折算 ${converted} 条）`)
        : `${label} · 筛选 ${items.length}/${allItems.length}`)
      : "";
    if (!items.length) {
      itemList.replaceChildren(node("div", "empty", allItems.length ? "当前筛选条件暂无视频" : "该日期暂无新发现视频"));
      return;
    }

    const cards = [];
    for (const item of items) {
      const card = node("article", "discovery-item");
      card.setAttribute("role", "listitem");

      const thumbWrap = node("div", "discovery-item-thumb");
      const img = document.createElement("img");
      img.src = `https://i.ytimg.com/vi/${encodeURIComponent(item.video_id)}/hqdefault.jpg`;
      img.alt = item.title;
      img.loading = "lazy";
      const play = node("button", "discovery-item-play", "▶");
      play.type = "button";
      play.setAttribute("aria-label", `预览 ${item.title}`);
      play.addEventListener("click", () => openPreviewDialog(item));
      const songCount = Math.max(1, Number(item.song_count) || 1);
      const durationLabel = item.duration
        ? (songCount > 1 ? `${item.duration} · ${songCount}首` : item.duration)
        : "";
      thumbWrap.append(img, play);
      if (durationLabel) thumbWrap.append(node("span", "discovery-item-duration", durationLabel));

      const tier = clampTier(item.popularity);
      const viral = clampTier(item.virality);
      const viewsLabel = formatViews(item.views);
      const upgraded = Boolean(item.virality_upgraded_at);
      const upgradeNote = upgraded && item.virality_prev ? ` (${item.virality_prev}★→${viral}★ ↑)` : (upgraded ? " ↑" : "");
      const viralBadge = node(
        "span",
        `discovery-viral viral-${viral}`,
        `爆款 ${starText(viral)}${upgradeNote}${viewsLabel ? ` · ${viewsLabel}` : ""}`
      );
      if (upgraded) {
        const prev = item.virality_prev ? `${item.virality_prev}★ → ` : "";
        viralBadge.title = `爆款动态升级（${prev}${viral}★ · ${item.virality_upgraded_at.slice(0, 16).replace("T", " ")}）`;
      }
      const subMeta = node("div", "discovery-item-submeta");
      subMeta.append(
        node("span", "discovery-item-source", item.source || "官方频道"),
        node("span", `discovery-stars tier-${tier}`, `知名 ${starText(tier)}`),
        viralBadge
      );

      const info = node("div", "discovery-item-info");
      const rowTop = node("div", "discovery-item-top");
      rowTop.append(
        node("span", "discovery-item-artist", item.artist),
        node("span", "discovery-item-date", item.published_date || "—")
      );
      const title = node("div", "discovery-item-title", item.title);
      title.title = item.title;
      const link = externalLink(item.url, item.url, "discovery-item-link");
      const actions = node("div", "discovery-item-actions");
      actions.append(
        makeCopyButton("复制标题", item.title),
        makeCopyButton("复制 YouTube Link", item.url)
      );
      info.append(rowTop, title, link, actions);

      card.append(thumbWrap, subMeta, info);
      cards.push(card);
    }
    itemList.replaceChildren(...cards);
  }

  function renderDates() {
    if (!days.length) {
      dateNav.replaceChildren();
      itemList.replaceChildren(node("div", "empty", "暂无发现记录"));
      return;
    }
    if (!days.some(day => day.date === selectedDate)) {
      selectedDate = days[0].date;
    }
    const buttons = [];
    for (const day of days) {
      const btn = node("button", "discovery-date-btn");
      btn.type = "button";
      if (day.date === selectedDate) btn.setAttribute("aria-current", "true");
      const headRow = node("div", "discovery-date-row");
      headRow.append(
        node("span", "discovery-date-label", dayLabel(day)),
        node("span", "discovery-date-count", `${dayCount(day)} 条`)
      );
      const tiers = dayTierCounts(day);
      const tierRow = node("div", "discovery-date-tiers");
      tierRow.append(
        node("span", "discovery-stars tier-3", `★★★ ${tiers[3]}`),
        node("span", "discovery-stars tier-2", `★★ ${tiers[2]}`),
        node("span", "discovery-stars tier-1", `★ ${tiers[1]}`)
      );
      btn.append(headRow, tierRow);
      btn.addEventListener("click", () => {
        selectedDate = day.date;
        for (const el of buttons) {
          if (el === btn) el.setAttribute("aria-current", "true");
          else el.removeAttribute("aria-current");
        }
        renderItems(day);
      });
      buttons.push(btn);
    }
    dateNav.replaceChildren(...buttons);
    renderItems(days.find(day => day.date === selectedDate) || days[0]);
  }

  async function load(force = false) {
    if (loading || (loaded && !force)) return;
    loading = true;
    if (!loaded) root.replaceChildren(node("div", "empty", "正在加载新品发现流…"));
    try {
      const response = await fetch("selection-discovery.json", { cache: "no-store" });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const data = await response.json();
      days = Array.isArray(data.days) ? data.days : [];
      loaded = true;
      root.replaceChildren(dateSide, itemSide);
      renderDates();
    } catch (error) {
      const retry = node("button", "btn", "重试");
      retry.type = "button";
      retry.addEventListener("click", () => load(true));
      const box = node("div", "empty", `新品发现流加载失败：${error.message} `);
      box.append(retry);
      root.replaceChildren(box);
    } finally {
      loading = false;
    }
  }

  document.addEventListener("flowchange", event => {
    if (event.detail.flow === "discovery") {
      load(true);
    } else if (previewDialog.open) {
      previewDialog.close();
    }
  });
  window.addEventListener("pagehide", () => { if (previewDialog.open) previewDialog.close(); });
  if (!root.hidden) load();
})();
