"""打轴核心逻辑：输出校验 / 长度约束 / 时间坐标 / 覆盖率 / 弹幕峰值。"""
from __future__ import annotations

import unittest

from app.services.axle import merge_points, recheck_lengths, _split_span
from app.services.coverage import (
    TaskCoverage, build_asr_coverage, build_llm_coverage, combine,
)
from app.services.danmaku import find_peaks, parse_danmaku, peaks_in_range
from app.services.ffmpeg_utils import plan_chunks
from app.services.llm_schema import (
    PARSE_ALL_INVALID, PARSE_EMPTY, PARSE_OK, PARSE_PROTOCOL_INVALID,
    build_window_block, estimate_tokens, index_segments, validate_points,
)


def cfg_ns(**kw):
    from types import SimpleNamespace
    base = dict(target_min_seconds=30, target_max_seconds=60, hard_max_seconds=120,
                merge_gap_seconds=30, min_axle_seconds=5, max_axles=100,
                output_reserve_tokens=1200, prompt_safety_margin=200,
                prompt_token_budget=6000, window_seconds=600, overlap_seconds=60)
    base.update(kw)
    return SimpleNamespace(**base)


SEGMENTS = [
    {"start": 0.0, "end": 5.0, "text": "第一句"},
    {"start": 5.0, "end": 11.0, "text": "第二句"},
    {"start": 11.0, "end": 18.0, "text": "第三句"},
]


class SentenceIndexTest(unittest.TestCase):
    def test_ids_are_stable_and_skip_invalid(self):
        segs = SEGMENTS + [{"start": "bad", "end": 3, "text": "x"},
                           {"start": 20.0, "end": 20.0, "text": "zero"}]
        indexed = index_segments(segs)
        self.assertEqual([s["id"] for s in indexed], [1, 2, 3])
        self.assertEqual(indexed[0]["text"], "第一句")

    def test_token_budget_accounts_fixed_cost(self):
        long_segments = [{"start": i * 5.0, "end": i * 5.0 + 5, "text": "字" * 200}
                         for i in range(10)]
        indexed = index_segments(long_segments)
        plain = build_window_block(indexed, 0.0, 60.0, token_budget=800)
        with_fixed = build_window_block(indexed, 0.0, 60.0, token_budget=800,
                                        fixed_tokens=500)
        self.assertGreaterEqual(len(with_fixed), len(plain))
        ids = [i for b in with_fixed for i in b["ids"]]
        self.assertEqual(ids, [s["id"] for s in indexed])


class ValidatePointsTest(unittest.TestCase):
    def setUp(self):
        self.indexed = index_segments(SEGMENTS)
        self.by_id = {s["id"]: s for s in self.indexed}

    def _validate(self, payload, ids=(1, 2, 3), start=0.0, end=18.0):
        return validate_points(payload, block_ids=ids, sentences=self.by_id,
                               block_start=start, block_end=end,
                               media_start=0.0, media_end=100.0)

    def test_sentence_ids_map_to_full_sentences(self):
        points, warnings, outcome = self._validate({"points": [
            {"start_id": 2, "end_id": 3, "title": "t", "reason": "r", "score": 8,
             "quotes": [{"sentence_id": 2, "text": "第二句", "use": "开场"}]}]})
        self.assertEqual(outcome, PARSE_OK)
        self.assertEqual(warnings, [])
        self.assertEqual(points[0]["start"], 5.0)
        self.assertEqual(points[0]["end"], 18.0)

    def test_fractional_ids_rejected(self):
        points, warnings, outcome = self._validate({"points": [
            {"start_id": 1.9, "end_id": 2.2, "score": 8, "title": "t"}]})
        self.assertEqual(points, [])
        self.assertEqual(outcome, PARSE_ALL_INVALID)
        self.assertTrue(any("整数" in w for w in warnings))

    def test_ids_outside_block_rejected(self):
        points, warnings, outcome = self._validate(
            {"points": [{"start_id": 1, "end_id": 3, "score": 8}]}, ids=(1, 2))
        self.assertEqual(points, [])
        self.assertEqual(outcome, PARSE_ALL_INVALID)
        self.assertTrue(any("本块之外" in w for w in warnings))

    def test_interval_must_stay_inside_block(self):
        points, warnings, outcome = self._validate(
            {"points": [{"start": 5, "end": 90, "score": 8}]})
        self.assertEqual(points, [])
        self.assertTrue(any("超出本块" in w for w in warnings))

    def test_empty_points_is_success_empty(self):
        points, warnings, outcome = self._validate({"points": []})
        self.assertEqual((points, warnings, outcome), ([], [], PARSE_EMPTY))

    def test_missing_points_is_protocol_invalid(self):
        points, warnings, outcome = self._validate({"unexpected": "no points array"})
        self.assertEqual(outcome, PARSE_PROTOCOL_INVALID)
        self.assertTrue(warnings)

    def test_bad_items_skipped_with_warnings(self):
        payload = {"points": [
            "不是对象",
            {"start": 1, "end": 5, "score": "high"},
            {"start": 5, "end": 1, "score": 8},
            {"start": 1, "end": 5, "score": float("nan")},
            {"start": -5, "end": 500, "score": 9},
            {"start": 5, "end": 10, "score": 8, "title": "ok",
             "quotes": [{"sentence_id": 2, "text": "第二句", "use": "笑点"}]},
        ]}
        points, warnings, outcome = self._validate(payload)
        self.assertEqual(outcome, PARSE_OK)
        self.assertEqual(len(points), 1)
        self.assertGreaterEqual(len(warnings), 4)

    def test_fabricated_quote_dropped_and_flagged(self):
        points, warnings, outcome = self._validate({"points": [{
            "start_id": 1, "end_id": 1, "score": 8, "title": "t",
            "reason": '"FABRICATED QUOTE" [999]',
            "quotes": [{"sentence_id": 999, "text": "FABRICATED QUOTE", "use": "开场"}],
        }]})
        self.assertEqual(outcome, PARSE_OK)
        self.assertEqual(points[0]["quotes"], [])
        self.assertFalse(points[0]["evidence_ok"])
        self.assertNotIn("[999]", points[0]["reason"])
        self.assertTrue(any("quotes" in w for w in warnings))

    def test_verbatim_quote_kept(self):
        points, _w, _o = self._validate({"points": [{
            "start_id": 1, "end_id": 2, "score": 9, "title": "t",
            "quotes": [{"sentence_id": 1, "text": "第一句", "use": "开场"}],
        }]})
        self.assertEqual(len(points[0]["quotes"]), 1)
        self.assertTrue(points[0]["evidence_ok"])

    def test_quote_text_must_match_source(self):
        points, warnings, _o = self._validate({"points": [{
            "start_id": 1, "end_id": 2, "score": 9, "title": "t",
            "quotes": [{"sentence_id": 1, "text": "编造的原话", "use": "开场"}],
        }]})
        self.assertEqual(points[0]["quotes"], [])
        self.assertTrue(any("不匹配" in w for w in warnings))


class WordPackingTest(unittest.TestCase):
    def test_english_words_keep_spaces(self):
        from types import SimpleNamespace as NS
        from app.services.local_asr import _pack_words, _split_by_words
        words = [NS(word=" Hello", start=0.0, end=0.4),
                 NS(word=" world", start=0.4, end=0.9),
                 NS(word=" again.", start=0.9, end=1.5)]
        self.assertEqual(_pack_words(words)["text"], "Hello world again.")
        subs = _split_by_words(words, 30)
        self.assertEqual("".join(s["text"] for s in subs).replace(" ", ""),
                         "Helloworldagain.")

    def test_chinese_words_stay_joined(self):
        from types import SimpleNamespace as NS
        from app.services.local_asr import _pack_words
        words = [NS(word="你好", start=0.0, end=0.5),
                 NS(word="世界", start=0.5, end=1.0)]
        self.assertEqual(_pack_words(words)["text"], "你好世界")


class MergeTest(unittest.TestCase):
    def test_target_max_is_enforced(self):
        axles = merge_points([{"start": 0, "end": 300, "title": "长段",
                               "reason": "r", "score": 9}], cfg_ns())
        self.assertGreater(len(axles), 1)
        for a in axles:
            self.assertLessEqual(a["end"] - a["start"], 60.0 + 1e-6)

    def test_sentence_alignment_never_exceeds_target_max(self):
        sentences = [{"start": 65.0}, {"start": 125.0}]
        axles = merge_points([{"start": 0, "end": 125, "title": "t",
                               "reason": "r", "score": 8}],
                             cfg_ns(target_max_seconds=60, hard_max_seconds=120),
                             sentences)
        for a in axles:
            self.assertLessEqual(a["end"] - a["start"], 60.0 + 1e-6)

    def test_split_span_always_advances(self):
        pieces = _split_span(0.0, 10.0, target_max=0.0, target_min=0.0)
        self.assertGreater(len(pieces), 0)
        self.assertAlmostEqual(pieces[-1][1], 10.0)
        for start, end in pieces:
            self.assertGreater(end, start)

    def test_short_fragment_dropped(self):
        axles = merge_points([{"start": 0, "end": 3, "title": "短", "reason": "r",
                               "score": 9}], cfg_ns(min_axle_seconds=20))
        self.assertEqual(axles, [])

    def test_recheck_lengths_after_refine(self):
        axles = [{"start": 0, "end": 500, "title": "t", "reason": "r", "score": 9}]
        out = recheck_lengths(axles, cfg_ns(target_max_seconds=60, hard_max_seconds=60))
        self.assertGreater(len(out), 1)
        for a in out:
            self.assertLessEqual(a["end"] - a["start"], 60.0 + 1e-6)


class PlanChunksTest(unittest.TestCase):
    def test_tail_chunk_under_one_second_is_kept(self):
        chunks = plan_chunks(10.5, 10)
        self.assertEqual(len(chunks), 2)
        self.assertAlmostEqual(chunks[1]["src_start"], 10.0)
        self.assertAlmostEqual(chunks[1]["src_end"], 10.5)

    def test_no_empty_trailing_chunk(self):
        chunks = plan_chunks(30.0, 10)
        self.assertEqual(len(chunks), 3)

    def test_chunks_use_source_coordinates(self):
        chunks = plan_chunks(25.0, 10)
        offsets = [(c["src_start"], c["src_end"]) for c in chunks]
        self.assertEqual(offsets, [(0.0, 10.0), (10.0, 20.0), (20.0, 25.0)])


class CoverageTest(unittest.TestCase):
    def test_asr_reads_src_coordinates(self):
        chunks = plan_chunks(20, 10)
        stage = build_asr_coverage(chunks, {}, 20.0)
        self.assertEqual(stage.total, 2)
        self.assertEqual(stage.ok, 2)
        self.assertAlmostEqual(stage.ratio, 1.0)

    def test_asr_failed_block_excluded_from_coverage(self):
        chunks = plan_chunks(20, 10)
        stage = build_asr_coverage(chunks, {"chunk_0001.mp3": "boom"}, 20.0)
        self.assertEqual(stage.ok, 1)
        self.assertAlmostEqual(stage.ratio, 0.5)
        self.assertTrue(stage.failed)
        self.assertFalse(stage.complete)

    def test_llm_failed_window_not_counted(self):
        blocks = [{"key": "a", "start": 0, "end": 50},
                  {"key": "b", "start": 50, "end": 100}]
        results = {"a": {"status": "success_with_points"},
                   "b": {"status": "failed", "error": "x"}}
        stage = build_llm_coverage(blocks, results, 100.0)
        self.assertAlmostEqual(stage.ratio, 0.5)
        self.assertEqual([f["key"] for f in stage.failed], ["b"])

    def test_empty_result_counts_as_success(self):
        stage = build_llm_coverage([{"key": "a", "start": 0, "end": 10}],
                                   {"a": {"status": "success_empty"}}, 10.0)
        self.assertAlmostEqual(stage.ratio, 1.0)
        self.assertTrue(stage.complete)

    def test_degraded_makes_task_partial(self):
        stage = build_llm_coverage([{"key": "a", "start": 0, "end": 10}],
                                   {"a": {"status": "partial_invalid"}}, 10.0)
        self.assertEqual(stage.degraded, 1)
        self.assertFalse(stage.complete)
        task = combine({"llm": stage})
        self.assertEqual(task.status, "partial")

    def test_offset_blocks_still_count_as_full_coverage(self):
        # 块从 5.2 秒开始（片头有静音），全部成功时覆盖率必须是 100%
        stage = build_llm_coverage(
            [{"key": "a", "start": 5.2, "end": 9.2}],
            {"a": {"status": "success_with_points"}}, 4.0)
        self.assertAlmostEqual(stage.ratio, 1.0)
        self.assertTrue(stage.complete)

    def test_task_coverage_roundtrip(self):
        asr = build_asr_coverage(plan_chunks(20, 10), {}, 20.0)
        llm = build_llm_coverage([{"key": "a", "start": 0, "end": 20}],
                                 {"a": {"status": "success_with_points"}}, 20.0)
        task = combine({"asr": asr, "llm": llm})
        self.assertEqual(task.status, "complete")
        payload = task.to_dict()
        self.assertEqual(payload["version"], 2)
        restored = TaskCoverage.from_dict(payload)
        self.assertEqual(restored.status, "complete")
        self.assertAlmostEqual(restored.ratio, 1.0)

    def test_legacy_dict_is_unknown_not_complete(self):
        legacy = {"asr": {"total": 1, "ok": 1, "ratio": 1.0, "failed": []},
                  "ratio": 1.0, "partial": False}
        task = TaskCoverage.from_dict(legacy)
        self.assertEqual(task.status, "unknown")
        self.assertFalse(task.known)


class DanmakuTest(unittest.TestCase):
    def test_peaks_stay_inside_axle(self):
        dms = [{"t": t} for t in (0, 1, 2, 3, 25, 30, 100)]
        peaks = peaks_in_range(dms, 0.0, 24.0)
        self.assertTrue(peaks)
        for p in peaks:
            self.assertGreaterEqual(p["t"], 0.0)
            self.assertLessEqual(p["t"], 24.0)

    def test_find_peaks_clamps_legacy_minutes(self):
        density = [5, 0, 0, 9]
        peaks = find_peaks(density, 0.0, 24.0, bin_seconds=60)
        self.assertTrue(all(0.0 <= p["t"] <= 24.0 for p in peaks))

    def test_parser_drops_bad_timestamps(self):
        import tempfile, os, pathlib
        xml = ('<i><d p="1.5,1,25,0">ok</d>'
               '<d p="bad,1,25,0">bad</d>'
               '<d p="-5,1,25,0">neg</d></i>')
        fd, path = tempfile.mkstemp(suffix=".xml")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(xml)
            dms = parse_danmaku(pathlib.Path(path))
            self.assertEqual(len(dms), 1)
            self.assertEqual(dms[0]["t"], 1.5)
        finally:
            os.unlink(path)


if __name__ == "__main__":
    unittest.main()
