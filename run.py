"""启动脚本：python run.py"""
import sys

import uvicorn

from app.config import check_bind_guard, load_config
from app.services.validation import ConfigError


def main():
    try:
        cfg = load_config()
    except ConfigError as exc:
        print("[ERROR] 配置校验未通过，无法启动：", file=sys.stderr)
        for field, message in exc.errors:
            print(f"  - {field}: {message}", file=sys.stderr)
        print("\n请修正 config.yaml / config.local.yaml 后重试。", file=sys.stderr)
        raise SystemExit(2) from exc
    check_bind_guard(cfg)
    host = cfg.server.host
    port = int(cfg.server.port)
    uvicorn.run("app.main:app", host=host, port=port, reload=False)


if __name__ == "__main__":
    main()
