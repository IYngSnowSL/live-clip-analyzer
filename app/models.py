"""数据访问层：任务 / 轴（axles）。"""
from __future__ import annotations

import json
import uuid
from typing import Any

from .database import get_conn


def _row_to_dict(row) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


# ---------------- 任务 ----------------

def create_task(video_path: str, danmaku_path: str | None,
                offset_seconds: float, duration: float | None = None,
                config_snapshot: dict | None = None) -> dict[str, Any]:
    task_id = uuid.uuid4().hex[:12]
    conn = get_conn()
    try:
        conn.execute(
            "INSERT INTO tasks (id, video_path, danmaku_path, offset_seconds, "
            "duration, config_snapshot) VALUES (?,?,?,?,?,?)",
            (task_id, video_path, danmaku_path, offset_seconds,
             duration,
             json.dumps(config_snapshot, ensure_ascii=False) if config_snapshot else None),
        )
        conn.commit()
        return get_task(task_id)
    finally:
        conn.close()


def create_tasks_batch(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """批量创建（R11）：整批在一个事务里写入，任一条失败则整体回滚。"""
    created_ids: list[str] = []
    conn = get_conn()
    try:
        with conn:  # 事务：异常自动回滚
            for row in rows:
                task_id = uuid.uuid4().hex[:12]
                snap = row.get("config_snapshot")
                conn.execute(
                    "INSERT INTO tasks (id, video_path, danmaku_path, offset_seconds, "
                    "duration, config_snapshot) VALUES (?,?,?,?,?,?)",
                    (task_id, row["video_path"], row.get("danmaku_path"),
                     float(row.get("offset_seconds") or 0.0), row.get("duration"),
                     json.dumps(snap, ensure_ascii=False) if snap else None),
                )
                created_ids.append(task_id)
    finally:
        conn.close()
    return [t for t in (get_task(i) for i in created_ids) if t]


def get_task(task_id: str) -> dict[str, Any] | None:
    conn = get_conn()
    try:
        row = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        return _parse_task(row)
    finally:
        conn.close()


def list_tasks() -> list[dict[str, Any]]:
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT * FROM tasks ORDER BY created_at DESC, rowid DESC").fetchall()
        return [_parse_task(r) for r in rows]
    finally:
        conn.close()


def _parse_task(row) -> dict[str, Any] | None:
    d = _row_to_dict(row)
    if d is None:
        return None
    for key in ("coverage", "config_snapshot"):
        if d.get(key):
            try:
                d[key] = json.loads(d[key])
            except (TypeError, ValueError):
                d[key] = None
        else:
            d[key] = None
    return d


def delete_task(task_id: str) -> None:
    conn = get_conn()
    try:
        conn.execute("DELETE FROM axles WHERE task_id=?", (task_id,))
        conn.execute("DELETE FROM tasks WHERE id=?", (task_id,))
        conn.commit()
    finally:
        conn.close()


# update_task 允许写入的列白名单（防注入任意列名）
_TASK_UPDATE_FIELDS = {
    "status", "progress", "message", "srt_path", "duration",
    "stage", "coverage", "config_snapshot", "srt_version",
}

_JSON_TASK_FIELDS = {"coverage", "config_snapshot"}


def update_task(task_id: str, **fields: Any) -> None:
    fields = {k: v for k, v in fields.items() if k in _TASK_UPDATE_FIELDS}
    if not fields:
        return
    for key in list(fields):
        if key in _JSON_TASK_FIELDS and fields[key] is not None and not isinstance(fields[key], str):
            fields[key] = json.dumps(fields[key], ensure_ascii=False)
    keys = list(fields)
    sql = "UPDATE tasks SET " + ", ".join(f"{k}=?" for k in keys) + \
        ", updated_at=datetime('now','localtime') WHERE id=?"
    conn = get_conn()
    try:
        conn.execute(sql, [fields[k] for k in keys] + [task_id])
        conn.commit()
    finally:
        conn.close()


def transition_task(task_id: str, from_statuses: list[str], to_status: str,
                    message: str | None = None, progress: int | None = None,
                    stage: str | None = None) -> bool:
    """原子状态跃迁（R03）：只有当前状态在 from_statuses 里才成功，返回是否抢到。

    用一条带条件的 UPDATE 完成“检查 + 抢占”，多请求并发也只会有一个成功。
    """
    if not from_statuses:
        return False
    placeholders = ",".join("?" for _ in from_statuses)
    sets = ["status=?", "updated_at=datetime('now','localtime')"]
    params: list[Any] = [to_status]
    if message is not None:
        sets.append("message=?")
        params.append(message)
    if progress is not None:
        sets.append("progress=?")
        params.append(int(progress))
    if stage is not None:
        sets.append("stage=?")
        params.append(stage)
    params.append(task_id)
    params.extend(from_statuses)
    sql = "UPDATE tasks SET " + ", ".join(sets) + \
        f" WHERE id=? AND status IN ({placeholders})"
    conn = get_conn()
    try:
        cur = conn.execute(sql, params)
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def mark_interrupted_tasks() -> int:
    """启动时把上次进程遗留的 running/pending 任务标记为失败，返回受影响行数。"""
    conn = get_conn()
    try:
        cur = conn.execute(
            "UPDATE tasks SET status='failed', message='服务重启，任务中断', "
            "updated_at=datetime('now','localtime') WHERE status IN ('running','pending')"
        )
        conn.commit()
        return cur.rowcount
    finally:
        conn.close()


# ---------------- 轴（打轴结果） ----------------

AXLE_FIELDS = [
    "task_id", "axle_index", "start", "end", "title", "reason", "score",
    "danmaku_peaks", "quotes", "evidence_ok", "editorial",
]


def save_axles(task_id: str, axles: list[dict[str, Any]]) -> None:
    """按 task 覆盖写入打轴结果（事务内删除+插入）。"""
    conn = get_conn()
    try:
        with conn:
            conn.execute("DELETE FROM axles WHERE task_id=?", (task_id,))
            for a in axles:
                values = []
                for f in AXLE_FIELDS:
                    val = task_id if f == "task_id" else a.get(f)
                    if isinstance(val, (list, dict)):
                        val = json.dumps(val, ensure_ascii=False)
                    values.append(val)
                placeholders = ",".join("?" for _ in AXLE_FIELDS)
                sql = f"INSERT INTO axles ({','.join(AXLE_FIELDS)}) VALUES ({placeholders})"
                conn.execute(sql, values)
    finally:
        conn.close()


def _parse_axle(row) -> dict[str, Any]:
    d = _row_to_dict(row) or {}
    for field, default in (("danmaku_peaks", []), ("quotes", []), ("editorial", {}), ("screen_text", {})):
        try:
            value = json.loads(d[field]) if d.get(field) else default
        except (TypeError, ValueError):
            value = default
        d[field] = value if isinstance(value, type(default)) else default
    d["evidence_ok"] = bool(d.get("evidence_ok", 1))
    start = d["review_start"] if d.get("review_start") is not None else d["start"]
    end = d["review_end"] if d.get("review_end") is not None else d["end"]
    if d["screen_text"].get("start") != start or d["screen_text"].get("end") != end:
        d["screen_text"] = {}
    return d


def get_axles(task_id: str) -> list[dict[str, Any]]:
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT * FROM axles WHERE task_id=? ORDER BY axle_index ASC", (task_id,)
        ).fetchall()
        return [_parse_axle(r) for r in rows]
    finally:
        conn.close()


def get_axle(task_id: str, axle_id: int) -> dict[str, Any] | None:
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT * FROM axles WHERE id=? AND task_id=?", (axle_id, task_id)
        ).fetchone()
        return _parse_axle(row) if row else None
    finally:
        conn.close()


def update_axle_review(task_id: str, axle_id: int, **fields: Any) -> bool:
    """更新复核值。返回是否命中该轴（R02：不存在的轴要能报 404）。"""
    allowed = {"review_start", "review_end", "review_title", "reviewed"}
    fields = {k: v for k, v in fields.items() if k in allowed}
    if not fields:
        return False
    fields["reviewed"] = 1
    keys = list(fields)
    sql = "UPDATE axles SET " + ", ".join(f"{k}=?" for k in keys) + \
        " WHERE id=? AND task_id=?"
    conn = get_conn()
    try:
        cur = conn.execute(sql, [fields[k] for k in keys] + [axle_id, task_id])
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def save_screen_text(task_id: str, axle_id: int, result: dict[str, Any]) -> bool:
    conn = get_conn()
    try:
        with conn:
            cursor = conn.execute(
                "UPDATE axles SET screen_text=? WHERE task_id=? AND id=? "
                "AND COALESCE(review_start, start)=? AND COALESCE(review_end, end)=?",
                (json.dumps(result, ensure_ascii=False), task_id, axle_id, result["start"], result["end"]))
            return cursor.rowcount == 1
    finally:
        conn.close()


def count_axles(task_id: str) -> int:
    conn = get_conn()
    try:
        row = conn.execute("SELECT COUNT(*) AS n FROM axles WHERE task_id=?",
                           (task_id,)).fetchone()
        return int(row["n"]) if row else 0
    finally:
        conn.close()
