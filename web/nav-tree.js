// 三级侧边栏导航：第一级 歌手/组合（3★→2★→1★ + 群星/颁奖礼）→ 第二级 {yyyy}-{演唱会} / MV&精选 → 第三级 歌曲列表（固定第1位：合集信息和全部封面信息）
"use strict";

(function () {
  const $ = (sel, el = document) => el.querySelector(sel);
  const h = (tag, attrs = {}, ...kids) => {
    const el = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (v == null || v === false) continue;
      if (k === "class") el.className = v;
      else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
      else if (k === "value") el.value = v;
      else el.setAttribute(k, v === true ? "" : v);
    }
    for (const k of kids.flat()) if (k != null) el.append(k.nodeType ? k : document.createTextNode(k));
    return el;
  };

  const STAR_GROUPS = [
    { key: "3", label: "★★★ 全球顶流", match: a => !a.is_various && a.star === 3 },
    { key: "2", label: "★★ 国际一线", match: a => !a.is_various && a.star === 2 },
    { key: "1", label: "★ 新锐与垂类", match: a => !a.is_various && a.star === 1 },
    { key: "various", label: "群星 / 颁奖礼", match: a => Boolean(a.is_various) },
  ];

  const STAR_BADGE = {
    3: { text: "★★★", cls: "star-3", title: "3星 · 全球顶流" },
    2: { text: "★★", cls: "star-2", title: "2星 · 国际一线" },
    1: { text: "★", cls: "star-1", title: "1星 · 新锐与垂类" },
    0: { text: "✦", cls: "star-0", title: "群星 / 颁奖礼合集" },
  };

  const STORAGE_COLLAPSE_KEY = "workflow-tiers-collapsed-v1";
  const STORAGE_SORT_KEY = "library-sort-single";
  const SORT_VALUES = ["default", "published_at", "added_at"];

  function normSearch(text) {
    return String(text || "").normalize("NFKD").toLowerCase().replace(/[^\p{L}\p{N}]/gu, "");
  }

  function readBool(key, fallback = false) {
    try {
      const v = localStorage.getItem(key);
      return v == null ? fallback : v === "1";
    } catch { return fallback; }
  }

  function readSort() {
    try {
      const v = localStorage.getItem(STORAGE_SORT_KEY);
      return SORT_VALUES.includes(v) ? v : "default";
    } catch { return "default"; }
  }

  function orderTime(row, mode) {
    const value = row?.[mode];
    const time = value ? Date.parse(value) : NaN;
    return Number.isFinite(time) ? time : -Infinity;
  }

  function songBatchMeta(song) {
    if (song.selection_batch) {
      const label = song.selection_batch.startsWith("新品")
        ? `${song.selection_batch}（最高优先级）`
        : `${song.selection_batch} 批次`;
      return { key: `batch:${song.selection_batch}`, label };
    }
    if (song.selection_preview) return { key: "batch:initial", label: "首批选品" };
    if (song.current_batch) return { key: "batch:current", label: "当前批次" };
    return { key: "batch:legacy", label: "历史曲目" };
  }

  const NavTree = {
    artists: [],
    bySlug: new Map(),
    aliasToSlug: new Map(),
    starFilter: "all",
    searchQuery: "",
    collapsed: readBool(STORAGE_COLLAPSE_KEY, false),
    sortMode: readSort(),
    selectedArtistId: null,

    setTree(payload) {
      this.artists = Array.isArray(payload?.artists) ? payload.artists : [];
      this.bySlug.clear();
      this.aliasToSlug.clear();
      for (const artist of this.artists) {
        for (const col of artist.collections || []) {
          this.bySlug.set(col.slug, { artist, collection: col });
          for (const alias of col.aliases || []) this.aliasToSlug.set(alias, col.slug);
        }
      }
    },

    canonicalSlug(slug) {
      if (!slug) return this.firstCollection()?.slug || null;
      return this.aliasToSlug.get(slug) || slug;
    },

    firstCollection() {
      for (const artist of this.artists) {
        if (artist.collections?.length) return artist.collections[0];
      }
      return null;
    },

    resolve(slug) {
      const canon = this.canonicalSlug(slug);
      if (canon && this.bySlug.has(canon)) return this.bySlug.get(canon);
      const first = this.firstCollection();
      if (first && this.bySlug.has(first.slug)) return this.bySlug.get(first.slug);
      return { artist: null, collection: null };
    },

    setCollapsed(flag) {
      this.collapsed = Boolean(flag);
      try { localStorage.setItem(STORAGE_COLLAPSE_KEY, this.collapsed ? "1" : "0"); } catch {}
      const appEl = $("#app");
      if (appEl) appEl.classList.toggle("tiers-collapsed", this.collapsed);
      const btn = $("#toggle-tiers");
      if (btn) {
        btn.title = this.collapsed ? "展开歌手与场次栏（快捷键 [）" : "收起前两级专注工作区（快捷键 [）";
        btn.textContent = this.collapsed ? "»" : "«";
      }
    },

    renderBreadcrumb(artist, collection) {
      const bar = $("#tier-breadcrumb");
      if (!bar) return;
      const star = STAR_BADGE[artist?.star ?? 1] || STAR_BADGE[1];
      const expandBtn = h("button", {
        type: "button",
        class: "btn mini breadcrumb-expand",
        title: "展开三级侧边栏（快捷键 [）",
        onclick: () => this.setCollapsed(false),
      }, "展开歌手/场次");
      const artistLabel = artist
        ? h("span", { class: "crumb-artist" },
            h("span", { class: `star-badge ${star.cls}` }, star.text),
            " ", artist.name)
        : h("span", { class: "crumb-artist" }, "选择歌手");
      const colLabel = collection
        ? h("span", { class: "crumb-collection" }, collection.display_title)
        : null;
      bar.replaceChildren(
        expandBtn,
        artistLabel,
        colLabel ? h("span", { class: "crumb-sep" }, "›") : null,
        colLabel,
      );
    },

    renderSearchResults(query) {
      const q = normSearch(query);
      const artistBox = $("#tier-artists");
      const colBox = $("#tier-collections");
      if (!artistBox || !colBox) return;

      const matchedArtists = [];
      const matchedCollections = [];
      const matchedTracks = [];
      for (const artist of this.artists) {
        const artistHay = normSearch([artist.name, artist.nickname].join(" "));
        if (artistHay.includes(q)) matchedArtists.push(artist);
        for (const col of artist.collections || []) {
          const colHay = normSearch([artist.name, artist.nickname, col.display_title].join(" "));
          if (colHay.includes(q)) matchedCollections.push({ artist, col });
          for (const tr of col.tracks || []) {
            if (normSearch([tr.title, tr.notes].join(" ")).includes(q)) {
              matchedTracks.push({ artist, col, tr });
            }
          }
        }
      }

      const clearSearch = () => {
        const input = $("#song-search");
        if (input) input.value = "";
        this.searchQuery = "";
      };

      const artistNodes = matchedArtists.length
        ? [
            h("div", { class: "tier-group-title" }, `歌手 (${matchedArtists.length})`),
            ...matchedArtists.slice(0, 30).map(a => {
              const firstSlug = a.collections?.[0]?.slug;
              const star = STAR_BADGE[a.star] || STAR_BADGE[1];
              return h("a", {
                href: firstSlug ? `#/${firstSlug}/~album-covers` : "#/",
                class: "tier-item artist-item",
                onclick: clearSearch,
              },
                h("span", { class: `star-badge ${star.cls}` }, star.text),
                h("span", { class: "tier-item-label" }, a.name),
                a.nickname && a.nickname !== a.name ? h("small", { class: "artist-nick" }, a.nickname) : null);
            }),
          ]
        : [h("div", { class: "tier-empty" }, "无匹配歌手")];
      artistBox.replaceChildren(...artistNodes);

      const rightNodes = [];
      if (matchedCollections.length) {
        rightNodes.push(h("div", { class: "tier-group-title" }, `场次 (${matchedCollections.length})`));
        for (const { artist, col } of matchedCollections.slice(0, 20)) {
          rightNodes.push(h("a", {
            href: `#/${col.slug}/~album-covers`,
            class: "tier-item collection-item",
            onclick: clearSearch,
          },
            h("span", { class: "tier-item-label" }, col.display_title),
            h("small", { class: "tier-item-sub" }, artist.name)));
        }
      }
      if (matchedTracks.length) {
        rightNodes.push(h("div", { class: "tier-group-title" }, `歌曲 (${matchedTracks.length})`));
        for (const { artist, col, tr } of matchedTracks.slice(0, 80)) {
          rightNodes.push(h("a", {
            href: `#/${col.slug}/${tr.name}`,
            class: "tier-item search-track-item",
            onclick: clearSearch,
          },
            h("span", { class: "tier-item-label" }, tr.title),
            h("small", { class: "tier-item-sub" }, `${artist.name} · ${col.display_title}`)));
        }
      }
      if (!rightNodes.length) rightNodes.push(h("div", { class: "tier-empty" }, "未找到匹配的场次或歌曲"));
      colBox.replaceChildren(...rightNodes);
    },

    render(route) {
      const resolved = this.resolve(route?.slug);
      const activeArtist = (this.selectedArtistId && this.artists.find(a => a.id === this.selectedArtistId))
        || resolved.artist;
      const activeCol = resolved.collection;
      if (resolved.artist && (!this.selectedArtistId || resolved.artist.collections?.some(c => c.slug === route?.slug))) {
        this.selectedArtistId = resolved.artist.id;
      }

      this.setCollapsed(this.collapsed);
      this.renderBreadcrumb(resolved.artist || activeArtist, activeCol);

      // Star filter buttons
      for (const btn of document.querySelectorAll("[data-star-filter]")) {
        btn.setAttribute("aria-selected", String(btn.dataset.starFilter === this.starFilter));
      }

      if (this.searchQuery.trim()) {
        this.renderSearchResults(this.searchQuery);
        return;
      }

      // --- Tier 1: Artists ---
      const artistBox = $("#tier-artists");
      if (artistBox) {
        const nodes = [];
        for (const grp of STAR_GROUPS) {
          if (this.starFilter !== "all" && this.starFilter !== grp.key) continue;
          const rows = this.artists.filter(grp.match);
          if (!rows.length) continue;
          nodes.push(h("div", { class: `tier-group-title tier-group-${grp.key}` }, grp.label));
          for (const a of rows) {
            const star = STAR_BADGE[a.star] || STAR_BADGE[1];
            const isActive = (resolved.artist?.id || activeArtist?.id) === a.id;
            const firstSlug = a.collections?.[0]?.slug;
            const tipParts = [a.name];
            if (a.nickname && a.nickname !== a.name) tipParts.push(a.nickname);
            if (a.yt_subs_m > 0) tipParts.push(`YT ${a.yt_subs_m}M`);
            if (a.ig_m > 0) tipParts.push(`IG ${a.ig_m}M`);
            nodes.push(h("a", {
              href: firstSlug ? `#/${firstSlug}/~album-covers` : "#/",
              class: "tier-item artist-item" + (isActive ? " active" : ""),
              title: tipParts.join(" · "),
              onclick: () => { this.selectedArtistId = a.id; },
            },
              h("span", { class: `star-badge ${star.cls}`, title: star.title }, star.text),
              h("span", { class: "tier-item-label" }, a.name)));
          }
        }
        artistBox.replaceChildren(...(nodes.length ? nodes : [h("div", { class: "tier-empty" }, "暂无歌手")]));
      }

      // --- Tier 2: Collections ({yyyy}-{演唱会名称} + MV&精选 at bottom) ---
      const colBox = $("#tier-collections");
      const colHead = $("#tier-collections-title");
      const shownArtist = resolved.artist || activeArtist;
      if (colHead) {
        colHead.textContent = shownArtist ? shownArtist.name : "场次";
        if (shownArtist?.nickname && shownArtist.nickname !== shownArtist.name) {
          colHead.append(h("small", { class: "tier-head-nick" }, shownArtist.nickname));
        }
      }
      if (colBox) {
        const cols = shownArtist?.collections || [];
        const nodes = cols.map(col => {
          const isMv = col.kind === "mv_selection";
          const isActive = activeCol?.slug === col.slug;
          return h("a", {
            href: `#/${col.slug}/~album-covers`,
            class: "tier-item collection-item" + (isMv ? " is-mv-selection" : "") + (isActive ? " active" : ""),
            title: `${col.display_title}（${col.song_count} 首）`,
          },
            h("span", { class: "tier-item-label" }, col.display_title),
            h("span", { class: "tier-count" }, String(col.song_count)));
        });
        colBox.replaceChildren(...(nodes.length ? nodes : [h("div", { class: "tier-empty" }, "暂无场次")]));
      }

      // --- Tier 3 Header & Sort control ---
      const songHead = $("#tier-songs-title");
      if (songHead) songHead.textContent = activeCol ? activeCol.display_title : "歌曲";
      const sortWrap = $("#library-sort-wrap");
      const sortSel = $("#library-sort");
      const isMvCol = activeCol?.kind === "mv_selection";
      if (sortWrap) sortWrap.hidden = !isMvCol;
      if (sortSel) sortSel.value = this.sortMode;
    },

    renderSongs(route, concert, complianceBadgeFn, complianceRiskChipsFn) {
      const ul = $("#songs");
      if (!ul) return;
      if (!concert) { ul.replaceChildren(); return; }
      const songs = Object.fromEntries((concert.songs || []).map(s => [s.name, s]));
      const activeCol = this.resolve(route?.slug).collection;
      const isMvCol = activeCol?.kind === "mv_selection";

      // Fixed #1 item: 合集信息和全部封面信息
      const albumItem = h("li", { class: "song-album-pin" },
        h("a", {
          href: `#/${concert.slug}/~album-covers`,
          class: "album-preview-link" + (route.name === "~album-covers" ? " active" : ""),
        }, "合集信息和全部封面信息"));

      const songNumbers = new Map((concert.songs || []).map((song, idx) => [song.name, String(idx).padStart(2, "0")]));
      let orderedItems = (concert.items || [])
        .filter(it => it.kind === "song" || it.kind === "full_concert")
        .sort((a, b) => Number(songNumbers.get(a.name)) - Number(songNumbers.get(b.name)));

      if (isMvCol && this.sortMode !== "default") {
        const mode = this.sortMode;
        orderedItems = [...orderedItems].sort((a, b) => {
          const left = orderTime(songs[a.name], mode);
          const right = orderTime(songs[b.name], mode);
          return left === right ? 0 : left > right ? -1 : 1;
        });
      }

      const distinctBatches = isMvCol
        ? new Set(orderedItems.map(it => songBatchMeta(songs[it.name] || {}).key))
        : new Set();

      const trackNodes = orderedItems.flatMap((it, index) => {
        const s = songs[it.name] || {};
        const isFull = Boolean(s.is_full_concert || it.kind === "full_concert");
        const warn = !isFull && !s.selection_preview && (s.start == null || (s.confidence != null && s.confidence < 0.5) || s.needs_refine);
        const seconds = Number.isFinite(s.cut_duration) ? Math.round(s.cut_duration) : null;
        const duration = seconds == null ? "" : `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
        const compLevel = s.compliance?.effective_level;
        const showRiskBadge = !isFull && (compLevel === "block" || compLevel === "review");
        const isSoftened = !isFull && Boolean(s.compliance?.softened);

        const heading = h("span", { class: "song-row-heading" },
          h("span", { class: "song-number" + (isFull ? " full-concert-num" : "") }, isFull ? "全场" : songNumbers.get(it.name)),
          h("span", { class: "song-list-title" }, it.title),
          isFull ? h("span", { class: "full-concert-pill" }, "预览") : null,
          isSoftened ? h("span", {
            class: "song-soften-pill",
            title: `已做合规委婉二次翻译（${s.compliance.softened_lines || 0} 句）`,
          }, "柔化") : null,
          showRiskBadge && complianceBadgeFn ? complianceBadgeFn(s.compliance, { compact: true }) : null,
          warn ? h("span", { class: "warn", title: s.needs_refine ? "边界改过，需要重跑精校" : "定位置信度低" }, "⚠") : null);

        const row = h("li", {
          class: "song-row" + (isFull ? " song-row-full-concert" : "")
            + (showRiskBadge ? ` song-compliance-${compLevel}` : ""),
        },
          h("a", {
            href: `#/${concert.slug}/${it.name}`,
            class: route.name === it.name ? "active" : null,
            title: it.title,
          },
            h("div", { class: "song-row-main" }, heading),
            duration ? h("span", { class: "song-list-duration" }, duration) : null));

        if (isMvCol && this.sortMode === "default" && distinctBatches.size > 1) {
          const currBatch = songBatchMeta(s);
          const prev = index ? songs[orderedItems[index - 1].name] : null;
          const prevBatch = prev ? songBatchMeta(prev) : null;
          if (!prevBatch || currBatch.key !== prevBatch.key) {
            return [h("li", { class: "song-batch-divider" }, currBatch.label), row];
          }
        }
        return [row];
      });

      ul.replaceChildren(albumItem, ...trackNodes);
    },

    bindControls(onChange) {
      const searchInput = $("#song-search");
      if (searchInput) {
        searchInput.addEventListener("input", () => {
          this.searchQuery = searchInput.value;
          onChange("nav");
        });
      }
      for (const btn of document.querySelectorAll("[data-star-filter]")) {
        btn.addEventListener("click", () => {
          this.starFilter = btn.dataset.starFilter || "all";
          onChange("nav");
        });
      }
      const toggleBtn = $("#toggle-tiers");
      if (toggleBtn) {
        toggleBtn.addEventListener("click", () => this.setCollapsed(!this.collapsed));
      }
      const sortSel = $("#library-sort");
      if (sortSel) {
        sortSel.addEventListener("change", () => {
          this.sortMode = SORT_VALUES.includes(sortSel.value) ? sortSel.value : "default";
          try { localStorage.setItem(STORAGE_SORT_KEY, this.sortMode); } catch {}
          onChange("songs");
        });
      }
      window.addEventListener("keydown", e => {
        const tag = (e.target && e.target.tagName) || "";
        if (/INPUT|TEXTAREA|SELECT/.test(tag) || e.metaKey || e.ctrlKey || e.altKey) return;
        if (e.key === "[" && !$("#app")?.hidden) {
          e.preventDefault();
          this.setCollapsed(!this.collapsed);
        }
      });
    },
  };

  window.NavTree = NavTree;
})();
