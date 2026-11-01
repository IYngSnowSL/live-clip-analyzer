"""覆盖率与部分失败记录（交接文档 R05 / E04）。

设计：每个阶段（asr / llm）都产出同一形状的覆盖率字典：

    {
      "total": 8,                 # 总块/窗数
      "ok": 7,                    # 成功数
      "failed": [{"name": "...", "start": 0.0, "end": 600.0, "error": "..."}],
      "covered_seconds": 4200.0,  # 已成功覆盖的媒体时长（区间合并去重）
      "total_seconds": 7200.0,
      "ratio": 0.583
    }

原则：
- 空白静音块（转写成功但没内容）算“成功”，与真正失败区分；
- 部分失败不能显示无条件“完成”，上层据此把状态落成 partial；
- 覆盖率只统计时间区间去重后的并集，避免重叠窗口重复计数。
"""
from __future__ import annotations

import math

STAGES = ("asr", "llm")


def merge_intervals(intervals: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """合并重叠/相邻区间，返回按起点排序的并集。"""
    items = []
    for start, end in intervals:
        try:
            s, e = float(start), float(end)
        except (TypeError, ValueError):
            continue
        if not (math.isfinite(s) and math.isfinite(e)) or e <= s:
            continue
        items.append((s, e))
    if not items:
        return []
    items.sort()
    merged = [items[0]]
    for s, e in items[1:]:
        ls, le = merged[-1]
        if s <= le + 1e-6:
            merged[-1] = (ls, max(le, e))
        else:
            merged.append((s, e))
    return merged


def _span(intervals: list[tuple[float, float]]) -> float:
    return sum(e - s for s, e in merge_intervals(intervals))


def build_stage_coverage(total: int, ok: int, failed: list[dict],
                         covered: list[tuple[float, float]],
                         total_seconds: float) -> dict:
    covered_seconds = round(_span(covered), 2)
    total_seconds = round(float(total_seconds or 0.0), 2)
    ratio = 1.0
    if total_seconds > 0:
        ratio = max(0.0, min(1.0, covered_seconds / total_seconds))
    elif total:
        ratio = max(0.0, min(1.0, ok / total))
    return {
        "total": int(total),
        "ok": int(ok),
        "failed": failed,
        "covered_seconds": covered_seconds,
        "total_seconds": total_seconds,
        "ratio": round(ratio, 3),
    }


def build_asr_coverage(chunks: list[dict], failed_names: dict[str, str],
                       total_seconds: float) -> dict:
    """chunks: [{index, name, start, end}]；failed_names: {name: error}。"""
    failed = []
    covered = []
    for chunk in chunks:
        name = str(chunk.get("name") or "")
        if name in failed_names:
            failed.append({
                "name": name,
                "start": round(float(chunk.get("start") or 0.0), 2),
                "end": round(float(chunk.get("end") or 0.0), 2),
                "error": str(failed_names[name])[:300],
            })
        else:
            covered.append((chunk.get("start") or 0.0, chunk.get("end") or 0.0))
    return build_stage_coverage(len(chunks), len(chunks) - len(failed), failed,
                                covered, total_seconds)


def build_llm_coverage(windows: list[dict], failed: list[dict],
                       total_seconds: float) -> dict:
    """windows: [{start, end}]；failed: [{start, end, error}]。"""
    ok_windows = len(windows) - len(failed)
    covered = [(w.get("start") or 0.0, w.get("end") or 0.0) for w in windows]
    return build_stage_coverage(len(windows), max(0, ok_windows), failed,
                                covered, total_seconds)


def combine(coverages: dict[str, dict]) -> dict:
    """把多阶段覆盖合并成一层：最差阶段决定整体比例。"""
    present = {k: v for k, v in coverages.items() if isinstance(v, dict)}
    if not present:
        return {}
    ratio = min(float(v.get("ratio", 1.0)) for v in present.values())
    return {
        "stages": present,
        "ratio": round(ratio, 3),
        "partial": is_partial(present),
    }


def is_partial(coverages: dict[str, dict]) -> bool:
    for stage in coverages.values():
        if not isinstance(stage, dict):
            continue
        if int(stage.get("failed_total") or len(stage.get("failed") or [])) > 0:
            return True
        if float(stage.get("ratio", 1.0)) < 0.999:
            return True
    return False


def summarize(coverages: dict[str, dict]) -> str:
    """生成一句人能看懂的话（部分失败时必须明确说出来）。"""
    parts = []
    for name in STAGES:
        stage = coverages.get(name)
        if not isinstance(stage, dict) or not stage.get("total"):
            continue
        failed = stage.get("failed") or []
        ratio = float(stage.get("ratio", 1.0))
        if failed:
            parts.append(
                f"{name.upper()} 覆盖 {ratio * 100:.0f}%（{stage.get('ok')}/{stage.get('total')}，"
                f"失败 {len(failed)} 块）")
        else:
            parts.append(f"{name.upper()} 覆盖 {ratio * 100:.0f}%")
    return "；".join(parts)


def failed_intervals(coverages: dict[str, dict]) -> list[tuple[float, float]]:
    """所有阶段失败的媒体区间（供前端高亮“这段没分析到”）。"""
    out: list[tuple[float, float]] = []
    for stage in coverages.values():
        if not isinstance(stage, dict):
            continue
        for item in stage.get("failed") or []:
            try:
                out.append((float(item.get("start")), float(item.get("end"))))
            except (TypeError, ValueError):
                continue
    return merge_intervals(out)
