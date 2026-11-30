"""打轴结果接口：列表 / 复核 / CSV 导出 / 视频预览 / 字幕。"""
from __future__ import annotations

import asyncio
import csv
import io
import json
import re
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import BaseModel

from .. import models
from ..config import load_config
from ..services.llm_schema import EDITORIAL_CATEGORIES
from ..services.ocr import OCRUnavailable, inspect_screen_text
from ..services.validation import (
    ConfigError, RequestError, validate_axle_settings, validate_reaxle_overrides,
    validate_review_bounds,
)

router = APIRouter(prefix="/api/tasks", tags=["axles"])

# Range 流式读取的分块大小（R04：不再一次性读入整个请求范围）
STREAM_CHUNK = 256 * 1024


def _task_dir(task_id: str) -> Path:
    cfg = load_config(validate=False)
    return Path(cfg.data.tasks_dir) / task_id


def _get_task_or_404(task_id: str) -> dict:
    task = models.get_task(task_id)
    if not task:
        raise HTTPException(404, "任务不存在")
    return task


def _csv_safe(value) -> str:
    """防 CSV 公式注入：以 = + - @ 开头的单元格前置单引号。"""
    s = str(value or "")
    if s[:1] in ("=", "+", "-", "@"):
        return "'" + s
    return s


@router.get("/{task_id}/axles")
async def get_axles(task_id: str):
    _get_task_or_404(task_id)
    return models.get_axles(task_id)


class ReviewPayload(BaseModel):
    start: float | None = None
    end: float | None = None
    title: str | None = None


class ReaxlePayload(BaseModel):
    target_min_seconds: float | None = None
    target_max_seconds: float | None = None
    fine_mode: bool = False


@router.post("/{task_id}/reaxle")
async def reaxle_task(task_id: str, payload: ReaxlePayload):
    """任务完成后重新打轴：复用 ASR 结果（不重复计费），可改目标时长。"""
    task = _get_task_or_404(task_id)
    if task.get("status") in ("running", "pending"):
        raise HTTPException(400, "任务正在运行中，请等待完成后再重新打轴")
    try:
        overrides = validate_reaxle_overrides(payload.model_dump())
    except RequestError as exc:
        raise HTTPException(400, str(exc)) from exc

    # F08：只验补丁会放过"99999 < 当前 3600"这类矛盾；必须合并当前完整配置再验
    cfg = load_config(validate=False)
    merged = dict(cfg.axle)
    for key in ("target_min_seconds", "target_max_seconds"):
        if key in overrides:
            merged[key] = overrides[key]
    if overrides.get("fine_mode"):
        merged["window_seconds"] = max(120, int(merged.get("window_seconds", 600)) // 2)
        merged["overlap_seconds"] = max(30, int(merged.get("overlap_seconds", 60)) // 2)
    try:
        validate_axle_settings(merged)
    except ConfigError as exc:
        raise HTTPException(400, str(exc)) from exc

    from ..workers.task_runner import start_reaxle
    if not start_reaxle(task_id, overrides):
        # 并发请求只有一个能真正启动（R03）
        raise HTTPException(409, "已有重新打轴任务在进行中，请稍后再试")
    return {"ok": True}


@router.put("/{task_id}/axles/{axle_id}/review")
async def review_axle(task_id: str, axle_id: int, payload: ReviewPayload):
    """复核：合并数据库里的有效值后再校验，不存在的轴返回 404（R02）。"""
    task = _get_task_or_404(task_id)
    axle = models.get_axle(task_id, axle_id)
    if not axle:
        raise HTTPException(404, "轴不存在")

    cur_start = axle.get("review_start")
    cur_end = axle.get("review_end")
    if cur_start is None:
        cur_start = axle.get("start")
    if cur_end is None:
        cur_end = axle.get("end")

    new_start = payload.start if payload.start is not None else cur_start
    new_end = payload.end if payload.end is not None else cur_end
    try:
        start, end = validate_review_bounds(new_start, new_end, task.get("duration"))
    except RequestError as exc:
        raise HTTPException(400, str(exc)) from exc

    fields: dict = {}
    if payload.start is not None:
        fields["review_start"] = start
    if payload.end is not None:
        fields["review_end"] = end
    if payload.title is not None:
        fields["review_title"] = payload.title
    if not fields:
        return {"ok": True, "start": start, "end": end}
    if not models.update_axle_review(task_id, axle_id, **fields):
        raise HTTPException(404, "轴不存在")
    return {"ok": True, "start": start, "end": end}


@router.post("/{task_id}/axles/{axle_id}/ocr")
async def inspect_axle_text(task_id: str, axle_id: int):
    task = _get_task_or_404(task_id)
    axle = models.get_axle(task_id, axle_id)
    if not axle:
        raise HTTPException(404, "轴不存在")
    source = Path(task["video_path"])
    if not source.is_file():
        raise HTTPException(404, "原视频不可用")
    candidate_start = axle["review_start"] if axle["review_start"] is not None else axle["start"]
    candidate_end = axle["review_end"] if axle["review_end"] is not None else axle["end"]
    try:
        start, end = validate_review_bounds(candidate_start, candidate_end, task.get("duration"))
        result = await asyncio.wait_for(inspect_screen_text(
            source, start, end,
            lambda: (models.get_axle(task_id, axle_id) or {}).get("screen_text", {})), timeout=195)
    except RequestError as exc:
        raise HTTPException(400, str(exc)) from exc
    except OCRUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"[ocr] {type(exc).__name__}: {exc}")
        raise HTTPException(502, "画面识别失败，请检查本地 OCR 与原视频") from exc
    if not models.save_screen_text(task_id, axle_id, result):
        raise HTTPException(409, "轴区间已经更新，请重新识别")
    return result


@router.post("/{task_id}/subtitle/rebuild")
async def rebuild_subtitle(task_id: str):
    """用已有 ASR 缓存重新生成 SRT（不调用 LLM，R21）。"""
    task = _get_task_or_404(task_id)
    from ..services.asr import write_srt_atomic
    from ..services.text_convert import to_simplified

    asr_path = _task_dir(task_id) / "asr.json"
    if not asr_path.exists():
        raise HTTPException(404, "该任务没有 ASR 缓存，无法重建字幕")
    try:
        segments = json.loads(await asyncio.to_thread(asr_path.read_text, encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise HTTPException(500, f"ASR 缓存读取失败: {exc}") from exc
    if not segments:
        raise HTTPException(400, "ASR 缓存为空")
    cfg = load_config(validate=False)
    if bool(getattr(cfg.asr, "simplified_chinese", True)):
        segments = [{**s, "text": to_simplified(str(s.get("text") or ""))} for s in segments]
    try:
        path = await asyncio.to_thread(write_srt_atomic, Path(task["video_path"]), segments)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(500, f"字幕写入失败: {exc}") from exc
    from ..workers.task_runner import _segments_digest
    models.update_task(task_id, srt_path=str(path), srt_version=_segments_digest(segments))
    return {"ok": True, "path": str(path)}


@router.get("/{task_id}/subtitle")
async def get_subtitle(task_id: str):
    """返回 SRT 字幕文件内容与路径（供 WebUI 字幕页展示/下载）。"""
    task = _get_task_or_404(task_id)
    srt_path = task.get("srt_path")
    if not srt_path:
        raise HTTPException(404, "该任务尚未生成字幕文件（需完成 ASR 转写）")
    path = Path(srt_path)
    if not path.exists():
        raise HTTPException(404, f"字幕文件不存在: {srt_path}")
    content = await asyncio.to_thread(path.read_text, encoding="utf-8-sig")
    return {"path": str(path), "content": content}


@router.get("/{task_id}/axles.csv")
async def export_axles_csv(task_id: str, editorial: bool = False):
    """导出轴清单 CSV（BOM 让 Excel 正确识别 UTF-8）。"""
    _get_task_or_404(task_id)
    axles = models.get_axles(task_id)
    buf = io.StringIO()
    writer = csv.writer(buf)
    headers = ["序号", "开始(秒)", "结束(秒)", "时长(秒)", "标题", "推荐理由", "评分"]
    if editorial:
        headers += ["梗概", "剪辑看点", "类型", "关键词"]
    writer.writerow(headers)
    for i, a in enumerate(axles, 1):
        start = a.get("review_start") if a.get("review_start") is not None else a.get("start")
        end = a.get("review_end") if a.get("review_end") is not None else a.get("end")
        row = [
            i, start, end, round(float(end) - float(start), 1),
            _csv_safe(a.get("review_title") or a.get("title") or ""),
            _csv_safe(a.get("reason") or ""),
            a.get("score") or 0,
        ]
        if editorial:
            info = a["editorial"]
            row += [_csv_safe(info.get("summary")), _csv_safe(info.get("hook")),
                    EDITORIAL_CATEGORIES.get(info.get("category"), ""),
                    _csv_safe("、".join(info.get("tags") or []))]
        writer.writerow(row)
    data = "\ufeff" + buf.getvalue()
    return Response(
        content=data.encode("utf-8"), media_type="text/csv",
        headers={"Content-Disposition": f"attachment; filename=axles_{task_id}.csv"},
    )


def _parse_range(range_header: str, file_size: int) -> tuple[int, int] | None:
    """解析 Range 头。返回 (start, end) 闭区间；不可满足返回 None。"""
    match = re.match(r"bytes=(\d*)-(\d*)", (range_header or "").strip())
    if not match:
        return None
    start_s, end_s = match.groups()
    if start_s == "" and end_s:
        suffix = int(end_s)
        if suffix <= 0:
            return None
        start = max(0, file_size - suffix)
        end = file_size - 1
    else:
        start = int(start_s) if start_s else 0
        end = int(end_s) if end_s else file_size - 1
    end = min(end, file_size - 1)
    if start > end or start >= file_size:
        return None
    return start, end


async def _iter_range(path: Path, start: int, end: int):
    """按块异步读取文件区间（R04：内存不随文件余量增长）。"""
    remaining = end - start + 1
    with open(path, "rb") as f:
        f.seek(start)
        while remaining > 0:
            want = min(STREAM_CHUNK, remaining)
            chunk = await asyncio.to_thread(f.read, want)
            if not chunk:
                break
            remaining -= len(chunk)
            yield chunk


def _range_response(path: Path, request: Request, media_type: str):
    """支持 HTTP Range 的视频响应（分块流式，不整段读入内存）。"""
    file_size = path.stat().st_size
    range_header = request.headers.get("range")
    if not range_header:
        return FileResponse(path, media_type=media_type,
                            headers={"Accept-Ranges": "bytes"})
    parsed = _parse_range(range_header, file_size)
    if parsed is None:
        return Response(status_code=416,
                        headers={"Content-Range": f"bytes */{file_size}"})
    start, end = parsed
    headers = {
        "Content-Range": f"bytes {start}-{end}/{file_size}",
        "Accept-Ranges": "bytes",
        "Content-Length": str(end - start + 1),
    }
    return StreamingResponse(_iter_range(path, start, end), status_code=206,
                             media_type=media_type, headers=headers)


@router.get("/{task_id}/video")
async def get_video(task_id: str, request: Request):
    _get_task_or_404(task_id)
    path = _task_dir(task_id) / "converted" / "video.mp4"
    if not path.exists():
        task = models.get_task(task_id)
        src = Path(task["video_path"]) if task and task.get("video_path") else None
        if src and src.exists() and src.suffix.lower() == ".mp4":
            path = src
    if not path.exists():
        raise HTTPException(404, "视频不可用")
    return _range_response(path, request, "video/mp4")
