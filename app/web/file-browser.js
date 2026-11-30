"use strict";

/* ---------------- 批量多选（chips） ---------------- */

let selectedVideos = []; // [{path, name}]

function renderChips() {
  const box = $("video-chips");
  if (!selectedVideos.length) {
    box.classList.add("hidden");
    box.innerHTML = "";
    return;
  }
  box.classList.remove("hidden");
  box.innerHTML = selectedVideos.map((v, i) =>
    `<span class="chip" title="${escapeAttr(v.path)}">${escapeHtml(v.name)}<button class="chip-del" data-i="${i}" title="移除">×</button></span>`
  ).join("");
  document.querySelectorAll(".chip-del").forEach((b) => {
    b.addEventListener("click", () => {
      selectedVideos.splice(Number(b.dataset.i), 1);
      renderChips();
    });
  });
}

function addVideoChips(paths) {
  for (const p of paths) {
    if (!selectedVideos.some((v) => v.path === p)) {
      selectedVideos.push({ path: p, name: p.split(/[\\/]/).pop() });
    }
  }
  renderChips();
  syncDanmakuForVideos();
}

// R13：弹幕值要记录来源。手动填写的值不会被自动关联覆盖；
// 自动值随视频变化更新或清空；批量多选时不把单个视频的自动值提升为整批共享值。
function setDanmakuValue(value, source) {
  const input = $("danmaku_path");
  input.value = value || "";
  danmakuSource = value ? source : null;
  autoDanmakuValue = source === "auto" ? (value || "") : autoDanmakuValue;
  if (!value) autoDanmakuValue = "";
}

function syncDanmakuForVideos() {
  const hint = $("danmaku-hint");
  if (selectedVideos.length === 1) {
    checkSiblingDanmaku(selectedVideos[0].path);
  } else if (selectedVideos.length > 1) {
    // 多选：自动关联只对单个视频有意义，清掉自动填的值，避免整批共用同一条弹幕
    if (danmakuSource === "auto") setDanmakuValue("", null);
    hint.classList.add("hidden");
  }
}

async function checkSiblingDanmaku(videoPath) {
  const hint = $("danmaku-hint");
  try {
    const r = await api(`/api/files/sibling-danmaku?video_path=${encodeURIComponent(videoPath)}`);
    if (danmakuSource === "manual") {
      // 手动选择的弹幕优先，自动关联只提示、不覆盖
      if (r.path) {
        hint.textContent = `ℹ️ 同目录发现弹幕 ${r.path}，但已保留你手动填写的路径`;
        hint.classList.remove("hidden");
      }
      return;
    }
    if (r.path) {
      setDanmakuValue(r.path, "auto");
      hint.textContent = `✅ 已自动关联同名弹幕文件：${r.path}`;
      hint.classList.remove("hidden");
    } else {
      if (danmakuSource === "auto") setDanmakuValue("", null);
      if ($("danmaku_path").value.trim()) {
        hint.textContent = "未发现同名弹幕文件（可手动填写弹幕路径）";
        hint.classList.remove("hidden");
      } else {
        hint.classList.add("hidden");
      }
    }
  } catch (e) {
    hint.classList.add("hidden");
  }
}

/* ---------------- 文件浏览器 ---------------- */

let fbPath = "";
let fbParent = "";
let fbTarget = null;
let fbFilter = "all";
let fbSelected = new Map(); // path -> name

function openFileBrowser(targetId, filter) {
  fbTarget = targetId;
  fbFilter = filter || "all";
  fbSelected.clear();
  updateFbFooter();
  const titles = { video: "选择视频文件（可勾选多个）", xml: "选择弹幕 XML 文件", all: "选择文件" };
  $("file-modal-title").textContent = titles[fbFilter] || "选择文件";
  $("file-modal").classList.remove("hidden");
  const cur = ($(targetId).value || "").trim();
  loadFileList(cur ? dirOf(cur) : "");
}

// R18：保留盘符根目录（D:\video.mp4 -> D:\）、UNC 共享与 POSIX 根
function dirOf(path) {
  const raw = String(path || "").trim();
  if (!raw) return "";
  // 去掉末尾分隔符；"D:" 单独出现时补成 "D:\"
  const p = raw.replace(/[\\/]+$/, "");
  if (/^[a-zA-Z]:$/.test(p)) return p + "\\";
  if (/^[\\/]{2}[^\\/]+[\\/][^\\/]+$/.test(p)) return p + "\\"; // \\server\share
  const i = Math.max(p.lastIndexOf("\\"), p.lastIndexOf("/"));
  if (i < 0) return "";
  if (i === 0) return "/";
  const head = p.slice(0, i);
  if (/^[a-zA-Z]:$/.test(head)) return head + "\\"; // D:\video.mp4 -> D:\
  return head;
}

async function loadFileList(path) {
  const url = path
    ? `/api/files/ls?path=${encodeURIComponent(path)}&filter=${fbFilter}`
    : "/api/files/drives";
  try {
    const data = await api(url);
    fbPath = data.path || "";
    fbParent = data.parent || "";
    renderFileList(data);
  } catch (err) {
    if (path) {
      loadFileList("");
    } else {
      $("fb-list").innerHTML = `<div class="muted">加载失败：${escapeHtml(err.message)}</div>`;
    }
  }
}

function updateFbFooter() {
  const n = fbSelected.size;
  $("fb-selected-count").textContent = n
    ? `已选中 ${n} 个文件（颜色高亮，点击可取消）`
    : "点击文件 = 选中（视频可多选，再次点击取消）；点击文件夹进入";
  const btn = $("btn-fb-confirm");
  btn.classList.toggle("hidden", n === 0);
  btn.textContent = n ? `确认选择（${n} 个）` : "确认选择";
}

/* ---------------- 收藏路径 ---------------- */

function getFavorites() {
  try { return JSON.parse(localStorage.getItem("lca-favorite-dirs") || "[]"); } catch (e) { return []; }
}

function saveFavorites(list) {
  localStorage.setItem("lca-favorite-dirs", JSON.stringify(list));
}

function renderFavorites() {
  const favs = getFavorites();
  $("fb-favorites").classList.toggle("hidden", favs.length === 0);
  $("fb-fav-list").innerHTML = favs.map((d, i) =>
    `<div class="fb-fav-item"><span class="fb-fav-path" data-path="${escapeAttr(d)}" title="点击进入">⭐ ${escapeHtml(d)}</span><button class="fb-fav-del" data-i="${i}" title="移除收藏">×</button></div>`
  ).join("");
  document.querySelectorAll(".fb-fav-path").forEach((el) => {
    el.addEventListener("click", () => loadFileList(el.dataset.path));
  });
  document.querySelectorAll(".fb-fav-del").forEach((el) => {
    el.addEventListener("click", (e) => {
      e.stopPropagation();
      const favs = getFavorites();
      favs.splice(Number(el.dataset.i), 1);
      saveFavorites(favs);
      renderFavorites();
      renderFavButton();
    });
  });
}

function renderFavButton() {
  const favs = getFavorites();
  const btn = $("btn-fb-fav");
  const on = favs.includes(fbPath);
  btn.textContent = on ? "★ 已收藏当前路径" : "☆ 收藏当前路径";
  btn.classList.toggle("fav-on", on);
}

function toggleFavorite() {
  if (!fbPath) return;
  let favs = getFavorites();
  if (favs.includes(fbPath)) {
    favs = favs.filter((d) => d !== fbPath);
  } else {
    favs.push(fbPath);
  }
  saveFavorites(favs);
  renderFavorites();
  renderFavButton();
}

/* ---------------- 视频时长渐进填充 ---------------- */

function formatDuration(sec) {
  const h = Math.floor(sec / 3600);
  const m = Math.floor((sec % 3600) / 60);
  const s = Math.round(sec % 60);
  if (h > 0) return `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
  return `${m}:${String(s).padStart(2, "0")}`;
}

function fillDurations() {
  const queue = [];
  document.querySelectorAll("#fb-list .fb-file").forEach((el) => {
    const durEl = el.querySelector(".fb-duration");
    if (durEl && !durEl.dataset.loaded) {
      queue.push({ el: durEl, path: el.dataset.path });
    }
  });
  if (!queue.length) return;
  let cursor = 0;
  const CONCURRENCY = 2;
  async function worker() {
    while (cursor < queue.length) {
      const item = queue[cursor++];
      try {
        const r = await api(`/api/files/media-info?path=${encodeURIComponent(item.path)}`);
        if (r.duration > 0) {
          item.el.textContent = `⏱ ${formatDuration(r.duration)}`;
          item.el.dataset.loaded = "1";
        }
      } catch (e) { /* 忽略个别探测失败 */ }
    }
  }
  for (let i = 0; i < Math.min(CONCURRENCY, queue.length); i++) worker();
}

function renderFileList(data) {
  $("fb-path").textContent = fbPath || "我的电脑";
  $("btn-fb-up").disabled = !fbPath;
  renderFavorites();
  renderFavButton();
  const parts = [];
  (data.dirs || []).forEach((d) => {
    parts.push(`<div class="fb-item fb-dir" data-path="${escapeAttr(d.path)}"><span class="fb-icon">📁</span><span class="fb-name">${escapeHtml(d.name)}</span></div>`);
  });
  (data.files || []).forEach((f) => {
    const selected = fbSelected.has(f.path) ? " selected" : "";
    const isVideo = /\.(mp4|flv|mkv|mov|avi|ts|m4v|wmv|webm|m2ts)$/i.test(f.name);
    parts.push(`<div class="fb-item fb-file${selected}" data-path="${escapeAttr(f.path)}"><span class="fb-icon">${isVideo ? "🎬" : "📄"}</span><span class="fb-name">${escapeHtml(f.name)}</span>${isVideo ? `<span class="fb-duration" data-loaded=""></span>` : ""}<span class="fb-size">${formatSize(f.size)}</span></div>`);
  });
  if (!parts.length) {
    $("fb-list").innerHTML = `<div class="muted">（空目录，或没有匹配类型的文件）</div>`;
    return;
  }
  $("fb-list").innerHTML = parts.join("");
  document.querySelectorAll(".fb-item").forEach((el) => {
    el.addEventListener("click", () => {
      const p = el.dataset.path;
      if (el.classList.contains("fb-dir")) {
        loadFileList(p);
        return;
      }
      // 点击切换选中：视频模式可多选，其余模式单选
      const nameEl = el.querySelector(".fb-name");
      if (fbSelected.has(p)) {
        fbSelected.delete(p);
        el.classList.remove("selected");
      } else {
        if (fbFilter !== "video") fbSelected.clear();
        fbSelected.set(p, nameEl ? nameEl.textContent : p);
        el.classList.add("selected");
      }
      updateFbFooter();
    });
  });
  setTimeout(fillDurations, 60);
}

function formatSize(bytes) {
  if (!bytes && bytes !== 0) return "";
  if (bytes < 1024) return bytes + " B";
  if (bytes < 1048576) return (bytes / 1024).toFixed(1) + " KB";
  if (bytes < 1073741824) return (bytes / 1048576).toFixed(1) + " MB";
  return (bytes / 1073741824).toFixed(2) + " GB";
}

function fileListUp() {
  if (!fbPath) return;
  loadFileList(fbParent || "");
}
