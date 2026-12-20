/* 系列专题工作台：顶部单行 11 队 Tab，下方为「预览视频 + 镜头编排清单 + 设计文档」。 */
(() => {
  "use strict";
  const root = document.querySelector("#series-flow");
  if (!root) return;

  const node = (tag, className, text) => {
    const el = document.createElement(tag);
    if (className) el.className = className;
    if (text != null) el.textContent = text;
    return el;
  };

  const fmtTime = sec => {
    if (sec == null || Number.isNaN(Number(sec))) return "—";
    const s = Math.max(0, Math.round(Number(sec)));
    const m = Math.floor(s / 60);
    const r = s % 60;
    return `${m}:${String(r).padStart(2, "0")}`;
  };


  const state = {
    loaded: false,
    seriesList: [],
    selectedSeriesId: null,
    detail: null,
    selectedSeqClub: null,
    editPlan: null,
    editPlanLoading: false,
    editPlanError: null,
    blueprint: null,
    blueprintLoading: false,
    blueprintError: null,
    blueprintView: "club", // "club" | "rules" | "decisions"
    seqCleanup: null,
    seqHideHud: true,
    seqShowSub: true,
  };

  const BEAT_META = {
    goal_closeup: { label: "进球·慢镜近景", cls: "goal_closeup" },
    goal_team: { label: "进球·全景/配合", cls: "goal_team" },
    goal: { label: "进球·待分", cls: "goal" },
    celebration: { label: "庆祝", cls: "celebration" },
    manager: { label: "名帅", cls: "manager" },
    tifo: { label: "Tifo / 氛围", cls: "tifo" },
    fans: { label: "球迷", cls: "fans" },
    walkout: { label: "球员出场", cls: "walkout" },
    trophy: { label: "捧杯", cls: "trophy" },
    landmark: { label: "城市地标", cls: "landmark" },
    tears: { label: "伤痛落泪", cls: "tears" },
    blackout: { label: "暗场蓄力", cls: "blackout" },
  };

  // Layout skeleton
  const sidebar = node("aside", "series-sidebar");
  sidebar.setAttribute("aria-label", "系列专题列表");
  const sideHead = node("div", "series-side-head");
  sideHead.append(node("div", "series-side-title", "系列专题"));
  const sideNav = node("nav", "series-side-nav");
  sidebar.append(sideHead, sideNav);

  const main = node("main", "series-main");
  root.replaceChildren(sidebar, main);

  function renderSidebar() {
    sidebar.hidden = state.seriesList.length <= 1;
    sideNav.replaceChildren();
    if (!state.seriesList.length) {
      sideNav.append(node("div", "series-side-empty", "暂无系列专题"));
      return;
    }
    for (const item of state.seriesList) {
      const btn = node("button", "series-side-item");
      btn.type = "button";
      if (item.id === state.selectedSeriesId) btn.classList.add("active");
      const top = node("div", "series-side-item-top");
      top.append(
        node("span", "series-side-name", item.title),
        node("span", "series-side-badge", item.category || "专题"),
      );
      const meta = node("div", "series-side-meta",
        `${item.track_count} 首单曲 · 精校 ${item.ready_count}/${item.track_count}` +
        `${item.total_clips ? ` · 切片 ${item.total_clips}` : ""}`);
      btn.append(top, meta);
      btn.addEventListener("click", () => {
        if (state.selectedSeriesId !== item.id) {
          state.selectedSeriesId = item.id;
          state.selectedSeqClub = null;
          state.editPlan = null;
          state.blueprint = null;
          state.blueprintView = "club";
          loadSeriesDetail(item.id);
        }
      });
      sideNav.append(btn);
    }
  }

  function renderMain() {
    if (state.seqCleanup) {
      state.seqCleanup();
      state.seqCleanup = null;
    }
    main.replaceChildren();
    const detail = state.detail;
    if (!detail) {
      main.append(node("div", "empty", "正在加载专题详情…"));
      return;
    }

    const clubTracks = (detail.tracks || []).filter(t => t.clips_slug);
    if (!clubTracks.length) {
      main.append(node("div", "empty", "当前专题暂无可预览的俱乐部曲目"));
      return;
    }
    if (!state.selectedSeqClub || !clubTracks.some(t => t.clips_slug === state.selectedSeqClub)) {
      state.selectedSeqClub = clubTracks[0].clips_slug;
    }

    // Single horizontal row of club tabs (no header banner, no left club list, no full-edition tab)
    const tabRow = node("div", "series-club-tabs-bar");
    const tabList = node("div", "series-club-tabs");
    tabList.setAttribute("role", "tablist");
    tabList.setAttribute("aria-label", detail.title || "球队列表");

    clubTracks.forEach((t, idx) => {
      const slug = t.clips_slug;
      const active = slug === state.selectedSeqClub;
      const btn = node("button", `series-club-tab${active ? " active" : ""}`);
      btn.type = "button";
      btn.setAttribute("role", "tab");
      btn.setAttribute("aria-selected", String(active));
      btn.title = `${String(idx + 1).padStart(2, "0")} ${t.club} · ${t.song_title || ""}${t.sequence_role ? `（${t.sequence_role}）` : ""}`;
      btn.append(
        node("span", "series-club-tab-idx", String(idx + 1).padStart(2, "0")),
        node("span", "series-club-tab-name", t.club),
      );
      if (t.skip_remix) {
        btn.append(node("span", "series-club-tab-badge", "原片"));
      }
      btn.addEventListener("click", () => {
        if (state.selectedSeqClub === slug) return;
        if (state.seqCleanup) { state.seqCleanup(); state.seqCleanup = null; }
        state.selectedSeqClub = slug;
        state.blueprintView = "club";
        if (!t.skip_remix) {
          loadEditPlan(detail.id, slug);
        }
        renderMain();
      });
      tabList.append(btn);
    });

    const tabActions = node("div", "series-club-tabs-actions");
    const refreshBtn = node("button", "btn mini series-club-refresh", "刷新");
    refreshBtn.type = "button";
    refreshBtn.title = "刷新当前专题、时间轴与设计文档";
    refreshBtn.addEventListener("click", () => {
      state.blueprint = null;
      state.editPlan = null;
      loadSeriesDetail(detail.id, true);
    });
    tabActions.append(refreshBtn);
    tabRow.append(tabList, tabActions);

    const body = node("div", "series-body");
    main.append(tabRow, body);

    renderClubWorkspace(body, detail, clubTracks);
  }

  async function loadBlueprint(seriesId) {
    state.blueprintLoading = true;
    state.blueprintError = null;
    try {
      const resp = await fetch(`/api/series/${encodeURIComponent(seriesId)}/blueprint`, { cache: "no-store" });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      state.blueprint = await resp.json();
    } catch (err) {
      state.blueprintError = err.message;
    } finally {
      state.blueprintLoading = false;
      if (state.selectedSeriesId === seriesId && state.detail) {
        const bpSlot = main.querySelector(".series-blueprint-slot");
        const activeTrack = (state.detail.tracks || []).find(t => t.clips_slug === state.selectedSeqClub);
        if (bpSlot && activeTrack) {
          bpSlot.replaceChildren();
          renderBlueprintCard(bpSlot, activeTrack, state.detail, state._activeSeekFn || null);
        } else {
          renderMain();
        }
      }
    }
  }

  async function loadEditPlan(seriesId, clubSlug) {
    state.editPlanLoading = true;
    state.editPlanError = null;
    state.editPlan = null;
    try {
      const resp = await fetch(`/api/series/${encodeURIComponent(seriesId)}/edit_plan/${encodeURIComponent(clubSlug)}`, { cache: "no-store" });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      state.editPlan = await resp.json();
    } catch (err) {
      state.editPlanError = err.message;
    } finally {
      state.editPlanLoading = false;
      if (state.selectedSeriesId === seriesId && state.selectedSeqClub === clubSlug) {
        renderMain();
      }
    }
  }

  async function rebuildEditPlan(seriesId, clubSlug) {
    state.editPlanLoading = true;
    state.editPlanError = null;
    renderMain();
    try {
      const resp = await fetch(`/api/series/${encodeURIComponent(seriesId)}/edit_plan/${encodeURIComponent(clubSlug)}/rebuild`, { method: "POST" });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      state.editPlan = await resp.json();
    } catch (err) {
      state.editPlanError = err.message;
    } finally {
      state.editPlanLoading = false;
      if (state.selectedSeriesId === seriesId && state.selectedSeqClub === clubSlug) {
        renderMain();
      }
    }
  }

  async function saveEditPlanSegments(seriesId, clubSlug, segments) {
    try {
      const resp = await fetch(`/api/series/${encodeURIComponent(seriesId)}/edit_plan/${encodeURIComponent(clubSlug)}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ segments }),
      });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      state.editPlan = await resp.json();
      renderMain();
    } catch (err) {
      alert(`保存时间轴失败：${err.message}`);
    }
  }

  function renderPassthroughCard(stageCol, track) {
    const seqSplit = node("div", "series-seq-split");
    const card = node("div", "series-card");
    const head = node("div", "series-card-head");
    const titleBox = node("div");
    titleBox.append(
      node("div", "series-card-title", `${track.club} · ${track.song_title || ""}`),
      node("div", "series-card-sub", `直用原生 4K 原片（不做任何二次剪切） · 全长 ${fmtTime(track.duration)} · 预览为 720p 无删减代理`),
    );
    const headRight = node("div", "series-head-actions");
    headRight.append(node("span", "series-chip ready_4k", "直用原片"));
    head.append(titleBox, headRight);
    card.append(head);
    const vUrl = track.passthrough_preview_url || track.preview_url || track.raw_url;
    let video = null;
    if (vUrl) {
      const stage = node("div", "stage series-seq-stage");
      stage.style.cursor = "default";
      video = document.createElement("video");
      video.className = "series-video";
      video.style.width = "100%";
      video.style.height = "100%";
      video.style.display = "block";
      video.controls = true;
      video.preload = "metadata";
      video.src = vUrl;
      const subBox = node("div", "sub-overlay");
      if (!state.seqShowSub) subBox.style.display = "none";
      stage.append(video, subBox);
      card.append(stage);

      let subResizeObs = null;
      if (track.ass_url && typeof parseAss === "function" && typeof SubRenderer === "function") {
        const subBtn = node("button", `btn mini${state.seqShowSub ? " primary" : ""}`, state.seqShowSub ? "字幕：开" : "字幕：关");
        subBtn.type = "button";
        subBtn.addEventListener("click", () => {
          state.seqShowSub = !state.seqShowSub;
          subBox.style.display = state.seqShowSub ? "" : "none";
          subBtn.classList.toggle("primary", state.seqShowSub);
          subBtn.textContent = state.seqShowSub ? "字幕：开" : "字幕：关";
        });
        headRight.prepend(subBtn);
        fetch(track.ass_url)
          .then(r => (r.ok ? r.text() : ""))
          .then(text => {
            if (!text || !stage.isConnected) return;
            const parsed = parseAss(text);
            const renderer = new SubRenderer(subBox, parsed);
            const fit = () => {
              if (stage.clientWidth > 0 && stage.clientHeight > 0) {
                renderer.layout(stage.clientWidth, stage.clientHeight, 16 / 9);
              }
            };
            subResizeObs = new ResizeObserver(fit);
            subResizeObs.observe(stage);
            fit();
            const updateSub = () => {
              if (!state.seqShowSub) return;
              const tSec = video.currentTime || 0;
              renderer.render(parsed.events.filter(x => tSec >= x.start && tSec < x.end));
            };
            video.addEventListener("timeupdate", updateSub);
            video.addEventListener("seeked", updateSub);
            updateSub();
          })
          .catch(() => {});
      }
      state.seqCleanup = () => {
        if (subResizeObs) subResizeObs.disconnect();
        video.pause();
        video.src = "";
      };
    } else {
      card.append(node("div", "empty", "暂未找到该曲目的原始视频文件"));
    }
    seqSplit.append(card);

    // Right-side creative study & clickable shot-breakdown panel for Bayern reference video
    if (track.clips_slug === "bayern_munich" || track.id === "bayern_anthem") {
      const jump = sec => {
        if (!video) return;
        video.currentTime = sec;
        video.play().catch(() => {});
      };
      const study = node("div", "series-card series-study-card");
      const sHead = node("div", "series-card-head");
      sHead.append(
        node("div", "series-card-title", "标杆原片剪辑拆解 · 10 队重构模板"),
        node("span", "series-chip preview_ready", "点时间码跳转"),
      );
      study.append(sHead);

      // KPI stats strip
      const kpis = node("div", "series-study-kpis");
      [
        ["119 镜", "总切镜数 (3:31)"],
        ["1.77s", "均值 / 1.68s 中位"],
        ["136.4", "BPM (1小节=1.76s)"],
        ["78.2%", "≤ 2.0s 短镜占比"],
        ["1.36s", "高潮峰值密度"],
      ].forEach(([val, lbl]) => {
        const box = node("div", "series-study-kpi");
        box.append(node("div", "series-study-kpi-val", val), node("div", "series-study-kpi-lbl", lbl));
        kpis.append(box);
      });
      study.append(kpis);

      const addSection = (title, bullets, cues = []) => {
        const sec = node("div", "series-study-sec");
        sec.append(node("div", "series-study-sec-title", title));
        for (const b of bullets) {
          sec.append(node("div", "series-study-bullet", b));
        }
        if (cues.length) {
          const row = node("div", "series-study-cues");
          for (const [secVal, label] of cues) {
            const btn = node("button", "series-study-cue", `${fmtTime(secVal)} ${label}`);
            btn.type = "button";
            btn.addEventListener("click", () => jump(secVal));
            row.append(btn);
          }
          sec.append(row);
        }
        study.append(sec);
      };

      addSection("1. 镜头密度 & 倒 U 型节拍曲线（1 小节 = 1 镜）", [
        "密度是普通初版的 4–5 倍：≤1s 占 27 镜、1–2s 占 66 镜、2–4s 占 21 镜，仅 1 镜 >6s。",
        "BPM ≈ 136.4，4/4 拍 1 小节正好 1.76s，切镜点高度吸附在小节 / 半小节（0.88s）拍点上。",
        "每 30s 曲线：开场 2.00s → 主歌 1.76s → 副歌1 1.67s → 高潮 1.36s → 副歌2 1.67s → 桥段 2.00s → 尾声 2.31s。",
      ], [[0, "静谧开场"], [60, "副歌1提速"], [90, "高潮1.36s/镜"], [180, "尾声放缓"]]);

      addSection("2. 黄金三拍：「失意痛哭 → 1.5s 暗场 → 绝杀救赎」", [
        "先放最大伤痛（2012 安联失点 + 小猪拉球衣捂脸痛哭 1.7s），再给 1.5s 暗场静默重置呼吸，随后踩副歌爆点直接接 2013 温布利绝杀救赎。",
        "其余 10 队均按此弧线设计（如切尔西 08→12、利物浦 18→19、曼城 21→23、皇马 12→14、米兰 05→07、PSG 20→25）。",
      ], [[96.5, "12年失点"], [98.2, "小猪捂脸哭"], [100.0, "1.5s暗场蓄力"], [101.5, "13年绝杀爆发"]]);

      addSection("3. 进球微切：1 粒球 = 4–6 个 1.6s 近景快切", [
        "拒绝播一整段 15 秒电视远景！罗本绝杀被拆成 6 个 1.6s 草皮平视 / 球门网后长焦微切：传球 → 突破 → 内切 → 起脚 → 球门后慢镜 → 张臂怒吼。",
        "几乎零高空直播远景，全程优先 Every Angle / 底线 / 球门后近景，情绪代入感极强。",
      ], [[101.5, "里贝里脚后跟"], [103.2, "罗本突破"], [106.4, "起脚瞬间"], [108.0, "球门网后慢镜"], [109.5, "张臂怒吼"]]);

      addSection("4. 内容选择 & 身份认同感 + 尾声 TIFO 大爆发", [
        "大量草皮底线仰拍 TIFO + 普通银发老球迷含泪合唱 + 领喊大喇叭 + 满屏围巾海；90 年代/早年胶片仅 1–1.8s 短闪。",
        "TIFO 不只放开头——最后 42 秒（2:41–3:23）连续甩出 6–7 个超级 TIFO + 焰火 + 围巾海，把荣耀交还给看台。",
      ], [[21, "早年胶片短闪"], [63, "老球迷含泪"], [152, "基米希×阿拉巴"], [161, "尾声TIFO爆发"], [176, "贝肯鲍尔TIFO"], [178, "大喇叭领喊"], [186, "三层巨幅TIFO"], [195, "满屏围巾海"]]);

      addSection("5. 城市地标 & 推拉运镜", [
        "开场后插入 1.5–2.5s 城市地标（慕尼黑奥林匹克塔）航拍，配合缓慢推近/拉远镜头（scale 1.0→1.08），把「俱乐部 = 这座城市」瞬间立住。",
        "进球微切与球迷氛围高频乒乓交替，每 1–2 秒都有新信息刺激；后续 7 座核心城市（伦敦/曼彻斯特/利物浦/马德里/巴塞罗那/米兰/巴黎）均配 4K 无水印地标推拉镜。",
      ], [[4, "安联静谧推镜"], [38, "奥林匹克塔"], [46, "经典BAY拼图"], [144, "暗夜红焰"]]);

      seqSplit.append(study);
    }

    stageCol.append(seqSplit);
    return video ? (sec => { video.currentTime = sec; video.play().catch(() => {}); }) : null;
  }

  // Safe DOM-based inline markdown renderer (bold, italic, code, clickable timestamps)
  function appendInlineMarkdown(parent, text, onSeek) {
    const tokenRe = /(`[^`]+`|\*\*[^*]+\*\*|\*[^*]+\*|\[[^\]]+\]\([^)]+\))/g;
    let last = 0;
    let m;
    while ((m = tokenRe.exec(text)) !== null) {
      if (m.index > last) {
        parent.append(document.createTextNode(text.slice(last, m.index)));
      }
      const tok = m[0];
      if (tok.startsWith("`") && tok.endsWith("`")) {
        const inner = tok.slice(1, -1);
        const tc = inner.match(/^(\d{1,2}):(\d{2})(?:\s*[–\-—~]\s*(\d{1,2}):(\d{2}))?$/);
        if (tc && typeof onSeek === "function") {
          const sec = Number(tc[1]) * 60 + Number(tc[2]);
          const btn = node("button", "series-bp-time", inner);
          btn.type = "button";
          btn.title = `点击跳转到 ${tc[1]}:${tc[2]}`;
          btn.addEventListener("click", () => onSeek(sec));
          parent.append(btn);
        } else {
          parent.append(node("code", "series-bp-code", inner));
        }
      } else if (tok.startsWith("**") && tok.endsWith("**")) {
        const strong = node("strong", "series-bp-strong");
        appendInlineMarkdown(strong, tok.slice(2, -2), onSeek);
        parent.append(strong);
      } else if (tok.startsWith("*") && tok.endsWith("*")) {
        const em = node("em", "series-bp-em");
        em.textContent = tok.slice(1, -1);
        parent.append(em);
      } else if (tok.startsWith("[")) {
        const lm = tok.match(/^\[([^\]]+)\]\(([^)]+)\)$/);
        if (lm) {
          parent.append(node("span", "series-bp-link-text", lm[1]));
        } else {
          parent.append(document.createTextNode(tok));
        }
      }
      last = tokenRe.lastIndex;
    }
    if (last < text.length) {
      parent.append(document.createTextNode(text.slice(last)));
    }
  }

  function renderBlueprintMarkdown(md, onSeek) {
    const frag = document.createDocumentFragment();
    const lines = String(md || "").split(/\r?\n/);
    let curList = null;
    let curSubList = null;
    let curSubSubList = null;
    const resetLists = () => { curList = null; curSubList = null; curSubSubList = null; };

    for (const raw of lines) {
      const trimmed = raw.trim();
      if (!trimmed || trimmed === "---") {
        resetLists();
        continue;
      }
      const bulletMatch = raw.match(/^(\s*)[-*]\s+(.+)$/);
      const numMatch = raw.match(/^(\s*)(\d+)\.\s+(.+)$/);
      if (bulletMatch || numMatch) {
        const indent = (bulletMatch ? bulletMatch[1] : numMatch[1]).length;
        const content = bulletMatch ? bulletMatch[2] : numMatch[3];
        const li = node("li", "series-bp-li");
        if (content.includes("⚡") || content.includes("黄金三拍")) {
          li.classList.add("is-arc");
        } else if (content.includes("🎤") || content.includes("现场版") || content.includes("现场合唱")) {
          li.classList.add("is-live");
        }
        if (numMatch && indent === 0) {
          li.classList.add("is-numbered");
          li.append(node("span", "series-bp-num", `${numMatch[2]}.`));
        }
        const span = node("span", "series-bp-li-text");
        appendInlineMarkdown(span, content, onSeek);
        li.append(span);

        if (indent === 0) {
          curSubList = null;
          curSubSubList = null;
          if (!curList) {
            curList = node("ul", "series-bp-list");
            frag.append(curList);
          }
          curList.append(li);
        } else if (indent <= 4) {
          curSubSubList = null;
          if (!curSubList) {
            curSubList = node("ul", "series-bp-sublist");
            if (curList && curList.lastElementChild) {
              curList.lastElementChild.append(curSubList);
            } else {
              frag.append(curSubList);
            }
          }
          curSubList.append(li);
        } else {
          if (!curSubSubList) {
            curSubSubList = node("ul", "series-bp-sublist depth-2");
            if (curSubList && curSubList.lastElementChild) {
              curSubList.lastElementChild.append(curSubSubList);
            } else {
              frag.append(curSubSubList);
            }
          }
          curSubSubList.append(li);
        }
        continue;
      }

      resetLists();
      if (trimmed.startsWith(">")) {
        const bq = node("div", "series-bp-quote");
        appendInlineMarkdown(bq, trimmed.replace(/^>\s?/, ""), onSeek);
        frag.append(bq);
      } else {
        const p = node("p", "series-bp-p");
        appendInlineMarkdown(p, trimmed, onSeek);
        frag.append(p);
      }
    }
    return frag;
  }

  function renderBlueprintCard(slot, track, detail, onSeek) {
    const card = node("div", "series-card series-blueprint-card");
    const head = node("div", "series-card-head");
    const titleBox = node("div");
    titleBox.append(node("div", "series-card-title", `设计文档 · ${track.club}`));

    const bp = state.blueprint;
    const clubBp = bp && bp.clubs ? bp.clubs[track.clips_slug] : null;
    if (clubBp && clubBp.chips && clubBp.chips.length && state.blueprintView === "club") {
      const chipsRow = node("div", "series-bp-chips");
      for (const ch of clubBp.chips) {
        const isMetric = /BPM|镜|\d+:\d+/.test(ch);
        chipsRow.append(node("span", `series-bp-chip${isMetric ? " metric" : ""}`, ch));
      }
      titleBox.append(chipsRow);
    }

    const viewBtns = node("div", "series-head-actions");
    const views = [
      { id: "club", label: "本队分镜" },
      ...(bp && bp.rules ? [{ id: "rules", label: "统一剪辑铁律" }] : []),
      ...(bp && bp.decisions ? [{ id: "decisions", label: "待确认项" }] : []),
    ];
    for (const v of views) {
      const b = node("button", `btn mini${state.blueprintView === v.id ? " primary" : ""}`, v.label);
      b.type = "button";
      b.addEventListener("click", () => {
        if (state.blueprintView === v.id) return;
        state.blueprintView = v.id;
        slot.replaceChildren();
        renderBlueprintCard(slot, track, detail, onSeek);
      });
      viewBtns.append(b);
    }
    head.append(titleBox, viewBtns);
    card.append(head);

    if (state.blueprintLoading && !bp) {
      card.append(node("div", "series-card-note", "正在加载设计文档…"));
    } else if (state.blueprintError && !bp) {
      card.append(node("div", "series-card-note", `加载设计文档失败：${state.blueprintError}`));
    } else if (!bp || !bp.available) {
      card.append(node("div", "series-card-note", "当前专题尚未关联逐首编排设计文档。"));
    } else {
      const body = node("div", "series-bp-body");
      if (state.blueprintView === "rules") {
        body.append(renderBlueprintMarkdown(bp.rules, null));
      } else if (state.blueprintView === "decisions") {
        body.append(renderBlueprintMarkdown(bp.decisions, null));
      } else if (clubBp && clubBp.markdown) {
        body.append(renderBlueprintMarkdown(clubBp.markdown, onSeek));
      } else {
        body.append(node("div", "series-card-note", `设计文档中暂未找到 ${track.club} 的分镜章节。`));
      }
      card.append(body);
      if (bp.doc_path) {
        card.append(node("div", "series-bp-foot", `源文件：${bp.doc_path}${onSeek && state.blueprintView === "club" ? " · 点击蓝色时间码可直达预览对应位置" : ""}`));
      }
    }

    slot.append(card);
  }

  function renderClubWorkspace(container, detail, clubTracks) {
    const stageCol = node("div", "series-club-stage");
    container.append(stageCol);

    const activeTrack = clubTracks.find(t => t.clips_slug === state.selectedSeqClub) || clubTracks[0];
    if (!state.blueprint && !state.blueprintLoading && !state.blueprintError) {
      loadBlueprint(detail.id);
    }

    let seekFn = null;
    if (activeTrack && activeTrack.skip_remix) {
      seekFn = renderPassthroughCard(stageCol, activeTrack);
    } else if (state.editPlanLoading) {
      stageCol.append(node("div", "empty", "正在加载音画串联时间轴…"));
    } else if (state.editPlanError) {
      stageCol.append(node("div", "empty", `加载失败：${state.editPlanError}`));
    } else if (!state.editPlan || state.editPlan.club !== state.selectedSeqClub) {
      loadEditPlan(detail.id, state.selectedSeqClub);
      stageCol.append(node("div", "empty", "正在加载音画串联时间轴…"));
    } else {
      seekFn = renderSequencerSplit(stageCol, detail, state.editPlan);
    }

    state._activeSeekFn = seekFn;
    const bpSlot = node("div", "series-blueprint-slot");
    renderBlueprintCard(bpSlot, activeTrack, detail, seekFn);
    stageCol.append(bpSlot);
  }

  function renderSequencerSplit(stageCol, detail, plan) {

    const segments = plan.segments || [];
    const sections = plan.sections || [];
    const totalDur = Math.max(1, Number(plan.audio_duration || (segments.length ? segments[segments.length - 1].t_end : 60)));

    // Header card
    const card = node("div", "series-card");
    const head = node("div", "series-card-head");
    const titleBox = node("div");
    const liveInserts = plan.audio_inserts || [];
    const liveNote = liveInserts.length
      ? ` ｜ 🎤 含现场版：${liveInserts.map(x => `${fmtTime(x.start)}–${fmtTime(x.end)} ${x.label || "现场"}`).join("、")}`
      : "";
    const bpmNote = plan.bpm ? ` ｜ BPM ${plan.bpm}` : "";
    const avgNote = plan.avg_shot_sec ? ` ｜ 均 ${plan.avg_shot_sec}s/镜` : "";
    titleBox.append(
      node("div", "series-card-title", `${plan.club_name || plan.club} · ${plan.song_title || "音画串联预览"}`),
      node("div", "series-card-note",
        `零合并实时预览 ｜ ${fmtTime(totalDur)} ｜ ${segments.length} 镜${avgNote}${bpmNote} ｜ 池 ${plan.active_clip_pool || 0}${liveNote}`),
    );
    const actions = node("div", "series-head-actions");
    const hudBtn = node("button", "btn mini", state.seqHideHud ? "显示角标" : "隐藏角标");
    hudBtn.type = "button";
    hudBtn.addEventListener("click", () => {
      state.seqHideHud = !state.seqHideHud;
      hud.classList.toggle("hidden", state.seqHideHud);
      hudBtn.textContent = state.seqHideHud ? "显示角标" : "隐藏角标";
    });
    actions.append(hudBtn);
    if (plan.ass_url) {
      const subBtn = node("button", `btn mini${state.seqShowSub ? " primary" : ""}`, state.seqShowSub ? "字幕：开" : "字幕：关");
      subBtn.type = "button";
      subBtn.addEventListener("click", () => {
        state.seqShowSub = !state.seqShowSub;
        subBox.style.display = state.seqShowSub ? "" : "none";
        subBtn.classList.toggle("primary", state.seqShowSub);
        subBtn.textContent = state.seqShowSub ? "字幕：开" : "字幕：关";
      });
      actions.append(subBtn);
    } else {
      actions.append(node("span", "series-chip pending", "暂无双语字幕"));
    }
    const rebuildBtn = node("button", "btn mini primary", "重排时间轴（跳过已淘汰）");
    rebuildBtn.type = "button";
    rebuildBtn.addEventListener("click", () => rebuildEditPlan(detail.id, plan.club));
    actions.append(rebuildBtn);
    head.append(titleBox, actions);
    card.append(head);

    // 4-part status bar placed ABOVE the video stage (never covers top ASS Note subtitles!)
    const hud = node("div", `series-seq-bar${state.seqHideHud ? " hidden" : ""}`);
    const hudPart = node("span", "series-seq-sec-pill mini hud-white", "前奏");
    const hudYear = node("span", "series-chip preview_ready series-seq-year", "");
    hudYear.style.display = "none";
    const hudBeat = node("span", "series-beat-tag tifo", "—");
    const hudTime = node("code", "series-chapter-time series-seq-bar-time", "—");
    const hudDesc = node("span", "series-seq-bar-desc", "点击下方播放键开始预览");
    hud.append(hudPart, hudYear, hudBeat, hudTime, hudDesc);
    card.append(hud);

    // Double-buffered A/B video stage (100% unobstructed)
    const stage = node("div", "stage series-seq-stage");
    const makeBuf = () => {
      const v = document.createElement("video");
      v.className = "series-seq-vid";
      v.muted = true;
      v.playsInline = true;
      v.preload = "auto";
      return v;
    };
    const vidA = makeBuf();
    const vidB = makeBuf();
    vidA.classList.add("active");
    const subBox = node("div", "sub-overlay");
    if (!state.seqShowSub) subBox.style.display = "none";
    stage.append(vidA, vidB, subBox);
    card.append(stage);

    // Audio master player
    const audio = document.createElement("audio");
    audio.className = "series-seq-audio";
    audio.controls = true;
    audio.preload = "auto";
    if (plan.audio_url) audio.src = plan.audio_url;
    card.append(audio);

    // Optional live ASS subtitle overlay (uses stage dimensions, driven by audio clock)
    let subRenderer = null;
    let subAss = null;
    let subResizeObs = null;
    const renderSubAt = tSec => {
      if (!subRenderer || !subAss || !state.seqShowSub) return;
      subRenderer.render(subAss.events.filter(x => tSec >= x.start && tSec < x.end));
    };
    if (plan.ass_url && typeof parseAss === "function" && typeof SubRenderer === "function") {
      fetch(plan.ass_url)
        .then(r => (r.ok ? r.text() : ""))
        .then(text => {
          if (!text || !stage.isConnected) return;
          subAss = parseAss(text);
          subRenderer = new SubRenderer(subBox, subAss);
          const fitSub = () => {
            if (stage.clientWidth > 0 && stage.clientHeight > 0) {
              subRenderer.layout(stage.clientWidth, stage.clientHeight, 16 / 9);
            }
          };
          subResizeObs = new ResizeObserver(fitSub);
          subResizeObs.observe(stage);
          fitSub();
          renderSubAt(audio.currentTime || 0);
        })
        .catch(() => {});
    }

    // Two-track horizontal timeline + RMS waveform
    const tlWrap = node("div", "series-seq-timeline");
    const needle = node("div", "series-seq-needle");
    const secTrack = node("div", "series-seq-track-sections");
    const rms = plan.rms || [];
    if (rms.length > 4) {
      const wf = document.createElementNS("http://www.w3.org/2000/svg", "svg");
      wf.setAttribute("viewBox", `0 0 ${rms.length} 28`);
      wf.setAttribute("preserveAspectRatio", "none");
      wf.classList.add("series-seq-wave");
      const pts = [`0,28`];
      rms.forEach((v, i) => pts.push(`${i},${(28 - Math.max(2, v * 26)).toFixed(1)}`));
      pts.push(`${rms.length},28`);
      const poly = document.createElementNS("http://www.w3.org/2000/svg", "polygon");
      poly.setAttribute("points", pts.join(" "));
      wf.appendChild(poly);
      secTrack.append(wf);
    }
    const secEls = [];
    for (const sec of sections) {
      const leftPct = (sec.start / totalDur) * 100;
      const wPct = Math.max(1, ((sec.end - sec.start) / totalDur) * 100);
      const el = node("button", `series-seq-sec ${sec.kind}`, sec.label);
      el.type = "button";
      el.style.left = `${leftPct}%`;
      el.style.width = `${wPct}%`;
      el.title = `${sec.label} (${fmtTime(sec.start)}–${fmtTime(sec.end)})`;
      el.addEventListener("click", () => {
        audio.currentTime = Number(sec.start || 0);
        sync(true);
        audio.play().catch(() => {});
      });
      secTrack.append(el);
      secEls.push({ sec, el });
    }

    const segTrack = node("div", "series-seq-track-segments");
    const segBlockEls = [];
    segments.forEach((seg, idx) => {
      const leftPct = (seg.t_start / totalDur) * 100;
      const wPct = Math.max(0.4, ((seg.t_end - seg.t_start) / totalDur) * 100);
      const bm = BEAT_META[seg.beat] || { label: seg.beat, cls: "other" };
      const el = node("button", `series-seq-seg ${bm.cls}`);
      el.type = "button";
      el.style.left = `${leftPct}%`;
      el.style.width = `${wPct}%`;
      el.title = `#${idx + 1} [${bm.label}] ${fmtTime(seg.t_start)}–${fmtTime(seg.t_end)} (${seg.dur}s) ${seg.desc}`;
      el.addEventListener("click", () => {
        audio.currentTime = Number(seg.t_start || 0) + 0.02;
        sync(true);
        audio.play().catch(() => {});
      });
      segTrack.append(el);
      segBlockEls.push(el);
    });
    tlWrap.append(secTrack, segTrack);

    // Audio-source track lane(s): 1 row when single source, 2 rows when mixing a second (e.g. live) source
    const sortedIns = [...liveInserts]
      .map(x => ({ ...x, start: Number(x.start || 0), end: Number(x.end || 0) }))
      .filter(x => x.end > x.start)
      .sort((a, b) => a.start - b.start);
    const primVid = plan.primary_audio_vid ? ` (${plan.primary_audio_vid})` : "";
    const customTracks = Array.isArray(plan.audio_tracks) && plan.audio_tracks.length ? plan.audio_tracks : null;

    const addAudioRow = (rowCls, rowLabel, spans) => {
      const lane = node("div", `series-seq-track-audio ${rowCls}`);
      const tag = node("span", "series-seq-audio-tag", rowLabel);
      tag.title = rowLabel;
      lane.append(tag);
      const trackArea = node("div", "series-seq-audio-area");
      for (const sp of spans) {
        const lp = (Math.max(0, sp.start) / totalDur) * 100;
        const wp = Math.max(1.2, ((Math.min(totalDur, sp.end) - Math.max(0, sp.start)) / totalDur) * 100);
        const pill = node("button", `series-seq-audio-band ${sp.cls || rowCls}`, sp.label || rowLabel);
        pill.type = "button";
        pill.style.left = `${lp}%`;
        pill.style.width = `${wp}%`;
        pill.title = `点击跳转：${sp.label || rowLabel} (${fmtTime(sp.start)}–${fmtTime(sp.end)})`;
        pill.addEventListener("click", () => {
          audio.currentTime = Number(sp.start || 0);
          sync(true);
          audio.play().catch(() => {});
        });
        trackArea.append(pill);
      }
      lane.append(trackArea);
      tlWrap.append(lane);
    };

    if (customTracks) {
      // Group custom spans by source_id (preserving order)
      const groups = new Map();
      for (const ct of customTracks) {
        const sid = ct.source_id || "primary";
        if (!groups.has(sid)) groups.set(sid, { rowLabel: ct.row_label || sid, cls: ct.cls || "primary", spans: [] });
        groups.get(sid).spans.push(ct);
      }
      for (const g of groups.values()) addAudioRow(g.cls, g.rowLabel, g.spans);
    } else if (sortedIns.length) {
      // Compute primary complement spans around inserts
      const primSpans = [];
      let cur = 0;
      for (const ins of sortedIns) {
        if (ins.start - cur > 0.5) primSpans.push({ start: cur, end: ins.start, label: `原版主声源${primVid}`, cls: "primary" });
        cur = Math.max(cur, ins.end);
      }
      if (totalDur - cur > 0.5) primSpans.push({ start: cur, end: totalDur, label: `原版主声源${primVid}`, cls: "primary" });
      addAudioRow("primary", "声源 1 · 原版", primSpans);
      const liveSpans = sortedIns.map(ins => ({
        start: ins.start,
        end: ins.end,
        label: `🎤 ${ins.label || "现场版"}${ins.source_vid ? ` (${ins.source_vid})` : ""}`,
        cls: "live",
      }));
      addAudioRow("live", "声源 2 · 现场", liveSpans);
    } else {
      addAudioRow("primary", "声源 1 · 原版", [{ start: 0, end: totalDur, label: `🎵 原版主声源${primVid}`, cls: "primary" }]);
    }

    tlWrap.append(needle);
    card.append(tlWrap);

    const seqSplit = node("div", "series-seq-split");
    seqSplit.append(card);
    stageCol.append(seqSplit);

    // Compact editable segment list (4 aligned columns: 歌曲部分 | 标签 | 时间 | 介绍 | 操作)
    const listCard = node("div", "series-card");
    listCard.append(node("div", "series-card-title", `镜头编排清单（${segments.length} 段 · 开场(航拍+TIFO+球迷+出场) → 【进球 ↔ 名场面/球迷】 → 末尾）`));
    const segListHead = node("div", "series-seq-row series-seq-row-head");
    segListHead.append(
      node("div", "series-seq-col-part", "歌曲部分"),
      node("div", "series-seq-col-tags", "标签"),
      node("div", "series-seq-col-time", "时间"),
      node("div", "series-seq-col-desc", "年月 · 比赛 · 分钟 · 人物 · 事件"),
      node("div", "series-seq-col-ops", "操作"),
    );
    listCard.append(segListHead);
    const segList = node("div", "series-seq-list");
    const rowEls = [];
    segments.forEach((seg, idx) => {
      const row = node("div", "series-seq-row");
      const bm = BEAT_META[seg.beat] || { label: seg.beat, cls: "other" };
      const secObj = sections.find(s => s.id === seg.section);
      const secKind = secObj ? secObj.kind : (seg.section_kind || "chorus");
      const secLbl = secObj ? secObj.label.split("·")[0].trim() : secKind;

      const jumpHere = () => {
        audio.currentTime = Number(seg.t_start || 0) + 0.02;
        sync(true);
        audio.play().catch(() => {});
      };

      const colPart = node("div", "series-seq-col-part");
      colPart.append(
        node("span", "series-track-idx", String(idx + 1).padStart(2, "0")),
        node("span", `series-seq-sec-pill mini ${secKind}`, secLbl),
      );
      if (seg.live_audio_label) {
        const lb = node("span", "series-seq-live-dot", "现场");
        lb.title = seg.live_audio_label;
        colPart.append(lb);
      }
      colPart.addEventListener("click", jumpHere);

      const colTags = node("div", "series-seq-col-tags");
      if (seg.unit_label) {
        colTags.append(node("span", `series-seq-unit ${seg.role || "moment"}`, seg.unit_label));
      } else {
        colTags.append(node("span", `series-beat-tag ${bm.cls}`, bm.label));
      }
      colTags.title = `${seg.unit_label || ""} ${bm.label}`.trim();
      colTags.addEventListener("click", jumpHere);

      const colTime = node("div", "series-seq-col-time");
      colTime.append(node("code", "series-chapter-time", `${fmtTime(seg.t_start)}–${fmtTime(seg.t_end)}`));
      colTime.title = `时长 ${seg.dur}s`;
      colTime.addEventListener("click", jumpHere);

      const colDesc = node("div", "series-seq-col-desc");
      colDesc.title = seg.desc || "";
      if (seg.date_ym || seg.match_name || seg.minute || seg.people || seg.event) {
        if (seg.date_ym) colDesc.append(node("span", "series-tag-meta ym", seg.date_ym));
        if (seg.match_name) colDesc.append(node("span", "series-tag-meta match", seg.match_name));
        if (seg.minute) colDesc.append(node("span", "series-tag-meta minute", seg.minute));
        if (seg.people) colDesc.append(node("span", "series-tag-meta people", seg.people));
        if (seg.event) colDesc.append(node("span", "series-tag-meta event", seg.event));
      } else {
        colDesc.append(node("span", "series-seq-row-desc", seg.desc));
      }
      colDesc.addEventListener("click", jumpHere);
      const btns = node("div", "series-seq-row-btns");
      const mkBtn = (txt, title, fn, disabled = false) => {
        const b = node("button", "btn mini", txt);
        b.type = "button";
        b.title = title;
        b.disabled = disabled;
        b.addEventListener("click", fn);
        return b;
      };
      const cloneSegs = () => segments.map(({ url, ...rest }) => ({ ...rest }));
      btns.append(
        mkBtn("↑", "上移", () => {
          const arr = cloneSegs();
          [arr[idx - 1], arr[idx]] = [arr[idx], arr[idx - 1]];
          saveEditPlanSegments(detail.id, plan.club, arr);
        }, idx === 0),
        mkBtn("↓", "下移", () => {
          const arr = cloneSegs();
          [arr[idx], arr[idx + 1]] = [arr[idx + 1], arr[idx]];
          saveEditPlanSegments(detail.id, plan.club, arr);
        }, idx === segments.length - 1),
        mkBtn("−1s", "缩短 1 秒", () => {
          const arr = cloneSegs();
          arr[idx].dur = Math.max(1.2, Number(arr[idx].dur) - 1);
          saveEditPlanSegments(detail.id, plan.club, arr);
        }),
        mkBtn("+1s", "延长 1 秒", () => {
          const arr = cloneSegs();
          arr[idx].dur = Number(arr[idx].dur) + 1;
          saveEditPlanSegments(detail.id, plan.club, arr);
        }),
        mkBtn("×", "从此时间轴移除（不删原切片）", () => {
          const arr = cloneSegs();
          arr.splice(idx, 1);
          saveEditPlanSegments(detail.id, plan.club, arr);
        }),
      );
      row.append(colPart, colTags, colTime, colDesc, btns);
      segList.append(row);
      rowEls.push(row);
    });
    listCard.append(segList);
    seqSplit.append(listCard);

    // Double-buffer playback engine (zero seek-thrashing, GPU-composited playhead)
    let front = vidA;
    let back = vidB;
    let curIdx = -1;
    let rafId = null;
    let lastSeekMs = 0;
    let lastSyncCheckMs = 0;
    let lastPlayAttemptMs = 0;

    const loadInto = (v, seg, seekSec, autoPlay) => {
      const target = Math.max(0, Number(seekSec || 0));
      const rate = Number(seg.rate || 1.0);
      v.defaultPlaybackRate = rate;
      v.playbackRate = rate;
      const sameUrl = v.dataset.clipUrl === seg.url;
      if (!sameUrl) {
        v.dataset.clipUrl = seg.url;
        v.src = seg.url;
        const onReady = () => {
          v.removeEventListener("canplay", onReady);
          v.removeEventListener("loadedmetadata", onReady);
          if (v.dataset.clipUrl !== seg.url) return;
          if (target > 0.25) {
            try { v.currentTime = Math.min(target, Math.max(0, (v.duration || 999) - 0.15)); } catch {}
            lastSeekMs = performance.now();
          }
          if (v === front && !audio.paused && v.paused) {
            v.play().catch(() => {});
          }
        };
        v.addEventListener("loadedmetadata", onReady, { once: true });
        v.addEventListener("canplay", onReady, { once: true });
        v.load();
      } else {
        const clamped = Math.min(target, Math.max(0, (v.duration || 999) - 0.15));
        if (!v.seeking && v.readyState >= 1 && Math.abs((v.currentTime || 0) - clamped) > 0.6) {
          try { v.currentTime = clamped; } catch {}
          lastSeekMs = performance.now();
        }
        if (autoPlay && v === front && !audio.paused && v.paused && v.readyState >= 2) {
          v.play().catch(() => {});
        }
      }
    };

    const sync = (force = false) => {
      if (!segments.length) return;
      const now = performance.now();
      const t = audio.currentTime || 0;
      // GPU-composited playhead (no layout thrash)
      const pct = Math.min(100, Math.max(0, (t / totalDur) * 100));
      needle.style.left = `${pct}%`;

      if (!force && now - lastSyncCheckMs < 80) return;
      lastSyncCheckMs = now;
      renderSubAt(t);

      let idx = segments.findIndex(s => t >= s.t_start && t < s.t_end);
      if (idx === -1) idx = t >= segments[segments.length - 1].t_end ? segments.length - 1 : 0;
      const seg = segments[idx];
      const segRate = Number(seg.rate || 1.0);
      const segOffset = Math.max(0, t - seg.t_start);
      const targetT = Number(seg.in || 0) + segOffset * segRate;

      if (idx !== curIdx) {
        const oldIdx = curIdx;
        curIdx = idx;
        if (oldIdx !== -1) {
          const tmp = front;
          front = back;
          back = tmp;
        }
        if (!seg.url || seg.beat === "blackout") {
          front.classList.remove("active");
          back.classList.remove("active");
          front.pause();
          back.pause();
        } else {
          // Only seek into the new clip if user jumped mid-segment or clip has nonzero `in`
          const startAt = (force || segOffset > 0.45) ? targetT : Number(seg.in || 0);
          loadInto(front, seg, startAt, !audio.paused);
          // Keep previous frame visible briefly until new buffer decodes a frame (zero black flash)
          const expectedRevealIdx = idx;
          const incoming = front;
          const outgoing = back;
          const reveal = () => {
            if (curIdx !== expectedRevealIdx) return;
            incoming.classList.add("active");
            outgoing.classList.remove("active");
            outgoing.pause();
          };
          if (incoming.readyState >= 2 && !incoming.seeking) {
            reveal();
          } else {
            incoming.addEventListener("loadeddata", reveal, { once: true });
            incoming.addEventListener("seeked", reveal, { once: true });
            setTimeout(reveal, 150);
          }
        }

        // Preload next segment into hidden buffer quickly for 1.2-1.8s micro-cuts
        const nxt = segments[idx + 1];
        if (nxt && nxt.url) {
          const expectedIdx = idx;
          setTimeout(() => {
            if (curIdx === expectedIdx && stage.isConnected) {
              loadInto(back, nxt, Number(nxt.in || 0), false);
            }
          }, 80);
        }

        // Update 4-part status bar above video & active highlights
        const secObj = sections.find(s => t >= s.start && t < s.end) || sections[sections.length - 1];
        if (secObj) {
          hudPart.textContent = (secObj.label || secObj.kind || "").split("·")[0].trim();
        }
        if (seg.year_label) {
          hudYear.textContent = seg.year_label;
          hudYear.style.display = "";
        } else {
          hudYear.style.display = "none";
        }
        const bm = BEAT_META[seg.beat] || { label: seg.beat, cls: "other" };
        hudBeat.textContent = seg.unit_label ? `${seg.unit_label} · ${bm.label}` : bm.label;
        hudBeat.className = `series-beat-tag ${bm.cls}`;
        hudTime.textContent = `${idx + 1}/${segments.length} · ${fmtTime(seg.t_start)}–${fmtTime(seg.t_end)} (${seg.dur}s)`;
        hudDesc.textContent = seg.desc;
        hudDesc.title = seg.desc;
        if (oldIdx >= 0 && segBlockEls[oldIdx]) segBlockEls[oldIdx].classList.remove("active");
        if (segBlockEls[idx]) segBlockEls[idx].classList.add("active");
        if (oldIdx >= 0 && rowEls[oldIdx]) rowEls[oldIdx].classList.remove("active");
        if (rowEls[idx]) {
          rowEls[idx].classList.add("active");
          rowEls[idx].scrollIntoView({ block: "nearest", behavior: "smooth" });
        }
      } else if (seg.url && seg.beat !== "blackout") {
        // Never seek-thrash while decoding/seeking; only resync on explicit scrub (force)
        // or huge (>2.5s) drift after cooldown
        const maxT = Math.max(0, (front.duration || 999) - 0.15);
        const clamped = Math.min(targetT, maxT);
        const drift = Math.abs((front.currentTime || 0) - clamped);
        if (
          !front.seeking &&
          front.readyState >= 2 &&
          ((force && drift > 0.35) || (drift > 2.5 && now - lastSeekMs > 2500))
        ) {
          try { front.currentTime = clamped; } catch {}
          lastSeekMs = now;
        }
        if (!audio.paused && front.paused && !front.seeking && front.readyState >= 2 && now - lastPlayAttemptMs > 400) {
          lastPlayAttemptMs = now;
          front.play().catch(() => {});
        }
      }
    };

    const tick = () => {
      sync(false);
      if (!audio.paused && !audio.ended) {
        rafId = requestAnimationFrame(tick);
      }
    };

    audio.addEventListener("play", () => {
      sync(true);
      if (front.readyState >= 2) front.play().catch(() => {});
      cancelAnimationFrame(rafId);
      rafId = requestAnimationFrame(tick);
    });
    audio.addEventListener("pause", () => {
      cancelAnimationFrame(rafId);
      front.pause();
      back.pause();
    });
    audio.addEventListener("seeked", () => sync(true));
    audio.addEventListener("ended", () => {
      cancelAnimationFrame(rafId);
      front.pause();
      back.pause();
    });

    // Click video stage to toggle play/pause
    stage.addEventListener("click", () => {
      if (audio.paused) audio.play().catch(() => {});
      else audio.pause();
    });

    // Preload initial frame + segment 1 immediately
    if (segments[0]) {
      sync(true);
    }

    state.seqCleanup = () => {
      cancelAnimationFrame(rafId);
      if (subResizeObs) subResizeObs.disconnect();
      audio.pause();
      vidA.pause();
      vidB.pause();
      audio.src = "";
      vidA.src = "";
      vidB.src = "";
    };

    return sec => {
      audio.currentTime = Math.max(0, Number(sec || 0)) + 0.02;
      sync(true);
      audio.play().catch(() => {});
    };
  }

  async function loadSeriesList() {
    try {
      const resp = await fetch("/api/series", { cache: "no-store" });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const data = await resp.json();
      state.seriesList = data.series || [];
      if (!state.selectedSeriesId && state.seriesList.length) {
        state.selectedSeriesId = state.seriesList[0].id;
      }
      renderSidebar();
      if (state.selectedSeriesId) {
        await loadSeriesDetail(state.selectedSeriesId);
      } else {
        main.replaceChildren(node("div", "empty", "暂无系列专题"));
      }
    } catch (err) {
      main.replaceChildren(node("div", "empty", `加载系列专题失败：${err.message}`));
    }
  }

  async function loadSeriesDetail(seriesId, silent = false) {
    renderSidebar();
    if (!silent) main.replaceChildren(node("div", "empty", "正在加载专题详情…"));
    try {
      const resp = await fetch(`/api/series/${encodeURIComponent(seriesId)}`, { cache: "no-store" });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      state.detail = await resp.json();
      const tracks = (state.detail.tracks || []).filter(tr => tr.clips_slug);
      if (!state.selectedSeqClub || !tracks.some(tr => tr.clips_slug === state.selectedSeqClub)) {
        state.selectedSeqClub = tracks[0] ? tracks[0].clips_slug : null;
      }
      if (state.selectedSeqClub) {
        const cur = tracks.find(tr => tr.clips_slug === state.selectedSeqClub);
        if (cur && !cur.skip_remix && (!state.editPlan || state.editPlan.club !== state.selectedSeqClub)) {
          loadEditPlan(seriesId, state.selectedSeqClub);
        }
      }
      loadBlueprint(seriesId);
      renderMain();
    } catch (err) {
      main.replaceChildren(node("div", "empty", `加载专题详情失败：${err.message}`));
    }
  }


  document.addEventListener("flowchange", event => {
    if (event.detail && event.detail.flow === "series") {
      if (!state.loaded) {
        state.loaded = true;
        loadSeriesList();
      } else if (state.selectedSeriesId) {
        loadSeriesDetail(state.selectedSeriesId, true);
      }
    }
  });
})();
