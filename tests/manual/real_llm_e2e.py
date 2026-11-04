"""真机 L4 冒烟：真实 Whisper + 真实 llama.cpp 文本模型 + 真实 FFmpeg。

前提（准备阶段已完成）：
- 4B 权重经 SHA-256 校验：E:\AIModels\live-clip-analyzer\Qwen3.5-4B-Q4_K_M.gguf
- llama.cpp Windows 二进制：tools/fetch_runtime.py cpu（或 cuda）

做法：把 @@inference.runtime@@ 设成 managed，把 llama-server 作为**本程序管理的子进程**，
让 GPU 阶段协调器负责 prepare（启动并等就绪）与 release（终止并确认退出）。
跑完还会检查 8080 端口是否真的关闭——这是 F05「卸载确认」的真机证据。

用法：
    python -X utf8 tests/manual/real_llm_e2e.py
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests" / "manual"))

ROOT = Path(r"E:\AIModels\live-clip-analyzer")
GGUF = ROOT / "Qwen3.5-4B-Q4_K_M.gguf"
FFMPEG = Path(r"D:\ffmpeg\ffmpeg-master-latest-win64-gpl-shared\bin\ffmpeg.exe")
WHISPER = Path(r"D:\AdobE\VideoCaptioner\resource\bin\Faster-Whisper-XXL\faster-whisper-xxl.exe")
WHISPER_MODEL = Path(r"D:\AdobE\VideoCaptioner\AppData\models\faster-whisper-large-v2")
PORT = 18080
os.environ["PATH"] = str(FFMPEG.parent) + os.pathsep + os.environ.get("PATH", "")

from app import config as config_module  # noqa: E402
from app import models  # noqa: E402
from app.database import init_db  # noqa: E402
from app.workers import task_runner  # noqa: E402

import real_local_e2e  # noqa: E402  复用 TTS/视频合成


def find_server() -> Path | None:
    for flavour in ("llama-cuda", "llama-cpu"):
        candidate = ROOT / "runtime" / flavour / "llama-server.exe"
        if candidate.exists():
            return candidate
    return None


def port_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def main() -> int:
    server = find_server()
    if not server:
        print(json.dumps({"ok": False, "reason": "没有 llama-server.exe",
                          "hint": "python -X utf8 tools/fetch_runtime.py cpu"},
                         ensure_ascii=False))
        return 2
    if not GGUF.exists():
        print(json.dumps({"ok": False, "reason": "缺少已校验的 4B 权重"}, ensure_ascii=False))
        return 2
    if not (FFMPEG.exists() and WHISPER.exists() and WHISPER_MODEL.exists()):
        print(json.dumps({"ok": False, "reason": "缺少 ffmpeg 或 Whisper"}, ensure_ascii=False))
        return 2
    if not real_local_e2e.make_tts_wav():
        print(json.dumps({"ok": False, "reason": "没有可用的 TTS 语音包"}, ensure_ascii=False))
        return 2

    work = REPO / ".lca-tmp" / "real-llm"
    if work.exists():
        shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True, exist_ok=True)
    video = work / "sample.mp4"
    subprocess.run([str(FFMPEG), "-y", "-f", "lavfi", "-i", "color=c=black:s=320x240:d=12",
                    "-i", str(real_local_e2e.WAV), "-c:v", "libx264", "-preset", "veryfast",
                    "-c:a", "aac", "-shortest", str(video)], check=True, capture_output=True)

    old_root = config_module.set_project_root(work)
    started = time.time()
    payload: dict = {}
    try:
        (work / "config.yaml").write_text("", encoding="utf-8")
        cfg = config_module.load_config()
        cfg.ai.base_url = f"http://127.0.0.1:{PORT}/v1"
        cfg.ai.llm_model = "qwen3.5-4b-q4_k_m"
        cfg.ai.auth_mode = "none"
        cfg.ai.timeout = 600
        cfg.ai.num_ctx = 8192
        cfg.axle.prompt_token_budget = 4096
        cfg.axle.output_reserve_tokens = 1024
        cfg.axle.prompt_safety_margin = 200
        cfg.axle.target_min_seconds = 2
        cfg.axle.min_axle_seconds = 2
        cfg.axle.target_max_seconds = 60
        cfg.inference.runtime = "managed"
        cfg.inference.runtime_timeout_seconds = 300
        cfg.inference.runtime_command = [
            str(server), "-m", str(GGUF),
            "--host", "127.0.0.1", "--port", str(PORT),
            "-c", "8192", "-t", "6", "--no-webui", "-ngl", "0",
        ]
        cfg.asr.local_model_path = str(WHISPER_MODEL)
        cfg.asr.local_whisper_bin = str(WHISPER)
        cfg.asr.local_device = "cuda"

        init_db(cfg.data.db_path)
        task = models.create_task(str(video), None, 0.0)
        asyncio.run(task_runner._run_task(task["id"], cfg, task))

        saved = models.get_task(task["id"])
        axles = models.get_axles(task["id"])
        asr = json.loads((Path(cfg.data.tasks_dir) / task["id"] / "asr.json")
                         .read_text(encoding="utf-8"))
        payload = {
            "ok": saved["status"] in ("done", "partial"),
            "task_status": saved["status"],
            "message": saved["message"],
            "elapsed_seconds": round(time.time() - started, 1),
            "asr_segments": len(asr),
            "axles": [{"start": a["start"], "end": a["end"], "title": a.get("title"),
                       "score": a.get("score"),
                       "quotes": a.get("quotes"), "evidence_ok": a.get("evidence_ok"),
                       "reason": (a.get("reason") or "")[:160]} for a in axles],
            "coverage": saved.get("coverage"),
            "runtime": "managed llama-server",
            "server": str(server),
            "model": str(GGUF),
        }
    finally:
        config_module.set_project_root(old_root)

    # F05 真机证据：任务结束后端口必须关闭（子进程已被 release 终止）
    time.sleep(2)
    payload["port_closed_after_release"] = not port_open(PORT)
    payload["limits"] = ("真实 Whisper + 真实 llama.cpp 4B + 真实 FFmpeg；CPU 推理，"
                         "速度不代表 GPU 表现；样片只有 12 秒")
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if payload.get("ok") and payload.get("port_closed_after_release") else 1


if __name__ == "__main__":
    raise SystemExit(main())
