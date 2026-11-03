"""真机冒烟：真实 GPU Whisper + 真实 FFmpeg + 模拟 LLM（不走 unittest 自动发现）。

跑法（需要本机 whisper 程序/权重与 ffmpeg，约 30-60 秒）：
    python -X utf8 tests/manual/real_local_e2e.py > evidence.json

它验证的是"真实语音 -> 真实字幕 -> 打轴 -> 真实导出"这条链，
唯一被替代的是文本模型（用本地假 OpenAI 服务返回固定内容点）。
因此它可以证明：ASR 集成、音频清单坐标、覆盖率协议、SRT、切片导出、认证不透传；
它**不能**证明本地文本模型的质量或速度。
"""
import asyncio
import json
import re
import os
import shutil
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

FFMPEG = Path(r"D:\ffmpeg\ffmpeg-master-latest-win64-gpl-shared\bin\ffmpeg.exe")
WHISPER = Path(r"D:\AdobE\VideoCaptioner\resource\bin\Faster-Whisper-XXL\faster-whisper-xxl.exe")
MODEL = Path(r"D:\AdobE\VideoCaptioner\AppData\models\faster-whisper-large-v2")
os.environ["PATH"] = str(FFMPEG.parent) + os.pathsep + os.environ.get("PATH", "")

from app import config as config_module  # noqa: E402
from app import models  # noqa: E402
from app.database import init_db  # noqa: E402
from app.services import exporter  # noqa: E402
from app.workers import task_runner  # noqa: E402

WORK = REPO / ".lca-tmp" / "e2e"
WAV = REPO / ".lca-tmp" / "tts-test.wav"


def make_tts_wav() -> bool:
    """用 Windows SAPI 合成一段英文语音；没有语音包则返回 False。"""
    if WAV.exists():
        return True
    script = REPO / ".lca-tmp" / "make_tts.ps1"
    script.parent.mkdir(parents=True, exist_ok=True)
    WAV.parent.mkdir(parents=True, exist_ok=True)
    script.write_text(
        "Add-Type -AssemblyName System.Speech\r\n"
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer\r\n"
        "$voices = $s.GetInstalledVoices() | ForEach-Object { $_.VoiceInfo.Name }\r\n"
        '$pick = $voices | Where-Object { $_ -like "*English*" -or $_ -like "*Zira*" } | Select-Object -First 1\r\n'
        'if (-not $pick) { exit 2 }\r\n'
        "$s.SelectVoice($pick)\r\n"
        '$s.SetOutputToWaveFile("' + str(WAV) + '")\r\n'
        '$s.Speak("Hello. This is a short test of local transcription. The quick brown fox jumps over the lazy dog.")\r\n'
        "$s.Dispose()\r\n", encoding="utf-8")
    try:
        subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                        "-File", str(script)], check=True, capture_output=True, timeout=120)
    except Exception:  # noqa: BLE001
        return False
    return WAV.exists()


class _Handler(BaseHTTPRequestHandler):
    server_version = "e2e-mock/1.0"

    def log_message(self, *args):
        return

    def _send(self, payload, code=200):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._send({"object": "list", "data": [{"id": "mock-llm-4b"}]})

    def do_POST(self):
        n = int(self.headers.get("content-length") or 0)
        raw = self.rfile.read(n) if n else b"{}"
        try:
            body = json.loads(raw.decode("utf-8"))
        except ValueError:
            body = {}
        self.server.requests.append({"path": self.path, "json": body,
                                     "auth": self.headers.get("authorization")})
        # 从提示词里取第一条字幕，作为"逐字原话"证据（否则 evidence_ok=false）
        quote = {}
        try:
            messages = body.get("messages") or []
            text = messages[-1].get("content", "") if messages else ""
            for line in text.splitlines():
                m = re.match(r"\[(\d+)\] .*? (.+)$", line.strip())
                if m:
                    quote = {"sentence_id": int(m.group(1)), "text": m.group(2), "use": "开场"}
                    break
        except Exception:  # noqa: BLE001
            quote = {}
        point = {"start_id": 1, "end_id": 2, "title": "真机冒烟切片",
                 "reason": "开场句适合做标题", "score": 8}
        if quote:
            point["quotes"] = [quote]
        content = json.dumps({"points": [point]}, ensure_ascii=False)
        self._send({"choices": [{"message": {"content": content},
                                 "finish_reason": "stop"}],
                    "model": body.get("model", "")})


def main() -> int:
    if not (FFMPEG.exists() and WHISPER.exists() and MODEL.exists()):
        print(json.dumps({"ok": False, "reason": "缺少 ffmpeg / whisper 程序 / 权重",
                          "ffmpeg": str(FFMPEG), "whisper": str(WHISPER),
                          "model": str(MODEL)}, ensure_ascii=False, indent=2))
        return 2
    if not make_tts_wav():
        print(json.dumps({"ok": False, "reason": "系统没有可用的 TTS 语音包"}, ensure_ascii=False))
        return 2

    if WORK.exists():
        shutil.rmtree(WORK, ignore_errors=True)
    WORK.mkdir(parents=True, exist_ok=True)
    video = WORK / "sample.mp4"
    subprocess.run([str(FFMPEG), "-y", "-f", "lavfi", "-i", "color=c=black:s=320x240:d=12",
                    "-i", str(WAV), "-c:v", "libx264", "-preset", "veryfast",
                    "-c:a", "aac", "-shortest", str(video)],
                   check=True, capture_output=True, timeout=180)

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    httpd.requests = []
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base_url = "http://127.0.0.1:%d/v1" % httpd.server_address[1]

    old_root = config_module.set_project_root(WORK)
    try:
        (WORK / "config.yaml").write_text("", encoding="utf-8")
        cfg = config_module.load_config()
        cfg.ai.base_url = base_url
        cfg.ai.llm_model = "mock-llm-4b"
        cfg.ai.auth_mode = "none"
        cfg.asr.local_model_path = str(MODEL)
        cfg.asr.local_whisper_bin = str(WHISPER)
        cfg.asr.local_device = "cuda"
        cfg.axle.target_min_seconds = 2
        cfg.axle.min_axle_seconds = 2
        cfg.axle.target_max_seconds = 60
        init_db(cfg.data.db_path)
        task = models.create_task(str(video), None, 0.0)
        asyncio.run(task_runner._run_task(task["id"], cfg, task))

        saved = models.get_task(task["id"])
        axles = models.get_axles(task["id"])
        asr = json.loads((Path(cfg.data.tasks_dir) / task["id"] / "asr.json")
                         .read_text(encoding="utf-8"))
        export_dir = Path(cfg.data.tasks_dir) / task["id"] / "exports"
        clips = [{"start": a["start"], "end": a["end"], "title": a.get("title") or ""}
                 for a in axles]
        exports = asyncio.run(exporter.export_clips(video, clips, export_dir,
                                                    accurate=False, job_id="e2e"))
    finally:
        httpd.shutdown()
        config_module.set_project_root(old_root)

    payload = {
        "ok": saved["status"] in ("done", "partial"),
        "task_status": saved["status"],
        "message": saved["message"],
        "asr_segments": len(asr),
        "asr_first_3": asr[:3],
        "srt_chars": len(Path(saved["srt_path"]).read_text(encoding="utf-8-sig"))
        if saved.get("srt_path") else 0,
        "axles": [{"start": a["start"], "end": a["end"], "title": a.get("title"),
                   "quotes": a.get("quotes"), "evidence_ok": a.get("evidence_ok")}
                  for a in axles],
        "coverage": saved.get("coverage"),
        "llm_requests": len(httpd.requests),
        "llm_auth_header": httpd.requests[-1]["auth"] if httpd.requests else None,
        "exports": [{"filename": r.get("filename"), "status": r.get("status"),
                     "size": Path(r["path"]).stat().st_size
                     if r.get("path") and Path(r["path"]).exists() else 0}
                    for r in exports],
        "limits": "真实 ASR + 真实 FFmpeg + 模拟 LLM；不能证明文本模型质量",
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
