"""全局 GPU 阶段协调器（交接文档 S2）。

目标：单卡（RTX 2060 SUPER 8GB）上，Whisper 与本地文本模型**跨任务**分阶段串行，
而不是每个任务各自并发抢显存。

约定：
- 阶段 = asr / llm / export 等，同一时刻只允许一个阶段持有显卡；
- 锁的释放覆盖异常、取消、取消后重入；
- 不允许“拿着锁再等同一把锁”（重入会直接抛错，而不是静默死锁）；
- 排队数与当前阶段可查询，供页面展示“在等 GPU”。
"""
from __future__ import annotations

import asyncio
import contextvars
import time
from contextlib import asynccontextmanager
from typing import AsyncIterator

_ACTIVE = contextvars.ContextVar("lca_gpu_stage", default=None)


class StageReentry(RuntimeError):
    """在已持有 GPU 阶段时又申请同一把锁（会导致死锁，直接拒绝）。"""


class StageBlocked(RuntimeError):
    """上一个阶段没能确认释放资源，禁止进入下一个冲突阶段（F05）。"""


class GpuStageCoordinator:
    def __init__(self, enabled: bool = True):
        self.enabled = bool(enabled)
        self._lock = asyncio.Lock()
        self._current: str | None = None
        self._task_id: str | None = None
        self._acquired_at: float = 0.0
        self._waiters: int = 0
        self._last_stage: str | None = None
        self._last_duration: float = 0.0
        self._release_failure: str = ""
        self._runtime_state: dict = {}

    @asynccontextmanager
    async def hold(self, stage: str, task_id: str = "",
                   enabled: bool | None = None, runtime=None,
                   profile: dict | None = None,
                   force: bool = False) -> AsyncIterator[dict]:
        """持有显卡阶段。

        enabled=False 时退化为普通上下文（仅记录）。
        runtime 给出时，由它负责 prepare/release；release 未能确认则阻塞下一阶段。
        """
        active = self.enabled if enabled is None else bool(enabled)
        if _ACTIVE.get() is not None:
            raise StageReentry(
                f"已在 GPU 阶段 {_ACTIVE.get()!r} 中，不能再申请 {stage!r}"
                "（拿锁等锁会死锁）")
        if self._release_failure and not force and stage not in ("export",):
            raise StageBlocked(
                "上一个阶段未能确认释放模型/显存：" + self._release_failure +
                "；请先处理运行时状态（或显式 force 覆盖）")
        if not active:
            token = _ACTIVE.set(stage)
            try:
                yield self.snapshot()
            finally:
                _ACTIVE.reset(token)
            return

        token = _ACTIVE.set(stage)
        self._waiters += 1
        waited_from = time.monotonic()
        try:
            await self._lock.acquire()
        except BaseException:
            self._waiters = max(0, self._waiters - 1)
            _ACTIVE.reset(token)
            raise
        self._waiters = max(0, self._waiters - 1)
        wait_seconds = time.monotonic() - waited_from
        # V01：排队期间别的阶段可能释放失败；拿到锁之后必须**再检查一次**，
        # 否则排队的 ASR 会绕过"卸载未确认"的阻断。
        if self._release_failure and not force and stage not in ("export",):
            self._lock.release()
            _ACTIVE.reset(token)
            raise StageBlocked(
                "上一个阶段未能确认释放模型/显存：" + self._release_failure +
                "；排队中的阶段同样被阻止（或显式 force 覆盖）")
        self._current = stage
        self._task_id = task_id or ""
        self._acquired_at = time.monotonic()
        prepared = False
        try:
            if runtime is not None and getattr(runtime, "manages_residency", False):
                prep = await runtime.prepare(profile or {})
                self._runtime_state = dict(prep or {})
                if not prep.get("ok"):
                    raise StageBlocked("运行时准备失败：" + str(prep.get("detail") or ""))
                prepared = True
            yield {**self.snapshot(), "wait_seconds": round(wait_seconds, 2),
                   "prepared": prepared}
        finally:
            duration = time.monotonic() - self._acquired_at
            self._last_stage = stage
            self._last_duration = round(duration, 2)
            if runtime is not None and getattr(runtime, "manages_residency", False):
                try:
                    released = await runtime.release("stage:" + stage)
                except Exception as exc:  # noqa: BLE001
                    released = {"released": False,
                                "detail": f"{type(exc).__name__}: {exc}"}
                self._runtime_state = dict(released or {})
                if not released.get("released"):
                    self._release_failure = str(released.get("detail") or "未确认释放")
                else:
                    self._release_failure = ""
            self._current = None
            self._task_id = None
            self._acquired_at = 0.0
            self._lock.release()
            _ACTIVE.reset(token)

    def snapshot(self) -> dict:
        held = time.monotonic() - self._acquired_at if self._acquired_at else 0.0
        return {
            "enabled": self.enabled,
            "release_failure": self._release_failure,
            "runtime_state": self._runtime_state,
            "current_stage": self._current,
            "current_task": self._task_id,
            "held_seconds": round(held, 1),
            "waiters": self._waiters,
            "last_stage": self._last_stage,
            "last_duration_seconds": self._last_duration,
        }

    @property
    def locked(self) -> bool:
        return self._lock.locked()


# 进程级单例：所有任务共用同一把显卡阶段锁
GPU = GpuStageCoordinator()


def stage_scope(stage: str, task_id: str = "", enabled: bool | None = None,
                runtime=None, profile: dict | None = None, force: bool = False):
    """便捷入口：async with stage_scope("asr", task_id, runtime=rt): ..."""
    return GPU.hold(stage, task_id, enabled, runtime=runtime, profile=profile, force=force)
