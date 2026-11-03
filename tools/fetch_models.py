r"""下载并校验本项目需要的本地模型权重（准备阶段联网，运行阶段离线）。

用法：
    python -X utf8 tools/fetch_models.py 4b --dest E:\AIModels\live-clip-analyzer --threads 16
    python -X utf8 tools/fetch_models.py 9b --dest E:\AIModels\live-clip-analyzer

设计要点（对应任务书 G 节）：
- 固定仓库、revision、文件名、字节数与 SHA-256，不接受"名字近似"的替代文件；
- 主源 huggingface.co 不可达时使用官方镜像 modelscope.cn（同一个 Unsloth 仓库），
  下载完成必须重算 SHA-256 与清单一致才算成功；
- 多连接分段下载 + 每段断点续传，单片失败只重试该片；
- 状态写入 <dest>/.download/<job>.status.json，便于外部观察进度。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import ssl
import sys
import threading
import time
import urllib.request
from pathlib import Path

MANIFEST = {
    "4b": {
        "repo": "unsloth/Qwen3.5-4B-GGUF",
        "revision": "e87f176479d0855a907a41277aca2f8ee7a09523",
        "file": "Qwen3.5-4B-Q4_K_M.gguf",
        "size": 2740937888,
        "sha256": "00fe7986ff5f6b463e62455821146049db6f9313603938a70800d1fb69ef11a4",
        "sources": [
            "https://www.modelscope.cn/models/{repo}/resolve/master/{file}",
            "https://huggingface.co/{repo}/resolve/{revision}/{file}",
        ],
    },
    "9b": {
        "repo": "unsloth/Qwen3.5-9B-GGUF",
        "revision": "3885219b6810b007914f3a7950a8d1b469d598a5",
        "file": "Qwen3.5-9B-Q4_K_M.gguf",
        "size": 5680522464,
        "sha256": "03b74727a860a56338e042c4420bb3f04b2fec5734175f4cb9fa853daf52b7e8",
        "sources": [
            "https://www.modelscope.cn/models/{repo}/resolve/master/{file}",
            "https://huggingface.co/{repo}/resolve/{revision}/{file}",
        ],
    },
}

CTX = ssl.create_default_context()


def write_status(path: Path, payload: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(8 * 1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def fetch_range(url: str, start: int, end: int, part: Path, stop: threading.Event) -> None:
    """下载 [start, end] 到 part（断点续传：已有字节数即偏移）。"""
    total = end - start + 1
    have = part.stat().st_size if part.exists() else 0
    while have < total and not stop.is_set():
        req = urllib.request.Request(url, headers={
            "Range": "bytes=%d-%d" % (start + have, end),
            "User-Agent": "live-clip-analyzer-fetch",
        })
        with urllib.request.urlopen(req, timeout=90, context=CTX) as resp:
            with open(part, "ab") as f:
                while have < total and not stop.is_set():
                    chunk = resp.read(4 * 1024 * 1024)
                    if not chunk:
                        break
                    f.write(chunk)
                    have += len(chunk)


def download(job: str, dest: Path, threads: int) -> int:
    spec = MANIFEST[job]
    dest.mkdir(parents=True, exist_ok=True)
    work = dest / ".download"
    work.mkdir(parents=True, exist_ok=True)
    status_path = work / (job + ".status.json")
    target = dest / spec["file"]
    size = spec["size"]

    if target.exists() and target.stat().st_size == size:
        digest = sha256_of(target)
        ok = digest == spec["sha256"]
        write_status(status_path, {"state": "done", "bytes": size, "total": size,
                                   "sha256": digest, "sha256_ok": ok,
                                   "expected": spec["sha256"], "path": str(target)})
        print(json.dumps({"state": "done", "sha256_ok": ok, "path": str(target),
                          "sha256": digest}, ensure_ascii=False))
        return 0 if ok else 3

    # 选一个可用源
    url = ""
    for template in spec["sources"]:
        candidate = template.format(repo=spec["repo"], revision=spec["revision"],
                                    file=spec["file"])
        try:
            req = urllib.request.Request(candidate, headers={
                "Range": "bytes=0-15", "User-Agent": "live-clip-analyzer-fetch"})
            with urllib.request.urlopen(req, timeout=25, context=CTX) as resp:
                # 必须真的读到字节（HF 常见：头能回但正文挂住）
                if resp.status in (200, 206) and len(resp.read(16)) > 0:
                    url = candidate
                    break
        except Exception as exc:  # noqa: BLE001
            print(f"[fetch] 源不可用 {candidate[:80]}… {type(exc).__name__}", flush=True)
    if not url:
        write_status(status_path, {"state": "failed", "error": "no reachable source"})
        return 2

    threads = max(1, min(int(threads), 32))
    span = size // threads
    bounds = []
    for i in range(threads):
        start = i * span
        end = size - 1 if i == threads - 1 else (start + span - 1)
        bounds.append((start, end))

    stop = threading.Event()
    started = time.time()

    def runner(idx: int, start: int, end: int) -> None:
        part = work / f"{job}.part{idx:02d}"
        for attempt in range(30):
            if stop.is_set():
                return
            try:
                fetch_range(url, start, end, part, stop)
                if part.exists() and part.stat().st_size == end - start + 1:
                    return
            except Exception:  # noqa: BLE001
                time.sleep(2 + attempt)

    workers = [threading.Thread(target=runner, args=(i, s, e), daemon=True)
               for i, (s, e) in enumerate(bounds)]
    for w in workers:
        w.start()

    while any(w.is_alive() for w in workers):
        time.sleep(3)
        done = sum(min((work / f"{job}.part{i:02d}").stat().st_size
                       if (work / f"{job}.part{i:02d}").exists() else 0, e - s + 1)
                   for i, (s, e) in enumerate(bounds))
        elapsed = max(0.1, time.time() - started)
        write_status(status_path, {
            "state": "running", "source": url, "bytes": done, "total": size,
            "mbps": round(done / elapsed / 1e6, 2), "elapsed": round(elapsed, 1),
        })

    # 合并
    tmp = target.with_suffix(target.suffix + ".merging")
    with open(tmp, "wb") as out:
        for i in range(threads):
            part = work / f"{job}.part{i:02d}"
            with open(part, "rb") as f:
                for block in iter(lambda: f.read(8 * 1024 * 1024), b""):
                    out.write(block)
    os.replace(tmp, target)
    for i in range(threads):
        try:
            (work / f"{job}.part{i:02d}").unlink()
        except OSError:
            pass

    digest = sha256_of(target)
    ok = digest == spec["sha256"] and target.stat().st_size == size
    write_status(status_path, {"state": "done" if ok else "hash_mismatch",
                               "bytes": target.stat().st_size, "total": size,
                               "sha256": digest, "sha256_ok": ok,
                               "expected": spec["sha256"], "path": str(target)})
    print(json.dumps({"state": "done" if ok else "hash_mismatch", "path": str(target),
                      "sha256": digest, "sha256_ok": ok}, ensure_ascii=False))
    return 0 if ok else 3


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("job", choices=sorted(MANIFEST))
    ap.add_argument("--dest", default=r"E:\AIModels\live-clip-analyzer")
    ap.add_argument("--threads", type=int, default=16)
    args = ap.parse_args()
    return download(args.job, Path(args.dest), args.threads)


if __name__ == "__main__":
    sys.exit(main())
