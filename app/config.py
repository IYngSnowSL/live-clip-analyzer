"""配置加载：读取 config.yaml，提供属性式访问。

加载顺序（后者覆盖前者）：
1. 内置 DEFAULTS
2. config.yaml（提交到 git，只放占位符）
3. config.local.yaml（不提交，放真实 key）
4. 环境变量（LCA_*，优先级最高，适合本机开发）

隔离能力（S0）：
- PROJECT_ROOT 是模块级可变值，可用 set_project_root() 重定向；
- 所有依赖配置的模块必须通过 config.PROJECT_ROOT（属性访问）取根目录，
  不得 "from .config import PROJECT_ROOT" 复制一份快照——否则测试只改到一个引用，
  会写进真实配置（历史上已发生过一次）。
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

import yaml

from .services.validation import ConfigError, coerce_config, validate_config

PROJECT_ROOT = Path(__file__).resolve().parents[1]

# 环境变量覆盖映射："配置路径" -> "环境变量名"
ENV_OVERRIDES: dict[str, str] = {
    "ai.base_url": "LCA_BASE_URL",
    "ai.api_key": "LCA_API_KEY",
    "ai.auth_mode": "LCA_AUTH_MODE",
    "ai.vision_model": "LCA_VISION_MODEL",
    "ai.llm_model": "LCA_LLM_MODEL",
    "ai.asr_model": "LCA_ASR_MODEL",
    "ai.endpoints.llm.base_url": "LCA_LLM_BASE_URL",
    "ai.endpoints.llm.api_key": "LCA_LLM_API_KEY",
    "ai.endpoints.llm.auth_mode": "LCA_LLM_AUTH_MODE",
    "ai.endpoints.vision.base_url": "LCA_VISION_BASE_URL",
    "ai.endpoints.vision.api_key": "LCA_VISION_API_KEY",
    "ai.endpoints.asr.base_url": "LCA_ASR_BASE_URL",
    "ai.endpoints.asr.api_key": "LCA_ASR_API_KEY",
    "ai.endpoints.asr.auth_mode": "LCA_ASR_AUTH_MODE",
    "inference.mode": "LCA_INFERENCE_MODE",
    "inference.text_concurrency": "LCA_TEXT_CONCURRENCY",
    "asr.engine": "LCA_ASR_ENGINE",
    "asr.local_model_path": "LCA_LOCAL_MODEL_PATH",
    "asr.local_device": "LCA_LOCAL_DEVICE",
    "asr.local_compute_type": "LCA_LOCAL_COMPUTE_TYPE",
}

# 回环地址（本服务无鉴权，非回环绑定必须显式确认）
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}

# 配置中不允许出现在快照/指纹里的字段（密钥）
SECRET_FIELDS = (
    "ai.api_key",
    "ai.endpoints.llm.api_key",
    "ai.endpoints.vision.api_key",
    "ai.endpoints.asr.api_key",
)


def set_project_root(path: str | Path) -> Path:
    """重定向项目根目录（测试隔离 / 显式依赖注入）。返回旧值。"""
    global PROJECT_ROOT
    old = PROJECT_ROOT
    PROJECT_ROOT = Path(path).resolve()
    return old


def check_bind_guard(cfg: "DotDict") -> None:
    """回环地址保护：绑定非回环地址（局域网/公网）时必须显式开启开关。

    文件浏览 / 连通测试等接口无鉴权，暴露到局域网会泄露整机目录枚举能力。
    """
    host = str(getattr(cfg.server, "host", "127.0.0.1") or "127.0.0.1").strip().lower()
    if host in LOOPBACK_HOSTS:
        return
    if not bool(getattr(cfg.server, "allow_non_localhost", False)):
        raise RuntimeError(
            f"拒绝以非回环地址 {host!r} 启动：本服务无鉴权，暴露到局域网/公网会泄露"
            "文件浏览与连通测试能力。若确需开放，请在 config.yaml 设置 "
            "server.allow_non_localhost: true（风险自担）")

# 注意：以下 DEFAULTS 与项目根 config.yaml 是同一份配置的两处拷贝，
# 修改任何一项时两处必须同步（config.yaml 同时承担用户文档职责）。
DEFAULTS: dict[str, Any] = {
    "server": {
        "host": "127.0.0.1",
        "port": 8000,
        "allow_non_localhost": False,
    },
    "data": {"data_dir": "./data"},
    # 推理边界（ADR-0007 / ADR-0008）：strict_local 只允许本机回环目标，
    # 失败也不回退云端；allow_remote 仅用于显式改回云端的调试场景。
    "inference": {
        "mode": "strict_local",
        "text_concurrency": 1,
        "gpu_serial": True,
        # 文本模型驻留由谁管理：none=不管理 / external=外部服务(只读检查) /
        # ollama=用 /api/ps + keep_alive 卸载 / managed=本程序拉起的子进程
        "runtime": "external",
        "model_profile": "",
        "runtime_command": [],
        "runtime_timeout_seconds": 180,
    },
    "ai": {
        "base_url": "http://127.0.0.1:11434/v1",
        "api_key": "",
        "auth_mode": "inherit",
        "vision_model": "",
        "llm_model": "",
        "asr_model": "",
        "timeout": 300,
        "concurrency": 2,
        "num_ctx": 8192,   # 本地模型上下文窗口（预算核算的上限来源）
        "endpoints": {
            "llm": {"base_url": "", "api_key": "", "auth_mode": ""},
            "vision": {"base_url": "", "api_key": "", "auth_mode": ""},
            "asr": {"base_url": "", "api_key": "", "auth_mode": ""},
        },
    },
    "asr": {
        "chunk_seconds": 1800,
        "language": "",
        "engine": "local",
        "local_model_path": r"D:\AdobE\VideoCaptioner\AppData\models\faster-whisper-large-v2",
        "local_whisper_bin": "",
        "local_device": "cuda",
        "local_compute_type": "default",
        "local_cpu_threads": 6,
        "local_vad_threshold": 0.4,
        "local_fallback_cpu": False,
        "local_batched": True,
        "local_beam_size": 5,
        "local_hotwords": "",
        "subtitle_max_chars": 30,
        "simplified_chinese": True,
    },
    "axle": {
        "window_seconds": 600,
        "overlap_seconds": 60,
        "target_min_seconds": 30,
        "target_max_seconds": 3600,
        "hard_max_seconds": 3600,
        "prompt_token_budget": 6000,
        "output_reserve_tokens": 1200,
        "prompt_safety_margin": 200,
        "min_axle_seconds": 20,
        "merge_gap_seconds": 30,
        "max_axles": 100,
        "silence_threshold_db": -35,
        "silence_min_seconds": 0.4,
    },
    "export": {
        "accurate": False,
        "concurrency": 1,
    },
}


class DotDict(dict):
    """支持属性访问的字典，嵌套字典自动转换。"""

    def __getattr__(self, item: str) -> Any:
        try:
            val = self[item]
        except KeyError as exc:
            raise AttributeError(item) from exc
        if isinstance(val, dict) and not isinstance(val, DotDict):
            val = DotDict(val)
            self[item] = val
        return val

    def __setattr__(self, key: str, value: Any) -> None:
        self[key] = value

    def __delattr__(self, item: str) -> None:
        try:
            del self[item]
        except KeyError as exc:
            raise AttributeError(item) from exc


def _clone(value: Any) -> Any:
    """深拷贝配置树：DEFAULTS 是模块级常量，绝不能被任何一次加载的修改污染。"""
    if isinstance(value, dict):
        return {k: _clone(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_clone(v) for v in value]
    return value


def deep_merge(base: dict, override: dict) -> dict:
    """递归合并 override 到 base（返回全新对象，不与 base 共享嵌套引用）。"""
    result = {k: _clone(v) for k, v in base.items()}
    for key, value in override.items():
        if key in result and isinstance(result[key], dict) and isinstance(value, dict):
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = _clone(value)
    return result


def _apply_env_overrides(cfg: dict) -> None:
    """把 LCA_* 环境变量写入配置树（仅覆盖已显式设置的变量）。"""
    for dotted, env_name in ENV_OVERRIDES.items():
        val = os.environ.get(env_name)
        if not val:
            continue
        node = cfg
        keys = dotted.split(".")
        for key in keys[:-1]:
            nxt = node.get(key)
            if not isinstance(nxt, dict):
                nxt = {}
                node[key] = nxt
            node = nxt
        node[keys[-1]] = val


def read_raw_config(path: str | Path) -> dict:
    """只读配置文件（不含环境变量），配置页写入前用于合并。"""
    cfg_path = Path(path)
    if not cfg_path.exists():
        return {}
    with open(cfg_path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def load_config(path: str | Path | None = None, *, validate: bool = True) -> DotDict:
    """加载配置。path 为空时使用 PROJECT_ROOT/config.yaml（可被 config.local.yaml 覆盖）。

    validate=True 时对合并后的结果做完整校验，非法配置抛 ConfigError。
    """
    cfg_path = Path(path) if path else PROJECT_ROOT / "config.yaml"
    loaded: dict = {}
    if cfg_path.exists():
        with open(cfg_path, "r", encoding="utf-8") as f:
            loaded = yaml.safe_load(f) or {}
    local_path = cfg_path.with_name("config.local.yaml")
    if local_path.exists():
        with open(local_path, "r", encoding="utf-8") as f:
            loaded = deep_merge(loaded, yaml.safe_load(f) or {})
    merged = coerce_config(deep_merge(DEFAULTS, loaded))
    _apply_env_overrides(merged)
    merged = validate_config(merged) if validate else coerce_config(merged)
    cfg = DotDict(merged)

    data_dir = Path(cfg.data.data_dir)
    if not data_dir.is_absolute():
        data_dir = PROJECT_ROOT / data_dir
    cfg.data.data_dir = str(data_dir)
    cfg.data.tasks_dir = str(data_dir / "tasks")
    cfg.data.db_path = str(data_dir / "app.db")
    return cfg


def _get_dotted(node: Any, dotted: str, default: Any = None) -> Any:
    cur = node
    for part in dotted.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return default
        cur = cur[part]
    return cur


def config_snapshot(cfg: dict) -> dict:
    """可持久化的配置快照：去掉密钥，只保留影响结果与调度的字段。"""
    keys = (
        "inference.mode", "inference.text_concurrency", "inference.gpu_serial",
        "ai.base_url", "ai.llm_model", "ai.asr_model", "ai.vision_model",
        "ai.endpoints.llm.base_url", "ai.endpoints.asr.base_url",
        "inference.runtime", "inference.model_profile",
        "ai.num_ctx",
        "asr.engine", "asr.chunk_seconds", "asr.local_model_path", "asr.local_device",
        "asr.local_compute_type", "asr.local_batched", "asr.local_beam_size",
        "asr.local_hotwords", "asr.subtitle_max_chars", "asr.simplified_chinese",
        "axle.window_seconds", "axle.overlap_seconds", "axle.target_min_seconds",
        "axle.target_max_seconds", "axle.hard_max_seconds", "axle.prompt_token_budget",
        "axle.min_axle_seconds", "axle.merge_gap_seconds", "axle.max_axles",
        "axle.silence_threshold_db", "axle.silence_min_seconds",
        "export.accurate", "export.concurrency",
    )
    return {key: _get_dotted(cfg, key) for key in keys}


def config_fingerprint(cfg: dict) -> str:
    """配置指纹：参与缓存键，不含任何密钥。"""
    payload = json.dumps(config_snapshot(cfg), sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
