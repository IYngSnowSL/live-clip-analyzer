"""提示词预算、句子编号与模型输出校验（交接文档 S3 / R09 / R10）。

三件事分开做，避免“用大量正则清洗掩盖错误结果”：
1. estimate_tokens：保守估算输入 token（中日韩字符按 1 token/字，其余按 4 字符/token）；
2. build_window_block：把时间窗内的字幕编号成 [NNN] HH:MM:SS-HH:MM:SS 文本，
   并在超预算时按句子边界切分成多个子窗口（不截断句子）；
3. validate_points：逐条校验模型返回（类型 / 有限数值 / 分数范围 / 起止顺序 /
   窗口与媒体边界 / 句子引用），坏条目跳过并留下诊断，不让整批崩溃。
"""
from __future__ import annotations

import math
from typing import Any, Iterable

CJK_RANGES = (
    (0x3040, 0x30FF),   # 日文假名
    (0x3400, 0x4DBF),
    (0x4E00, 0x9FFF),
    (0xAC00, 0xD7AF),   # 韩文
    (0xF900, 0xFAFF),
    (0xFF00, 0xFFEF),   # 全角标点
)


def estimate_tokens(text: str) -> int:
    """保守估算 token 数：CJK 按 1 token/字，其余按 4 字符/token，向上取整。"""
    text = text or ""
    if not text:
        return 0
    cjk = 0
    other = 0
    for ch in text:
        code = ord(ch)
        if any(lo <= code <= hi for lo, hi in CJK_RANGES):
            cjk += 1
        else:
            other += 1
    return cjk + int(math.ceil(other / 4.0))


def format_ts(seconds: float) -> str:
    """秒 -> HH:MM:SS（与 ffmpeg_utils.format_ts 同格式，避免循环依赖）。"""
    seconds = max(0, int(seconds))
    h = seconds // 3600
    m = (seconds % 3600) // 60
    s = seconds % 60
    return f"{h:02d}:{m:02d}:{s:02d}"


def format_ts_ms(seconds: float) -> str:
    """秒 -> HH:MM:SS.mmm，用于给模型展示起止精确到百毫秒的边界。"""
    value = max(0.0, float(seconds))
    ms = int(round((value - int(value)) * 1000))
    base = format_ts(int(value))
    return f"{base}.{ms:03d}"


def index_segments(segments: Iterable[dict], start_id: int = 1) -> list[dict]:
    """给每个句子分配稳定 ID，并保证 start/end 是有限且有序的数值。"""
    out: list[dict] = []
    sid = start_id
    for seg in segments:
        try:
            start = float(seg.get("start"))
            end = float(seg.get("end"))
        except (TypeError, ValueError):
            continue
        if not (math.isfinite(start) and math.isfinite(end)):
            continue
        if end <= start:
            continue
        text = str(seg.get("text") or "").strip()
        if not text:
            continue
        out.append({"id": sid, "start": start, "end": end, "text": text})
        sid += 1
    return out


def format_line(seg: dict) -> str:
    return (f"[{seg['id']:03d}] {format_ts_ms(seg['start'])}-"
            f"{format_ts_ms(seg['end'])} {seg['text']}")


def build_window_block(sentences: list[dict], start: float, end: float,
                       token_budget: int) -> list[dict]:
    """把一个时间窗内的字幕整理成若干子块，每块不超过 token 预算。

    返回 [{"start": 句1.start, "end": 句N.end, "text": 编号文本, "ids": [..]}]。
    按句子边界切分，不截断句子；单句超预算时独占一块（不丢内容）。
    """
    selected = [s for s in sentences if s["end"] > start and s["start"] < end]
    if not selected:
        return []
    blocks: list[dict] = []
    cur: list[dict] = []
    cur_tokens = 0
    budget = max(256, int(token_budget))
    for seg in selected:
        line = format_line(seg)
        cost = estimate_tokens(line) + 1
        if cur and cur_tokens + cost > budget:
            blocks.append(_make_block(cur))
            cur = []
            cur_tokens = 0
        cur.append(seg)
        cur_tokens += cost
    if cur:
        blocks.append(_make_block(cur))
    return blocks


def _make_block(segs: list[dict]) -> dict:
    return {
        "start": segs[0]["start"],
        "end": segs[-1]["end"],
        "text": "\n".join(format_line(s) for s in segs),
        "ids": [s["id"] for s in segs],
    }


def _finite(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def validate_points(payload: Any, *, window_start: float, window_end: float,
                    media_start: float, media_end: float,
                    id_index: dict[int, dict], score_min: float = 5.0,
                    ) -> tuple[list[dict], list[str]]:
    """逐条校验模型返回的内容点。返回 (合法点, 警告列表)。

    必须容忍坏数据：类型错、NaN、分数越界、倒置区间、引用不存在的句子、
    时间落在窗口/媒体之外——逐条跳过并记录原因，绝不整批抛异常。
    """
    warnings: list[str] = []
    if not isinstance(payload, dict):
        return [], ["模型返回不是 JSON 对象"]
    raw_points = payload.get("points")
    if raw_points is None:
        raw_points = payload.get("items")
    if not isinstance(raw_points, list):
        return [], ["模型返回缺少 points 数组"]

    out: list[dict] = []
    for idx, item in enumerate(raw_points):
        tag = f"points[{idx}]"
        if not isinstance(item, dict):
            warnings.append(f"{tag} 不是对象，已跳过")
            continue
        # 1) 时间：优先句子 ID（可靠性最高），退化到时间戳
        start_id = item.get("start_id", item.get("startId"))
        end_id = item.get("end_id", item.get("endId"))
        start = end = None
        ids_used: list[int] = []
        if start_id is not None or end_id is not None:
            s_id = _finite(start_id)
            e_id = _finite(end_id)
            if s_id is None or e_id is None:
                warnings.append(f"{tag} 句子 ID 不是数值，已跳过")
                continue
            s_id, e_id = int(s_id), int(e_id)
            if s_id not in id_index or e_id not in id_index:
                warnings.append(f"{tag} 引用了窗口内不存在的句子 ID {s_id}/{e_id}，已跳过")
                continue
            start = id_index[s_id]["start"]
            end = id_index[e_id]["end"]
            ids_used = list(range(s_id, e_id + 1)) if e_id >= s_id else []
        else:
            start = _finite(item.get("start"))
            end = _finite(item.get("end"))
            if start is None or end is None:
                # 兼容 HH:MM:SS 字符串
                start = _parse_ts(item.get("start"))
                end = _parse_ts(item.get("end"))
            if start is None or end is None:
                warnings.append(f"{tag} 起止时间缺失或非有限数值，已跳过")
                continue

        # 2) 顺序与边界
        if end <= start:
            warnings.append(f"{tag} 起止时间倒置（{start} -> {end}），已跳过")
            continue
        if end <= window_start or start >= window_end:
            warnings.append(f"{tag} 完全落在窗口 {window_start:.1f}~{window_end:.1f} 之外，已跳过")
            continue
        if start < media_start - 0.5 or end > media_end + 0.5:
            warnings.append(f"{tag} 超出媒体边界，已跳过（{start:.1f}~{end:.1f}）")
            continue
        start = max(media_start, min(start, media_end))
        end = max(media_start, min(end, media_end))

        # 3) 分数
        score = _finite(item.get("score"))
        if score is None:
            warnings.append(f"{tag} 分数不是有限数值，已跳过")
            continue
        if score < 0 or score > 10:
            warnings.append(f"{tag} 分数 {score} 越界（0~10），已跳过")
            continue
        if score < score_min:
            continue  # 低分是正常过滤，不算警告

        title = str(item.get("title") or "").strip()[:60]
        reason = str(item.get("reason") or "").strip()
        out.append({
            "start": round(start, 2),
            "end": round(end, 2),
            "title": title,
            "reason": reason,
            "score": round(score, 2),
            "sentence_ids": ids_used,
        })
    return out, warnings


_TS_RE = None


def _parse_ts(value: Any) -> float | None:
    """解析 HH:MM:SS / MM:SS / 纯秒数。"""
    import re
    global _TS_RE
    if _TS_RE is None:
        _TS_RE = re.compile(r"^(?:(\d+):)?(?:(\d{1,2}):)?(\d{1,2}(?:\.\d+)?)$")
    text = str(value or "").strip()
    if not text:
        return None
    m = _TS_RE.match(text)
    if not m:
        return None
    a, b, c = m.groups()
    try:
        if a is not None and b is not None:
            return int(a) * 3600 + int(b) * 60 + float(c)
        if b is not None:
            return int(b) * 60 + float(c)
        return float(c)
    except (TypeError, ValueError):
        return None
