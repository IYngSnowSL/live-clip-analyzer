"""下载并解压固定版本的 llama.cpp Windows 二进制（准备阶段联网，运行期离线）。

用法：
    python -X utf8 tools/fetch_runtime.py cpu            # 24 MB，纯 CPU，最快可用
    python -X utf8 tools/fetch_runtime.py cuda           # 287 + 391 MB，需要 CUDA 12.4 运行库

产物落在 <root>/runtime/llama-<flavour>/，不写进仓库。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import ssl
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

RELEASE = "b12069"
BASE = f"https://github.com/ggml-org/llama.cpp/releases/download/{RELEASE}"
ASSETS = {
    "cpu": ["llama-b12069-bin-win-cpu-x64.zip"],
    "cuda": ["llama-b12069-bin-win-cuda-12.4-x64.zip",
             "cudart-llama-bin-win-cuda-12.4-x64.zip"],
}
ROOT = Path(os.environ.get("LCA_RUNTIME_ROOT", r"E:\AIModels\live-clip-analyzer"))
CTX = ssl.create_default_context()


def safe_download(url: str, dest: Path) -> Path:
    """按 Content-Length 判断完成，支持断点续传。"""
    part = dest.with_suffix(dest.suffix + ".part")
    if dest.exists() and dest.stat().st_size > 0:
        return dest
    have = part.stat().st_size if part.exists() else 0
    last_report = 0.0
    retries = 0
    while True:
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": "live-clip-analyzer-runtime",
                "Range": "bytes=%d-" % have,
            })
            with urllib.request.urlopen(req, timeout=90, context=CTX) as resp:
                if resp.status == 200 and have > 0:
                    # 服务端忽略了 Range：不能续传追加，否则文件会被写坏
                    print("  … 服务端未支持断点续传，从头重下", flush=True)
                    part.unlink(missing_ok=True)
                    have = 0
                total = int(resp.headers.get("content-length") or 0) + have
                with open(part, "ab") as f:
                    while True:
                        chunk = resp.read(1024 * 1024)
                        if not chunk:
                            break
                        f.write(chunk)
                        have += len(chunk)
                        if time.time() - last_report > 5:
                            print(f"  … {have / 1e6:.1f} MB / {total / 1e6:.0f} MB", flush=True)
                            last_report = time.time()
            retries = 0
        except Exception as exc:  # noqa: BLE001
            # GitHub 资产会莫名其妙掐断连接：续传重试，最多 50 次
            retries += 1
            print(f"  … 连接中断（{type(exc).__name__}），续传第 {retries} 次", flush=True)
            if retries > 50:
                raise
            time.sleep(2)
            have = part.stat().st_size if part.exists() else 0
            continue
        if total and have < total:
            continue  # 断线续传
        os.replace(part, dest)
        return dest


def extract(zip_path: Path, target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path) as zf:
        zf.extractall(target)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("flavour", choices=sorted(ASSETS))
    args = ap.parse_args()
    work = ROOT / ".download"
    work.mkdir(parents=True, exist_ok=True)
    target = ROOT / "runtime" / f"llama-{args.flavour}"
    for name in ASSETS[args.flavour]:
        print(f"[runtime] 下载 {name}", flush=True)
        zip_path = work / name
        for attempt in range(3):
            zip_path = safe_download(f"{BASE}/{name}", zip_path)
            if zipfile.is_zipfile(zip_path):
                break
            # 之前的中断续传可能写出坏包：删掉重下，不能带病解压
            print(f"[runtime] {name} 校验失败，删除重下（第 {attempt + 1} 次）", flush=True)
            zip_path.unlink(missing_ok=True)
        print(f"[runtime] 解压 {name}", flush=True)
        extract(zip_path, target)
    server = target / "llama-server.exe"
    info = {"flavour": args.flavour, "release": RELEASE, "target": str(target),
            "llama_server": str(server), "exists": server.exists(),
            "zip_sha256": {n: hashlib.sha256((work / n).read_bytes()).hexdigest()
                           for n in ASSETS[args.flavour]}}
    (ROOT / "runtime" / f"{args.flavour}.json").write_text(
        json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(info, ensure_ascii=False))
    return 0 if server.exists() else 1


if __name__ == "__main__":
    sys.exit(main())
