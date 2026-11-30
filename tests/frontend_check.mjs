// 前端纯逻辑回归（R12/R16/R18）：用 node:vm 加载真实 app.js，驱动真实函数断言。
// 只验证与 DOM 无关的纯逻辑；视觉/交互仍需浏览器人工验收。
import vm from "node:vm";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const src = ["review.js", "file-browser.js", "settings.js", "app.js"]
  .map((name) => fs.readFileSync(path.join(here, "..", "app", "web", name), "utf8")).join("\n");

const stubEl = () => ({
  value: "", textContent: "", innerHTML: "", checked: false, disabled: false,
  dataset: {}, style: {},
  classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } },
  addEventListener() {}, querySelector() { return null; },
  querySelectorAll() { return []; }, closest() { return null; },
  scrollIntoView() {}, appendChild() {}, remove() {},
});

const documentStub = {
  getElementById() { return null; },
  querySelectorAll() { return []; },
  createElement() { return stubEl(); },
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
vm.runInContext(
  src + "\n;globalThis.__t = { dirOf, tsvCell, buildAxlesTsv, filterAxles, formatTsPrecise," +
  " setAxles: (a) => { currentAxles = a; } };",
  ctx,
);

const t = ctx.__t;
const failures = [];
function check(name, fn) {
  try { fn(); } catch (err) { failures.push(name + ": " + err.message); }
}
function eq(actual, expected, label) {
  if (actual !== expected) {
    throw new Error((label || "") + " 期望 " + JSON.stringify(expected) +
      "，实际 " + JSON.stringify(actual));
  }
}

// R18：盘符根目录 / UNC / POSIX
check("dirOf 盘符根", () => eq(t.dirOf("D:\\video.mp4"), "D:\\"));
check("dirOf 普通目录", () => eq(t.dirOf("D:\\a\\b.mp4"), "D:\\a"));
check("dirOf 目录末尾反斜杠", () => eq(t.dirOf("D:\\a\\"), "D:\\"));
check("dirOf UNC 共享", () => eq(t.dirOf("\\\\server\\share"), "\\\\server\\share\\"));
check("dirOf UNC 文件", () => eq(t.dirOf("\\\\server\\share\\x.mp4"), "\\\\server\\share"));
check("dirOf POSIX 文件", () => eq(t.dirOf("/a/b/c.mp4"), "/a/b"));
check("dirOf POSIX 一级", () => eq(t.dirOf("/a"), "/"));
check("dirOf 空", () => eq(t.dirOf(""), ""));

// R16：制表符/换行/公式前缀
check("tsvCell 折叠空白", () => eq(t.tsvCell("a\tb\nc\rd"), "a b c d"));
check("tsvCell 公式前缀", () => eq(t.tsvCell("=1+1"), "'=1+1"));
check("tsvCell 加号前缀", () => eq(t.tsvCell("+86"), "'+86"));
check("tsvCell 负号前缀", () => eq(t.tsvCell("-5"), "'-5"));
check("tsvCell 普通文本", () => eq(t.tsvCell("普通标题"), "普通标题"));

// R16：整块 TSV 仍是「表头 + 每轴一行」，不被内容里的换行撑开
check("buildAxlesTsv 行数", () => {
  t.setAxles([
    { id: 1, start: 1.25, end: 20.75, title: "标题\t带制表符",
      reason: "第一行\n第二行", score: 8 },
    { id: 2, start: 30, end: 40, title: "第二条", reason: "普通", score: 7 },
  ]);
  const tsv = t.buildAxlesTsv();
  const lines = tsv.split("\n");
  eq(lines.length, 3, "行数");
  const cells = lines[1].split("\t");
  eq(cells.length, 6, "列数");
  eq(cells[3], "标题 带制表符", "标题单元格");
  eq(cells[4], "第一行 第二行", "理由单元格");
});

check("扩展 TSV 增加说明字段", () => {
  t.setAxles([{ start: 0, end: 20, editorial: {summary: "发生了什么", category: "reaction"} }]);
  const rows = t.buildAxlesTsv(true).split("\n").map((line) => line.split("\t"));
  eq(rows[0].slice(6).join(","), "梗概,剪辑看点,类型,关键词");
  eq(rows[1][8], "反应");
});

check("筛选按复核时长、类型和 OCR 文字筛选", () => {
  const clips = [
    { id: 1, start: 10, end: 99, review_end: 65, reviewed: true, score: 8,
      editorial: {category: "gameplay"}, screen_text: {hits: [{text: "通关挑战"}]} },
    { id: 2, start: 20, end: 80, score: 9, editorial: {category: "humor", summary: "通关后反转"} },
    { id: 3, start: 20, end: 30, score: 7, title: "无关片段" },
  ];
  const selected = t.filterAxles(clips, {search: "通关", score: 8, duration: "short", sort: "score"});
  eq(selected.map((clip) => clip.id).join(","), "2,1");
  eq(t.filterAxles(clips, {review: "reviewed", category: "gameplay"}).length, 1);
  eq(t.filterAxles(clips, {category: "unknown"}).length, 1);
});
check("时间戳小数进位", () => eq(t.formatTsPrecise(59.999), "00:01:00"));

if (failures.length) {
  console.error("前端逻辑检查失败：\n - " + failures.join("\n - "));
  process.exit(1);
}
console.log("前端逻辑检查通过（dirOf / tsvCell / buildAxlesTsv）");
