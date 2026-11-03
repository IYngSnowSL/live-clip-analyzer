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
    try:
        policy_desc = InferencePolicy(cfg).describe()
    except PolicyViolation as exc:
        # F04：未知模式不再被当作"允许远端"，直接展示为配置错误
        policy_desc = {
            "mode": str(_get_dotted(cfg, "inference.mode", "")),
            "error": str(exc),
            "targets": [],
        }
    result["inference_mode"] = str(_get_dotted(cfg, "inference.mode", "strict_local"))
    result["policy"] = policy_desc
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


# ---------------- 连通性测试（统一走 AIClient，F04 / F07） ----------------

class TestConnectionPayload(BaseModel):
    kind: str = "llm"          # llm / vision / asr / global
    base_url: str = ""
    api_key: str = ""          # 空或掩码：地址未变时后端取本地对应配置
    model: str = ""            # 空 = 用当前配置里的模型名（绝不退化为列表第一项）
    deep: bool = False         # true = 真实生成探测（llm）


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
    """只有地址与本地保存的一致时才复用已存密钥（R22）。"""
    stored_base, key = _stored_endpoint(kind)
    if _norm_url(base) and _norm_url(base) == _norm_url(stored_base):
        return key
    return ""


def _candidate_bases(base: str) -> list[str]:
    bases = [base]
    if not base.endswith("/v1"):
        bases.append(base + "/v1")
    return bases


def _with_endpoint(cfg, kind: str, base: str, key: str, model: str) -> dict:
    """在内存里生成"只改这一个端点"的配置副本，供 AIClient 统一解析目标与认证。"""
    import copy as _copy

    cand = _copy.deepcopy(dict(cfg))
    ai = cand.setdefault("ai", {})
    if kind == "global":
        ai["base_url"] = base
        # 地址变了就不复用旧密钥：这里必须显式赋值（含空串），不能只"有值时覆盖"
        ai["api_key"] = key
        if model:
            ai["llm_model"] = model
        return cand
    eps = ai.setdefault("endpoints", {})
    ep = eps.get(kind) if isinstance(eps.get(kind), dict) else {}
    ep = dict(ep or {})
    ep["base_url"] = base
    ep["api_key"] = key
    eps[kind] = ep
    if model:
        ai["%s_model" % kind] = model
    return cand


def _shape_result(base: str, kind: str, probe: dict) -> dict:
    models = probe.get("models_sample") or []
    payload = {
        "ok": bool(probe.get("ok")),
        "url": base,
        "count": int(probe.get("models_count") or 0),
        "models": models,
        "auth_sent": bool(probe.get("send_auth")),
        "kind": kind,
        "config_revision": probe.get("config_revision") or "",
        "probe": probe,
        "deep": {
            "ok": bool(probe.get("ok")),
            "model": probe.get("model") or "",
            "verified_capabilities": probe.get("verified_capabilities") or [],
            "capability": probe.get("capability") or "",
            "detail": probe.get("error") or probe.get("models_error") or probe.get("note") or "",
            "latency_seconds": probe.get("latency_seconds"),
            "json_ok": probe.get("json_ok"),
        },
    }
    if not payload["ok"]:
        payload["detail"] = (probe.get("error") or probe.get("models_error")
                            or "无法连接，请检查地址、模型名与服务状态")
    return payload


@router.post("/test-connection")
async def test_connection(payload: TestConnectionPayload) -> dict:
    """连通 + 能力探测：目标、认证、模型全部与 AIClient 共用同一套解析。"""
    base = (payload.base_url or "").strip().rstrip("/")
    if not base.startswith(("http://", "https://")):
        raise HTTPException(400, "接口地址需以 http:// 或 https:// 开头")

    cfg = config_module.load_config(validate=False)
    try:
        InferencePolicy(cfg).check_url(base, payload.kind)
    except PolicyViolation as exc:
        detail = str(exc)
        if "未知的 inference.mode" in detail:
            raise HTTPException(400, detail) from exc
        return {"ok": False, "blocked": True, "detail": detail}

    kind = "llm" if payload.kind == "global" else payload.kind
    key = (payload.api_key or "").strip()
    if not key or "*" in key:
        key = _scoped_key(payload.kind, base)

    from ..services.ai_client import AIClient
    from ..services.gpu_stage import stage_scope

    last: dict = {}
    for candidate in _candidate_bases(base):
        cand_cfg = _with_endpoint(cfg, payload.kind, candidate, key, payload.model)
        client = AIClient(cand_cfg)
        try:
            async with stage_scope("probe", "",
                                   enabled=bool(getattr(cfg.inference, "gpu_serial", True))):
                probe = await client.probe(kind, model=payload.model or None)
        finally:
            await client.close()
        last = probe
        shaped = _shape_result(candidate, kind, probe)
        if probe.get("models_count") or probe.get("ok"):
            return shaped
        # 只在"地址多半少了 /v1"时换一个候选地址再试
        err = str(probe.get("models_error") or "")
        if "404" not in err and "400" not in err:
            break
    return _shape_result(base, kind, last)
