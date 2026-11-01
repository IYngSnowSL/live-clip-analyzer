"""配置读写接口：供 WebUI 配置页使用。

设计（docs/adr/0004 + 0008）：
- 只写入 config.local.yaml（gitignore），不触碰 config.yaml；
- api_key 读取时脱敏，写入时仅当传入非掩码的新值才更新；
- 环境变量优先级高于配置文件，若某项被 LCA_* 覆盖，配置页改动不生效（UI 会提示）；
- 写入前对“合并后的整份配置”做完整校验，非法值一律 400，不落盘（R01）；
- 写入采用临时文件 + os.replace 原子替换，避免半写文件；
- 根目录通过 config 模块属性读取，测试重定向 PROJECT_ROOT 时两个引用同时生效（S0）。

连通性测试（R22）：
- 目标地址先过 InferencePolicy，严格本地模式下非回环地址直接拒绝；
- 前端传入的地址与本地保存的地址不同时，不再复用旧密钥——避免把已存密钥
  隐式发送给新填写的地址；
- 可选 deep=true 做一次真实生成 + JSON 解析，验证的不只是 /models。
"""
from __future__ import annotations

import math
import os
import tempfile
from pathlib import Path
from typing import Any

import httpx
import yaml
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from .. import config as config_module
from ..services.ai_client import AIError, extract_json
from ..services.policy import InferencePolicy, PolicyViolation
from ..services.validation import ConfigError, validate_config

router = APIRouter(prefix="/api/config", tags=["config"])

# 前端扁平字段 -> 配置路径（点分隔）。api_key 类字段单独特殊处理。
_FIELD_MAP: dict[str, str] = {
    "base_url": "ai.base_url",
    "api_key": "ai.api_key",
    "auth_mode": "ai.auth_mode",
    "vision_model": "ai.vision_model",
    "llm_model": "ai.llm_model",
    "asr_model": "ai.asr_model",
    "llm_base_url": "ai.endpoints.llm.base_url",
    "llm_api_key": "ai.endpoints.llm.api_key",
    "llm_auth_mode": "ai.endpoints.llm.auth_mode",
    "vision_base_url": "ai.endpoints.vision.base_url",
    "vision_api_key": "ai.endpoints.vision.api_key",
    "vision_auth_mode": "ai.endpoints.vision.auth_mode",
    "asr_base_url": "ai.endpoints.asr.base_url",
    "asr_api_key": "ai.endpoints.asr.api_key",
    "asr_auth_mode": "ai.endpoints.asr.auth_mode",
    "inference_mode": "inference.mode",
    "inference_text_concurrency": "inference.text_concurrency",
    "asr_engine": "asr.engine",
    "local_model_path": "asr.local_model_path",
    "subtitle_max_chars": "asr.subtitle_max_chars",
    "target_min_seconds": "axle.target_min_seconds",
    "target_max_seconds": "axle.target_max_seconds",
    "hard_max_seconds": "axle.hard_max_seconds",
    "prompt_token_budget": "axle.prompt_token_budget",
    "export_accurate": "export.accurate",
}

_KEY_FIELDS = {"api_key", "llm_api_key", "vision_api_key", "asr_api_key"}

_PLACEHOLDER_KEY = "sk-xxxx"


def mask_key(key: str) -> str:
    """脱敏：短 key 全掩，长 key 保留前 3 + 后 4 位。"""
    key = str(key or "").strip()
    if not key:
        return ""
    if len(key) <= 8:
        return "****"
    return key[:3] + ("*" * (len(key) - 7)) + key[-4:]


def _get_dotted(cfg: Any, dotted: str, default: Any = None) -> Any:
    node: Any = cfg
    for part in dotted.split("."):
        if isinstance(node, dict) and part in node:
            node = node[part]
        elif hasattr(node, part):
            node = getattr(node, part)
        else:
            return default
    return node


def _set_dotted(target: dict, dotted: str, value: Any) -> None:
    node = target
    parts = dotted.split(".")
    for part in parts[:-1]:
        nxt = node.get(part)
        if not isinstance(nxt, dict):
            nxt = {}
            node[part] = nxt
        node = nxt
    node[parts[-1]] = value


def _unset_dotted(target: dict, dotted: str) -> None:
    """删除嵌套键（用于显式清空 API key 类字段，使其回退到上级配置）。"""
    node = target
    parts = dotted.split(".")
    for part in parts[:-1]:
        nxt = node.get(part)
        if not isinstance(nxt, dict):
            return
        node = nxt
    node.pop(parts[-1], None)


def _local_config_path() -> Path:
    """配置写入目标。每次调用都读当前 PROJECT_ROOT（不缓存快照）。"""
    return config_module.PROJECT_ROOT / "config.local.yaml"


def _config_yaml_path() -> Path:
    return config_module.PROJECT_ROOT / "config.yaml"


def _atomic_write_yaml(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=".config-", suffix=".yaml.tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            yaml.safe_dump(data, f, allow_unicode=True, sort_keys=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _current_config_errors() -> list[dict[str, str]]:
    try:
        config_module.load_config(validate=True)
        return []
    except ConfigError as exc:
        return exc.as_list()


@router.get("")
async def get_config() -> dict:
    """返回当前生效配置，api_key 类字段脱敏。"""
    cfg = config_module.load_config(validate=False)
    result: dict[str, Any] = {}
    for flat, dotted in _FIELD_MAP.items():
        val = _get_dotted(cfg, dotted)
        result[flat] = mask_key(val) if flat in _KEY_FIELDS else val
    raw_key = str(cfg.ai.api_key or "").strip()
    result["has_api_key"] = bool(raw_key) and raw_key != _PLACEHOLDER_KEY
    if raw_key == _PLACEHOLDER_KEY:
        result["api_key"] = ""
    policy = InferencePolicy(cfg)
    result["inference_mode"] = str(_get_dotted(cfg, "inference.mode", "strict_local"))
    result["policy"] = policy.describe()
    result["config_errors"] = _current_config_errors()
    result["gpu"] = {
        "text_concurrency": _get_dotted(cfg, "inference.text_concurrency", 1),
        "gpu_serial": _get_dotted(cfg, "inference.gpu_serial", True),
    }
    return result


class ConfigUpdate(BaseModel):
    base_url: str | None = None
    api_key: str | None = None
    auth_mode: str | None = None
    vision_model: str | None = None
    llm_model: str | None = None
    asr_model: str | None = None
    llm_base_url: str | None = None
    llm_api_key: str | None = None
    llm_auth_mode: str | None = None
    vision_base_url: str | None = None
    vision_api_key: str | None = None
    vision_auth_mode: str | None = None
    asr_base_url: str | None = None
    asr_api_key: str | None = None
    asr_auth_mode: str | None = None
    inference_mode: str | None = None
    inference_text_concurrency: int | None = None
    asr_engine: str | None = None
    local_model_path: str | None = None
    subtitle_max_chars: float | None = None
    target_min_seconds: float | None = None
    target_max_seconds: float | None = None
    hard_max_seconds: float | None = None
    prompt_token_budget: float | None = None
    export_accurate: bool | None = None


@router.put("")
async def update_config(payload: ConfigUpdate) -> dict:
    """把配置写入 config.local.yaml（先整体校验，再原子落盘），返回脱敏后的最新配置。"""
    local_path = _local_config_path()
    local: dict = {}
    if local_path.exists():
        with open(local_path, "r", encoding="utf-8") as f:
            local = yaml.safe_load(f) or {}

    data = payload.model_dump(exclude_none=True)

    # 数值字段：显式拒绝 NaN / inf（JSON 里表现为 1e999 或字符串），避免写进 YAML
    for field in ("subtitle_max_chars", "target_min_seconds", "target_max_seconds",
                  "hard_max_seconds", "prompt_token_budget"):
        if field in data and not math.isfinite(float(data[field])):
            raise HTTPException(400, field + " 必须是有限数值")

    # api_key 类字段：未传 → 不变更；掩码/占位符 → 不变更；新值 → 写入；显式传空 → 清空
    for key_field in _KEY_FIELDS:
        if key_field not in data:
            continue
        key = (data.get(key_field) or "").strip()
        if "*" in key or key == _PLACEHOLDER_KEY:
            continue
        if key:
            _set_dotted(local, _FIELD_MAP[key_field], key)
        else:
            _unset_dotted(local, _FIELD_MAP[key_field])

    for flat, dotted in _FIELD_MAP.items():
        if flat in _KEY_FIELDS or flat not in data:
            continue
        _set_dotted(local, dotted, data[flat])

    # 用“DEFAULTS + config.yaml + 新 local”整体校验：拒绝半合法配置落盘
    candidate = config_module.deep_merge(
        config_module.deep_merge(config_module.DEFAULTS,
                                 config_module.read_raw_config(_config_yaml_path())),
        local)
    try:
        validate_config(candidate)
    except ConfigError as exc:
        raise HTTPException(400, str(exc)) from exc

    _atomic_write_yaml(local_path, local)
    return await get_config()


# ---------------- 连通性测试（ping 后模型列表选择） ----------------


class TestConnectionPayload(BaseModel):
    kind: str = "llm"          # llm / vision / asr / global（global=测试全局默认接口）
    base_url: str = ""
    api_key: str = ""          # 可为空或掩码：掩码且地址未变时后端取本地对应配置
    deep: bool = False         # true=额外做一次真实生成 + JSON 解析


def _norm_url(url: str) -> str:
    return str(url or "").strip().rstrip("/").lower()


def _stored_endpoint(kind: str) -> tuple[str, str]:
    """本地已保存的 (地址, 密钥)。kind=global 取全局默认。"""
    cfg = config_module.load_config(validate=False)
    if kind == "global":
        return str(cfg.ai.base_url or ""), str(cfg.ai.api_key or "")
    eps = getattr(cfg.ai, "endpoints", None)
    eps = eps if isinstance(eps, dict) else {}
    ep = eps.get(kind) if isinstance(eps.get(kind), dict) else {}
    ep = ep or {}
    base = str(ep.get("base_url") or "") or str(cfg.ai.base_url or "")
    key = str(ep.get("api_key") or "") or str(cfg.ai.api_key or "")
    return base, key


def _scoped_key(kind: str, base: str) -> str:
    """只有在地址与本地保存的一致时才复用已存密钥（R22 的凭据-来源绑定）。"""
    stored_base, key = _stored_endpoint(kind)
    if _norm_url(base) and _norm_url(base) == _norm_url(stored_base):
        return key
    return ""


def _candidate_urls(base: str) -> list[str]:
    urls = [base + "/models"]
    if not base.endswith("/v1"):
        urls.append(base + "/v1/models")
    return urls


async def _deep_probe(client: httpx.AsyncClient, url_base: str, model: str) -> dict:
    """真实生成 + JSON 解析：验证的不只是 /models 能否连通。"""
    probe_text = (
        "【测试素材】01:00:00 主播说今天我们来聊聊显卡；"
        "01:00:03 观众刷屏说想要 8GB 也能跑；"
        "01:00:07 主播笑着说那就从最小的开始试。"
    )
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": "你是字幕分析助手，只输出 JSON。"},
            {"role": "user", "content": (
                "下面是带时间戳的字幕，请找出 1 个值得切片的内容点，只输出 JSON："
                '{"points":[{"start":"HH:MM:SS","end":"HH:MM:SS","title":"15 字内","score":8}]}'
                "\n\n" + probe_text)},
        ],
        "temperature": 0.2,
        "max_tokens": 256,
        "response_format": {"type": "json_object"},
    }
    try:
        resp = await client.post(url_base + "/chat/completions", json=payload)
    except httpx.HTTPError as exc:
        return {"ok": False, "detail": "生成请求失败: " + type(exc).__name__ + ": " + str(exc)}
    if resp.status_code in (400, 404, 422):
        payload.pop("response_format", None)
        try:
            resp = await client.post(url_base + "/chat/completions", json=payload)
        except httpx.HTTPError as exc:
            return {"ok": False, "detail": "生成请求失败: " + str(exc)}
    if resp.status_code >= 300:
        return {"ok": False, "detail": "生成请求返回 HTTP " + str(resp.status_code) + ": "
                                       + resp.text[:200]}
    try:
        data = resp.json()
        content = ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
    except (ValueError, AttributeError):
        return {"ok": False, "detail": "生成响应不是 OpenAI 兼容结构"}
    try:
        parsed = extract_json(content)
    except AIError:
        return {"ok": False, "detail": "生成内容不是可解析 JSON: " + content[:160]}
    points = parsed.get("points") if isinstance(parsed, dict) else None
    if not isinstance(points, list) or not points:
        return {"ok": False, "detail": "生成内容缺少 points 数组: " + content[:160]}
    return {"ok": True, "sample": str(content)[:200]}


@router.post("/test-connection")
async def test_connection(payload: TestConnectionPayload) -> dict:
    """测试接口连通性：GET {base}/models（自动兼容 /v1 前缀），可选真实生成探测。"""
    base = (payload.base_url or "").strip().rstrip("/")
    if not base.startswith(("http://", "https://")):
        raise HTTPException(400, "接口地址需以 http:// 或 https:// 开头")

    cfg = config_module.load_config(validate=False)
    policy = InferencePolicy(cfg)
    try:
        policy.check_url(base, payload.kind)
    except PolicyViolation as exc:
        # 策略拒绝不是“连不上”，明确告诉用户当前边界拦住了
        return {"ok": False, "blocked": True, "detail": str(exc)}

    key = (payload.api_key or "").strip()
    if not key or "*" in key:
        key = _scoped_key(payload.kind, base)
    headers = {"Authorization": "Bearer " + key} if key else {}

    last_err = "无法连接"
    async with httpx.AsyncClient(timeout=15, headers=headers, **policy.http_kwargs()) as client:
        for url in _candidate_urls(base):
            try:
                resp = await client.get(url)
            except Exception as exc:  # noqa: BLE001
                last_err = url + " -> " + type(exc).__name__ + ": " + str(exc)
                continue
            if resp.status_code == 200:
                try:
                    data = resp.json()
                    models = sorted({str(m.get("id", "")) for m in data.get("data", [])
                                     if m.get("id")})
                except ValueError:
                    models = []
                result = {"ok": True, "url": url, "count": len(models),
                          "models": models[:200], "auth_sent": bool(key)}
                if payload.deep:
                    model = models[0] if models else ""
                    if not model:
                        result["deep"] = {"ok": False, "detail": "模型列表为空，无法做生成探测"}
                    else:
                        root = url[:-len("/models")] if url.endswith("/models") else base
                        result["deep"] = {"model": model, **await _deep_probe(client, root, model)}
                return result
            last_err = url + " -> HTTP " + str(resp.status_code)
    return {"ok": False, "detail": last_err}
