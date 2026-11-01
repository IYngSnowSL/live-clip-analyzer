"""打轴核心逻辑：模型输出校验 / 长度约束 / 时间坐标 / 弹幕峰值。"""
from __future__ import annotations

import unittest

from app.services.axle import merge_points, recheck_lengths, _split_span
from app.services.coverage import build_asr_coverage, combine, is_partial, merge_intervals
from app.services.danmaku import find_peaks, parse_danmaku, peaks_in_range
from app.services.ffmpeg_utils import plan_chunks
from app.services.llm_schema import (
    build_window_block, estimate_tokens, index_segments, validate_points,
)


def cfg_ns(**kw):
    from types import SimpleNamespace
    base = dict(target_min_seconds=30, target_max_seconds=60, hard_max_seconds=120,
                merge_gap_seconds=30, min_axle_seconds=5, max_axles=100)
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

    def test_token_budget_splits_on_sentence_boundary(self):
        long_segments = [{"start": i * 5.0, "end": i * 5.0 + 5, "text": "字" * 200}
                         for i in range(10)]
        indexed = index_segments(long_segments)
        blocks = build_window_block(indexed, 0.0, 60.0, token_budget=500)
        self.assertGreater(len(blocks), 1)
        # 每块都必须以完整句子为单位，不截断
        total_ids = [i for b in blocks for i in b["ids"]]
        self.assertEqual(total_ids, [s["id"] for s in indexed])
        for block in blocks[:-1]:
            self.assertLessEqual(estimate_tokens(block["text"]), 700)


class ValidatePointsTest(unittest.TestCase):
    def setUp(self):
        self.indexed = index_segments(SEGMENTS)
        self.id_index = {s["id"]: s for s in self.indexed}

    def _validate(self, payload, ws=-60.0, we=120.0):
        return validate_points(payload, window_start=ws, window_end=we,
                               media_start=0.0, media_end=100.0,
                               id_index=self.id_index)

    def test_sentence_ids_map_to_full_sentences(self):
        points, warnings = self._validate({"points": [
            {"start_id": 2, "end_id": 3, "title": "t", "reason": "r", "score": 8}]})
        self.assertEqual(warnings, [])
        self.assertEqual(len(points), 1)
        self.assertEqual(points[0]["start"], 5.0)
        self.assertEqual(points[0]["end"], 18.0)

    def test_bad_items_are_skipped_not_fatal(self):
        payload = {"points": [
            "不是对象",
            {"start": 1, "end": 5, "score": "high"},
            {"start": 5, "end": 1, "score": 8},
            {"start": 1, "end": 5, "score": float("nan")},
            {"start_id": 99, "end_id": 100, "score": 9},
            {"start": -5, "end": 500, "score": 9},
            {"start": 5, "end": 10, "score": 8, "title": "ok", "reason": "r"},
        ]}
        points, warnings = self._validate(payload)
        self.assertEqual(len(points), 1)
        self.assertEqual(points[0]["start"], 5.0)
        self.assertGreaterEqual(len(warnings), 5)

    def test_low_score_filtered_without_warning(self):
        points, warnings = self._validate({"points": [
            {"start": 1, "end": 5, "score": 3}]})
        self.assertEqual(points, [])
        self.assertEqual(warnings, [])

    def test_non_dict_payload(self):
        points, warnings = self._validate(["nope"])
        self.assertEqual(points, [])
        self.assertTrue(warnings)


class MergeTest(unittest.TestCase):
    def test_target_max_is_enforced(self):
        # 300 秒的内容点在 target_max=60 时必须被拆开（R08）
        axles = merge_points([{"start": 0, "end": 300, "title": "长段",
                               "reason": "r", "score": 9}], cfg_ns())
        self.assertGreater(len(axles), 1)
        for a in axles:
            self.assertLessEqual(a["end"] - a["start"], 60.0 + 1e-6)

    def test_hard_max_is_independent(self):
        cfg = cfg_ns(target_max_seconds=900, hard_max_seconds=120)
        axles = merge_points([{"start": 0, "end": 400, "title": "t", "reason": "r",
                               "score": 9}], cfg)
        for a in axles:
            self.assertLessEqual(a["end"] - a["start"], 900.0)
        # target_max 超过 hard_max 时，配置层会拒绝；这里兜底按 hard_max 切
        self.assertGreater(len(axles), 1)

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
        axles = [{"start": 0, "end": 500, "title": "t", "reason": "r", "score": 9,
                  "axle_index": 0}]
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
    def test_merge_intervals(self):
        self.assertEqual(merge_intervals([(0, 10), (5, 15), (20, 25)]),
                         [(0, 15), (20, 25)])

    def test_asr_coverage_flags_partial(self):
        chunks = [{"index": 0, "name": "chunk_0000.mp3", "start": 0, "end": 100},
                  {"index": 1, "name": "chunk_0001.mp3", "start": 100, "end": 200}]
        cov = build_asr_coverage(chunks, {"chunk_0001.mp3": "boom"}, 200.0)
        self.assertEqual(cov["ok"], 1)
        self.assertAlmostEqual(cov["ratio"], 0.5)
        self.assertTrue(is_partial({"asr": cov}))

    def test_combine_takes_worst_stage(self):
        combined = combine({
            "asr": {"total": 1, "ok": 1, "failed": [], "ratio": 1.0,
                    "covered_seconds": 10, "total_seconds": 10},
            "llm": {"total": 2, "ok": 1, "failed": [{"start": 0, "end": 5}],
                    "ratio": 0.5, "covered_seconds": 5, "total_seconds": 10},
        })
        self.assertAlmostEqual(combined["ratio"], 0.5)
        self.assertTrue(combined["partial"])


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
