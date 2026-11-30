from types import SimpleNamespace
import unittest

from app.services.axle import merge_points, refine_axle_bounds
from app.services.coverage import STATUS_DEGRADED, StageCoverage, TaskCoverage
from app.services.llm_schema import PARSE_EMPTY, validate_points
from app.services.local_asr import cuda_profiles
from app.services.ocr import sample_times


class EditorialTest(unittest.TestCase):
    def test_quote_id_resolves_to_source_transcript(self):
        sentences = {1: {"start": 3, "end": 8, "text": "这是字幕里的原话"}}
        points, warnings, _ = validate_points(
            {"points": [{"start_id": 1, "end_id": 1, "title": "示例", "score": 8,
                         "summary": "解释上下文", "hook": "发生反转", "category": "reaction",
                         "tags": ["反转", "反转"], "quotes": [{"sentence_id": 1, "use": "铺垫"}]}]},
            block_ids=[1], sentences=sentences, block_start=0, block_end=10, media_start=0, media_end=10)
        self.assertEqual(warnings, [])
        self.assertEqual(points[0]["quotes"][0]["text"], sentences[1]["text"])
        self.assertEqual(points[0]["editorial"]["tags"], ["反转"])
        self.assertEqual(points[0]["editorial"]["category"], "reaction")

    def test_merge_requires_shared_event_and_protects_evidence(self):
        first = {"start": 100, "end": 140, "title": "话题 A", "reason": "", "score": 8,
                 "editorial": {"event": "话题 A"}, "quotes": [{"sentence_id": 1, "start": 102, "end": 136}]}
        second = {"start": 155, "end": 195, "title": "话题 B", "reason": "", "score": 9,
                  "editorial": {"event": "话题 B"}}
        self.assertEqual(len(merge_points([first, second], SimpleNamespace())), 2)
        second["editorial"] = {"event": "话题 A"}
        self.assertEqual(len(merge_points([first, second], SimpleNamespace())), 1)
        refined = refine_axle_bounds(first, [{"start": 102, "end": 105}, {"start": 136, "end": 141}])
        self.assertEqual((refined["start"], refined["end"]), (100, 140))

    def test_degraded_block_has_partial_summary(self):
        stage = StageCoverage("llm", total_seconds=30,
                              items=[{"key": "window", "start": 0, "end": 30, "status": STATUS_DEGRADED}])
        coverage = TaskCoverage({"llm": stage})
        self.assertTrue(coverage.partial)
        self.assertIn("降级 1", coverage.summary())

    def test_valid_point_below_score_threshold_is_a_successful_empty_window(self):
        points, warnings, outcome = validate_points(
            {"points": [{"start_id": 1, "end_id": 1, "score": 4}]},
            block_ids=[1], sentences={1: {"start": 3, "end": 8, "text": "普通片段"}},
            block_start=0, block_end=10, media_start=0, media_end=10)
        self.assertEqual((points, warnings, outcome), ([], [], PARSE_EMPTY))

    def test_ocr_sampling_is_bounded_and_inside_clip(self):
        self.assertEqual(len(sample_times(10, 3610)), 7)
        times = sample_times(4.5, 5.5)
        self.assertTrue(all(4.5 < t < 5.5 for t in times))

    def test_auto_cuda_uses_light_profile_without_waiting_for_batch(self):
        self.assertEqual(cuda_profiles("default", True, 3050), [("int8_float16", False)])
        self.assertEqual(cuda_profiles("float16", True, 3050), [("float16", False)])
        self.assertEqual(cuda_profiles("default", True, 6500)[0], ("default", True))
