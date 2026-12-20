/* 公告牌动态追踪（周 / 月 / 年） */
(() => {
  const root = document.getElementById("billboard-flow");
  if (!root) return;

  const UNIT_LABELS = {
    weekly: "周榜",
    monthly: "月榜",
    yearly: "年榜",
  };
  const STATUS_LABELS = {
    in_library: "曲库已有",
    discovered: "发现流已有",
    missing: "未收录",
  };
  const TIER_FILTERS = [
    { key: "all", label: "全部" },
    { key: "3", label: "★★★" },
    { key: "2", label: "★★" },
    { key: "1", label: "★" },
  ];
  const STATUS_FILTERS = [
    { key: "all", label: "全部" },
    { key: "missing", label: "未收录" },
    { key: "discovered", label: "发现流已有" },
    { key: "in_library", label: "曲库已有" },
  ];

  let payload = null;
  let loadPromise = null;
  let state = {
    unit: "weekly",
    periodId: null,
    tier: "all",
    status: "all",
    query: "",
  };

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function starsText(tier) {
    return "★".repeat(Math.max(1, Math.min(3, Number(tier || 1))));
  }

  function makeCopyButton(label, text) {
    const button = el("button", "billboard-copy-btn", label);
    button.type = "button";
    button.addEventListener("click", async event => {
      event.stopPropagation();
      try {
        await navigator.clipboard.writeText(text);
        button.textContent = "已复制";
        setTimeout(() => {
          button.textContent = label;
        }, 1200);
      } catch {
        button.textContent = "复制失败";
      }
    });
    return button;
  }

  function periodsForUnit(unit) {
    return (payload && Array.isArray(payload[unit]) && payload[unit]) || [];
  }

  function selectedPeriod() {
    const periods = periodsForUnit(state.unit);
    return periods.find(p => p.id === state.periodId) || periods[0] || null;
  }

  function matchesFilters(item) {
    if (state.tier !== "all" && String(item.popularity || 1) !== state.tier) return false;
    if (state.status !== "all" && item.library_status !== state.status) return false;
    if (state.query) {
      const q = state.query.trim().toLowerCase();
      if (q) {
        const hay = `${item.song || ""} ${item.artist || ""}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
    }
    return true;
  }

  function renderDelta(item) {
    if (item.is_new) return el("span", "bb-delta is-new", "NEW");
    const delta = item.delta;
    if (delta === null || delta === undefined) return el("span", "bb-delta is-flat", "—");
    if (delta > 0) return el("span", "bb-delta is-up", `▲ +${delta}`);
    if (delta < 0) return el("span", "bb-delta is-down", `▼ ${delta}`);
    return el("span", "bb-delta is-flat", "—");
  }

  function renderRow(item) {
    const row = el("article", "billboard-row");

    const rankCell = el("div", "bb-rank-cell");
    rankCell.append(el("span", "bb-rank", `#${item.rank}`), renderDelta(item));

    const trackCell = el("div", "bb-track");
    const titleLine = el("div", "bb-song-line");
    titleLine.append(
      el("span", `discovery-stars tier-${item.popularity || 1}`, starsText(item.popularity)),
      el("span", "bb-song", item.song || ""),
    );
    const artistLine = el("div", "bb-artist", item.artist || "");
    trackCell.append(titleLine, artistLine);

    const metrics = el("div", "bb-metrics");
    if (state.unit === "weekly") {
      metrics.append(el("span", "bb-metric", `峰值 #${item.peak_position || item.rank}`));
      if (item.weeks_on_chart) metrics.append(el("span", "bb-metric", `在榜 ${item.weeks_on_chart}周`));
      if (item.last_week) metrics.append(el("span", "bb-metric", `上周 #${item.last_week}`));
    } else {
      metrics.append(el("span", "bb-metric", `累计分 ${item.score ?? 0}`));
      metrics.append(el("span", "bb-metric", `统计 ${item.weeks_in_period || 1}周`));
      metrics.append(el("span", "bb-metric", `峰值 #${item.peak_position || item.rank}`));
    }

    const statusCode = item.library_status || "missing";
    const statusCell = el("div", "bb-actions");
    const badge = el("span", `bb-status is-${statusCode.replace("_", "-")}`, STATUS_LABELS[statusCode] || "未收录");
    const ytHref = item.url || `https://www.youtube.com/results?search_query=${encodeURIComponent(`${item.artist || ""} ${item.song || ""} live`)}`;
    const link = el("a", "billboard-yt-link", item.url ? "发现流视频 ↗" : "YouTube 搜索 ↗");
    link.href = ytHref;
    link.target = "_blank";
    link.rel = "noopener noreferrer";

    const copyBtn = makeCopyButton("复制歌名", `${item.artist || ""} - ${item.song || ""}`.trim());
    statusCell.append(badge, link, copyBtn);

    row.append(rankCell, trackCell, metrics, statusCell);
    return row;
  }

  function render() {
    root.replaceChildren();
    if (!payload) {
      root.append(el("div", "empty", "正在加载公告牌追踪…"));
      return;
    }

    const side = el("aside", "billboard-side");
    const unitSwitch = el("div", "billboard-unit-switch");
    unitSwitch.setAttribute("role", "tablist");
    unitSwitch.setAttribute("aria-label", "榜单统计周期");
    for (const [unitKey, label] of Object.entries(UNIT_LABELS)) {
      const btn = el("button", "billboard-unit-btn", label);
      btn.type = "button";
      btn.dataset.unit = unitKey;
      btn.setAttribute("aria-pressed", String(state.unit === unitKey));
      btn.addEventListener("click", () => {
        if (state.unit === unitKey) return;
        state.unit = unitKey;
        const periods = periodsForUnit(unitKey);
        state.periodId = periods[0]?.id || null;
        render();
      });
      unitSwitch.append(btn);
    }

    const periodsWrap = el("div", "billboard-periods");
    const periods = periodsForUnit(state.unit);
    const active = selectedPeriod();
    if (active) state.periodId = active.id;

    for (const period of periods) {
      const btn = el("button", "discovery-date-btn billboard-period-btn");
      btn.type = "button";
      btn.dataset.periodId = period.id;
      btn.setAttribute("aria-current", String(active && active.id === period.id));
      const top = el("div", "discovery-date-row");
      top.append(
        el("span", "discovery-date-label", period.label || period.id),
        el("span", "discovery-date-count", `${period.count || 0} 首`),
      );
      const tc = period.tier_counts || {};
      const tiers = el("div", "discovery-date-tiers");
      tiers.append(
        el("span", "discovery-stars tier-3", `★★★ ${tc["3"] || 0}`),
        el("span", "discovery-stars tier-2", `★★ ${tc["2"] || 0}`),
        el("span", "discovery-stars tier-1", `★ ${tc["1"] || 0}`),
      );
      btn.append(top, tiers);
      btn.addEventListener("click", () => {
        state.periodId = period.id;
        render();
      });
      periodsWrap.append(btn);
    }
    side.append(unitSwitch, periodsWrap);

    const main = el("section", "billboard-main");
    const head = el("div", "billboard-head");
    const allItems = active?.items || [];
    const filtered = allItems.filter(matchesFilters);
    const counts = { in_library: 0, discovered: 0, missing: 0 };
    for (const item of allItems) {
      if (item.library_status in counts) counts[item.library_status] += 1;
      else counts.missing += 1;
    }

    const titleRow = el("div", "billboard-head-top");
    titleRow.append(
      el("div", "discovery-side-title", `${payload.chart || "Billboard Hot 100"} · ${UNIT_LABELS[state.unit]} · ${active?.label || ""}`),
      el("span", "billboard-summary", `显示 ${filtered.length}/${allItems.length} · 曲库 ${counts.in_library} · 发现流 ${counts.discovered} · 未收录 ${counts.missing}`),
    );

    const controls = el("div", "billboard-controls");
    const searchInput = el("input", "billboard-search");
    searchInput.type = "search";
    searchInput.placeholder = "搜索歌名或歌手";
    searchInput.value = state.query;
    searchInput.addEventListener("input", () => {
      state.query = searchInput.value;
      renderListOnly();
    });

    const tierGroup = el("div", "discovery-tier-filter");
    tierGroup.append(el("span", "discovery-filter-label", "知名"));
    for (const f of TIER_FILTERS) {
      const btn = el("button", "discovery-tier-btn", f.label);
      btn.type = "button";
      btn.dataset.bbTier = f.key;
      btn.setAttribute("aria-pressed", String(state.tier === f.key));
      btn.addEventListener("click", () => {
        state.tier = f.key;
        render();
      });
      tierGroup.append(btn);
    }

    const statusGroup = el("div", "discovery-tier-filter");
    statusGroup.append(el("span", "discovery-filter-label", "收录"));
    for (const f of STATUS_FILTERS) {
      const btn = el("button", "discovery-tier-btn", f.label);
      btn.type = "button";
      btn.dataset.bbStatus = f.key;
      btn.setAttribute("aria-pressed", String(state.status === f.key));
      btn.addEventListener("click", () => {
        state.status = f.key;
        render();
      });
      statusGroup.append(btn);
    }

    controls.append(searchInput, tierGroup, statusGroup);
    head.append(titleRow, controls);

    const listWrap = el("div", "billboard-list");
    listWrap.id = "billboard-list";
    if (!filtered.length) {
      listWrap.append(el("div", "empty", "当前筛选条件下没有上榜歌曲"));
    } else {
      for (const item of filtered) listWrap.append(renderRow(item));
    }

    main.append(head, listWrap);
    root.append(side, main);
  }

  function renderListOnly() {
    const listWrap = root.querySelector("#billboard-list");
    const summary = root.querySelector(".billboard-summary");
    const active = selectedPeriod();
    if (!listWrap || !active) return;
    const allItems = active.items || [];
    const filtered = allItems.filter(matchesFilters);
    const counts = { in_library: 0, discovered: 0, missing: 0 };
    for (const item of allItems) {
      if (item.library_status in counts) counts[item.library_status] += 1;
      else counts.missing += 1;
    }
    if (summary) {
      summary.textContent = `显示 ${filtered.length}/${allItems.length} · 曲库 ${counts.in_library} · 发现流 ${counts.discovered} · 未收录 ${counts.missing}`;
    }
    listWrap.replaceChildren();
    if (!filtered.length) {
      listWrap.append(el("div", "empty", "当前筛选条件下没有上榜歌曲"));
      return;
    }
    for (const item of filtered) listWrap.append(renderRow(item));
  }

  function loadData() {
    if (loadPromise) return loadPromise;
    root.replaceChildren(el("div", "empty", "正在加载公告牌追踪…"));
    loadPromise = fetch("billboard-tracker.json")
      .then(resp => {
        if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
        return resp.json();
      })
      .then(data => {
        payload = data;
        render();
      })
      .catch(err => {
        loadPromise = null;
        root.replaceChildren(el("div", "empty", `加载公告牌追踪失败：${err.message}`));
      });
    return loadPromise;
  }

  document.addEventListener("flowchange", event => {
    if (event.detail?.flow === "billboard") loadData();
  });
  if (!root.hidden) loadData();
})();
