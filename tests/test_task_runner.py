"""任务调度：重新打轴去重 / 取消 / 覆盖率落状态。"""
from __future__ import annotations

import asyncio
import unittest

from app import models
from app.database import init_db
from app.workers import task_runner

from .support import Workspace


class ReaxleDedupTest(unittest.TestCase):
    def setUp(self):
        self.ws = Workspace().activate()
        init_db(self.ws.db_path)

    def tearDown(self):
        # 清理可能残留的后台协程
        try:
            asyncio.run(self._cancel_all())
        except Exception:  # noqa: BLE001
            pass
        self.ws.cleanup()

    async def _cancel_all(self):
        for task_id in list(task_runner._background_tasks):
            task_runner.cancel_task(task_id)
        await asyncio.sleep(0)

    def _make_task(self, status="done"):
        task = models.create_task("/tmp/x.mp4", None, 0.0, duration=100.0)
        models.update_task(task["id"], status=status)
        return task["id"]

    def test_second_request_is_rejected(self):
        tid = self._make_task()

        async def scenario():
            first = task_runner.start_reaxle(tid, {})
            second = task_runner.start_reaxle(tid, {})
            task_runner.cancel_task(tid)
            await asyncio.sleep(0)
            return first, second

        first, second = asyncio.run(scenario())
        self.assertTrue(first)
        self.assertFalse(second, "同一任务的重新打轴必须单飞（R03）")
        self.assertNotEqual(models.get_task(tid)["status"], "running",
                            "取消后不能永远停在 running")

    def test_running_task_cannot_be_reaxled(self):
        tid = self._make_task(status="running")

        async def scenario():
            return task_runner.start_reaxle(tid, {})

        self.assertFalse(asyncio.run(scenario()))

    def test_stale_callback_does_not_remove_new_task(self):
        tid = self._make_task()

        async def scenario():
            dummy = asyncio.get_running_loop().create_task(asyncio.sleep(0.05))
            task_runner._background_tasks[tid] = dummy
            newer = asyncio.get_running_loop().create_task(asyncio.sleep(0.05))
            task_runner._forget(tid, newer)  # 模拟旧任务的回调
            still_there = task_runner._background_tasks.get(tid) is dummy
            dummy.cancel()
            newer.cancel()
            await asyncio.sleep(0)
            return still_there

        self.assertTrue(asyncio.run(scenario()),
                        "旧任务回调不得删除新任务的登记")


class FinalizeStatusTest(unittest.TestCase):
    def setUp(self):
        self.ws = Workspace().activate()
        init_db(self.ws.db_path)
        task = models.create_task("/tmp/x.mp4", None, 0.0, duration=100.0)
        self.tid = task["id"]

    def tearDown(self):
        self.ws.cleanup()

    def test_partial_when_llm_window_failed(self):
        coverage = {
            "asr": {"total": 1, "ok": 1, "failed": [], "ratio": 1.0,
                    "covered_seconds": 100, "total_seconds": 100},
            "llm": {"total": 2, "ok": 1, "failed": [{"start": 0, "end": 50, "error": "x"}],
                    "ratio": 0.5, "covered_seconds": 50, "total_seconds": 100},
        }
        status = task_runner._finalize_status(self.tid, coverage, 3)
        self.assertEqual(status, "partial")
        task = models.get_task(self.tid)
        self.assertEqual(task["status"], "partial")
        self.assertIn("部分完成", task["message"])
        self.assertIsNotNone(task["coverage"])

    def test_done_when_full_coverage(self):
        coverage = {
            "asr": {"total": 2, "ok": 2, "failed": [], "ratio": 1.0,
                    "covered_seconds": 100, "total_seconds": 100},
            "llm": {"total": 2, "ok": 2, "failed": [], "ratio": 1.0,
                    "covered_seconds": 100, "total_seconds": 100},
        }
        status = task_runner._finalize_status(self.tid, coverage, 5)
        self.assertEqual(status, "done")
        self.assertEqual(models.get_task(self.tid)["status"], "done")


class SrtDigestTest(unittest.TestCase):
    def test_digest_changes_with_content(self):
        a = [{"start": 0.0, "end": 1.0, "text": "你好"}]
        b = [{"start": 0.0, "end": 1.0, "text": "你好啊"}]
        self.assertNotEqual(task_runner._segments_digest(a), task_runner._segments_digest(b))
        self.assertEqual(task_runner._segments_digest(a), task_runner._segments_digest(list(a)))


if __name__ == "__main__":
    unittest.main()
