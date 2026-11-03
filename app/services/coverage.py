"""覆盖率协议：唯一对象是 TaskCoverage。

审查结论（F01）指出旧实现有三处协议不一致：
1. ASR 清单用 src_start/src_end，覆盖率却读 start/end；
2. LLM 覆盖率把失败窗口也计入覆盖并集；
3. combine() 产出的是"阶段映射"形状，而 _finalize_status 又把它当平铺阶段字典用。

新协议只有一条链：
    各阶段 -> StageCoverage -> TaskCoverage -> 数据库/API/页面
任何地方都不再"再拼一次字典"。

块状态语义（F02）：
- success_with_points  成功且找到内容点
- success_empty        成功但确实没有值得切的内容（points: []，合法结果）
- partial_invalid      模型有返回但条目全部无效（结果不可用，计为降级）
- failed               协议无效 / 解析失败 / 输出截断 / 调用异常（可重试）
- pending              计划了但没处理（例如提前中断）
"""
from __future__ import annotations

import math
from typing import Any, Iterable

STAGE_ASR = "asr"
STAGE_LLM = "llm"

STATUS_SUCCESS_POINTS = "success_with_points"
STATUS_SUCCESS_EMPTY = "success_empty"
STATUS_SUCCESS = "success"
STATUS_DEGRADED = "partial_invalid"
STATUS_FAILED = "failed"
STATUS_PENDING = "pending"

_SUCCESS_STATUSES = {STATUS_SUCCESS_POINTS, STATUS_SUCCESS_EMPTY, STATUS_SUCCESS}
# 降级块也处理过（只是结果需要复核），计入覆盖但不计入 complete
_COVERED_STATUSES = _SUCCESS_STATUSES | {STATUS_DEGRADED}

TASK_COMPLETE = "complete"
TASK_PARTIAL = "partial"
TASK_UNKNOWN = "unknown"

STATUS_LABELS = {
    STATUS_SUCCESS_POINTS: "成功（有内容点）",
    STATUS_SUCCESS_EMPTY: "成功（无内容点）",
    STATUS_SUCCESS: "成功",
    STATUS_DEGRADED: "降级（条目全部无效）",
    STATUS_FAILED: "失败",
    STATUS_PENDING: "未处理",
}


def _finite(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def merge_intervals(intervals: Iterable[tuple[float, float]]) -> list[tuple[float, float]]:
    """合并重叠/相邻区间。"""
    items: list[tuple[float, float]] = []
    for start, end in intervals:
        s, e = _finite(start), _finite(end)
        if s is None or e is None or e <= s:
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


def _span(intervals: Iterable[tuple[float, float]]) -> float:
    return sum(e - s for s, e in merge_intervals(intervals))


class StageCoverage:
    """单个阶段（asr / llm）的覆盖率。"""

    def __init__(self, stage: str, *, total_seconds: float = 0.0,
                 items: list[dict] | None = None,
                 warnings: list[str] | None = None):
        self.stage = stage
        self.total_seconds = max(0.0, float(total_seconds or 0.0))
        self.items = list(items or [])
        self.warnings = list(warnings or [])

    # ---------- 构建 ----------

    @classmethod
    def from_items(cls, stage: str, items: list[dict], total_seconds: float,
                   warnings: list[str] | None = None) -> "StageCoverage":
        normalized = []
        for idx, item in enumerate(items or []):
            start = _finite(item.get("start"))
            end = _finite(item.get("end"))
            status = str(item.get("status") or STATUS_PENDING)
            if status not in STATUS_LABELS:
                status = STATUS_FAILED
            normalized.append({
                "key": str(item.get("key") or idx),
                "start": start,
                "end": end if (end is not None and start is not None and end > start) else start,
                "status": status,
                "error": str(item.get("error") or "")[:300],
            })
        return cls(stage, total_seconds=total_seconds, items=normalized, warnings=warnings)

    # ---------- 指标 ----------

    @property
    def total(self) -> int:
        return len(self.items)

    def _count(self, statuses: set[str]) -> int:
        return sum(1 for it in self.items if it["status"] in statuses)

    @property
    def ok(self) -> int:
        """已成功处理的块数（含降级：降级仍是"分析过"，只是结果要复核）。"""
        return self._count(_COVERED_STATUSES)

    @property
    def degraded(self) -> int:
        return self._count({STATUS_DEGRADED})

    @property
    def failed(self) -> list[dict]:
        return [it for it in self.items if it["status"] == STATUS_FAILED]

    @property
    def pending(self) -> list[dict]:
        return [it for it in self.items if it["status"] == STATUS_PENDING]

    @property
    def degraded_items(self) -> list[dict]:
        return [it for it in self.items if it["status"] == STATUS_DEGRADED]

    @property
    def covered_intervals(self) -> list[tuple[float, float]]:
        """只有真正成功的块才计入覆盖（失败/降级不掩盖缺口）。"""
        spans = []
        for it in self.items:
            if it["status"] in _COVERED_STATUSES:
                if it["start"] is not None and it["end"] is not None:
                    spans.append((it["start"], it["end"]))
        # 注意：区间是**媒体绝对坐标**（可能从 5.2 秒开始），
        # 不能按 [0, total_seconds] 裁剪——那会把偏移量当缺口（F01）。
        # 覆盖区间按定义是"计划区间"的子集，直接取长度即可。
        spans = [(max(0.0, s), e) for s, e in spans if e > s]
        return merge_intervals(spans)

    @property
    def covered_seconds(self) -> float:
        return round(_span(self.covered_intervals), 2)

    @property
    def ratio(self) -> float:
        if self.total_seconds > 0:
            return round(max(0.0, min(1.0, self.covered_seconds / self.total_seconds)), 3)
        if self.total:
            return round(self.ok / self.total, 3)
        return 1.0

    @property
    def complete(self) -> bool:
        return not self.failed and not self.pending and not self.degraded and self.ratio >= 0.999

    # ---------- 序列化 ----------

    def to_dict(self) -> dict:
        return {
            "stage": self.stage,
            "total": self.total,
            "ok": self.ok,
            "degraded": self.degraded,
            "covered_seconds": self.covered_seconds,
            "total_seconds": round(self.total_seconds, 2),
            "ratio": self.ratio,
            "complete": self.complete,
            "failed": [
                {"key": it["key"], "start": it["start"], "end": it["end"], "error": it["error"]}
                for it in self.failed
            ],
            "degraded_items": [
                {"key": it["key"], "start": it["start"], "end": it["end"], "error": it["error"]}
                for it in self.degraded_items
            ],
            "pending": [
                {"key": it["key"], "start": it["start"], "end": it["end"]}
                for it in self.pending
            ],
            "covered_intervals": [[s, e] for s, e in self.covered_intervals],
            "warnings": self.warnings[:50],
        }

    @classmethod
    def from_dict(cls, d: dict) -> "StageCoverage":
        items = []
        for entry in d.get("failed") or []:
            items.append({"key": entry.get("key"), "start": entry.get("start"),
                          "end": entry.get("end"), "status": STATUS_FAILED,
                          "error": entry.get("error")})
        for entry in d.get("degraded_items") or []:
            items.append({"key": entry.get("key"), "start": entry.get("start"),
                          "end": entry.get("end"), "status": STATUS_DEGRADED,
                          "error": entry.get("error")})
        for entry in d.get("pending") or []:
            items.append({"key": entry.get("key"), "start": entry.get("start"),
                          "end": entry.get("end"), "status": STATUS_PENDING})
        # 成功块只保留区间（合成 key），足以重建覆盖并集
        for idx, span in enumerate(d.get("covered_intervals") or []):
            try:
                start, end = float(span[0]), float(span[1])
            except (TypeError, ValueError, IndexError):
                continue
            items.append({"key": f"covered-{idx}", "start": start, "end": end,
                          "status": STATUS_SUCCESS})
        return cls(str(d.get("stage") or ""),
                   total_seconds=d.get("total_seconds") or 0.0,
                   items=items,
                   warnings=d.get("warnings") or [])


class TaskCoverage:
    """任务级覆盖率：数据库/API/页面唯一消费对象。"""

    def __init__(self, stages: dict[str, StageCoverage] | None = None,
                 *, status: str | None = None, notes: list[str] | None = None,
                 force_partial: bool = False):
        self.stages = dict(stages or {})
        self._status = status
        self.notes = list(notes or [])
        # 某个阶段的身份无法确认（例如旧缓存没有覆盖率）时，显式标记为不完整
        self.force_partial = bool(force_partial)

    # ---------- 指标 ----------

    @property
    def ratio(self) -> float:
        if self._status == TASK_UNKNOWN or not self.stages:
            return 0.0 if self._status != TASK_UNKNOWN else 0.0
        return round(min(st.ratio for st in self.stages.values()), 3)

    @property
    def partial(self) -> bool:
        if self._status == TASK_UNKNOWN:
            return False
        return self.force_partial or any(not st.complete for st in self.stages.values())

    @property
    def status(self) -> str:
        if self._status == TASK_UNKNOWN:
            return TASK_UNKNOWN
        return TASK_PARTIAL if self.partial else TASK_COMPLETE

    @property
    def known(self) -> bool:
        return self.status != TASK_UNKNOWN

    def stage(self, name: str) -> StageCoverage | None:
        return self.stages.get(name)

    def failed_intervals(self) -> list[tuple[float, float]]:
        spans: list[tuple[float, float]] = []
        for st in self.stages.values():
            for item in st.failed + st.pending:
                if item.get("start") is not None and item.get("end") is not None:
                    spans.append((item["start"], item["end"]))
        return merge_intervals(spans)

    def summary(self) -> str:
        parts = []
        for name in (STAGE_ASR, STAGE_LLM):
            st = self.stages.get(name)
            if st is None or not st.total:
                continue
            label = "转写" if name == STAGE_ASR else "内容分析"
            pct = st.ratio * 100
            detail = f"{label}覆盖 {pct:.0f}%（{st.ok}/{st.total} 块）"
            extra = []
            if st.failed:
                extra.append(f"失败 {len(st.failed)}")
            if st.degraded:
                extra.append(f"降级 {len(st.degraded)}")
            if st.pending:
                extra.append(f"未处理 {len(st.pending)}")
            if extra:
                detail += "，" + "、".join(extra)
            parts.append(detail)
        if not parts and self.status == TASK_UNKNOWN:
            return "覆盖率未知（历史任务没有覆盖率记录）"
        return "；".join(parts)

    # ---------- 序列化 ----------

    def to_dict(self) -> dict:
        payload = {
            "version": 2,
            "status": self.status,
            "ratio": self.ratio,
            "partial": self.partial,
            "known": self.known,
            "summary": self.summary(),
            "stages": {name: st.to_dict() for name, st in self.stages.items()},
            "notes": self.notes[:50],
            "force_partial": self.force_partial,
        }
        payload["failed_intervals"] = [[s, e] for s, e in self.failed_intervals()]
        return payload

    @classmethod
    def from_dict(cls, data: Any) -> "TaskCoverage":
        """反序列化。旧格式（无 version/stages）一律视为未知，不伪造 100%。"""
        if not isinstance(data, dict):
            return cls(status=TASK_UNKNOWN)
        if data.get("version") != 2 or not isinstance(data.get("stages"), dict):
            return cls(status=TASK_UNKNOWN,
                       notes=["旧版覆盖率格式，无法确认完整性"])
        stages = {}
        for name, payload in data["stages"].items():
            if isinstance(payload, dict):
                payload.setdefault("stage", name)
                stages[name] = StageCoverage.from_dict(payload)
        return cls(stages, force_partial=bool(data.get("force_partial")))

    @classmethod
    def unknown(cls, reason: str = "") -> "TaskCoverage":
        return cls(status=TASK_UNKNOWN, notes=[reason] if reason else [])


# ---------------- 领域构建器 ----------------


def build_asr_coverage(chunks: list[dict], failures: dict[str, str] | None = None,
                       total_seconds: float = 0.0,
                       statuses: dict[str, str] | None = None) -> StageCoverage:
    """ASR 覆盖率。时间字段统一取 src_start/src_end（兼容旧的 start/end）。"""
    failures = failures or {}
    statuses = statuses or {}
    items = []
    for idx, chunk in enumerate(chunks or []):
        name = str(chunk.get("name") or chunk.get("key") or f"chunk-{idx}")
        start = _finite(chunk.get("src_start", chunk.get("start")))
        end = _finite(chunk.get("src_end", chunk.get("end")))
        if name in failures:
            status, error = STATUS_FAILED, failures[name]
        elif name in statuses:
            status, error = statuses[name], ""
        else:
            status, error = STATUS_SUCCESS, ""
        items.append({"key": name, "start": start, "end": end,
                      "status": status, "error": error})
    return StageCoverage.from_items(STAGE_ASR, items, total_seconds)


def build_llm_coverage(blocks: list[dict], results: dict[str, dict],
                       total_seconds: float,
                       warnings: list[str] | None = None) -> StageCoverage:
    """LLM 覆盖率。只有成功块（含合法的"没有内容点"）计入覆盖。"""
    items = []
    for idx, block in enumerate(blocks or []):
        key = str(block.get("key") or idx)
        outcome = results.get(key) or {}
        status = str(outcome.get("status") or STATUS_PENDING)
        items.append({
            "key": key,
            "start": block.get("start"),
            "end": block.get("end"),
            "status": status,
            "error": str(outcome.get("error") or ""),
        })
    return StageCoverage.from_items(STAGE_LLM, items, total_seconds, warnings=warnings)


def combine(stages: dict[str, StageCoverage]) -> TaskCoverage:
    """合并阶段。任一阶段失败/降级/未处理，任务就是 partial。"""
    return TaskCoverage({k: v for k, v in stages.items() if isinstance(v, StageCoverage)})


# ---------------- 兼容入口（供旧调用点过渡） ----------------


def is_partial(coverage: TaskCoverage | dict | None) -> bool:
    if isinstance(coverage, dict):
        return bool(coverage.get("partial"))
    if isinstance(coverage, TaskCoverage):
        return coverage.partial
    return False


def summarize(coverage: TaskCoverage | dict | None) -> str:
    if isinstance(coverage, dict):
        return str(coverage.get("summary") or "")
    if isinstance(coverage, TaskCoverage):
        return coverage.summary()
    return ""
