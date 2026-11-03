"""视频切片导出模块。

使用 FFmpeg 按起止时间裁剪：
- 快速模式（默认）：-c copy 无损流复制，速度快；起点对齐到关键帧，
  可能比指定时间略早；copy 失败会自动退回重编码，并在结果里说明。
- 精切模式：重新编码，起点更准确，但速度慢、体积可能变化。

R19：每次导出带 job_id 与唯一文件名，先写临时文件、成功后再改名，
并发导出不会互相覆盖，也不会留下“半截文件被当成成品列出”。
"""
from __future__ import annotations

import asyncio
import os
import uuid
from pathlib import Path
from typing import Any

from .ffmpeg_utils import ffmpeg_bin, run_async


def new_job_id() -> str:
    return uuid.uuid4().hex[:8]


def build_clip_filename(index: int, start: float, end: float, job_id: str = "") -> str:
    """统一使用 ASCII 文件名；带两位小数与 job_id，避免同名竞争（R19）。"""
    suffix = f"_{job_id}" if job_id else ""
    return f"clip_{index:03d}_{float(start):.2f}s_{float(end):.2f}s{suffix}.mp4"


STAGING_DIR = ".staging"


def staging_dir(out_dir: Path) -> Path:
    """未完成产物放在独立目录，成品扫描永远不会看到它（F09）。"""
    path = Path(out_dir) / STAGING_DIR
    path.mkdir(parents=True, exist_ok=True)
    return path


def _temp_path(out_path: Path) -> Path:
    """临时文件保留 .mp4 后缀（FFmpeg 按扩展名选封装器），但放在 .staging 下。"""
    return staging_dir(out_path.parent) / (out_path.stem + "." + uuid.uuid4().hex[:6] + ".part.mp4")


async def export_clip(video_path: str | Path, start: float, end: float,
                      out_path: str | Path, accurate: bool = False) -> dict:
    """导出单个切片。返回 {"path", "mode": accurate|copy, "fallback": bool}。"""
    start = float(start)
    end = float(end)
    duration = max(0.1, end - start)
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = _temp_path(out_path)

    def _encode_cmd() -> list[str]:
        return [
            ffmpeg_bin(), "-y",
            "-ss", str(start), "-i", str(video_path),
            "-t", str(duration),
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
            "-c:a", "aac", "-b:a", "128k",
            "-movflags", "+faststart",
            str(tmp_path),
        ]

    mode = "accurate" if accurate else "copy"
    fallback = False
    try:
        if accurate:
            await run_async(_encode_cmd(), timeout=7200)
        else:
            cmd_copy = [
                ffmpeg_bin(), "-y",
                "-ss", str(start), "-i", str(video_path),
                "-t", str(duration),
                "-c", "copy", "-movflags", "+faststart",
                str(tmp_path),
            ]
            try:
                await run_async(cmd_copy, timeout=7200)
            except RuntimeError:
                # 源编码无法直接 copy 时退回重编码
                mode = "copy→transcode"
                fallback = True
                await run_async(_encode_cmd(), timeout=7200)
        if not tmp_path.exists() or tmp_path.stat().st_size <= 0:
            raise RuntimeError("FFmpeg 未产出有效文件")
        # 原子发布：只有完整文件才会出现在成品目录
        os.replace(tmp_path, out_path)
        return {"path": str(out_path), "mode": mode, "fallback": fallback}
    finally:
        if tmp_path.exists() and not out_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


async def export_clips(video_path: str | Path, clips: list[dict[str, Any]],
                       out_dir: str | Path, accurate: bool = False,
                       concurrency: int = 1, job_id: str | None = None) -> list[dict[str, Any]]:
    """批量导出切片。单个切片失败不影响其他切片，返回每项结果与错误信息。"""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    job = job_id or new_job_id()
    sem = asyncio.Semaphore(max(1, int(concurrency)))

    async def one(index: int, clip: dict[str, Any]) -> dict[str, Any]:
        start = float(clip["start"])
        end = float(clip["end"])
        title = str(clip.get("title") or "")
        base = {
            "job_id": job,
            "index": index + 1,
            "start": round(start, 2),
            "end": round(end, 2),
            "title": title,
            "accurate": bool(accurate),
        }
        if end <= start + 0.05:
            return {**base, "status": "failed", "error": "结束时间必须大于开始时间"}

        filename = build_clip_filename(index + 1, start, end, job)
        out_path = out_dir / filename
        try:
            async with sem:
                info = await export_clip(video_path, start, end, out_path, accurate=accurate)
        except Exception as exc:  # noqa: BLE001
            return {**base, "filename": filename, "status": "failed", "error": str(exc)}
        return {
            **base,
            "filename": filename,
            "path": str(out_path),
            "status": "ok",
            "error": "",
            "mode": info.get("mode", ""),
            "fallback": bool(info.get("fallback")),
        }

    results = await asyncio.gather(*(one(i, c) for i, c in enumerate(clips)))
    return list(results)
