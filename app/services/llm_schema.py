"""提示词预算、句子编号与模型输出校验（S3 / F02 / F03）。

三件事分开做，避免"用大量正则清洗掩盖错误结果"：

1. estimate_tokens / build_window_block：把时间窗字幕编号成
   [NNN] 起-止 文本，并按**块内 ID 集合**交给模型。分块时把系统提示、任务指令、
   输出预留与安全余量一起算进预算（F06），不再只看字幕文本。
2. validate_points：只认本次请求实际发送的句子 ID；ID 必须是整数；
   区间必须完整落在本块内；原话引用结构化并逐条核实（F03）。
   坏条目逐条跳过并留下诊断，不整批崩溃。
3. 解析结果分成 ok / empty / all_invalid / protocol_invalid 四种，
   交给覆盖率区分"真的没内容"和"模型没按协议回答"（F02）。
"""
from __future__ import annotations

import math
import re
from typing import Any, Iterable, Mapping

CJK_RANGES = (
    (0x3040, 0x30FF),
    (0x3400, 0x4DBF),
    (0x4E00, 0x9FFF),
    (0xAC00, 0xD7AF),
    (0xF900, 0xFAFF),
    (0xFF00, 0xFFEF),
)

PARSE_OK = "ok"
PARSE_EMPTY = "empty"
PARSE_ALL_INVALID = "all_invalid"
PARSE_PROTOCOL_INVALID = "protocol_invalid"

_REF_RE = re.compile(r"\[(\d{1,7})\]")


def estimate_tokens(text: str) -> int:
    """保守估算：CJK 1 token/字，其余 4 字符/token，向上取整。"""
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
    seconds = max(0, int(seconds))
    h = seconds // 3600
    m = (seconds % 3600) // 60
    s = seconds % 60
    return f"{h:02d}:{m:02d}:{s:02d}"


def format_ts_ms(seconds: float) -> str:
    value = max(0.0, float(seconds))
    ms = int(round((value - int(value)) * 1000))
    return f"{format_ts(int(value))}.{ms:03d}"


def index_segments(segments: Iterable[dict], start_id: int = 1) -> list[dict]:
    """给每个句子分配稳定 ID，并丢弃时间戳非法的句子。"""
    out: list[dict] = []
    sid = start_id
    for seg in segments:
        try:
            start = float(seg.get("start"))
            end = float(seg.get("end"))
        except (TypeError, ValueError):
            continue
        if not (math.isfinite(start) and math.isfinite(end)) or end <= start:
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
                       token_budget: int, *, fixed_tokens: int = 0,
                       max_ids: int | None = None) -> list[dict]:
    """把一个时间窗内的字幕整理成若干子块，每块不超过 token 预算。

    fixed_tokens：系统提示 + 任务指令 + 输出预留 + 安全余量的估算值，
    必须从预算里先扣掉（F06：不能只算字幕文本）。
    """
    selected = [s for s in sentences if s["end"] > start and s["start"] < end]
    if max_ids is not None and len(selected) > max_ids:
        selected = selected[:max_ids]
    if not selected:
        return []
    budget = max(128, int(token_budget) - max(0, int(fixed_tokens)))
    blocks: list[dict] = []
    cur: list[dict] = []
    cur_tokens = 0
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
        "sentence_count": len(segs),
    }


# ---------------- 校验（F03） ----------------


def _finite(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def _int_id(value: Any) -> int | None:
    """句子 ID 只接受整数（1.9 这类小数直接拒绝，而不是截断）。"""
    num = _finite(value)
    if num is None:
        return None
    if abs(num - round(num)) > 1e-9:
        return None
    return int(round(num))


def _norm(text: str) -> str:
    return re.sub(r"\s+", "", str(text or "")).lower()


def _parse_ts(value: Any) -> float | None:
    text = str(value or "").strip()
    if not text:
        return None
    m = re.match(r"^(?:(\d+):)?(?:(\d{1,2}):)?(\d{1,2}(?:\.\d+)?)$", text)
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


EDITORIAL_CATEGORIES = {
    "humor": "搞笑", "reaction": "反应", "story": "叙事", "opinion": "观点",
    "gameplay": "游戏", "interaction": "互动", "other": "其他",
}


def _editorial(item: dict, *, allowed_ids: set[int], tag: str) -> tuple[dict, list[str]]:
    result = {}
    warnings = []
    for key, limit in (("summary", 160), ("hook", 120), ("event", 45)):
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            cleaned, issues = _sanitize_reason(value, allowed_ids=allowed_ids, tag=tag)
            result[key] = re.sub(r"\s+", " ", cleaned).strip()[:limit]
            warnings.extend(issues)
    category = item.get("category")
    if isinstance(category, str) and category in EDITORIAL_CATEGORIES:
        result["category"] = category
    tags = item.get("tags")
    if isinstance(tags, list):
        cleaned_tags = [re.sub(r"\s+", " ", value).strip()[:20]
                        for value in tags if isinstance(value, str) and value.strip()]
        result["tags"] = list(dict.fromkeys(cleaned_tags))[:5]
    return result, warnings


def _validate_quotes(raw_quotes: Any, *, allowed_ids: set[int],
                     sentences: Mapping[int, dict], start: float, end: float,
                     tag: str) -> tuple[list[dict], list[str], bool]:
    """结构化原话证据校验。返回 (合法引用, 警告, 是否全部无效)。"""
    warnings: list[str] = []
    if raw_quotes is None:
        return [], [], False
    if not isinstance(raw_quotes, list):
        return [], [f"{tag} quotes 不是数组，已忽略"], True
    accepted: list[dict] = []
    accepted_ids: set[int] = set()
    seen = 0
    for idx, quote in enumerate(raw_quotes):
        if not isinstance(quote, dict):
            warnings.append(f"{tag} quotes[{idx}] 不是对象，已丢弃")
            continue
        seen += 1
        sid = _int_id(quote.get("sentence_id", quote.get("sentenceId", quote.get("id"))))
        text = str(quote.get("text") or "").strip()
        use = str(quote.get("use") or "").strip()[:40]
        if sid is None or sid not in allowed_ids:
            warnings.append(f"{tag} quotes[{idx}] 引用了块外/非法句子 ID，已丢弃")
            continue
        sentence = sentences.get(sid)
        if sentence is None:
            warnings.append(f"{tag} quotes[{idx}] 句子不存在，已丢弃")
            continue
        if "text" not in quote:
            text = sentence["text"]
        if not text or _norm(text) not in _norm(sentence["text"]):
            warnings.append(f"{tag} quotes[{idx}] 原话与该句原文不匹配，已丢弃")
            continue
        if sentence["start"] < start - 0.01 or sentence["end"] > end + 0.01:
            warnings.append(f"{tag} quotes[{idx}] 引用落在轴区间之外，已丢弃")
            continue
        if sid not in accepted_ids and len(accepted) < 4:
            accepted.append({"sentence_id": sid, "text": text, "use": use,
                             "start": sentence["start"], "end": sentence["end"]})
            accepted_ids.add(sid)
    all_invalid = seen > 0 and not accepted
    return accepted, warnings, all_invalid


def _sanitize_reason(reason: str, *, allowed_ids: set[int], tag: str) -> tuple[str, list[str]]:
    """自由文本里的 [NNN] 引用也要核实；不存在的 ID 直接摘掉（F03）。"""
    warnings: list[str] = []
    bad: list[str] = []

    def repl(match: re.Match) -> str:
        sid = int(match.group(1))
        if sid in allowed_ids:
            return match.group(0)
        bad.append(match.group(0))
        return ""

    cleaned = _REF_RE.sub(repl, reason or "")
    if bad:
        warnings.append(f"{tag} 摘掉了 {len(bad)} 个不存在的句子引用：{'、'.join(bad[:5])}")
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned).strip()
    return cleaned, warnings


def validate_points(payload: Any, *, block_ids: Iterable[int],
                    sentences: Mapping[int, dict],
                    block_start: float, block_end: float,
                    media_start: float, media_end: float,
                    score_min: float = 5.0) -> tuple[list[dict], list[str], str]:
    """逐条校验模型返回。

    只使用本次请求发送的 block_ids（不再用全片 id_index）；区间必须完整落在块内。
    返回 (合法点, 警告, 解析结果类型)。
    """
    allowed_ids = {int(i) for i in block_ids}
    warnings: list[str] = []

    if not isinstance(payload, dict):
        return [], ["模型返回不是 JSON 对象（协议无效）"], PARSE_PROTOCOL_INVALID
    raw_points = payload.get("points")
    if raw_points is None:
        raw_points = payload.get("items")
    if not isinstance(raw_points, list):
        return [], ["模型返回缺少 points 数组（协议无效）"], PARSE_PROTOCOL_INVALID
    if not raw_points:
        return [], [], PARSE_EMPTY

    out: list[dict] = []
    seen = 0
    for idx, item in enumerate(raw_points):
        tag = f"points[{idx}]"
        if not isinstance(item, dict):
            warnings.append(f"{tag} 不是对象，已跳过")
            continue
        seen += 1

        start_id = item.get("start_id", item.get("startId"))
        end_id = item.get("end_id", item.get("endId"))
        start = end = None
        ids_used: list[int] = []
        if start_id is not None or end_id is not None:
            s_id, e_id = _int_id(start_id), _int_id(end_id)
            if s_id is None or e_id is None:
                warnings.append(f"{tag} 句子 ID 不是整数（{start_id!r}/{end_id!r}），已跳过")
                continue
            if s_id not in allowed_ids or e_id not in allowed_ids:
                warnings.append(f"{tag} 引用了本块之外的句子 ID {s_id}/{e_id}，已跳过")
                continue
            if e_id < s_id:
                warnings.append(f"{tag} 句子 ID 顺序倒置（{s_id} > {e_id}），已跳过")
                continue
            start = sentences[s_id]["start"]
            end = sentences[e_id]["end"]
            ids_used = list(range(s_id, e_id + 1))
        else:
            start = _finite(item.get("start")) if item.get("start") is not None else _parse_ts(item.get("start"))
            end = _finite(item.get("end")) if item.get("end") is not None else _parse_ts(item.get("end"))
            if start is None or end is None:
                warnings.append(f"{tag} 起止时间缺失或非有限数值，已跳过")
                continue

        if end <= start:
            warnings.append(f"{tag} 起止时间倒置，已跳过")
            continue
        # 必须完整落在本块内（不能用"完全不相交"这种宽松判断）
        if start < block_start - 0.01 or end > block_end + 0.01:
            warnings.append(
                f"{tag} 超出本块范围 {block_start:.1f}~{block_end:.1f}（{start:.1f}~{end:.1f}），已跳过")
            continue
        if start < media_start - 0.01 or end > media_end + 0.01:
            warnings.append(f"{tag} 超出媒体边界，已跳过")
            continue

        score = _finite(item.get("score"))
        if score is None or score < 0 or score > 10:
            warnings.append(f"{tag} 分数非法（{item.get('score')!r}），已跳过")
            continue
        if score < score_min:
            continue

        quotes, quote_warnings, all_quotes_invalid = _validate_quotes(
            item.get("quotes"), allowed_ids=allowed_ids, sentences=sentences,
            start=start, end=end, tag=tag)
        warnings.extend(quote_warnings)

        allowed_for_point = set(ids_used) if ids_used else {
            sid for sid, s in sentences.items()
            if s["start"] >= start - 0.01 and s["end"] <= end + 0.01
        }
        reason, reason_warnings = _sanitize_reason(
            str(item.get("reason") or ""), allowed_ids=allowed_for_point, tag=tag)
        warnings.extend(reason_warnings)
        editorial, editorial_warnings = _editorial(item, allowed_ids=allowed_for_point, tag=tag)
        warnings.extend(editorial_warnings)

        # V09：完全没有 quotes 也意味着"证据未核实"，不能当成已验证
        if not quotes:
            warnings.append(f"{tag} 缺少可核实原话证据（evidence_ok=false）")
        evidence_ok = bool(quotes) and not all_quotes_invalid
        out.append({
            "start": round(start, 2),
            "end": round(end, 2),
            "title": str(item.get("title") or "").strip()[:60],
            "reason": reason.strip(),
            "score": round(score, 2),
            "sentence_ids": ids_used,
            "quotes": quotes,
            "evidence_ok": evidence_ok,
            "editorial": editorial,
        })

    if not out:
        # 有效但低于门槛的项属于正常筛除；格式或边界异常才算降级。
        return [], warnings, PARSE_ALL_INVALID if warnings else PARSE_EMPTY
    return out, warnings, PARSE_OK
