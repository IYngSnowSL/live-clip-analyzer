"""B 站 XML 弹幕：流式解析（大文件低内存）+ 密度聚合 + 轴内峰值查找。

弹幕格式：<d p="time,mode,size,color,timestamp,pool,uid,rowid">文本</d>
p 的第一个字段 = 弹幕出现时间（相对视频的秒数，浮点）。

R17：峰值必须落在轴区间内。旧实现按整分钟桶取中点，轴为 0~24 秒时可能返回 30 秒，
点了会跳出当前切片。现在默认在轴区间内做**秒级**直方图，只返回区间内的真实峰值。
"""
from __future__ import annotations

import math
import xml.etree.ElementTree as ET
from pathlib import Path


def parse_danmaku(path: str | Path, offset_seconds: float = 0.0) -> list[dict]:
    """流式解析弹幕 XML，返回 [{t, text}]（t 为应用偏移后的秒数）。

    非法时间戳直接丢弃，不再一律记成 0 秒（否则所有坏数据会堆在片头）。
    """
    out: list[dict] = []
    try:
        for _event, elem in ET.iterparse(str(path), events=("end",)):
            if elem.tag == "d":
                p = (elem.get("p") or "").split(",")
                try:
                    raw = float(p[0])
                except (ValueError, IndexError):
                    elem.clear()
                    continue
                t = raw + float(offset_seconds or 0.0)
                if not math.isfinite(t) or t < 0:
                    elem.clear()
                    continue
                out.append({"t": round(t, 1), "text": (elem.text or "").strip()})
                elem.clear()
    except ET.ParseError as exc:
        raise ValueError(f"弹幕 XML 解析失败: {exc}") from exc
    return out


def build_density(danmaku: list[dict], bin_seconds: int = 60,
                  max_seconds: float | None = None) -> list[int]:
    """按分钟聚合弹幕数量，返回列表（索引 = 桶序号）。

    max_seconds 给出时限制桶数量，避免异常时间戳把数组撑爆。
    """
    bin_seconds = max(1, int(bin_seconds))
    if not danmaku:
        return []
    times = [d["t"] for d in danmaku if isinstance(d.get("t"), (int, float))]
    if not times:
        return []
    top = max(times)
    if max_seconds is not None and math.isfinite(max_seconds) and max_seconds > 0:
        top = min(top, float(max_seconds))
    size = int(top // bin_seconds) + 1
    density = [0] * size
    for t in times:
        if t < 0 or t > top:
            continue
        idx = int(t // bin_seconds)
        if 0 <= idx < size:
            density[idx] += 1
    return density


def find_peaks(density: list[int], start: float, end: float,
               bin_seconds: int = 60, top_k: int = 3) -> list[dict]:
    """兼容旧接口：从分钟密度里取峰值，并把时间钳制在轴区间内（R17）。"""
    if not density:
        return []
    bin_seconds = max(1, int(bin_seconds))
    a = max(0, int(float(start) // bin_seconds))
    b = min(int(float(end) // bin_seconds), len(density) - 1)
    cands = []
    for m in range(a, b + 1):
        if density[m] > 0:
            t = m * bin_seconds + bin_seconds / 2.0
            t = min(max(t, float(start)), float(end))
            cands.append({"t": round(t, 1), "count": density[m]})
    cands.sort(key=lambda x: -x["count"])
    return cands[:top_k]


def peaks_in_range(danmaku: list[dict], start: float, end: float,
                   top_k: int = 3, bin_seconds: float | None = None) -> list[dict]:
    """轴区间内的弹幕峰值：秒级（或按时长自适应的细粒度）直方图。

    - 只统计 [start, end] 内的弹幕；
    - 返回时间保证落在区间内；
    - 轴很短（<60 秒）时用 1 秒桶，长轴自动放大桶宽以控制候选数量。
    """
    try:
        start = float(start)
        end = float(end)
    except (TypeError, ValueError):
        return []
    if not math.isfinite(start) or not math.isfinite(end) or end <= start:
        return []
    span = end - start
    if bin_seconds is None:
        bin_seconds = 1.0 if span <= 60 else max(1.0, span / 60.0)
    bin_seconds = max(0.5, float(bin_seconds))

    buckets: dict[int, int] = {}
    for d in danmaku:
        t = d.get("t")
        if not isinstance(t, (int, float)) or not math.isfinite(float(t)):
            continue
        if t < start or t > end:
            continue
        idx = int((t - start) // bin_seconds)
        buckets[idx] = buckets.get(idx, 0) + 1
    if not buckets:
        return []
    cands = []
    for idx, count in buckets.items():
        centre = start + (idx + 0.5) * bin_seconds
        centre = min(max(centre, start), end)
        cands.append({"t": round(centre, 1), "count": count,
                      "range": [round(start + idx * bin_seconds, 1),
                                round(min(start + (idx + 1) * bin_seconds, end), 1)],
                      "bin_seconds": round(bin_seconds, 2)})
    cands.sort(key=lambda x: (-x["count"], x["t"]))
    return cands[:top_k]
