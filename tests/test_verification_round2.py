"""2026-11-03 第二轮验证（V01–V14）的回归：断言修复后的正确行为。"""
from __future__ import annotations

import asyncio
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

from app import config as config_module
from app.database import init_db
from app.services import axle as axle_mod
from app.services import identity as identity_mod
from app.services.ai_client import _same_model, _validate_probe_points
from app.services.gpu_stage import GpuStageCoordinator, StageBlocked
from app.services.local_asr import classify_chunks
from app.services.local_runtime import (
    ManagedProcessRuntime, OllamaRuntime, UnavailableRuntime, build_runtime,
)
from app.services.llm_schema import estimate_tokens, index_segments, validate_points
from app.workers import task_runner

from .support import Workspace


def cfg_ns(**kw):
    base = dict(target_min_seconds=30, target_max_seconds=60, hard_max_seconds=120,
                merge_gap_seconds=0, min_axle_seconds=5, max_axles=100,
                output_reserve_tokens=1200, prompt_safety_margin=200,
                prompt_token_budget=6000, window_seconds=600, overlap_seconds=60,
                silence_threshold_db=-35, silence_min_seconds=0.4)
    base.update(kw)
    return SimpleNamespace(**base)


class _FlakyOllama(BaseHTTPRequestHandler):
    """POST /api/generate 成功，GET /api/ps 返回 503（模拟查不到驻留状态）。"""

    def log_message(self, *args):
        return

    def _send(self, payload, code=200):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._send({"error": "unavailable"}, 503)

    def do_POST(self):
        length = int(self.headers.get("content-length") or 0)
        if length:
            self.rfile.read(length)
        self._send({"done": True})


class V01QueuedStageTest(unittest.TestCase):
    class FailingRuntime:
        manages_residency = True

        async def prepare(self, profile):
            return {"ok": True}

        async def release(self, reason):
            return {"released": False, "detail": "still resident"}

    def test_queued_stage_is_blocked_after_release_failure(self):
        rt = self.FailingRuntime()

        async def scenario():
            gpu = GpuStageCoordinator()
            entered = asyncio.Event()
            first_done = asyncio.Event()

            async def first():
                async with gpu.hold("llm", "", enabled=True, runtime=rt):
                    entered.set()
                    await first_done.wait()

            async def second():
                await entered.wait()
                await asyncio.sleep(0.05)  # 确保它在排队
                try:
                    async with gpu.hold("asr", "", enabled=True):
                        return "entered"
                except StageBlocked:
                    return "blocked"

            t1 = asyncio.create_task(first())
            t2 = asyncio.create_task(second())
            await entered.wait()
            await asyncio.sleep(0.1)
            first_done.set()
            await t1
            return await t2

        self.assertEqual(asyncio.run(scenario()), "blocked",
                         "排队中的 ASR 不能在卸载失败后进入")


class V02OllamaUnknownTest(unittest.TestCase):
    def test_unknown_residency_does_not_confirm_release(self):
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), _FlakyOllama)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            base = "http://127.0.0.1:%d/v1" % httpd.server_address[1]
            rt = OllamaRuntime(base, model="m")

            async def run():
                result = await rt.release("test")
                await rt.close()
                return result

            result = asyncio.run(run())
            self.assertFalse(result["released"], result)
            self.assertIn("无法确认", result["detail"])
        finally:
            httpd.shutdown()
            httpd.server_close()


class V03RuntimeEndpointTest(unittest.TestCase):
    def setUp(self):
        self.ws = Workspace().activate()
        self.ws.write_config()
        self.cfg = config_module.load_config()

    def tearDown(self):
        self.ws.cleanup()

    def test_runtime_uses_effective_llm_endpoint(self):
        self.cfg.ai.base_url = "https://example.invalid/v1"
        self.cfg.ai.endpoints["llm"]["base_url"] = "http://127.0.0.1:18080/v1"
        self.cfg.ai.llm_model = "m"
        self.cfg.inference.runtime = "ollama"
        runtime = build_runtime(self.cfg)
        self.assertIsInstance(runtime, OllamaRuntime)
        self.assertEqual(runtime.root, "http://127.0.0.1:18080")

    def test_non_loopback_target_is_rejected(self):
        self.cfg.ai.base_url = "https://example.invalid/v1"
        self.cfg.inference.runtime = "ollama"
        runtime = build_runtime(self.cfg)
        self.assertIsInstance(runtime, UnavailableRuntime)
        result = asyncio.run(runtime.prepare({}))
        self.assertFalse(result["ok"])
        self.assertIn("严格本地", result["detail"])


class V04AsrCacheRetryTest(unittest.TestCase):
    def test_incomplete_cache_triggers_retry(self):
        from app.services.coverage import StageCoverage, build_asr_coverage
        from app.services.ffmpeg_utils import plan_chunks

        chunks = plan_chunks(20, 10)
        failed = build_asr_coverage(chunks, {"chunk_0001.mp3": "boom"}, 20)
        complete = build_asr_coverage(chunks, {}, 20)
        self.assertTrue(task_runner._asr_cache_incomplete(failed))
        self.assertFalse(task_runner._asr_cache_incomplete(complete))
        self.assertFalse(task_runner._asr_cache_incomplete(None))


class V06IdentitySettingsTest(unittest.TestCase):
    def setUp(self):
        self.ws = Workspace().activate()
        self.ws.write_config()
        self.cfg = config_module.load_config()
        self.video = self.ws.root / "v.mp4"
        self.video.write_bytes(b"abc")

    def tearDown(self):
        self.ws.cleanup()

    def test_subtitle_width_changes_asr_identity(self):
        src = identity_mod.source_identity(self.video)
        a = identity_mod.asr_identity(self.cfg, src, {"chunks": []}, "0.6.3")
        self.cfg.asr.subtitle_max_chars = 20
        b = identity_mod.asr_identity(self.cfg, src, {"chunks": []}, "0.6.3")
        self.assertNotEqual(a["digest"], b["digest"])

    def test_effective_endpoint_changes_llm_identity(self):
        asr_meta = {"digest": "x"}
        a = identity_mod.llm_identity(self.cfg, asr_meta, cfg_ns(), "p1", "0.6.3")
        self.cfg.ai.endpoints["llm"]["base_url"] = "http://127.0.0.1:18080/v1"
        b = identity_mod.llm_identity(self.cfg, asr_meta, cfg_ns(), "p1", "0.6.3")
        self.assertNotEqual(a["digest"], b["digest"])


class _ScriptedClient:
    """按块返回预设结果；记录调用次数与每次调用。"""

    concurrency = 1
    llm_model = "fake-model"

    def __init__(self, responses, delay_after_first: float = 0.0):
        self.responses = list(responses)
        self.calls = 0
        self.delay_after_first = delay_after_first

    async def analyze_document_ex(self, text, instruction, json_mode=True,
                                  model=None, max_tokens=1200, kind="llm"):
        self.calls += 1
        index = min(self.calls - 1, len(self.responses) - 1)
        if self.calls > 1 and self.delay_after_first:
            await asyncio.sleep(self.delay_after_first)
        return dict(self.responses[index])


EMPTY_RESPONSE = {"content": '{"points": []}', "finish_reason": "stop",
                  "parsed": {"points": []}, "model": "fake-model"}


class V07LedgerEmptyTest(unittest.TestCase):
    def setUp(self):
        self.ws = Workspace().activate()
        init_db(self.ws.db_path)
        self.ledger_path = self.ws.root / "ledger.json"
        self.sentences = index_segments([{"start": 0, "end": 10, "text": "一句话"}])

    def tearDown(self):
        self.ws.cleanup()

    def test_empty_success_is_reused(self):
        from app.services.identity import BlockLedger

        client = _ScriptedClient([EMPTY_RESPONSE])
        ledger = BlockLedger(self.ledger_path, identity_digest="ident-1")
        asyncio.run(axle_mod.find_points(client, self.sentences, cfg_ns(), gpu_serial=False,
                                         ledger=ledger))
        ledger.save()
        self.assertEqual(client.calls, 1)

        second = _ScriptedClient([EMPTY_RESPONSE])
        ledger2 = BlockLedger(self.ledger_path, identity_digest="ident-1")
        _points, coverage, _w = asyncio.run(axle_mod.find_points(
            second, self.sentences, cfg_ns(), gpu_serial=False, ledger=ledger2))
        self.assertEqual(second.calls, 0, "同样的空结果不应再调模型")
        self.assertTrue(coverage.complete)
        self.assertEqual(ledger2.stats()["reused"], 1)


class V08LedgerPersistenceTest(unittest.TestCase):
    def setUp(self):
        self.ws = Workspace().activate()
        init_db(self.ws.db_path)
        self.ledger_path = self.ws.root / "ledger2.json"
        self.sentences = index_segments([
            {"start": 0, "end": 10, "text": "第一块"},
            {"start": 200, "end": 210, "text": "第二块"},
        ])

    def tearDown(self):
        self.ws.cleanup()

    def test_first_block_survives_cancellation(self):
        from app.services.identity import BlockLedger

        good = {"content": '{"points": []}', "finish_reason": "stop",
                "parsed": {"points": []}, "model": "fake-model"}
        client = _ScriptedClient([good], delay_after_first=5.0)
        ledger = BlockLedger(self.ledger_path, identity_digest="ident-2")
        cfg = cfg_ns(window_seconds=60, overlap_seconds=0)

        async def scenario():
            try:
                await asyncio.wait_for(
                    axle_mod.find_points(client, self.sentences, cfg,
                                         gpu_serial=False, ledger=ledger),
                    timeout=1.5)
            except asyncio.TimeoutError:
                return "cancelled"
            return "finished"

        self.assertEqual(asyncio.run(scenario()), "cancelled")
        self.assertTrue(self.ledger_path.exists(), "账本必须在任务结束前就落盘")
        data = json.loads(self.ledger_path.read_text(encoding="utf-8"))
        self.assertGreaterEqual(len(data.get("blocks") or {}), 1,
                                "取消前完成的块必须已经持久化")


class V09EvidenceTest(unittest.TestCase):
    def test_missing_quotes_marks_unverified(self):
        indexed = index_segments([{"start": 0, "end": 10, "text": "真话"}])
        points, warnings, outcome = validate_points(
            {"points": [{"start_id": 1, "end_id": 1, "score": 8,
                         "title": "t", "reason": "FABRICATED words"}]},
            block_ids=[1], sentences={s["id"]: s for s in indexed},
            block_start=0.0, block_end=10.0, media_start=0.0, media_end=10.0)
        self.assertEqual(outcome, "ok")
        self.assertFalse(points[0]["evidence_ok"])
        self.assertTrue(any("缺少可核实原话" in w for w in warnings))


class V10SplitReasonTest(unittest.TestCase):
    def test_split_drops_out_of_range_reference(self):
        sentences = index_segments([
            {"start": 0, "end": 55, "text": "前半"},
            {"start": 55, "end": 110, "text": "结尾"},
        ])
        axles = axle_mod.merge_points([{
            "start": 0, "end": 110, "title": "结尾梗", "score": 8,
            "reason": "[002] end words form the punchline",
        }], cfg_ns(target_max_seconds=60, hard_max_seconds=180,
                   target_min_seconds=5, min_axle_seconds=5), sentences)
        self.assertGreaterEqual(len(axles), 2)
        first = min(axles, key=lambda a: a["start"])
        self.assertNotIn("[002]", first["reason"],
                         "第一段不应保留第二段的引用")


class V11ProbeIdentityTest(unittest.TestCase):
    def test_model_comparison(self):
        self.assertTrue(_same_model("m", "m:latest"))
        self.assertTrue(_same_model("M", "m"))
        self.assertFalse(_same_model("a", "b"))
        self.assertFalse(_same_model("", "b"))

    def test_schema_validation(self):
        ok, _ = _validate_probe_points([{"start": "01:00:00", "end": "01:00:05", "score": 8}])
        self.assertTrue(ok)
        bad, detail = _validate_probe_points([{"start": "01:00:00", "end": "01:00:05"}])
        self.assertFalse(bad)
        self.assertIn("score", detail)
        bad_missing_time, detail2 = _validate_probe_points([{"title": "x", "score": 8}])
        self.assertFalse(bad_missing_time)
        self.assertIn("start", detail2)
        bad2, _ = _validate_probe_points([{"start": 1, "end": 2, "score": 99}])
        self.assertFalse(bad2)


class V12V13ChunkClassificationTest(unittest.TestCase):
    def test_empty_output_is_success_but_missing_file_is_failure(self):
        planned = [Path("chunk_0000.mp3"), Path("chunk_0001.mp3"), Path("chunk_0002.mp3")]
        results = {planned[0]: [], planned[1]: [{"start": 0, "end": 1, "text": "x"}]}
        missing = [planned[2]]
        failed = classify_chunks(planned, results, missing)
        self.assertNotIn("chunk_0000.mp3", failed, "空输出（静音块）应算成功")
        self.assertNotIn("chunk_0001.mp3", failed)
        self.assertIn("chunk_0002.mp3", failed, "缺失文件必须算失败")

    def test_no_output_entry_is_failure(self):
        planned = [Path("a.mp3")]
        failed = classify_chunks(planned, {}, [])
        self.assertIn("a.mp3", failed)


class V14OversizedSentenceTest(unittest.TestCase):
    def test_single_huge_sentence_is_split_before_request(self):
        huge = "字" * 20000
        sentences = index_segments([{"start": 0, "end": 600, "text": huge}])
        cfg = cfg_ns(prompt_token_budget=2000, output_reserve_tokens=400,
                     prompt_safety_margin=100)
        exploded, splits = axle_mod._explode_oversized(sentences, cfg)
        self.assertGreater(splits, 1)
        self.assertGreater(len(exploded), 1)
        ids = [s["id"] for s in exploded]
        self.assertEqual(ids, list(range(1, len(exploded) + 1)))
        # 每个时间片都要落在原区间内且首尾相接
        self.assertAlmostEqual(exploded[0]["start"], 0.0)
        self.assertAlmostEqual(exploded[-1]["end"], 600.0)

        blocks = axle_mod.plan_blocks(exploded, cfg)
        fixed = axle_mod._fixed_token_cost(cfg)
        for block in blocks:
            total = estimate_tokens(block["text"]) + fixed
            self.assertLessEqual(total, cfg.prompt_token_budget * 1.02,
                                 "细分后仍不应构造超预算请求")


if __name__ == "__main__":
    unittest.main()
