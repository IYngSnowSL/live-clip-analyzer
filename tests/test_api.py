"""API 层回归：复核合并 / 404 / 配置校验与隔离 / 密钥不外发 / Range 流式。"""
from __future__ import annotations

import json
import csv
import os
import unittest
from pathlib import Path

import yaml

from app import config as config_module
from app import models
from app.database import init_db

from .support import REPO_ROOT, LocalOpenAIServer, Workspace, file_digest

REAL_LOCAL_CONFIG = REPO_ROOT / "config.local.yaml"


class ApiTestBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ws = Workspace().activate()
        import app.main as main_module
        from fastapi.testclient import TestClient
        cls.main = main_module
        cls._client_cm = TestClient(main_module.app)
        cls.client = cls._client_cm.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls._client_cm.__exit__(None, None, None)
        cls.ws.cleanup()

    def setUp(self):
        # 每个用例重建数据库，避免相互影响
        local = self.ws.root / "config.local.yaml"
        if local.exists():
            local.unlink()
        init_db(self.ws.db_path)

    def make_task(self, status: str = "done", duration: float = 60.0) -> str:
        task = models.create_task("/tmp/video.mp4", None, 0.0, duration=duration)
        models.update_task(task["id"], status=status)
        return task["id"]


class ReviewApiTest(ApiTestBase):
    def test_csv_keeps_legacy_columns_and_can_include_editorial_fields(self):
        tid = self.make_task()
        models.save_axles(tid, [{
            "axle_index": 0, "start": 1, "end": 21, "title": "反转片段", "score": 8,
            "editorial": {"summary": "=内容", "hook": "反转", "category": "humor", "tags": ["挑战", "倒计时"]},
        }])
        path = f"/api/tasks/{tid}/axles.csv"
        original = list(csv.reader(self.client.get(path).content.decode("utf-8-sig").splitlines()))
        enriched = list(csv.reader(self.client.get(path + "?editorial=true").content.decode("utf-8-sig").splitlines()))
        self.assertEqual(enriched[0][:7], original[0])
        self.assertEqual(enriched[0][7:], ["梗概", "剪辑看点", "类型", "关键词"])
        self.assertEqual(enriched[1][7:], ["'=内容", "反转", "搞笑", "挑战、倒计时"])

    def test_partial_update_merges_with_existing_values(self):
        tid = self.make_task(duration=60.0)
        models.save_axles(tid, [{"task_id": tid, "axle_index": 0, "start": 0.0,
                                 "end": 24.0, "title": "t", "reason": "r", "score": 8}])
        axle = models.get_axles(tid)[0]
        resp = self.client.put(f"/api/tasks/{tid}/axles/{axle['id']}/review",
                               json={"start": 30.0})
        self.assertEqual(resp.status_code, 400, resp.text)
        # 合法调整：只改 start，end 取数据库里的原值
        resp = self.client.put(f"/api/tasks/{tid}/axles/{axle['id']}/review",
                               json={"start": 10.0})
        self.assertEqual(resp.status_code, 200, resp.text)
        saved = models.get_axles(tid)[0]
        self.assertEqual(saved["review_start"], 10.0)
        # 未提交的 end 仍沿用 AI 值（per-field 覆盖），有效区间必须是 10~24
        effective_end = saved["review_end"] if saved["review_end"] is not None else saved["end"]
        self.assertEqual(effective_end, 24.0)

    def test_missing_axle_returns_404(self):
        tid = self.make_task()
        resp = self.client.put(f"/api/tasks/{tid}/axles/999999/review",
                               json={"start": 1.0, "end": 2.0})
        self.assertEqual(resp.status_code, 404)

    def test_review_beyond_duration_rejected(self):
        tid = self.make_task(duration=30.0)
        models.save_axles(tid, [{"task_id": tid, "axle_index": 0, "start": 0.0,
                                 "end": 20.0, "title": "t", "reason": "r", "score": 8}])
        axle = models.get_axles(tid)[0]
        resp = self.client.put(f"/api/tasks/{tid}/axles/{axle['id']}/review",
                               json={"end": 99.0})
        self.assertEqual(resp.status_code, 400)

    def test_nan_review_rejected(self):
        tid = self.make_task(duration=30.0)
        models.save_axles(tid, [{"task_id": tid, "axle_index": 0, "start": 0.0,
                                 "end": 20.0, "title": "t", "reason": "r", "score": 8}])
        axle = models.get_axles(tid)[0]
        raw = json.dumps({"start": 1.0, "end": 2.0}).replace("2.0", "NaN")
        resp = self.client.put(f"/api/tasks/{tid}/axles/{axle['id']}/review",
                               content=raw, headers={"content-type": "application/json"})
        self.assertIn(resp.status_code, (400, 422))


class ConfigApiTest(ApiTestBase):
    def test_invalid_value_rejected_and_not_written(self):
        before = file_digest(REAL_LOCAL_CONFIG)
        resp = self.client.put("/api/config", json={"subtitle_max_chars": -1})
        self.assertEqual(resp.status_code, 400, resp.text)
        local = self.ws.root / "config.local.yaml"
        self.assertFalse(local.exists(), "校验失败不得落盘")
        self.assertEqual(file_digest(REAL_LOCAL_CONFIG), before,
                         "不得触碰真实 config.local.yaml")

    def test_relation_error_rejected(self):
        resp = self.client.put("/api/config",
                               json={"target_min_seconds": 100, "target_max_seconds": 50})
        self.assertEqual(resp.status_code, 400)

    def test_valid_update_written_only_inside_temp_root(self):
        before = file_digest(REAL_LOCAL_CONFIG)
        resp = self.client.put("/api/config", json={
            "base_url": "http://127.0.0.1:11434/v1",
            "inference_mode": "strict_local",
            "target_max_seconds": 600,
        })
        self.assertEqual(resp.status_code, 200, resp.text)
        local = self.ws.root / "config.local.yaml"
        self.assertTrue(local.exists())
        saved = yaml.safe_load(local.read_text(encoding="utf-8"))
        self.assertEqual(saved["ai"]["base_url"], "http://127.0.0.1:11434/v1")
        self.assertEqual(saved["axle"]["target_max_seconds"], 600)
        self.assertEqual(file_digest(REAL_LOCAL_CONFIG), before)

    def test_get_reports_policy_and_errors(self):
        resp = self.client.get("/api/config")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertIn("policy", body)
        self.assertIn("inference_mode", body)
        self.assertEqual(body["policy"]["mode"], "strict_local")


class TestConnectionKeyScopingTest(ApiTestBase):
    def _write_local(self, payload: dict) -> None:
        local = self.ws.root / "config.local.yaml"
        local.write_text(yaml.safe_dump(payload, allow_unicode=True), encoding="utf-8")

    def test_bearer_endpoint_key_reused_only_for_same_address(self):
        with LocalOpenAIServer() as server:
            self._write_local({
                "ai": {
                    "base_url": server.base_url,
                    "llm_model": "m-1",
                    "auth_mode": "bearer",
                    "endpoints": {"llm": {"api_key": "sk-stored-secret"}},
                },
            })
            resp = self.client.post("/api/config/test-connection",
                                    json={"kind": "llm", "base_url": server.base_url,
                                          "api_key": ""})
            self.assertEqual(resp.status_code, 200, resp.text)
            body = resp.json()
            self.assertTrue(body["ok"], body)
            self.assertTrue(body["auth_sent"])
            auth = [r["headers"].get("authorization") for r in server.requests]
            self.assertTrue(any(a and "sk-stored-secret" in a for a in auth),
                            "地址一致时应复用该端点的专用密钥")

        with LocalOpenAIServer() as other:
            resp = self.client.post("/api/config/test-connection",
                                    json={"kind": "llm", "base_url": other.base_url,
                                          "api_key": ""})
            self.assertEqual(resp.status_code, 200, resp.text)
            for req in other.requests:
                self.assertNotIn("authorization", req["headers"],
                                 "地址变了就不能把旧密钥发过去（R22）")

    def test_auth_mode_none_never_sends_authorization(self):
        """F04：连通测试与正常客户端必须用同一套认证语义。"""
        with LocalOpenAIServer() as server:
            self._write_local({
                "ai": {
                    "base_url": server.base_url,
                    "llm_model": "m-1",
                    "api_key": "sk-should-not-be-sent",
                    "auth_mode": "none",
                },
            })
            resp = self.client.post("/api/config/test-connection",
                                    json={"kind": "global", "base_url": server.base_url,
                                          "api_key": "", "model": "m-1"})
            body = resp.json()
            self.assertTrue(body["ok"], body)
            self.assertFalse(body["auth_sent"])
            for req in server.requests:
                self.assertNotIn("authorization", req["headers"])

    def test_remote_address_blocked_by_policy(self):
        resp = self.client.post("/api/config/test-connection",
                                json={"kind": "global",
                                      "base_url": "https://api.openai.com/v1",
                                      "api_key": "sk-x"})
        body = resp.json()
        self.assertFalse(body["ok"])
        self.assertTrue(body.get("blocked"))

    def test_deep_probe_uses_given_model(self):
        with LocalOpenAIServer() as server:
            resp = self.client.post("/api/config/test-connection",
                                    json={"kind": "llm", "base_url": server.base_url,
                                          "api_key": "", "model": "explicit-model",
                                          "deep": True})
            body = resp.json()
            self.assertTrue(body["ok"], body)
            deep = body["deep"]
            self.assertTrue(deep["ok"], deep)
            self.assertEqual(deep["model"], "explicit-model")
            sent = [r for r in server.requests if r["path"].endswith("/chat/completions")]
            self.assertTrue(sent)
            self.assertEqual(sent[-1]["json"].get("model"), "explicit-model")

    def test_unknown_inference_mode_rejected(self):
        self._write_local({"inference": {"mode": "strict_lcoal"}})
        resp = self.client.post("/api/config/test-connection",
                                json={"kind": "llm",
                                      "base_url": "https://example.invalid/v1"})
        self.assertEqual(resp.status_code, 400, resp.text)
        self.assertIn("inference.mode", resp.text)


class RangeResponseTest(ApiTestBase):
    def test_range_is_streamed_in_bounded_chunks(self):
        tid = self.make_task()
        target = self.ws.root / "data" / "tasks" / tid / "converted" / "video.mp4"
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = os.urandom(1024 * 1024)
        target.write_bytes(payload)

        resp = self.client.get(f"/api/tasks/{tid}/video",
                               headers={"Range": "bytes=0-1023"})
        self.assertEqual(resp.status_code, 206)
        self.assertEqual(resp.content, payload[:1024])
        self.assertEqual(resp.headers["content-range"], "bytes 0-1023/1048576")
        self.assertEqual(resp.headers["content-length"], "1024")

        resp = self.client.get(f"/api/tasks/{tid}/video",
                               headers={"Range": "bytes=99999999-"})
        self.assertEqual(resp.status_code, 416)

        resp = self.client.get(f"/api/tasks/{tid}/video",
                               headers={"Range": "bytes=-16"})
        self.assertEqual(resp.status_code, 206)
        self.assertEqual(resp.content, payload[-16:])


class RecoverApiTest(ApiTestBase):
    def test_recover_from_failed_starts_task(self):
        from unittest.mock import patch
        tid = self.make_task(status="failed")
        with patch("app.api.tasks.start_task", return_value=True) as started:
            resp = self.client.post(f"/api/tasks/{tid}/recover")
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertTrue(started.called)
        self.assertEqual(models.get_task(tid)["status"], "pending")

    def test_recover_rejected_while_running(self):
        tid = self.make_task(status="running")
        resp = self.client.post(f"/api/tasks/{tid}/recover")
        self.assertEqual(resp.status_code, 400)

    def test_recover_conflict_when_start_refuses(self):
        from unittest.mock import patch
        tid = self.make_task(status="partial")
        with patch("app.api.tasks.start_task", return_value=False):
            resp = self.client.post(f"/api/tasks/{tid}/recover")
        self.assertEqual(resp.status_code, 409)

    def test_recover_missing_task(self):
        resp = self.client.post("/api/tasks/nope/recover")
        self.assertEqual(resp.status_code, 404)


class BatchValidationTest(ApiTestBase):
    def test_directory_is_not_accepted_as_video(self):
        d = self.ws.root / "somedir"
        d.mkdir()
        resp = self.client.post("/api/tasks", json={"video_path": str(d)})
        self.assertEqual(resp.status_code, 400)

    def test_bad_batch_leaves_no_task(self):
        good = self.ws.root / "a.mp4"
        good.write_bytes(b"fake")
        resp = self.client.post("/api/tasks/batch",
                                json={"video_paths": [str(good), str(self.ws.root / "missing.mp4")]})
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(models.list_tasks(), [], "整批失败不能留下已启动任务（R11）")


if __name__ == "__main__":
    unittest.main()
