"""本地 Faster-Whisper 转录（独立程序子进程批量方式，参考卡卡字幕助手 VideoCaptioner）。

设计（用户拍板 2026-09-03）：
- 引擎：faster-whisper-xxl.exe（whisper-standalone-win 独立程序，自带 CUDA 栈），
  以子进程方式调用——转写崩溃/卡死完全隔离在子进程，不影响主服务
- 批量模式：一次 exe 调用转完任务的全部音频块（模型只加载一次），
  失败重试用 --skip 只补跑缺失的块
- 语言：自动检测（不传 -l，exe 自动识别，中日混播友好；JSON 的 language 字段回读）
- VAD：exe 内置 Silero VAD（--vad_filter，阈值 0.4 可配，静音切分 500ms）
- 热词：--hotwords 专名/梗词增强（local_hotwords 配置，空格分隔）
- 精细化：exe 输出 JSON（词级时间戳）→ 本项目 refine_segments 卡卡式断句
- 容错：按当前空闲显存挑选 CUDA 批处理与精度。CPU 回退可单独启用；
  可选 local_fallback_cpu 回退 CPU；串行锁防止多任务同时抢单 GPU

本轮修复：
- R06：成功的块 JSON **保留**，--skip 才能只补缺失块（旧实现读后即删，重试时全部重转）
- R07：时间偏移取 audio_manifest.json 的源媒体坐标，不累加编码后容器时长
- R05：失败块写入覆盖率，明确报告部分完成
- S2：转写全程持有全局 GPU 阶段锁（跨任务串行）
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import shutil
from pathlib import Path
from types import SimpleNamespace

from .coverage import build_asr_coverage
from .ffmpeg_utils import ffprobe_duration
from .gpu_stage import stage_scope

# 句尾断句标点（中日混合）
_PUNCT_END = "，。！？、…；：,.!?;:…～~"

# 独立转写程序候选路径（配置未指定时自动探测：VideoCaptioner 自带目录 → PATH）
_DEFAULT_BIN_CANDIDATES = [
    r"D:\AdobE\VideoCaptioner\resource\bin\Faster-Whisper-XXL\faster-whisper-xxl.exe",
]

_CACHE_FINGERPRINT = ".asr_fingerprint.json"
_CACHE_VERSION = 3


def _find_whisper_bin(cfg) -> str:
    """定位独立转写程序：配置 > VideoCaptioner 目录 > PATH。"""
    explicit = str(getattr(cfg.asr, "local_whisper_bin", "") or "").strip()
    if explicit:
        if not Path(explicit).exists():
            raise FileNotFoundError(f"配置的 whisper 程序不存在: {explicit}")
        return explicit
    for cand in _DEFAULT_BIN_CANDIDATES:
        if Path(cand).exists():
            return cand
    for name in ("faster-whisper-xxl", "faster-whisper"):
        found = shutil.which(name)
        if found:
            return found
    raise FileNotFoundError(
        "未找到 faster-whisper 独立程序：请安装 whisper-standalone-win "
        "（卡卡字幕助手 VideoCaptioner 同款，见 README），"
        "或在 config.yaml 设置 asr.local_whisper_bin")


def _build_cmd(bin_path: str, model_path: str, device: str, compute: str,
               threads: int, vad_threshold: float, out_dir: str,
               batched: bool, beam_size: int, hotwords: str,
               input_dir: Path) -> list[str]:
    """构建批量转写命令行（参数用法参考 VideoCaptioner / MAW）。"""
    model_dir = str(Path(model_path).parent)
    model_name = Path(model_path).name
    if model_name.startswith("faster-whisper-"):
        model_name = model_name[len("faster-whisper-"):]
    cmd = [
        bin_path, "-m", model_name, "--model_dir", model_dir,
        "-d", device,
        "-o", out_dir,
        "--output_format", "json",
        "--word_timestamps", "true",
        "--vad_filter", "true",
        "--vad_threshold", f"{float(vad_threshold):.2f}",
        "--vad_min_silence_duration_ms", "500",
        "--condition_on_previous_text", "false",
        "--beep_off",
        "--print_progress",
    ]
    if compute and compute not in ("default", "auto"):
        cmd += ["--compute_type", compute]
    if device == "cpu" and int(threads) > 0:
        cmd += ["--threads", str(int(threads))]
    if batched and device == "cuda":
        cmd += ["--batched"]
    if int(beam_size) != 5:
        cmd += ["--beam_size", str(int(beam_size))]
    if hotwords.strip():
        cmd += ["--hotwords", " ".join(hotwords.split())]
    cmd.append(str(input_dir))
    return cmd


async def _run_exe(cmd: list[str], timeout: float = 14400) -> tuple[bytes, bytes]:
    """执行独立转写程序；超时/取消时杀掉子进程。返回 (stdout, stderr)。"""
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.communicate()
        raise TimeoutError(f"whisper 转写超时（>{timeout}s）")
    except asyncio.CancelledError:
        proc.kill()
        try:
            await proc.wait()
        except Exception:  # noqa: BLE001
            pass
        raise
    if proc.returncode != 0:
        out_tail = stdout.decode("utf-8", errors="ignore")[-800:].strip()
        err_tail = stderr.decode("utf-8", errors="ignore")[-800:].strip()
        tail = (err_tail or out_tail) or "(无输出)"
        raise RuntimeError(f"whisper 转写失败（退出码 {proc.returncode}）:\n{tail}")
    return stdout, stderr


async def _free_vram_mb() -> int | None:
    """查询 GPU 空闲显存（MB）；nvidia-smi 不可用时返回 None（跳过预检）。"""
    try:
        proc = await asyncio.create_subprocess_exec(
            "nvidia-smi", "--query-gpu=memory.free",
            "--format=csv,noheader,nounits",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        out, _ = await proc.communicate()
        first = out.decode("utf-8", errors="ignore").strip().splitlines()[0].strip()
        return int(float(first))
    except Exception:  # noqa: BLE001
        return None


def _vram_need_mb(compute: str, batched: bool) -> int:
    """模型 + 推理工作区所需空闲显存的保守估计（MB）。"""
    base = 2600 if "int8" in str(compute).lower() else 4400
    return base + 800 if batched else base


def cuda_profiles(compute: str, batched: bool, free_mb: int | None) -> list[tuple[str, bool]]:
    modes = [compute]
    if compute in ("default", "auto"):
        modes.append("int8_float16")
    profiles = [(mode, batch) for mode in modes for batch in ((True, False) if batched else (False,))]
    if free_mb is None:
        return profiles
    fitting = [profile for profile in profiles if _vram_need_mb(*profile) <= free_mb]
    return fitting or [min(profiles, key=lambda profile: _vram_need_mb(*profile))]


def _parse_json_result(json_text: str) -> tuple[list[dict], str]:
    """解析独立程序的 JSON 输出 → (段落列表, 检测到的语言)。"""
    data = json.loads(json_text)
    if not isinstance(data, dict) or not isinstance(data.get("segments"), list):
        raise ValueError("转写结果缺少 segments 数组")
    language = str(data.get("language") or "")
    out: list[dict] = []
    for seg in data.get("segments") or []:
        text = (seg.get("text") or "").strip()
        if not text:
            continue
        out.append({
            "start": float(seg.get("start") or 0),
            "end": float(seg.get("end") or 0),
            "text": text,
            "words": seg.get("words") or None,
        })
    return out, language


def _collect_results(chunk_files: list[Path], results: dict) -> None:
    """收集已产出的 JSON（**保留文件**，让 --skip 下次只补缺失块）。"""
    for fp in chunk_files:
        if fp in results:
            continue
        out_json = fp.with_suffix(".json")
        if not out_json.exists():
            continue
        try:
            parsed, language = _parse_json_result(out_json.read_text(encoding="utf-8"))
            results[fp] = parsed
            print(f"[local-asr] {fp.name} 语言={language or '未知'}，段落 {len(parsed)} 个")
        except Exception as exc:  # noqa: BLE001
            print(f"[local-asr] {fp.name} 输出解析失败: {exc}")
            out_json.unlink(missing_ok=True)


def cache_fingerprint(cfg, manifest: dict) -> str:
    """缓存指纹：模型/参数/版本/块清单任一变化就作废旧 JSON。"""
    payload = {
        "cache_version": _CACHE_VERSION,
        "source": manifest.get("source_identity"),
        "model": str(getattr(cfg.asr, "local_model_path", "") or ""),
        "device": str(getattr(cfg.asr, "local_device", "") or ""),
        "compute": str(getattr(cfg.asr, "local_compute_type", "") or ""),
        "beam": int(getattr(cfg.asr, "local_beam_size", 5) or 5),
        "batched": bool(getattr(cfg.asr, "local_batched", True)),
        "vad": float(getattr(cfg.asr, "local_vad_threshold", 0.4) or 0.4),
        "hotwords": str(getattr(cfg.asr, "local_hotwords", "") or ""),
        "max_chars": int(getattr(cfg.asr, "subtitle_max_chars", 30) or 30),
        "chunks": [[c.get("name"), c.get("src_start"), c.get("src_end")]
                   for c in (manifest or {}).get("chunks") or []],
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _prepare_cache(chunks_dir: Path, fingerprint: str) -> None:
    """指纹变化时清掉陈旧 JSON（模型或参数换了，旧结果不可复用）。"""
    marker = chunks_dir / _CACHE_FINGERPRINT
    previous = ""
    if marker.exists():
        try:
            previous = str(json.loads(marker.read_text(encoding="utf-8")).get("fingerprint") or "")
        except (OSError, ValueError):
            previous = ""
    if previous != fingerprint:
        stale = list(chunks_dir.glob("chunk_*.json"))
        for fp in stale:
            try:
                fp.unlink()
            except OSError:
                pass
        if stale:
            print(f"[local-asr] 缓存指纹变化，已清理 {len(stale)} 个旧转写结果")
        try:
            marker.write_text(json.dumps({"fingerprint": fingerprint}, ensure_ascii=False),
                              encoding="utf-8")
        except OSError:
            pass


async def _batch_transcribe(chunk_files: list[Path], make_cmd, device: str,
                            compute: str, batched: bool,
                            task_id: str = "", gpu_serial: bool = True) -> dict:
    """按显存选择批量配置，重试只补跑缺失输出的块。"""
    results: dict = {}
    await asyncio.to_thread(_collect_results, chunk_files, results)
    if len(results) == len(chunk_files):
        return results
    async with stage_scope("asr", task_id, enabled=gpu_serial):
        free_mb = await _free_vram_mb() if device == "cuda" else None
        variants = (cuda_profiles(compute, batched, free_mb) if device == "cuda"
                    else [(compute, False)])
        for actual_compute, use_batched in variants:
            print(f"[local-asr] {device} / {actual_compute}，批处理={use_batched}，空闲显存={free_mb} MB")
            try:
                await _run_exe(make_cmd(device, actual_compute, use_batched) + ["--skip"])
            except (RuntimeError, TimeoutError) as exc:
                print(f"[local-asr] 转写失败: {exc}")
            await asyncio.to_thread(_collect_results, chunk_files, results)
            if len(results) == len(chunk_files):
                break
    missing = [fp.name for fp in chunk_files if fp not in results]
    if missing:
        print(f"[local-asr] 批量转写结束，仍缺失块: {missing}")
    return results


def _to_seg_objects(parsed: list[dict]) -> list[SimpleNamespace]:
    """把 JSON 段落转成 refine_segments 需要的对象（含词级时间戳）。"""
    objs = []
    for p in parsed:
        words = None
        if p["words"]:
            words = [
                SimpleNamespace(
                    # 保留原始前后空格：英文词以空格开头，strip 掉会把单词粘成一串
                    word=str(w.get("word") or ""),
                    start=float(w.get("start") or 0),
                    end=float(w.get("end") or 0),
                )
                for w in p["words"]
                if str(w.get("word") or "").strip()
            ]
        objs.append(SimpleNamespace(
            start=p["start"], end=p["end"], text=p["text"], words=words))
    return objs


def _split_by_words(words, max_chars: int) -> list[dict]:
    """按词级时间戳断句：标点结尾即断；接近宽度上限时提前断，保证不超宽。"""
    subs: list[dict] = []
    buf: list = []
    buf_len = 0
    for w in words:
        word = (w.word or "").strip()
        if not word:
            continue
        if buf and buf_len + len(word) > max_chars:
            subs.append(_pack_words(buf))
            buf = []
            buf_len = 0
        buf.append(w)
        buf_len += len(word)
        if buf_len >= max_chars or (word and word[-1] in _PUNCT_END):
            subs.append(_pack_words(buf))
            buf = []
            buf_len = 0
    if buf:
        subs.append(_pack_words(buf))
    return subs


def _pack_words(words) -> dict:
    """按词级时间戳拼回文本：保留词间空格（英文/中英混排必需）。"""
    parts: list[str] = []
    for w in words:
        raw = w.word or ""
        piece = raw.strip()
        if not piece:
            continue
        if parts and raw[:1].isspace():
            parts.append(" ")
        parts.append(piece)
    return {
        "start": round(float(words[0].start), 2),
        "end": round(float(words[-1].end), 2),
        "text": "".join(parts),
    }


def _split_by_ratio(start: float, end: float, text: str, max_chars: int) -> list[dict]:
    """无词级时间戳的兜底：按字符比例分配时间。"""
    text = (text or "").strip()
    if not text:
        return []
    total = len(text)
    if total <= max_chars:
        return [{"start": round(start, 2), "end": round(end, 2), "text": text}]
    dur = end - start
    out = []
    for i in range(0, total, max_chars):
        chunk = text[i:i + max_chars]
        s = start + dur * i / total
        e = start + dur * (i + len(chunk)) / total
        out.append({"start": round(s, 2), "end": round(e, 2), "text": chunk})
    return out


def refine_segments(segments, max_chars: int = 30) -> list[dict]:
    """卡卡式精细化：长句按标点/宽度断成短句，每句一个精细的时间轴。"""
    out: list[dict] = []
    for seg in segments:
        words = getattr(seg, "words", None)
        if words:
            out.extend(_split_by_words(words, max_chars))
        else:
            out.extend(_split_by_ratio(float(seg.start), float(seg.end), seg.text, max_chars))
    return out


def classify_chunks(planned: list[Path], results: dict,
                    missing: list[Path]) -> dict[str, str]:
    """块状态分类：缺失文件与"没有输出"都是失败；输出为空列表是成功（V12/V13）。"""
    missing_names = {fp.name for fp in missing}
    failures = {name: "音频块文件不存在（未生成或被清理）" for name in missing_names}
    for fp in planned:
        if fp.name in missing_names:
            continue
        if fp not in results:
            failures[fp.name] = "转写无输出（程序失败或输出缺失）"
    return failures


def _infer_manifest(chunks_dir: Path, files: list[Path]) -> dict:
    """没有清单时的兜底：按探测时长累加估算坐标（可能漂移，会打印警告）。"""
    print("[local-asr] 未找到 audio_manifest.json，回退到按块时长累加估算偏移（可能有偏差）")
    chunks = []
    offset = 0.0
    for i, fp in enumerate(files):
        dur = 0.0
        try:
            dur = float(asyncio.run(ffprobe_duration(fp)))
        except Exception:  # noqa: BLE001
            dur = 0.0
        if dur <= 0:
            dur = 1.0
        chunks.append({"index": i, "name": fp.name,
                       "src_start": round(offset, 3), "src_end": round(offset + dur, 3)})
        offset += dur
    return {"version": 1, "source": "", "duration": round(offset, 3),
            "chunk_seconds": 0, "chunks": chunks, "inferred": True}


async def transcribe_chunks_local(chunks_dir: str | Path, cfg, manifest: dict | None = None,
                                  task_id: str = "") -> tuple[list[dict], dict]:
    """本地批量转录音频块目录，返回 (精细化 segments, 覆盖率)。"""
    chunks_dir = Path(chunks_dir)
    chunks = list((manifest or {}).get("chunks") or [])
    if chunks:
        planned = [chunks_dir / str(c.get("name")) for c in chunks]
    else:
        planned = (sorted(chunks_dir.glob("chunk_*.wav")) or sorted(chunks_dir.glob("chunk_*.mp3"))
                   or sorted(chunks_dir.glob("*.wav")) or sorted(chunks_dir.glob("*.mp3")))
        if not planned:
            raise FileNotFoundError(f"未找到音频块: {chunks_dir}")
        manifest = await asyncio.to_thread(_infer_manifest, chunks_dir, planned)
        chunks = list(manifest.get("chunks") or [])
    # V13：计划内的文件缺失必须记成失败，不能悄悄让覆盖率变成 100%
    missing = [fp for fp in planned if not fp.exists()]
    files = [fp for fp in planned if fp.exists()]
    if not files:
        raise FileNotFoundError(f"未找到音频块: {chunks_dir}")

    bin_path = await asyncio.to_thread(_find_whisper_bin, cfg)
    model_path = str(getattr(cfg.asr, "local_model_path", "") or "")
    if not model_path or not Path(model_path).exists():
        raise FileNotFoundError(f"本地 whisper 模型路径不存在: {model_path}")
    device = str(getattr(cfg.asr, "local_device", "cuda") or "cuda")
    compute = str(getattr(cfg.asr, "local_compute_type", "default") or "default")
    threads = int(getattr(cfg.asr, "local_cpu_threads", 6) or 6)
    vad_threshold = float(getattr(cfg.asr, "local_vad_threshold", 0.4) or 0.4)
    max_chars = int(getattr(cfg.asr, "subtitle_max_chars", 30) or 30)
    batched = bool(getattr(cfg.asr, "local_batched", True))
    beam = int(getattr(cfg.asr, "local_beam_size", 5) or 5)
    hotwords = str(getattr(cfg.asr, "local_hotwords", "") or "").strip()
    fallback_cpu = bool(getattr(cfg.asr, "local_fallback_cpu", False))
    gpu_serial = bool(getattr(getattr(cfg, "inference", None), "gpu_serial", True))

    print(f"[local-asr] 引擎: {bin_path}（device={device}, compute={compute}, "
          f"batched={batched}, beam={beam}, 热词={hotwords or '无'}, "
          f"回退CPU={fallback_cpu}, GPU串行={gpu_serial}）")

    fingerprint = cache_fingerprint(cfg, manifest)
    await asyncio.to_thread(_prepare_cache, chunks_dir, fingerprint)

    def make_cmd(dev: str, actual_compute: str, use_batched: bool) -> list[str]:
        return _build_cmd(bin_path, model_path, dev, actual_compute, threads,
                          vad_threshold, str(chunks_dir), use_batched, beam,
                          hotwords, chunks_dir)

    results: dict = {}
    if device == "cuda":
        results = await _batch_transcribe(
            files, make_cmd, "cuda", compute, batched,
            task_id=task_id, gpu_serial=gpu_serial)
        if len(results) < len(files) and fallback_cpu:
            print("[local-asr] CUDA 多次失败，按配置回退 CPU 补跑缺失块…")
            cpu_results = await _batch_transcribe(
                files, make_cmd, "cpu", "int8", False,
                task_id=task_id, gpu_serial=gpu_serial)
            for fp, parsed in cpu_results.items():
                results.setdefault(fp, parsed)
    else:
        results = await _batch_transcribe(
            files, make_cmd, "cpu", compute, False,
            task_id=task_id, gpu_serial=gpu_serial)

    # 按清单顺序拼接，偏移取源媒体坐标（R07）
    by_name = {c.get("name"): c for c in chunks}
    all_segments: list[dict] = []
    failed = classify_chunks(planned, results, missing)
    for fp in files:
        if fp.name in failed:
            continue
        chunk = by_name.get(fp.name) or {}
        offset = float(chunk.get("src_start") or 0.0)
        parsed = results.get(fp) or []
        refined = refine_segments(_to_seg_objects(parsed), max_chars)
        for s in refined:
            all_segments.append({
                "start": round(offset + s["start"], 2),
                "end": round(offset + s["end"], 2),
                "text": s["text"],
            })
        print(f"[local-asr] {fp.name} 完成: 精细化后 {len(refined)} 句")

    coverage = build_asr_coverage(chunks, failed, float(manifest.get("duration") or 0.0))
    if not all_segments:
        raise RuntimeError("本地转录结果为空，请检查模型与音频")
    return all_segments, coverage
