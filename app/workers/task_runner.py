"""后台任务主流程（ADR-0006 + 本轮 S2/S3 修复）。

ffprobe → 音频分块（源媒体坐标清单）→ ASR（缓存/覆盖率）→ 自动打轴（编号字幕+
token 预算+输出校验）→ 弹幕峰值 → 保存 → 完成/部分完成。

可靠性要点：
- R03：按 task_id 单飞，回调只移除自己那一份，不会把新任务从字典里误删
- R05：ASR / LLM 的部分失败进覆盖率，状态落成 partial，不伪装成完整完成
- R07：分块偏移用 audio_manifest.json 的源媒体坐标
- R21：字幕生成抽成共享步骤，重打轴也会刷新 SRT（不重复调用 LLM）
- E02：任务启动时持久化配置快照与阶段，重启后可判断历史配置
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import traceback
from pathlib import Path
from types import SimpleNamespace

from ..config import config_snapshot, load_config
from ..models import (
    get_task, save_axles, transition_task, update_task,
)
from ..services import ffmpeg_utils as ff
from ..services.ai_client import AIClient
from ..services.asr import transcribe_chunks, write_srt_atomic
from ..services.axle import build_axles
from ..services.coverage import combine as combine_coverage
from ..services.coverage import is_partial, summarize
from ..services.text_convert import to_simplified

_background_tasks: dict[str, asyncio.Task] = {}
# 全局任务并发上限：批量创建（最多 20 个）时避免同时打满 CPU / 内存；
# GPU 由 gpu_stage 的阶段锁单独串行，不在这里重复限制。
_task_slots = asyncio.Semaphore(4)

TERMINAL_STATUSES = ("done", "failed", "partial")


# ---------------- 后台任务登记（R03） ----------------

def _forget(task_id: str, task: asyncio.Task) -> None:
    """只移除“自己”那一份，避免旧任务的回调删掉新任务。

    另外兜住“协程还没开始跑就被取消”的情况：此时 try/except 里的收尾逻辑
    根本没机会执行，任务会永远卡在 running，所以在这里补一次状态修正。
    """
    if _background_tasks.get(task_id) is task:
        _background_tasks.pop(task_id, None)
    if task.cancelled():
        try:
            current = get_task(task_id)
        except Exception:  # noqa: BLE001
            return
        if current and current.get("status") in ("running", "pending"):
            try:
                update_task(task_id, status="failed", stage="cancelled",
                            message="任务被取消")
            except Exception:  # noqa: BLE001
                pass


def _register(task_id: str, task: asyncio.Task) -> bool:
    existing = _background_tasks.get(task_id)
    if existing is not None and not existing.done():
        return False
    _background_tasks[task_id] = task
    task.add_done_callback(lambda t, tid=task_id: _forget(tid, t))
    return True


def is_running(task_id: str) -> bool:
    task = _background_tasks.get(task_id)
    return task is not None and not task.done()


def start_task(task_id: str) -> bool:
    """在事件循环中启动后台任务。返回是否真的启动了（同一任务不支持并发）。"""
    if is_running(task_id):
        return False
    task = asyncio.create_task(run_task(task_id))
    if not _register(task_id, task):
        task.cancel()
        return False
    return True


def cancel_task(task_id: str) -> bool:
    """取消指定任务在飞的后台协程（删除任务时调用）。返回是否真的取消了。"""
    task = _background_tasks.get(task_id)
    if task and not task.done():
        task.cancel()
        return True
    return False


def _task_dir(cfg, task_id: str) -> Path:
    return Path(cfg.data.tasks_dir) / task_id


# ---------------- 公共步骤 ----------------

def _segments_digest(segments: list[dict]) -> str:
    payload = json.dumps([[round(float(s["start"]), 2), round(float(s["end"]), 2),
                           str(s.get("text") or "")] for s in segments],
                         ensure_ascii=False)
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()[:16]


async def _ensure_srt(task_id: str, task: dict, video_path: Path,
                      segments: list[dict]) -> Path | None:
    """字幕生成共享步骤（R21）：内容变了就重写，没变就不动。"""
    digest = _segments_digest(segments)
    if task.get("srt_path") and task.get("srt_version") == digest:
        existing = Path(task["srt_path"])
        if existing.exists():
            return existing
    try:
        srt_path = await asyncio.to_thread(write_srt_atomic, video_path, segments)
        update_task(task_id, srt_path=str(srt_path), srt_version=digest)
        return srt_path
    except Exception as exc:  # noqa: BLE001
        print(f"[srt] 字幕文件保存失败（不影响打轴）: {exc}")
        return None


async def _annotate_danmaku(task_id: str, task: dict, full_axles: list[dict]) -> None:
    """任务关联弹幕时解析弹幕并标注各轴弹幕高峰（失败不影响打轴）。"""
    if not task.get("danmaku_path"):
        return
    try:
        from ..services.danmaku import parse_danmaku, peaks_in_range
        dms = await asyncio.to_thread(
            parse_danmaku, task["danmaku_path"],
            float(task.get("offset_seconds") or 0))
        for a in full_axles:
            a["danmaku_peaks"] = peaks_in_range(dms, a["start"], a["end"])
        if dms:
            update_task(task_id, progress=80,
                        message=f"弹幕解析完成（{len(dms)} 条），已标注各轴弹幕高峰（轴内峰值）")
    except Exception as exc:  # noqa: BLE001
        print(f"[danmaku] 弹幕高峰计算失败（不影响打轴）: {exc}")


def _finalize_status(task_id: str, coverage: dict, axle_count: int,
                     prefix: str = "") -> str:
    """按覆盖率决定最终状态：partial 必须说出来，不能伪装完整完成。"""
    partial = is_partial(coverage or {})
    summary = summarize(coverage or {})
    if partial:
        message = (prefix + "部分完成：" + summary +
                   f"；已产出 {axle_count} 个轴，缺失区间可在覆盖率里查看").strip("：")
        update_task(task_id, status="partial", progress=100, message=message,
                    coverage=coverage, stage="finished")
        return "partial"
    message = (prefix + f"打轴完成，共 {axle_count} 个轴").strip("：")
    if summary:
        message += "（" + summary + "）"
    update_task(task_id, status="done", progress=100, message=message,
                coverage=coverage, stage="finished")
    return "done"


# ---------------- 主流程 ----------------

async def run_task(task_id: str) -> None:
    cfg = load_config()
    task = get_task(task_id)
    if not task:
        return
    async with _task_slots:
        await _run_task(task_id, cfg, task)


async def _run_task(task_id: str, cfg, task) -> None:
    ai_client: AIClient | None = None
    try:
        video_path = Path(task["video_path"])
        if not video_path.exists():
            raise FileNotFoundError(f"视频文件不存在: {video_path}")

        tdir = _task_dir(cfg, task_id)
        chunks_dir = tdir / "audio" / "chunks"
        converted_dir = tdir / "converted"
        chunks_dir.mkdir(parents=True, exist_ok=True)
        converted_dir.mkdir(parents=True, exist_ok=True)

        # 0. 配置快照 + 阶段（E02）
        update_task(task_id, status="running", progress=5, stage="preflight",
                    message="读取视频信息…",
                    config_snapshot=config_snapshot(cfg))

        # 1. 视频信息
        info = await ff.ffprobe_info(video_path)
        duration = float(info["duration"] or 0)
        if duration <= 0:
            raise ValueError(f"无法读取视频时长: {video_path}")
        update_task(task_id, duration=duration)
        if not info.get("audio_codec"):
            raise ValueError("视频无音轨，无法自动打轴（打轴依赖语音内容）")

        # 2. 音频分块（带源媒体坐标清单）+ 预览转封装
        update_task(task_id, progress=10, stage="audio",
                    message="提取音频 / 准备预览视频…")
        skip_convert = (
            video_path.suffix.lower() == ".mp4"
            and info["video_codec"] in ("h264", "vp9", "av1")
            and info["audio_codec"] in ("aac", "mp3", "opus", "")
        )
        manifest_task = ff.extract_audio_chunks(video_path, chunks_dir,
                                                int(cfg.asr.chunk_seconds))
        convert_task = (asyncio.sleep(0) if skip_convert
                        else ff.convert_to_mp4(video_path, converted_dir / "video.mp4"))
        manifest, convert_report = await asyncio.gather(manifest_task, convert_task)
        if convert_report and isinstance(convert_report, dict):
            print(f"[convert] 预览视频: {convert_report.get('mode')} "
                  f"（{convert_report.get('reason')}）")

        # 3. ASR（asr.json 缓存复用；覆盖率一并缓存，避免重算丢失“哪块失败”）
        ai_client = AIClient(cfg)
        asr_path = tdir / "asr.json"
        coverage_path = tdir / "asr_coverage.json"
        asr_segments = None
        asr_coverage: dict = {}
        if asr_path.exists():
            try:
                raw = await asyncio.to_thread(asr_path.read_text, encoding="utf-8")
                asr_segments = json.loads(raw)
                if coverage_path.exists():
                    asr_coverage = json.loads(await asyncio.to_thread(
                        coverage_path.read_text, encoding="utf-8"))
                update_task(task_id, progress=50,
                            message=f"ASR 复用缓存，共 {len(asr_segments)} 句")
            except Exception:  # noqa: BLE001
                asr_segments = None
        if not asr_segments:
            update_task(task_id, progress=30, stage="asr", message="ASR 语音转写中…")
            engine = str(getattr(cfg.asr, "engine", "local") or "local")
            if engine == "api":
                asr_segments, asr_coverage = await transcribe_chunks(
                    ai_client, chunks_dir, manifest, str(cfg.asr.language or ""))
            else:
                from ..services.local_asr import transcribe_chunks_local
                asr_segments, asr_coverage = await transcribe_chunks_local(
                    chunks_dir, cfg, manifest, task_id=task_id)
            await asyncio.to_thread(
                asr_path.write_text,
                json.dumps(asr_segments, ensure_ascii=False, indent=2),
                encoding="utf-8")
            await asyncio.to_thread(
                coverage_path.write_text,
                json.dumps(asr_coverage, ensure_ascii=False, indent=2),
                encoding="utf-8")
            update_task(task_id, progress=50,
                        message=f"ASR 完成，共 {len(asr_segments)} 句")
        if not asr_segments:
            raise ValueError("ASR 转写结果为空，无法打轴")

        # 3.4 繁→简统一
        if bool(getattr(cfg.asr, "simplified_chinese", True)):
            asr_segments = [
                {**s, "text": to_simplified(str(s.get("text") or ""))}
                for s in asr_segments
            ]

        # 3.5 字幕（共享步骤，重打轴也会复用同一逻辑）
        await _ensure_srt(task_id, get_task(task_id) or task, video_path, asr_segments)

        # 4. 自动打轴
        update_task(task_id, progress=55, stage="llm",
                    message="LLM 分析字幕、寻找内容点并打轴…")
        axles, meta = await build_axles(
            ai_client, video_path, asr_segments, cfg.axle,
            task_id=task_id,
            gpu_serial=bool(cfg.inference.gpu_serial),
            text_concurrency=int(cfg.inference.text_concurrency))
        full_axles = [
            {"task_id": task_id, "axle_index": i, **a}
            for i, a in enumerate(axles)
        ]

        # 4.5 弹幕高峰标注
        await _annotate_danmaku(task_id, get_task(task_id) or task, full_axles)

        save_axles(task_id, full_axles)

        coverage = combine_coverage({
            "asr": asr_coverage or {},
            "llm": meta.get("coverage") or {},
        })
        if meta.get("warnings"):
            coverage["warnings"] = meta["warnings"][:50]
        coverage["conversion"] = convert_report if isinstance(convert_report, dict) else {}
        _finalize_status(task_id, coverage, len(full_axles))
        update_task(task_id, stage="finished")
    except asyncio.CancelledError:
        update_task(task_id, status="failed", message="任务被取消", stage="cancelled")
        raise
    except Exception as exc:  # noqa: BLE001
        traceback.print_exc()
        update_task(task_id, status="failed", stage="failed",
                    message=f"{type(exc).__name__}: {exc}")
    finally:
        if ai_client is not None:
            try:
                await ai_client.close()
            except Exception:  # noqa: BLE001
                pass


# ---------------- 重新打轴（复用 ASR，不重复计费） ----------------

def start_reaxle(task_id: str, overrides: dict | None = None) -> bool:
    """启动重新打轴（R03：原子占位 + 单飞）。返回是否真的启动。"""
    if is_running(task_id):
        return False
    task = asyncio.create_task(run_reaxle(task_id, overrides))
    if not _register(task_id, task):
        task.cancel()
        return False
    # 只有一个请求能把任务从终态抢到 running
    claimed = transition_task(
        task_id, list(TERMINAL_STATUSES), "running",
        message="重新打轴排队中…（复用 ASR 结果）", progress=55, stage="queued")
    if not claimed:
        task.cancel()
        _background_tasks.pop(task_id, None)
        return False
    return True


async def run_reaxle(task_id: str, overrides: dict | None = None) -> None:
    """复用 asr.json 缓存重新打轴；可覆盖目标时长，可选精细分窗模式。"""
    cfg = load_config()
    task = get_task(task_id)
    if not task:
        return
    async with _task_slots:
        await _run_reaxle(task_id, cfg, task, overrides)


async def _run_reaxle(task_id: str, cfg, task, overrides: dict | None = None) -> None:
    ai_client: AIClient | None = None
    try:
        tdir = _task_dir(cfg, task_id)
        asr_path = tdir / "asr.json"
        if not asr_path.exists():
            raise FileNotFoundError("该任务没有 ASR 缓存（asr.json），无法重新打轴")
        raw = await asyncio.to_thread(asr_path.read_text, encoding="utf-8")
        asr_segments = json.loads(raw)
        if not asr_segments:
            raise ValueError("ASR 缓存为空，无法重新打轴")
        if bool(getattr(cfg.asr, "simplified_chinese", True)):
            asr_segments = [
                {**s, "text": to_simplified(str(s.get("text") or ""))}
                for s in asr_segments
            ]
        video_path = Path(task["video_path"])
        if not video_path.exists():
            raise FileNotFoundError(f"视频文件不存在: {video_path}")

        overrides = {k: v for k, v in (overrides or {}).items() if v is not None}
        fine_mode = bool(overrides.pop("fine_mode", False))
        axle_kwargs = dict(cfg.axle)
        axle_kwargs.update(overrides)
        if fine_mode:
            axle_kwargs["window_seconds"] = max(
                120, int(axle_kwargs.get("window_seconds", 600)) // 2)
            axle_kwargs["overlap_seconds"] = max(
                30, int(axle_kwargs.get("overlap_seconds", 60)) // 2)
        axle_cfg = SimpleNamespace(**axle_kwargs)

        update_task(task_id, status="running", progress=60, stage="llm",
                    message="重新打轴中（复用 ASR 结果，不重复计费）…",
                    config_snapshot=config_snapshot(cfg))

        # R21：重打轴也刷新字幕（不调用 LLM，只重写 SRT）
        await _ensure_srt(task_id, get_task(task_id) or task, video_path, asr_segments)

        ai_client = AIClient(cfg)
        axles, meta = await build_axles(
            ai_client, video_path, asr_segments, axle_cfg,
            task_id=task_id,
            gpu_serial=bool(cfg.inference.gpu_serial),
            text_concurrency=int(cfg.inference.text_concurrency))
        full_axles = [
            {"task_id": task_id, "axle_index": i, **a}
            for i, a in enumerate(axles)
        ]
        await _annotate_danmaku(task_id, get_task(task_id) or task, full_axles)
        save_axles(task_id, full_axles)

        coverage_path = tdir / "asr_coverage.json"
        asr_coverage: dict = {}
        if coverage_path.exists():
            try:
                asr_coverage = json.loads(await asyncio.to_thread(
                    coverage_path.read_text, encoding="utf-8"))
            except Exception:  # noqa: BLE001
                asr_coverage = {}
        coverage = combine_coverage({
            "asr": asr_coverage,
            "llm": meta.get("coverage") or {},
        })
        if meta.get("warnings"):
            coverage["warnings"] = meta["warnings"][:50]
        _finalize_status(task_id, coverage, len(full_axles), prefix="重新打轴：")
        update_task(task_id, stage="finished")
    except asyncio.CancelledError:
        update_task(task_id, status="failed", message="重新打轴被取消", stage="cancelled")
        raise
    except Exception as exc:  # noqa: BLE001
        traceback.print_exc()
        update_task(task_id, status="failed", stage="failed",
                    message=f"重新打轴失败: {type(exc).__name__}: {exc}")
    finally:
        if ai_client is not None:
            try:
                await ai_client.close()
            except Exception:  # noqa: BLE001
                pass
