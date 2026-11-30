"""自动打轴：唯一核心功能。

流程（ADR-0006 + F01/F02/F03/F08）：
1. 字幕编号（句子 ID + 完整起止），按 token 预算分块；
2. 每块只把**本块 ID 集合**交给模型，模型返回 start_id/end_id + 结构化原话 quotes；
3. 逐块解析结果并分类：ok / empty / all_invalid / protocol_invalid，
   失败或降级进入覆盖率与重试清单（不再伪装成功）；
4. 合并相邻内容点；target_max 是承诺约束、hard_max 是硬约束，句子对齐**不得**越过上限；
5. 静音精修后再做一次长度复核（无论是否检测到静音）；
6. 拆分/合并后重新关联证据，避免子片段沿用轴外原话。
"""
from __future__ import annotations

import asyncio
import math
import re
from itertools import zip_longest

from .ai_client import AIError
from .coverage import (
    STATUS_DEGRADED,
    STATUS_FAILED,
    STATUS_SUCCESS_EMPTY,
    STATUS_SUCCESS_POINTS,
    build_llm_coverage,
)
from .ffmpeg_utils import ffmpeg_bin, ffprobe_info, run_async
from .gpu_stage import stage_scope
from .identity import block_signature
from .llm_schema import (
    PARSE_ALL_INVALID,
    PARSE_EMPTY,
    PARSE_OK,
    PARSE_PROTOCOL_INVALID,
    EDITORIAL_CATEGORIES,
    build_window_block,
    estimate_tokens,
    format_line,
    format_ts as fmt_ts,
    index_segments,
    validate_points,
)

PROMPT_VERSION = "axle-editorial-v2"


# ---------------- 提示词 ----------------

def _build_prompt(axle_cfg) -> str:
    t_min = int(getattr(axle_cfg, "target_min_seconds", 30))
    t_max = int(getattr(axle_cfg, "target_max_seconds", 3600))
    h_max = int(getattr(axle_cfg, "hard_max_seconds", 3600))
    return (
        "你是专业的直播切片策划师。下面是一段直播录播的带编号字幕，"
        "每行格式：[句子ID] 起-止 内容。**你只能使用这些出现过的句子 ID。**\n\n"
        "请找出所有值得切成二创切片的内容点并为每个内容点打轴。\n\n"
        "严格只输出一个 JSON 对象（不要代码块、不要解释文字），格式：\n"
        '{"points": [\n'
        '  {"start_id": 12, "end_id": 18,\n'
        '   "title": "切片标题（15字内）",\n'
        '   "summary": "一句话交代发生了什么",\n'
        '   "hook": "具体看点或反转", "reason": "剪辑用途与需要保留的上下文",\n'
        '   "category": "humor", "tags": ["具体关键词"], "event": "人物与事件短名",\n'
        '   "score": 8,\n'
        '   "quotes": [\n'
        '     {"sentence_id": 12, "use": "铺垫"}, {"sentence_id": 16, "use": "反转"}\n'
        "   ]}\n"
        "]}\n\n"
        "要求：\n"
        f"- 每个内容点目标 {t_min}~{t_max} 秒；内容自然更长时最多 {h_max} 秒\n"
        "- start_id / end_id 必须是整数，且都在本块字幕中出现过；边界落在完整句子上\n"
        "- score 为 0~10 的有限数值，10 分 = 顶级名场面；低于 5 分的不要输出\n"
        f"- category 只能是 {', '.join(EDITORIAL_CATEGORIES)}，分别代表搞笑、反应、叙事、观点、游戏、互动、其他\n"
        "- summary、hook、reason 各用一句短话且不重复，tags 给 1~3 个具体关键词。event 用短语标识同一具体事件\n"
        "- 只描述区间字幕支持的事实。保留承诺、猜测和计划的语气，不能写成已经发生的动作\n"
        "- quotes 选区间内 1~3 句关键字幕，只返回 sentence_id 和 use，不转写原话\n"
        "- reason 里如需引用时间点，只能写本块内已出现过的句子 ID\n"
        "- 真的没有值得切的内容就返回 {\"points\": []}，不要编造\n"
        "- 宁可多给候选，不要漏掉精彩内容"
    )


def _fixed_token_cost(axle_cfg) -> int:
    """系统提示 + 任务指令 + 输出预留 + 安全余量（F06）。"""
    prompt_tokens = estimate_tokens(_build_prompt(axle_cfg))
    output_reserve = int(getattr(axle_cfg, "output_reserve_tokens", 1200) or 1200)
    margin = int(getattr(axle_cfg, "prompt_safety_margin", 200) or 200)
    return prompt_tokens + output_reserve + margin


def plan_blocks(sentences: list[dict], axle_cfg) -> list[dict]:
    """按时间窗 + token 预算规划 LLM 调用块。"""
    if not sentences:
        return []
    window = max(60, int(getattr(axle_cfg, "window_seconds", 600)))
    overlap = max(0, int(getattr(axle_cfg, "overlap_seconds", 60)))
    budget = int(getattr(axle_cfg, "prompt_token_budget", 6000) or 6000)
    fixed = _fixed_token_cost(axle_cfg)
    if budget - fixed < 128:
        raise AIError(
            f"提示词预算不足：prompt_token_budget={budget}，"
            f"指令+输出预留+余量已占 {fixed}，请提高预算或降低输出预留")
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
        for offset, block in enumerate(build_window_block(
                sentences, win_start, win_end, budget, fixed_tokens=fixed)):
            block["key"] = f"w{len(blocks):04d}"
            block["window_start"] = win_start
            block["window_end"] = win_end
            blocks.append(block)
        cursor += step
    return blocks


def _explode_oversized(sentences: list[dict], axle_cfg) -> tuple[list[dict], int]:
    """V14：单句就超出请求预算时，按字符细分成多个子句（时间按比例插值）。

    宁可多发几个短请求，也不能构造一个必然超出上下文的请求；
    细分后重新编号，保证 ID 稳定（预算进 llm_identity，所以缓存不会串）。
    """
    budget = int(getattr(axle_cfg, "prompt_token_budget", 6000) or 6000)
    room = max(64, budget - _fixed_token_cost(axle_cfg))
    out: list[dict] = []
    split_count = 0
    for seg in sentences:
        cost = estimate_tokens(format_line(seg)) + 1
        if cost <= room:
            out.append(dict(seg))
            continue
        parts = max(2, int(math.ceil(cost / float(room))))
        text = str(seg.get("text") or "")
        total = len(text)
        dur = float(seg["end"]) - float(seg["start"])
        for k in range(parts):
            a = int(total * k / parts)
            b = int(total * (k + 1) / parts)
            if b <= a:
                continue
            out.append({
                "id": 0,
                "start": float(seg["start"]) + dur * k / parts,
                "end": float(seg["start"]) + dur * (k + 1) / parts,
                "text": text[a:b],
                "synthetic": True,
            })
            split_count += 1
    for idx, seg in enumerate(out, 1):
        seg["id"] = idx
    return out, split_count


async def find_points(client, sentences: list[dict], axle_cfg, task_id: str = "",
                      gpu_serial: bool = True, text_concurrency: int = 1,
                      runtime=None, profile: dict | None = None,
                      ledger=None, model_name: str = "",
                      ) -> tuple[list[dict], object, list[str]]:
    """分块找内容点。返回 (points, StageCoverage, warnings)。"""
    blocks = plan_blocks(sentences, axle_cfg)
    media_start = float(sentences[0]["start"]) if sentences else 0.0
    media_end = float(sentences[-1]["end"]) if sentences else 0.0
    if not blocks:
        return [], build_llm_coverage([], {}, 0.0), []

    # 覆盖率分母只算"计划分析的字幕区间并集"：
    # 片头/片尾无语音的空隙不属于失败，不能把全量覆盖压成 93%（F01）
    from .coverage import merge_intervals as _merge
    spans = _merge([(float(b["start"]), float(b["end"])) for b in blocks])
    total_seconds = sum(e - s for s, e in spans)
    by_id = {s["id"]: s for s in sentences}
    prompt = _build_prompt(axle_cfg)
    max_output = int(getattr(axle_cfg, "output_reserve_tokens", 1200) or 1200)

    parallel = max(1, min(int(text_concurrency or 1), int(getattr(client, "concurrency", 1) or 1)))
    sem = asyncio.Semaphore(parallel)
    save_lock = asyncio.Lock()

    async def _persist_ledger() -> None:
        """V08：每完成一个块就落盘，取消/重启不会丢掉已成功的块。"""
        if ledger is None:
            return
        async with save_lock:
            await asyncio.to_thread(ledger.save)
    results: dict[str, dict] = {}
    warnings: list[str] = []
    collected: list[list[dict]] = []
    evidence_issues = 0

    ledger_model = model_name or str(getattr(client, "llm_model", "") or "")

    async def one(block: dict) -> None:
        nonlocal evidence_issues
        key = block["key"]
        tag = f"[{fmt_ts(block['start'])}-{fmt_ts(block['end'])}] "
        signature = block_signature(block["text"], ledger_model, PROMPT_VERSION, max_output)
        if ledger is not None:
            cached = ledger.get(signature)
            if cached is not None:
                results[key] = dict(cached.get("result") or {"status": STATUS_SUCCESS_POINTS})
                for point in cached.get("points") or []:
                    item = dict(point)
                    item["block_key"] = key
                    collected.append(item)
                ledger.note_reuse()
                return
        try:
            async with sem:
                response = await client.analyze_document_ex(
                    block["text"], prompt, json_mode=True, max_tokens=max_output)
        except AIError as exc:
            results[key] = {"status": STATUS_FAILED,
                            "error": f"{type(exc).__name__}: {exc}"[:300]}
            if ledger is not None:
                ledger.put(signature, {"failed": True, "status": STATUS_FAILED,
                                       "error": results[key]["error"]})
            print(f"[axle] 分块分析失败 {tag}{exc}")
            return

        finish_reason = str(response.get("finish_reason") or "")
        if finish_reason == "length":
            results[key] = {"status": STATUS_FAILED, "error": "模型输出被截断（finish_reason=length）"}
            warnings.append(tag + "模型输出被截断，该块未产出可靠结果")
            return

        parsed = response.get("parsed")
        if parsed is None:
            # 交给统一解析器再试一次（保留原始错误）
            from .ai_client import extract_json
            try:
                parsed = extract_json(response.get("content") or "")
            except AIError as exc:
                results[key] = {"status": STATUS_FAILED, "error": str(exc)[:300]}
                warnings.append(tag + "模型输出不是可解析 JSON")
                return

        points, block_warnings, outcome = validate_points(
            parsed,
            block_ids=block["ids"],
            sentences=by_id,
            block_start=float(block["start"]),
            block_end=float(block["end"]),
            media_start=media_start,
            media_end=media_end,
        )
        if outcome == PARSE_PROTOCOL_INVALID:
            results[key] = {"status": STATUS_FAILED,
                            "error": "模型返回缺少 points 数组（协议无效）"}
            warnings.extend(tag + w for w in block_warnings[:10])
            return
        if outcome == PARSE_EMPTY:
            results[key] = {"status": STATUS_SUCCESS_EMPTY}
            warnings.extend(tag + w for w in block_warnings[:10])
            if ledger is not None:
                ledger.put(signature, {"status": STATUS_SUCCESS_EMPTY,
                                       "result": results[key], "points": []})
                await _persist_ledger()
            return
        if outcome == PARSE_ALL_INVALID:
            results[key] = {"status": STATUS_DEGRADED,
                            "error": "模型有返回但全部条目无效"}
            warnings.extend(tag + w for w in block_warnings[:10])
            return

        warnings.extend(tag + w for w in block_warnings[:20])
        for point in points:
            if not point.get("evidence_ok", True):
                evidence_issues += 1
            point["block_key"] = key
            collected.append(point)
        status = STATUS_SUCCESS_POINTS
        if block_warnings:
            status = STATUS_DEGRADED
            results[key] = {"status": status, "error": "部分条目被丢弃"}
        else:
            results[key] = {"status": status}
        if ledger is not None and status in (STATUS_SUCCESS_POINTS, STATUS_SUCCESS_EMPTY):
            # V07：合法空结果同样可复用；只把"干净成功"的块写进账本（降级块要重算）
            ledger.put(signature, {"status": status, "result": results[key],
                                   "points": points})
            await _persist_ledger()

    async with stage_scope("llm", task_id, enabled=gpu_serial,
                           runtime=runtime, profile=profile):
        await asyncio.gather(*(one(b) for b in blocks))

    coverage = build_llm_coverage(
        [{"key": b["key"], "start": b["start"], "end": b["end"]} for b in blocks],
        results, total_seconds, warnings=warnings)

    points = [p for sub in collected for p in ([sub] if isinstance(sub, dict) else [])]
    points = _dedupe_points(points)
    if evidence_issues:
        warnings.append(f"有 {evidence_issues} 条内容点的原话证据未通过核实（已标记 evidence_ok=false）")
    return points, coverage, warnings


def _dedupe_points(points: list[dict]) -> list[dict]:
    points.sort(key=lambda p: (p["start"], -(p["score"] or 0)))
    kept: list[dict] = []
    for p in points:
        duplicate = False
        for other in kept:
            if abs(p["start"] - other["start"]) < 5 and _overlap_ratio(p, other) > 0.8:
                if (p["score"] or 0) > (other["score"] or 0):
                    other.update(start=p["start"], end=p["end"], title=p["title"],
                                 reason=p["reason"], score=p["score"],
                                 quotes=p.get("quotes") or [],
                                 editorial=p.get("editorial") or {},
                                 evidence_ok=p.get("evidence_ok", True))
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


# ---------------- 合并 + 长度约束（F08） ----------------

def _nearest_sentence_cut(target: float, sentences: list[dict] | None,
                          tolerance: float = 8.0) -> float | None:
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
    """切成不超过 target_max 的若干段。

    句子对齐只在**不越过上限**时采用（F08：对齐到 65 秒会突破 60 秒承诺）。
    """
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
        if aligned is not None and cur + 0.5 < aligned <= cut:
            cut = aligned
        if cut - cur < max(1.0, target_min * 0.5):
            cut = cur + target_max
        cut = min(cut, end)
        pieces.append((cur, cut))
        cur = cut
    if end - cur > 1e-6:
        pieces.append((cur, end))
    # 尾段过短时并入前一段（并保证不越过硬上限由调用方再校验）
    if len(pieces) >= 2 and (pieces[-1][1] - pieces[-1][0]) < max(1.0, target_min):
        s0, _ = pieces[-2]
        e0 = pieces[-1][1]
        if e0 - s0 <= target_max + 1e-6:
            pieces = pieces[:-2] + [(s0, e0)]
    return pieces


_REASON_REF = re.compile(r"\[(\d{1,7})\]")


def _rebuild_reason(reason: str, start: float, end: float,
                    sentences: list[dict] | None) -> str:
    """V10：拆分后只保留落在本片段内的句子引用，越界引用直接摘掉。"""
    allowed = set()
    for seg in sentences or []:
        # 句子条目可能只有 start（测试/外部调用），缺失时按 start 处理，不能因此崩
        seg_start = float(seg.get("start", 0.0))
        seg_end = float(seg.get("end", seg_start))
        if seg_start >= start - 0.01 and seg_end <= end + 0.01:
            sid = seg.get("id")
            if isinstance(sid, int):
                allowed.add(sid)
    cleaned = _REASON_REF.sub(
        lambda m: m.group(0) if int(m.group(1)) in allowed else "", reason or "")
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned).strip(" ，,;；")
    return cleaned


def _filter_quotes(quotes: list[dict] | None, start: float, end: float) -> list[dict]:
    out = []
    for q in quotes or []:
        qs = float(q.get("start", -1))
        qe = float(q.get("end", -1))
        if qs >= start - 0.01 and qe <= end + 0.01:
            out.append(q)
    return out


def _with_part_labels(axle: dict, idx: int, total: int) -> dict:
    title = axle.get("title") or ""
    if total > 1 and title:
        title = f"{title}（第 {idx}/{total} 段）"
    editorial = {key: value for key, value in (axle.get("editorial") or {}).items()
                 if key not in ("summary", "hook")}
    return {**axle, "title": title, "editorial": editorial, "part_index": idx, "part_total": total}


def _same_event(left: dict, right: dict) -> bool:
    def key(point: dict) -> str:
        return re.sub(r"[^\w]", "", ((point.get("editorial") or {}).get("event") or "").casefold())

    left_key = key(left)
    if left_key and left_key == key(right):
        return True
    left_ids = {quote.get("sentence_id") for quote in left.get("quotes") or []}
    return any(quote.get("sentence_id") in left_ids for quote in right.get("quotes") or [])


def merge_points(points: list[dict], axle_cfg,
                 sentences: list[dict] | None = None) -> list[dict]:
    """合并相邻内容点并应用长度约束。"""
    target_min = float(getattr(axle_cfg, "target_min_seconds", 30))
    target_max = float(getattr(axle_cfg, "target_max_seconds", 3600))
    hard_max = float(getattr(axle_cfg, "hard_max_seconds", 3600))
    merge_gap = float(getattr(axle_cfg, "merge_gap_seconds", 30))
    min_axle = max(0.0, float(getattr(axle_cfg, "min_axle_seconds", 20)))

    if not points:
        return []
    if target_max > hard_max:
        target_max = hard_max
    points = sorted(points, key=lambda p: p["start"])

    merged: list[dict] = []
    for p in points:
        if merged and p["start"] - merged[-1]["end"] <= merge_gap and _same_event(merged[-1], p):
            merged[-1]["end"] = max(merged[-1]["end"], p["end"])
            quotes = (merged[-1].get("quotes") or []) + (p.get("quotes") or [])
            merged[-1]["quotes"] = list({q["sentence_id"]: q for q in quotes}.values())
            if (p["score"] or 0) > (merged[-1]["score"] or 0):
                merged[-1].update(score=p["score"], title=p["title"], reason=p["reason"],
                                  editorial=p.get("editorial") or {},
                                  evidence_ok=p.get("evidence_ok", True))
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
            for idx, (s, e) in enumerate(pieces, 1):
                piece = _with_part_labels(p, idx, len(pieces))
                piece["start"], piece["end"] = round(s, 2), round(e, 2)
                piece["quotes"] = _filter_quotes(p.get("quotes"), s, e)
                piece["reason"] = _rebuild_reason(p.get("reason"), s, e, sentences)                     or (piece.get("title") or "（本片段无可核实引用）")
                piece["evidence_ok"] = bool(piece["quotes"])
                axles.append(piece)
        elif dur >= min_axle:
            axles.append({**p, "start": round(span_start, 2), "end": round(span_end, 2)})

    repaired: list[dict] = []
    for a in axles:
        if float(a["end"]) - float(a["start"]) > hard_max + 1e-6:
            for s, e in _split_span(a["start"], a["end"], hard_max, target_min, sentences):
                piece = {**a, "start": round(s, 2), "end": round(e, 2)}
                piece["quotes"] = _filter_quotes(a.get("quotes"), s, e)
                repaired.append(piece)
        else:
            repaired.append(a)

    max_axles = max(1, int(getattr(axle_cfg, "max_axles", 100)))
    repaired.sort(key=lambda a: (-(a["score"] or 0), a["start"]))
    return repaired[:max_axles]


# ---------------- 静音点精修 ----------------

async def detect_silences(video_path, threshold_db: float = -35,
                          min_seconds: float = 0.4) -> list[dict]:
    cmd = [
        ffmpeg_bin(), "-nostdin", "-hide_banner", "-i", str(video_path),
        "-map", "0:a:0", "-vn",
        "-af", f"silencedetect=noise={threshold_db}dB:d={min_seconds}",
        "-f", "null", "-",
    ]
    try:
        _, stderr = await run_async(cmd, timeout=7200)
    except RuntimeError as exc:
        print(f"[axle] silencedetect 执行失败，跳过精修: {exc}")
        return []
    text = stderr.decode("utf-8", errors="ignore")
    starts = [float(x) for x in re.findall(r"silence_start: ([0-9.]+)", text)]
    ends = [float(x) for x in re.findall(r"silence_end: ([0-9.]+)", text)]
    duration = None
    if len(starts) > len(ends):
        try:
            info = await ffprobe_info(video_path)
            duration = float(info.get("duration") or 0) or None
        except (OSError, RuntimeError, ValueError):
            pass
    return [
        {"start": s, "end": e if e is not None else (duration or s)}
        for s, e in zip_longest(starts, ends) if s is not None
    ]


def refine_axle_bounds(axle: dict, silences: list[dict], pad: float = 0.3,
                       min_dur: float = 5.0) -> dict:
    start, end = float(axle["start"]), float(axle["end"])
    orig_start, orig_end = start, end
    quotes = axle.get("quotes") or []
    first_evidence = min((float(q["start"]) for q in quotes), default=orig_end)
    last_evidence = max((float(q["end"]) for q in quotes), default=orig_start)

    best_s = None
    for sil in silences:
        if start - 5 <= sil["start"] <= start + 10:
            if best_s is None or abs(sil["start"] - start) < abs(best_s["start"] - start):
                best_s = sil
    if best_s:
        cand = max(best_s["end"] + pad, orig_start)
        if cand <= min(end - min_dur, first_evidence):
            start = cand

    best_e = None
    for sil in silences:
        if end - 10 <= sil["start"] <= end + 5:
            if best_e is None or abs(sil["start"] - end) < abs(best_e["start"] - end):
                best_e = sil
    if best_e:
        cand = min(best_e["start"] - pad, orig_end)
        if cand >= max(start + min_dur, last_evidence):
            end = cand

    return {**axle, "start": round(start, 2), "end": round(end, 2)}


def recheck_lengths(axles: list[dict], axle_cfg,
                    sentences: list[dict] | None = None) -> list[dict]:
    """最终长度复核（无论是否检测到静音都要跑）。"""
    hard_max = float(getattr(axle_cfg, "hard_max_seconds", 3600))
    target_max = min(float(getattr(axle_cfg, "target_max_seconds", 3600)), hard_max)
    target_min = float(getattr(axle_cfg, "target_min_seconds", 30))
    min_axle = max(0.0, float(getattr(axle_cfg, "min_axle_seconds", 20)))
    out: list[dict] = []
    for a in axles:
        start, end = float(a["start"]), float(a["end"])
        if end - start < min_axle:
            continue
        if end - start > target_max + 1e-6:
            pieces = _split_span(start, end, target_max, target_min, sentences)
            for s, e in pieces:
                if e - s >= min_axle:
                    out.append({**a, "start": round(s, 2), "end": round(e, 2),
                                "quotes": _filter_quotes(a.get("quotes"), s, e),
                                "reason": _rebuild_reason(a.get("reason"), s, e, sentences)
                                or (a.get("title") or "")})
        else:
            out.append({**a, "start": round(start, 2), "end": round(end, 2)})
    return out


# ---------------- 主入口 ----------------

async def build_axles(client, video_path, asr_segments: list[dict], axle_cfg,
                      task_id: str = "", gpu_serial: bool = True,
                      text_concurrency: int = 1, runtime=None,
                      profile: dict | None = None, ledger=None,
                      model_name: str = "") -> tuple[list[dict], dict]:
    sentences = index_segments(asr_segments)
    sentences, oversized_splits = _explode_oversized(sentences, axle_cfg) if sentences else ([], 0)
    meta: dict = {
        "sentences": len(sentences),
        "points": 0,
        "blocks": 0,
        "warnings": [],
        "prompt_version": PROMPT_VERSION,
        "coarse_timestamps": False,
        "oversized_sentences_split": oversized_splits,
    }
    if oversized_splits:
        meta["warnings"].append(
            f"有 {oversized_splits} 个子句由超长单句细分而来（避免单请求超出上下文）")
    if not sentences:
        meta["warnings"].append("ASR 结果为空或时间戳非法，无法打轴")
        return [], meta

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
        gpu_serial=gpu_serial, text_concurrency=text_concurrency,
        runtime=runtime, profile=profile, ledger=ledger, model_name=model_name)
    meta["points"] = len(points)
    # F02：全部块都失败要明确失败（而不是产出 0 个轴再标"完成"）
    if coverage.total and len(coverage.failed) >= coverage.total:
        exc = AIError("所有分块的内容点分析均失败：" +
                      (coverage.failed[0]["error"] if coverage.failed else "无可用结果"))
        exc.coverage = coverage
        raise exc
    meta["coverage"] = coverage
    meta["warnings"].extend(warnings)
    if not points:
        return [], meta

    axles = merge_points(points, axle_cfg, sentences)
    silences = await detect_silences(
        video_path,
        float(getattr(axle_cfg, "silence_threshold_db", -35)),
        float(getattr(axle_cfg, "silence_min_seconds", 0.4)),
    )
    if silences:
        axles = [refine_axle_bounds(a, silences) for a in axles]
    axles = recheck_lengths(axles, axle_cfg, sentences)
    axles.sort(key=lambda a: a["start"])
    meta["axles"] = len(axles)
    return axles, meta
