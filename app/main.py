"""FastAPI 入口。"""
from __future__ import annotations

import shutil
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from . import __version__
from .api.axles import router as axles_router
from .api.config import router as config_router
from .api.export import router as export_router
from .api.files import router as files_router
from .api.status import router as status_router
from .api.tasks import router as tasks_router
from .config import PROJECT_ROOT, check_bind_guard, load_config
from .database import init_db
from .models import mark_interrupted_tasks
from .services.policy import InferencePolicy, PolicyViolation
from .services.validation import ConfigError


def _startup_report(cfg) -> None:
    """启动自检：把“本地化到底做到了哪一步”明确打印出来，不假装完成。"""
    if not shutil.which("ffmpeg"):
        print("[WARN] 未在 PATH 中找到 ffmpeg，视频处理与切片导出将无法使用")
    if not shutil.which("ffprobe"):
        print("[WARN] 未在 PATH 中找到 ffprobe，视频信息读取与音频切分将无法使用")
    try:
        policy = InferencePolicy(cfg)
        desc = policy.describe()
        print(f"[INFO] 推理边界: {policy.mode}（strict_local 只允许本机回环地址）")
    except PolicyViolation as exc:
        print(f"[ERROR] 推理边界配置非法，所有推理请求都会被拒绝：{exc}")
        return
    for item in desc.get("targets", []):
        if item.get("allowed"):
            print(f"[INFO]   {item['kind']}: {item['base_url']} "
                  f"auth={'是' if item.get('send_auth') else '否'}")
        else:
            print(f"[WARN]   {item['kind']}: {item.get('base_url')} 被拒绝: {item.get('detail')}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    """启动时初始化（不在模块导入期产生副作用）。"""
    cfg = load_config(validate=False)
    check_bind_guard(cfg)
    try:
        load_config(validate=True)
    except ConfigError as exc:
        # 不直接崩：配置页仍要能打开来修，但不允许在坏配置上跑任务
        print(f"[ERROR] 配置校验未通过，任务创建会被拒绝：{exc}")
    Path(cfg.data.tasks_dir).mkdir(parents=True, exist_ok=True)
    init_db(cfg.data.db_path)
    interrupted = mark_interrupted_tasks()
    if interrupted:
        print(f"[INFO] 已将 {interrupted} 个因服务重启而中断的任务标记为 failed")
    _startup_report(cfg)
    yield


app = FastAPI(title="直播切片分析工具", version=__version__, lifespan=lifespan)

app.include_router(tasks_router)
app.include_router(axles_router)
app.include_router(export_router)
app.include_router(files_router)
app.include_router(config_router)
app.include_router(status_router)

WEB_DIR = PROJECT_ROOT / "app" / "web"


@app.get("/")
async def index():
    return FileResponse(WEB_DIR / "index.html")


app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")
