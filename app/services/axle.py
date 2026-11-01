"""自动打轴：唯一核心功能。

从 ASR 字幕中自动找出可切片的“轴”（内容单元），为切片二创提供
精确起止时间与内容说明（标题 / 理由 / 评分）。

流程（ADR-0006 + 本轮 S3 修复）：
1. 字幕**编号**（句子 ID + 完整起止）→ LLM 分窗分析，返回 start_id/end_id
   （R09：不再只给句子起点，模型无法可靠选句末）
2. 提示词输入受 token 预算约束，超预算按句子边界细分窗口（不截断）
3. 逐条校验模型输出（类型/有限数值/分数/顺序/边界/句子引用），坏条目跳过并留诊断（R10）
4. 合并相邻内容点；target_max 是软约束、hard_max 是硬上限且互相独立（R08）
5. ffmpeg silencedetect 静音点精修边界，精修后重新检查长度
6. 输出覆盖率：哪个窗口失败、哪段时间没分析到（R05）
"""
from __future__ import annotations

import asyncio
import re
from itertools import zip_longest

from .ai_client import AIError
from .coverage import build_llm_coverage
from .ffmpeg_utils import ffmpeg_bin, ffprobe_info, run_async
from .gpu_stage import stage_scope
from .llm_schema import build_window_block, format_ts as fmt_ts, index_segments, validate_points


# ---------------- LLM 找内容点 ----------------

def _build_prompt(axle_cfg) -> str:
    """按当前配置动态生成找点提示词，长度口径与配置永不漂移。"""
    t_min = int(getattr(axle_cfg, "target_min_seconds", 30))
    t_max = int(getattr(axle_cfg, "target_max_seconds", 900))
    h_max = int(getattr(axle_cfg, "hard_max_seconds", 3600))
    return (
        "你是专业的直播切片策划师。下面是一段直播录播的带编号字幕，"
        "每行格式：[句子ID] 起-止 内容。\n\n"
        "请找出所有值得切成二创切片的内容点（名场面、趣点、高光、爆点、话题、情绪拉满时刻），"
        "为每个内容点打轴。\n\n"
        "**必须用句子 ID 指定边界**：start_id 取该内容点第一句的 ID，"
        "end_id 取最后一句的 ID（含该句）。边界必须落在完整句子上，不能截断半句话。\n\n"
        "严格只输出一个 JSON 对象（不要代码块、不要解释文字），格式：\n"
        '{"points": [\n'
        '  {"start_id": 12, "end_id": 18, "title": "切片标题（15字内）", '
        '"reason": "为什么值得切", "score": 8}\n'
        "]}\n\n"
        "要求：\n"
        f"- 每个内容点目标 {t_min}~{t_max} 秒；内容自然更长时最多 {h_max} 秒\n"
        "- score 为 0~10 的有限数值，10 分 = 顶级名场面；低于 5 分的不要输出\n"
        "- start_id / end_id 必须是字幕里真实出现过的整数 ID，不能编造\n"
        "- reason 必须详细具体，包含“素材用途”分析：说明为什么值得切（起因、看点、情绪点、"
        "适合做什么类型的二创），并引用该片段内 2~4 条**原话素材**——原话逐字取自字幕行、"
        "用引号括起、附句子 ID，方便视频创作者判断每句素材的用途（开场/标题/结尾/笑点）\n"
        "- 宁可多给候选，不要漏掉精彩内容"
    )


# 兼容旧接口：某些地方仍按 HH:MM:SS 处理
def _ts_to_seconds(ts: str) -> float:
    parts = str(ts or "").strip().split(":")
    try:
        if len(parts) == 3:
            return int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
        if len(parts) == 2:
            return int(parts[0]) * 60 + float(parts[1])
    except (TypeError, ValueError):
        pass
    return 0.0


def plan_blocks(sentences: list[dict], axle_cfg) -> list[dict]:
    """按时间窗 + token 预算规划 LLM 调用块（块内字幕编号不截断）。"""
    if not sentences:
        return []
    window = max(60, int(getattr(axle_cfg, "window_seconds", 600)))
    overlap = max(0, int(getattr(axle_cfg, "overlap_seconds", 60)))
    budget = int(getattr(axle_cfg, "prompt_token_budget", 6000) or 6000)
    step = max(window // 5, window - overlap)

    total_start = float(sentences[0]["start"])
    total_end = float(sentences[-1]["end"])
    blocks: list[dict] = []
    cursor = total_start
    guard = 0
    while cursor < total_end:
        guard += 1
        if guard > 100000:
            break
        win_start = cursor
        win_end = min(win_start + window, total_end)
        for block in build_window_block(sentences, win_start, win_end, budget):
            block["window_start"] = win_start
            block["window_end"] = win_end
            blocks.append(block)
        cursor += step
    return blocks


async def find_points(client, sentences: list[dict], axle_cfg, task_id: str = "",
                      gpu_serial: bool = True,
                      text_concurrency: int = 1) -> tuple[list[dict], dict, list[str]]:
    """分窗调 LLM 找内容点。返回 (points, coverage, warnings)。"""
    blocks = plan_blocks(sentences, axle_cfg)
    if not blocks:
        return [], build_llm_coverage([], [], 0.0), []
    media_start = float(sentences[0]["start"])
    media_end = float(sentences[-1]["end"])
    total_seconds = max(0.0, media_end - media_start)
    id_index = {s["id"]: s for s in sentences}
    prompt = _build_prompt(axle_cfg)

    parallel = max(1, min(int(text_concurrency or 1), int(getattr(client, "concurrency", 1) or 1)))
    sem = asyncio.Semaphore(parallel)
    failed: list[dict] = []
    warnings: list[str] = []
    collected: list[list[dict]] = []

    async def one(block: dict) -> None:
        try:
            async with sem:
                data = await client.analyze_document(
                    block["text"], prompt, json_mode=True, max_tokens=4000)
        except AIError as exc:
            failed.append({
                "start": round(float(block["start"]), 2),
                "end": round(float(block["end"]), 2),
                "error": f"{type(exc).__name__}: {exc}"[:300],
            })
            print(f"[axle] 分窗找内容点失败 ({fmt_ts(block['start'])}): {exc}")
            return
        points, warns = validate_points(
            data,
            window_start=float(block["start"]) - 60.0,
            window_end=float(block["end"]) + 60.0,
            media_start=media_start,
            media_end=media_end,
            id_index=id_index,
        )
        window_tag = f"[{fmt_ts(block['start'])}-{fmt_ts(block['end'])}] "
        warnings.extend(window_tag + w for w in warns[:20])
        collected.append(points)

    # 整个 LLM 阶段持有 GPU 阶段锁（跨任务串行），内部再按并发上限并行
    async with stage_scope("llm", task_id, enabled=gpu_serial):
        await asyncio.gather(*(one(b) for b in blocks))

    windows = [{"start": b["start"], "end": b["end"]} for b in blocks]
    coverage = build_llm_coverage(windows, failed, total_seconds)
    if blocks and len(failed) >= len(blocks):
        raise AIError("所有分窗的内容点分析均失败，请检查本地文本模型配置")

    points = [p for sub in collected for p in sub]
    points = _dedupe_points(points)
    return points, coverage, warnings


def _dedupe_points(points: list[dict]) -> list[dict]:
    """跨窗去重：起点相近且区间高度重叠时保留分数高的那个。

    只合并真正重合的区间，避免把相邻但不同的话题吞掉。
    """
    points.sort(key=lambda p: (p["start"], -(p["score"] or 0)))
    kept: list[dict] = []
    for p in points:
        duplicate = False
        for kept_point in kept:
            if abs(p["start"] - kept_point["start"]) < 5 and _overlap_ratio(p, kept_point) > 0.8:
                if (p["score"] or 0) > (kept_point["score"] or 0):
                    kept_point.update(
                        start=p["start"], end=p["end"], title=p["title"],
                        reason=p["reason"], score=p["score"])
                duplicate = True
                break
        if not duplicate:
            kept.append(dict(p))
    kept.sort(key=lambda p: p["start"])
    return kept


def _overlap_ratio(a: dict, b: dict) -> float:
    inter = min(float(a["end"]), float(b["end"])) - max(float(a["start"]), float(b["start"]))
    if inter <= 0:
        return 0.0
    shorter = min(float(a["end"]) - float(a["start"]), float(b["end"]) - float(b["start"]))
    return inter / shorter if shorter > 0 else 0.0


# ---------------- 合并 + 长度约束 ----------------

def _nearest_sentence_cut(target: float, sentences: list[dict] | None,
                          tolerance: float = 8.0) -> float | None:
    """把切点对齐到最近的句子起点，避免切在句中。"""
    if not sentences:
        return None
    best = None
    for seg in sentences:
        start = float(seg["start"])
        if abs(start - target) <= tolerance:
            if best is None or abs(start - target) < abs(best - target):
                best = start
    return best


def _split_span(start: float, end: float, target_max: float, target_min: float,
                sentences: list[dict] | None = None) -> list[tuple[float, float]]:
    """把 [start, end) 切成若干段，每段不超过 target_max，且保证循环前进。"""
    pieces: list[tuple[float, float]] = []
    cur = float(start)
    end = float(end)
    target_max = max(1.0, float(target_max))
    guard = 0
    while end - cur > target_max + 1e-6:
        guard += 1
        if guard > 100000:
            break
        cut = cur + target_max
        aligned = _nearest_sentence_cut(cut, sentences)
        if aligned is not None and aligned > cur + 0.5 and end - aligned > 0.5:
            cut = aligned
        if cut - cur < max(1.0, target_min * 0.5):
            # 对齐失败/切太碎：退回固定切点，保证每轮都有进展
            cut = cur + target_max
        cut = min(cut, end)
        pieces.append((cur, cut))
        cur = cut
    if end - cur > 1e-6:
        pieces.append((cur, end))
    return pieces


def merge_points(points: list[dict], axle_cfg,
                 sentences: list[dict] | None = None) -> list[dict]:
    """合并相邻内容点，应用长度约束。

    R08 口径：
    - hard_max 是硬上限，独立生效，不再被 target_max 抬高；
    - target_max 是“承诺约束”：超过就拆，拆完每段 ≤ target_max；
    - target_min 是拆分时的最小段长（避免切出碎片）；
    - 静音精修后由调用方再次复核长度。
    """
    target_min = float(getattr(axle_cfg, "target_min_seconds", 30))
    target_max = float(getattr(axle_cfg, "target_max_seconds", 900))
    hard_max = float(getattr(axle_cfg, "hard_max_seconds", 3600))
    merge_gap = float(getattr(axle_cfg, "merge_gap_seconds", 30))
    min_axle = max(0.0, float(getattr(axle_cfg, "min_axle_seconds", 20)))

    if not points:
        return []
    if target_max > hard_max:
        target_max = hard_max  # 配置层已校验，这里再兜一层
    points = sorted(points, key=lambda p: p["start"])

    merged: list[dict] = []
    for p in points:
        if merged and p["start"] - merged[-1]["end"] <= merge_gap:
            merged[-1]["end"] = max(merged[-1]["end"], p["end"])
            if (p["score"] or 0) > (merged[-1]["score"] or 0):
                merged[-1].update(score=p["score"], title=p["title"], reason=p["reason"])
            continue
        merged.append(dict(p))

    axles: list[dict] = []
    for p in merged:
        span_start, span_end = float(p["start"]), float(p["end"])
        dur = span_end - span_start
        if dur <= 0:
            continue
        if dur > target_max:
            pieces = _split_span(span_start, span_end, target_max, target_min, sentences)
            total = len(pieces)
            for idx, (s, e) in enumerate(pieces, 1):
                title = p.get("title") or ""
                if total > 1 and title:
                    title = f"{title}（第 {idx}/{total} 段）"
                axles.append({
                    **p, "start": round(s, 2), "end": round(e, 2), "title": title,
                    "part_index": idx, "part_total": total,
                })
        elif dur >= min_axle:
            axles.append({**p, "start": round(span_start, 2), "end": round(span_end, 2)})

    # 拆分后仍可能有超硬上限的段（理论上不会），强制再切
    repaired: list[dict] = []
    for a in axles:
        if float(a["end"]) - float(a["start"]) > hard_max + 1e-6:
            for s, e in _split_span(a["start"], a["end"], hard_max, target_min, sentences):
                repaired.append({**a, "start": round(s, 2), "end": round(e, 2)})
        else:
            repaired.append(a)

    max_axles = max(1, int(getattr(axle_cfg, "max_axles", 100)))
    repaired.sort(key=lambda a: (-(a["score"] or 0), a["start"]))
    return repaired[:max_axles]


# ---------------- 静音点精修 ----------------

async def detect_silences(video_path, threshold_db: float = -35,
                          min_seconds: float = 0.4) -> list[dict]:
    """ffmpeg silencedetect 检测全片静音区间，返回 [{start, end}]。"""
    cmd = [
        ffmpeg_bin(), "-hide_banner", "-i", str(video_path),
        "-af", f"silencedetect=noise={threshold_db}dB:d={min_seconds}",
        "-f", "null", "-",
    ]
    try:
        _, stderr = await run_async(cmd, timeout=7200)
    except RuntimeError as exc:
        print(f"[axle] silencedetect 执行失败，跳过精修: {exc}")
        return []
    duration = 0.0
    try:
        info = await ffprobe_info(video_path)
        duration = float(info.get("duration") or 0)
    except Exception:  # noqa: BLE001
        duration = 0.0
    text = stderr.decode("utf-8", errors="ignore")
    starts = [float(x) for x in re.findall(r"silence_start: ([0-9.]+)", text)]
    ends = [float(x) for x in re.findall(r"silence_end: ([0-9.]+)", text)]
    return [
        {"start": s, "end": e if e is not None else duration}
        for s, e in zip_longest(starts, ends)
    ]


def refine_axle_bounds(axle: dict, silences: list[dict], pad: float = 0.3,
                       min_dur: float = 5.0) -> dict:
    """用静音点精修轴边界：起点移到最近静音区之后，终点移到最近静音区之前。"""
    start, end = float(axle["start"]), float(axle["end"])
    orig_start, orig_end = start, end

    best_s = None
    for sil in silences:
        if start - 5 <= sil["start"] <= start + 10:
            if best_s is None or abs(sil["start"] - start) < abs(best_s["start"] - start):
                best_s = sil
    if best_s:
        cand = max(best_s["end"] + pad, orig_start)
        if cand <= end - min_dur:
            start = cand

    best_e = None
    for sil in silences:
        if end - 10 <= sil["start"] <= end + 5:
            if best_e is None or abs(sil["start"] - end) < abs(best_e["start"] - end):
                best_e = sil
    if best_e:
        cand = min(best_e["start"] - pad, orig_end)
        if cand >= start + min_dur:
            end = cand

    return {**axle, "start": round(start, 2), "end": round(end, 2)}


def recheck_lengths(axles: list[dict], axle_cfg) -> list[dict]:
    """静音精修后的长度复核（R08）：超过硬上限的再拆，过短的丢弃。"""
    hard_max = float(getattr(axle_cfg, "hard_max_seconds", 3600))
    target_max = min(float(getattr(axle_cfg, "target_max_seconds", 900)), hard_max)
    target_min = float(getattr(axle_cfg, "target_min_seconds", 30))
    min_axle = max(0.0, float(getattr(axle_cfg, "min_axle_seconds", 20)))
    out: list[dict] = []
    for a in axles:
        start, end = float(a["start"]), float(a["end"])
        if end - start < min_axle:
            continue
        if end - start > target_max + 1e-6:
            for s, e in _split_span(start, end, target_max, target_min):
                if e - s >= min_axle:
                    out.append({**a, "start": round(s, 2), "end": round(e, 2)})
        else:
            out.append({**a, "start": round(start, 2), "end": round(end, 2)})
    return out


# ---------------- 主入口 ----------------

async def build_axles(client, video_path, asr_segments: list[dict], axle_cfg,
                      task_id: str = "", gpu_serial: bool = True,
                      text_concurrency: int = 1) -> tuple[list[dict], dict]:
    """自动打轴主入口：编号字幕 → LLM 找点 → 合并约束 → 静音精修。

    返回 (axles, meta)。meta 含覆盖率与诊断，供任务状态与页面展示。
    """
    sentences = index_segments(asr_segments)
    meta: dict = {
        "sentences": len(sentences),
        "points": 0,
        "blocks": 0,
        "warnings": [],
        "coarse_timestamps": False,
    }
    if not sentences:
        meta["warnings"].append("ASR 结果为空或时间戳非法，无法打轴")
        return [], meta

    # 时间戳精度诊断：整块一句（例如远端只回全文）时提醒
    durations = [s["end"] - s["start"] for s in sentences]
    if durations:
        median = sorted(durations)[len(durations) // 2]
        meta["median_sentence_seconds"] = round(median, 2)
        meta["coarse_timestamps"] = median > 60
        if meta["coarse_timestamps"]:
            meta["warnings"].append(
                f"ASR 句长时间戳偏粗（中位 {median:.0f}s/句），轴边界精度受限")

    points, coverage, warnings = await find_points(
        client, sentences, axle_cfg, task_id=task_id,
        gpu_serial=gpu_serial, text_concurrency=text_concurrency)
    meta["points"] = len(points)
    meta["coverage"] = coverage
    meta["warnings"].extend(warnings)
    if not points:
        return [], meta

    axles = merge_points(points, axle_cfg, sentences)
    if axles:
        silences = await detect_silences(
            video_path,
            float(getattr(axle_cfg, "silence_threshold_db", -35)),
            float(getattr(axle_cfg, "silence_min_seconds", 0.4)),
        )
        if silences:
            axles = [refine_axle_bounds(a, silences) for a in axles]
            axles = recheck_lengths(axles, axle_cfg)
    axles.sort(key=lambda a: a["start"])
    meta["axles"] = len(axles)
    return axles, meta
