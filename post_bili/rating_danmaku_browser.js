// Runs against the documented cua_repl Chrome Playwright surface.
function createRatingRunner(tab, journal) {
  const title = "艺术氛围设计";
  const origin = "https://member.bilibili.com";
  const editor = tab.playwright.frameLocator('iframe[src*="source_type=editor"]');
  const playerSelector = 'iframe[src*="editor-player.html"]';
  const player = editor.frameLocator(playerSelector);
  const category = editor.locator(".editor-right-tab-item").getByText("评分弹幕", { exact: true });
  const add = editor.getByText("添加评分弹幕", { exact: true });
  const play = player.getByRole("button", { name: "播放/暂停", exact: true });
  const cards = editor.locator(".editor-right-list-item .editor-right-card");
  const submit = editor.getByRole("button", { name: "提交", exact: true });
  const cancel = editor.getByRole("button", { name: "取消", exact: true });
  const action = { timeout: 6500 };

  const urlFor = bvid => origin + "/platform/upload-manager/article/PlayerSetting/?bvid=" + bvid;
  const stamp = value => "00:00:" + String(value).padStart(2, "0");
  const seconds = text => text?.match(/\d\d:\d\d:\d\d/)?.[0].split(":")
    .reduce((total, part) => total * 60 + Number(part), 0);

  async function open(bvid) {
    if (!/^BV[0-9A-Za-z]{10}$/.test(bvid)) throw Error("BV 号格式错误");
    const url = urlFor(bvid);
    if (await tab.url() !== url) await tab.goto(url);
    else if (await submit.isVisible()) throw Error("当前标签页有未提交表单");
    await category.waitFor({ state: "visible", timeout: 12000 });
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

  async function showRatings() {
    if (await add.isVisible()) return;
    await category.click(action);
    try {
      await add.waitFor({ state: "visible", timeout: 2000 });
    } catch {
      // A player reload can restore the default tab after the first click.
      const selected = await editor.locator(".editor-right-tab-item.editor-active").innerText(action);
      if (selected.includes("互动引导")) await category.click(action);
      await add.waitFor({ state: "visible", ...action });
    }
  }

  function readRatings() {
    return cards.evaluateAll(elements => elements.map(e => ({
      title: e.querySelector(".editor-right-card-head .editor-right-text")?.textContent?.trim(),
      times: Array.from(e.querySelectorAll(".editor-right-card-head .editor-right-time"), x => x.textContent.trim()),
      skin: e.querySelector("input.score-skin-radio:checked")?.value ?? null,
      expanded: Boolean(e.querySelector(".editor-right-card-body.editor-unfold")),
    })));
  }

  async function readNamed(list) {
    const matches = list.map((card, index) => ({ ...card, index })).filter(card => card.title === title);
    if (matches.length !== 1) return null;
    const match = matches[0];
    if (!match.expanded) {
      await cards.nth(match.index).locator(".editor-right-card-head .editor-right-text").click(action);
      return (await readRatings())[match.index];
    }
    return match;
  }

  function matchesTime(card, start) {
    return card?.times.join(" ") === stamp(start) + " - " + stamp(start + 5);
  }

  function result(row, status, cid, start) {
    return start === undefined ? { bvid: row.bvid, cid, status }
      : { bvid: row.bvid, cid, start, status, title, type: "heart" };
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

  function chooseStart(row, duration, list) {
    const ranges = list.map(card => card.times.map(seconds));
    const available = [];
    for (let start = 15; start <= Math.min(45, Math.floor(duration) - 5); start += 1) {
      if (!ranges.some(([inPoint, outPoint]) => start < outPoint && start + 5 > inPoint)) {
        available.push(start);
      }
    }
    return available.includes(row.start) ? row.start
      : available[Math.floor(Math.random() * available.length)];
  }

  async function verify(row) {
    const cid = await identity(row.bvid);
    if (cid !== String(row.cid) || await submit.isVisible()) throw Error("没有可回读的已提交评分弹幕");
    await showRatings();
    const persisted = await readNamed(await readRatings());
    if (persisted?.skin !== "2" || !matchesTime(persisted, row.start)) {
      throw Error("重载后未回读到标题、时间和爱心样式");
    }
    const verified = result(row, "verified", cid, row.start);
    await journal(verified);
    return verified;
  }

  async function run(row) {
    const cid = await open(row.bvid);
    if (row.result?.status === "pending_verification") return verify(row.result);
    await showRatings();
    const existing = await readRatings();
    if (existing.some(card => card.title === title)) {
      const card = await readNamed(existing);
      const start = seconds(card?.times[0]);
      const same = card?.skin === "2" && start >= 15 && start <= 45 && matchesTime(card, start);
      const prior = same ? result(row, "already_present", cid, start) : result(row, "existing_rating", cid);
      await journal(prior);
      return prior;
    }

    const duration = await checkPlayback(row.result?.status === "not_playable" ? 11500 : 6500);
    const start = duration === null ? undefined : chooseStart(row, duration, existing);
    if (start === undefined) {
      const status = duration === null ? "not_playable" : duration < 20 ? "too_short" : "other_rating";
      const skipped = result(row, status, cid);
      await journal(skipped);
      return skipped;
    }

    let ownDraft = false;
    let checkpointed = false;
    try {
      if (await submit.isVisible()) throw Error("当前页面有既有未提交表单");
      await add.click(action);
      ownDraft = true;
      const draft = editor.locator('.editor-right-list-item .editor-right-card:has(.editor-right-card-body.editor-unfold input[placeholder="请输入标题"]:enabled)');
      const time = draft.locator(".editor-right-card-input-item.editor-right-time input");
      if (await time.count() !== 3) throw Error("新增评分弹幕的时间字段不唯一");
      const field = time.nth(2);
      await field.click(action);
      await field.press("Meta+a", action);
      await field.pressSequentially(String(start), action);
      await field.press("Tab", action);
      await draft.getByPlaceholder("请输入标题", { exact: true }).fill(title, action);
      await draft.locator('.editor-right-card-score-skin-mode:has(input[value="2"]) label').click(action);
      const staged = await readNamed(await readRatings());
      if (staged?.skin !== "2" || !matchesTime(staged, start) || await identity(row.bvid) !== cid) {
        throw Error("表单标题、起始时间或爱心样式与计划不一致");
      }

      const pending = result(row, "pending_verification", cid, start);
      await journal(pending);
      checkpointed = true;
      await submit.click(action);
      await submit.waitFor({ state: "hidden", ...action });
      await tab.reload();
      await category.waitFor({ state: "visible", timeout: 12000 });
      return verify(pending);
    } catch (error) {
      if (ownDraft && !checkpointed && await cancel.isVisible()) await cancel.click(action);
      throw error;
    }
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
  const complete = new Set(["verified", "already_present"]);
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
