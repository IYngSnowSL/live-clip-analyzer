"""处理身份、缓存键与块级结果账本（F06）。

问题的本质不是"少一层缓存"，而是**缺少身份**：
同路径素材被换掉、ASR 参数变了、模型换了，旧结果却还能被复用。

三层身份：
- source_identity   素材身份：规范路径 + 大小 + mtime + 首尾内容指纹
- asr_identity      转写身份：素材身份 + 模型/设备/参数 + 分块清单 + 应用版本
- llm_identity      分析身份：转写身份 + 文本模型 + 提示词版本 + 窗口/预算参数

块级账本 llm_blocks.json 记录每个块的签名、状态与结果：
签名 = 模型 + 提示词版本 + 块文本 + 输出上限。命中且状态可复用才复用，
失败块不会被当成成功，也不会因为"整份缓存存在"就跳过重算。
"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path
from typing import Any

HEAD_BYTES = 4 * 1024 * 1024
TAIL_BYTES = 1024 * 1024
REUSABLE_STATUSES = {"success_with_points", "success_empty"}


def digest(payload: Any) -> str:
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def _file_digest(path: Path) -> str:
    h = hashlib.sha256()
    size = path.stat().st_size
    with open(path, "rb") as f:
        h.update(f.read(HEAD_BYTES))
        if size > HEAD_BYTES + TAIL_BYTES:
            f.seek(-TAIL_BYTES, os.SEEK_END)
            h.update(f.read(TAIL_BYTES))
    return h.hexdigest()[:24]


def source_identity(path: str | Path) -> dict:
    """素材身份。读不到文件时返回 unknown，且**不**当作可复用。"""
    p = Path(path)
    try:
        st = p.stat()
    except OSError as exc:
        return {"path": str(p), "status": "unknown", "error": f"{type(exc).__name__}: {exc}"}
    try:
        content = _file_digest(p)
    except OSError as exc:
        content = "unknown:" + type(exc).__name__
    return {
        "path": str(p.resolve()) if p.exists() else str(p),
        "size": int(st.st_size),
        "mtime_ns": int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9))),
        "content": content,
        "status": "known",
    }


def asr_identity(cfg, source: dict, manifest: dict | None, app_version: str = "") -> dict:
    asr_cfg = getattr(cfg, "asr", None)
    payload = {
        "source": source,
        "app_version": app_version,
        "engine": str(getattr(asr_cfg, "engine", "") or ""),
        "model_path": str(getattr(asr_cfg, "local_model_path", "") or ""),
        "device": str(getattr(asr_cfg, "local_device", "") or ""),
        "compute": str(getattr(asr_cfg, "local_compute_type", "") or ""),
        "beam": int(getattr(asr_cfg, "local_beam_size", 5) or 5),
        "batched": bool(getattr(asr_cfg, "local_batched", True)),
        "vad": float(getattr(asr_cfg, "local_vad_threshold", 0.4) or 0.4),
        "hotwords": str(getattr(asr_cfg, "local_hotwords", "") or ""),
        "chunk_seconds": int(getattr(asr_cfg, "chunk_seconds", 1800) or 1800),
        # V06：字幕宽度会改变断句结果，必须进身份
        "subtitle_max_chars": int(getattr(asr_cfg, "subtitle_max_chars", 30) or 30),
        "chunks": [[c.get("name"), c.get("src_start"), c.get("src_end")]
                   for c in (manifest or {}).get("chunks") or []],
    }
    return {"payload": payload, "digest": digest(payload)}


def llm_identity(cfg, asr_meta: dict, axle_cfg, prompt_version: str,
                 app_version: str = "") -> dict:
    ai = getattr(cfg, "ai", None)
    # V06：用**生效**端点（endpoints.llm 可覆盖全局），否则改端点不会让缓存失效
    eps = getattr(ai, "endpoints", None)
    eps = eps if isinstance(eps, dict) else {}
    ep = eps.get("llm") if isinstance(eps.get("llm"), dict) else {}
    ep = ep or {}
    effective_base = str(ep.get("base_url") or "") or str(getattr(ai, "base_url", "") or "")
    payload = {
        "asr": (asr_meta or {}).get("digest"),
        "app_version": app_version,
        "base_url": effective_base,
        "llm_model": str(getattr(ai, "llm_model", "") or ""),
        "prompt_version": prompt_version,
        "window_seconds": int(getattr(axle_cfg, "window_seconds", 600) or 600),
        "overlap_seconds": int(getattr(axle_cfg, "overlap_seconds", 60) or 60),
        "prompt_token_budget": int(getattr(axle_cfg, "prompt_token_budget", 6000) or 6000),
        "output_reserve_tokens": int(getattr(axle_cfg, "output_reserve_tokens", 1200) or 1200),
        "target_min_seconds": float(getattr(axle_cfg, "target_min_seconds", 30) or 30),
        "target_max_seconds": float(getattr(axle_cfg, "target_max_seconds", 3600) or 3600),
        "hard_max_seconds": float(getattr(axle_cfg, "hard_max_seconds", 3600) or 3600),
        "merge_gap_seconds": float(getattr(axle_cfg, "merge_gap_seconds", 30) or 30),
        "min_axle_seconds": float(getattr(axle_cfg, "min_axle_seconds", 20) or 20),
    }
    return {"payload": payload, "digest": digest(payload)}


def block_signature(block_text: str, model: str, prompt_version: str,
                    max_tokens: int) -> str:
    return digest({
        "text": block_text,
        "model": model,
        "prompt_version": prompt_version,
        "max_tokens": int(max_tokens),
    })


def atomic_write_json(path: str | Path, payload: Any) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(p.parent), prefix=".id-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, p)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def read_json(path: str | Path) -> Any:
    p = Path(path)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


class BlockLedger:
    """LLM 块级结果账本：只复用"签名相同且状态可复用"的块。"""

    VERSION = 2

    def __init__(self, path: str | Path | None = None, *, identity_digest: str = ""):
        self.path = Path(path) if path else None
        self.identity_digest = identity_digest
        self._data: dict = {"version": self.VERSION, "identity": identity_digest,
                            "blocks": {}}
        if self.path is not None:
            loaded = read_json(self.path)
            if isinstance(loaded, dict) and loaded.get("version") == self.VERSION:
                if loaded.get("identity") == identity_digest:
                    self._data = loaded
                else:
                    # 身份变了：旧结论一律不可复用（保留文件便于诊断，不静默继承）
                    self._data["discarded"] = "identity_changed"

    def get(self, signature: str) -> dict | None:
        entry = (self._data.get("blocks") or {}).get(signature)
        if not isinstance(entry, dict):
            return None
        if entry.get("status") not in REUSABLE_STATUSES:
            return None
        return entry

    def put(self, signature: str, payload: dict) -> None:
        self._data.setdefault("blocks", {})[signature] = payload

    @property
    def reused(self) -> int:
        return int(self._data.get("reused") or 0)

    def note_reuse(self) -> None:
        self._data["reused"] = self.reused + 1

    def save(self) -> None:
        if self.path is None:
            return
        atomic_write_json(self.path, self._data)

    def stats(self) -> dict:
        blocks = self._data.get("blocks") or {}
        return {
            "total": len(blocks),
            "reusable": sum(1 for b in blocks.values()
                            if isinstance(b, dict) and b.get("status") in REUSABLE_STATUSES),
            "reused": self.reused,
            "discarded": self._data.get("discarded") or "",
        }
