"""本地文本运行时生命周期协议（F05）。

GPU 阶段锁只保证"同一时刻只有一个阶段在用卡"，**不代表模型权重已经释放**。
关闭 HTTP 客户端只是关连接，独立模型服务里的权重仍然驻留。

因此把"驻留管理"单独抽成适配器：

    inspect()  -> 服务版本、实际模型身份、上下文、驻留状态（无法确认就写 unknown）
    prepare()  -> 按固定 profile 加载目标模型（运行期禁止联网下载）
    release()  -> 正式卸载/关闭本程序管理的推理进程，并确认释放
    cancel()   -> 尽力停止服务端任务；无法确认终止时保持占用状态

严格本地边界不变：适配器只允许访问回环地址，且不需要认证时明确不发送。
"""
from __future__ import annotations

import asyncio
import shutil
from pathlib import Path
from typing import Any

import httpx

from .policy import InferencePolicy, PolicyViolation


class RuntimeError_(RuntimeError):
    """运行时适配器失败。"""


class LocalTextRuntime:
    """协议基类。默认实现什么都不做，并明确说明"无法确认"。"""

    name = "none"
    manages_residency = False

    async def inspect(self) -> dict:
        return {"runtime": self.name, "resident": "unknown",
                "detail": "该运行时没有实现驻留检查"}

    async def prepare(self, profile: dict) -> dict:
        return {"ok": True, "prepared": False, "detail": "该运行时不负责加载模型"}

    async def release(self, reason: str) -> dict:
        return {"released": False, "detail": "该运行时不负责卸载模型（外部服务）"}

    async def cancel(self, request_id: str) -> dict:
        return {"cancelled": False, "detail": "该运行时不支持取消服务端任务"}


class UnavailableRuntime(LocalTextRuntime):
    """运行时目标被策略拒绝或无法解析：用"准备失败"把它显式暴露出来（V03）。"""

    name = "unavailable"
    manages_residency = True

    def __init__(self, detail: str):
        self.detail = str(detail or "运行时目标不可用")

    async def inspect(self) -> dict:
        return {"runtime": self.name, "resident": "unknown", "detail": self.detail}

    async def prepare(self, profile: dict) -> dict:
        return {"ok": False, "detail": "运行时目标不可用：" + self.detail}

    async def release(self, reason: str) -> dict:
        return {"released": True, "detail": "没有启动任何推理服务"}


class NoopRuntime(LocalTextRuntime):
    """外部服务且不做任何管理：明确标注无法确认资源释放。"""

    name = "none"


class ExternalRuntime(LocalTextRuntime):
    """用户自己启动的外部服务：只做只读检查，不假装能卸载。"""

    name = "external"

    def __init__(self, base_url: str, *, policy: InferencePolicy | None = None):
        self.base_url = str(base_url or "").rstrip("/")

    async def inspect(self) -> dict:
        return {"runtime": self.name, "base_url": self.base_url,
                "resident": "unknown",
                "detail": "外部服务：本程序不管理其生命周期，无法确认权重释放"}


class OllamaRuntime(ExternalRuntime):
    """Ollama：可以查 /api/ps 并用 keep_alive=0 卸载（属于它自己的正式接口）。"""

    name = "ollama"
    manages_residency = True

    def __init__(self, base_url: str, *, model: str = "", timeout: float = 15.0,
                 client: httpx.AsyncClient | None = None):
        super().__init__(base_url)
        root = self.base_url
        if root.endswith("/v1"):
            root = root[:-3]
        self.root = root.rstrip("/")
        self.model = model
        self.timeout = timeout
        self._client = client

    def _owns_client(self) -> bool:
        return self._client is None

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=self.timeout,
                                             follow_redirects=False, trust_env=False)
        return self._client

    async def close(self) -> None:
        if self._client is not None and self._owns_client():
            await self._client.aclose()
        self._client = None

    async def inspect(self) -> dict:
        client = await self._get_client()
        try:
            resp = await client.get(self.root + "/api/ps")
            if resp.status_code >= 300:
                return {"runtime": self.name, "resident": "unknown",
                        "detail": f"/api/ps 返回 {resp.status_code}"}
            data = resp.json()
        except Exception as exc:  # noqa: BLE001
            return {"runtime": self.name, "resident": "unknown",
                    "detail": f"{type(exc).__name__}: {exc}"}
        models = [m.get("name") or m.get("model") for m in (data.get("models") or [])]
        return {"runtime": self.name, "resident": "loaded" if models else "absent",
                "models": [m for m in models if m], "raw_size": len(models)}

    async def release(self, reason: str) -> dict:
        if not self.model:
            return {"released": False, "detail": "未配置模型名，无法确认卸载目标"}
        client = await self._get_client()
        try:
            resp = await client.post(self.root + "/api/generate",
                                     json={"model": self.model, "keep_alive": 0,
                                           "prompt": ""})
            if resp.status_code >= 300:
                return {"released": False,
                        "detail": f"卸载请求返回 {resp.status_code}"}
        except Exception as exc:  # noqa: BLE001
            return {"released": False, "detail": f"{type(exc).__name__}: {exc}"}
        # 卸载必须确认：再看一次 /api/ps
        state = await self.inspect()
        resident = str(state.get("resident") or "unknown")
        if resident == "unknown":
            # V02：查不到不等于释放了（503/网络错误都落在这里）
            return {"released": False, "reason": reason, "state": state,
                    "detail": "无法确认驻留状态：" + str(state.get("detail") or "")}
        released = resident == "absent" and self.model not in (state.get("models") or [])
        return {"released": released, "reason": reason, "state": state,
                "detail": "" if released else "卸载后模型仍在驻留列表中"}


class ManagedProcessRuntime(LocalTextRuntime):
    """本程序自己拉起的推理子进程：启动后必须**确认服务就绪**才算 prepared。

    只 spawn 成功不代表模型加载好了；prepare 会轮询健康检查，
    超时或进程提前退出都返回 ok=False，避免下游把"还没就绪"当成可用。
    """

    name = "managed"
    manages_residency = True

    def __init__(self, command: list[str] | None = None, *, profile: str = "",
                 health_url: str = "", model: str = "", timeout: float = 180.0):
        self.command = list(command or [])
        self.profile = profile
        self.health_url = health_url
        self.model = model
        self.timeout = float(timeout)
        self.proc: asyncio.subprocess.Process | None = None

    async def _wait_ready(self) -> dict:
        """轮询健康检查，直到服务能返回 /models 或 /health。"""
        if not self.health_url:
            return {"ready": None, "detail": "未配置健康检查地址，无法确认就绪"}
        deadline = asyncio.get_running_loop().time() + self.timeout
        last = ""
        async with httpx.AsyncClient(timeout=5.0, follow_redirects=False,
                                     trust_env=False) as client:
            while asyncio.get_running_loop().time() < deadline:
                if self.proc is not None and self.proc.returncode is not None:
                    return {"ready": False,
                            "detail": f"推理进程提前退出（code {self.proc.returncode}）"}
                for suffix in ("/health", "/models"):
                    try:
                        resp = await client.get(self.health_url + suffix)
                        if resp.status_code < 300:
                            return {"ready": True,
                                    "detail": f"{suffix} -> {resp.status_code}"}
                        last = f"{suffix} -> {resp.status_code}"
                    except Exception as exc:  # noqa: BLE001
                        last = f"{suffix} -> {type(exc).__name__}"
                await asyncio.sleep(2.0)
        return {"ready": False, "detail": f"等待就绪超时：{last}"}

    async def prepare(self, profile: dict) -> dict:
        if not self.command:
            return {"ok": False, "detail": "未配置托管运行时的启动命令"}
        if self.proc is not None and self.proc.returncode is None:
            return {"ok": True, "prepared": False, "detail": "子进程已在运行"}
        model = str((profile or {}).get("model") or self.model or "")
        port = str((profile or {}).get("port") or "")
        cmd = [str(part).format(model=model, port=port, profile=self.profile)
               for part in self.command]
        try:
            self.proc = await asyncio.create_subprocess_exec(
                *cmd, stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        except Exception as exc:  # noqa: BLE001
            self.proc = None
            return {"ok": False, "detail": f"{type(exc).__name__}: {exc}"}
        ready = await self._wait_ready()
        return {"ok": bool(ready.get("ready")), "prepared": True,
                "pid": self.proc.pid, "readiness": ready.get("detail")}


    async def inspect(self) -> dict:
        running = self.proc is not None and self.proc.returncode is None
        return {"runtime": self.name, "resident": "loaded" if running else "absent",
                "pid": self.proc.pid if running else None}

    async def release(self, reason: str) -> dict:
        proc = self.proc
        if proc is None or proc.returncode is not None:
            self.proc = None
            return {"released": True, "detail": "没有运行中的推理子进程"}
        proc.terminate()
        try:
            await asyncio.wait_for(proc.wait(), timeout=15)
        except asyncio.TimeoutError:
            proc.kill()
            try:
                await asyncio.wait_for(proc.wait(), timeout=10)
            except asyncio.TimeoutError:
                return {"released": False, "detail": "子进程无法在超时内退出"}
        self.proc = None
        return {"released": True, "reason": reason, "exit_code": proc.returncode}


KNOWN_RUNTIMES = {"none", "external", "ollama", "managed"}


def _effective_llm_target(cfg) -> tuple[str, str]:
    """解析 LLM 端点的**生效**地址（含 endpoints.llm 覆盖），并过一遍策略（V03）。

    运行时适配器只允许访问这里返回的地址；非回环在严格模式下会被拒绝，
    不再像旧实现那样直接用全局 ai.base_url 去请求 /api/ps。
    """
    policy = InferencePolicy(cfg)
    ai = getattr(cfg, "ai", None)
    eps = getattr(ai, "endpoints", None)
    eps = eps if isinstance(eps, dict) else {}
    ep = eps.get("llm") if isinstance(eps.get("llm"), dict) else {}
    ep = ep or {}
    base = str(ep.get("base_url") or "") or str(getattr(ai, "base_url", "") or "")
    target = policy.resolve_target(
        "llm", base,
        str(ep.get("api_key") or ""),
        str(ep.get("auth_mode") or ""),
        str(getattr(ai, "api_key", "") or ""),
        str(getattr(ai, "auth_mode", "inherit") or "inherit"),
    )
    return target.base_url, str(getattr(ai, "llm_model", "") or "")


def build_runtime(cfg) -> LocalTextRuntime:
    """按配置构造运行时适配器。未知取值直接报错（fail closed）。"""
    mode = str(getattr(getattr(cfg, "inference", None), "runtime", "external") or "external")
    mode = mode.strip().lower()
    if mode not in KNOWN_RUNTIMES:
        raise RuntimeError_(f"未知的 inference.runtime: {mode!r}，只接受 {sorted(KNOWN_RUNTIMES)}")
    if mode == "none":
        return NoopRuntime()
    try:
        base, model = _effective_llm_target(cfg)
    except PolicyViolation as exc:
        # 非回环/非法端点：绝不发请求，用"准备失败"暴露出来
        return UnavailableRuntime(str(exc))
    if mode == "external":
        return ExternalRuntime(base)
    if mode == "ollama":
        return OllamaRuntime(base, model=model)
    command = list(getattr(getattr(cfg, "inference", None), "runtime_command", []) or [])
    root = base[:-3] if base.endswith("/v1") else base
    runtime_cfg = getattr(cfg, "inference", None)
    return ManagedProcessRuntime(
        command,
        profile=str(getattr(runtime_cfg, "model_profile", "") or ""),
        health_url=root.rstrip("/"),
        model=model,
        timeout=float(getattr(runtime_cfg, "runtime_timeout_seconds", 180) or 180))
