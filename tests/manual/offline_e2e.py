"""断网等价验证：拦截一切非回环连接，跑完整流水线。

做法：把 socket 的 connect / connect_ex / create_connection 包一层，
凡目标不是 127.0.0.1 / ::1 / localhost 就**直接抛错并记录**，
然后跑与真实冒烟相同的链路（真实 Whisper + 真实 FFmpeg + 模拟 LLM）。

它证明的是"运行期没有任何外发尝试"，不等同于物理断网；
物理断网验收仍需在部署后单独执行（T09）。
"""
from __future__ import annotations

import json
import socket
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests" / "manual"))

BLOCKED: list[dict] = []
_LOOPBACK = {"127.0.0.1", "::1", "localhost"}


def _is_loopback(address) -> bool:
    if not isinstance(address, tuple) or not address:
        return True
    host = str(address[0])
    if host in _LOOPBACK:
        return True
    try:
        return socket.inet_pton(socket.AF_INET, host) and host.startswith("127.")
    except OSError:
        return False


_real_connect = socket.socket.connect
_real_connect_ex = socket.socket.connect_ex
_real_create = socket.create_connection


def guarded_connect(self, address):
    if not _is_loopback(address):
        BLOCKED.append({"kind": "connect", "address": str(address)[:120]})
        raise OSError("offline-guard: 非回环连接被拒绝 %r" % (address,))
    return _real_connect(self, address)


def guarded_connect_ex(self, address):
    if not _is_loopback(address):
        BLOCKED.append({"kind": "connect_ex", "address": str(address)[:120]})
        return 111
    return _real_connect_ex(self, address)


def guarded_create(address, *args, **kwargs):
    if isinstance(address, tuple) and not _is_loopback(address):
        BLOCKED.append({"kind": "create_connection", "address": str(address)[:120]})
        raise OSError("offline-guard: 非回环连接被拒绝 %r" % (address,))
    return _real_create(address, *args, **kwargs)


socket.socket.connect = guarded_connect
socket.socket.connect_ex = guarded_connect_ex
socket.create_connection = guarded_create


def main() -> int:
    import real_local_e2e

    code = real_local_e2e.main()
    print(json.dumps({
        "offline_guard": True,
        "blocked_attempts": BLOCKED,
        "non_loopback_attempt_count": len(BLOCKED),
        "pipeline_exit_code": code,
    }, ensure_ascii=False))
    # 流水线成功且零外发尝试才算通过
    return 0 if code == 0 and not BLOCKED else 1


if __name__ == "__main__":
    raise SystemExit(main())
