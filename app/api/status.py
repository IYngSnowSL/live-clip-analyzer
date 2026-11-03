"""诊断接口：推理边界、本地运行时与工具链自检（交接文档 S1 / E04 / E05）。

区分三件事，避免“地址能 ping 通”被当成“本地化已完成”：
1. 策略：当前目标是否被允许、会不会携带 Authorization；
2. 运行时：本机模型服务是否真的能生成、返回 JSON、模型名对得上；
3. 工具链：ffmpeg / ffprobe / whisper 程序 / 权重路径是否存在。
"""
from __future__ import annotations

import asyncio
import os
import shutil
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query

from .. import __version__, models
from ..config import load_config
from ..services import local_asr
from ..services.ai_client import AIClient
from ..services.gpu_stage import GPU, stage_scope
from ..services.policy import InferencePolicy, PolicyViolation
from ..services.validation import ConfigError

router = APIRouter(prefix="/api/status", tags=["status"])


def _check_cfg() -> tuple[object, list[dict]]:
    cfg = load_config(validate=False)
    errors: list[dict] = []
    try:
        load_config(validate=True)
    except ConfigError as exc:
        errors = exc.as_list()
    return cfg, errors


async def _nvidia_smi() -> dict:
    if not shutil.which("nvidia-smi"):
        return {"available": False, "detail": "PATH 中没有 nvidia-smi"}
    try:
        proc = await asyncio.create_subprocess_exec(
            "nvidia-smi",
            "--query-gpu=name,memory.total,memory.free,driver_version",
            "--format=csv,noheader,nounits",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        out, _ = await asyncio.wait_for(proc.communicate(), 10)
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "detail": f"{type(exc).__name__}: {exc}"}
    line = out.decode("utf-8", errors="ignore").strip().splitlines()
    if not line:
        return {"available": False, "detail": "nvidia-smi 没有输出"}
    parts = [p.strip() for p in line[0].split(",")]
    return {
        "available": True,
        "name": parts[0] if parts else "",
        "memory_total_mb": int(float(parts[1])) if len(parts) > 1 and parts[1] else None,
        "memory_free_mb": int(float(parts[2])) if len(parts) > 2 and parts[2] else None,
        "driver": parts[3] if len(parts) > 3 else "",
    }


@router.get("")
async def diagnostics():
    cfg, config_errors = _check_cfg()
    try:
        policy = InferencePolicy(cfg)
        policy_desc = policy.describe()
    except PolicyViolation as exc:
        # F04：未知模式直接作为配置错误展示，不再当成"允许远端"
        policy = None
        policy_desc = {"mode": str(getattr(cfg.inference, "mode", "")),
                       "error": str(exc), "targets": []}

    whisper_bin = ""
    whisper_error = ""
    try:
        whisper_bin = await asyncio.to_thread(local_asr._find_whisper_bin, cfg)
    except Exception as exc:  # noqa: BLE001
        whisper_error = str(exc)
    model_path = str(getattr(cfg.asr, "local_model_path", "") or "")
    model_exists = bool(model_path) and Path(model_path).exists()

    counts: dict[str, int] = {}
    for task in models.list_tasks():
        key = str(task.get("status") or "unknown")
        counts[key] = counts.get(key, 0) + 1

    return {
        "version": __version__,
        "config_errors": config_errors,
        "inference": policy_desc,
        "gpu_stage": GPU.snapshot(),
        "tools": {
            "ffmpeg": shutil.which("ffmpeg") or "",
            "ffprobe": shutil.which("ffprobe") or "",
            "whisper_bin": whisper_bin,
            "whisper_error": whisper_error,
            "local_model_path": model_path,
            "local_model_exists": model_exists,
        },
        "gpu_device": await _nvidia_smi(),
        "asr": {
            "engine": str(getattr(cfg.asr, "engine", "local")),
            "chunk_seconds": int(getattr(cfg.asr, "chunk_seconds", 1800)),
            "device": str(getattr(cfg.asr, "local_device", "")),
        },
        "paths": {
            "project_root": str(Path(cfg.data.data_dir).parent),
            "data_dir": str(cfg.data.data_dir),
            "db_path": str(cfg.data.db_path),
        },
        "tasks": counts,
        "env_overrides": sorted(
            name for name in (
                "LCA_BASE_URL", "LCA_API_KEY", "LCA_INFERENCE_MODE", "LCA_LLM_BASE_URL",
                "LCA_ASR_ENGINE", "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY",
            ) if os.environ.get(name)
        ),
    }


@router.post("/probe")
async def probe(kind: str = Query("llm", pattern="^(llm|asr|vision)$"),
                model: str = Query("", description="留空=用当前配置的模型名")):
    """能力探测：只探测配置选定的模型；llm 做真实生成，asr/vision 仅列模型。

    探测同样经过 GPU 阶段协调（F05），避免诊断请求和转写抢显卡。
    """
    cfg, _ = _check_cfg()
    client = AIClient(cfg)
    try:
        async with stage_scope("probe", "",
                               enabled=bool(getattr(cfg.inference, "gpu_serial", True))):
            result = await client.probe(kind, model=model or None)
        result["describe"] = client.describe()
        return result
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(500, f"探测失败: {type(exc).__name__}: {exc}") from exc
    finally:
        await client.close()
