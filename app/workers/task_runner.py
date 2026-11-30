"""后台任务主流程（ADR-0006 + F01/F02/F05/F06）。

ffprobe → 音频分块（源媒体坐标清单）→ ASR（身份校验 + 覆盖率）→ 自动打轴
（块级账本 + 结构化证据）→ 弹幕峰值 → 保存 → complete / partial / failed。

可靠性约定：
- F01：覆盖率只有一条链 StageCoverage → TaskCoverage → DB/API/页面，不再二次拼装；
- F02：模型协议无效或输出截断记为失败，合法空结果才是成功；
- F05：文本模型驻留由运行时适配器管理，卸载失败会阻塞下一个冲突阶段；
- F06：素材/转写/分析各有身份，缓存只在身份一致时复用；块级账本只复用干净成功的块；
- R03：按 task_id 单飞，回调只移除自己那一份。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import traceback
from pathlib import Path
from types import SimpleNamespace

from .. import __version__
from ..config import config_snapshot, load_config
from ..models import get_task, save_axles, transition_task, update_task
from ..services import ffmpeg_utils as ff
from ..services.ai_client import AIClient
from ..services.asr import transcribe_chunks, write_srt_atomic
from ..services.axle import PROMPT_VERSION, build_axles
from ..services.coverage import (
    StageCoverage,
    TaskCoverage,
    build_asr_coverage,
    combine,
)
from ..services.identity import (
    BlockLedger,
    asr_identity,
    atomic_write_json,
    llm_identity,
    read_json,
    source_identity,
)
from ..services.local_runtime import build_runtime
from ..services.text_convert import to_simplified

_background_tasks: dict[str, asyncio.Task] = {}
_preview_tasks: dict[str, asyncio.Task] = {}
_task_slots = asyncio.Semaphore(4)
_preview_slots = asyncio.Semaphore(1)

TERMINAL_STATUSES = ("done", "failed", "partial")


# ---------------- 后台任务登记（R03） ----------------

def _forget(task_id: str, task: asyncio.Task) -> None:
    """只移除"自己"那一份；协程未启动就被取消时补一次状态修正。"""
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
    if is_running(task_id):
        return False
    task = asyncio.create_task(run_task(task_id))
    if not _register(task_id, task):
        task.cancel()
        return False
    return True


def cancel_task(task_id: str) -> bool:
    active = [task for tasks in (_background_tasks, _preview_tasks)
              if (task := tasks.get(task_id)) is not None and not task.done()]
    for task in active:
        task.cancel()
    return bool(active)


async def stop_task(task_id: str) -> None:
    active = [task for tasks in (_background_tasks, _preview_tasks)
              if (task := tasks.get(task_id)) is not None and not task.done()]
    if active:
        cancel_task(task_id)
        await asyncio.gather(*active, return_exceptions=True)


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


def _finalize_status(task_id: str, coverage, axle_count: int,
                     prefix: str = "") -> str:
    """按 TaskCoverage 落最终状态：只有完整覆盖才允许 done（F01）。"""
    if not isinstance(coverage, TaskCoverage):
        coverage = TaskCoverage.from_dict(coverage)
    summary = coverage.summary()
    if not coverage.known:
        message = (prefix + "完成但覆盖率未知：" + (summary or "缺少覆盖率记录") +
                   f"；已产出 {axle_count} 个轴").strip("：")
        update_task(task_id, status="partial", progress=100, message=message,
                    coverage=coverage.to_dict(), stage="finished")
        return "partial"
    if coverage.partial:
        message = (prefix + "部分完成：" + summary +
                   f"；已产出 {axle_count} 个轴，缺失区间见覆盖率").strip("：")
        update_task(task_id, status="partial", progress=100, message=message,
                    coverage=coverage.to_dict(), stage="finished")
        return "partial"
    message = (prefix + f"打轴完成，共 {axle_count} 个轴").strip("：")
    if summary:
        message += "（" + summary + "）"
    update_task(task_id, status="done", progress=100, message=message,
                coverage=coverage.to_dict(), stage="finished")
    return "done"


def _asr_cache_incomplete(stage) -> bool:
    """V04：缓存里有失败/未处理块就不能直接复用，先补跑。"""
    return bool(stage and (getattr(stage, "failed", None) or getattr(stage, "pending", None)))


def _load_asr_cache(tdir: Path, expected_digest: str) -> tuple[list[dict] | None, StageCoverage | None]:
    """ASR 缓存必须身份一致才复用（F06）。"""
    meta = read_json(tdir / "asr_meta.json")
    segments = read_json(tdir / "asr.json")
    if not isinstance(meta, dict) or not isinstance(segments, list) or not segments:
        return None, None
    if meta.get("digest") != expected_digest:
        print("[asr] 转写缓存身份不一致，重新转写")
        return None, None
    covered = read_json(tdir / "asr_coverage.json")
    stage = StageCoverage.from_dict(covered) if isinstance(covered, dict) else None
    return segments, stage


def _save_asr_cache(tdir: Path, segments: list[dict], stage: StageCoverage,
                    meta: dict) -> None:
    atomic_write_json(tdir / "asr.json", segments)
    atomic_write_json(tdir / "asr_coverage.json", stage.to_dict())
    atomic_write_json(tdir / "asr_meta.json", meta)


# ---------------- 主流程 ----------------

async def _prepare_preview(video_path: Path, output: Path, info: dict) -> None:
    async with _preview_slots:
        try:
            report = await ff.convert_to_mp4(video_path, output, info=info)
            print(f"[convert] 预览视频: {report['mode']}（{report['reason']}）")
        except (OSError, RuntimeError, ValueError) as exc:
            print(f"[convert] 预览视频准备失败: {exc}")


def _start_preview(task_id: str, video_path: Path, output: Path, info: dict) -> None:
    existing = _preview_tasks.get(task_id)
    if existing and not existing.done():
        return
    preview = asyncio.create_task(_prepare_preview(video_path, output, info))
    _preview_tasks[task_id] = preview

    def forget(completed: asyncio.Task) -> None:
        if _preview_tasks.get(task_id) is completed:
            _preview_tasks.pop(task_id, None)

    preview.add_done_callback(forget)

async def run_task(task_id: str) -> None:
    cfg = load_config()
    task = get_task(task_id)
    if not task:
        return
    async with _task_slots:
        await _run_task(task_id, cfg, task)


async def _run_task(task_id: str, cfg, task) -> None:
    ai_client: AIClient | None = None
    runtime = None
    try:
        video_path = Path(task["video_path"])
        if not video_path.exists():
            raise FileNotFoundError(f"视频文件不存在: {video_path}")

        tdir = _task_dir(cfg, task_id)
        chunks_dir = tdir / "audio" / "chunks"
        converted_dir = tdir / "converted"
        chunks_dir.mkdir(parents=True, exist_ok=True)
        converted_dir.mkdir(parents=True, exist_ok=True)

        update_task(task_id, status="running", progress=5, stage="preflight",
                    message="读取视频信息…", config_snapshot=config_snapshot(cfg))

        info = await ff.ffprobe_info(video_path)
        duration = float(info["duration"] or 0)
        if duration <= 0:
            raise ValueError(f"无法读取视频时长: {video_path}")
        update_task(task_id, duration=duration)
        if not info.get("audio_codec"):
            raise ValueError("视频无音轨，无法自动打轴（打轴依赖语音内容）")

        source = await asyncio.to_thread(source_identity, video_path)
        update_task(task_id, progress=10, stage="audio",
                    message="提取音频 / 准备预览视频…")
        skip_convert = (
            video_path.suffix.lower() == ".mp4"
            and info["video_codec"] in ("h264", "vp9", "av1")
            and info["audio_codec"] in ("aac", "mp3", "opus", "")
        )
        engine = str(getattr(cfg.asr, "engine", "local") or "local")
        manifest = await ff.extract_audio_chunks(
            video_path, chunks_dir, int(cfg.asr.chunk_seconds), info=info, source=source,
            audio_format="mp3" if engine == "api" else "wav")
        if not skip_convert:
            _start_preview(task_id, video_path, converted_dir / "video.mp4", info)

        # 转写身份（F06）
        asr_meta = asr_identity(cfg, source, manifest, __version__)
        asr_segments, asr_stage = _load_asr_cache(tdir, asr_meta["digest"])
        # V04：缓存里有失败/未处理块就先补跑（本地 --skip 只补缺失块），
        # 不能"有缓存就直接复用"把缺口带到最后
        asr_incomplete = _asr_cache_incomplete(asr_stage)
        if asr_incomplete:
            update_task(task_id, progress=32, stage="asr",
                        message=f"转写缓存有 {len(asr_stage.failed)} 个失败块，补跑缺失部分…")
        if asr_segments and not asr_incomplete:
            update_task(task_id, progress=50,
                        message=f"ASR 复用缓存（身份一致），共 {len(asr_segments)} 句")
        else:
            update_task(task_id, progress=30, stage="asr", message="ASR 语音转写中…")
            ai_client = AIClient(cfg)
            if engine == "api":
                asr_segments, asr_stage = await transcribe_chunks(
                    ai_client, chunks_dir, manifest, str(cfg.asr.language or ""))
            else:
                from ..services.local_asr import transcribe_chunks_local
                asr_segments, asr_stage = await transcribe_chunks_local(
                    chunks_dir, cfg, manifest, task_id=task_id)
            await asyncio.to_thread(_save_asr_cache, tdir, asr_segments,
                                    asr_stage, asr_meta)
            update_task(task_id, progress=50,
                        message=f"ASR 完成，共 {len(asr_segments)} 句")
        if not asr_segments:
            raise ValueError("ASR 转写结果为空，无法打轴")

        if bool(getattr(cfg.asr, "simplified_chinese", True)):
            asr_segments = [
                {**s, "text": to_simplified(str(s.get("text") or ""))}
                for s in asr_segments
            ]

        await _ensure_srt(task_id, get_task(task_id) or task, video_path, asr_segments)

        update_task(task_id, progress=55, stage="llm",
                    message="LLM 分析字幕、寻找内容点并打轴…")
        if ai_client is None:
            ai_client = AIClient(cfg)
        axle_meta = llm_identity(cfg, asr_meta, cfg.axle, PROMPT_VERSION, __version__)
        ledger = BlockLedger(tdir / "llm_blocks.json", identity_digest=axle_meta["digest"])
        try:
            runtime = build_runtime(cfg)
        except Exception as exc:  # noqa: BLE001
            print(f"[runtime] 运行时适配器不可用，按外部服务处理: {exc}")
            runtime = None

        axles, meta = await build_axles(
            ai_client, video_path, asr_segments, cfg.axle,
            task_id=task_id,
            gpu_serial=bool(cfg.inference.gpu_serial),
            text_concurrency=int(cfg.inference.text_concurrency),
            runtime=runtime, profile=axle_meta["payload"],
            ledger=ledger, model_name=str(cfg.ai.llm_model or ""))
        await asyncio.to_thread(ledger.save)

        full_axles = [
            {"task_id": task_id, "axle_index": i, **a}
            for i, a in enumerate(axles)
        ]
        await _annotate_danmaku(task_id, get_task(task_id) or task, full_axles)
        save_axles(task_id, full_axles)

        llm_stage = meta.get("coverage")
        if not isinstance(llm_stage, StageCoverage):
            llm_stage = StageCoverage("llm")
        stages = {}
        if isinstance(asr_stage, StageCoverage):
            stages["asr"] = asr_stage
        stages["llm"] = llm_stage
        coverage = combine(stages)
        if not isinstance(asr_stage, StageCoverage):
            coverage.force_partial = True
            coverage.notes.append("转写覆盖率未知（旧缓存），无法确认完整性")
        if meta.get("warnings"):
            coverage.notes.extend(meta["warnings"][:30])
        coverage.notes.append("块账本：" + json.dumps(ledger.stats(), ensure_ascii=False))
        _finalize_status(task_id, coverage, len(full_axles))
    except asyncio.CancelledError:
        update_task(task_id, status="failed", message="任务被取消", stage="cancelled")
        raise
    except Exception as exc:  # noqa: BLE001
        traceback.print_exc()
        update_task(task_id, status="failed", stage="failed",
                    message=f"{type(exc).__name__}: {exc}")
    finally:
        if runtime is not None and hasattr(runtime, "close"):
            try:
                await runtime.close()
            except Exception:  # noqa: BLE001
                pass
        if ai_client is not None:
            try:
                await ai_client.close()
            except Exception:  # noqa: BLE001
                pass


# ---------------- 重新打轴 ----------------

def start_reaxle(task_id: str, overrides: dict | None = None) -> bool:
    if is_running(task_id):
        return False
    task = asyncio.create_task(run_reaxle(task_id, overrides))
    if not _register(task_id, task):
        task.cancel()
        return False
    claimed = transition_task(
        task_id, list(TERMINAL_STATUSES), "running",
        message="重新打轴排队中…（复用 ASR 结果）", progress=55, stage="queued")
    if not claimed:
        task.cancel()
        _background_tasks.pop(task_id, None)
        return False
    return True


async def run_reaxle(task_id: str, overrides: dict | None = None) -> None:
    cfg = load_config()
    task = get_task(task_id)
    if not task:
        return
    async with _task_slots:
        await _run_reaxle(task_id, cfg, task, overrides)


async def _run_reaxle(task_id: str, cfg, task, overrides: dict | None = None) -> None:
    ai_client: AIClient | None = None
    runtime = None
    try:
        tdir = _task_dir(cfg, task_id)
        asr_path = tdir / "asr.json"
        if not asr_path.exists():
            raise FileNotFoundError("该任务没有 ASR 缓存（asr.json），无法重新打轴")
        asr_segments = read_json(asr_path)
        if not isinstance(asr_segments, list) or not asr_segments:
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
                    message="重新打轴中（复用 ASR 结果）…",
                    config_snapshot=config_snapshot(cfg))
        await _ensure_srt(task_id, get_task(task_id) or task, video_path, asr_segments)

        if ai_client is None:
            ai_client = AIClient(cfg)
        stored_meta = read_json(tdir / "asr_meta.json") or {}
        axle_meta = llm_identity(cfg, stored_meta, axle_cfg, PROMPT_VERSION, __version__)
        ledger = BlockLedger(tdir / "llm_blocks.json", identity_digest=axle_meta["digest"])
        try:
            runtime = build_runtime(cfg)
        except Exception as exc:  # noqa: BLE001
            print(f"[runtime] 运行时适配器不可用，按外部服务处理: {exc}")
            runtime = None

        axles, meta = await build_axles(
            ai_client, video_path, asr_segments, axle_cfg,
            task_id=task_id,
            gpu_serial=bool(cfg.inference.gpu_serial),
            text_concurrency=int(cfg.inference.text_concurrency),
            runtime=runtime, profile=axle_meta["payload"],
            ledger=ledger, model_name=str(cfg.ai.llm_model or ""))
        await asyncio.to_thread(ledger.save)

        full_axles = [
            {"task_id": task_id, "axle_index": i, **a}
            for i, a in enumerate(axles)
        ]
        await _annotate_danmaku(task_id, get_task(task_id) or task, full_axles)
        save_axles(task_id, full_axles)

        covered = read_json(tdir / "asr_coverage.json")
        stages = {}
        if isinstance(covered, dict):
            stages["asr"] = StageCoverage.from_dict(covered)
        llm_stage = meta.get("coverage")
        stages["llm"] = llm_stage if isinstance(llm_stage, StageCoverage) else StageCoverage("llm")
        coverage = combine(stages)
        if "asr" not in stages:
            coverage.force_partial = True
            coverage.notes.append("转写覆盖率未知（旧缓存），无法确认完整性")
        if meta.get("warnings"):
            coverage.notes.extend(meta["warnings"][:30])
        coverage.notes.append("块账本：" + json.dumps(ledger.stats(), ensure_ascii=False))
        _finalize_status(task_id, coverage, len(full_axles), prefix="重新打轴：")
    except asyncio.CancelledError:
        update_task(task_id, status="failed", message="重新打轴被取消", stage="cancelled")
        raise
    except Exception as exc:  # noqa: BLE001
        traceback.print_exc()
        update_task(task_id, status="failed", stage="failed",
                    message=f"重新打轴失败: {type(exc).__name__}: {exc}")
    finally:
        if runtime is not None and hasattr(runtime, "close"):
            try:
                await runtime.close()
            except Exception:  # noqa: BLE001
                pass
        if ai_client is not None:
            try:
                await ai_client.close()
            except Exception:  # noqa: BLE001
                pass
