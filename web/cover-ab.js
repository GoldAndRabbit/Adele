/* 封面选帧优化：侧边栏是每次对比（yymmddhhmm），右边是原有选帧 vs 新算法选帧。只展示不编辑（修改走对话）。 */
(() => {
  "use strict";
  const root = document.querySelector("#cover-ab-flow");
  const node = (tag, className, text) => {
    const element = document.createElement(tag);
    if (className) element.className = className;
    if (text != null) element.textContent = text;
    return element;
  };
  const stamp = t => {
    if (t == null) return "";
    const m = Math.floor(t / 60), s = (t - m * 60).toFixed(1).padStart(4, "0");
    return `${String(m).padStart(2, "0")}:${s}`;
  };
  const stored = key => { try { return localStorage.getItem(key) || ""; } catch { return ""; } };
  const remember = (key, value) => { try { localStorage.setItem(key, value); } catch { /* 无痕窗口等不可写时忽略 */ } };
  const getJson = async url => {
    const r = await fetch(url, { cache: "no-store" });
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    return r.json();
  };

  const urlRun = new URLSearchParams(location.search).get("run") || "";
  let runs = [], runId = urlRun || stored("cover-ab-run"), data = null, show = "", qcFilter = "all", sortMode = "default", perRow = "4";
  let runsTimer = null, dataTimer = null, retryTimer = null, dataSeq = 0, visible = [];

  const parseQc = row => {
    const tier = String(row.tier || "");
    const score = row.qc_score != null ? Number(row.qc_score)
      : (() => { const m = tier.match(/海报QC\s*(\d+)\/10/); return m ? Number(m[1]) : null; })();
    const ok = row.qc_ok != null ? Boolean(row.qc_ok)
      : (score != null ? !tier.includes("待微调") : null);
    const issue = row.qc_issue || (() => { const m = tier.match(/待微调[:：]\s*([^）)]+)/); return m ? m[1].trim() : ""; })();
    const abVerdict = row.ab_verdict || "";
    const abReason = row.ab_reason || "";
    let bucket = "pending";
    if (!row.done) bucket = "pending";
    else if (row.replaced) bucket = "replaced";
    else if (abVerdict === "replace") bucket = "ab_replace";
    else if (abVerdict === "keep_old") bucket = "ab_keep";
    else if (ok === true) bucket = "clean_unreplaced";
    else if (ok === false && score != null && score >= 7) bucket = "warn_high";
    else if (ok === false) bucket = "warn_low";
    else bucket = "other";
    return { score, ok, issue, abVerdict, abReason, bucket };
  };

  // ---- 侧边栏
  const side = node("aside", "cover-ab-side");
  side.setAttribute("aria-label", "对比记录");
  const sideTitle = node("div", "cover-ab-side-title", "对比记录");
  const sideList = node("div", "cover-ab-runs");
  sideList.setAttribute("role", "listbox");
  side.append(sideTitle, sideList);

  // ---- 主区
  const main = node("div", "cover-ab-main");
  const head = node("div", "cover-ab-head");
  const title = node("h2", "", "封面选帧优化");
  const status = node("p", "hint", "加载中…");
  status.setAttribute("role", "status");
  const retry = node("button", "btn mini", "重试");
  retry.type = "button";
  retry.hidden = true;
  const note = node("p", "hint");
  const controls = node("div", "cover-ab-controls");
  const showSelect = node("select");
  showSelect.setAttribute("aria-label", "按场次筛选");
  const filterSelect = node("select");
  filterSelect.setAttribute("aria-label", "按上线与QC状态筛选");
  const sortSelect = node("select");
  sortSelect.setAttribute("aria-label", "排序方式");
  for (const [v, t] of [
    ["default", "默认顺序"],
    ["score_desc", "QC分数 高→低"],
    ["score_asc", "QC分数 低→高"],
    ["replaced_first", "已上线优先"],
  ]) {
    const o = node("option", "", t);
    o.value = v;
    sortSelect.append(o);
  }
  const rowSelect = node("select");
  rowSelect.setAttribute("aria-label", "每行几首");
  for (const n of ["2", "3", "4", "6", "8"]) {
    const o = node("option", "", `每行 ${n} 首`);
    o.value = n;
    rowSelect.append(o);
  }
  rowSelect.value = perRow;
  const showLabel = node("label", "", "场次 ");
  showLabel.append(showSelect);
  const filterLabel = node("label", "", "状态 ");
  filterLabel.append(filterSelect);
  const sortLabel = node("label", "", "排序 ");
  sortLabel.append(sortSelect);
  const rowLabel = node("label", "", "密度 ");
  rowLabel.append(rowSelect);
  controls.append(showLabel, filterLabel, sortLabel, rowLabel);
  const statusRow = node("div", "cover-ab-status-row");
  statusRow.append(status, retry);
  head.append(title, statusRow, note, controls);
  const grid = node("div", "cover-ab-grid");
  main.append(head, grid);
  root.replaceChildren(side, main);

  showSelect.addEventListener("change", () => { show = showSelect.value; renderGrid(); });
  filterSelect.addEventListener("change", () => { qcFilter = filterSelect.value; renderGrid(); });
  sortSelect.addEventListener("change", () => { sortMode = sortSelect.value; renderGrid(); });
  const rowByKind = {};                      // 用户改过的密度按记录类型记住；没改过时三列的记录默认每行 2 首
  const isFrames = () => !data || data.kind === "frames";
  const columns = () => data?.columns || [{ key: "old", label: "原有" }, { key: "new", label: "新算法", accent: true }];
  rowSelect.addEventListener("change", () => { perRow = rowSelect.value; rowByKind[data?.kind || "frames"] = perRow; renderGrid(); });
  retry.addEventListener("click", () => { retry.hidden = true; refresh(); });

  const scopeText = run => {
    if (run.name) return run.name;
    if (run.kind === "fibo-style") return `${run.total} 首 · 来自 ${run.source_run}`;
    const shows = run.shows || [];
    const artists = run.artists || [];
    const left = artists.length === 1 ? artists[0] : artists.length > 1 && artists.length <= 2 ? artists.join(" / ") : artists.length ? `${artists.length} 位歌手` : "";
    const right = shows.length === 1 ? shows[0] : `${shows.length} 场`;
    return [left, right].filter(Boolean).join(" · ");
  };

  function renderRuns() {
    sideList.replaceChildren(...runs.map(run => {
      const item = node("button", "cover-ab-run");
      item.type = "button";
      item.setAttribute("role", "option");
      item.setAttribute("aria-selected", String(run.id === runId));
      item.title = run.note || run.id;
      const running = run.done < run.total;
      item.append(node("span", "cover-ab-run-id", run.id), ...(run.kind === "fibo-style" ? [node("span", "cover-ab-run-kind", "FIBO 风格实验")] : []),
        node("span", "cover-ab-run-scope", scopeText(run)),
        node("span", `cover-ab-run-count${running ? " running" : ""}`, running ? `进行中 ${run.done} / ${run.total} 首` : `${run.total} 首`));
      item.addEventListener("click", () => selectRun(run.id));
      return item;
    }));
  }

  function selectRun(id) {
    if (id === runId && data) return;
    runId = id;
    remember("cover-ab-run", id);
    data = null;
    show = "";
    grid.replaceChildren();
    renderRuns();
    refresh();
  }

  function figure(row, col, qc) {
    const which = col.key;
    const isNew = Boolean(col.accent);
    let tone = "";
    if (isNew && row.done) {
      if (row.replaced || qc.ok === true) tone = " qc-pass";
      else if (qc.ok === false && qc.score != null && qc.score >= 7) tone = " qc-warn";
      else if (qc.ok === false) tone = " qc-fail";
    }
    const fig = node("figure", `cover-ab-pic ${isNew ? "new" : "old"}${tone}`);
    const generic = !isFrames();
    const available = generic ? Boolean(row.done && row.has?.[which]) : which === "old" || row.done;
    if (available) {
      const wrap = node("div", "cover-ab-pic-wrap");
      const img = node("img");
      img.loading = "lazy";
      img.decoding = "async";
      img.alt = `${row.title} ${col.label}`;
      img.src = `/api/cover_frame_ab/${data.id}/${row.index}/${which}.jpg?v=${row.done ? row.v : 0}`;
      img.addEventListener("error", () => { fig.classList.add("missing"); img.remove(); }, { once: true });
      wrap.append(img);
      if (isNew && row.done) {
        const corner = node("div", "cover-ab-corner-badges");
        if (qc.score != null) {
          const scCls = qc.ok === true ? "pass" : qc.score >= 7 ? "warn" : "fail";
          corner.append(node("span", `cover-ab-pill score ${scCls}`, `${qc.score}/10`));
        }
        if (row.replaced) {
          corner.append(node("span", "cover-ab-pill live", "✓ 已上线"));
        } else if (qc.abVerdict === "replace") {
          corner.append(node("span", "cover-ab-pill clean", "A/B胜出·待换"));
        } else if (qc.abVerdict === "keep_old") {
          corner.append(node("span", "cover-ab-pill warn", "保留旧图"));
        } else if (qc.ok === true) {
          corner.append(node("span", "cover-ab-pill clean", "未替换·过审"));
        } else if (qc.ok === false) {
          corner.append(node("span", `cover-ab-pill ${qc.score != null && qc.score >= 7 ? "warn" : "fail"}`, "未替换·拦截"));
        }
        if (corner.childNodes.length) wrap.append(corner);
      }
      fig.append(wrap);
    } else {
      fig.classList.add("missing");
    }
    let cap;
    if (generic) cap = which === "hd" && row.done ? `${col.label} · ${row.tier}` : available ? col.label : `${col.label} · ${row.done ? "无" : "排队中"}`;
    else cap = which === "old" ? `原有 ${stamp(row.old_time)}`
      : row.done ? `新算法 ${stamp(row.new_time)}${row.tier ? ` · ${row.tier}` : ""}${row.borrowed ? ` · 借自《${row.borrowed}》` : ""}` : "新算法 · 未出图/排队中";
    const fc = node("figcaption", "", cap);
    fc.title = cap;
    fig.append(fc);
    return fig;
  }

  function renderGrid() {
    if (!data) return;
    const shows = [...new Set(data.items.map(r => r.show))];
    showSelect.replaceChildren(...[["", `全部场次（${shows.length}）`], ...shows.map(s => [s, s])].map(([v, t]) => {
      const o = node("option", "", t);
      o.value = v;
      return o;
    }));
    if (!shows.includes(show)) show = "";
    showSelect.value = show;
    showLabel.hidden = shows.length < 2;

    const byShow = data.items.filter(r => !show || r.show === show);
    const counts = { all: byShow.length, replaced: 0, ab_replace: 0, ab_keep: 0, clean_unreplaced: 0, warn_high: 0, warn_low: 0, pending: 0 };
    const qcMap = new Map();
    for (const r of byShow) {
      const q = parseQc(r);
      qcMap.set(r.index, q);
      if (q.bucket in counts) counts[q.bucket] += 1;
    }
    const filterOpts = [
      ["all", `全部（${counts.all}）`],
      ["replaced", `✓ 已替换上线（${counts.replaced}）`],
      ...(counts.ab_replace || counts.ab_keep ? [
        ["ab_replace", `A/B 胜出 · 待替换（${counts.ab_replace}）`],
        ["ab_keep", `A/B 保留旧图（${counts.ab_keep}）`],
      ] : []),
      ...(counts.clean_unreplaced ? [["clean_unreplaced", `未替换 · 洁净过审（${counts.clean_unreplaced}）`]] : []),
      ...(counts.warn_high ? [["warn_high", `未替换 · 高分待微调 7–9分（${counts.warn_high}）`]] : []),
      ...(counts.warn_low ? [["warn_low", `未替换 · 低分拦截 ≤6分（${counts.warn_low}）`]] : []),
      ["pending", `未出图（${counts.pending}）`],
    ];
    filterSelect.replaceChildren(...filterOpts.map(([v, t]) => {
      const o = node("option", "", t);
      o.value = v;
      return o;
    }));
    if (!filterOpts.some(([v]) => v === qcFilter)) qcFilter = "all";
    filterSelect.value = qcFilter;

    let rows = byShow.filter(r => qcFilter === "all" || qcMap.get(r.index)?.bucket === qcFilter);
    if (sortMode === "score_desc") {
      rows = [...rows].sort((a, b) => (qcMap.get(b.index)?.score ?? -1) - (qcMap.get(a.index)?.score ?? -1) || a.index - b.index);
    } else if (sortMode === "score_asc") {
      rows = [...rows].sort((a, b) => (qcMap.get(a.index)?.score ?? 99) - (qcMap.get(b.index)?.score ?? 99) || a.index - b.index);
    } else if (sortMode === "replaced_first") {
      rows = [...rows].sort((a, b) => Number(Boolean(b.replaced)) - Number(Boolean(a.replaced)) || (qcMap.get(b.index)?.score ?? -1) - (qcMap.get(a.index)?.score ?? -1) || a.index - b.index);
    }

    title.textContent = `封面选帧优化 · ${data.name ? `${data.name} · ` : ""}${data.id}${isFrames() ? "" : " · FIBO 风格实验"}`;
    note.textContent = data.note ? `${isFrames() ? "算法" : "实验"}：${data.note}` : "";
    perRow = rowByKind[data.kind] || (isFrames() ? "4" : "2");
    rowSelect.value = perRow;
    const repTotal = data.replaced_count ?? data.items.filter(r => r.replaced).length;
    status.textContent = `已出图 ${data.done} / ${data.total} 首 · 已替换上线 ${repTotal} 首` + (rows.length !== data.total ? ` · 当前筛选 ${rows.length} 首` : "");
    grid.style.setProperty("--per-row", perRow);
    visible = rows.filter(r => r.done);
    grid.replaceChildren(...rows.map(row => {
      const qc = qcMap.get(row.index) || parseQc(row);
      const card = node("article", `cover-ab-card${row.replaced ? " is-replaced" : ""}`);
      const h = node("h3", "", `${String(row.index + 1).padStart(3, "0")}  ${row.artist} · ${row.title}`);
      h.title = `${row.artist} · ${row.title}`;
      const headRow = node("div", "cover-ab-card-head");
      headRow.append(h);
      if (row.done) {
        const more = node("button", "cover-ab-more", isFrames() ? "候选帧" : "大图");
        more.type = "button";
        more.title = isFrames() ? "查看这首的全部候选帧" : "查看大图和提示词";
        more.addEventListener("click", () => openDialog(row));
        headRow.append(more);
      }
      const metaRow = node("div", "cover-ab-meta-row");
      metaRow.append(node("span", "cover-ab-show-name", row.show));
      if (!row.done) {
        metaRow.append(node("span", "cover-ab-tag muted", "未出图"));
      } else {
        if (qc.score != null) {
          const scCls = qc.ok === true ? "pass" : qc.score >= 7 ? "warn" : "fail";
          metaRow.append(node("span", `cover-ab-tag ${scCls}`, `QC ${qc.score}/10`));
        }
        if (row.replaced) {
          const liveTag = node("span", "cover-ab-tag live", `✓ 已上线${row.replaced_bvid ? ` ${row.replaced_bvid}` : ""}`);
          if (row.replaced_at) liveTag.title = `上线时间：${row.replaced_at}`;
          metaRow.append(liveTag);
        } else if (qc.abVerdict === "replace") {
          metaRow.append(node("span", "cover-ab-tag clean", "A/B胜出 · 待替换"));
        } else if (qc.abVerdict === "keep_old") {
          metaRow.append(node("span", "cover-ab-tag warn", "A/B保留旧图"));
        } else if (qc.ok === true) {
          metaRow.append(node("span", "cover-ab-tag clean", "未替换 · 洁净过审"));
        } else if (qc.ok === false) {
          metaRow.append(node("span", `cover-ab-tag ${qc.score != null && qc.score >= 7 ? "warn" : "fail"}`, "未替换 · 待微调"));
        }
      }
      const pair = node("div", "cover-ab-pair");
      pair.style.setProperty("--cols", columns().length);
      pair.append(...columns().map(col => figure(row, col, qc)));
      if (row.done) {
        pair.classList.add("clickable");
        pair.addEventListener("click", () => openDialog(row));
      }
      card.append(headRow, metaRow, pair);
      if (row.done && qc.abReason) {
        const abCls = qc.abVerdict === "replace" ? "pass" : "warn";
        const abLine = node("p", `cover-ab-qc-issue ${abCls}`, `${qc.abVerdict === "replace" ? "A/B胜出" : "保留旧图"}：${qc.abReason}`);
        abLine.title = qc.abReason;
        card.append(abLine);
      } else if (row.done && qc.issue) {
        const iss = node("p", `cover-ab-qc-issue ${qc.score != null && qc.score >= 7 ? "warn" : "fail"}`, `拦截原因：${qc.issue}`);
        iss.title = qc.issue;
        card.append(iss);
      }
      if (row.reason) {
        const reason = node("p", "cover-ab-reason", row.reason);
        reason.title = row.reason;
        card.append(reason);
      }
      return card;
    }));
  }

  // ---- 全部候选帧浮层
  const dialog = node("dialog", "cover-ab-dialog");
  dialog.setAttribute("aria-label", "全部候选帧");
  const dTitle = node("h2", "", "");
  const dSub = node("p", "hint", "");
  const dPrev = node("button", "btn mini", "‹ 上一首");
  const dNext = node("button", "btn mini", "下一首 ›");
  const dClose = node("button", "btn mini", "关闭");
  for (const b of [dPrev, dNext, dClose]) b.type = "button";
  dClose.setAttribute("aria-label", "关闭候选帧");
  const dHead = node("div", "cover-ab-dialog-head");
  const dTitles = node("div", "cover-ab-dialog-titles");
  dTitles.append(dTitle, dSub);
  const dActions = node("div", "cover-ab-dialog-actions");
  dActions.append(dPrev, dNext, dClose);
  dHead.append(dTitles, dActions);
  const dCompare = node("div", "cover-ab-dialog-compare");
  const dStatus = node("p", "hint", "");
  dStatus.setAttribute("role", "status");
  const dCands = node("div", "cover-ab-dialog-cands");
  dialog.append(dHead, dCompare, dStatus, dCands);
  document.body.append(dialog);
  let current = null, openSeq = 0;
  dClose.addEventListener("click", () => dialog.close());
  dialog.addEventListener("click", e => { if (e.target === dialog) dialog.close(); });   // 点遮罩关闭
  dPrev.addEventListener("click", () => step(-1));
  dNext.addEventListener("click", () => step(1));
  dialog.addEventListener("keydown", e => {
    if (e.key === "ArrowLeft") { e.preventDefault(); step(-1); }
    else if (e.key === "ArrowRight") { e.preventDefault(); step(1); }
  });
  // 切到别的页面时关掉，避免浮层挡着
  document.addEventListener("flowchange", () => { if (dialog.open) dialog.close(); });

  function step(delta) {
    const at = visible.findIndex(r => r.index === current?.index);
    const next = visible[at + delta];
    if (next) openDialog(next);
  }

  function bigFigure(row, which, label, full, accent) {
    const fig = node("figure", `cover-ab-big ${accent ? "new" : "old"}`);
    const img = node("img");
    img.decoding = "async";
    img.alt = label;
    img.src = `/api/cover_frame_ab/${data.id}/${row.index}/${which}.jpg?v=${row.v}${full ? "&full=1" : ""}`;
    fig.append(img, node("figcaption", "", label));
    return fig;
  }

  const GROUP_NAMES = { closeup: "近景", half: "半身", full: "全身", scene: "舞台" };
  function candCell(item, n, cols, rows, sheetUrl) {
    const cell = node("figure", `cover-ab-cand ${item.status}${item.winner ? " winner" : ""}`);
    const pic = node("div", "cover-ab-cand-pic");
    pic.style.backgroundImage = `url("${sheetUrl}")`;
    pic.style.backgroundSize = `${cols * 100}% ${rows * 100}%`;
    pic.style.backgroundPosition = `${cols > 1 ? (n % cols) / (cols - 1) * 100 : 0}% ${rows > 1 ? Math.floor(n / cols) / (rows - 1) * 100 : 0}%`;
    if (item.winner) pic.append(node("span", "cover-ab-badge win", "新选"));
    else if (item.rank) pic.append(node("span", "cover-ab-badge", `#${item.rank}`));
    const cap = node("figcaption");
    cap.append(node("span", "t", `${stamp(item.t)} · ${GROUP_NAMES[item.group] || ""}`));
    if (item.status === "ranked") {
      const eye = item.eye_ok == null ? "" : item.eye_ok ? " · 眼神通过" : " · 眼神未通过";
      cap.append(node("span", "m", `得分 ${item.points}${item.rejects ? ` · 被判硬伤 ${item.rejects} 次` : ""}${eye}`));
      if (item.eye_why && item.eye_ok === false) cap.append(node("span", "m why", item.eye_why));
    } else if (item.status === "dropped") {
      cap.append(node("span", "m why", `本地检查淘汰：${(item.reasons || []).join("、") || "不合格"}`));
    } else {
      cap.append(node("span", "m", "名额已满，未进排名"));
    }
    if (item.borrowed) cap.append(node("span", "m", `借自《${item.borrowed}》`));
    cell.append(pic, cap);
    return cell;
  }

  async function openDialog(row) {
    current = row;
    const seq = ++openSeq;
    const qc = parseQc(row);
    const liveStr = row.replaced
      ? `✓ 已替换上线 ${row.replaced_bvid || ""}${row.replaced_at ? `（${row.replaced_at.slice(0, 16).replace("T", " ")}）` : ""}`
      : (qc.ok === true ? "未替换（洁净过审）" : "未替换（待微调拦截）");
    const scStr = qc.score != null ? ` · QC ${qc.score}/10` : "";
    dTitle.textContent = `${String(row.index + 1).padStart(3, "0")}  ${row.artist} · ${row.title}`;
    dSub.textContent = `${liveStr}${scStr} · ${row.show} · 原有 ${stamp(row.old_time)} → 新算法 ${stamp(row.new_time)}${row.tier ? ` · ${row.tier}` : ""}`;
    const at = visible.findIndex(r => r.index === row.index);
    dPrev.disabled = at <= 0;
    dNext.disabled = at < 0 || at >= visible.length - 1;
    if (!isFrames()) {
      dSub.textContent = `${row.show} · 新选帧 ${stamp(row.new_time)} · ${row.tier}`;
      dCompare.style.setProperty("--cols", columns().length);
      dCompare.replaceChildren(...columns().filter(col => row.has?.[col.key]).map(col => bigFigure(row, col.key, col.label, true, col.accent)));
      dCands.replaceChildren();
      dStatus.textContent = data.prompt ? `提示词：${data.prompt}` : "";
      if (!dialog.open) dialog.showModal();
      dialog.scrollTop = 0;
      return;
    }
    dCompare.style.setProperty("--cols", 2);
    dCompare.replaceChildren(bigFigure(row, "old", `原有 ${stamp(row.old_time)}`, false, false), bigFigure(row, "new", `新算法 ${stamp(row.new_time)}`, false, true));
    dCands.replaceChildren();
    dStatus.textContent = "加载候选帧…";
    if (!dialog.open) dialog.showModal();
    dialog.scrollTop = 0;
    let info;
    try {
      info = await getJson(`/api/cover_frame_ab/${data.id}/${row.index}/candidates`);
    } catch (e) {
      if (seq !== openSeq) return;
      dStatus.textContent = String(e.message).includes("404")
        ? "这条记录没有保留候选帧（旧记录的中间截帧已清理），只能看原有和新选。"
        : `候选帧加载失败：${e.message}`;
      return;
    }
    if (seq !== openSeq) return;                       // 已经切到别的歌
    const sheetUrl = `/api/cover_frame_ab/${data.id}/${row.index}/cands.jpg?v=${row.v}`;
    const rows = Math.ceil(info.items.length / info.cols);
    const sections = [["ranked", "进入排名"], ["dropped", "本地检查淘汰"], ["unused", "名额已满，未进排名"]];
    const parts = [];
    for (const [status, label] of sections) {
      const cells = info.items.map((item, n) => [item, n]).filter(([item]) => item.status === status);
      if (!cells.length) continue;
      const box = node("section", "cover-ab-cand-section");
      box.append(node("h3", "", `${label}（${cells.length}）`));
      const list = node("div", "cover-ab-cand-grid");
      list.append(...cells.map(([item, n]) => candCell(item, n, info.cols, rows, sheetUrl)));
      box.append(list);
      parts.push(box);
    }
    dCands.replaceChildren(...parts);
    dStatus.textContent = `共 ${info.items.length} 个候选镜头（每个镜头一帧；进入排名的是镜头里挑出的表情时刻）`;
  }

  function failed(message) {
    status.textContent = `加载失败：${message}，5 秒后自动重试`;
    retry.hidden = false;
    clearTimeout(retryTimer);
    retryTimer = setTimeout(() => { if (!root.hidden) { retry.hidden = true; refresh(); } }, 5000);
  }

  async function loadRuns() {
    const next = (await getJson("/api/cover_frame_ab/runs")).runs;
    const changed = JSON.stringify(next) !== JSON.stringify(runs);
    runs = next;
    if (!runs.some(r => r.id === runId)) runId = runs[0]?.id || "";
    if (changed) renderRuns();
  }

  async function loadData() {
    if (!runId) {
      data = null;
      grid.replaceChildren();
      status.textContent = "还没有对比记录";
      note.textContent = "";
      return;
    }
    const seq = ++dataSeq, id = runId;
    const next = await getJson(`/api/cover_frame_ab/${id}`);
    if (seq !== dataSeq || id !== runId) return;      // 已经切到别的记录
    const changed = !data || data.id !== next.id || next.done !== data.done || next.total !== data.total || next.replaced_count !== data.replaced_count;
    data = next;
    if (changed) renderGrid();
  }

  async function refresh() {
    clearTimeout(runsTimer);
    clearTimeout(dataTimer);
    if (!data) status.textContent = "加载中…";
    try {
      await loadRuns();
      await loadData();
      retry.hidden = true;
    } catch (e) {
      failed(e.message);
      return;
    }
    // 还有没跑完的记录时每 30 秒刷新一次进度（只在本页可见时）
    if (runs.some(r => r.done < r.total) && !root.hidden) runsTimer = setTimeout(refresh, 30000);
  }

  document.addEventListener("flowchange", e => {
    if (e.detail.flow === "cover-ab") refresh();
    else { clearTimeout(runsTimer); clearTimeout(retryTimer); }
  });
  // 页面加载时这个 tab 已经可见（刷新后恢复）也要加载，不依赖切换事件
  if (!root.hidden) refresh();
})();
