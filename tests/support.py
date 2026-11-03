"""测试支撑：隔离工作区、本地假 OpenAI 服务。

隔离要求（交接文档 S0）：
- 每次测试使用独立临时根目录，通过 config.set_project_root 重定向；
- 配置、数据库、任务产物全部落在临时目录；
- 真实 config.local.yaml 只以哈希形式比对，不被读写。
"""
from __future__ import annotations

import hashlib
import json
import shutil
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from app import config as config_module

REPO_ROOT = Path(__file__).resolve().parents[1]


def file_digest(path: Path) -> str:
    if not path.exists():
        return ""
    return hashlib.sha256(path.read_bytes()).hexdigest()


class Workspace:
    """临时工作区：包含 app/web 静态目录（FastAPI 挂载需要）与干净 data 目录。"""

    def __init__(self):
        self.root = Path(tempfile.mkdtemp(prefix="lca-test-"))
        (self.root / "app" / "web").mkdir(parents=True, exist_ok=True)
        (self.root / "data").mkdir(parents=True, exist_ok=True)
        for name in ("index.html", "preview.html", "app.js", "style.css"):
            src = REPO_ROOT / "app" / "web" / name
            if src.exists():
                shutil.copy2(src, self.root / "app" / "web" / name)
        self._old_root = None

    def activate(self) -> "Workspace":
        self._old_root = config_module.set_project_root(self.root)
        return self

    def deactivate(self) -> None:
        if self._old_root is not None:
            config_module.set_project_root(self._old_root)
            self._old_root = None

    def cleanup(self) -> None:
        self.deactivate()
        shutil.rmtree(self.root, ignore_errors=True)

    def write_config(self, extra: dict | None = None, local: dict | None = None) -> None:
        import yaml

        base = dict(extra or {})
        (self.root / "config.yaml").write_text(
            yaml.safe_dump(base, allow_unicode=True), encoding="utf-8")
        if local is not None:
            (self.root / "config.local.yaml").write_text(
                yaml.safe_dump(local, allow_unicode=True), encoding="utf-8")

    @property
    def db_path(self) -> Path:
        return self.root / "data" / "app.db"


class _Handler(BaseHTTPRequestHandler):
    server_version = "lca-test/1.0"

    def log_message(self, *args):  # 静音
        return

    def _record(self, body: dict | None = None):
        self.server.requests.append({
            "method": self.command,
            "path": self.path,
            "headers": {k.lower(): v for k, v in self.headers.items()},
            "json": body or {},
        })

    def _send(self, payload: dict, status: int = 200):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._record()
        if self.path.endswith("/models"):
            self._send({"object": "list", "data": [{"id": "local-model-4b"}]})
        else:
            self._send({"error": "not found"}, 404)

    def do_POST(self):
        length = int(self.headers.get("content-length") or 0)
        raw = self.rfile.read(length) if length else b""
        body = {}
        if raw:
            try:
                body = json.loads(raw.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                body = {"_raw": raw[:200].decode("utf-8", "ignore")}
        self._record(body)
        if self.path.endswith("/chat/completions"):
            content = json.dumps({
                "points": [{"start": "01:00:00", "end": "01:00:10",
                            "title": "测试切片", "score": 8}]},
                ensure_ascii=False)
            self._send({"choices": [{"message": {"content": content}}]})
        else:
            self._send({"error": "not found"}, 404)


class LocalOpenAIServer:
    """本地假 OpenAI 兼容服务，记录收到的每个请求头（用于验证不外发密钥）。"""

    def __init__(self):
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.httpd.requests = []
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"

    @property
    def requests(self) -> list[dict]:
        return self.httpd.requests

    def __enter__(self) -> "LocalOpenAIServer":
        self.thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
