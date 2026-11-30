"use strict";

let currentTaskId = null;
let currentAxles = [];
let timer = null;
let reportToken = 0; // 报告打开令牌：守卫快速切换任务时的异步竞态
let danmakuSource = null; // 弹幕来源：'auto' 自动关联 / 'manual' 手动填写（R13）
let autoDanmakuValue = ""; // 自动关联填入的值，切换视频时按来源清理
let exportAccurateDefault = null; // 配置里的精切默认值（R14）

const $ = (id) => document.getElementById(id);

function formatTs(seconds) {
  seconds = Math.max(0, Math.floor(Number(seconds) || 0));
  const h = String(Math.floor(seconds / 3600)).padStart(2, "0");
  const m = String(Math.floor((seconds % 3600) / 60)).padStart(2, "0");
  const s = String(seconds % 60).padStart(2, "0");
  return `${h}:${m}:${s}`;
}

// R15：导出列表要显示小数秒，不能用整数化的 formatTs
function formatTsPrecise(seconds) {
  const value = Math.max(0, Math.round((Number(seconds) || 0) * 100));
  const fraction = value % 100;
  return formatTs(value / 100) + (fraction ? "." + String(fraction).padStart(2, "0") : "");
}

/* ---------------- 请求归属（R12） ---------------- */

// 报告级请求必须带上“发起时的任务与令牌”，响应回来时双重校验，
// 避免快速切 A→B 时 A 的迟到响应写进 B 的界面。
function reportScope() {
  return { taskId: currentTaskId, token: reportToken };
}

function scopeAlive(scope) {
  return !!scope && scope.token === reportToken && scope.taskId === currentTaskId;
}

async function api(path, options = {}) {
  const controller = new AbortController();
  const { timeoutMs, ...fetchOptions } = options; // timeoutMs 为内部参数，不透传给 fetch
  const timer = setTimeout(() => controller.abort(), timeoutMs || 45000); // 默认 45s 超时
  try {
    const resp = await fetch(path, {
      headers: { "Content-Type": "application/json" },
      signal: controller.signal,
      ...fetchOptions,
    });
    if (!resp.ok) {
      let detail = `HTTP ${resp.status}`;
      try {
        const j = await resp.json();
        detail = j.detail || detail;
      } catch (e) { /* ignore */ }
      throw new Error(detail);
    }
    return resp.json();
  } catch (e) {
    if (e.name === "AbortError") {
      throw new Error("服务响应超时（可能正在本地转写，稍候重试）");
    }
    throw e;
  } finally {
    clearTimeout(timer);
  }
}

function escapeHtml(text) {
  const div = document.createElement("div");
  div.textContent = text == null ? "" : String(text);
  return div.innerHTML;
}

function escapeAttr(text) {
  return escapeHtml(text).replace(/"/g, "&quot;");
}

/* ---------------- 任务列表 ---------------- */

function taskStatusBadge(task) {
  const cls = task.status || "pending";
  const text = {
    pending: "等待中", running: "运行中", done: "完成",
    partial: "部分完成", failed: "失败",
  }[cls] || cls;
  const title = cls === "partial" ? ' title="部分失败：结果可用但不完整，详见覆盖率"' : "";
  return `<span class="status ${cls}"${title}>${text}</span>`;
}

function renderTasks(tasks) {
  const html = tasks.length
    ? tasks.map((t) => {
        const progress = t.progress || 0;
        const active = t.id === currentTaskId ? " active" : "";
        const fileName = (t.video_path || "").split(/[\\/]/).pop() || t.video_path || "";
        const pct = (t.status === "running" || t.status === "pending") ? `<span class="task-pct">${progress}%</span>` : "";
        return `
      <div class="task-item${active}" data-id="${t.id}" title="${escapeAttr(t.video_path || "")}（单击查看打轴结果）">
        <button type="button" class="task-open" data-id="${t.id}">
          <span class="name">${escapeHtml(fileName)}</span>
          ${t.message ? '<span class="meta">' + escapeHtml(t.message) + '</span>' : ""}
        </button>
        <div class="row">
          <div class="progress"><div style="width:${progress}%"></div></div>
          ${taskStatusBadge(t)}
          ${pct}
        </div>
        <div class="row">
          <button data-id="${t.id}" class="btn-delete ghost">删除</button>
          <button data-id="${t.id}" class="btn-reaxle-task ghost" title="重新调整切片区间与详细解释（复用转写，不重复计费）">重新打轴</button>
          ${(t.status === "failed" || t.status === "partial")
            ? `<button data-id="${t.id}" class="btn-recover ghost" title="只重算失效/失败的部分（复用已完成的转写与成功块）">恢复</button>`
            : ""}
        </div>
      </div>`;
      }).join("")
    : '<div class="task-empty">暂无分析记录。</div>';

  ["task-list", "win-task-list"].forEach((id) => {
    $(id).innerHTML = html;
  });
  // 列表标题带计数：任务列表 · N
  const countText = tasks.length ? `任务列表 · ${tasks.length}` : "任务列表";
  document.querySelectorAll(".home-tasks-title, .win-tasks-title").forEach((el) => {
    el.textContent = countText;
  });
  document.querySelectorAll(".task-open").forEach((el) => {
    el.addEventListener("click", () => openReport(el.dataset.id).catch((error) => toast(error.message)));
  });
  document.querySelectorAll(".btn-reaxle-task").forEach((btn) => {
    btn.addEventListener("click", () => openReaxle(btn.dataset.id));
  });
  document.querySelectorAll(".btn-recover").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const id = btn.dataset.id;
      btn.disabled = true;
      try {
        await api(`/api/tasks/${id}/recover`, { method: "POST" });
        await loadTasks();
        if (currentTaskId === id) startPolling(id);
      } catch (err) {
        alert("恢复失败：" + err.message);
      } finally {
        btn.disabled = false;
      }
    });
  });
  document.querySelectorAll(".btn-delete").forEach((btn) => {
    btn.addEventListener("click", async () => {
      if (!confirm("确定删除该任务及其所有分析产物？")) return;
      try {
        await api(`/api/tasks/${btn.dataset.id}`, { method: "DELETE" });
        await loadTasks();
        if (currentTaskId === btn.dataset.id) closeReport();
      } catch (err) {
        if (String(err.message).includes("正在运行") && confirm("任务正在运行，是否强制删除？")) {
          try {
            await api(`/api/tasks/${btn.dataset.id}?force=true`, { method: "DELETE" });
            await loadTasks();
            if (currentTaskId === btn.dataset.id) closeReport();
          } catch (err2) {
            alert("强制删除失败：" + err2.message);
          }
          return;
        }
        alert("删除失败：" + err.message);
      }
    });
  });
}

/* ---------------- 深浅主题 ---------------- */

function currentTheme() {
  return document.documentElement.dataset.theme === "dark" ? "dark" : "light";
}

function applyTheme(theme) {
  document.documentElement.dataset.theme = theme;
  try { localStorage.setItem("lca-theme", theme); } catch (e) { /* ignore */ }
  updateThemeIcon();
}

function updateThemeIcon() {
  const btn = $("btn-theme");
  if (!btn) return;
  const light = currentTheme() === "light";
  btn.textContent = light ? "深色" : "浅色";
  btn.title = light ? "切换到深色主题" : "切换到浅色主题";
}

function initTheme() {
  $("btn-theme").addEventListener("click", () => {
    applyTheme(currentTheme() === "dark" ? "light" : "dark");
  });
  updateThemeIcon();
}

/* ---------------- 初始化 ---------------- */

async function init() {
  initTheme();
  $("btn-settings").addEventListener("click", openConfig);
  $("btn-back-home").addEventListener("click", closeReport);
  document.querySelectorAll(".btn-browse").forEach((btn) => {
    btn.addEventListener("click", () => openFileBrowser(btn.dataset.target, btn.dataset.filter));
  });
  document.querySelectorAll(".btn-test").forEach((btn) => {
    btn.addEventListener("click", () => testConnection(btn.dataset.kind));
  });
  initModelSelects();
  $("btn-fb-up").addEventListener("click", fileListUp);
  $("btn-fb-fav").addEventListener("click", toggleFavorite);
  $("btn-fb-cancel").addEventListener("click", () => $("file-modal").classList.add("hidden"));
  $("file-modal").addEventListener("click", (e) => {
    if (e.target === $("file-modal")) $("file-modal").classList.add("hidden");
  });
  $("btn-cancel-config").addEventListener("click", () => $("config-modal").classList.add("hidden"));
  $("btn-save-config").addEventListener("click", saveConfig);
  $("config-modal").addEventListener("click", (e) => {
    if (e.target === $("config-modal")) $("config-modal").classList.add("hidden");
  });

  $("btn-start").addEventListener("click", async () => {
    const danmaku = $("danmaku_path").value.trim() || null;
    const offset = Number($("offset_seconds").value) || 0;
    const btn = $("btn-start");
    const oldText = btn.textContent;
    btn.disabled = true;
    btn.textContent = "创建中…";
    try {
      // 视频来源：手动输入 + 已选 chips 合并（去重），单选走单任务接口以便自动关联弹幕提示
      const manual = $("video_path").value.trim();
      const paths = selectedVideos.map((v) => v.path);
      if (manual && !paths.includes(manual)) paths.unshift(manual);
      if (!paths.length) {
        alert("请先填写视频路径，或通过 📂 浏览选择");
        return;
      }
      if (paths.length === 1) {
        const task = await api("/api/tasks", {
          method: "POST",
          body: JSON.stringify({
            video_path: paths[0],
            danmaku_path: danmaku,
            offset_seconds: offset,
          }),
        });
        selectedVideos = [];
        renderChips();
        $("video_path").value = "";
        $("danmaku_path").value = "";
        $("offset_seconds").value = "0";
        await loadTasks();
        await openReport(task.id);
        if (task._auto_danmaku) {
          alert(`已在视频同目录发现同名弹幕文件，已自动关联：\n${task.danmaku_path}`);
        }
        return;
      }
      // 批量：一次创建 N 个任务并行分析
      const tasks = await api("/api/tasks/batch", {
        method: "POST",
        body: JSON.stringify({
          video_paths: paths,
          danmaku_path: danmaku,
          offset_seconds: offset,
        }),
      });
      selectedVideos = [];
      renderChips();
      $("video_path").value = "";
      $("danmaku_path").value = "";
      $("offset_seconds").value = "0";
      await loadTasks();
      await openReport(tasks[0].id);
      const danmakuNote = danmaku ? "\n（注意：批量任务统一关联了同一个弹幕文件）" : "";
      alert(`已创建 ${tasks.length} 个任务，正在并行分析（任务列表可查看进度）${danmakuNote}`);
    } catch (err) {
      alert("创建失败：" + err.message);
    } finally {
      btn.disabled = false;
      btn.textContent = oldText;
    }
  });

  initReviewWorkspace();
  $("btn-refresh").addEventListener("click", () => refreshReportData().catch((e) => alert(e.message)));
  $("btn-export-all").addEventListener("click", async () => {
    if (!confirm("确定批量导出当前全部切片轴？")) return;
    await exportAxleIds(null, $("btn-export-all"));
  });
  $("btn-cancel-review").addEventListener("click", () => $("edit-modal").classList.add("hidden"));
  $("btn-confirm-reaxle").addEventListener("click", confirmReaxle);
  $("btn-cancel-reaxle").addEventListener("click", () => $("reaxle-modal").classList.add("hidden"));
  $("reaxle-modal").addEventListener("click", (e) => {
    if (e.target === $("reaxle-modal")) $("reaxle-modal").classList.add("hidden");
  });
  $("btn-score-help").addEventListener("click", () => {
    $("score-help").classList.toggle("hidden");
  });
  $("btn-copy-all").addEventListener("click", () => {
    if (!currentAxles.length) {
      alert("当前没有轴可复制");
      return;
    }
    copyToClipboard(buildAxlesTsv(true), `全部 ${currentAxles.length} 个轴清单（制表符分隔）`);
  });
  $("subtitle-search").addEventListener("input", searchSubtitle);
  document.querySelectorAll(".win-tab").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });
  $("btn-fb-confirm").addEventListener("click", () => {
    const paths = [...fbSelected.keys()];
    fbSelected.clear();
    updateFbFooter();
    $("file-modal").classList.add("hidden");
    if (fbTarget === "video_path") {
      addVideoChips(paths);
    } else {
      $(fbTarget).value = paths[0] || "";
      if (fbTarget === "danmaku_path") {
        danmakuSource = paths[0] ? "manual" : null;
        autoDanmakuValue = "";
      }
    }
  });
  $("btn-save-review").addEventListener("click", async () => {
    const id = $("edit-id").value;
    const start = Number($("edit-start").value);
    const end = Number($("edit-end").value);
    if (!(start >= 0) || end <= 0 || start >= end) {
      alert("时间无效：开始时间必须小于结束时间，且结束时间大于 0");
      return;
    }
    const payload = { start, end, title: $("edit-title").value };
    const btn = $("btn-save-review");
    btn.disabled = true;
    try {
      await api(`/api/tasks/${currentTaskId}/axles/${id}/review`, {
        method: "PUT",
        body: JSON.stringify(payload),
      });
      $("edit-modal").classList.add("hidden");
      await refreshReportData();
    } catch (err) {
      alert("保存失败：" + err.message);
    } finally {
      btn.disabled = false;
    }
  });

  initExportDefault();

  // R13：手动填写弹幕路径后，自动关联不得再覆盖
  $("danmaku_path").addEventListener("input", () => {
    const value = $("danmaku_path").value.trim();
    danmakuSource = value ? "manual" : null;
    if (!value) autoDanmakuValue = "";
  });
  if ($("btn-run-diagnostics")) {
    $("btn-run-diagnostics").addEventListener("click", runDiagnostics);
  }

  await loadTasks();
  setInterval(() => {
    if (!document.hidden) loadTasks(); // 页面切后台时暂停轮询
  }, 5000);

  // 多行路径粘贴：一次性粘贴多个视频路径自动解析成多选 chips
  $("video_path").addEventListener("paste", (e) => {
    const text = (e.clipboardData || window.clipboardData).getData("text") || "";
    const lines = text.split(/\r?\n/).map((s) => s.trim().replace(/^["']+|["']+$/g, "")).filter(Boolean);
    if (lines.length > 1) {
      e.preventDefault();
      addVideoChips(lines);
      $("video_path").value = "";
      toast(`已解析 ${lines.length} 个路径，加入待处理列表`);
    }
  });

  // 字幕路径复制
  $("btn-copy-srt-path").addEventListener("click", async () => {
    const p = ($("subtitle-path").textContent || "").trim();
    if (!p) { toast("暂无字幕路径"); return; }
    try {
      await navigator.clipboard.writeText(p);
      toast("✅ 已复制字幕文件路径");
    } catch (err) {
      toast("复制失败：" + err.message);
    }
  });

  // 报告窗口：滚动后显示「回到顶部」
  const winMain = $("win-main");
  const scrollTopBtn = $("btn-scroll-top");
  winMain.addEventListener("scroll", () => {
    scrollTopBtn.classList.toggle("hidden", winMain.scrollTop < 300);
  });
  scrollTopBtn.addEventListener("click", () => {
    winMain.scrollTo({ top: 0, behavior: "smooth" });
  });
}

async function loadTasks() {
  try {
    const tasks = await api("/api/tasks");
    renderTasks(tasks);
  } catch (err) {
    console.error(err);
  }
}

document.addEventListener("DOMContentLoaded", init);
