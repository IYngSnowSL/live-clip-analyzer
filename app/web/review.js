"use strict";

/* ---------------- 打轴结果 ---------------- */

function renderReport(task) {
  const filename = (task.video_path || "").split(/[\\/]/).pop();
  const status = {pending: "已排队", running: "处理中", done: "已完成",
    partial: "部分完成", failed: "未完成"}[task.status] || "";
  $("report-title").textContent = filename || "打轴结果";
  $("report-status").textContent = [status, task.status === "running" ? (task.progress || 0) + "%" : "",
    task.message].filter(Boolean).join(" · ");
  $("link-video").href = `/api/tasks/${task.id}/video`;
  $("link-csv").href = `/api/tasks/${task.id}/axles.csv?editorial=true`;
  $("report-card").classList.remove("hidden");
  $("win-empty").classList.add("hidden");
  const srtBox = $("srt-hint");
  if (task.srt_path) {
    srtBox.textContent = "全场字幕已生成，可在「全场字幕」查看或复制文件路径。";
    srtBox.classList.remove("hidden");
  } else {
    srtBox.classList.add("hidden");
  }
  renderCoverage(task.coverage);
}

// 覆盖率面板（R05）：部分失败必须说出来，不能只显示“完成”
function renderCoverage(coverage) {
  const box = $("coverage-box");
  if (!box) return;
  if (!coverage) {
    box.classList.add("hidden");
    box.innerHTML = "";
    return;
  }
  const status = String(coverage.status || "");
  if (status === "unknown") {
    box.classList.remove("ok");
    box.classList.remove("hidden");
    const notes = (coverage.notes || []).slice(0, 4)
      .map((n) => `<li>${escapeHtml(String(n))}</li>`).join("");
    const noteList = notes
      ? '<ul class="coverage-fail-list">' + notes + "</ul>"
      : "";
    box.innerHTML = "⚠️ <b>覆盖率未知</b>：旧任务或旧缓存没有覆盖率记录，无法确认是否完整。" +
      (coverage.summary ? "（" + escapeHtml(coverage.summary) + "）" : "") +
      noteList;
    return;
  }
  const stages = coverage.stages || {};
  const names = ["asr", "llm"].filter((n) => stages[n] && stages[n].total);
  if (!names.length) {
    box.classList.add("hidden");
    box.innerHTML = "";
    return;
  }
  const partial = !!coverage.partial;
  const parts = names.map((n) => {
    const st = stages[n] || {};
    const pct = Math.round((Number(st.ratio) || 0) * 100);
    const bits = [];
    const failed = (st.failed || []).length;
    const degraded = st.degraded || 0;
    const pending = (st.pending || []).length;
    if (failed) bits.push(`<span class="coverage-warn">失败 ${failed}</span>`);
    if (degraded) bits.push(`<span class="coverage-warn">降级 ${degraded}</span>`);
    if (pending) bits.push(`<span class="coverage-warn">未处理 ${pending}</span>`);
    const tail = bits.length ? `（${bits.join("、")}）` : "";
    const label = n === "asr" ? "转写" : "内容分析";
    return `${label}覆盖 ${pct}%（${st.ok}/${st.total} 块）${tail}`;
  });
  const intervals = coverage.failed_intervals || [];
  const gapHtml = intervals.length
    ? `<div class="coverage-gaps">未覆盖区间：「${intervals.slice(0, 6).map((r) =>
        escapeHtml(formatTs(r[0]) + "-" + formatTs(r[1]))).join("、")}${intervals.length > 6 ? " …" : ""}」</div>`
    : "";
  const notes = (coverage.notes || []).filter((n) => String(n).trim()).slice(0, 4);
  const notesHtml = notes.length
    ? `<ul class="coverage-fail-list">${notes.map((n) => `<li>${escapeHtml(String(n))}</li>`).join("")}</ul>`
    : "";
  box.classList.toggle("ok", !partial);
  box.classList.remove("hidden");
  box.innerHTML = `${partial ? "⚠️ <b>部分完成</b>：" : "✅ 全量覆盖："}${parts.join("；")}${gapHtml}${notesHtml}`;
}

function scoreClass(score) {
  const s = Number(score) || 0;
  if (s >= 9) return "score-high";
  if (s >= 7) return "score-mid";
  return "score-low";
}

const CLIP_CATEGORIES = {
  humor: "搞笑", reaction: "反应", story: "叙事", opinion: "观点",
  gameplay: "游戏", interaction: "互动", other: "其他",
};

function clipBounds(axle) {
  const start = Number(axle.review_start ?? axle.start);
  const end = Number(axle.review_end ?? axle.end);
  return { start, end, duration: Math.max(0, end - start) };
}

function filterAxles(axles, filters) {
  const keywords = String(filters.search || "").trim().toLowerCase().split(/\s+/).filter(Boolean);
  const selected = axles.filter((axle) => {
    const editorial = axle.editorial || {};
    const category = editorial.category || "unknown";
    const { duration } = clipBounds(axle);
    const length = duration <= 60 ? "short" : duration <= 180 ? "medium" : "long";
    const review = axle.reviewed ? "reviewed" : "waiting";
    if ((Number(axle.score) || 0) < (Number(filters.score) || 0)) return false;
    if (filters.category && category !== filters.category) return false;
    if (filters.review && review !== filters.review) return false;
    if (filters.duration && length !== filters.duration) return false;
    if (!keywords.length) return true;
    const text = [axle.review_title, axle.title, CLIP_CATEGORIES[category], axle.reason,
      editorial.summary, editorial.hook, editorial.event, ...(editorial.tags || []),
      ...(axle.quotes || []).map((quote) => quote.text),
      ...(axle.screen_text?.hits || []).map((hit) => hit.text)].join(" ").toLowerCase();
    return keywords.every((keyword) => text.includes(keyword));
  });
  return selected.sort((left, right) => {
    const l = clipBounds(left);
    const r = clipBounds(right);
    if (filters.sort === "score") return (Number(right.score) || 0) - (Number(left.score) || 0) || l.start - r.start;
    if (filters.sort === "duration") return l.duration - r.duration || l.start - r.start;
    return l.start - r.start;
  });
}

const FILTER_FIELDS = {
  "axle-search": ["search", ""], "axle-sort": ["sort", "time"],
  "axle-category": ["category", ""], "axle-review": ["review", ""],
  "axle-duration": ["duration", ""], "score-filter": ["score", "0"],
};

function resetFilters() {
  for (const [id, [, initial]] of Object.entries(FILTER_FIELDS)) {
    const field = $(id);
    if (field) field.value = initial;
  }
}

function timeLink(taskId, timestamp, label, end = "") {
  const start = Number(timestamp);
  const url = "/static/preview.html?" + new URLSearchParams({task: taskId, t: start});
  return '<a class="time-link" data-seek="' + start + '" data-end="' + end +
    '" href="' + escapeAttr(url) + '" target="_blank" rel="noopener">' + escapeHtml(label) + '</a>';
}

function renderAxles(axles, taskId) {
  const tid = taskId || currentTaskId;
  const filters = Object.fromEntries(Object.entries(FILTER_FIELDS).map(([id, [key, initial]]) =>
    [key, $(id)?.value ?? initial]));
  const filtered = filterAxles(axles, filters);
  const box = $("axles-container");
  $("score-filter-count").textContent = "显示 " + filtered.length + " / " + axles.length + " 条";
  if (!filtered.length) {
    box.innerHTML = '<div class="empty-state">' +
      (axles.length ? "没有符合当前筛选条件的切片。" : "暂无切片候选。") + '</div>';
    return;
  }

  box.innerHTML = filtered.map((axle) => {
    const { start, end, duration } = clipBounds(axle);
    const title = axle.review_title || axle.title || "未命名片段";
    const editorial = axle.editorial || {};
    const category = CLIP_CATEGORIES[editorial.category] || "未分类";
    const tags = [category, formatDuration(duration), axle.reviewed ? "已复核" : "待复核", ...(editorial.tags || [])];
    const descriptions = [
      ["发生了什么", editorial.summary],
      ["剪辑看点", editorial.hook],
      [editorial.hook ? "剪辑建议" : "推荐理由", axle.reason],
    ].filter(([, value]) => value);
    const quotes = clipEvidenceInRange(axle, start, end);
    const screen = axle.screen_text;
    const time = formatTsPrecise(start) + " – " + formatTsPrecise(end);
    const score = Number(axle.score) || 0;
    const id = Number(axle.id);
    const detail = descriptions.length ? '<dl class="clip-copy">' +
      descriptions.map(([label, value]) => '<div><dt>' + label + '</dt><dd>' + escapeHtml(value) + '</dd></div>').join("") + '</dl>' : "";
    const quotesHtml = quotes.length
      ? '<div class="clip-evidence"><strong>字幕原话</strong><ul>' + quotes.map((quote) =>
        '<li>' + timeLink(tid, quote.start, formatTsPrecise(quote.start)) + ' · ' + escapeHtml(quote.text) +
        (quote.use ? ' <span class="muted">' + escapeHtml(quote.use) + '</span>' : '') + '</li>').join("") + '</ul></div>'
      : '<div class="clip-evidence muted">当前区间暂无可核对的字幕原话。</div>';
    const screenHtml = screen?.key ? '<div class="clip-evidence"><strong>画面文字</strong> ' +
      '<span class="muted">识别了 ' + Number(screen.frames) + ' 个不同画面</span>' +
      (screen.hits?.length ? '<ul>' + screen.hits.map((hit) =>
        '<li>' + timeLink(tid, hit.t, formatTsPrecise(hit.t)) + ' · ' + escapeHtml(hit.text) + '</li>').join("") + '</ul>'
        : '<p class="muted">抽取的画面中未识别到文字。</p>') + '</div>' : "";
    const peaks = (axle.danmaku_peaks || []).filter((p) => p.t >= start && p.t <= end);
    const peaksHtml = peaks.length ? '<div class="clip-evidence">弹幕峰值 · ' + peaks.map((p) =>
      timeLink(tid, p.t, formatTs(p.t) + "（" + Number(p.count) + " 条）")).join("　") + '</div>' : "";
    return '<article class="axle-item">' +
      '<div class="head"><div><span class="clip-clock">' + timeLink(tid, start, time, end) + '</span>' +
      '<h2 class="clip-title">' + escapeHtml(title) + '</h2></div>' +
      '<span class="clip-score ' + scoreClass(score) + '"><strong>' + score + '</strong>模型评分</span></div>' +
      '<div class="clip-tags">' + tags.map((tag, index) =>
        '<span class="clip-tag ' + (index === 0 ? "category" : index === 2 && axle.reviewed ? "good" : "") +
        '">' + escapeHtml(tag) + '</span>').join("") + '</div>' +
      detail + quotesHtml + screenHtml + peaksHtml +
      '<div class="actions">' +
      '<button class="btn-preview-axle" data-seek="' + start + '" data-end="' + end + '">预览片段</button>' +
      '<button class="btn-edit" data-id="' + id + '">复核打轴</button>' +
      '<button class="btn-ocr" data-id="' + id + '">' + (screen?.key ? "重新读取画面文字" : "识别画面文字") + '</button>' +
      '<button class="btn-export-one" data-id="' + id + '">导出片段</button>' +
      '<button class="btn-copy-one" data-text="' + escapeAttr("[" + time + "] " + title) + '">复制时间标记</button></div></article>';
  }).join("");
}

function clipEvidenceInRange(axle, start, end) {
  return (axle.quotes || []).filter((quote) => Number.isFinite(quote.start) && Number.isFinite(quote.end) &&
    quote.start >= start - 0.01 && quote.end <= end + 0.01);
}

let playerRange = null;

function closePlayer() {
  const video = $("review-video");
  if (!video) return;
  playerRange = null;
  video.pause();
  video.removeAttribute("src");
  video.load();
  $("inline-player").classList.add("hidden");
}

function jumpToPlayback() {
  const video = $("review-video");
  if (!playerRange || !video || video.readyState < 1) return;
  video.currentTime = Math.max(0, Math.min(playerRange.start, video.duration || playerRange.start));
  video.play().catch(() => {});
}

function previewAt(start, end) {
  if (!currentTaskId || !Number.isFinite(start)) return;
  const video = $("review-video");
  playerRange = { start, end };
  $("inline-player-title").textContent = "预览 · " + formatTsPrecise(start) +
    (end ? " – " + formatTsPrecise(end) : "");
  $("inline-player-message").textContent = "";
  $("inline-player").classList.remove("hidden");
  $("inline-player").scrollIntoView({ block: "nearest" });
  const source = "/api/tasks/" + encodeURIComponent(currentTaskId) + "/video";
  if (video.getAttribute("src") !== source || video.error) {
    video.src = source;
    video.load();
  } else {
    jumpToPlayback();
  }
}

async function runAxleOCR(button) {
  const scope = reportScope();
  if (!scope.taskId) return;
  const previousLabel = button.textContent;
  button.disabled = true;
  button.textContent = "正在识别…";
  try {
    await api("/api/tasks/" + encodeURIComponent(scope.taskId) + "/axles/" + Number(button.dataset.id) + "/ocr",
      { method: "POST", timeoutMs: 240000 });
    if (scopeAlive(scope)) await refreshReportData(scope.taskId);
  } catch (error) {
    if (scopeAlive(scope)) toast(error.message);
  } finally {
    button.disabled = false;
    button.textContent = previousLabel;
  }
}

function initReviewWorkspace() {
  for (const id of Object.keys(FILTER_FIELDS)) {
    $(id).addEventListener("input", () => renderAxles(currentAxles, currentTaskId));
  }
  $("btn-reset-filters").addEventListener("click", () => {
    resetFilters();
    renderAxles(currentAxles, currentTaskId);
  });
  $("btn-close-player").addEventListener("click", closePlayer);
  const video = $("review-video");
  video.addEventListener("loadedmetadata", jumpToPlayback);
  video.addEventListener("error", () => {
    if (playerRange) $("inline-player-message").textContent = "视频暂不可用，预览可能仍在准备。";
  });
  video.addEventListener("timeupdate", () => {
    if (playerRange?.end && video.currentTime >= playerRange.end) {
      video.pause();
      playerRange.end = null;
    }
  });
  $("report-card").addEventListener("click", (event) => {
    const seek = event.target.closest("[data-seek]");
    if (seek && !event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey) {
      event.preventDefault();
      previewAt(Number(seek.dataset.seek), seek.dataset.end ? Number(seek.dataset.end) : null);
      return;
    }
    const action = event.target.closest("#axles-container button");
    if (!action) return;
    if (action.classList.contains("btn-edit")) openEdit(action.dataset.id);
    if (action.classList.contains("btn-export-one")) exportAxleIds([Number(action.dataset.id)], action);
    if (action.classList.contains("btn-copy-one")) copyToClipboard(action.dataset.text, "时间标记");
    if (action.classList.contains("btn-ocr")) runAxleOCR(action);
  });
}


/* ---------------- 复制（共享表格友好） ---------------- */

async function copyToClipboard(text, label) {
  try {
    await navigator.clipboard.writeText(text);
  } catch (e) {
    const ta = document.createElement("textarea");
    ta.value = text;
    document.body.appendChild(ta);
    ta.select();
    document.execCommand("copy");
    ta.remove();
  }
  toast(`✅ 已复制${label || ""}到剪贴板（可直接粘贴到 Excel / 共享表格）`);
}

function toast(msg) {
  // 轻量提示条：不占用报告状态栏（避免被进度轮询冲掉）
  let el = document.getElementById("toast");
  if (!el) {
    el = document.createElement("div");
    el.id = "toast";
    document.body.appendChild(el);
  }
  el.textContent = msg;
  el.classList.add("show");
  clearTimeout(el._hideTimer);
  el._hideTimer = setTimeout(() => el.classList.remove("show"), 2500);
}

// R16：粘贴表格要求单元格内不能有制表符/回车/换行，公式前缀也要处理
function tsvCell(value) {
  let s = String(value == null ? "" : value).replace(/[\t\r\n]+/g, " ");
  if (/^[=+\-@]/.test(s)) s = "'" + s;
  return s;
}

function buildAxlesTsv(includeEditorial = false) {
  const rows = [["开始", "结束", "时长(秒)", "标题", "推荐理由", "评分"]];
  if (includeEditorial) rows[0].push("梗概", "剪辑看点", "类型", "关键词");
  const sorted = [...currentAxles].sort((x, y) => (x.review_start ?? x.start) - (y.review_start ?? y.start));
  for (const a of sorted) {
    const start = a.review_start ?? a.start;
    const end = a.review_end ?? a.end;
    const row = [
      formatTs(start),
      formatTs(end),
      String(Math.max(0, Math.round(end - start))),
      tsvCell(a.review_title || a.title || ""),
      tsvCell(a.reason || ""),
      String(a.score ?? 0),
    ];
    if (includeEditorial) {
      const editorial = a.editorial || {};
      row.push(tsvCell(editorial.summary), tsvCell(editorial.hook),
        CLIP_CATEGORIES[editorial.category] || "", tsvCell((editorial.tags || []).join("、")));
    }
    rows.push(row);
  }
  return rows.map((r) => r.join("\t")).join("\n");
}

function openEdit(axleId) {
  const a = currentAxles.find((x) => String(x.id) === String(axleId));
  if (!a) return;
  $("edit-id").value = a.id;
  $("edit-start").value = a.review_start ?? a.start ?? 0;
  $("edit-end").value = a.review_end ?? a.end ?? 0;
  $("edit-title").value = a.review_title || a.title || "";
  $("edit-modal").classList.remove("hidden");
}

/* ---------------- 窗口开关（第二页嵌套覆盖） ---------------- */

function openWindow() {
  document.body.classList.add("view-report");
}

function closeReport() {
  closePlayer();
  document.body.classList.remove("view-report");
  reportToken++; // 使在飞的 openReport/轮询回调失效
  currentTaskId = null;
  $("report-card").classList.add("hidden");
  $("win-empty").classList.remove("hidden");
  if (timer) {
    clearInterval(timer);
    timer = null;
  }
}

async function openReport(taskId) {
  const token = ++reportToken;
  currentTaskId = taskId;
  closePlayer();
  $("report-card").classList.add("hidden");
  $("win-empty").classList.remove("hidden");
  $("win-empty").textContent = "正在读取任务…";
  resetSubtitleState();
  resetFilters();
  openWindow();
  $("win-main").scrollTop = 0;
  const task = await api(`/api/tasks/${taskId}`);
  if (token !== reportToken) return;
  renderReport(task);
  await loadTasks();
  if (token !== reportToken) return;
  $("export-results").innerHTML = `<div class="muted">暂无导出结果。</div>`;
  await loadExportResults();
  if (token !== reportToken) return;
  await refreshReportData(taskId);
  if (token !== reportToken) return;
  startPolling(taskId, token);
}

async function refreshReportData(taskId) {
  const tid = taskId || currentTaskId;
  if (!tid) return;
  const scope = reportScope();
  const axles = await api(`/api/tasks/${tid}/axles`);
  if (!scopeAlive(scope) || scope.taskId !== tid) return;
  currentAxles = axles;
  renderAxles(axles, tid);
}

/* ---------------- 导出 ---------------- */

function renderExportResults(files, taskId) {
  const tid = taskId || currentTaskId;
  const box = $("export-results");
  if (!files || !files.length) {
    box.innerHTML = `<div class="muted">暂无导出结果。</div>`;
    return;
  }
  box.innerHTML = files.map((f) => {
    const timeText = `[${formatTsPrecise(f.start)} - ${formatTsPrecise(f.end)}]`;
    if (f.status !== "ok") {
      return `<div class="export-item">${timeText} ${escapeHtml(f.title || f.filename || "")} — 失败：${escapeHtml(f.error || "未知错误")}</div>`;
    }
    const href = `/api/tasks/${tid}/exports/${encodeURIComponent(f.filename)}`;
    return `<div class="export-item">
      ${timeText} ${escapeHtml(f.title || "")}
      <a class="btn" href="${href}" target="_blank">下载</a>
      <a class="btn ghost" href="/static/preview.html?task=${tid}&t=${f.start}" target="_blank">预览</a>
    </div>`;
  }).join("");
}

async function loadExportResults() {
  // R12：请求发起时锁定任务，返回时再校验，避免 A 的响应写进 B
  const scope = reportScope();
  if (!scope.taskId) return;
  try {
    const files = await api(`/api/tasks/${scope.taskId}/exports`);
    if (!scopeAlive(scope)) return;
    renderExportResults(files || [], scope.taskId);
  } catch (err) {
    console.error("加载导出结果失败", err);
  }
}

async function exportAxleIds(axleIds, btn) {
  const scope = reportScope();
  if (!scope.taskId) return;
  const oldText = btn ? btn.textContent : "";
  if (btn) {
    btn.disabled = true;
    btn.textContent = "导出中…";
  }
  try {
    const payload = axleIds ? { axle_ids: axleIds } : {};
    // R14：每次导出都显式发送 true/false，不再“不传就继承全局”
    if ($("export-accurate")) payload.accurate = $("export-accurate").checked;
    const result = await api(`/api/tasks/${scope.taskId}/export`, {
      method: "POST",
      body: JSON.stringify(payload),
      timeoutMs: 600000, // 导出（尤其精切重编码）可能远超 45s 默认超时
    });
    if (!scopeAlive(scope)) return;
    renderExportResults(result.files || [], scope.taskId);
    const files = result.files || [];
    const okCount = files.filter((f) => f.status === "ok").length;
    const modeText = result.accurate ? "精切（重编码）" : "快切（无损复制）";
    const fallbackText = files.some((f) => f.fallback) ? "；部分切片快切失败已回退重编码" : "";
    $("report-status").textContent =
      `导出完成（${modeText}）：成功 ${okCount} / 共 ${files.length} 个${fallbackText}，目录：${result.export_dir || ""}`;
  } catch (err) {
    if (scopeAlive(scope)) alert("导出失败：" + err.message);
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = oldText;
    }
  }
}

function startPolling(taskId, token) {
  if (timer) clearInterval(timer);
  const myToken = token === undefined ? reportToken : token;
  timer = setInterval(async () => {
    try {
      const task = await api(`/api/tasks/${taskId}`);
      // 报告已切换到其他任务：静默退出，不碰新任务的 timer / 状态
      if (myToken !== reportToken || currentTaskId !== taskId) return;
      $("report-status").textContent = `状态：${task.status}（${task.progress || 0}%） · ${task.message || ""}`;
      if (task.status === "done" || task.status === "failed" || task.status === "partial") {
        clearInterval(timer);
        timer = null;
        await refreshReportData(taskId);
      }
    } catch (e) {
      if (myToken === reportToken) {
        clearInterval(timer);
        timer = null;
      }
    }
  }, 3000);
}

/* ---------------- 重新打轴 ---------------- */

let reaxleTaskId = null;

async function openReaxle(taskId) {
  reaxleTaskId = taskId || currentTaskId;
  if (!reaxleTaskId) return;
  // 预填当前生效的打轴参数（设置页保存的新配置自动生效）
  try {
    const cfg = await api("/api/config");
    $("reaxle-min").value = cfg.target_min_seconds ?? 30;
    $("reaxle-max").value = cfg.target_max_seconds ?? 3600;
  } catch (e) {
    $("reaxle-min").value = 30;
    $("reaxle-max").value = 3600;
  }
  $("reaxle-fine").checked = false;
  $("reaxle-modal").classList.remove("hidden");
}

/* ---------------- 字幕页 ---------------- */

let subtitleContentRaw = "";
let subtitleEntries = []; // [{start, end, text}]

function parseSrt(content) {
  const entries = [];
  const lines = content.split(String.fromCharCode(10));
  for (let i = 0; i < lines.length - 2; i++) {
    const m = (lines[i + 1] || "").match(
      /(\d{2}):(\d{2}):(\d{2}),(\d{3})\s*-->\s*(\d{2}):(\d{2}):(\d{2}),(\d{3})/
    );
    if (m) {
      const toSec = (h, mi, s, ms) => Number(h) * 3600 + Number(mi) * 60 + Number(s) + Number(ms) / 1000;
      entries.push({
        start: toSec(m[1], m[2], m[3], m[4]),
        end: toSec(m[5], m[6], m[7], m[8]),
        text: (lines[i + 2] || "").trim(),
      });
      i += 2;
    }
  }
  return entries;
}

function escapeRegExp(s) {
  return s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

function resetSubtitleState() {
  // 打开新任务时清空字幕页状态，避免展示上一个任务的陈旧字幕
  subtitleContentRaw = "";
  subtitleEntries = [];
  const box = $("subtitle-content");
  if (box) box.textContent = "";
  const results = $("subtitle-results");
  if (results) {
    results.classList.add("hidden");
    results.innerHTML = "";
  }
  const search = $("subtitle-search");
  if (search) search.value = "";
  const pathEl = $("subtitle-path");
  if (pathEl) pathEl.textContent = "";
  const countEl = $("subtitle-count");
  if (countEl) countEl.textContent = "";
  const copyBtn = $("btn-copy-srt-path");
  if (copyBtn) copyBtn.disabled = true;
  // 回到「切片轴」标签页
  switchTab("axles");
}

async function loadSubtitle() {
  const scope = reportScope();
  if (!scope.taskId) return;
  const box = $("subtitle-content");
  try {
    const data = await api(`/api/tasks/${scope.taskId}/subtitle`);
    if (!scopeAlive(scope)) return; // R12：切走之后丢弃迟到响应
    $("subtitle-path").textContent = data.path;
    subtitleContentRaw = data.content || "";
    subtitleEntries = parseSrt(subtitleContentRaw);
    box.textContent = subtitleContentRaw || "（空）";
    $("subtitle-search").value = "";
    $("subtitle-results").classList.add("hidden");
    $("subtitle-results").innerHTML = "";
    const countEl = $("subtitle-count");
    if (countEl) countEl.textContent = subtitleEntries.length ? `共 ${subtitleEntries.length} 句` : "";
    $("btn-copy-srt-path").disabled = false;
  } catch (err) {
    if (!scopeAlive(scope)) return;
    box.textContent = "字幕文件尚未生成（ASR 转写完成后自动生成），错误：" + err.message;
    $("btn-copy-srt-path").disabled = true;
  }
}

function renderSubtitleHighlight(keyword) {
  const box = $("subtitle-content");
  if (!keyword) {
    box.textContent = subtitleContentRaw;
    return;
  }
  const esc = escapeHtml(subtitleContentRaw);
  const re = new RegExp(escapeRegExp(escapeHtml(keyword)), "gi");
  box.innerHTML = esc.replace(re, (m) => `<mark>${m}</mark>`);
}

function searchSubtitle() {
  const q = $("subtitle-search").value.trim();
  const resultsBox = $("subtitle-results");
  if (!q) {
    resultsBox.classList.add("hidden");
    resultsBox.innerHTML = "";
    renderSubtitleHighlight("");
    return;
  }
  const matches = subtitleEntries.filter((e) => e.text.includes(q));
  if (!matches.length) {
    resultsBox.classList.remove("hidden");
    resultsBox.innerHTML = `<div class="muted">无匹配内容</div>`;
    renderSubtitleHighlight(q);
    return;
  }
  resultsBox.classList.remove("hidden");
  resultsBox.innerHTML = matches.slice(0, 50).map((m) =>
    `<div class="subtitle-result">
      ${timeLink(currentTaskId, m.start, formatTs(m.start))}
      ${escapeHtml(m.text)}
    </div>`
  ).join("") + (matches.length > 50 ? `<div class="muted">…共 ${matches.length} 条匹配，仅显示前 50 条</div>` : "");
  renderSubtitleHighlight(q);
}

function switchTab(name) {
  document.querySelectorAll(".win-tab").forEach((b) => {
    const active = b.dataset.tab === name;
    b.classList.toggle("active", active);
    b.setAttribute("aria-current", active ? "true" : "false");
  });
  for (const tab of ["axles", "subtitle", "exports"]) {
    $("tab-" + tab)?.classList.toggle("hidden", name !== tab);
  }
  if (name === "subtitle") loadSubtitle();
}

async function confirmReaxle() {
  const scope = reportScope();
  const tid = reaxleTaskId || scope.taskId;
  if (!tid) return;
  const payload = {
    target_min_seconds: Number($("reaxle-min").value) || 30,
    target_max_seconds: Number($("reaxle-max").value) || 900,
    fine_mode: $("reaxle-fine").checked,
  };
  if (payload.target_min_seconds >= payload.target_max_seconds) {
    alert("目标最短必须小于目标最长");
    return;
  }
  const btn = $("btn-confirm-reaxle");
  if (btn.disabled) return; // R03：前端也防重复提交
  btn.disabled = true;
  const oldText = btn.textContent;
  btn.textContent = "提交中…";
  try {
    await api(`/api/tasks/${tid}/reaxle`, {
      method: "POST",
      body: JSON.stringify(payload),
    });
    $("reaxle-modal").classList.add("hidden");
    if (tid === currentTaskId) {
      $("report-status").textContent = "重新打轴进行中…（复用 ASR 结果，不重复计费）";
      startPolling(tid);
    } else {
      await loadTasks();
      alert("已开始重新打轴，任务列表可查看进度");
    }
  } catch (err) {
    const msg = String(err.message || "");
    alert(msg.includes("409") || msg.includes("已有") ? "已有重新打轴在进行中，请稍后再试" : "重新打轴失败：" + msg);
  } finally {
    btn.disabled = false;
    btn.textContent = oldText;
  }
}
