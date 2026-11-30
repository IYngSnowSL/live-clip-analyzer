"""任务相关接口。"""
from __future__ import annotations

import math
import shutil
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from .. import models
from ..config import load_config
from ..services.validation import ConfigError
from ..workers.task_runner import cancel_task, start_task, stop_task

router = APIRouter(prefix="/api/tasks", tags=["tasks"])

# 可用作输入的视频扩展名（R11：目录、非视频文件不能被当成视频收下）
VIDEO_EXTS = {".mp4", ".flv", ".mkv", ".mov", ".avi", ".ts", ".m4v", ".wmv", ".webm", ".m2ts"}


class TaskCreate(BaseModel):
    video_path: str
    danmaku_path: Optional[str] = None
    offset_seconds: float = 0.0


class BatchCreate(BaseModel):
    video_paths: list[str]
    danmaku_path: Optional[str] = None
    offset_seconds: float = 0.0


def _auto_danmaku(video_path: Path) -> str | None:
    """自动查找视频同目录的同名弹幕 XML（如 live.flv → live.xml）。

    R11：不能只判 exists——同名目录或非 .xml 文件不能被当成弹幕收下。
    """
    sibling = video_path.with_suffix(".xml")
    try:
        if sibling.is_file() and sibling.suffix.lower() == ".xml":
            return str(sibling)
    except OSError:
        return None
    return None


def _check_offset(offset: float) -> float:
    """弹幕时间偏移校验：必须是非负有限数值。"""
    try:
        offset = float(offset)
    except (TypeError, ValueError):
        raise HTTPException(400, "offset_seconds 必须是数值")
    if not math.isfinite(offset) or offset < 0:
        raise HTTPException(400, "offset_seconds 必须是非负有限数值")
    return offset


def _validate_video(raw: str) -> Path:
    path = Path(raw)
    if not path.exists():
        raise HTTPException(400, f"视频文件不存在: {raw}")
    if path.is_dir():
        raise HTTPException(400, f"这是目录，不是视频文件: {raw}")
    if path.suffix.lower() not in VIDEO_EXTS:
        raise HTTPException(400, f"不支持的视频扩展名: {path.suffix or '(无)'}")
    return path


def _validate_danmaku(raw: str | None) -> Path | None:
    if not raw:
        return None
    path = Path(raw)
    if not path.exists():
        raise HTTPException(400, f"弹幕文件不存在: {raw}")
    if path.is_dir():
        raise HTTPException(400, f"弹幕路径是目录: {raw}")
    return path


def _ensure_config_usable() -> None:
    """配置非法时拒绝创建任务（避免带着坏参数跑一晚上）。"""
    try:
        load_config(validate=True)
    except ConfigError as exc:
        raise HTTPException(400, f"配置校验未通过，请先在设置页修正：{exc}") from exc


@router.post("/batch")
async def create_tasks_batch(payload: BatchCreate):
    """批量创建任务：先整批校验，再事务性创建，最后才启动（R11）。"""
    if not payload.video_paths:
        raise HTTPException(400, "请至少提供一个视频路径")
    if len(payload.video_paths) > 20:
        raise HTTPException(400, "单次批量最多 20 个视频")
    _ensure_config_usable()
    offset = _check_offset(payload.offset_seconds)
    shared_danmaku = _validate_danmaku(payload.danmaku_path)

    rows: list[dict] = []
    seen: set[str] = set()
    for raw in payload.video_paths:
        video_path = _validate_video(raw)
        resolved = str(video_path.resolve())
        if resolved in seen:
            continue  # 重复路径去重
        seen.add(resolved)
        if shared_danmaku is not None:
            danmaku_path = str(shared_danmaku.resolve())
        else:
            auto = _auto_danmaku(video_path)
            danmaku_path = str(Path(auto).resolve()) if auto else None
        rows.append({
            "video_path": resolved,
            "danmaku_path": danmaku_path,
            "offset_seconds": offset,
        })
    if not rows:
        raise HTTPException(400, "没有可创建的视频（全部重复或被过滤）")

    tasks = models.create_tasks_batch(rows)
    started: list[str] = []
    try:
        for task in tasks:
            if start_task(task["id"]):
                started.append(task["id"])
    except Exception as exc:  # noqa: BLE001
        # 启动阶段异常：清理已发起的后台协程，避免半批任务在跑
        for task_id in started:
            cancel_task(task_id)
        raise HTTPException(500, f"批量任务启动失败: {exc}") from exc
    return tasks


@router.post("")
async def create_task(payload: TaskCreate):
    _ensure_config_usable()
    video_path = _validate_video(payload.video_path)
    explicit_danmaku = _validate_danmaku(payload.danmaku_path)

    danmaku = explicit_danmaku
    auto_danmaku = None
    if not danmaku:
        auto_danmaku = _auto_danmaku(video_path)
        danmaku = Path(auto_danmaku) if auto_danmaku else None

    offset = _check_offset(payload.offset_seconds)
    task = models.create_task(
        video_path=str(video_path.resolve()),
        danmaku_path=str(danmaku.resolve()) if danmaku else None,
        offset_seconds=offset,
    )
    if auto_danmaku:
        task["_auto_danmaku"] = True  # 仅供前端提示，不落库
    start_task(task["id"])
    return task


@router.post("/{task_id}/recover")
async def recover_task(task_id: str):
    """恢复失败/部分的阶段：只重算失效块（ASR 身份一致则复用，LLM 走块账本）。"""
    from ..models import transition_task
    task = models.get_task(task_id)
    if not task:
        raise HTTPException(404, "任务不存在")
    if task.get("status") in ("running", "pending"):
        raise HTTPException(400, "任务正在运行，无需恢复")
    if not transition_task(task_id, ["failed", "partial", "done"], "pending",
                           message="恢复排队中…", stage="recover"):
        raise HTTPException(409, "任务状态已变化，请刷新后重试")
    if not start_task(task_id):
        raise HTTPException(409, "已有任务在执行中")
    return {"ok": True, "task_id": task_id}


@router.get("")
async def list_tasks():
    return models.list_tasks()


@router.get("/{task_id}")
async def get_task_detail(task_id: str):
    task = models.get_task(task_id)
    if not task:
        raise HTTPException(404, "任务不存在")
    return task


@router.delete("/{task_id}")
async def delete_task(task_id: str, force: bool = False):
    task = models.get_task(task_id)
    if not task:
        raise HTTPException(404, "任务不存在")
    if task.get("status") in ("running", "pending") and not force:
        raise HTTPException(400, "任务正在运行，无法删除（可加 ?force=true 强制删除）")
    # 先取消在飞的后台协程（强制删除时任务可能还在转写/打轴），
    # 避免删除后 ffmpeg 继续跑、本地模型继续占用显存、目录被重建
    await stop_task(task_id)
    cfg = load_config(validate=False)
    task_dir = Path(cfg.data.tasks_dir) / task_id
    if task_dir.exists():
        shutil.rmtree(task_dir, ignore_errors=True)
    models.delete_task(task_id)
    return {"ok": True}
