// 前端异步归属回归（R12 / R13）：用 node:vm 驱动真实 app.js，
// 通过可控的 api() stub 制造"迟到响应"和"切任务"，断言界面不被串写。
import vm from "node:vm";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const src = ["review.js", "file-browser.js", "settings.js", "app.js"]
  .map((name) => fs.readFileSync(path.join(here, "..", "app", "web", name), "utf8")).join("\n");

function makeEl(id) {
  const classes = new Set();
  return {
    id, textContent: "", innerHTML: "", value: "", checked: false, disabled: false,
    dataset: {}, style: {},
    classList: {
      add(c) { classes.add(c); },
      remove(c) { classes.delete(c); },
      toggle(c, force) {
        if (force === undefined) { classes.has(c) ? classes.delete(c) : classes.add(c); }
        else if (force) { classes.add(c); } else { classes.delete(c); }
        return classes.has(c);
      },
      contains(c) { return classes.has(c); },
    },
    addEventListener() {}, querySelector() { return null; },
    querySelectorAll() { return []; }, closest() { return null; },
    scrollIntoView() {}, appendChild() {}, remove() {},
  };
}

const els = new Map();
const el = (id) => {
  if (!els.has(id)) els.set(id, makeEl(id));
  return els.get(id);
};

const documentStub = {
  getElementById: (id) => el(id),
  querySelectorAll: () => [],
  querySelector: () => null,
  createElement: () => {
    const e = makeEl("tmp");
    let html = "";
    Object.defineProperty(e, "textContent", {
      get() { return html; },
      set(v) {
        html = String(v)
          .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
      },
    });
    Object.defineProperty(e, "innerHTML", {
      get() { return html; },
      set(v) { html = String(v); },
    });
    return e;
  },
  addEventListener() {},
  documentElement: { dataset: {} },
  body: { classList: { add() {}, remove() {} }, appendChild() {} },
};

const sandbox = {
  document: documentStub,
  window: {},
  console,
  setTimeout,
  clearTimeout,
  setInterval: () => 0,
  clearInterval() {},
  localStorage: { getItem: () => null, setItem() {} },
  navigator: { clipboard: { writeText: async () => {} } },
  fetch: async () => ({ ok: true, json: async () => ({}) }),
  AbortController,
  encodeURIComponent,
  decodeURIComponent,
  String,
  Number,
  Math,
  JSON,
};
sandbox.globalThis = sandbox;
const ctx = vm.createContext(sandbox);
vm.runInContext(src + "\n;globalThis.__t = {" +
  " setApi: (fn) => { api = fn; }," +
  " setTask: (id) => { currentTaskId = id; }," +
  " bumpToken: () => { reportToken++; }," +
  " loadSubtitle, loadExportResults, checkSiblingDanmaku," +
  " setDanmakuValue, syncDanmakuForVideos, setSelectedVideos: (v) => { selectedVideos = v; }," +
  " renderCoverage," +
  " danmakuSource: () => danmakuSource } ;", ctx);

const t = ctx.__t;
const failures = [];
const checks = [];
function check(name, fn) {
  return Promise.resolve()
    .then(fn)
    .then(() => checks.push("ok   " + name))
    .catch((err) => failures.push(name + ": " + err.message));
}
function eq(actual, expected, label) {
  if (actual !== expected) {
    throw new Error((label || "") + " 期望 " + JSON.stringify(expected) +
      "，实际 " + JSON.stringify(actual));
  }
}
function includes(haystack, needle, label) {
  if (!String(haystack).includes(needle)) {
    throw new Error((label || "") + " 期望包含 " + JSON.stringify(needle) +
      "，实际 " + JSON.stringify(String(haystack).slice(0, 120)));
  }
}
function notIncludes(haystack, needle, label) {
  if (String(haystack).includes(needle)) {
    throw new Error((label || "") + " 不应包含 " + JSON.stringify(needle));
  }
}

const deferred = () => {
  let resolve;
  const promise = new Promise((res) => { resolve = res; });
  return { promise, resolve };
};

// ---------- R12：迟到的字幕响应不能写进新任务 ----------
await check("R12 字幕：切任务后丢弃迟到响应", async () => {
  const pending = deferred();
  t.setApi((url) => (url.includes("/subtitle") ? pending.promise : Promise.resolve({})));
  const box = ctx.document.getElementById("subtitle-content");
  box.textContent = "";

  t.setTask("TASK-A");
  const inflight = t.loadSubtitle();          // A 的请求还没回来
  t.setTask("TASK-B");
  t.bumpToken();                               // 用户切到 B
  pending.resolve({ path: "A.srt", content: "A 的字幕" });
  await inflight;

  eq(box.textContent, "", "B 页面不应出现 A 的字幕");
});

// ---------- R12：迟到的导出列表不能写进新任务 ----------
await check("R12 导出列表：切任务后丢弃迟到响应", async () => {
  const pending = deferred();
  t.setApi((url) => (url.endsWith("/exports") ? pending.promise : Promise.resolve({})));
  const box = ctx.document.getElementById("export-results");
  box.innerHTML = "";

  t.setTask("TASK-A");
  const inflight = t.loadExportResults();
  t.setTask("TASK-B");
  t.bumpToken();
  pending.resolve([{ filename: "clip_A_001.mp4", start: 1, end: 2, title: "A", status: "ok" }]);
  await inflight;

  notIncludes(box.innerHTML, "clip_A_001.mp4", "B 页面不应出现 A 的导出文件");
});

// ---------- R12：A→B→A 回来后，第一轮 A 的迟到响应也不能覆盖 ----------
await check("R12 A→B→A：旧令牌的响应仍被丢弃", async () => {
  const pending = deferred();
  t.setApi((url) => (url.includes("/subtitle") ? pending.promise : Promise.resolve({})));
  const box = ctx.document.getElementById("subtitle-content");
  box.textContent = "";

  t.setTask("TASK-A");
  const inflight = t.loadSubtitle();           // 第一次进入 A
  t.setTask("TASK-B");
  t.bumpToken();
  t.setTask("TASK-A");                          // 又切回 A（令牌已变）
  t.bumpToken();
  pending.resolve({ path: "A.srt", content: "旧 A 的字幕" });
  await inflight;

  eq(box.textContent, "", "旧令牌的响应不应写入");
});

// ---------- R13：手动弹幕优先，自动关联不得覆盖 ----------
await check("R13 手动弹幕不被自动关联覆盖", async () => {
  t.setApi(async (url) => (url.includes("sibling-danmaku")
    ? { path: "D:/auto/same-name.xml" } : {}));

  t.setDanmakuValue("D:/mine/hand-picked.xml", "manual");
  eq(t.danmakuSource(), "manual", "来源应为 manual");

  await t.checkSiblingDanmaku("D:/video/a.mp4");
  eq(ctx.document.getElementById("danmaku_path").value, "D:/mine/hand-picked.xml",
    "手动值必须保留");
});

// ---------- R13：自动值随视频变化，没有同名弹幕时清空 ----------
await check("R13 自动值在换视频且无同名弹幕时清空", async () => {
  t.setApi(async () => ({ path: null }));
  t.setDanmakuValue("D:/auto/same-name.xml", "auto");
  await t.checkSiblingDanmaku("D:/video/other.mp4");
  eq(ctx.document.getElementById("danmaku_path").value, "", "自动值应被清空");
  eq(t.danmakuSource(), null, "来源应清空");
});

// ---------- R13：多选时不能沿用单视频的自动弹幕 ----------
await check("R13 多选时不共用单视频的自动弹幕", async () => {
  t.setApi(async () => ({ path: "D:/auto/same-name.xml" }));
  t.setDanmakuValue("D:/auto/same-name.xml", "auto");
  t.setSelectedVideos([{ path: "D:/a.mp4", name: "a.mp4" },
                       { path: "D:/b.mp4", name: "b.mp4" }]);
  t.syncDanmakuForVideos();
  eq(ctx.document.getElementById("danmaku_path").value, "",
    "多选时不应把单视频的自动值提升为整批共享值");
});

// ---------- R13：手动填写后切视频，自动关联也不能顶掉 ----------
await check("R13 手动值在切视频后仍然保留", async () => {
  t.setApi(async () => ({ path: "D:/auto/new.xml" }));
  t.setSelectedVideos([{ path: "D:/a.mp4", name: "a.mp4" }]);
  t.setDanmakuValue("D:/mine/hand.xml", "manual");
  t.setSelectedVideos([{ path: "D:/b.mp4", name: "b.mp4" }]);
  t.syncDanmakuForVideos();
  await new Promise((r) => setTimeout(r, 10));
  eq(ctx.document.getElementById("danmaku_path").value, "D:/mine/hand.xml",
    "手动值不能被自动关联覆盖");
});



// ---------- 覆盖率面板：unknown / partial / complete 三种呈现 ----------
await check("覆盖率面板：未知状态不伪装成完成", async () => {
  const box = ctx.document.getElementById("coverage-box");
  t.renderCoverage({ status: "unknown", summary: "旧格式", notes: ["旧版覆盖率格式"] });
  includes(box.innerHTML, "覆盖率未知", "应明确写出未知");
  includes(box.innerHTML, "旧版覆盖率格式", "应展示 notes");
  eq(box.classList.contains("ok"), false, "未知状态不能标绿");
  eq(box.classList.contains("hidden"), false, "未知状态仍需展示");
});

await check("覆盖率面板：部分完成显示失败数与未覆盖区间", async () => {
  const box = ctx.document.getElementById("coverage-box");
  t.renderCoverage({
    version: 2, status: "partial", partial: true, ratio: 0.5,
    stages: { asr: { total: 1, ok: 1, degraded: 0, pending: [], failed: [], ratio: 1.0 },
              llm: { total: 2, ok: 1, degraded: 0, pending: [],
                     failed: [{ start: 50, end: 100, error: "boom" }], ratio: 0.5 } },
    failed_intervals: [[50, 100]], notes: [],
  });
  includes(box.innerHTML, "部分完成", "应标记部分完成");
  includes(box.innerHTML, "失败 1", "应显示失败块数");
  includes(box.innerHTML, "未覆盖区间", "应显示未覆盖区间");
  eq(box.classList.contains("ok"), false, "部分完成不能标绿");
});

await check("覆盖率面板：全量覆盖才标绿", async () => {
  const box = ctx.document.getElementById("coverage-box");
  t.renderCoverage({
    version: 2, status: "complete", partial: false, ratio: 1,
    stages: { asr: { total: 1, ok: 1, degraded: 0, pending: [], failed: [], ratio: 1 },
              llm: { total: 2, ok: 2, degraded: 0, pending: [], failed: [], ratio: 1 } },
    failed_intervals: [], notes: [],
  });
  includes(box.innerHTML, "全量覆盖", "应显示全量覆盖");
  eq(box.classList.contains("ok"), true, "全量覆盖应标绿");
});

// ---------- 反向对照：证明上面的用例确实能发现"没有守卫"的情况 ----------
const controls = [];
async function control(name, fn) {
  try { await fn(); controls.push("ok   " + name); }
  catch (err) { failures.push("反向对照失效 " + name + ": " + err.message); }
}

await control("对照：不切任务时迟到响应确实会写入（守卫不是空转）", async () => {
  const pending = deferred();
  t.setApi((url) => (url.includes("/subtitle") ? pending.promise : Promise.resolve({})));
  const box = ctx.document.getElementById("subtitle-content");
  box.textContent = "";
  t.setTask("TASK-SAME");
  const inflight = t.loadSubtitle();
  pending.resolve({ path: "S.srt", content: "同任务字幕" });
  await inflight;
  includes(box.textContent, "同任务字幕", "同一任务应正常写入");
});

await control("对照：自动来源会被同名弹幕覆盖（说明优先级逻辑真的在起作用）", async () => {
  t.setApi(async () => ({ path: "D:/auto/next.xml" }));
  t.setDanmakuValue("D:/auto/old.xml", "auto");
  await t.checkSiblingDanmaku("D:/video/x.mp4");
  eq(ctx.document.getElementById("danmaku_path").value, "D:/auto/next.xml",
    "自动来源应随视频更新");
});

if (failures.length) {
  console.error("前端异步归属检查失败：\n - " + failures.join("\n - "));
  process.exit(1);
}
console.log("前端检查通过（R12 异步归属×3 / R13 弹幕来源×4 / 覆盖率面板×3；反向对照 " + controls.length + " 项）");
