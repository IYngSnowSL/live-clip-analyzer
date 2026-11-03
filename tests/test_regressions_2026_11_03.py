"""2026-11-03 审查缺陷的回归（F01–F09）。

这些用例的断言方向与审查复现脚本**相反**：复现脚本证明缺陷存在，
这里要求修复后的行为，防止回退。
"""
from __future__ import annotations

import asyncio
import unittest
from pathlib import Path
from types import SimpleNamespace

from app import config as config_module
from app import models
from app.database import init_db
from app.services.coverage import (
    build_asr_coverage, build_llm_coverage, combine,
)
from app.services.gpu_stage import GpuStageCoordinator, StageBlocked
from app.services.identity import BlockLedger, asr_identity
from app.services.axle import find_points
from app.services.llm_schema import index_segments
from app.services.policy import InferencePolicy, PolicyViolation
from app.workers import task_runner

from .support import LocalOpenAIServer, Workspace


def cfg_ns(**kw):
    base = dict(target_min_seconds=30, target_max_seconds=60, hard_max_seconds=120,
                merge_gap_seconds=30, min_axle_seconds=5, max_axles=100,
                output_reserve_tokens=1200, prompt_safety_margin=200,
                prompt_token_budget=6000, window_seconds=600, overlap_seconds=60)
    base.update(kw)
    return SimpleNamespace(**base)


class FakeClient:
    concurrency = 1
    llm_model = "fake-model"

    def __init__(self, response: dict):
        self.response = response
        self.calls = 0

    async def analyze_document_ex(self, text, instruction, json_mode=True,
                                  model=None, max_tokens=1200, kind="llm"):
        self.calls += 1
        return dict(self.response)


SENTENCES = index_segments([{"start": 0, "end": 10, "text": "只有一句"}])
AXLE_CFG = cfg_ns()


class F01CoverageProtocolTest(unittest.TestCase):
    def setUp(self):
        self.ws = Workspace().activate()
        init_db(self.ws.db_path)
        self.task = models.create_task("/tmp/x.mp4", None, 0.0, duration=100.0)

    def tearDown(self):
        self.ws.cleanup()

    def _llm_with_failure(self):
        blocks = [{"key": "a", "start": 0, "end": 50},
                  {"key": "b", "start": 50, "end": 100}]
        return build_llm_coverage(blocks, {
            "a": {"status": "success_with_points"},
            "b": {"status": "failed", "error": "simulated"},
        }, 100.0)

    def test_partial_task_is_not_saved_as_done(self):
        llm = self._llm_with_failure()
        self.assertAlmostEqual(llm.ratio, 0.5)
        coverage = combine({"llm": llm})
        self.assertTrue(coverage.partial)
        status = task_runner._finalize_status(self.task["id"], coverage, 1)
        self.assertEqual(status, "partial")
        saved = models.get_task(self.task["id"])
        self.assertEqual(saved["status"], "partial")
        self.assertIn("部分完成", saved["message"])
        self.assertIsInstance(saved["coverage"], dict)
        self.assertEqual(saved["coverage"]["version"], 2)

    def test_complete_task_is_done(self):
        llm = build_llm_coverage([{"key": "a", "start": 0, "end": 100}],
                                 {"a": {"status": "success_with_points"}}, 100.0)
        status = task_runner._finalize_status(self.task["id"], combine({"llm": llm}), 1)
        self.assertEqual(status, "done")
        self.assertEqual(models.get_task(self.task["id"])["status"], "done")

    def test_unknown_coverage_is_not_reported_as_done(self):
        from app.services.coverage import TaskCoverage
        status = task_runner._finalize_status(self.task["id"], TaskCoverage.unknown("旧数据"), 0)
        self.assertEqual(status, "partial")
        self.assertIn("覆盖率未知", models.get_task(self.task["id"])["message"])


class F02BlockOutcomeTest(unittest.TestCase):
    def _run(self, response):
        client = FakeClient(response)
        points, coverage, warnings = asyncio.run(find_points(
            client, SENTENCES, AXLE_CFG, gpu_serial=False))
        return points, coverage, warnings

    def test_protocol_invalid_is_failure_not_success(self):
        points, coverage, _w = self._run(
            {"content": "{\"unexpected\":1}", "finish_reason": "stop",
             "parsed": {"unexpected": "no points array"}})
        self.assertEqual(points, [])
        self.assertEqual(len(coverage.failed), 1)
        self.assertFalse(coverage.complete)
        self.assertEqual(combine({"llm": coverage}).status, "partial")

    def test_empty_points_is_success(self):
        points, coverage, _w = self._run(
            {"content": "{\"points\":[]}", "finish_reason": "stop",
             "parsed": {"points": []}})
        self.assertEqual(points, [])
        self.assertEqual(coverage.ok, 1)
        self.assertTrue(coverage.complete)
        self.assertEqual(combine({"llm": coverage}).status, "complete")

    def test_truncated_output_is_failure(self):
        _p, coverage, _w = self._run(
            {"content": "{\"points\":[", "finish_reason": "length", "parsed": None})
        self.assertEqual(len(coverage.failed), 1)
        self.assertIn("截断", coverage.failed[0]["error"])

    def test_all_invalid_items_is_degraded(self):
        _p, coverage, _w = self._run(
            {"content": "{}", "finish_reason": "stop",
             "parsed": {"points": [{"start_id": 99, "end_id": 99, "score": 8}]}})
        self.assertEqual(coverage.degraded, 1)
        self.assertFalse(coverage.complete)


class F04PolicyFailClosedTest(unittest.TestCase):
    def setUp(self):
        self.ws = Workspace().activate()
        self.ws.write_config()
        self.cfg = config_module.load_config()

    def tearDown(self):
        self.ws.cleanup()

    def test_unknown_mode_is_rejected(self):
        cfg = config_module.load_config()
        cfg["inference"]["mode"] = "strict_lcoal"
        with self.assertRaises(PolicyViolation):
            InferencePolicy(cfg)

    def test_strict_bearer_does_not_borrow_global_key(self):
        policy = InferencePolicy(self.cfg)
        target = policy.resolve_target("llm", "http://127.0.0.1:11434/v1",
                                       "", "bearer", "sk-cloud", "inherit")
        self.assertFalse(target.send_auth)
        self.assertIn("不回退", target.auth_reason)

    def test_strict_bearer_uses_endpoint_key(self):
        policy = InferencePolicy(self.cfg)
        target = policy.resolve_target("llm", "http://127.0.0.1:11434/v1",
                                       "sk-local", "bearer", "sk-cloud", "inherit")
        self.assertTrue(target.send_auth)


class F05RuntimeLifecycleTest(unittest.TestCase):
    class FakeRuntime:
        manages_residency = True

        def __init__(self, release_ok=True):
            self.calls: list[str] = []
            self.release_ok = release_ok

        async def prepare(self, profile):
            self.calls.append("prepare")
            return {"ok": True}

        async def release(self, reason):
            self.calls.append("release")
            return {"released": self.release_ok,
                    "detail": "" if self.release_ok else "模型仍在驻留"}

    def test_prepare_generate_release_order(self):
        rt = self.FakeRuntime()

        async def scenario():
            gpu = GpuStageCoordinator()
            async with gpu.hold("llm", "", enabled=True, runtime=rt):
                rt.calls.append("generate")
            async with gpu.hold("asr", "", enabled=True):
                rt.calls.append("next_asr")
            return rt.calls

        self.assertEqual(asyncio.run(scenario()),
                         ["prepare", "generate", "release", "next_asr"])

    def test_release_failure_blocks_next_stage(self):
        rt = self.FakeRuntime(release_ok=False)

        async def scenario():
            gpu = GpuStageCoordinator()
            async with gpu.hold("llm", "", enabled=True, runtime=rt):
                pass
            blocked = ""
            try:
                async with gpu.hold("asr", "", enabled=True):
                    pass
            except StageBlocked as exc:
                blocked = str(exc)
            return blocked, gpu.snapshot()

        blocked, snapshot = asyncio.run(scenario())
        self.assertIn("未能确认释放", blocked)
        self.assertIn("驻留", snapshot["release_failure"])

    def test_managed_runtime_waits_for_readiness(self):
        from app.services.local_runtime import ManagedProcessRuntime
        with LocalOpenAIServer() as server:
            rt = ManagedProcessRuntime(
                ["python", "-c", "import time; time.sleep(30)"],
                health_url=server.base_url[:-3], timeout=20)

            async def scenario():
                # 同一个事件循环内完成（子进程句柄绑定创建它的循环）
                result = await rt.prepare({"model": "x"})
                state = await rt.inspect()
                released = await rt.release("test")
                return result, state, released

            result, state, released = asyncio.run(scenario())
            self.assertTrue(result["ok"], result)
            self.assertTrue(result["prepared"])
            self.assertEqual(state["resident"], "loaded")
            self.assertTrue(released["released"])

    def test_managed_runtime_detects_early_exit(self):
        from app.services.local_runtime import ManagedProcessRuntime
        rt = ManagedProcessRuntime(
            ["python", "-c", "import sys; sys.exit(3)"],
            health_url="http://127.0.0.1:9", timeout=8)
        result = asyncio.run(rt.prepare({}))
        self.assertFalse(result["ok"], result)
        self.assertIn("退出", result.get("readiness", ""))

    def test_external_runtime_does_not_claim_release(self):
        from app.services.local_runtime import ExternalRuntime
        rt = ExternalRuntime("http://127.0.0.1:11434/v1")
        self.assertFalse(rt.manages_residency)
        self.assertFalse(asyncio.run(rt.release("x"))["released"])


class F06IdentityTest(unittest.TestCase):
    def setUp(self):
        self.ws = Workspace().activate()
        self.ws.write_config()
        self.cfg = config_module.load_config()

    def tearDown(self):
        self.ws.cleanup()

    def test_asr_identity_changes_with_source(self):
        from app.services.identity import source_identity
        video = self.ws.root / "v.mp4"
        video.write_bytes(b"abc")
        s1 = source_identity(video)
        meta1 = asr_identity(self.cfg, s1, {"chunks": []}, "0.6.0")
        video.write_bytes(b"abcdef")
        s2 = source_identity(video)
        meta2 = asr_identity(self.cfg, s2, {"chunks": []}, "0.6.0")
        self.assertNotEqual(meta1["digest"], meta2["digest"])

    def test_asr_identity_changes_with_params(self):
        from app.services.identity import source_identity
        video = self.ws.root / "v.mp4"
        video.write_bytes(b"abc")
        src = source_identity(video)
        a = asr_identity(self.cfg, src, {"chunks": []}, "0.6.0")
        self.cfg.asr.local_beam_size = 1
        b = asr_identity(self.cfg, src, {"chunks": []}, "0.6.0")
        self.assertNotEqual(a["digest"], b["digest"])

    def test_asr_cache_identity_mismatch_is_ignored(self):
        tdir = self.ws.root / "task"
        tdir.mkdir()
        (tdir / "asr.json").write_text("[]", encoding="utf-8")
        (tdir / "asr_meta.json").write_text('{"digest": "old"}', encoding="utf-8")
        segments, stage = task_runner._load_asr_cache(tdir, "new")
        self.assertIsNone(segments)
        self.assertIsNone(stage)

    def test_block_ledger_requires_same_identity(self):
        path = self.ws.root / "ledger.json"
        first = BlockLedger(path, identity_digest="a")
        first.put("sig", {"status": "success_with_points", "points": []})
        first.save()
        same = BlockLedger(path, identity_digest="a")
        self.assertIsNotNone(same.get("sig"))
        other = BlockLedger(path, identity_digest="b")
        self.assertIsNone(other.get("sig"))
        self.assertEqual(other.stats()["discarded"], "identity_changed")

    def test_ledger_only_reuses_clean_success(self):
        path = self.ws.root / "ledger2.json"
        ledger = BlockLedger(path, identity_digest="x")
        ledger.put("bad", {"status": "failed", "error": "x"})
        ledger.put("good", {"status": "success_with_points", "points": []})
        self.assertIsNone(ledger.get("bad"))
        self.assertIsNotNone(ledger.get("good"))


class F07ProbeModelTest(unittest.TestCase):
    def setUp(self):
        self.ws = Workspace().activate()
        self.ws.write_config()
        self.server = LocalOpenAIServer().__enter__()
        cfg = config_module.load_config()
        cfg["ai"]["base_url"] = self.server.base_url
        cfg["ai"]["llm_model"] = "configured-model-x"
        self.cfg = cfg

    def tearDown(self):
        self.server.__exit__()
        self.ws.cleanup()

    def test_probe_uses_configured_model_not_first_listed(self):
        from app.services.ai_client import AIClient

        async def run():
            client = AIClient(self.cfg)
            try:
                return await client.probe("llm")
            finally:
                await client.close()

        result = asyncio.run(run())
        self.assertEqual(result["model"], "configured-model-x")
        self.assertFalse(result["models_has_selected"])  # 假服务只列 local-model-4b
        self.assertTrue(result["ok"])
        self.assertTrue(result["verified_capabilities"])
        sent = [r for r in self.server.requests if r["path"].endswith("/chat/completions")]
        self.assertTrue(sent)
        self.assertEqual(sent[-1]["json"].get("model"), "configured-model-x")


class F09ExportStagingTest(unittest.TestCase):
    def setUp(self):
        self.ws = Workspace().activate()
        init_db(self.ws.db_path)

    def tearDown(self):
        self.ws.cleanup()

    def test_temp_file_lives_in_staging_dir(self):
        from app.services.exporter import _temp_path
        out = Path(self.ws.root) / "exports" / "clip_001_0.00s_2.00s_job.mp4"
        tmp = _temp_path(out)
        self.assertEqual(tmp.parent.name, ".staging")
        self.assertTrue(tmp.name.endswith(".mp4"))

    def test_partial_files_are_not_listed(self):
        from app.api.export import list_exports
        task = models.create_task("/tmp/x.mp4", None, 0.0, duration=10.0)
        export_dir = Path(config_module.load_config().data.tasks_dir) / task["id"] / "exports"
        (export_dir / ".staging").mkdir(parents=True)
        (export_dir / ".staging" / "clip.part.mp4").write_bytes(b"x")
        (export_dir / "clip_001_0.00s_2.00s_job.part.mp4").write_bytes(b"incomplete")
        (export_dir / "clip_001_0.00s_2.00s_job.mp4").write_bytes(b"full")
        listing = asyncio.run(list_exports(task["id"]))
        names = [f["filename"] for f in listing]
        self.assertEqual(names, ["clip_001_0.00s_2.00s_job.mp4"])


if __name__ == "__main__":
    unittest.main()
