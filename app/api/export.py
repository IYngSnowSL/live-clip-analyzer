"""切片导出接口：把打轴结果按起止时间裁剪成独立视频文件。

本轮修复：
- R14：accurate 采用“显式传值优先，未传才用配置”，前端必须明确发 true/false；
- R15：导出列表优先使用元数据里的精确小数时间，失败项也保留在列表里；
- R19：每次导出带 job_id + 唯一文件名 + 临时文件改名，元数据原子写入并加锁；
- R02：导出自定义区间同样要做有限数值与视频时长上限校验。
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import tempfile
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

from .. import models
from ..config import load_config
from ..services.exporter import export_clips, new_job_id
from ..services.validation import RequestError, validate_clip_range

router = APIRouter(prefix="/api/tasks", tags=["export"])

_meta_lock = asyncio.Lock()

# 新命名：clip_001_12.34s_56.78s_ab12cd34.mp4；兼容旧的整数秒命名
_NAME_RE = re.compile(
    r"clip_(\d+)_(\d+(?:\.\d+)?)s_(\d+(?:\.\d+)?)s(?:_([0-9a-zA-Z]+))?\.mp4$")


class ClipSpec(BaseModel):
    start: float
    end: float
    title: str = ""


class ExportPayload(BaseModel):
    axle_ids: list[int] | None = None
    clips: list[ClipSpec] | None = None
    accurate: bool | None = None


def _task_dir(task_id: str) -> Path:
    cfg = load_config(validate=False)
    return Path(cfg.data.tasks_dir) / task_id


def _get_task_or_404(task_id: str) -> dict:
    task = models.get_task(task_id)
    if not task:
        raise HTTPException(404, "任务不存在")
    return task


def _axle_to_clip(a: dict) -> dict:
    start = a.get("review_start") if a.get("review_start") is not None else a.get("start")
    end = a.get("review_end") if a.get("review_end") is not None else a.get("end")
    title = a.get("review_title") or a.get("title") or ""
    return {"start": float(start), "end": float(end), "title": str(title)}


@router.post("/{task_id}/export")
async def export_task_clips(task_id: str, payload: ExportPayload):
    task = _get_task_or_404(task_id)
    cfg = load_config(validate=False)
    tdir = _task_dir(task_id)

    source = tdir / "converted" / "video.mp4"
    if not source.exists():
        source = Path(task["video_path"])
    if not source.exists():
        raise HTTPException(404, "找不到可用于导出的视频文件")

    duration = task.get("duration")
    clips: list[dict] = []
    if payload.axle_ids is not None:
        ids = set(payload.axle_ids)
        axles = models.get_axles(task_id)
        clips = [_axle_to_clip(a) for a in axles if a.get("id") in ids]
        if not clips:
            raise HTTPException(404, "未找到指定的轴")
    elif payload.clips is not None:
        clips = [{"start": c.start, "end": c.end, "title": c.title} for c in payload.clips]
    else:
        clips = [_axle_to_clip(a) for a in models.get_axles(task_id)]

    if not clips:
        raise HTTPException(400, "当前没有可导出的切片")

    for clip in clips:
        try:
            start, end = validate_clip_range(clip["start"], clip["end"])
        except RequestError as exc:
            raise HTTPException(400, f"切片时间无效：{exc}") from exc
        if duration and end > float(duration) + 0.001:
            raise HTTPException(
                400, f"切片结束时间 {end:.2f}s 超过视频时长 {float(duration):.2f}s")
        clip["start"], clip["end"] = start, end

    accurate = payload.accurate if payload.accurate is not None else bool(cfg.export.accurate)
    out_dir = tdir / "exports"
    job_id = new_job_id()
    results = await export_clips(
        source, clips, out_dir,
        accurate=accurate,
        concurrency=int(cfg.export.concurrency),
        job_id=job_id,
    )
    await _save_exports_meta(out_dir, results)
    ok_count = sum(1 for r in results if r.get("status") == "ok")
    return {
        "task_id": task_id,
        "job_id": job_id,
        "export_dir": str(out_dir),
        "accurate": accurate,
        "files": results,
        "ok_count": ok_count,
        "failed_count": len(results) - ok_count,
    }


def _exports_meta_path(out_dir: Path) -> Path:
    return out_dir / "exports_meta.json"


def _read_meta(out_dir: Path) -> dict:
    meta_path = _exports_meta_path(out_dir)
    if not meta_path.exists():
        return {}
    try:
        data = json.loads(meta_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _atomic_write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".meta-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


async def _save_exports_meta(out_dir: Path, results: list[dict]) -> None:
    """把导出结果（含精确小数时间、成功/失败）持久化，原子写 + 加锁（R19）。"""
    async with _meta_lock:
        meta = _read_meta(out_dir)
        for r in results:
            filename = r.get("filename")
            if not filename:
                continue
            meta[filename] = {
                "title": r.get("title") or "",
                "start": r.get("start"),
                "end": r.get("end"),
                "status": r.get("status") or "",
                "error": r.get("error") or "",
                "job_id": r.get("job_id") or "",
                "accurate": bool(r.get("accurate")),
                "mode": r.get("mode") or "",
                "fallback": bool(r.get("fallback")),
            }
        await asyncio.to_thread(_atomic_write_json, _exports_meta_path(out_dir), meta)


@router.get("/{task_id}/exports")
async def list_exports(task_id: str):
    """列出导出结果：优先用元数据里的精确时间；失败项也保留（R15）。"""
    _get_task_or_404(task_id)
    base = _task_dir(task_id) / "exports"
    if not base.exists():
        return []
    meta = _read_meta(base)
    files: list[dict] = []
    seen: set[str] = set()
    for p in sorted(base.glob("*.mp4")):
        # F09：临时/未完成产物一律不出现在成功列表里
        if not p.is_file() or p.name.endswith(".part.mp4"):
            continue
        info = meta.get(p.name) or {}
        start = info.get("start")
        end = info.get("end")
        if start is None or end is None:
            m = _NAME_RE.match(p.name)
            if m:
                start = float(m.group(2))
                end = float(m.group(3))
        files.append({
            "filename": p.name,
            "start": float(start or 0),
            "end": float(end or 0),
            "title": info.get("title") or "",
            "status": info.get("status") or "ok",
            "error": info.get("error") or "",
            "job_id": info.get("job_id") or "",
            "mode": info.get("mode") or "",
            "fallback": bool(info.get("fallback")),
            "size": p.stat().st_size,
        })
        seen.add(p.name)
    # 元数据里有、但磁盘上没有的（失败项）：仍然列出，便于用户追溯
    for name, info in meta.items():
        if name in seen:
            continue
        if str(info.get("status") or "") != "failed":
            continue
        files.append({
            "filename": name,
            "start": float(info.get("start") or 0),
            "end": float(info.get("end") or 0),
            "title": info.get("title") or "",
            "status": "failed",
            "error": info.get("error") or "",
            "job_id": info.get("job_id") or "",
            "mode": "",
            "fallback": False,
            "size": 0,
        })
    files.sort(key=lambda f: (f.get("start") or 0, f.get("filename") or ""))
    return files


@router.get("/{task_id}/exports/{filename}")
async def get_export_file(task_id: str, filename: str):
    _get_task_or_404(task_id)
    base = (_task_dir(task_id) / "exports").resolve()
    path = (base / filename).resolve()
    if path.parent != base or not path.is_file():
        raise HTTPException(404, "导出文件不存在")
    return FileResponse(path, media_type="video/mp4", filename=path.name)
