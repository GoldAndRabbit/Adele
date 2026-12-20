// Runs against the documented cua_repl Chrome Playwright surface and Playwright CLI worker.
function createRatingRunner(tab, journal) {
  const title = "艺术氛围设计";
  const origin = "https://member.bilibili.com";
  const editor = tab.playwright.frameLocator('iframe[src*="source_type=editor"]');
  const playerSelector = 'iframe[src*="editor-player.html"]';
  const player = editor.frameLocator(playerSelector);
  const tabItems = editor.locator(".editor-right-tab-item");
  const activeTab = editor.locator(".editor-right-tab-item.editor-active");
  const addRating = editor.getByText("添加评分弹幕", { exact: true });
  const addVote = editor.getByText("添加投票弹幕", { exact: true });
  const addGuide = editor.getByText("添加互动引导组件", { exact: true });
  const play = player.getByRole("button", { name: "播放/暂停", exact: true });
  const cards = editor.locator(".editor-right-list-item .editor-right-card");
  const submit = editor.getByRole("button", { name: "提交", exact: true });
  const cancel = editor.getByRole("button", { name: "取消", exact: true });
  const action = { timeout: 6500 };

  const VOTE_DURATION = 7;
  const GUIDE_DURATION = 5;
  const RATING_DURATION = 5;
  const TERMINAL = new Set([
    "verified", "already_present", "too_short", "offline",
    "existing_rating", "other_rating",
    "existing_vote", "other_vote",
    "existing_guide", "other_guide",
    "existing_pinned", "comment_disabled", "comment_skipped",
  ]);
  const COMPLETE = new Set(["verified", "already_present"]);

  const urlFor = bvid => origin + "/platform/upload-manager/article/PlayerSetting/?bvid=" + bvid;
  const stamp = value => {
    const total = Math.max(0, Math.floor(Number(value) || 0));
    const h = Math.floor(total / 3600);
    const m = Math.floor((total % 3600) / 60);
    const s = total % 60;
    return [h, m, s].map(part => String(part).padStart(2, "0")).join(":");
  };
  const seconds = text => text?.match(/\d\d:\d\d:\d\d/)?.[0].split(":")
    .reduce((total, part) => total * 60 + Number(part), 0);
  const matchesTime = (card, start, span = RATING_DURATION) =>
    card?.times?.join(" ") === stamp(start) + " - " + stamp(start + span);

  async function open(bvid) {
    if (!/^BV[0-9A-Za-z]{10}$/.test(bvid)) throw Error("BV 号格式错误");
    const url = urlFor(bvid);
    if (await tab.url() !== url) await tab.goto(url);
    else if (await submit.isVisible()) throw Error("当前标签页有未提交表单");
    await tabItems.first().waitFor({ state: "visible", timeout: 12000 });
    return identity(bvid);
  }

  async function identity(bvid) {
    const src = await editor.locator(playerSelector).getAttribute("src", action);
    const frame = new URL(src, origin);
    const cid = frame.searchParams.get("cid");
    if (frame.searchParams.get("bvid") !== bvid || frame.searchParams.get("p") !== "1" ||
        !/^\d+$/.test(cid ?? "")) throw Error("无法核对稿件分 P");
    return cid;
  }

  async function showTab(tabName) {
    const current = (await activeTab.innerText(action).catch(() => "")).trim();
    if (current.includes(tabName)) return;
    const target = tabItems.getByText(tabName, { exact: true });
    await target.click(action);
    try {
      await activeTab.filter({ hasText: tabName }).waitFor({ state: "visible", timeout: 2500 });
    } catch {
      // A player reload can restore the default tab after the first click.
      await target.click(action);
      await activeTab.filter({ hasText: tabName }).waitFor({ state: "visible", ...action });
    }
    await new Promise(resolve => setTimeout(resolve, 250));
  }

  async function seekPlayer(targetSeconds) {
    await player.locator("video").evaluateAll((elements, t) => Promise.all(elements.map(v => new Promise(resolve => {
      const clamped = Number.isFinite(v.duration) && v.duration > 0
        ? Math.min(Math.max(0, t), Math.max(0, v.duration - 0.5))
        : Math.max(0, t);
      if (Math.abs(v.currentTime - clamped) < 0.3) {
        v.dispatchEvent(new Event("timeupdate"));
        resolve();
        return;
      }
      const done = () => { clearTimeout(timer); v.dispatchEvent(new Event("timeupdate")); resolve(); };
      const timer = setTimeout(done, 2500);
      v.addEventListener("seeked", done, { once: true });
      try {
        v.currentTime = clamped;
      } catch {
        done();
      }
    }))), targetSeconds).catch(() => {});
    await new Promise(resolve => setTimeout(resolve, 350));
  }

  async function openDraft(addBtn, targetSeconds, occupiedRanges = []) {
    if (await submit.isVisible()) throw Error("当前页面有既有未提交表单");
    const zeroBusy = occupiedRanges.some(([inPoint, outPoint]) => 0 < outPoint && 8 > inPoint);
    const candidates = zeroBusy ? [targetSeconds, 0] : [0, targetSeconds];
    for (const pos of candidates) {
      await seekPlayer(pos);
      await addBtn.click(action);
      try {
        await submit.waitFor({ state: "visible", timeout: 2500 });
        return;
      } catch {
        // Editor playhead may still be syncing after a seek; try the alternate safe position.
      }
    }
    throw Error("点击添加互动组件后未打开编辑表单");
  }

  async function setTimeInputs(timeLocator, totalSeconds) {
    if (await timeLocator.count() !== 3) throw Error("新增弹幕的时间字段不唯一");
    const parts = stamp(totalSeconds).split(":");
    const setOne = async (index, value) => {
      const field = timeLocator.nth(index);
      await field.click(action);
      await field.press("Meta+a", action);
      await field.pressSequentially(value, action);
      await field.press("Tab", action);
      await new Promise(resolve => setTimeout(resolve, 100));
    };
    const matches = async () => {
      const vals = await timeLocator.evaluateAll(els => els.map(e => e.value.padStart(2, "0")));
      return vals.join(":") === parts.join(":");
    };
    if (await matches()) return;
    const applyOrder = async order => {
      for (const i of order) await setOne(i, parts[i]);
    };
    // Bilibili validates timeline collisions on every field blur; an intermediate
    // value (e.g. 00:01:00 or 00:00:54) may bounce back if another widget occupies it.
    await applyOrder([2, 1, 0]);
    if (!await matches()) await applyOrder([0, 1, 2]);
    if (!await matches()) {
      // Step through collision-free intermediate seconds so MM sticks cleanly, then apply final SS.
      for (const stepSec of ["05", "10", "25", "35", "55"]) {
        await setOne(2, stepSec);
        await setOne(1, parts[1]);
        await setOne(0, parts[0]);
        await setOne(2, parts[2]);
        if (await matches()) break;
      }
    }
    await new Promise(resolve => setTimeout(resolve, 150));
  }

  async function discardDraft() {
    if (!await cancel.isVisible().catch(() => false)) return;
    await cancel.click(action).catch(() => {});
    const dialog = editor.locator(".editor-dialog");
    if (await dialog.isVisible().catch(() => false)) {
      const confirm = dialog.getByRole("button", { name: /^(确定|确认)$/ }).first();
      if (await confirm.isVisible().catch(() => false)) {
        await confirm.click(action).catch(() => {});
      }
    }
  }

  async function checkPlayback(wait) {
    const video = () => player.locator("video").evaluateAll(elements => elements.map(v => ({
      ready: v.readyState, t: v.currentTime, d: v.duration, w: v.videoWidth, paused: v.paused, error: Boolean(v.error),
    })));
    const before = (await video()).find(v => v.w > 0 && !v.error);
    if (!before || before.paused) await play.click({ ...action, force: true });
    const started = Date.now();
    while (Date.now() - started < wait) {
      const current = (await video()).find(v => !v.paused && !v.error && v.w > 0 && v.ready >= 2 &&
        v.t > (before?.t ?? 0) + 0.2 && Number.isFinite(v.d));
      if (current) {
        await play.click({ ...action, force: true });
        return current.d;
      }
      await new Promise(resolve => setTimeout(resolve, 250));
    }
    return null;
  }

  // --- Rating (评分弹幕) ---

  function readRatings() {
    return cards.evaluateAll(elements => elements.map(e => ({
      title: e.querySelector(".editor-right-card-head .editor-right-text")?.textContent?.trim(),
      times: Array.from(e.querySelectorAll(".editor-right-card-head .editor-right-time"), x => x.textContent.trim()),
      skin: e.querySelector("input.score-skin-radio:checked")?.value ?? null,
      expanded: Boolean(e.querySelector(".editor-right-card-body.editor-unfold")),
    })));
  }

  async function readNamedRating(list) {
    const matches = list.map((card, index) => ({ ...card, index })).filter(card => card.title === title);
    if (matches.length !== 1) return null;
    const match = matches[0];
    if (!match.expanded) {
      await cards.nth(match.index).locator(".editor-right-card-head .editor-right-text").click(action);
      return (await readRatings())[match.index];
    }
    return match;
  }

  function chooseRatingStart(plannedStart, duration, list) {
    const ranges = list.map(card => card.times.map(seconds));
    const available = [];
    for (let start = 15; start <= Math.min(45, Math.floor(duration) - RATING_DURATION); start += 1) {
      if (!ranges.some(([inPoint, outPoint]) => start < outPoint && start + RATING_DURATION > inPoint)) {
        available.push(start);
      }
    }
    return available.includes(plannedStart) ? plannedStart
      : available[Math.floor(Math.random() * available.length)];
  }

  async function verifyRating(bvid, cid, expected) {
    if (await identity(bvid) !== String(cid) || await submit.isVisible()) {
      throw Error("没有可回读的已提交评分弹幕");
    }
    await showTab("评分弹幕");
    const persisted = await readNamedRating(await readRatings());
    if (persisted?.skin !== "2" || !matchesTime(persisted, expected.start, RATING_DURATION)) {
      throw Error("重载后未回读到评分标题、时间和爱心样式");
    }
    return { status: "verified", start: expected.start, title, type: "heart" };
  }

  // --- Vote (投票弹幕) ---

  function readVotesRaw() {
    return cards.evaluateAll(elements => elements.map(e => {
      const inputs = e.querySelectorAll(".editor-right-card-body input");
      const question = e.querySelector('input[placeholder="请输入问题"]')?.value?.trim() ?? null;
      const option1 = e.querySelector('input[placeholder="弹幕输入1代表答案"]')?.value?.trim() ?? null;
      const option2 = e.querySelector('input[placeholder="弹幕输入2代表答案"]')?.value?.trim() ?? null;
      const checkboxes = Array.from(e.querySelectorAll(".editor-right-card-checkbox"));
      const syncBox = checkboxes.find(box => box.textContent?.includes("同步到评论区"));
      const syncComment = syncBox
        ? Boolean(syncBox.querySelector(".editor-right-card-checkbox-selected"))
        : null;
      return {
        head: e.querySelector(".editor-right-card-head .editor-right-text")?.textContent?.trim(),
        times: Array.from(e.querySelectorAll(".editor-right-card-head .editor-right-time"), x => x.textContent.trim()),
        question,
        options: [option1, option2].filter(v => v !== null),
        syncComment,
        hasInputs: inputs.length > 0,
        expanded: Boolean(e.querySelector(".editor-right-card-body.editor-unfold")),
      };
    }));
  }

  async function readVotesExpanded() {
    let list = await readVotesRaw();
    for (let i = 0; i < list.length; i += 1) {
      if (!list[i].expanded) {
        await cards.nth(i).locator(".editor-right-card-head .editor-right-text").click(action);
        await new Promise(resolve => setTimeout(resolve, 150));
      }
    }
    return list.length ? readVotesRaw() : list;
  }

  function sameVote(card, spec) {
    const opts = spec.options ?? ["停不下来", "爱到不行"];
    const sameQuestion = card.question === spec.question;
    const sameOptions = card.options.length >= 2 && card.options[0] === opts[0] && card.options[1] === opts[1];
    const sameSync = spec.sync_comment === false ? true : card.syncComment === true;
    return sameQuestion && sameOptions && sameSync;
  }

  function chooseVoteStart(plannedStart, duration, list, extraRanges = []) {
    const ranges = [...list.map(card => card.times.map(seconds)), ...extraRanges];
    const maxStart = Math.min(70, Math.floor(duration) - VOTE_DURATION);
    const available = [];
    for (let start = 45; start <= maxStart; start += 1) {
      if (!ranges.some(([inPoint, outPoint]) => start < outPoint && start + VOTE_DURATION > inPoint)) {
        available.push(start);
      }
    }
    return available.includes(plannedStart) ? plannedStart
      : available[Math.floor(Math.random() * available.length)];
  }

  async function verifyVote(bvid, cid, spec, expected) {
    if (await identity(bvid) !== String(cid) || await submit.isVisible()) {
      throw Error("没有可回读的已提交投票弹幕");
    }
    await showTab("投票弹幕");
    const list = await readVotesExpanded();
    const match = list.find(card => sameVote(card, spec) && matchesTime(card, expected.start, VOTE_DURATION));
    if (!match) {
      throw Error("重载后未回读到投票弹幕问题、选项、时间或同步评论区设置");
    }
    return {
      status: "verified",
      start: expected.start,
      question: spec.question,
      options: spec.options,
      sync_comment: Boolean(spec.sync_comment !== false),
    };
  }

  // --- Interactive Guide (互动引导) ---

  function readGuidesRaw() {
    return cards.evaluateAll(elements => elements.map(e => {
      const activeSwitch = e.querySelector(".editor-right-card-switch-item.editor-active")?.textContent?.trim() ?? null;
      const showInput = e.querySelector(".editor-right-card-follow-showTime input");
      return {
        head: e.querySelector(".editor-right-card-head .editor-right-text")?.textContent?.trim(),
        times: Array.from(e.querySelectorAll(".editor-right-card-head .editor-right-time"), x => x.textContent.trim()),
        styleText: activeSwitch,
        fallbackCountdown: showInput ? showInput.value.trim() : null,
        expanded: Boolean(e.querySelector(".editor-right-card-body.editor-unfold")),
      };
    }));
  }

  async function readGuidesExpanded() {
    let list = await readGuidesRaw();
    for (let i = 0; i < list.length; i += 1) {
      if (!list[i].expanded) {
        await cards.nth(i).locator(".editor-right-card-head .editor-right-text").click(action);
        await new Promise(resolve => setTimeout(resolve, 150));
      }
    }
    return list.length ? readGuidesRaw() : list;
  }

  function isFollowGuide(card) {
    return card.styleText === "仅关注" || card.head === "关注引导";
  }

  function chooseGuideStart(spec, duration, list, extraRanges = []) {
    const total = Math.floor(duration);
    const fallbackCountdown = Number.isInteger(spec.fallback_countdown) ? spec.fallback_countdown : 30;
    const ranges = [...list.map(card => card.times.map(seconds)), ...extraRanges];
    const free = start => start >= 0 && start + GUIDE_DURATION <= total &&
      !ranges.some(([inPoint, outPoint]) => start < outPoint && start + GUIDE_DURATION > inPoint);

    // Target around 1:50 (105..115s) when the video is long enough.
    if (total - GUIDE_DURATION >= 105) {
      const available = [];
      for (let start = 105; start <= Math.min(115, total - GUIDE_DURATION); start += 1) {
        if (free(start)) available.push(start);
      }
      if (available.length) {
        const chosen = available.includes(spec.start) ? spec.start
          : available[Math.floor(Math.random() * available.length)];
        return { start: chosen, usedFallback: false };
      }
    }

    // Duration insufficient: place at countdown 30s from the end.
    if (total < GUIDE_DURATION) return { start: undefined, usedFallback: true };
    const target = Math.max(0, Math.min(total - GUIDE_DURATION, total - fallbackCountdown));
    if (free(target)) return { start: target, usedFallback: true };
    for (let delta = 1; delta <= 15; delta += 1) {
      if (free(target - delta)) return { start: target - delta, usedFallback: true };
      if (free(target + delta)) return { start: target + delta, usedFallback: true };
    }
    return { start: undefined, usedFallback: true };
  }

  async function verifyGuide(bvid, cid, spec, expected) {
    if (await identity(bvid) !== String(cid) || await submit.isVisible()) {
      throw Error("没有可回读的已提交互动引导组件");
    }
    await showTab("互动引导");
    const list = await readGuidesExpanded();
    const match = list.find(card => isFollowGuide(card) && matchesTime(card, expected.start, GUIDE_DURATION));
    if (!match) {
      throw Error("重载后未回读到仅关注互动引导及时间设置");
    }
    return {
      status: "verified",
      start: expected.start,
      style: "follow",
      fallback_countdown: expected.fallback_countdown,
      used_fallback: Boolean(expected.used_fallback),
    };
  }

  // --- Pinned UP Owner Comment (UP主置顶评论) ---

  const normText = text => String(text ?? "").replace(/\s+/g, " ").trim();

  async function resolveAid(row) {
    if (row.aid && Number.isInteger(Number(row.aid)) && Number(row.aid) > 0) {
      return String(row.aid);
    }
    const info = await tab.playwright.evaluate(async bvid => {
      const r = await fetch(`https://api.bilibili.com/x/web-interface/view?bvid=${encodeURIComponent(bvid)}`, { credentials: "include" });
      return r.json();
    }, row.bvid);
    if (info?.code !== 0 || !info?.data?.aid) {
      throw Error(`无法查询稿件 aid（code=${info?.code}）`);
    }
    return String(info.data.aid);
  }

  async function getCsrf() {
    if (typeof tab.csrf === "function") {
      const token = await tab.csrf();
      if (token) return token;
    }
    const token = await tab.playwright.evaluate(() => {
      const match = document.cookie.match(/(?:^|;\s*)bili_jct=([^;]+)/);
      return match ? decodeURIComponent(match[1]) : "";
    });
    if (!token) throw Error("账号未登录（缺少评论 CSRF 凭证）");
    return token;
  }

  async function fetchReplies(aid) {
    const res = await tab.playwright.evaluate(async oid => {
      const r = await fetch(`https://api.bilibili.com/x/v2/reply/main?type=1&oid=${encodeURIComponent(oid)}&mode=3`, { credentials: "include" });
      return r.json();
    }, aid);
    if (res?.code === -101) throw Error("账号未登录");
    if (res?.code === 12002) return { disabled: true };
    if (res?.code !== 0) throw Error(`读取评论区失败（code=${res?.code} ${res?.message || ""}）`);
    const upperMid = String(res.data?.upper?.mid || "");
    const top = res.data?.top?.upper || res.data?.upper?.top ||
      (Array.isArray(res.data?.top_replies) ? res.data.top_replies.find(r => r?.reply_control?.is_up_top) || res.data.top_replies[0] : null) || null;
    const replies = Array.isArray(res.data?.replies) ? res.data.replies : [];
    return { disabled: false, upperMid, top, replies };
  }

  async function runComment(row, state, checkpoint) {
    const spec = row.comment;
    if (!spec?.text || TERMINAL.has(state.comment?.status)) return;
    const targetText = normText(spec.text);
    const shouldPin = spec.pin !== false;
    const videoUrl = `https://www.bilibili.com/video/${row.bvid}/`;
    if (!String(await tab.url()).startsWith(videoUrl)) {
      await tab.goto(videoUrl);
    }
    const aid = await resolveAid(row);
    const csrf = await getCsrf();
    const current = await fetchReplies(aid);
    if (current.disabled) {
      state.comment = { status: "comment_disabled", text: targetText, pinned: false };
      await checkpoint();
      return;
    }

    // 1. Check existing pinned UP comment first (never clobber a different pinned comment).
    if (current.top) {
      const topRpid = String(current.top.rpid_str || current.top.rpid || "");
      const topMsg = normText(current.top.content?.message);
      if (topMsg === targetText || (state.comment?.rpid && String(state.comment.rpid) === topRpid)) {
        state.comment = {
          status: state.comment?.status === "pending_verification" ? "verified" : "already_present",
          rpid: topRpid,
          pinned: true,
          text: targetText,
        };
        await checkpoint();
        return;
      }
      if (shouldPin) {
        state.comment = { status: "existing_pinned", rpid: topRpid, pinned: true, text: topMsg };
        await checkpoint();
        return;
      }
    }

    // 2. Check if our UP comment was already posted (e.g., interrupted before pin/verify).
    const ownMatch = current.replies.find(r =>
      String(r.mid || "") === current.upperMid &&
      ((state.comment?.rpid && String(r.rpid_str || r.rpid) === String(state.comment.rpid)) ||
        normText(r.content?.message) === targetText));

    let rpid = ownMatch ? String(ownMatch.rpid_str || ownMatch.rpid) : null;
    let postedNow = false;
    if (!rpid) {
      state.comment = { status: "pending_verification", text: targetText, pinned: false };
      await checkpoint();
      const added = await tab.playwright.evaluate(async ({ oid, message, token }) => {
        const body = new URLSearchParams({ oid, type: "1", message, plat: "1", csrf: token });
        const r = await fetch("https://api.bilibili.com/x/v2/reply/add", {
          method: "POST",
          credentials: "include",
          headers: { "Content-Type": "application/x-www-form-urlencoded" },
          body: body.toString(),
        });
        return r.json();
      }, { oid: aid, message: targetText, token: csrf });
      if (added?.code === -101) throw Error("账号未登录");
      if (added?.code === 12002) {
        state.comment = { status: "comment_disabled", text: targetText, pinned: false };
        await checkpoint();
        return;
      }
      if (added?.code !== 0 || !(added?.data?.rpid_str || added?.data?.rpid)) {
        throw Error(`发布 UP 主评论失败（code=${added?.code} ${added?.message || ""}）`);
      }
      rpid = String(added.data.rpid_str || added.data.rpid);
      postedNow = true;
      state.comment = { status: "pending_verification", rpid, text: targetText, pinned: false };
      await checkpoint();
    }

    // 3. Pin the comment if requested.
    if (shouldPin) {
      if (postedNow) await new Promise(resolve => setTimeout(resolve, 900));
      const topped = await tab.playwright.evaluate(async ({ oid, id, token }) => {
        const body = new URLSearchParams({ oid, type: "1", rpid: id, action: "1", csrf: token });
        const r = await fetch("https://api.bilibili.com/x/v2/reply/top", {
          method: "POST",
          credentials: "include",
          headers: { "Content-Type": "application/x-www-form-urlencoded" },
          body: body.toString(),
        });
        return r.json();
      }, { oid: aid, id: rpid, token: csrf });
      if (topped?.code === -101) throw Error("账号未登录");
      if (topped?.code !== 0) {
        throw Error(`置顶 UP 主评论失败（code=${topped?.code} ${topped?.message || ""}）`);
      }
    }

    // 4. Read back from reply API to verify persistence & pin status.
    await new Promise(resolve => setTimeout(resolve, 700));
    const verified = await fetchReplies(aid);
    if (shouldPin) {
      const topId = String(verified.top?.rpid_str || verified.top?.rpid || "");
      const topMsg = normText(verified.top?.content?.message);
      if (topId !== rpid && topMsg !== targetText) {
        throw Error("回读未确认 UP 主评论已置顶");
      }
    } else {
      const exists = verified.replies.some(r => String(r.rpid_str || r.rpid) === rpid || normText(r.content?.message) === targetText);
      if (!exists) throw Error("回读未找到已发布的 UP 主评论");
    }
    state.comment = { status: "verified", rpid, pinned: shouldPin, text: targetText };
    await checkpoint();
  }

  // --- Unified State & Orchestration ---

  function hasMultiWidgets(row) {
    return Boolean(row.vote || row.guide || row.comment);
  }

  function initState(row) {
    const prior = row.result || {};
    const rating = prior.rating
      ? { ...prior.rating }
      : (prior.status && !hasMultiWidgets(row)
        ? {
          status: prior.status,
          ...(prior.start !== undefined ? { start: prior.start, title: prior.title ?? title, type: prior.type ?? "heart" } : {}),
        }
        : (prior.status && COMPLETE.has(prior.status) && prior.start !== undefined
          ? { status: prior.status, start: prior.start, title: prior.title ?? title, type: prior.type ?? "heart" }
          : null));
    const vote = prior.vote ? { ...prior.vote } : null;
    const guide = prior.guide ? { ...prior.guide } : null;
    const comment = prior.comment ? { ...prior.comment } : null;
    return { rating, vote, guide, comment };
  }

  function overallStatus(row, state) {
    if (!hasMultiWidgets(row)) {
      return state.rating?.status ?? "not_playable";
    }
    const statuses = [state.rating?.status];
    if (row.vote) statuses.push(state.vote?.status);
    if (row.guide) statuses.push(state.guide?.status);
    if (row.comment) statuses.push(state.comment?.status);
    if (statuses.some(s => s === "pending_verification")) return "pending_verification";
    if (statuses.some(s => !s || s === "not_playable")) return "not_playable";
    if (statuses.every(s => COMPLETE.has(s))) {
      return statuses.some(s => s === "verified") ? "verified" : "already_present";
    }
    if (statuses.every(s => TERMINAL.has(s))) return "partial_complete";
    return "not_playable";
  }

  function buildSummary(row, cid, state) {
    const status = overallStatus(row, state);
    const summary = { bvid: row.bvid, ...(cid ? { cid } : {}), status };
    if (state.rating?.start !== undefined) {
      summary.start = state.rating.start;
      summary.title = state.rating.title ?? title;
      summary.type = state.rating.type ?? "heart";
    }
    if (hasMultiWidgets(row)) {
      if (state.rating) summary.rating = state.rating;
      if (row.vote && state.vote) summary.vote = state.vote;
      if (row.guide && state.guide) summary.guide = state.guide;
      if (row.comment && state.comment) summary.comment = state.comment;
    }
    return summary;
  }

  async function verify(row) {
    const cid = await identity(row.bvid);
    const state = initState(row);
    if (state.rating?.status === "pending_verification") {
      state.rating = await verifyRating(row.bvid, cid, state.rating);
    }
    if (row.vote && state.vote?.status === "pending_verification") {
      state.vote = await verifyVote(row.bvid, cid, row.vote, state.vote);
    }
    if (row.guide && state.guide?.status === "pending_verification") {
      state.guide = await verifyGuide(row.bvid, cid, row.guide, state.guide);
    }
    const summary = buildSummary(row, cid, state);
    await journal(summary);
    return summary;
  }

  async function run(row) {
    const state = initState(row);
    const needsPlayerSetting = !TERMINAL.has(state.rating?.status) ||
      (row.vote && !TERMINAL.has(state.vote?.status)) ||
      (row.guide && !TERMINAL.has(state.guide?.status));
    let cid = row.result?.cid || null;
    const checkpoint = async () => {
      const summary = buildSummary(row, cid, state);
      await journal(summary);
      return summary;
    };

    if (needsPlayerSetting) {
      cid = await open(row.bvid);
    }

    // 1. Recover any pending_verification widget from an interrupted prior run without resubmitting.
    let recovered = false;
    if (needsPlayerSetting) {
      if (state.rating?.status === "pending_verification") {
        state.rating = await verifyRating(row.bvid, cid, state.rating);
        recovered = true;
      }
      if (row.vote && state.vote?.status === "pending_verification") {
        state.vote = await verifyVote(row.bvid, cid, row.vote, state.vote);
        recovered = true;
      }
      if (row.guide && state.guide?.status === "pending_verification") {
        state.guide = await verifyGuide(row.bvid, cid, row.guide, state.guide);
        recovered = true;
      }
      if (recovered) await checkpoint();
    }

    let cachedDuration;
    const ensureDuration = async () => {
      if (cachedDuration !== undefined) return cachedDuration;
      const wait = row.result?.status === "not_playable" ? 11500 : 6500;
      cachedDuration = await checkPlayback(wait);
      return cachedDuration;
    };

    let submittedAny = false;

    // 2. Rating widget (评分弹幕)
    if (!TERMINAL.has(state.rating?.status)) {
      await showTab("评分弹幕");
      const existing = await readRatings();
      if (existing.some(card => card.title === title)) {
        const card = await readNamedRating(existing);
        const start = seconds(card?.times[0]);
        const same = card?.skin === "2" && start >= 15 && start <= 45 && matchesTime(card, start, RATING_DURATION);
        state.rating = same
          ? { status: "already_present", start, title, type: "heart" }
          : { status: "existing_rating" };
        await checkpoint();
      } else if (existing.length > 0 || !await addRating.isVisible()) {
        // Previously configured with another rating widget: skip cleanly without blocking.
        state.rating = { status: "existing_rating" };
        await checkpoint();
      } else {
        const duration = await ensureDuration();
        const start = duration === null ? undefined : chooseRatingStart(row.start, duration, existing);
        if (start === undefined) {
          state.rating = { status: duration === null ? "not_playable" : duration < 20 ? "too_short" : "other_rating" };
          await checkpoint();
        } else {
          let ownDraft = false;
          let savedPending = false;
          try {
            await openDraft(addRating, start, existing.map(card => card.times.map(seconds)));
            ownDraft = true;
            const draft = editor.locator('.editor-right-list-item .editor-right-card:has(.editor-right-card-body.editor-unfold input[placeholder="请输入标题"]:enabled)');
            await setTimeInputs(draft.locator(".editor-right-card-input-item.editor-right-time input"), start);
            await draft.getByPlaceholder("请输入标题", { exact: true }).fill(title, action);
            await draft.locator('.editor-right-card-score-skin-mode:has(input[value="2"]) label').click(action);
            const staged = await readNamedRating(await readRatings());
            if (staged?.skin !== "2" || !matchesTime(staged, start, RATING_DURATION) || await identity(row.bvid) !== cid) {
              throw Error("评分表单标题、起始时间或爱心样式与计划不一致");
            }
            state.rating = { status: "pending_verification", start, title, type: "heart" };
            await checkpoint();
            savedPending = true;
            await submit.click(action);
            await submit.waitFor({ state: "hidden", ...action });
            submittedAny = true;
          } catch (error) {
            if (ownDraft && !savedPending) await discardDraft();
            throw error;
          }
        }
      }
    }

    // 3. Vote widget (投票弹幕)
    if (row.vote && !TERMINAL.has(state.vote?.status)) {
      await showTab("投票弹幕");
      const existing = await readVotesExpanded();
      const matched = existing.find(card => sameVote(card, row.vote));
      if (matched) {
        const start = seconds(matched.times[0]);
        state.vote = {
          status: "already_present",
          start,
          question: row.vote.question,
          options: row.vote.options,
          sync_comment: Boolean(row.vote.sync_comment !== false),
        };
        await checkpoint();
      } else if (existing.length > 0 || !await addVote.isVisible()) {
        // Previously configured with another vote danmaku: skip cleanly without blocking.
        state.vote = { status: "existing_vote" };
        await checkpoint();
      } else {
        const duration = await ensureDuration();
        const occupied = state.rating?.start !== undefined
          ? [[state.rating.start, state.rating.start + RATING_DURATION]]
          : [];
        const start = duration === null ? undefined : chooseVoteStart(row.vote.start, duration, existing, occupied);
        if (start === undefined) {
          state.vote = { status: duration === null ? "not_playable" : duration < 45 + VOTE_DURATION ? "too_short" : "other_vote" };
          await checkpoint();
        } else {
          let ownDraft = false;
          let savedPending = false;
          try {
            await openDraft(addVote, start, [...existing.map(card => card.times.map(seconds)), ...occupied]);
            ownDraft = true;
            const draft = editor.locator('.editor-right-list-item .editor-right-card:has(.editor-right-card-body.editor-unfold input[placeholder="请输入问题"]:enabled)');
            await setTimeInputs(draft.locator(".editor-right-card-input-item.editor-right-time input"), start);
            await draft.getByPlaceholder("请输入问题", { exact: true }).fill(row.vote.question, action);
            const opts = row.vote.options ?? ["停不下来", "爱到不行"];
            await draft.getByPlaceholder("弹幕输入1代表答案", { exact: true }).fill(opts[0], action);
            await draft.getByPlaceholder("弹幕输入2代表答案", { exact: true }).fill(opts[1], action);
            if (row.vote.sync_comment !== false) {
              const syncBox = draft.locator(".editor-right-card-checkbox", { hasText: "同步到评论区" });
              if (await syncBox.locator(".editor-right-card-checkbox-selected").count() === 0) {
                await syncBox.locator(".editor-right-card-checkbox-select").click(action);
              }
            }
            const stagedList = await readVotesRaw();
            const staged = stagedList.find(card => sameVote(card, row.vote) && matchesTime(card, start, VOTE_DURATION));
            if (!staged || await identity(row.bvid) !== cid) {
              throw Error("投票弹幕问题、选项、时间或同步到评论区与计划不一致");
            }
            state.vote = {
              status: "pending_verification",
              start,
              question: row.vote.question,
              options: opts,
              sync_comment: Boolean(row.vote.sync_comment !== false),
            };
            await checkpoint();
            savedPending = true;
            await submit.click(action);
            await submit.waitFor({ state: "hidden", ...action });
            submittedAny = true;
          } catch (error) {
            if (ownDraft && !savedPending) await discardDraft();
            throw error;
          }
        }
      }
    }

    // 4. Interactive Guide widget (互动引导 - 仅关注)
    if (row.guide && !TERMINAL.has(state.guide?.status)) {
      await showTab("互动引导");
      const existing = await readGuidesExpanded();
      const matched = existing.find(card => isFollowGuide(card));
      if (matched) {
        const start = seconds(matched.times[0]);
        state.guide = {
          status: "already_present",
          start,
          style: "follow",
          fallback_countdown: Number(matched.fallbackCountdown) || (row.guide.fallback_countdown ?? 30),
        };
        await checkpoint();
      } else if (existing.length > 0 || !await addGuide.isVisible()) {
        // Previously configured with another interactive guide: skip cleanly without blocking.
        state.guide = { status: "existing_guide" };
        await checkpoint();
      } else {
        const duration = await ensureDuration();
        const occupied = [];
        if (state.rating?.start !== undefined) occupied.push([state.rating.start, state.rating.start + RATING_DURATION]);
        if (state.vote?.start !== undefined) occupied.push([state.vote.start, state.vote.start + VOTE_DURATION]);
        const chosen = duration === null
          ? { start: undefined, usedFallback: false }
          : chooseGuideStart(row.guide, duration, existing, occupied);
        if (chosen.start === undefined) {
          state.guide = { status: duration === null ? "not_playable" : duration < GUIDE_DURATION ? "too_short" : "other_guide" };
          await checkpoint();
        } else {
          const fallbackCountdown = Number.isInteger(row.guide.fallback_countdown) ? row.guide.fallback_countdown : 30;
          let ownDraft = false;
          let savedPending = false;
          try {
            await openDraft(addGuide, chosen.start, [...existing.map(card => card.times.map(seconds)), ...occupied]);
            ownDraft = true;
            const draft = editor.locator(".editor-right-list-item .editor-right-card:has(.editor-right-card-body.editor-unfold .editor-right-card-switch)").last();
            await draft.locator(".editor-right-card-switch-item").getByText("仅关注", { exact: true }).click(action);
            await setTimeInputs(draft.locator(".editor-right-card-input-item.editor-right-time input"), chosen.start);
            const showInput = draft.locator(".editor-right-card-follow-showTime input");
            if (await showInput.isVisible()) {
              await showInput.click(action);
              await showInput.press("Meta+a", action);
              await showInput.pressSequentially(String(fallbackCountdown), action);
              await showInput.press("Tab", action);
            }
            const stagedList = await readGuidesRaw();
            const staged = stagedList.find(card =>
              isFollowGuide(card) && matchesTime(card, chosen.start, GUIDE_DURATION) &&
              (card.fallbackCountdown === null || card.fallbackCountdown === String(fallbackCountdown)));
            if (!staged || await identity(row.bvid) !== cid) {
              throw Error("互动引导样式、时间或倒数展示秒数与计划不一致");
            }
            state.guide = {
              status: "pending_verification",
              start: chosen.start,
              style: "follow",
              fallback_countdown: fallbackCountdown,
              used_fallback: chosen.usedFallback,
            };
            await checkpoint();
            savedPending = true;
            await submit.click(action);
            await submit.waitFor({ state: "hidden", ...action });
            submittedAny = true;
          } catch (error) {
            if (ownDraft && !savedPending) await discardDraft();
            throw error;
          }
        }
      }
    }

    // 5. Reload once and read back every widget submitted in this session.
    if (submittedAny) {
      await tab.reload();
      await tabItems.first().waitFor({ state: "visible", timeout: 12000 });
      if (state.rating?.status === "pending_verification") {
        state.rating = await verifyRating(row.bvid, cid, state.rating);
      }
      if (row.vote && state.vote?.status === "pending_verification") {
        state.vote = await verifyVote(row.bvid, cid, row.vote, state.vote);
      }
      if (row.guide && state.guide?.status === "pending_verification") {
        state.guide = await verifyGuide(row.bvid, cid, row.guide, state.guide);
      }
      await checkpoint();
    }

    // 6. Post and pin UP owner comment (on the video page in the same authenticated Chrome session).
    if (row.comment && !TERMINAL.has(state.comment?.status)) {
      await runComment(row, state, checkpoint);
    }

    return buildSummary(row, cid, state);
  }

  return { run, verify };
}

function connectRatingProgress(tab, address) {
  const ui = tab.playwright;
  let tail = Promise.resolve();
  return {
    async read() {
      if (await tab.url() !== address) throw Error("本机进度页地址不符");
      return JSON.parse(await ui.locator("#queue").textContent({ timeout: 5000 }));
    },
    journal(event) {
      const write = tail.then(async () => {
        if (await tab.url() !== address) throw Error("本机进度页地址不符");
        await ui.locator("#result").fill(JSON.stringify(event), { timeout: 5000 });
        await ui.expectNavigation(
          () => ui.getByRole("button", { name: "记录结果", exact: true }).click({ timeout: 5000 }),
          { timeout: 8000, waitUntil: "domcontentloaded" },
        );
        const ack = JSON.parse(await ui.locator("#ack").textContent({ timeout: 5000 }));
        if (ack?.bvid !== event.bvid || ack?.status !== event.status || ack?.start !== event.start) {
          throw Error("进度写入未获回执");
        }
      });
      tail = write.catch(() => {});
      return write;
    },
  };
}

async function runRatingBatch(workers, progress, { limit = 24, mode = "new", windowMs = 28500 } = {}) {
  const complete = new Set(["verified", "already_present", "partial_complete"]);
  const queue = (await progress.read()).filter(row => {
    const status = row.result?.status;
    if (mode === "pending") return status === "pending_verification";
    if (mode === "retry") return status && !complete.has(status) && status !== "pending_verification";
    return !status;
  }).slice(0, limit);
  const end = Date.now() + windowMs;
  const results = [];
  let next = 0;
  let halted = false;
  await Promise.all(workers.map(async worker => {
    while (!halted && next < queue.length && Date.now() < end) {
      const row = queue[next++];
      try {
        results.push(await worker.run(row));
      } catch (error) {
        halted = true;
        results.push({ bvid: row.bvid, status: "error", error: String(error).slice(0, 350) });
      }
    }
  }));
  return results;
}

if (typeof module !== "undefined") {
  module.exports = { createRatingRunner, connectRatingProgress, runRatingBatch };
}
