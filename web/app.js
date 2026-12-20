// adele 审核页：纯 JS，无构建（结构拷自 SubDub web/app.js）。
// 路由 #/<场次>（总览）、#/<场次>/<歌>[@秒]（单曲审核）
"use strict";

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
const fmt = (t) => {
  if (t == null) return "–";
  const m = Math.floor(t / 60), s = t - m * 60;
  return `${m}:${s.toFixed(1).padStart(4, "0")}`;
};
const hms = (t) => {
  if (t == null) return "–";
  const H = Math.floor(t / 3600), m = Math.floor((t % 3600) / 60), s = t % 60;
  return `${H}:${String(m).padStart(2, "0")}:${s.toFixed(1).padStart(4, "0")}`;
};
const formatYoutubeViews = value => {
  const match = String(value ?? "").match(/([\d,.]+)\s*(billion|million|thousand)?\s*views?/i);
  if (!match) return value;
  const units = {billion: 1e9, million: 1e6, thousand: 1e3};
  const unit = match[2]?.toLowerCase();
  const count = Number(match[1].replaceAll(",", "")) * (units[unit] || 1);
  return (unit ? "约 " : "") + new Intl.NumberFormat("zh-CN", {notation:"compact", maximumFractionDigits:2}).format(count);
};
const api = async (p, body) => {
  const r = await fetch(p, body === undefined ? undefined
    : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  if (!r.ok) {
    let msg = `${r.status}`;
    try { msg = (await r.json()).detail || msg; } catch (e) { /* 不是 JSON */ }
    throw new Error(msg);
  }
  return r.json();
};

const REVIEW = { pending: ["待审", "gray"], approved: ["已通过", "ok"], rejected: ["已打回", "bad"], stale: ["通过后有改动", "warn"] };
const STAGE = { new: "未开始", lyrics: "只有歌词", located: "已定位", refined: "字幕已出", packaged: "可审核", hd_done: "高清已出" };
const SHOT = { closeup: "特写", half: "半身", full: "全身", scene: "氛围 / 舞台", cover: "补充" };

const state = { concerts: [], concert: null, song: null, cleanup: [] };

// 页面级 tab 保留工作流视图，切回时继续当前场次和歌曲。
const flowTabs = [...document.querySelectorAll("[data-flow]")];
const musicFrame = $("#music-flow iframe");
function selectFlow(flow, remember = true) {
  if (remember) {
    const url = new URL(location.href);
    url.searchParams.set("flow", flow);
    history.replaceState(history.state, "", url);
  }
  for (const tab of flowTabs) {
    const active = tab.dataset.flow === flow;
    tab.setAttribute("aria-selected", String(active));
    tab.tabIndex = active ? 0 : -1;
    document.getElementById(tab.getAttribute("aria-controls")).hidden = !active;
  }
  if (flow !== "workflow") document.querySelectorAll("#app video, #app audio").forEach(media => media.pause());
  if (flow !== "series") document.querySelectorAll("#series-flow video, #series-flow audio").forEach(media => media.pause());
  if (flow === "music" && !musicFrame.hasAttribute("src")) musicFrame.src = musicFrame.dataset.src;
  if (flow !== "music" && musicFrame.hasAttribute("src")) {
    musicFrame.contentWindow.postMessage("pause-music-preview", new URL(musicFrame.src).origin);
  }
  document.dispatchEvent(new CustomEvent("flowchange", { detail: { flow } }));
}
for (const tab of flowTabs) {
  tab.addEventListener("click", () => selectFlow(tab.dataset.flow));
  tab.addEventListener("keydown", event => {
    if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
    event.preventDefault();
    const index = event.key === "Home" ? 0 : event.key === "End" ? flowTabs.length - 1
      : (flowTabs.indexOf(tab) + (event.key === "ArrowRight" ? 1 : -1) + flowTabs.length) % flowTabs.length;
    selectFlow(flowTabs[index].dataset.flow);
    flowTabs[index].focus();
  });
}

{
  const requested = new URLSearchParams(location.search).get("flow");
  const hasFlow = flowTabs.some(tab => tab.dataset.flow === requested);
  const initial = hasFlow ? requested : (location.hash && location.hash !== "#/" ? "workflow" : "music");
  selectFlow(initial, false);
  if (initial === "selection" || initial === "cover-ab" || initial === "discovery" || initial === "billboard" || initial === "series") {
    document.addEventListener("DOMContentLoaded", () => selectFlow(initial, false));
  }
}

// ---------------------------------------------------------------- sidebar (delegated to web/nav-tree.js)

const isCurrentBatchSong = song => Boolean(song.current_batch || song.selection_preview);

function renderNavigation(route) {
  if (window.NavTree) window.NavTree.render(route);
}

function renderSidebar(route) {
  if (!window.NavTree) return;
  window.NavTree.render(route);
  window.NavTree.renderSongs(route, state.concert, complianceBadge, complianceRiskChips);
}

if (window.NavTree) {
  window.NavTree.bindControls(scope => {
    const route = parseRoute();
    if (scope === "songs") window.NavTree.renderSongs(route, state.concert, complianceBadge, complianceRiskChips);
    else renderNavigation(route);
  });
}

const COMPLIANCE_META = {
  pass: { label: "安全", title: "AI 合规审核通过（低风险）" },
  review: { label: "中风险", title: "AI 合规检测到风险点，已拦截待洗稿或调整" },
  block: { label: "高危拦截", title: "AI 合规高危拦截：存在显著违规风险，禁止精校与投稿" },
  unchecked: { label: "未审", title: "尚未运行 AI 合规审核" },
};

function complianceShieldSvg(level) {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("viewBox", "0 0 16 16");
  svg.setAttribute("class", "compliance-shield-svg");
  svg.setAttribute("aria-hidden", "true");
  const shield = document.createElementNS(ns, "path");
  shield.setAttribute("d", "M8 1.2L2.2 3.5v4.1c0 3.7 2.5 6.4 5.8 7.2 3.3-.8 5.8-3.5 5.8-7.2V3.5L8 1.2z");
  shield.setAttribute("fill", "currentColor");
  shield.setAttribute("fill-opacity", "0.18");
  shield.setAttribute("stroke", "currentColor");
  shield.setAttribute("stroke-width", "1.35");
  svg.appendChild(shield);
  const glyph = document.createElementNS(ns, "path");
  glyph.setAttribute("stroke", "currentColor");
  glyph.setAttribute("stroke-width", "1.6");
  glyph.setAttribute("stroke-linecap", "round");
  glyph.setAttribute("stroke-linejoin", "round");
  glyph.setAttribute("fill", "none");
  if (level === "pass") {
    glyph.setAttribute("d", "M5.2 8.2l1.9 1.9 3.8-4.1");
  } else if (level === "block") {
    glyph.setAttribute("d", "M5.6 5.6l4.8 4.8M10.4 5.6l-4.8 4.8");
  } else if (level === "review") {
    glyph.setAttribute("d", "M8 4.9v3.6M8 10.9h.01");
  } else {
    glyph.setAttribute("d", "M5.5 8h5");
  }
  svg.appendChild(glyph);
  return svg;
}

function complianceBadge(comp, { compact = false, showUnchecked = false } = {}) {
  const level = comp?.effective_level || comp?.level || "unchecked";
  if (level === "unchecked" && !showUnchecked) return null;
  const meta = COMPLIANCE_META[level] || COMPLIANCE_META.unchecked;
  const tooltip = [
    `AI 合规 · ${meta.label}：${comp?.summary || meta.title}`,
    ...(comp?.points || []).slice(0, 4),
  ].filter(Boolean).join("\n");
  return h("span", {
    class: `compliance-badge level-${level}` + (compact ? " compact" : ""),
    title: tooltip,
    "aria-label": meta.label,
  }, complianceShieldSvg(level), h("span", {}, meta.label));
}

function complianceRiskChips(comp, maxPoints = 2) {
  const lv = comp?.effective_level || comp?.level;
  if (!comp || !["review", "block"].includes(lv)) return null;
  const cats = comp.category_labels || [];
  const pts = (comp.points || []).slice(0, maxPoints);
  if (!cats.length && !pts.length && !comp.summary) return null;
  return h("div", { class: `compliance-risk-inline level-${lv}` },
    ...cats.map(cat => h("span", { class: "compliance-cat-chip" }, cat)),
    h("span", { class: "compliance-risk-text", title: (comp.points || [comp.summary]).join("\n") },
      pts.join(" · ") || comp.summary));
}

function renderCompliancePointText(text) {
  const parts = String(text || "").split(/(\[\d{2}:\d{2}\])/g);
  return parts.map(part => {
    const m = /^\[(\d{2}):(\d{2})\]$/.exec(part);
    if (!m) return part;
    const sec = Number(m[1]) * 60 + Number(m[2]);
    return h("button", {
      type: "button",
      class: "compliance-ts-btn",
      title: `点击跳转到 ${m[1]}:${m[2]} 播放`,
      onclick: () => {
        const v = state.activeReviewVideo || [...document.querySelectorAll("video")].find(el => !el.closest("[hidden]")) || document.querySelector("video");
        if (!v) return;
        v.currentTime = sec;
        v.scrollIntoView?.({ behavior: "smooth", block: "nearest" });
        v.play?.().catch(() => {});
      },
    }, `▶ ${m[1]}:${m[2]}`);
  });
}

function compliancePanel(song) {
  const comp = song.compliance;
  if (!comp) return null;
  const lv = comp.effective_level || comp.level || "unchecked";
  const meta = COMPLIANCE_META[lv] || COMPLIANCE_META.unchecked;
  const cats = (comp.category_labels || []).map(c => h("span", { class: "compliance-cat-chip" }, c));
  const pointsList = (comp.points || []).length
    ? h("ul", { class: "compliance-points" }, ...(comp.points || []).map(p => h("li", {}, ...renderCompliancePointText(p))))
    : null;
  const hint = comp.sanitize_hint
    ? h("div", { class: "compliance-hint" }, "处理建议：", comp.sanitize_hint)
    : null;
  const softenBadge = comp.softened
    ? h("span", {
        class: "compliance-soften-badge",
        title: `本曲已走合规委婉二次翻译（共柔化 ${comp.softened_lines || 0} 句敏感歌词）${comp.posting_sanitized ? "，投稿文案已严格过滤" : ""}`,
      }, `合规柔化译 · ${comp.softened_lines || 0}句`)
    : null;
  return h("div", { class: `compliance-card level-${lv}${comp.softened ? " is-softened" : ""}` },
    h("div", { class: "compliance-card-head" },
      complianceBadge(comp, { showUnchecked: true }),
      softenBadge,
      h("span", { class: "compliance-summary" }, ...renderCompliancePointText(comp.summary || meta.title)),
      ...cats),
    pointsList,
    hint);
}

function renderInfo(post = {}) {
  function duration(seconds) {
    if (!Number.isFinite(seconds)) return "";
    const total = Math.round(seconds);
    return total < 60 ? total + "秒" : Math.floor(total / 60) + "分" + (total % 60) + "秒";
  }
  const stageNames = {
    prepare_original_master: "母版制作（含插帧）",
    interpolate50to60_and_lossless_master: "插帧与母版制作",
    "bilibili-4k60_render_encode": "B站编码",
    "douyin-1080p60_render_encode": "抖音编码",
  };
  const states = {queued: "待制作", running: "制作中", ready: "已完成", failed: "失败"};
  return [
    ["成品制作机器", post.render_host],
    ["本次制作", post.current_executor && [post.current_executor, states[post.current_render_status]].filter(Boolean).join(" · ")],
    [post.current_render_status === "running" ? "已用时间（截至刷新）" : post.current_render_status === "failed" ? "失败尝试耗时" : "单首制作总耗时", duration(post.elapsed_seconds)],
    ...(post.timing_stages || []).filter(s => stageNames[s.stage]).map(s => [stageNames[s.stage], duration(s.seconds)]),
    ["副机成品回传", duration(post.return_seconds)],
    ["成品哈希校验", duration(post.checksum_seconds)],
    ["制作日志路径", post.current_render_log || post.production_log],
  ].filter(([, value]) => value);
}

async function refreshPosting(song, slug) {
  const latest = await api("/api/concerts/" + slug + "/songs/" + song.name + "/posting");
  if (state.song !== song) return;
  const bili = JSON.stringify(latest.bilibili, null, 2);
  const danmakuChanged = latest.bili_danmaku !== undefined
    && JSON.stringify(song.bili_danmaku ?? null) !== JSON.stringify(latest.bili_danmaku ?? null);
  if (song.bili_upload !== bili || danmakuChanged) {
    song.bili_upload = bili;
    if (latest.bili_danmaku !== undefined) song.bili_danmaku = latest.bili_danmaku;
    document.querySelectorAll(".bili-post-info").forEach(pane => pane.replaceWith(postPane(song)));
  }
  if (JSON.stringify(song.douyin_submission) !== JSON.stringify(latest.douyin)) {
    song.douyin_submission = latest.douyin;
    song.douyin_cover = latest.douyin.selected_cover;
    document.querySelectorAll(".douyin-pane").forEach(pane => pane.replaceWith(douyinPane(song)));
  }
}

function watchPosting(song, slug) {
  let refreshing = false;
  async function update() {
    if (document.hidden || refreshing || state.song !== song) return;
    refreshing = true;
    try { await refreshPosting(song, slug); }
    catch (error) {
      console.warn("投稿资料同步失败", error);
      if (state.song === song && song.selection_preview && song.bili_upload === undefined && !song.postingError) {
        song.postingError = true;
        document.querySelectorAll(".bili-post-info, .douyin-pane").forEach(pane =>
          pane.replaceWith(pane.classList.contains("bili-post-info") ? postPane(song) : douyinPane(song)));
      }
    } finally { refreshing = false; }
  }
  const timer = setInterval(update, 10000);
  state.cleanup.push(() => clearInterval(timer));
  if (song.selection_preview) void update();
}

function pendingPosting(song, className, platform) {
  const message = song.postingError && song.bili_upload === undefined ? "投稿资料读取失败，正在重试"
    : song.bili_upload === undefined ? "正在读取投稿资料…" : `${platform}投稿资料待生成`;
  return h("div", {class:"post-info " + className, role:"status"}, message);
}

function coverPathFields(platform, selected, generated = {}) {
  return Object.entries(selected).flatMap(([ratio, path]) => {
    const value = path || generated[ratio]?.[0];
    return value ? [[platform + " " + ratio + "封面路径", value]] : [];
  });
}

function danmakuPill(label, tone = "muted") {
  return h("span", {class: `danmaku-pill ${tone}`}, label || "");
}

function danmakuCopyText(dm) {
  const lines = [`互动弹幕状态：${dm.label}${dm.checked_at ? "（回读 " + dm.checked_at + "）" : ""}`];
  if (dm.rating) {
    lines.push(`1. 评分弹幕 [${dm.rating.label}] ${dm.rating.time || ""} · ${dm.rating.title}（${dm.rating.style}）`.trim());
  }
  if (dm.vote) {
    if (dm.vote.question) {
      const opts = (dm.vote.options || []).join(" / ");
      const sync = dm.vote.sync_comment ? " · 同步评论区" : "";
      lines.push(`2. 投票弹幕 [${dm.vote.label}] ${dm.vote.time || ""} · ${dm.vote.question}（${opts}${sync}）`.trim());
    } else {
      lines.push(`2. 投票弹幕 [${dm.vote.label}]`);
    }
  }
  if (dm.guide) {
    if (dm.guide.style) {
      const fb = dm.guide.used_fallback ? `已按倒数${dm.guide.fallback_countdown}秒落点` : `时长不足倒数${dm.guide.fallback_countdown}秒`;
      lines.push(`3. 互动引导 [${dm.guide.label}] ${dm.guide.time || ""} · ${dm.guide.style}（${fb}）`.trim());
    } else {
      lines.push(`3. 互动引导 [${dm.guide.label}]`);
    }
  }
  if (dm.comment) {
    if (dm.comment.text) {
      lines.push(`4. UP主置顶评论 [${dm.comment.label}${dm.comment.pinned ? "·置顶" : ""}] ${dm.comment.text}`);
    } else {
      lines.push(`4. UP主置顶评论 [${dm.comment.label}]`);
    }
  }
  return lines.join("\n");
}

function danmakuSection(dm) {
  if (!dm) return null;
  const copyText = dm.rating ? danmakuCopyText(dm) : "";
  const copy = copyText ? h("button", {class:"btn mini posting-copy", "aria-label":"复制互动弹幕", title:"复制互动弹幕", onclick: async () => {
    try { await navigator.clipboard.writeText(copyText); copy.textContent = "已复制"; }
    catch { copy.textContent = "复制失败"; }
  }}, "复制") : null;
  const head = h("div", {class:"post-field-head"},
    h("strong", {}, "互动弹幕与置顶评论"),
    danmakuPill(dm.label, dm.tone),
    dm.checked_at ? h("small", {}, "回读 " + dm.checked_at) : null,
    copy);

  if (dm.state === "not_published") {
    return h("section", {class:"post-field bili-danmaku-card"}, head,
      h("p", {class:"danmaku-empty"}, "投稿后自动配置评分弹幕、投票弹幕、互动引导与 UP 主置顶评论。"));
  }
  if (dm.state === "not_queued") {
    return h("section", {class:"post-field bili-danmaku-card"}, head,
      h("p", {class:"danmaku-empty"}, `已投稿（${dm.bvid || ""}），尚未加入互动弹幕队列。`));
  }

  const items = [];
  if (dm.rating) {
    items.push(h("div", {class:"danmaku-item"},
      h("div", {class:"danmaku-item-head"},
        h("span", {class:"danmaku-name"}, "评分弹幕"),
        danmakuPill(dm.rating.label, dm.rating.tone),
        dm.rating.time ? h("span", {class:"danmaku-time"}, dm.rating.time) : null),
      h("div", {class:"danmaku-item-body"}, `${dm.rating.title} · ${dm.rating.style}`)));
  }
  if (dm.vote) {
    const metaTag = dm.vote.group_label ? `${dm.vote.is_mv ? "MV · " : ""}${dm.vote.group_label}` : "";
    const bodyLines = dm.vote.question ? [
      h("div", {class:"danmaku-vote-q"}, `问：${dm.vote.question}`),
      h("div", {class:"danmaku-vote-opts"},
        `选：${(dm.vote.options || []).join(" / ")}${dm.vote.sync_comment ? " · 同步评论区" : ""}`),
    ] : [h("div", {class:"danmaku-empty"}, "尚未配置投票弹幕")];
    items.push(h("div", {class:"danmaku-item"},
      h("div", {class:"danmaku-item-head"},
        h("span", {class:"danmaku-name"}, "投票弹幕"),
        danmakuPill(dm.vote.label, dm.vote.tone),
        dm.vote.time ? h("span", {class:"danmaku-time"}, dm.vote.time) : null,
        metaTag ? h("span", {class:"danmaku-tag"}, metaTag) : null),
      h("div", {class:"danmaku-item-body"}, ...bodyLines)));
  }
  if (dm.guide) {
    const guideText = dm.guide.style
      ? `${dm.guide.style} · ${dm.guide.used_fallback ? "时长不足（倒数" + dm.guide.fallback_countdown + "秒）" : "时长不足倒数" + dm.guide.fallback_countdown + "秒"}`
      : "尚未配置互动引导";
    items.push(h("div", {class:"danmaku-item"},
      h("div", {class:"danmaku-item-head"},
        h("span", {class:"danmaku-name"}, "互动引导"),
        danmakuPill(dm.guide.label, dm.guide.tone),
        dm.guide.time ? h("span", {class:"danmaku-time"}, dm.guide.time) : null),
      h("div", {class:"danmaku-item-body"}, guideText)));
  }
  if (dm.comment) {
    items.push(h("div", {class:"danmaku-item"},
      h("div", {class:"danmaku-item-head"},
        h("span", {class:"danmaku-name"}, "UP主评论"),
        danmakuPill(dm.comment.label, dm.comment.tone),
        dm.comment.pinned && dm.comment.text ? h("span", {class:"danmaku-tag"}, "置顶") : null),
      h("div", {class:"danmaku-item-body"}, dm.comment.text || "尚未配置 UP 主评论")));
  }
  return h("section", {class:"post-field bili-danmaku-card"}, head, h("div", {class:"danmaku-list"}, ...items));
}

function postPane(song) {
  const post = song.bili_upload ? JSON.parse(song.bili_upload) : {};
  const danmaku = danmakuSection(song.bili_danmaku);
  if (song.selection_preview && !post["标题"]) {
    const pending = pendingPosting(song, "bili-post-info", "B站");
    if (danmaku) pending.prepend(danmaku);
    return pending;
  }
  const title = post["标题"] || "";
  const fields = [["标题", title], ["合集显示名称", post["合集显示名称"]], ["歌手中文昵称", post["歌手中文昵称"]], ["封面第二行文案", post["封面第二行文案"] || "待补文案"], ["简介", post["简介"]],
    ["UP主评论", post["UP主评论"]],
    ["标签", post["标签"]], ["分区", post["分区名称"]], ["转载来源", post["转载来源"]],
    ...renderInfo({...post["制作记录"], render_host: post["制作机器"]}),
    ["输入成品路径", post["视频文件"]],
    ...coverPathFields("bili", {"4x3":post["封面4:3"], "16x9":post["封面16:9"]}, post["已生成封面路径"]),
    ...Object.entries(post).filter(([key]) => !["标题","合集显示名称","标题字符数","简介字符数","歌手中文昵称","封面第二行文案","简介","UP主评论","标签","分区名称","转载来源","制作机器","制作记录","视频文件","已生成封面路径","封面16:9","封面4:3"].includes(key))
      .map(([key,value]) => [key, value == null || value === "" ? "未设置" : typeof value === "boolean" ? (value ? "开" : "关") : String(value)]),
    ["完整投稿 JSON", JSON.stringify(post, null, 2)]].filter(([, value]) => value?.length);
  if (!fields.length && !danmaku) return h("div", {class: "post-info"}, "这首歌暂无投稿内容。");

  const pane = postingFields("bili-post-info", post, fields, 80);
  if (danmaku) pane.prepend(danmaku);
  return pane;
}

function postingFields(className, post, fields, titleLimit) {
  const rows = fields.map(([label, value]) => {
    const text = Array.isArray(value) ? value.join("、") : value;
    const copy = h("button", {class:"btn mini posting-copy", "aria-label":"复制" + label, title:"复制" + label, onclick: async () => {
      try { await navigator.clipboard.writeText(text); copy.textContent = "已复制"; }
      catch { copy.textContent = "复制失败"; }
    }}, "复制");
    const firstParagraph = label === "简介" ? text.trim().split(/\r?\n+/)[0] : text;
    const content = label === "完整投稿 JSON" ? h("pre", {class:"json-view"}, text)
      : h("p", {}, firstParagraph);
    let expanded = false;
    const toggle = label === "简介" && firstParagraph !== text.trim()
      ? h("button", {type:"button", class:"btn mini description-toggle", "aria-expanded":"false", onclick:() => {
          expanded = !expanded;
          content.textContent = expanded ? text : firstParagraph;
          toggle.textContent = expanded ? "收起" : "展开全部";
          toggle.setAttribute("aria-expanded", String(expanded));
        }}, "展开全部") : null;
    return h("section", {class:"post-field" + (label === "简介" ? " post-description" : "")},
      h("div", {class:"post-field-head"}, h("strong", {}, label),
        label === "简介" ? h("small", {}, Array.from(text).length + " / 2000 字符") : null,
        label === "UP主评论" ? h("small", {}, Array.from(text).length + " 字符") : null,
        (label === "标题" || label === "短标题") ? h("small", {}, (post["标题字符数"] ?? post.title_chars ?? 0) + " / " + titleLimit + " 字符") : null, toggle, copy),
      content);
  });
  return h("div", {class:"post-info " + className}, ...rows);
}

function productDuration(seconds) {
  if (seconds == null) return "—";
  const rounded = Math.round(seconds);
  return `${Math.floor(rounded / 60)}分${rounded % 60}秒`;
}

function productSingleRunTimings(data) {
  // Historical attempts remain in the manifest; show each production stage once.
  const aliases = {bilibili_revision2_render:"bilibili-4k60_render_encode"};
  const stages = [
    ["source_decode_deinterlace_lossless", "原片解码、去隔行、无损保存"],
    ["scene_boundary_detection", "切镜边界检测"],
    ["interpolate50to60_and_lossless_master", "一次插帧与共享母版写入"],
    ["verify_master", "共享母版校验"],
    ["prepare_titles_subtitles_masks", "标题、字幕与渐变素材"],
    ["douyin-1080p60_render_encode", "抖音1080p60合成编码"],
    ["bilibili-4k60_render_encode", "B站4K60合成编码"],
    ["verify_both_outputs_decode_and_audio_clock", "双版成品校验"]
  ];
  const latest = new Map();
  for (const row of data.timings || []) {
    if (Number.isFinite(row.seconds) && row.seconds >= 0) latest.set(aliases[row.stage] || row.stage, row);
  }
  return stages.filter(([stage]) => latest.has(stage)).map(([stage, label]) => ({...latest.get(stage), stage, label}));
}

function productTimingLayout(timings) {
  let elapsed = 0;
  const groups = new Map();
  const rows = timings.map(row => {
    let start = elapsed;
    if (row.parallel_group) {
      if (!groups.has(row.parallel_group)) {
        const members = timings.filter(other => other.parallel_group === row.parallel_group);
        groups.set(row.parallel_group, elapsed);
        elapsed += Math.max(...members.map(other => Math.max(0, other.group_offset_seconds || 0) + other.seconds));
      }
      start = groups.get(row.parallel_group) + Math.max(0, row.group_offset_seconds || 0);
    } else elapsed += row.seconds;
    return {...row, start_seconds:start};
  });
  return {rows, total:elapsed};
}

function productTimeline(data) {
  const timings = productSingleRunTimings(data);
  if (!timings.length) return null;
  const layout = productTimingLayout(timings);
  const total = layout.total;
  const axisMax = Math.max(300, Math.ceil(total / 300) * 300);
  const ticks = Array.from({length:axisMax / 300 + 1}, (_, i) => i * 300);
  const rows = layout.rows.map(row => {
    const start = row.start_seconds;
    const kind = row.stage.includes("interpolate") ? "interpolation"
      : row.stage.includes("douyin") ? "douyin"
      : row.stage.includes("bilibili") ? "bilibili"
      : row.stage.includes("verify") ? "validation" : "preparation";
    const label = row.label || row.stage;
    return h("div", {class:"production-timeline-row"},
      h("span", {class:"timeline-stage-name", title:label}, label),
      h("div", {class:"production-timeline-track", style:`--tick-step:${300 / axisMax * 100}%`, title:`${label} · ${productDuration(row.seconds)}`},
        h("div", {class:`production-timeline-bar ${kind}${row.seconds / axisMax < .075 ? " compact" + ((start + row.seconds) / axisMax > .93 ? " compact-end" : "") : ""}`,
          style:`left:${start / axisMax * 100}%;width:${row.seconds / axisMax * 100}%`},
          h("span", {class:"timeline-bar-duration"}, productDuration(row.seconds)))));
  });
  return h("section", {class:"production-timeline"},
    h("strong", {}, "单次制作阶段耗时"),
    h("p", {class:"hint"}, `单次流程参考耗时 ${productDuration(total)}`),
    h("p", {class:"hint"}, "按当前版本各有效阶段实测重组，每阶段只计一次，并行阶段重叠计时；不含迁移、试做、历史重做及等待调试。"),
    h("div", {class:"production-timeline-scroll"},
      h("div", {class:"production-timeline-chart"},
        h("div", {class:"production-timeline-scale"}, h("span", {}, "阶段"),
          h("div", {}, ...ticks.map(seconds => h("span", {}, `${seconds / 60}min`)))),
        ...rows)), data.engine ? h("p", {class:"hint"}, data.engine) : null);
}

function biliEmbedPane(song) {
  const pub = song?.bili_publish;
  if (!pub?.bvid) {
    return h("div", { class: "pane bili-embed-pane bili-embed-empty", "aria-label": "暂无B站稿件" });
  }
  return h("div", { class: "pane bili-embed-pane" },
    h("div", { class: "bili-embed-head" },
      h("span", {}, "B站线上页面 · ", h("code", {}, pub.bvid)),
      h("a", { href: pub.url, target: "_blank", rel: "noopener noreferrer", class: "btn mini" }, "打开B站 ↗")),
    h("iframe", {
      class: "bili-embed-frame",
      src: pub.embed_url,
      title: `${song.title || ""} B站视频 ${pub.bvid}`,
      allowFullscreen: true,
      scrolling: "no",
      frameBorder: "0",
      referrerPolicy: "no-referrer",
      loading: "lazy",
    }));
}

function reviewColumns(horizontalPanes, portrait, lyrics, song, players, { showBiliEmbed = false } = {}) {
  const localSlot = h("div", {class:"review-horizontal-videos"}, ...horizontalPanes);
  const biliSlot = showBiliEmbed ? biliEmbedPane(song) : null;
  const upper = biliSlot
    ? h("div", {class:"review-dual-videos"}, localSlot, biliSlot)
    : h("div", {class:"review-single-video"}, localSlot);
  const left = h("div", {class:"review-left" + (biliSlot ? " review-left-dual" : "")}, upper, lyrics);
  const column = h("div", {class:"review-left-column"}, left);
  const el = h("div", {class:"top stacked-review full-width-review" + (portrait ? "" : " horizontal-review-only")}, column, portrait);
  function resizeColumns() {
    const height = portrait?.getBoundingClientRect().height ?? 0;
    if (height > 0 || !portrait) {
      left.style.height = Math.max(height, upper.offsetHeight + (lyrics ? Math.max(360, Math.round(window.innerHeight * 0.55)) : 0)) + "px";
    }
  }
  const observer = new ResizeObserver(resizeColumns);
  if (portrait) observer.observe(portrait);
  observer.observe(upper);
  window.addEventListener("resize", resizeColumns);
  state.cleanup.push(() => {
    observer.disconnect();
    window.removeEventListener("resize", resizeColumns);
  });
  return {el, reviewNotes: null};
}

function submissionVersions(c, song) {
  const data = song.products || {};
  const players = [];
  const fileDetails = [];
  function output(platform, label) {
    const item = (data.items || []).find(item => item.platform === platform);
    if (!item) return h("div", {class:"submission-missing " + platform},
      data.status === "running" ? (data.stage || "正在制作") : "暂无" + label);
    const video = h("video", {src:item.url, controls:true, playsinline:true, preload:"none",
      class:"final-video", "aria-label":label, style:`aspect-ratio:${item.width}/${item.height}`});
    if (!data.inputs_changed) players.push({video, offset:-(item.start || 0), start:item.start || 0,
      end:(item.start || 0) + item.duration, delay:() => 0});
    state.cleanup.push(() => { video.pause(); video.removeAttribute("src"); video.load(); });
    fileDetails.push(h("section", {class:"submission-file"}, h("strong", {}, label),
        label === "简介" ? h("small", {}, Array.from(text).length + " / 2000 字符") : null,
      h("p", {}, `${item.width}×${item.height} · ${item.fps}fps · ${(item.bytes/1024/1024).toFixed(1)} MiB`),
      item.previous ? h("p", {class:"hint"}, "正在更新成品，当前播放上一版") : null,
      revealFinal(c, song, "products/" + item.file), h("p", {}, item.path)));
    return video;
  }
  const horizontal = h("div", {class:"pane original-player"},
    data.inputs_changed ? h("p", {class:"previous-product-warning"}, "当前播放旧成品。校准字幕或切点已有更新，成品待重制。") : null,
    output("bilibili", "横屏B站版"));
  const portrait = song.selection_preview ? null
    : h("div", {class:"review-right"}, h("div", {class:"pane portrait-player"}, output("douyin", "竖屏抖音版")));
  const lyrics = h("div", {class:"pane lyrics-pane"},
    song.exp ? expTable(song.exp, players) : h("div", {class:"empty"}, "暂无字幕"));
  const {el} = reviewColumns([horizontal], portrait, lyrics, song, players, { showBiliEmbed: true });
  return h("div", {class:"submission-versions"}, el,
    fileDetails.length ? h("details", {class:"submission-files"}, h("summary", {}, "成片文件信息"), ...fileDetails) : null,
    data.created_local ? h("p", {class:"product-created"}, "制作时间 " + data.created_local) : null, productTimeline(data));
}

function postingPane(song) {
  const tabs = h("div", {class:"song-tabs post-tabs", role:"tablist", "aria-label":"投稿平台"});
  const panels = [
    h("section", {role:"tabpanel", "aria-label":"B站投稿"}, postPane(song)),
    h("section", {role:"tabpanel", "aria-label":"抖音投稿"}, douyinPane(song))
  ];
  function select(index) {
    panels.forEach((panel, i) => {
      panel.hidden = i !== index;
      tabs.children[i].setAttribute("aria-selected", String(i === index));
    });
  }
  ["B站投稿", "抖音投稿"].forEach((label, index) =>
    tabs.append(h("button", {role:"tab", class:"platform-logo-tab", title:label, "aria-label":label, onclick:() => select(index)},
      h("img", {src:index === 0 ? "icons/bilibili.svg" : "icons/douyin.svg", alt:"", "aria-hidden":"true"}))));
  select(0);
  return h("div", {class:"posting-platforms"}, tabs, ...panels);
}

// ---------------------------------------------------------------- 总览

// 整场时间轴：每首一块，颜色 = 审核状态；点一块跳到那首。now()：当前播放到整场的哪一秒（单曲页用）
function timeline(c, cur, video, now) {
  const D = c.info.duration || 1;
  const el = h("div", { class: "timeline", title: "整场时间轴（点一块跳到那首）" });
  for (const s of c.songs) {
    if (s.start == null) continue;
    el.append(h("div", {
      class: `blk ${s.review}${cur && s.name === cur.name ? " cur" : ""}`, title: `${s.idx} ${s.title}  ${hms(s.start)}`,
      style: `left:${(s.start / D) * 100}%;width:${Math.max(0.2, ((s.end - s.start) / D) * 100)}%`,
    }));
  }
  const head = h("div", { class: "head", style: "display:none" });
  el.append(head);
  el.addEventListener("click", (e) => {
    const t = ((e.clientX - el.getBoundingClientRect().left) / el.clientWidth) * D;
    const hit = c.songs.find((s) => s.start != null && t >= s.start && t <= s.end);
    if (hit && (!cur || hit.name !== cur.name)) location.hash = `#/${c.slug}/${hit.name}`;
  });
  if (video && now) {
    video.addEventListener("timeupdate", () => { head.style.display = ""; head.style.left = `${(now() / D) * 100}%`; });
  }
  return el;
}

// ---------------------------------------------------------------- 单曲审核
// 布局：上面 左 视频（单曲预览 + 外挂字幕 + 边界微调）/ 右 逐句歌词和翻译；下面 左 候选封面 / 右 投稿信息

function formatLabel(format) {
  return h("small", {class: "video-format"}, format || "规格未知");
}

function revealFinal(c, song, file) {
  return h("button", {type: "button", class: "btn mini reveal-final", onclick: async () => {
    try { await api(`/api/concerts/${c.slug}/songs/${song.name}/reveal_final?file=${encodeURIComponent(file)}`, {}); }
    catch (error) { toast(error.message, false); }
  }}, "打开目录");
}

function douyinPane(song) {
  const post = song.douyin_submission || {};
  if (song.selection_preview && !Object.keys(post).length) return pendingPosting(song, "douyin-pane", "抖音");
  const cover = post.selected_cover;
  const fields = [
    ["短标题", post.title], ["完整标题", post.title_full], ["歌手中文昵称", post.nicknames_zh],
    ["封面第二行文案", post.cover_subtitle || "待补文案"], ["作品描述", post.description], ["话题", post.hashtags], ...renderInfo(post),
    ["输入成品路径", post.input_video_path],
    ...coverPathFields("douyin", {"3x4":cover?.path, "4x3":cover?.wide_path}, post.generated_cover_paths),
    ["自主声明", post.declaration], ["发布设置参考", post.publish_settings],
    ["完整投稿 JSON", JSON.stringify(post, null, 2)]
  ].filter(([, value]) => value?.length);
  return postingFields("douyin-pane", post, fields, 30);
}

function portraitReleaseControls(c, s) {
  const review = s.portrait_review;
  if (c.has_cover_pool && !review.selected) {
    return h("div", {class:"pool-selector-hint"}, h("a", {href:"#/" + c.slug + "/~covers"}, "到封面池选帧"));
  }
  const choices = h("div", {class: "portrait-cover-choices"});
  const timing = review.released?.start > 0 ? "已有成品起点 " + fmt(review.released.start) : "成品范围与横屏相同";
  const dialog = h("dialog", {class: "portrait-cover-dialog", "aria-label": "竖屏封面预览",
    onclick: event => { if (event.target === dialog) dialog.close(); }});
  function preview(url, label) {
    dialog.setAttribute("aria-label", label);
    dialog.replaceChildren(h("img", {src: url, alt: label}),
      h("button", {class: "close-preview", "aria-label": "关闭预览", onclick: () => dialog.close()}, "×"));
    dialog.showModal();
  }
  for (const cover of review.covers.filter(row => !c.has_cover_pool || row.file === review.selected)) {
    const pick = h("button", {type:"button", class:"cover-check", "aria-pressed":String(review.selected === cover.file),
      "aria-label":"选用封面 " + (cover.pool_frame ? "整场 " : "") + fmt(cover.time), title:"选用这张封面", onclick: async () => {
        if (choices.dataset.busy) return;
        choices.dataset.busy = "1";
        try { await api(`/api/concerts/${c.slug}/songs/${s.name}/vertical_cover`, {cover: cover.file}); await refreshPosting(s, c.slug); }
        catch (e) { toast(e.message, false); return; }
        finally { delete choices.dataset.busy; }
        review.selected = cover.file;
        const summary = state.concert?.slug === c.slug && state.concert.songs.find(item => item.name === s.name);
        if (summary) {
          summary.portrait_cover_selected = true;
          summary.post_ready = Boolean(s.douyin_caption && s.douyin_cover);
        }
        if (state.song === s) {
          document.querySelectorAll(".douyin-pane").forEach(pane => pane.replaceWith(douyinPane(s)));
          if (tabs.children[1].getAttribute("aria-selected") === "true") select(1);
          toast("已更新竖封面和 4:3 横封面");
        }
        if (state.concert?.slug === c.slug) renderSidebar(parseRoute());
        for (const option of choices.querySelectorAll(".cover-check")) {
          option.setAttribute("aria-pressed", String(option === pick));
        }
      }}, "✓");
    const button = h("button", {type:"button", class:"cover-preview", title:"放大预览",
      onclick: () => preview(cover.url, "竖屏封面 " + (cover.pool_frame ? "整场 " : "") + fmt(cover.time))}, h("img", {src: coverThumbnail(cover.url), alt: "竖屏封面 " + (cover.pool_frame ? "整场 " : "") + fmt(cover.time), loading: "lazy"}),
      h("span", {class:"cover-time"}, (cover.pool_frame ? "整场 " : "") + fmt(cover.time)));
    choices.append(h("div", {class:"cover-choice"}, button, c.has_cover_pool ? null : pick));
  }
  const tabs = h("div", {class:"song-tabs", role:"tablist", "aria-label":"封面比例"});
  const panel = h("div", {role:"tabpanel"});
  const labels = ["竖封面3:4", "横封面4:3"];
  function select(index) {
    Array.from(tabs.children).forEach((button, i) => button.setAttribute("aria-selected", String(i === index)));
    panel.setAttribute("aria-label", labels[index]);
    if (index === 0) {
      panel.replaceChildren(review.covers.length ? choices : h("p", {}, "暂无竖屏封面候选"));
    } else if (s.douyin_cover?.wide_path) {
      const path = s.douyin_cover.wide_path;
      const offset = path.lastIndexOf("/covers/posting/");
      const parts = offset >= 0 ? path.slice(offset + 1).split("/") : ["vertical", path.split("/").pop()];
      const url = "/media/" + [c.slug, "songs", s.name, ...parts].map(encodeURIComponent).join("/");
      panel.replaceChildren(h("button", {class:"wide-cover-preview", type:"button", title:"放大预览",
        onclick: () => preview(url, labels[index])}, h("img", {src:coverThumbnail(url), loading:"lazy", alt:s.title + " 4:3 横封面"})));
    } else {
      panel.replaceChildren(h("p", {}, "暂无配套的 4:3 横封面"));
    }
  }
  labels.forEach((label, index) => tabs.append(h("button", {type:"button", role:"tab", onclick: () => select(index)}, label)));
  select(0);
  return h("section", {class:"portrait-release-controls", "aria-label":"竖屏作品封面"}, tabs, panel, dialog,
    review.revision ? h("div", {class:"toolbar"}, h("small", {}, timing)) : null,
    c.has_cover_pool ? h("a", {href:"#/" + c.slug + "/~covers"}, "到整场封面池标记、分配封面") : null);
}

function coverDesignPane(c, s, biliOnly = false) {
  const raw = h("div", {class:"cover-design-gallery"});
  const ai = h("div", {class:"cover-table-scroll"});
  const previews = h("div", {class:"cover-table-scroll"});
  const tabs = h("div", {class:"song-tabs", role:"tablist", "aria-label":"封面设计"});
  const panels = [
    h("section", {}, ai, h("h4", {}, biliOnly ? "B站封面预览" : "B站+抖音封面预览"), previews),
    h("section", {}, c.has_cover_pool ? h("a", {class:"btn mini", href:"#/"+c.slug+"/~covers"}, "打开整场封面池") : null, raw)
  ];
  const labels = ["AI 生成", "候选帧"];
  function table(columns, rows) {
    return h("table", {class:"cover-review-table"},
      h("thead", {}, h("tr", {}, ...columns.map(label=>h("th", {scope:"col"}, label)))),
      h("tbody", {}, ...rows.map(cells=>h("tr", {}, ...cells.map(cell=>h("td", {}, cell))))));
  }
  function picture(url, label) {
    return url ? h("button", {class:"cover-design-image", type:"button", onclick:()=>lightbox(url)},
      h("img", {src:coverThumbnail(url), alt:label, loading:"lazy"}), h("span", {}, label)) : "暂无图片";
  }
  let loaded = false;
  let loading = false;
  async function loadImages() {
    if (loaded || loading) return;
    loading = true;
    raw.replaceChildren(h("p", {class:"hint"}, "正在加载候选帧…"));
    ai.replaceChildren(h("p", {class:"hint"}, "正在加载 AI 生成图…"));
    try {
      const data = await api("/api/concerts/"+c.slug+"/songs/"+s.name+"/cover_design");
      function gallery(target, rows, empty, isFrame) {
        target.replaceChildren(...(rows.length ? rows.map(row =>
          h("button", {class:"cover-design-image", type:"button", title:"点击放大", onclick:()=>lightbox(row.url)},
            row.ratio ? h("span", {class:"cover-ratio-label"}, (row.ratio === "3x4" ? "竖版 " : "横版 ") + row.ratio.replace("x", ":") + (row.dimensions ? " · " + row.dimensions.join(" × ") : "")) : null,
            h("img", {src:row.status === "source_offline" ? undefined : coverThumbnail(row.url), alt:isFrame ? "候选帧 "+hms(row.t) : row.file, loading:"lazy"}),
            h("span", {}, isFrame ? (SHOT[row.kind] || "画面")+" · 原片 "+hms(row.t)+" · "+(row.origins || []).join(" / ")+(row.status === "source_offline" ? " · 原片离线" : "") : (row.label || row.file.replace(/\.[^.]+$/, "")))))
          : [h("p", {class:"hint"}, empty)]));
      }
      gallery(raw, data.frames, "暂无原片候选帧", true);
      const masters = data.generated.filter(row => (row.model || (row.review_hash && row.artwork_method === "source_with_ai")) &&
        !/seedream/i.test([row.model, row.label, row.provider].join(" ")));
      const columns = ["已选参考帧", "生成结果", "任务信息（JSON）"];
      ai.replaceChildren(masters.length ? table(columns, masters.map(row=>[
        picture(row.original_reference_url || row.reference_url, "原片 · "+hms(row.source_time)),
        picture(row.url, row.label || row.model),
        h("pre", {}, JSON.stringify({
          "模型或处理方法":row.model, "精度":row.precision, "运行版本":row.runtime,
          "封面流程":row.review_workflow, "后处理":row.postprocess,
          "生图耗时（秒）":row.generation_seconds, "任务耗时（秒）":row.elapsed_seconds,
          "峰值内存（GB）":row.peak_process_gb, "开始时间":row.started_at,
          "结束时间":row.finished_at, "时间来源":row.timing_estimated ? "按日志估算" : undefined,
          "提示词模板":row.prompt_template || undefined, "提示词":row.prompt
        }, null, 2))
      ])) : h("p", {class:"hint"}, "暂无 AI 生成结果"));
      const formats = [
        ["bili-ai","16x9","B站 16:9"], ["bili-ai","4x3","B站 4:3"]
      ];
      if (!biliOnly) formats.push(["douyin-ai","3x4","抖音 3:4"], ["douyin-ai","4x3","抖音 4:3"]);
      const groups = masters.map(master=>{
        const images = data.variants.filter(row=>row.master === master.file);
        if (!images.some(row=>formats.some(([platform, ratio])=>platform === row.platform && ratio === row.ratio))) return null;
        return formats.map(([platform, ratio, label])=>{
          const row = images.find(v=>v.platform === platform && v.ratio === ratio);
          return row ? picture(row.url, [master.label || master.model, row.dimensions?.join(" × ")].filter(Boolean).join(" · ")) : label+" 暂无预览";
        });
      }).filter(Boolean);
      previews.replaceChildren(groups.length ? table(formats.map(([platform, , label])=>
        h("span", {class:"cover-platform-heading"},
          h("img", {src:platform === "bili-ai" ? "icons/bilibili.svg" : "icons/douyin.svg", alt:"", width:22, height:22}), label)), groups) : h("p", {class:"hint"}, "暂无封面预览"));
      loaded = true;
    } catch (error) {
      for (const panel of [raw, ai, previews]) panel.replaceChildren(h("p", {class:"hint"}, "加载失败："+error.message),
        h("button", {class:"btn mini", onclick:loadImages}, "重试"));
    } finally { loading = false; }
  }
  function select(index, load = true) {
    panels.forEach((panel, i) => {
      panel.hidden = i !== index;
      tabs.children[i].setAttribute("aria-selected", String(i === index));
      tabs.children[i].tabIndex = i === index ? 0 : -1;
    });
    if (load) loadImages();
  }
  labels.forEach((label, i) => {
    const id = "cover-design-"+i;
    panels[i].id = id;
    panels[i].setAttribute("role", "tabpanel");
    panels[i].setAttribute("aria-labelledby", id+"-tab");
    tabs.append(h("button", {id:id+"-tab", type:"button", role:"tab", "aria-controls":id,
      onclick:()=>select(i), onkeydown:event=>{
        if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
        event.preventDefault();
        const next = event.key === "Home" ? 0 : event.key === "End" ? labels.length - 1 : (i + (event.key === "ArrowRight" ? 1 : -1) + labels.length) % labels.length;
        select(next); tabs.children[next].focus();
      }}, label));
  });
  select(0, false);
  return {el:h("div", {class:"cover-design"}, tabs, ...panels), open:()=>select(0)};
}

function playOriginal(file) {
  document.querySelectorAll("video").forEach(v => v.pause());
  const video = h("video", {controls:true, playsinline:true, "aria-label":file.filename});
  const message = h("p", {hidden:true, role:"status"});
  const seek = h("input", {type:"range", min:0, max:file.duration, step:1, value:0, "aria-label":"原片播放位置"});
  const position = h("span");
  let offset = 0;
  function play(at) {
    offset = at;
    video.src = file.native ? file.play_url : file.play_url + "?start=" + at;
    message.hidden = true;
    video.play().catch(() => {});
  }
  video.addEventListener("timeupdate", () => {
    const time = Math.min(file.duration, offset + video.currentTime);
    if (!seek.matches(":active")) seek.value = time;
    position.textContent = hms(time) + " / " + hms(file.duration);
  });
  video.addEventListener("error", () => {
    message.textContent = "原片播放失败，请检查原片是否可读取。";
    message.hidden = false;
  });
  seek.addEventListener("change", () => play(Number(seek.value)));
  const dialog = h("dialog", {class:"original-dialog", "aria-label":"原片播放"},
    h("header", {}, h("strong", {}, file.filename), h("button", {type:"button", class:"btn mini", onclick:() => dialog.close()}, "关闭")),
    video, file.native ? null : h("div", {class:"original-seek"}, seek, position), message);
  function dismiss() { if (dialog.open) dialog.close(); }
  dialog.addEventListener("click", e => { if (e.target === dialog) dismiss(); });
  dialog.addEventListener("close", () => {
    video.pause(); video.removeAttribute("src"); video.load(); dialog.remove();
    window.removeEventListener("hashchange", dismiss);
  }, {once:true});
  window.addEventListener("hashchange", dismiss);
  document.body.append(dialog);
  dialog.showModal();
  play(0);
}

function sourceSpecFields(sourceFormat) {
  return h("div", {class:"source-specs", "aria-label":"原片规格"},
    ...(sourceFormat?.files || [sourceFormat || {}]).map(file =>
      h("div", {class:"source-file-specs"},
        ...[["filename", "原始文件"], ["resolution", "原片分辨率"], ["fps", "原片帧率"], ["audio", "原片音频格式"]].map(([key, label]) => {
          const value = (file[key] || "未知") + (key === "filename" && file.size_gb != null ? ` · ${file.size_gb} GB` : "");
          if (key === "filename" && file.play_url) return h("button", {type:"button", class:"source-spec source-filename",
            title:"播放原片 · " + file.filename, onclick:() => playOriginal(file)}, value);
          return h("span", {class:"source-spec" + (key === "filename" ? " source-filename" : ""), title:label + " " + value}, value);
        }))));
}

function youtubeFields(song) {
  const {views, views_as_of: asOf, duration, published_date: publishedDate} = song.youtube_metadata || {};
  const field = (label, value, title) => value ? h("span", {title}, label + " ", h("strong", {}, value)) : null;
  return h("div", {class:"workflow-youtube-id"},
    h("span", {}, "YouTube ID ", h("code", {}, song.youtube_id || "未记录")),
    field("播放量", views && formatYoutubeViews(views), asOf ? `选品数据采集于 ${asOf}` : null),
    field("时长", duration), field("发布日期", publishedDate),
    views && asOf ? h("span", {}, `${asOf} 快照`) : null);
}

function songReviewHeader(song, tabs, context, copyContext, showYoutube) {
  const title = h("div", {class:"card-title", title:[song.title, context].filter(Boolean).join(" · ")},
    song.title, context ? h("small", {}, context) : null);
  const copyTitle = h("button", {type:"button", class:"btn mini posting-copy", "aria-label":"复制标题", onclick:async () => {
    try {
      await navigator.clipboard.writeText([song.title, copyContext].filter(Boolean).join(" "));
      copyTitle.textContent = "已复制";
    } catch {
      copyTitle.textContent = "复制失败";
    }
  }}, "复制标题");
  return h("div", {class:"card-head review-header"},
    h("div", {class:"review-header-tools"}, tabs, title, copyTitle),
    compliancePanel(song));
}

function postingWithCoversPanel(c, s, biliOnly = false) {
  const coverDesign = coverDesignPane(c, s, biliOnly);
  const active = s.active_bili_covers || {};
  const quickCovers = [["16x9", "B站 16:9 封面", "landscape"], ["4x3", "B站 4:3 封面", "bili-4x3"]]
    .filter(([k]) => Boolean(active[k]))
    .map(([k, label, cls]) => h("div", { class: "active-cover-card" },
      h("div", { class: "active-cover-label" }, label,
        h("a", { class: "btn mini", href: active[k], download: `${s.title || s.name}-${k}.jpg` }, "下载")),
      h("button", { type: "button", class: `album-cover-image ${cls}`, title: "点击放大查看",
        onclick: () => lightbox(active[k]) },
        h("img", { src: coverThumbnail(active[k]), alt: `${s.title || ""} ${label}`, loading: "lazy" }))));
  const quickStrip = quickCovers.length
    ? h("div", { class: "active-bili-covers" }, ...quickCovers)
    : null;
  const el = h("div", { class: "posting-and-cover-grid" },
    h("div", { class: "posting-info-col" }, postingPane(s)),
    h("div", { class: "posting-cover-col" },
      h("div", { class: "posting-cover-head" },
        h("strong", {}, "封面预览与选帧"),
        c.has_cover_pool ? h("a", { class: "btn mini", href: `#/${c.slug}/~covers` }, "整场封面池 ↗") : null),
      quickStrip,
      coverDesign.el));
  return { el, open: () => coverDesign.open() };
}

async function viewSong(route, prefetched) {
  const s = prefetched || await api(`/api/concerts/${route.slug}/songs/${route.name}`);
  const c = s.concert || state.concert;
  if (parseRoute().slug !== route.slug || parseRoute().name !== route.name) return;
  state.song = s;
  if (s.selection_preview) {
    const previewPanel = h("section", {role:"tabpanel", "aria-label":"预览精校"});
    const productPanel = h("section", {role:"tabpanel", "aria-label":"投稿成品", hidden:true});
    const postingWithCovers = postingWithCoversPanel({slug:route.slug}, s, true);
    const postingInfoPanel = h("section", {role:"tabpanel", "aria-label":"投稿信息", hidden:true}, postingWithCovers.el);
    const panels = [previewPanel, productPanel, postingInfoPanel];
    let player;
    const tabs = h("div", {class:"song-tabs", role:"tablist", "aria-label":"单曲审核"},
      ...["预览精校", "投稿成品", "投稿信息"].map((label, index) => h("button", {role:"tab", "aria-selected":String(index === 0),
        onclick:()=>selectTab(index)}, label)));
    function selectTab(index) {
      panels.forEach((panel, i) => {
        panel.hidden = i !== index;
        tabs.children[i].setAttribute("aria-selected", String(i === index));
      });
      state.activeReviewVideo = panels[index].querySelector("video");
      panels.forEach(panel => panel.querySelectorAll("video").forEach(video => {
        if (panel.hidden) video.pause();
        else if (panel === productPanel && video.preload === "none") video.preload = "metadata";
      }));
      if (index === 2) postingWithCovers.open();
    }
    const head = songReviewHeader(s, tabs, s.artist, s.artist, true);
    document.title = "Adele";
    let preview, lyrics;
    if (!s.preview) {
      const original = h("button", {class:"btn", type:"button", onclick:() =>
        window.dispatchEvent(new CustomEvent("selection-preview:open", {detail:s.youtube_id}))}, "播放原片");
      preview = h("div", {class:"empty"}, h("p", {}, "精校字幕预览待完成"), original);
    } else {
      player = await videoPane(c, s, route.at);
      await player.setAss?.(s.ass);
      if (state.song !== s || parseRoute().slug !== route.slug || parseRoute().name !== route.name) return;
      state.activeReviewVideo = player.video;
      preview = player.el;
      lyrics = s.exp ? h("div", {class:"pane lyrics-pane"}, expTable(s.exp, [player])) : null;
    }
    previewPanel.append(reviewColumns([preview], null, lyrics, s, player?.video ? [player] : []).el);
    productPanel.append(submissionVersions(c, s));
    $("#view").replaceChildren(h("div", {class:"card song-review-card"}, head, ...panels));
    watchPosting(s, route.slug);
    return;
  }
  watchPosting(s, c.slug);
  document.title = "Adele";
  const artist = s.artist || c.info.artist;
  const groupedSingle = c.slug.startsWith("artist_") || c.slug === "singles" || c.slug.startsWith("singles_");
  const source = groupedSingle ? s.notes : c.info.title;
  const version = /^official music video$/i.test(source || "") ? "官方 MV" : source;
  const context = [artist && !version?.toLowerCase().startsWith(artist.toLowerCase()) ? artist : null, version]
    .filter(Boolean).join(" · ");
  // 布局：上面 左 视频 / 右 歌词和翻译（跟着播放滚动）；中间 成品 + B 站投稿 JSON；下面 候选封面（没有成品时 JSON + 封面一行）
  const player = await videoPane(c, s, route.at);
  // 歌词栏：逐句表格；视频上的字幕用诗意版（和成品一致），这首没有诗意版时用直译版
  const x = s.exp;
  if (!s.browser_portrait && x && player.setAss) await player.setAss(x.ass_poetic || x.ass_literal || x.ass);
  const portrait = s.vertical_preview;
  const players = [];
  let portraitPane, livePortrait;
  const showPortrait = new URLSearchParams(location.search).has("portrait");
  if (showPortrait && s.browser_portrait) {
    const live = livePortrait = browserPortrait({...s.browser_portrait, watermark:s.watermark});
    player.addPeer?.(live.video);
    players.push({video: live.video, offset: -s.browser_portrait.start, delay: () => 0,
      start: s.browser_portrait.start});
    state.cleanup.push(live.destroy);
    portraitPane = live.el;
  } else if (showPortrait && portrait) {
    const portraitVideo = portrait ? h("video", {controls: true, playsinline: true, preload: "metadata",
      src: portrait.url, "aria-label": s.title + "竖屏预览"}) : null;
    if (portraitVideo) {
      player.addPeer?.(portraitVideo);
      players.push({video: portraitVideo, offset: -portrait.start, delay: () => 0,
        start: portrait.start, end: portrait.start + portrait.duration});
      state.cleanup.push(() => { portraitVideo.pause(); portraitVideo.removeAttribute("src"); portraitVideo.load(); });
    }
    portraitPane = h("div", {class: "pane portrait-player"},
      portraitVideo, portraitVideo && formatLabel(portrait.format),
      s.source_note ? h("small", {}, s.source_note) : null);
  }
  const originalPanes = [];
  const originals = s.originals || (s.source_review && s.preview
    ? [{key: "ts", label: "TS 原片片段", url: s.preview, format: s.preview_format, start: 0}] : []);
  for (const source of originals) {
    const browserSource = source.url && source.url === s.browser_portrait?.url;
    const shared = livePortrait && browserSource;
    const video = shared ? livePortrait.video : source.url ? h("video", {src: source.url, controls: true, playsinline: true,
      preload: "metadata", "aria-label": s.title + " " + source.label}) : null;
    if (shared) {
      video.classList.remove("browser-portrait-source");
      video.classList.add("shared-review-source");
      video.removeAttribute("aria-hidden");
      video.setAttribute("aria-label", s.title + " 横竖同步预览");
      applyPreviewCrop(video, s.browser_portrait.preview_crop);
      video.controls = true;
    }
    if (video && !shared) {
      player.addPeer?.(video);
      // The old cut has a different clock: do not seek it with TS subtitle times.
      if (browserSource || source.key === "ts") players.push({video, offset: -source.start, delay: () => 0, start: source.start});
      state.cleanup.push(() => { video.pause(); video.removeAttribute("src"); video.load(); });
    }
    const marks = (s.source_differences || []).map(difference => {
      const [start, end] = difference[source.key];
      return h("div", {class: "source-difference"},
        h("button", {class: "btn mini", disabled: !video, onclick: () => {
          video.currentTime = Math.max(0, start - source.start);
          video.scrollIntoView({block: "nearest"});
        }}, `${fmt(start)}–${fmt(end)}`), h("small", {}, difference.label));
    });
    let originalStage = video;
    if (browserSource && !shared) applyPreviewCrop(video, s.browser_portrait.preview_crop);
    if (browserSource && x) {
      if (s.browser_portrait.horizontal_caption_band) {
        const band = horizontalCaptionBand(video, s.browser_portrait);
        originalStage = band.el;
        state.cleanup.push(band.destroy);
      } else {
        originalStage = h("div", {class:"stage"},video);
        const ass = parseAss(await (await fetch(x.ass_poetic || x.ass_literal || x.ass, {cache:"no-store"})).text());
        new SubOverlay(originalStage, video, ass, -source.start);
      }
    }
    if (browserSource) {
      if (originalStage === video) originalStage = h("div", {class:"stage"}, video);
      attachHorizontalWatermark(video.parentElement, video, s.watermark, source.start || 0, s.browser_portrait.preview_crop);
    }
    originalPanes.push(h("div", {class: "pane original-player"},
      originalStage || h("div", {class: "empty"}, "原片播放文件准备中，稍后刷新"),
      source.start ? h("small", {}, `此片段从单曲 ${fmt(source.start)} 开始`) : null,
      marks.length ? h("small", {}, "差异核对窗口 · 单曲片段时间（点击跳转）") : null, marks));
  }
  let finishedVideos;
  const comparisons = s.review_mode === "browser" ? [] : [
    [s.portrait_nonts60, "非 TS 成品插帧 · 1080 × 1920 · 60 fps", s.portrait_review?.released?.start ?? 0, "vertical/compare-nonts-1080p60.mp4", s.portrait_nonts60_format],
    [s.portrait_ts60, "TS 原片 · 1080 × 1920 · 60 fps", s.portrait_review?.released?.start ?? 0, "vertical/compare-ts-1080p60.mp4", s.portrait_ts60_format],
    [s.portrait_60, "竖屏对比 · 720 × 1280 · 60 fps 插帧版", 0, "vertical/compare-720p60.mp4", s.portrait_60_format],
  ];
  for (const [src, title, start, file, format] of comparisons) {
    if (!src) continue;
    const video = h("video", {src, controls: true, playsinline: true, preload: "none",
      class: "final-video portrait-comparison", "aria-label": title});
    player.addPeer?.(video);
    players.push({video, offset: -start, start, delay: () => 0});
    state.cleanup.push(() => { video.pause(); video.removeAttribute("src"); video.load(); });
    finishedVideos ??= h("div", {class: "portrait-comparisons"});
    finishedVideos.append(h("div", {class: "final-wrap portrait-final"},
      h("div", {class: "final-title"}, title), video, formatLabel(format), revealFinal(c, s, file)));
  }
  const released = s.portrait_review?.released;
  let releasePane;
  if (released) {
    const video = h("video", {src: released.url, controls: true, playsinline: true, preload: "none",
      poster: s.portrait_review.covers.find(c => c.file === released.cover)?.url,
      class: "final-video portrait-comparison", "aria-label": "审核通过的竖屏成品"});
    player.addPeer?.(video);
    players.push({video, offset: -released.start, delay: () => 0, start: released.start,
      end: s.slice ? s.slice[1] - s.slice[0] : undefined});
    state.cleanup.push(() => { video.pause(); video.removeAttribute("src"); video.load(); });
    releasePane = h("div", {class: "pane portrait-player"}, video, formatLabel(released.format), released.previous ? h("small", {}, "上一版成品") : null, revealFinal(c, s, "vertical/" + released.file));
    if (s.originals) {
      finishedVideos ??= h("div", {class:"portrait-comparisons"});
      finishedVideos.append(releasePane);
      releasePane = null;
    }
  }
  const lyricsPane = targets => h("div", {class: "pane lyrics-pane"},
    x ? expTable(x, targets) : h("div", {class: "empty"}, "还没有字幕（refine 阶段）"));
  const reviewLyrics = lyricsPane(players);
  const reviewPortrait = portraitPane || releasePane ? h("div", {class:"review-right"}, portraitPane, releasePane) : null;
  const {el:reviewLayout, reviewNotes} = reviewColumns(
    originalPanes.length ? originalPanes : [h("div", {class:"empty"}, "暂无横屏预览")],
    reviewPortrait, reviewLyrics, s, players);
  const postingWithCovers = postingWithCoversPanel(c, s, false);
  const sections = [
    ["预览精校", h("section", {}, reviewLayout, finishedVideos)],
    ["投稿成品", h("section", {}, submissionVersions(c, s))],
    ["投稿信息", h("section", {}, postingWithCovers.el)],
  ];
  const panels = sections.map(([, panel]) => panel);
  const tabs = h("div", {class: "song-tabs", role: "tablist", "aria-label": "单曲审核"});
  function selectTab(index) {
    if (index === 2) postingWithCovers.open();
    state.activeReviewVideo = index === 0 ? players[0]?.video : panels[index].querySelector("video");
    panels.forEach((panel, i) => {
      panel.hidden = i !== index;
      panel.setAttribute("role", "tabpanel");
      tabs.children[i].setAttribute("aria-selected", String(i === index));
      panel.querySelectorAll("video").forEach(video => {
        if (panel.hidden) video.pause();
        else if (video.preload === "none") video.preload = "metadata";
      });
    });
  }
  sections.forEach(([label], i) =>
    tabs.append(h("button", {role: "tab", onclick: () => selectTab(i)}, label)));
  if (parseRoute().slug !== route.slug || parseRoute().name !== route.name) return;
  selectTab(0);
  if (route.at != null && players[0]?.video) {
    players[0].video.currentTime = Math.max(0, players[0].offset + route.at + players[0].delay());
  }
  const head = songReviewHeader(s, tabs, context, groupedSingle ? context : c.info.title, s.is_single || groupedSingle);
  if (s.browser_portrait || portrait) {
    const url = new URL(location.href);
    if (showPortrait) url.searchParams.delete("portrait");
    else url.searchParams.set("portrait", "1");
    head.append(h("a", {class:"btn mini", href:url.href}, showPortrait ? "仅看横屏" : "查看竖屏预览"));
  }
  if (s.content_review?.hold_reason) {
    head.append(h("small", {class:"source-difference"}, s.content_review.hold_reason));
  }
  for (const finding of s.content_review?.findings || []) {
    const start = Math.max(0, finding.start - (s.slice?.[0] || 0));
    const end = Math.max(start, finding.end - (s.slice?.[0] || 0));
    head.append(h("button", {type:"button", class:"note-jump", onclick:()=>{
      const p = players.find(p=>p.video === state.activeReviewVideo) || players[0];
      if (!p?.video) return;
      p.video.currentTime = Math.max(0, start - 2 + p.offset + p.delay());
      p.video.play().catch(error=>{ if (error.name !== "AbortError") toast(error.message, false); });
    }}, h("strong", {}, `待核 ${fmt(start)}–${fmt(end)}`), h("span", {}, finding.reason)));
  }
  const chapterBar = s.full_concert_chapters?.chapters?.length
    ? fullConcertChapterBar(c.slug, s.full_concert_chapters, players, route)
    : null;
  const card = h("div", {class: "card song-review-card"}, head, chapterBar, ...panels);
  if (parseRoute().slug !== route.slug || parseRoute().name !== route.name) return;
  $("#view").replaceChildren(card);

}

function fullConcertChapterBar(slug, data, players, route) {
  let mode = "all"; // "all" | "gaps"
  const listEl = h("div", {class: "fc-chapters-list"});
  const btnAll = h("button", {type: "button", class: "on", onclick: () => { mode = "all"; render(); }}, `全部章节 (${data.chapters.length})`);
  const gapCount = data.chapters.filter(ch => ch.kind === "gap" && ch.cue_count > 0).length;
  const btnGaps = h("button", {type: "button", onclick: () => { mode = "gaps"; render(); }}, `仅看曲外讲话 (${gapCount}段 / ${data.total_gap_cues || 0}句)`);
  const btnRebuild = h("button", {type: "button", class: "btn mini", onclick: async () => {
    btnRebuild.disabled = true;
    btnRebuild.textContent = "重拼中…";
    try {
      const resp = await fetch(`/api/concerts/${encodeURIComponent(slug)}/full_concert/rebuild`, {method: "POST"});
      if (!resp.ok) throw new Error(await resp.text());
      const out = await resp.json();
      toast(`已秒级重拼全场字幕：${out.rebuilt.ready_songs}/${out.rebuilt.total_songs} 首歌 + ${out.rebuilt.gap_cues} 句曲外讲话`);
      renderSong(route);
    } catch (e) {
      toast("重拼失败：" + e.message, false);
    } finally {
      btnRebuild.disabled = false;
      btnRebuild.textContent = "同步最新单曲字幕";
    }
  }}, "同步最新单曲字幕");

  function render() {
    btnAll.classList.toggle("on", mode === "all");
    btnGaps.classList.toggle("on", mode === "gaps");
    const items = mode === "gaps"
      ? data.chapters.filter(ch => ch.kind === "gap" && ch.cue_count > 0)
      : data.chapters.filter(ch => ch.kind === "song" || ch.cue_count > 0);
    listEl.replaceChildren(...items.map(ch => h("button", {
      type: "button",
      class: `fc-chap-chip ${ch.kind === "gap" ? "fc-chap-gap" : "fc-chap-song"}${ch.ready ? " ready" : " pending"}`,
      title: `${fmt(ch.start_s)}–${fmt(ch.end_s)} · ${ch.cue_count} 条字幕`,
      onclick: () => {
        const p = players.find(x => x.video === state.activeReviewVideo) || players[0];
        if (!p?.video) return;
        p.video.currentTime = Math.max(0, ch.start_s + (p.offset || 0) + (p.delay ? p.delay() : 0));
        p.video.play().catch(err => { if (err.name !== "AbortError") toast(err.message, false); });
      }
    }, h("span", {class: "fc-chap-time"}, fmt(ch.start_s)), h("span", {}, ch.label))));
  }
  render();
  return h("div", {class: "fc-chapters-bar"},
    h("div", {class: "fc-chapters-head"},
      h("strong", {}, `全场章节导航（单曲就绪 ${data.ready_songs}/${data.total_songs} · 曲外讲话 ${data.total_gap_cues || 0} 句 · 共 ${data.total_units || 0} 条字幕）`),
      h("span", {class: "seg"}, btnAll, btnGaps),
      btnRebuild),
    listEl);
}

function notesPane(song, players) {
  const notes = (song.exp?.rows || []).filter(row => row.note && !row.removed && !row.watermark)
    .sort((a, b) => a.start - b.start);
  function entry(row) {
    const available = players.filter(p => p.video && row.start >= (p.start ?? 0) && row.start < (p.end ?? Infinity));
    const play = () => {
      const p = available.find(p => p.video === state.activeReviewVideo) || available[0];
      const at = Math.max(p.start ?? 0, row.start - 2);
      p.video.currentTime = Math.max(0, at + p.offset + p.delay());
      p.video.play().catch(error => { if (error.name !== "AbortError") toast(error.message, false); });
    };
    return h("button", {type:"button", class:"note-jump", disabled:!available.length,
      title:"从注释前 2 秒播放", onclick:play},
      h("strong", {}, fmt(row.start) + " · " + row.text), h("span", {}, row.note));
  }
  return h("section", {class:"post-info review-notes notes-only"},
    h("section", {class:"note-block"}, h("h3", {}, notes.length ? `备注（${notes.length}）` : "备注"),
      song.notes ? h("p", {}, song.notes) : null, ...notes.map(entry),
      !song.notes && !notes.length ? h("p", {}, "暂无备注") : null));
}

function attachHorizontalWatermark(picture, video, plan, offset, crop) {
  if (!plan?.items?.length) return;
  const mark = h("img", {src:"adele-logo.png", class:"preview-wm", alt:""});
  picture.append(mark);
  const box = crop || {x:0, y:0, w:1, h:1};
  let raf;
  function draw() {
    cancelAnimationFrame(raf);
    const t = video.currentTime + offset;
    const item = plan.items.find(m => t >= m.t && t < m.t + m.dur);
    if (item && video.videoHeight) {
      const ar = video.videoWidth * box.w / (video.videoHeight * box.h);
      const w = Math.min(video.clientWidth, video.clientHeight * ar), height = w / ar;
      const alpha = item.fade ? Math.min(1, (t-item.t)/item.fade, (item.t+item.dur-t)/item.fade) : 1;
      Object.assign(mark.style, {left:((video.clientWidth-w)/2 + w*(item.x-box.x)/box.w)+"px",
        top:((video.clientHeight-height)/2 + height*(item.y-box.y)/box.h)+"px",
        width:(w*plan.width/box.w)+"px", opacity:alpha*plan.opacity});
    } else mark.style.opacity = 0;
    if (!video.paused && !video.ended) raf = requestAnimationFrame(draw);
  }
  const events = ["play", "pause", "seeked", "timeupdate", "loadedmetadata"];
  events.forEach(event => video.addEventListener(event, draw));
  const resize = new ResizeObserver(draw);
  resize.observe(video);
  state.cleanup.push(() => {
    resize.disconnect(); cancelAnimationFrame(raf);
    events.forEach(event => video.removeEventListener(event, draw));
  });
}

function watermarkPane(song) {
  const marks = song.watermark?.items || [];
  const pct = value => `${Math.round(value * 100)}%`;
  return h("section", {class:"watermark-block"}, h("h3", {}, "水印信息"),
    marks.length ? h("p", {}, `宽度 ${pct(song.watermark.width ?? .12)} · 不透明度 ${pct(song.watermark.opacity ?? .6)}`) : null,
    ...marks.map(mark => h("p", {}, `${fmt(mark.t)} – ${fmt(mark.t + mark.dur)}`,
      h("br"), `距左 ${pct(mark.x)} · 距顶 ${pct(mark.y)}`,
      h("br"), `淡入淡出各 ${mark.fade} 秒`)),
    !marks.length ? h("p", {}, "暂无水印记录") : null);
}

function lightbox(src) {
  const close = () => { box.remove(); window.removeEventListener("keydown", onKey, true); };
  const onKey = (e) => { if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); close(); } };
  const box = h("div", { class: "lightbox", onclick: (e) => { if (e.target === box) close(); } },
    h("img", { src }),
    h("button", { class: "lb-close", title: "关闭（Esc）", onclick: close }, "×"));
  window.addEventListener("keydown", onKey, true);
  document.body.append(box);
}

// 右下角短暂提示（几秒后自动消失）
function toast(msg, ok = true) {
  const el = h("div", { class: `toast${ok ? "" : " err"}` }, msg);
  document.body.append(el);
  setTimeout(() => el.remove(), 4000);
}

// 圆形半透明的向下箭头按钮（SVG 要用 innerHTML，h() 的 createElement 画不出 SVG）
function dlButton(attrs) {
  const el = h("span", attrs);
  el.innerHTML = '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2.4" '
    + 'stroke-linecap="round" stroke-linejoin="round"><path d="M12 4v12M6 11l6 6 6-6M5 20h14"/></svg>';
  return el;
}

function coverPane(s) {
  if (state.concert.has_cover_pool) {
    return { el: h("div", { class: "pane" }, h("div", { class: "section-label" }, "封面",
      h("span", { class: "cover-selection-status" + (s.cover_selected ? " selected" : "") },
        s.cover_selected ? "已选择" : "未选择"))) };
  }
  const entry = s.review_entry || {};
  const st = { chosen: s.selected_cover_id || entry.cover || null, ratio: "169" };
  const box = h("div", { class: "covers" });
  const selectionStatus = h("span", { class: "cover-selection-status", role: "status", "aria-live": "polite" });
  const draw = () => {
    const selected = Boolean(st.chosen || s.cover_selected);
    selectionStatus.textContent = selected ? "已选完封面" : "尚未选择封面";
    selectionStatus.classList.toggle("selected", selected);
    const summary = state.concert?.songs.find((item) => item.name === s.name);
    if (summary && summary.cover_selected !== selected) {
      summary.cover_selected = selected;
      renderSidebar(parseRoute());
    }
    box.className = `covers${st.ratio === "43" ? " r43" : ""}`;
    const card = (x) => {
      const src = st.ratio === "43" && x.file_4x3 ? x.file_4x3 : x.file;
      const top = x.rank != null && x.rank <= 3;
      return h("button", {
        class: `cover${x.id === st.chosen ? " on" : ""}${top ? " best" : ""}`,
        title: `${x.id}${x.score != null ? ` · 分数 ${x.score.toFixed(2)}` : ""}${x.why ? ` · ${x.why}` : ""}（双击看大图）`,
        onclick: async () => {
          if (st.saving) return;
          st.saving = true;
          try {
            const slug = parseRoute().slug;
            await api(`/api/concerts/${slug}/songs/${s.name}/review`, { cover: x.id });
            st.chosen = x.id; s.cover_selected = true; draw();
            await refreshPosting(s, slug);
          } catch (err) { toast(`封面保存失败：${err.message || err}`, false); }
          finally { st.saving = false; }
        },
        ondblclick: () => lightbox(src),
      }, h("img", { src: coverThumbnail(src), loading: "lazy" }),
      top ? h("span", { class: "rk" }, `#${x.rank}`) : null,
      x.t != null ? h("span", { class: "ct" }, `${SHOT[x.id.split("_")[0]] || ""} ${hms(x.t)}`.trim()) : null,
      x.id === st.chosen ? h("span", { class: "pick" }, "已选") : null,
      top && x.why ? h("span", { class: "why" }, x.why) : null,
      // 下载：16:9 + 4:3 两张 PNG 存到这首歌的 post/ 目录（按钮在 button 里面，不能再嵌 button）
      dlButton({
        class: "dl", role: "button", title: "下载到 post/（16:9 + 4:3 PNG）",
        ondblclick: (e) => e.stopPropagation(),
        onclick: async (e) => {
          e.stopPropagation();
          const b = e.currentTarget;
          if (b.classList.contains("busy")) return;
          b.classList.add("busy");
          try {
            const slug = parseRoute().slug;
            const r = await api(`/api/concerts/${slug}/songs/${s.name}/cover_download`, { id: x.id });
            st.chosen = x.id; draw();
            await refreshPosting(s, slug);
            toast(`已保存：${r.saved.join("、")}`);
          } catch (err) {
            b.classList.remove("busy");
            toast(`下载失败：${err.message || err}`, false);
          }
        },
      }));
    };
    const groups = [];
    const group = (label, rows) => { if (rows.length) groups.push([label, rows]); };
    const original = s.covers.filter(x => !x.reconstructed);
    const recommended = original.filter(x => x.rank != null && x.rank <= 3);
    group("算法推荐 Top3", recommended);
    const remaining = original.filter(x => !recommended.includes(x));
    for (const kind of [...new Set(remaining.map(x => x.id.split("_")[0]))]) {
      group(SHOT[kind] || "其他候选", remaining.filter(x => x.id.startsWith(kind + "_")));
    }
    group("重构版本", s.covers.filter(x => x.reconstructed));
    box.replaceChildren(...(s.covers.length ? groups.flatMap(([label, xs]) =>
      xs.length ? [label ? h("div", { class: "cover-group" }, label) : null, ...xs.map(card)].filter(Boolean) : [])
      : [h("div", { class: "placeholder" }, "还没有候选封面（package 阶段）")]));
  };
  draw();
  const sw = h("div", { class: "seg", role:"tablist", "aria-label":"B站封面比例" }, ...[["43", "首页推荐封面（4:3）"], ["169", "个人空间封面（16:9）"]].map(([k, l]) =>
    h("button", { class: k === st.ratio ? "on" : null, role:"tab", "aria-selected":String(k === st.ratio), "data-k": k, onclick: () => {
      st.ratio = k; draw();
      sw.querySelectorAll("button").forEach((b) => { b.classList.toggle("on", b.dataset.k === k); b.setAttribute("aria-selected", String(b.dataset.k === k)); });
    } }, l)));
  return { el: h("div", { class: "pane" }, h("div", { class: "section-label" }, "候选封面（点选一张）", selectionStatus, sw), box), state: st };
}

async function videoPane(c, s, at) {
  if (!s.preview || !s.preview_span) {
    const el = h("div", { class: "pane" }, h("div", { class: "placeholder" }, "还没有字幕预览版（preview 阶段）"));
    return { el, video: null, offset: 0, setAss: null, delay: () => 0 };
  }
  // 预览视频 = 整场 [clip0, clip1]（歌的前后各多留 10s）；整场时间 = clip0 + 播放时间
  const [clip0, clip1] = s.preview_span;
  const now = () => clip0 + video.currentTime;
  const seekAbs = (t) => { video.currentTime = Math.max(0, Math.min(clip1 - clip0, t - clip0)); };
  const subOffset = (s.slice ? s.slice[0] : s.start) - clip0;   // 字幕时间 0 = 切音频时的片段起点
  const edges = { start: s.start, end: s.end };
  const video = h("video", { src: s.preview, controls: true, preload: "none", playsinline: true,
    controlslist: "nofullscreen", disablepictureinpicture: true });
  applyPreviewCrop(video, s.browser_portrait?.preview_crop);
  // 左上角（logo_corner = right 时右上角）叠朝阳 Adele 的 logo（只是预览：和成品 render.py 一样的比例和位置——宽度约为画面的 10.25%、离画面内容左上角 15/3840；
  // 宽银幕片源上下有黑边，放在内容区域 s.box 里，不放在黑边上；不改视频文件，只是一张图片叠在播放器上）
  const stage = h("div", {class:"stage"}, video);
  attachHorizontalWatermark(stage, video, s.watermark, -subOffset, s.browser_portrait?.preview_crop);
  video.addEventListener("loadedmetadata", () => seekAbs(at != null ? (s.slice ? s.slice[0] : s.start) + at : edges.start), { once: true });
  video.addEventListener("dblclick", () => toggleFullscreen(stage));
  state.video = video;

  let overlay = null;   // 字幕叠加层：setAss 第一次调用时建
  const subSwitch = h("div", { class: "seg" }, ...[["both", "双语"], ["off", "关"]].map(([m, label]) =>
    h("button", { "data-m": m, class: m === "both" ? "on" : null, onclick: () => {
      overlay && overlay.setMode(m);
      subSwitch.querySelectorAll("button").forEach((b) => b.classList.toggle("on", b.dataset.m === m));
    } }, label)));

  const el = h("div", { class: "pane" },
    // 字幕预览版：720p 预览视频 + 网页上叠字幕（只用来核字幕和边界，不是成品；成品 4K 在下面）
    h("div", { class: "pane-title" }, "字幕预览版", h("span", { class: "pane-sub" },
      "预览字幕字号较大，位置靠近画面中间，用于核对字幕和起止点。成品字幕整体靠近画面下沿，并额外加一行中文。")),
    stage, formatLabel(s.preview_format),
    h("div", { class: "toolbar tight" },
      h("div", { class: "spacer" }),
      subSwitch,
      h("button", { class: "btn", onclick: () => toggleFullscreen(stage) }, "⛶")));
  // 成品（4K60、字幕和水印已经烧进画面）：放在预览下方直接播；成品目录里有别的编码版本（对比用）也各放一个播放器。
  // 所有视频同时只播一个
  const players = [video];
  // 整行横跨页面，一行两列：成品视频 + 右边的 B 站投稿 JSON
  const finals = (s.finals || []).length ? h("div", { class: "finals" }) : null;
  const solo = (v) => v.addEventListener("play", () => players.forEach((x) => x !== v && x.pause()));
  solo(video);
  for (const f of s.finals || []) {
    const fin = h("video", { src: f.url, controls: true, preload: "none", playsinline: true, class: "final-video" });
    players.push(fin);
    solo(fin);
    // 成品在本机的完整路径：可以复制，或者直接在 Finder 里定位到这个文件
    const copyBtn = h("button", { class: "btn", onclick: async () => {
      try { await navigator.clipboard.writeText(f.path); copyBtn.textContent = "已复制"; } catch (e) { copyBtn.textContent = "复制失败"; }
      setTimeout(() => { copyBtn.textContent = "复制路径"; }, 1500);
    } }, "复制路径");
    const revealBtn = revealFinal(c, s, f.file);
    // 完整路径默认隐藏（长路径会折行，两列视频就对不齐了），点「显示路径」再展开
    const pathCode = h("code", { hidden: true }, f.path);
    const pathBtn = h("button", { class: "btn", onclick: () => {
      pathCode.hidden = !pathCode.hidden;
      pathBtn.textContent = pathCode.hidden ? "显示路径" : "隐藏路径";
    } }, "显示路径");
    finals.append(h("div", { class: "final-wrap" }, h("div", { class: "final-title" }, `成品 4K60 · ${f.label} · ${f.gb} GB（字幕和水印已烧进画面）`),
      h("div", { class: "final-path" }, pathBtn, copyBtn, revealBtn, pathCode), fin, formatLabel(f.format)));
  }

  // 加载字幕文件，叠在预览视频上
  const setAss = async (url) => {
    if (!url) { if (overlay) { overlay.setAss({ ...overlay.ass, events: [] }); overlay.tick(); } return; }
    const ass = parseAss(await (await fetch(url, { cache: "no-store" })).text());
    if (overlay) overlay.setAss(ass);
    else overlay = new SubOverlay(stage, video, ass, subOffset);
    overlay.tick();   // 里面会立即画一次（视频可能已经跳到位，暂停时不会再有 timeupdate）
  };
  return { el, finals, video, offset: subOffset, setAss,
    addPeer(peer) { players.push(peer); solo(peer); }, delay: () => 0 };
}

// 逐句字幕与 Genius 原句对照
// 语言用国旗显示（鼠标停上去看语言名）
const LANG = { en: ["🇬🇧", "英语"], es: ["🇪🇸", "西班牙语"], it: ["🇮🇹", "意大利语"], pt: ["🇵🇹", "葡萄牙语"], fr: ["🇫🇷", "法语"],
  ja: ["🇯🇵", "日语"], zh: ["🇨🇳", "中文"], ko: ["🇰🇷", "韩语"] };
const flag = (l) => (LANG[l] ? LANG[l][0] : l || "");
const langLabel = (r) => h("span", { class: "lang", title: LANG[r.lang] ? LANG[r.lang][1] : r.lang || "" }, flag(r.lang));
// 唱法：唱 / 说唱 / 讲话（按音高稳定度 + 语速判断）
const STYLE = { sing: ["唱", ""], rap: ["说唱", "rap"], speech: ["讲话", "speech"], crowd: ["观众合唱?", "crowd"],
  title: ["歌名歌手", ""], wm: ["水印", "wm"], crowd_ok: ["观众合唱", "crowd"], crowdseg: ["合唱检测", "crowdseg"] };
const styleLabel = (r) => h("span", { class: `style ${r.speech && r.verdict !== "title" ? "speech" : (STYLE[r.style] || ["", ""])[1]}`,
  title: r.style === "crowd" ? `人声左右声道相关性比本首中位低 ${-r.steady}（观众合唱是现场环境话筒收的，左右差别大），而且没有很准地对上 Genius；估计，请审听`
    : r.steady != null ? `音高稳定度 ${r.steady}（唱歌停在音上，高；说唱 / 讲话音高一直在滑，低）` : "" },
  r.speech && r.verdict !== "title" ? "讲话" : (STYLE[r.style] || [""])[0]);
function expTable(x, players) {
  const offset = players[0]?.offset || 0;
  const data = x.rows;
  const displayCaption = (text, row) => speechCaptionText(text || "", row.speech && row.verdict !== "title");
  // 直译版中文（只显示，不在页面上编辑：修改都通过对话由我改定稿表）：定稿 / 审校改过的标出来，顶部注释挂在下面
  const zh2Cell = (r) => {
    const issues = r.zh_issues || [];
    const badge = [r.zh_locked ? h("span", { class: "zh-badge locked", title: "你定稿的译法" }, "定稿") : null,
      issues.length ? h("span", { class: "zh-badge rev", title: issues.map((i) => `${i.type}：${i.problem}\n原：${i.from}\n改：${i.fix}`).join("\n\n") },
        "审校改") : null];
    const td = h("td", { class: "zh zh2" },
      displayCaption(r.zh2, r), ...badge, r.note ? h("div", { class: "note-line" }, r.note) : null);
    return td;
  };
  const hasZh2 = data.some((r) => r.zh2);
  const hasZh3 = data.some((r) => r.zh3);   // 诗意版
  const M = x.models || { asr: "qwen-audio-3.1-asr-flash" };
  const softenPill = (r) => r.softened
    ? h("span", {
        class: "zh-badge softened",
        title: [
          "合规委婉二次翻译（悬停对照原句）",
          r.orig_before ? `原句：${r.orig_before}` : "",
          r.zh_before ? `原译：${r.zh_before}` : "",
        ].filter(Boolean).join("\n"),
      }, "柔化译")
    : null;
  const rows = data.map((r) => h("tr", {
    class: [r.removed ? "removed" : "", r.speech ? "speech" : "", r.softened ? "row-softened" : "", `v-${r.verdict}`].join(" ").trim(),
    onclick: () => {
      if (r.start_ms == null) return;
      const active = players.find(p => p.video === state.activeReviewVideo) || players[0];
      const coversTime = p => p?.video && !(r.start < p.start || r.start >= p.end);
      const target = coversTime(active) ? active : players.find(coversTime);
      if (!target) return;
      activate(target);
      if (r.watermark) { target.video.pause(); target.video.currentTime = target.offset + (r.start + r.end) / 2; return; }
      target.video.currentTime = Math.max(0, target.offset + r.start + target.delay());
      target.video.play().catch(error => { if (error.name !== "AbortError") toast(error.message, false); });

    },
  },
  // 时间按左边播放器的时间显示（预览视频比这首歌多留了开头，字幕时间 + offset 才和播放器对得上）
  h("td", { class: "t timing-meta" },
    h("span", {title: r.start_ms != null ? `歌曲内 ${fmtMs(r.start_ms)}` : ""},
      r.start_ms != null ? fmtMs(r.start_ms + Math.round((offset || 0) * 1000)) : "–"),
    langLabel(r), styleLabel(r)),
  h("td", { class: "g gcol" }, r.genius || (r.verdict === "title" || r.speech ? "" : h("span", { class: "none" }, "（Genius 没有）"))),
  h("td", { class: "heard" }, r.verdict === "title" ? h("span", { class: "none" }, r.strategy) : r.qwen || ""),
  h("td", { class: "o" }, displayCaption(r.text, r) || h("span", { class: "none" }, "（没有字幕）"),
    r.credit ? h("div", { class: "credit" }, r.credit) : null,
    // 合唱检测行：这一段排进去的合唱字幕（时间按播放器时间）
    ...(r.crowdseg ? [["合唱字幕", r.crowd_lines]].filter(([, ls]) => ls).map(([label, ls]) =>
      h("div", { class: "seg-lines" }, h("div", { class: "seg-label" }, label),
        ...(ls.length ? ls.map((l) => h("div", {}, h("span", { class: "seg-t" }, fmtMs(Math.round((l.start + (offset || 0)) * 1000))), l.text))
          : [h("div", { class: "none" }, "（没有）")]))) : [])),
  ...(hasZh3 ? [h("td", { class: "zh zh3" }, displayCaption(r.zh3, r), softenPill(r))] : []),
  hasZh2 ? zh2Cell(r) : h("td", { class: "zh" }, displayCaption(r.zh, r), !hasZh3 ? softenPill(r) : null)));
  const wrap = h("div", { class: "table-wrap" }, h("table", { class: "lines-table exp-table" },
    h("thead", {}, h("tr", {}, h("th", {title:"时间 / 语言 / 唱法"}, "时间"),
      h("th", { class: "gcol" }, "Genius 原句"), h("th", {}, M.asr),
      h("th", {}, "校准字幕"),
      ...(hasZh3 ? [h("th", { title: `诗意版：${x.zh3_model || ""}` }, "诗意版")] : []),
      h("th", { title: hasZh2 ? `翻译：${x.zh2_model || ""}` : "" }, hasZh3 ? "直译版" : "中文"))),
    h("tbody", {}, ...rows)));
  let last = -1;
  function highlight(player) {
    if (!wrap.isConnected || state.activeReviewVideo !== player.video) return;
    const t = player.video.currentTime - player.offset - player.delay();
    const i = data.findIndex(r => !r.removed && !r.watermark && !r.crowdseg && t >= r.start && t < r.end);
    if (i === last) return;
    if (last >= 0) rows[last].classList.remove("now");
    last = i;
    if (i >= 0) {
      rows[i].classList.add("now");
      wrap.scrollTo({top: rows[i].offsetTop - wrap.clientHeight / 2, behavior: "smooth"});
    }
  }
  function activate(player) {
    state.activeReviewVideo = player.video;
    for (const other of players) if (other !== player) other.video?.pause();
    highlight(player);
  }
  for (const player of players) {
    if (!player.video) continue;
    player.video.addEventListener("play", () => activate(player));
    player.video.addEventListener("pointerdown", () => activate(player));
    player.video.addEventListener("focus", () => activate(player));
    player.video.addEventListener("timeupdate", () => highlight(player));
  }
  return h("div", { class: "lines" }, wrap);
}

const fmtMs = (ms) => `${Math.floor(ms / 60000)}:${String(Math.floor(ms / 1000) % 60).padStart(2, "0")}.${String(ms % 1000).padStart(3, "0")}`;

function coverThumbnail(url) {
  return url ? url + (url.includes("?") ? "&" : "?") + "thumb=1" : undefined;
}

async function viewAlbumCovers(route) {
  $("#view").replaceChildren(h("p", {class:"hint"}, "正在加载合集信息和封面…"));
  const endpoint = `/api/concerts/${route.slug}/album_covers?fresh=true`;
  const controller = new AbortController();
  const cacheKey = "album-covers-bili-v3:" + route.slug;
  let revision, loading = false, collectionDirty = false;
  try {
    const cached = localStorage.getItem(cacheKey);
    if (cached) {
      drawAlbum(JSON.parse(cached));
      revision = cached;
    }
  } catch { /* 无可用缓存时从接口读取 */ }
  async function refresh() {
    if (loading || collectionDirty || controller.signal.aborted || document.hidden || $("#view dialog[open]")) return;
    loading = true;
    try {
      const response = await fetch(endpoint, {cache:"no-store", signal:controller.signal});
      if (!response.ok) throw new Error(String(response.status));
      const data = await response.json();
      if (controller.signal.aborted || parseRoute().slug !== route.slug || parseRoute().name !== route.name) return;
      const next = JSON.stringify(data);
      if (next !== revision && !collectionDirty && !$("#view dialog[open]")) {
        drawAlbum(data);
        revision = next;
        try { localStorage.setItem(cacheKey, next); } catch { /* 浏览器存储不可用 */ }
      }
    } catch (error) {
      if (error.name !== "AbortError" && !revision) throw error;
    } finally { loading = false; }
  }
  const recheck = () => refresh().catch(error => toast("封面刷新失败：" + error.message, false));
  const clickAlbum = event => {
    const link = event.target.closest("a");
    if (link && link.hash === location.hash) recheck();
  };
  document.addEventListener("click", clickAlbum);
  state.cleanup.push(() => {
    controller.abort();
    document.removeEventListener("click", clickAlbum);
  });
  await refresh();

  function drawAlbum(data) {
    const dialog = h("dialog", {class:"album-cover-dialog", "aria-label":"封面放大预览",
      onclose:recheck, onclick:event => { if (event.target === dialog) dialog.close(); }});
    function enlarge(cover) {
      dialog.replaceChildren(h("img", {src:cover.url, alt:cover.title}),
        h("a", {class:"btn mini", href:cover.url, download:cover.title + "-" + cover.url.split("?")[0].split("/").pop()}, "下载当前封面"),
        h("button", {type:"button", class:"pool-frame-close", "aria-label":"关闭放大", onclick:()=>dialog.close()}, "×"));
      dialog.showModal();
    }
    const info = data.collection;
    const collection = h("section", {class:"collection-panel"});
    if (info) {
      const status = h("span", {class:"hint", role:"status", "aria-live":"polite"});
      const dirty = () => { collectionDirty = true; status.textContent = "有未保存的修改"; };
      const title = h("input", {id:"collection-title", value:info.title, required:true,
        oninput:() => { title.value = Array.from(title.value).slice(0, 50).join(""); dirty(); updateCounts(); }});
      const description = h("textarea", {id:"collection-description", rows:5,
        oninput:() => { description.value = Array.from(description.value).slice(0, 500).join(""); dirty(); updateCounts(); }}, info.description);
      const titleCount = h("small", {class:"collection-count"});
      const descriptionCount = h("small", {class:"collection-count"});
      function updateCounts() {
        titleCount.textContent = `${Array.from(title.value).length}/50`;
        descriptionCount.textContent = `${Array.from(description.value).length}/500`;
      }
      updateCounts();
      const copyField = (label, input) => h("button", {type:"button", class:"btn mini posting-copy", onclick:async event => {
        const button = event.currentTarget;
        try { await navigator.clipboard.writeText(input.value); button.textContent = "已复制"; }
        catch { toast("复制失败", false); }
      }}, label);
      let sectionsEnabled = info.sections_enabled;
      const sectionOptions = h("fieldset", {class:"collection-sections"}, h("legend", {}, "分组（小节）"),
        ...[[true, "开启"], [false, "关闭"]].map(([value, label]) => h("label", {},
          h("input", {type:"radio", name:"collection-sections", value:String(value), checked:sectionsEnabled === value,
            onchange:() => { sectionsEnabled = value; dirty(); }}), label)));
      const preview = h("div", {class:"collection-cover-preview"});
      const showCover = (url, path) => {
        preview.replaceChildren(...(url ? [h("button", {type:"button", class:"album-cover-image landscape",
          onclick:()=>enlarge({url, title:title.value + " · 合集封面"})}, h("img", {src:url, alt:title.value + " 合集封面", onerror:()=>{ status.textContent = "合集封面加载失败，请重新保存或刷新重试"; }})),
          h("a", {class:"btn mini", href:url, download:"B站合集封面.jpg"}, "下载合集封面"),
          h("div", {class:"collection-image-path"}, h("small", {class:"hint"}, "图片路径"),
            h("code", {}, path || "—"), copyField("复制图片路径", {value:path || ""}))] :
          [data.artist_collection
            ? h("div", {class:"album-cover-missing landscape", role:"img", "aria-label":"暂无合集封面"})
            : h("p", {class:"hint"}, "当前还没有 B站横屏封面对应的 AI 原始帧，生成后将自动使用第一张。")]));
      };
      showCover(info.cover_url, info.cover_path);
      const save = h("button", {type:"submit", class:"btn primary"}, "保存合集信息并更新封面");
      const form = h("form", {class:"collection-form", onsubmit:async event => {
        event.preventDefault();
        if (!title.value.trim() || Array.from(title.value).length > 50 || Array.from(description.value).length > 500) {
          toast("请填写 50 字符以内的标题和 500 字符以内的简介", false); return;
        }
        save.disabled = true;
        try {
          const saved = await api(`/api/concerts/${route.slug}/collection`, {title:title.value,
            description:description.value, sections_enabled:sectionsEnabled});
          title.value = saved.title;
          updateCounts();
          collectionDirty = false;
          // Keep the saved fields in cache even when returning to this page offline.
          data.collection = saved;
          revision = JSON.stringify(data);
          try { localStorage.setItem(cacheKey, revision); } catch { /* 无可用存储 */ }
          showCover(saved.cover_url, saved.cover_path);
          status.textContent = "已保存";
        } catch (error) { status.textContent = "保存失败：" + error.message; }
        finally { save.disabled = false; }
      }},
        h("div", {class:"collection-field"}, h("label", {for:"collection-title"}, "合集标题 *"), title,
          h("div", {class:"collection-field-meta"}, titleCount, copyField("复制标题", title))),
        h("div", {class:"collection-field"}, h("label", {for:"collection-description"}, "合集简介"), description,
          h("div", {class:"collection-field-meta"}, descriptionCount, copyField("复制简介", description))),
        sectionOptions,
        h("div", {class:"collection-actions"}, save, status));
      collection.append(h("h3", {}, "B站合集信息"), h("div", {class:"collection-layout"}, form,
        h("div", {}, h("h4", {}, "合集封面 · B站 16:9"), preview)));
    }
    const numberedCovers = data.covers.map((cover, index) => ({...cover,
      number:Number.isInteger(cover.number) ? cover.number : index}))
      .sort((a, b) => a.number - b.number);
    const renderCover = cover => {
      const copy = h("button", {type:"button", class:"btn mini posting-copy album-copy-name", "aria-label":"复制名字 " + cover.title,
        onclick:async () => {
          try { await navigator.clipboard.writeText([cover.title, data.title].filter(Boolean).join(" ")); copy.textContent = "已复制"; }
          catch { copy.textContent = "复制失败"; }
        }}, "复制");
      return h("article", {class:"album-cover-item"},
        cover.updated ? h("div", {class:"album-cover-updated", title:"封面更新时间（年月日时分）"}, cover.updated) : null,
        ...[[cover.url, "B站 16:9", "landscape"], [cover.bili_4x3_url, "B站 4:3", "bili-4x3"]].map(([url, label, layout]) => {
          const title = cover.title + " · " + label;
          return url ? h("button", {type:"button", class:"album-cover-image " + layout, title,
            onclick:()=>enlarge({url, title})}, h("img", {src:coverThumbnail(url), alt:title, loading:"lazy", decoding:"async"}))
            : h("div", {class:"album-cover-missing " + layout, role:"img", "aria-label":"暂无" + label + "封面"},
                data.artist_collection ? null : "暂无" + label + "封面");
        }),
        h("div", {class:"album-cover-caption"},
          h("a", {href:`#/${route.slug}/${cover.name}`, title:cover.title}, String(cover.number).padStart(2,"0") + " " + cover.title),
          complianceBadge(cover.compliance, { compact: true }), copy),
        complianceRiskChips(cover.compliance, 2));
    };
    let coverItems;
    if (data.artist_collection) {
      const current = numberedCovers.filter(isCurrentBatchSong);
      const history = numberedCovers.filter(cover => !isCurrentBatchSong(cover));
      coverItems = [];
      if (current.length) coverItems.push(h("h4", {class:"album-batch-heading"}, "当前曲目"), ...current.map(renderCover));
      if (history.length) coverItems.push(h("h4", {class:"album-batch-heading song-batch-divider"}, "历史曲目"), ...history.map(renderCover));
    } else {
      coverItems = numberedCovers.map(renderCover);
    }
    const grid = h("div", {class:"album-cover-grid"}, ...coverItems);
    const copyLabel = data.artist_collection ? "复制歌手名称" : "复制演唱会名称";
    const copyConcert = h("button", {type:"button", class:"btn mini posting-copy", "aria-label":copyLabel, onclick:async () => {
      try { await navigator.clipboard.writeText(data.title); copyConcert.textContent = "已复制"; }
      catch { copyConcert.textContent = "复制失败"; }
    }}, copyLabel);
    const blockedN = data.covers.filter(x => x.compliance?.effective_level === "block").length;
    const reviewN = data.covers.filter(x => x.compliance?.effective_level === "review").length;
    const passN = data.covers.filter(x => x.compliance?.effective_level === "pass").length;
    const complianceBar = (blockedN || reviewN || passN) ? h("div", { class: "album-compliance-summary" },
      h("span", { class: "album-compliance-label" }, "AI 合规分级概览："),
      blockedN ? h("span", { class: "compliance-badge level-block" }, complianceShieldSvg("block"), `高危拦截 ${blockedN}`) : null,
      reviewN ? h("span", { class: "compliance-badge level-review" }, complianceShieldSvg("review"), `中风险 ${reviewN}`) : null,
      passN ? h("span", { class: "compliance-badge level-pass" }, complianceShieldSvg("pass"), `安全 ${passN}`) : null) : null;
    const poolLink = state.concert?.has_cover_pool
      ? h("a", { class: "btn mini", href: `#/${route.slug}/~covers`, title: "整场演唱会的画面都能给任何一首当封面" }, "打开整场封面池 ↗")
      : null;
    $("#view").replaceChildren(h("section", {class:"card album-covers"},
      h("div", {class:"card-head"}, h("strong", {}, "合集信息和全部封面信息"),
        h("small", {}, data.title + " · 上方 B站 16:9 · 下方 B站 4:3 · 两版齐全 " + data.covers.filter(cover=>cover.url && cover.bili_4x3_url).length + "/" + data.covers.length), copyConcert, poolLink),
      complianceBar, collection, h("h3", {class:"album-all-heading"}, "全部封面信息"), grid, dialog));
  }
}

// ---------------------------------------------------------------- 封面池（整场挑封面）

// 整场演唱会挑出来的画面（workflow/live/cover_pool.py）：点一下标记「适合做封面」，再点取消；
// 标记完跟我说，我把标记的画面随机分给这次要做的歌（cover_pool assign），每首按当前歌名排好 3:4 竖封面和同帧 4:3 横封面 存成封面
async function viewCoverPool(route) {
  const c = state.concert;
  document.title = "Adele";
  const { frames, songs, selected = [], quality_stage } = await api(`/api/concerts/${c.slug}/cover_pool`);
  const titleOf = Object.fromEntries(c.songs.map((s) => [s.name, s.title]));
  const st = { kind: "all" };
  const kindBar = h("div", { class: "seg" });
  const count = h("span", { class: "hint" });
  const grid = h("div", { class: "covers pool raw-pool-grid" });
  const upd = () => {
    const n = frames.filter((f) => f.marked).length;
    count.textContent = `共 ${frames.length} 张合格原片候选 · 已标记 ${n} 张 · 待分配 ${songs.length} 首${["checking", "extracting"].includes(quality_stage) ? " · 正在筛选补充" : ""}`;
  };
  const dialog = h("dialog", {class:"pool-frame-dialog", "aria-label":"原片候选帧放大",
    onclick:event=>{if(event.target===dialog)dialog.close();}});
  const buttons = new Map();
  async function toggle(f) {
    if(f.busy)return;
    f.busy=true;
    try {
      await api(`/api/concerts/${c.slug}/cover_pool/mark`, {file:f.file,on:!f.marked});
      f.marked=!f.marked;
      for(const button of buttons.get(f.file)||[]) {
        button.setAttribute("aria-pressed",String(f.marked));
        button.textContent=f.marked?"✓":"选定";
        button.closest(".pool-frame-card")?.classList.toggle("on",f.marked);
      }
      upd();
    } catch(err) {toast(`标记失败：${err.message||err}`,false);}
    finally {f.busy=false;}
  }
  function pickButton(f) {
    const button=h("button",{type:"button",class:"pool-frame-pick","aria-label":"选定原片帧 "+hms(f.t),
      "aria-pressed":String(f.marked),onclick:event=>{event.stopPropagation();toggle(f);}},f.marked?"✓":"选定");
    if(!buttons.has(f.file))buttons.set(f.file,[]);
    buttons.get(f.file).push(button);return button;
  }
  function enlarge(f) {
    dialog.replaceChildren(h("img",{src:f.url,alt:"原片候选帧 "+hms(f.t)}),pickButton(f),
      h("button",{type:"button",class:"pool-frame-close","aria-label":"关闭放大",onclick:()=>dialog.close()},"×"));
    dialog.showModal();
  }
  const card = f => h("div",{class:`cover pool-frame-card${f.marked?" on":""}`,onclick:()=>enlarge(f)},
    h("button",{type:"button",class:"pool-frame-image",title:f.why||"点击放大原片帧"},
      h("img",{src:coverThumbnail(f.url),alt:"原片候选帧 "+hms(f.t),loading:"lazy"})),
    h("span",{class:"ct"},hms(f.t)),pickButton(f));
  const draw = () => {
    kindBar.replaceChildren(...[["all", "全部"], ["closeup", "特写"], ["half", "半身"], ["scene", "舞台"]].map(([k, l]) =>
      h("button", { class: k === st.kind ? "on" : null, onclick: () => { st.kind = k; draw(); } }, l)));
    const xs = frames.filter((f) => st.kind === "all" || f.kind === st.kind);
    grid.replaceChildren(...(xs.length ? xs.map(card)
      : [h("div", { class: "placeholder" }, frames.length ? "这一类没有画面" : "这场演唱会还没有可挑选的画面")]));
  };
  // 标记完成：标记的画面随机分给要做的歌，每首按歌名排好存成封面；结果列在按钮下面
  const result = h("div", { class: "covers pool selected-portrait-pool" });
  const selectedLabel = h("div", { class: "section-label" });
  const ratioTabs = h("div", {class:"song-tabs",role:"tablist","aria-label":"已选封面比例"});
  let selectedRows = selected;
  let wide = false;
  const showSelected = (rows) => {
    selectedRows = rows;
    selectedLabel.hidden = ratioTabs.hidden = result.hidden = !rows.length;
    selectedLabel.textContent = `已选封面（${rows.length}首）`;
    result.classList.toggle("r43", wide);
    Array.from(ratioTabs.children).forEach((tab, i) => tab.setAttribute("aria-selected", String(Boolean(i) === wide)));
    result.replaceChildren(...rows.filter(x => !wide || x.file_4x3).map(x => {
      const url = wide ? x.file_4x3 : x.file;
      return h("button", {class:"cover", title:x.title, onclick:() => lightbox(url)},
        h("img", {src:coverThumbnail(url), alt:x.title, loading:"lazy"}), h("span", {class:"ct"}, x.title));
    }));
  };
  ["竖封面3:4", "横封面4:3"].forEach((label, i) => ratioTabs.append(h("button", {type:"button", role:"tab",
    onclick:() => { wide = Boolean(i); showSelected(selectedRows); }}, label)));
  showSelected(selected);
  const done = h("button", { class: "btn ok", onclick: async () => {
    if (done.disabled) return;
    done.disabled = true;
    done.textContent = "分配中…";
    try {
      const r = await api(`/api/concerts/${c.slug}/cover_pool/assign`, {});
      showSelected(r.songs);
      await refreshConcert(c.slug);
      toast(`已分配 ${r.songs.length} 首的封面`);
    } catch (err) { toast(`分配失败：${err.message || err}`, false); }
    done.disabled = false;
    done.textContent = "标记完成";
  } }, "标记完成");
  draw();
  upd();
  $("#view").replaceChildren(h("div", { class: "card" },
    h("div", { class: "card-head" }, h("div", { class: "card-title" }, "封面池",
      h("small", {}, `整场挑出 ${frames.length} 张画面；点击图片放大，右上角选定；标记完成后分配到各首歌曲`))),
    h("div", { class: "pool-body" }, h("div", { class: "pool-head" }, count, kindBar),
      h("div", { class: "actions" }, done, h("span", { class: "hint" }, "从已标记的原片帧分配封面，按各曲歌名生成 3:4 竖封面和同帧 4:3 横封面")),
      grid, selectedLabel, ratioTabs, result, dialog)));
}

// ---------------------------------------------------------------- 路由

function parseRoute() {
  const [rawSlug, rest] = location.hash.replace(/^#\/?/, "").split("/");
  const [name, at] = (rest ? decodeURIComponent(rest) : "").split("@");
  const slug = window.NavTree ? window.NavTree.canonicalSlug(rawSlug) : (rawSlug || null);
  return { slug, name: name || null, at: at ? +at : null };
}

let concertRequest = 0;
// Confirmed loading standard: every route starts navigation independently of
// the library index, cover data and song details. Keep cold artist routes working.
async function refreshConcert(slug) {
  const request = ++concertRequest;
  slug = slug || state.concert.slug;
  const concert = await api(`/api/concerts/${slug}?navigation=true`);
  if (parseRoute().slug !== slug || request !== concertRequest) return;
  state.concert = concert;
  renderSidebar(parseRoute());
  // Only the status badges need the expensive per-song scan.
  api(`/api/concerts/${slug}`).then(details => {
    if (parseRoute().slug !== slug || request !== concertRequest) return;
    state.concert = details;
    renderSidebar(parseRoute());
  }).catch(error => console.warn("曲目详细状态读取失败", error));
}

async function render() {
  state.cleanup.forEach((f) => f());
  state.cleanup = [];
  if (state.video) { state.video.pause(); state.video.removeAttribute("src"); state.video.load(); state.video = null; }
  state.activeReviewVideo = null;
  const route = parseRoute();
  if (route.slug && !route.name) {
    route.name = "~album-covers";
    if (!$("#app").hidden) history.replaceState(null, "", `#/${route.slug}/${route.name}`);
  }
  if (route.name) $("#sidebar").classList.remove("open");
  if (!route.slug) { $("#view").replaceChildren(h("div", { class: "empty" }, "concerts/ 下还没有场次")); return; }
  try {
    const requestedHash = location.hash;
    const needConcert = state.concert?.slug !== route.slug;
    let navigationReady;
    if (needConcert) {
      state.concert = null;
      renderSidebar(route);
      $("#songs").textContent = "正在读取曲目…";
      navigationReady = refreshConcert(route.slug).catch(err => {
        if (parseRoute().slug === route.slug && !state.concert) $("#songs").textContent = "曲目加载失败：" + err.message;
        throw err;
      });
      // Attach a handler immediately even while the main view is still loading.
      navigationReady.catch(() => {});
    }
    if (route.name === "~album-covers") {
      if (!needConcert) renderSidebar(route);
      await viewAlbumCovers(route);
      return;
    }
    if (route.name && route.name !== "~covers") {
      if (!needConcert) renderSidebar(route);
      const song = await api(`/api/concerts/${route.slug}/songs/${route.name}`);
      if (needConcert) await navigationReady;
      if (location.hash !== requestedHash) return;
      await viewSong(route, song);

      return;
    }
    if (needConcert) await navigationReady;
    else renderSidebar(route);
    if (location.hash !== requestedHash) return;
    if (route.name === "~covers" && !state.concert.has_cover_pool) route.name = null;
    if (route.name === "~covers") await viewCoverPool(route);
    else if (route.name) await viewSong(route);
    else {
      const first = state.concert.songs[0];
      if (!first) { $("#view").replaceChildren(h("div", {class:"empty"}, "这场还没有歌曲")); return; }
      route.name = first.name;
      if (!$("#app").hidden) history.replaceState(null, "", `#/${route.slug}/${route.name}`);
      renderSidebar(route);
      await viewSong(route);
    }
  } catch (err) {
    $("#view").replaceChildren(h("div", { class: "empty" }, `加载失败：${err.message}`));
  }
}

// 全屏的是外层容器而不是 <video>，否则叠加的字幕会被挡掉
function toggleFullscreen(el) {
  if (document.fullscreenElement) document.exitFullscreen();
  else if (el && el.requestFullscreen) el.requestFullscreen();
}

$("#menu").addEventListener("click", () => $("#sidebar").classList.toggle("open"));
// 快捷键在最外层（捕获阶段）统一处理：空格只做播放/暂停——不让浏览器翻页，也不和视频自带的空格、
// 刚点过的按钮（焦点还在按钮上，空格会再点一次）重复触发
window.addEventListener("keydown", (e) => {
  if (document.querySelector(".portrait-cover-dialog[open]")) return;
  const tag = (e.target && e.target.tagName) || "";
  if (/INPUT|TEXTAREA|SELECT/.test(tag) || e.metaKey || e.ctrlKey || e.altKey) return;
  const v = state.activeReviewVideo || state.video;
  if (!v || v.closest("[hidden]") || e.target.closest?.(".song-tabs, .flow-tabs")) return;
  if (e.code === "Space" || e.key === " ") {
    e.preventDefault();
    e.stopPropagation();
    if (document.activeElement && document.activeElement !== document.body) document.activeElement.blur();
    if (!e.repeat) (v.paused ? v.play() : v.pause());
  } else if (e.key === "f" || e.key === "F") toggleFullscreen(v.closest(".stage") || v);
}, true);
window.addEventListener("hashchange", render);

(async () => {
  const indexKey = "library-tree-v1";
  try {
    const cached = JSON.parse(localStorage.getItem(indexKey));
    if (cached && Array.isArray(cached.artists)) {
      window.NavTree?.setTree(cached);
      state.concerts = cached.artists;
    }
  } catch { /* 浏览器可能禁用存储 */ }
  const initial = parseRoute();
  const direct = Boolean(initial.slug);
  if (direct) render();
  let loading = false;
  let pending = false;
  let initialized = false;
  async function refreshIndex() {
    if (loading) { pending = true; return; }
    loading = true;
    try {
      const payload = await api(initialized ? "/api/library/tree" : "/api/library/tree?fresh=true");
      window.NavTree?.setTree(payload);
      state.concerts = payload.artists || [];
      try { localStorage.setItem(indexKey, JSON.stringify(payload)); } catch { /* 存储空间不足 */ }
      if (initialized) renderNavigation(parseRoute());
      else if (!direct || !parseRoute().slug || initial.slug !== parseRoute().slug) render();
      else renderSidebar(parseRoute());
      initialized = true;
    } catch (err) {
      const box = $("#tier-artists");
      if (box) box.textContent = "曲库加载失败：" + err.message;
      if (!direct && !state.concerts.length) $("#view").replaceChildren(h("div", {class:"empty"},
        "曲库暂时无法读取。", h("button", {class:"btn", onclick:() => location.reload()}, "重新加载")));
    } finally {
      loading = false;
      if (pending) { pending = false; void refreshIndex(); }
    }
  }
  const events = new EventSource("/api/library-events");
  let revision;
  events.onmessage = ({data}) => {
    if (data !== revision) { revision = data; void refreshIndex(); }
  };
  events.onerror = () => { if (!initialized && !loading) void refreshIndex(); };
})();
