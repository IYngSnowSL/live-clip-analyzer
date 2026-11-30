"use strict";

/* ---------------- 设置 / 配置页 ---------------- */

async function loadConfig() {
  const cfg = await api("/api/config");
  $("cfg-base-url").value = cfg.base_url || "";
  $("cfg-api-key").value = cfg.api_key || "";
  $("cfg-vision-model").value = cfg.vision_model || "";
  $("cfg-llm-model").value = cfg.llm_model || "";
  $("cfg-asr-model").value = cfg.asr_model || "";
  $("cfg-llm-base-url").value = cfg.llm_base_url || "";
  $("cfg-llm-api-key").value = cfg.llm_api_key || "";
  $("cfg-vision-base-url").value = cfg.vision_base_url || "";
  $("cfg-vision-api-key").value = cfg.vision_api_key || "";
  $("cfg-asr-base-url").value = cfg.asr_base_url || "";
  $("cfg-asr-api-key").value = cfg.asr_api_key || "";
  $("cfg-asr-engine").value = cfg.asr_engine || "local";
  $("cfg-local-model-path").value = cfg.local_model_path || "";
  $("cfg-subtitle-max-chars").value = cfg.subtitle_max_chars ?? 30;
  $("cfg-target-min").value = cfg.target_min_seconds ?? 30;
  $("cfg-target-max").value = cfg.target_max_seconds ?? 900;
  $("cfg-export-accurate").checked = !!cfg.export_accurate;
  $("cfg-inference-mode").value = cfg.inference_mode || "strict_local";
  $("cfg-auth-mode").value = cfg.auth_mode || "inherit";
  $("cfg-text-concurrency").value = cfg.inference_text_concurrency ?? 1;
  $("cfg-hard-max").value = cfg.hard_max_seconds ?? 3600;
  $("cfg-prompt-budget").value = cfg.prompt_token_budget ?? 6000;
  const hint = $("cfg-key-hint");
  if (cfg.has_api_key) {
    hint.textContent = "✅ 已配置（显示为掩码，保留掩码则不变更）";
    hint.classList.remove("warn");
  } else if (cfg.inference_mode === "strict_local") {
    hint.textContent = "ℹ️ 未配置密钥：严格本地 + 回环地址时默认不发送 Authorization（本地服务通常不需要）";
    hint.classList.remove("warn");
  } else {
    hint.textContent = "⚠️ 尚未配置 API Key，请在下方填入真实密钥后保存";
    hint.classList.add("warn");
  }
  renderPolicyBox(cfg.policy);
  const errors = cfg.config_errors || [];
  const diag = $("diag-box");
  if (diag && errors.length) {
    diag.innerHTML = "<b style='color:#ff6b6b'>配置校验未通过（任务创建会被拒绝）：</b><br>" +
      errors.map((e) => escapeHtml(e.field + "：" + e.message)).join("<br>");
  }
}

// 推理边界可视化：明确每个端点“是否被允许、会不会带密钥”
function renderPolicyBox(policy) {
  const box = $("cfg-policy-box");
  if (!box) return;
  if (!policy) {
    box.textContent = "";
    return;
  }
  const head = "当前边界：" + policy.mode +
    (policy.strict_local ? "（严格本地，只允许本机回环地址）" : "（允许任意地址）");
  const lines = [head];
  (policy.targets || []).forEach((t) => {
    const ok = !!t.allowed;
    const auth = t.send_auth ? "发送 Authorization" : "不发送 Authorization";
    lines.push((ok ? "✅ " : "❌ ") + t.kind + ": " + t.base_url + " — " + (ok ? auth : t.detail));
  });
  box.innerHTML = lines.map((l) => {
    const cls = l.startsWith("✅") ? "ok" : (l.startsWith("❌") ? "bad" : "");
    return '<div class="' + cls + '">' + escapeHtml(l) + "</div>";
  }).join("");
}

async function runDiagnostics() {
  const box = $("diag-box");
  if (!box) return;
  box.textContent = "诊断中…";
  try {
    const r = await api("/api/status", { timeoutMs: 60000 });
    const lines = [];
    lines.push("推理边界：" + r.inference.mode + "（严格本地=" + r.inference.strict_local + "）");
    (r.inference.targets || []).forEach((t) => {
      lines.push("  " + t.kind + ": " + t.base_url +
        (t.allowed ? " 允许 | " + (t.send_auth ? "发送密钥" : "不发送密钥") : " 拒绝 — " + t.detail));
    });
    lines.push("ffmpeg：" + (r.tools.ffmpeg || "缺失"));
    lines.push("ffprobe：" + (r.tools.ffprobe || "缺失"));
    lines.push("whisper 程序：" + (r.tools.whisper_bin || r.tools.whisper_error || "缺失"));
    lines.push("whisper 权重：" + (r.tools.local_model_exists ? "存在" : "缺失") +
      "（" + (r.tools.local_model_path || "未配置") + "）");
    const g = r.gpu_device || {};
    lines.push("显卡：" + (g.available
      ? (g.name + "，空闲 " + g.memory_free_mb + "MB / 共 " + g.memory_total_mb + "MB，驱动 " + (g.driver || "?"))
      : (g.detail || "不可用")));
    const st = r.gpu_stage || {};
    lines.push("GPU 阶段锁：当前=" + (st.current_stage || "空闲") + "，排队=" + (st.waiters || 0));
    if (r.config_errors && r.config_errors.length) {
      lines.push("配置错误：" + r.config_errors.map((e) => e.field + " " + e.message).join("；"));
    }
    box.innerHTML = "<pre>" + escapeHtml(lines.join("\n")) + "</pre>";
  } catch (err) {
    box.textContent = "诊断失败：" + err.message;
  }
}

// R14：导出复选框的初始值来自当前配置，之后每次都显式发送
async function initExportDefault() {
  try {
    const cfg = await api("/api/config");
    exportAccurateDefault = !!cfg.export_accurate;
    if ($("export-accurate")) $("export-accurate").checked = exportAccurateDefault;
  } catch (e) { /* 忽略：保持默认未勾选 */ }
}

async function saveConfig() {
  const payload = {
    base_url: $("cfg-base-url").value.trim(),
    api_key: $("cfg-api-key").value.trim(),
    auth_mode: $("cfg-auth-mode").value,
    vision_model: $("cfg-vision-model").value.trim(),
    llm_model: $("cfg-llm-model").value.trim(),
    asr_model: $("cfg-asr-model").value.trim(),
    llm_base_url: $("cfg-llm-base-url").value.trim(),
    llm_api_key: $("cfg-llm-api-key").value.trim(),
    vision_base_url: $("cfg-vision-base-url").value.trim(),
    vision_api_key: $("cfg-vision-api-key").value.trim(),
    asr_base_url: $("cfg-asr-base-url").value.trim(),
    asr_api_key: $("cfg-asr-api-key").value.trim(),
    inference_mode: $("cfg-inference-mode").value,
    inference_text_concurrency: Number($("cfg-text-concurrency").value) || 1,
    asr_engine: $("cfg-asr-engine").value,
    local_model_path: $("cfg-local-model-path").value.trim(),
    subtitle_max_chars: Number($("cfg-subtitle-max-chars").value) || 30,
    target_min_seconds: Number($("cfg-target-min").value) || 30,
    target_max_seconds: Number($("cfg-target-max").value) || 900,
    hard_max_seconds: Number($("cfg-hard-max").value) || 3600,
    prompt_token_budget: Number($("cfg-prompt-budget").value) || 6000,
    export_accurate: $("cfg-export-accurate").checked,
  };
  if (!payload.base_url) {
    alert("接口地址 base_url 不能为空");
    return;
  }
  if (payload.target_min_seconds >= payload.target_max_seconds) {
    alert("目标最短时长必须小于目标最长时长");
    return;
  }
  if (payload.target_max_seconds > payload.hard_max_seconds) {
    alert("目标最长不能超过硬上限（硬上限是硬约束，不会被目标最长抬高）");
    return;
  }
  try {
    await api("/api/config", { method: "PUT", body: JSON.stringify(payload) });
    $("config-modal").classList.add("hidden");
    exportAccurateDefault = payload.export_accurate;
    alert("配置已保存，下一个新建任务生效");
  } catch (err) {
    alert("保存失败：" + err.message);
  }
}

/* ---------------- 模型下拉（按功能筛选） ---------------- */

const MODEL_PATTERNS = {
  asr: /asr|whisper|sensevoice|paraformer|funasr|speech2text|audio2text|transcri/i,
  vision: /vl|vision|visual|llava|internvl|minicpm-v|glm-4v|glm-4\.5v|deepseek-vl|vlm|ocr/i,
};
const MODEL_LABELS = { llm: "文本模型", vision: "视觉模型", asr: "ASR 模型" };

function classifyModel(name) {
  const n = name.toLowerCase();
  if (MODEL_PATTERNS.asr.test(n)) return "asr";
  if (MODEL_PATTERNS.vision.test(n)) return "vision";
  return "llm";
}

function fillModelLists(models) {
  const buckets = { llm: [], vision: [], asr: [] };
  (models || []).forEach((m) => buckets[classifyModel(m)].push(m));
  window.modelCatalog = buckets;
  ["llm", "vision", "asr"].forEach((kind) => renderModelSelect(kind));
}

function renderModelSelect(kind) {
  const items = (window.modelCatalog && window.modelCatalog[kind]) || [];
  const info = $(`ms-${kind}-info`);
  const list = $(`ms-${kind}-list`);
  if (!items.length) {
    info.textContent = "未筛选出该类模型（点「测试连接」获取列表）";
    info.classList.remove("ok");
    list.innerHTML = "";
    return;
  }
  info.textContent = `✅ 已筛选出 ${items.length} 个${MODEL_LABELS[kind]}（共 ${totalCatalogCount()} 个模型）`;
  info.classList.add("ok");
  list.innerHTML = items.map((m) =>
    `<div class="ms-option" data-kind="${kind}" data-model="${escapeAttr(m)}">${escapeHtml(m)}</div>`
  ).join("");
}

function totalCatalogCount() {
  const c = window.modelCatalog;
  return c ? c.llm.length + c.vision.length + c.asr.length : 0;
}

function toggleModelPanel(kind, forceOpen) {
  const panel = document.querySelector(`.ms-panel[data-kind="${kind}"]`);
  if (!panel) return;
  const shouldOpen = forceOpen === undefined ? panel.classList.contains("hidden") : forceOpen;
  document.querySelectorAll(".ms-panel").forEach((p) => p.classList.add("hidden"));
  if (shouldOpen) {
    panel.classList.remove("hidden");
    // 面板可能超出滚动容器可视区：滚动到最近可见位置
    setTimeout(() => panel.scrollIntoView({ block: "nearest" }), 0);
  }
}

function initModelSelects() {
  document.querySelectorAll(".ms-toggle").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      toggleModelPanel(btn.dataset.kind);
    });
  });
  document.querySelectorAll(".ms-input").forEach((input) => {
    input.addEventListener("click", (e) => e.stopPropagation()); // 点击输入框不触发 document 级关闭
    input.addEventListener("focus", () => toggleModelPanel(input.id.replace("cfg-", "").replace("-model", ""), true));
  });
  document.addEventListener("click", () => {
    document.querySelectorAll(".ms-panel").forEach((p) => p.classList.add("hidden"));
  });
  document.querySelectorAll(".ms-panel").forEach((panel) => {
    panel.addEventListener("click", (e) => {
      e.stopPropagation();
      const opt = e.target.closest(".ms-option");
      if (opt) {
        $(`cfg-${opt.dataset.kind}-model`).value = opt.dataset.model;
        panel.classList.add("hidden");
      }
    });
  });
}

async function testConnection(kind) {
  const isGlobal = kind === "global";
  const btn = document.querySelector(`.btn-test[data-kind="${kind}"]`);
  const statusBox = $(`ping-status-${kind}`);
  const baseUrl = isGlobal
    ? $("cfg-base-url").value.trim()
    : ($(`cfg-${kind}-base-url`).value.trim() || $("cfg-base-url").value.trim());
  const key = isGlobal
    ? $("cfg-api-key").value.trim()
    : ($(`cfg-${kind}-api-key`).value.trim() || $("cfg-api-key").value.trim());
  if (!baseUrl) {
    alert("请先填写接口地址（本组或全局均可）");
    return;
  }
  btn.disabled = true;
  btn.textContent = "测试中…";
  statusBox.textContent = "";
  statusBox.className = "cfg-ping-status";
  try {
    const modelEl = isGlobal ? $("cfg-llm-model") : $(`cfg-${kind}-model`);
    const modelName = modelEl ? modelEl.value.trim() : "";
    const result = await api("/api/config/test-connection", {
      method: "POST",
      body: JSON.stringify({ kind, base_url: baseUrl, api_key: key,
                             model: modelName, deep: true }),
    });
    if (result.ok) {
      if (isGlobal) {
        // 全局接口连通：按功能筛选后填充三个模型下拉
        {
          const deep = result.deep || null;
          const deepText = deep
            ? (deep.ok
                ? "；生成探测通过（模型 " + (deep.model || "?") + " 返回可解析 JSON）"
                : "；⚠️ 生成探测失败：" + (deep.detail || "未知原因"))
            : "";
          statusBox.textContent = "✅ 已连通（" + result.url + "）——发现 " + result.count +
            " 个模型" + deepText + "，已按功能筛选到下方三个模型下拉（点击 ▾ 选择）";
        }
        statusBox.classList.add("ok");
        fillModelLists(result.models || []);
      } else {
        {
          const deep = result.deep || null;
          const deepText = deep
            ? (deep.ok
                ? "；生成探测通过（模型 " + (deep.model || "?") + "）"
                : "；⚠️ 生成探测失败：" + (deep.detail || "未知原因"))
            : "";
          statusBox.textContent = "✅ 已连通（" + result.url + "）——发现 " + result.count +
            " 个模型" + deepText + "，点击 ▾ 下拉选择";
        }
        statusBox.classList.add("ok");
        // 单端点 ping：把模型按功能分类，仅填充对应分类
        if (!window.modelCatalog) window.modelCatalog = { llm: [], vision: [], asr: [] };
        const buckets = { llm: [], vision: [], asr: [] };
        (result.models || []).forEach((m) => buckets[classifyModel(m)].push(m));
        window.modelCatalog[kind] = buckets[kind];
        renderModelSelect(kind);
        const modelInput = $(`cfg-${kind}-model`);
        if (buckets[kind].length && !modelInput.value) {
          modelInput.value = buckets[kind][0];
        }
      }
    } else {
      let msg = "❌ " + (result.detail || "无法连接，请检查地址与密钥");
      if (result.blocked) {
        msg = "🚫 已被推理边界拦截：" + (result.detail || "");
      }
      if (String(result.detail || "").includes("401") && !isGlobal) {
        msg += "｜密钥可能无效——可清空本组的 API Key 后保存，将回退使用全局密钥";
      }
      statusBox.textContent = msg;
      statusBox.classList.add("fail");
    }
  } catch (err) {
    statusBox.textContent = "❌ " + err.message;
    statusBox.classList.add("fail");
  } finally {
    btn.disabled = false;
    btn.textContent = "测试连接";
  }
}

function openConfig() {
  $("config-modal").classList.remove("hidden");
  loadConfig().catch((e) => alert("加载配置失败：" + e.message));
}
