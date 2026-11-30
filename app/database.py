"""SQLite 连接与初始化。

推倒重建后（ADR-0006）的数据模型只有两张业务表：
- tasks：分析任务
- axles：打轴结果（唯一产物表）

本轮新增列（可恢复状态 / 诊断，S2 + E02 + E04）：
- tasks.duration        媒体时长（复核与导出校验的上限来源）
- tasks.stage           当前阶段（asr / llm / export），用于展示“卡在哪一步”
- tasks.coverage        覆盖率与失败清单（JSON）
- tasks.config_snapshot 任务启动时的配置快照（JSON，不含密钥）
- tasks.srt_version     字幕版本标记（重打轴后是否已刷新，R21）

迁移策略：只做“缺列则加”，不删列、不改旧数据；旧库可继续使用。
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

DB_PATH: str | None = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    video_path TEXT NOT NULL,
    danmaku_path TEXT,
    offset_seconds REAL DEFAULT 0,
    status TEXT DEFAULT 'pending',
    progress INTEGER DEFAULT 0,
    message TEXT DEFAULT '',
    srt_path TEXT,
    created_at TEXT DEFAULT (datetime('now','localtime')),
    updated_at TEXT DEFAULT (datetime('now','localtime'))
);

CREATE TABLE IF NOT EXISTS axles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL,
    axle_index INTEGER NOT NULL,
    start REAL NOT NULL,
    end REAL NOT NULL,
    title TEXT,
    reason TEXT,
    score REAL,
    danmaku_peaks TEXT,
    reviewed INTEGER DEFAULT 0,
    review_start REAL,
    review_end REAL,
    review_title TEXT,
    created_at TEXT DEFAULT (datetime('now','localtime')),
    UNIQUE(task_id, axle_index)
);

CREATE INDEX IF NOT EXISTS idx_axles_task ON axles(task_id);

-- 旧设计遗留表：推倒重建后废弃（代码不再引用），启动时清理
DROP TABLE IF EXISTS scenes;
DROP TABLE IF EXISTS topic_segments;
DROP TABLE IF EXISTS candidates;
"""

TASK_COLUMNS = {
    "srt_path": "TEXT",
    "duration": "REAL",
    "stage": "TEXT",
    "coverage": "TEXT",
    "config_snapshot": "TEXT",
    "srt_version": "TEXT",
}

AXLE_COLUMNS = {
    "danmaku_peaks": "TEXT",
    # F03：结构化原话证据（[{sentence_id,text,use,start,end}]）
    "quotes": "TEXT",
    "evidence_ok": "INTEGER DEFAULT 1",
    "editorial": "TEXT",
    "screen_text": "TEXT",
}


def _ensure_columns(conn: sqlite3.Connection, table: str,
                    columns: dict[str, str]) -> list[str]:
    existing = [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]
    added = []
    for name, ddl in columns.items():
        if name not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")
            added.append(name)
    return added


def init_db(db_path: str | Path) -> None:
    global DB_PATH
    DB_PATH = str(db_path)
    Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    try:
        conn.executescript(SCHEMA)
        _ensure_columns(conn, "tasks", TASK_COLUMNS)
        _ensure_columns(conn, "axles", AXLE_COLUMNS)
        conn.commit()
    finally:
        conn.close()


def get_conn() -> sqlite3.Connection:
    if DB_PATH is None:
        raise RuntimeError("数据库未初始化，请先调用 init_db()")
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn
