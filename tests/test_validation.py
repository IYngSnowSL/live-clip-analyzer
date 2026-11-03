"""配置与请求参数校验（R01 / R08）。"""
from __future__ import annotations

import copy
import math
import unittest

from app import config as config_module
from app.services.validation import (
    ConfigError, RequestError, validate_config, validate_reaxle_overrides,
    validate_review_bounds,
)


def base_cfg() -> dict:
    return copy.deepcopy(config_module.DEFAULTS)


class ConfigValidationTest(unittest.TestCase):
    def test_defaults_are_valid(self):
        validate_config(base_cfg())

    def _expect_error(self, mutate, field: str):
        cfg = base_cfg()
        mutate(cfg)
        with self.assertRaises(ConfigError) as ctx:
            validate_config(cfg)
        fields = [f for f, _ in ctx.exception.errors]
        self.assertIn(field, fields)

    def test_subtitle_max_chars_must_be_positive(self):
        self._expect_error(lambda c: c["asr"].__setitem__("subtitle_max_chars", -1),
                           "asr.subtitle_max_chars")
        self._expect_error(lambda c: c["asr"].__setitem__("subtitle_max_chars", 0),
                           "asr.subtitle_max_chars")

    def test_unknown_engine_rejected(self):
        self._expect_error(lambda c: c["asr"].__setitem__("engine", "magic"), "asr.engine")

    def test_target_relations(self):
        self._expect_error(lambda c: c["axle"].__setitem__("target_min_seconds", 0),
                           "axle.target_min_seconds")
        # min > max 才算非法（默认 max 已恢复为 3600）
        self._expect_error(lambda c: c["axle"].__setitem__("target_min_seconds", 4000),
                           "axle.target_min_seconds")
        self._expect_error(lambda c: c["axle"].__setitem__("target_max_seconds", -5),
                           "axle.target_max_seconds")

    def test_hard_max_cannot_be_below_target_max(self):
        def mutate(c):
            c["axle"]["target_max_seconds"] = 7200
            c["axle"]["hard_max_seconds"] = 3600
        self._expect_error(mutate, "axle.target_max_seconds")

    def test_budget_must_fit_context(self):
        def mutate(c):
            c["ai"]["num_ctx"] = 4096
            c["axle"]["prompt_token_budget"] = 6000
        self._expect_error(mutate, "axle.prompt_token_budget")

    def test_runtime_mode_enum(self):
        self._expect_error(lambda c: c["inference"].__setitem__("runtime", "magic"),
                           "inference.runtime")

    def test_defaults_restore_target_max_3600(self):
        cfg = base_cfg()
        self.assertEqual(cfg["axle"]["target_max_seconds"], 3600)
        self.assertEqual(cfg["axle"]["hard_max_seconds"], 3600)

    def test_nan_rejected(self):
        self._expect_error(
            lambda c: c["axle"].__setitem__("target_max_seconds", float("nan")),
            "axle.target_max_seconds")

    def test_inference_mode_enum(self):
        self._expect_error(lambda c: c["inference"].__setitem__("mode", "cloud"),
                           "inference.mode")

    def test_normalisation_of_integer_fields(self):
        cfg = base_cfg()
        cfg["asr"]["subtitle_max_chars"] = 30.0
        cfg["axle"]["window_seconds"] = 600.0
        result = validate_config(cfg)
        self.assertIsInstance(result["asr"]["subtitle_max_chars"], int)
        self.assertIsInstance(result["axle"]["window_seconds"], int)


class RequestValidationTest(unittest.TestCase):
    def test_reaxle_overrides(self):
        self.assertEqual(validate_reaxle_overrides({"fine_mode": True}), {"fine_mode": True})
        with self.assertRaises(RequestError):
            validate_reaxle_overrides({"target_min_seconds": 0})
        with self.assertRaises(RequestError):
            validate_reaxle_overrides({"target_max_seconds": float("inf")})
        with self.assertRaises(RequestError):
            validate_reaxle_overrides({"target_min_seconds": 100, "target_max_seconds": 50})

    def test_review_bounds(self):
        self.assertEqual(validate_review_bounds(1.5, 9.5, 10.0), (1.5, 9.5))
        with self.assertRaises(RequestError):
            validate_review_bounds(9.0, 3.0, 10.0)
        with self.assertRaises(RequestError):
            validate_review_bounds(1.0, 11.0, 10.0)
        with self.assertRaises(RequestError):
            validate_review_bounds(-1.0, 3.0, None)


class DefaultsNotPollutedTest(unittest.TestCase):
    def test_loading_config_does_not_mutate_defaults(self):
        from .support import Workspace

        ws = Workspace().activate()
        try:
            before = copy.deepcopy(config_module.DEFAULTS)
            cfg = config_module.load_config()
            cfg["inference"]["mode"] = "allow_remote"
            cfg["axle"]["target_max_seconds"] = 42
            self.assertEqual(config_module.DEFAULTS, before,
                             "load_config 的返回值不得与 DEFAULTS 共享嵌套对象")
        finally:
            ws.cleanup()


if __name__ == "__main__":
    unittest.main()
