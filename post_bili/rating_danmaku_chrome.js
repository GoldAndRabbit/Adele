// The publishing queue and the interactive backfill use the same editor logic.
const fs = require("node:fs");
const { randomUUID } = require("node:crypto");
const { chromium } = require("playwright");
const { createRatingRunner } = require("./rating_danmaku_browser");

function saveResult(path, job, result) {
  const temporary = path + "." + randomUUID() + ".tmp";
  try {
    const entry = { ...result, checked_at: new Date().toISOString() };
    fs.writeFileSync(temporary, JSON.stringify({ ...job, result: entry }) + "\n", { mode: 0o600 });
    fs.renameSync(temporary, path);
  } finally {
    fs.rmSync(temporary, { force: true });
  }
}

async function main(mode, profile, path) {
  const login = mode === "login";
  const context = await chromium.launchPersistentContext(profile, {
    channel: "chrome",
    headless: !login,
    args: login ? [] : ["--mute-audio"],
    timeout: 25000,
  });
  try {
    const page = context.pages()[0] ?? await context.newPage();
    if (login) {
      await page.goto("https://member.bilibili.com/", { waitUntil: "domcontentloaded" });
      await page.getByText(/成为UP主的第/).first().waitFor({ timeout: 10 * 60 * 1000 });
      return 0;
    }

    let throttled = false;
    page.on("response", response => {
      const host = new URL(response.url()).hostname;
      if (["api.bilibili.com", "member.bilibili.com"].includes(host) &&
          [412, 429].includes(response.status())) throttled = true;
    });
    const job = JSON.parse(fs.readFileSync(path, "utf8"));
    const tab = {
      playwright: page,
      url: () => page.url(),
      goto: url => page.goto(url, { waitUntil: "domcontentloaded", timeout: 20000 }),
      reload: () => page.reload({ waitUntil: "domcontentloaded", timeout: 20000 }),
      csrf: async () => {
        const cookies = await context.cookies("https://api.bilibili.com");
        return cookies.find(c => c.name === "bili_jct")?.value ?? "";
      },
    };
    const runner = createRatingRunner(tab, result => {
      if (throttled && result.status === "pending_verification") throw Error("platform cooldown");
      job.result = { ...result, checked_at: new Date().toISOString() };
      saveResult(path, job, result);
    });
    try {
      await runner.run(job);
      return throttled ? 4 : 0;
    } catch (error) {
      if (throttled) return 4;
      if (String(error?.message || error).includes("登录") ||
          new URL(page.url()).hostname === "passport.bilibili.com" ||
          await page.getByText(/^(请先登录|账号未登录|登录失效)$/).first().isVisible().catch(() => false)) return 3;
      console.error(String(error?.stack || error));
      return 1;
    }
  } finally {
    await context.close();
  }
}

main(...process.argv.slice(2)).then(code => { process.exitCode = code; }, () => { process.exitCode = 1; });
