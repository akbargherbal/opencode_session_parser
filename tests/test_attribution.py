"""Phase 2: cost attribution, waste and reasoning-heavy detection."""

from __future__ import annotations

import time
import unittest
from pathlib import Path

from tests import fixtures, helpers

import parse_opencode_session as parser

DATA = helpers.REPO_ROOT / "tests" / "data" / "prices_test.json"


def run_export(export: dict, pricing: Path | None = DATA):
    tmp = helpers.make_temp_dir()
    src = tmp / "export.json"
    helpers.write_json(src, export)
    out = tmp / "out"
    kwargs = {}
    if pricing is not None:
        kwargs["pricing_path"] = str(pricing)
    parser.run(str(src), str(out), quiet=True, **kwargs)
    return (helpers.load_json(out / "stats.json"),
            helpers.load_events(out / "events.jsonl"), out)


def tool_events(events):
    return [e for e in events if e.get("event_type") == "tool"]


class HandComputedAttributionTest(unittest.TestCase):
    def test_single_message_two_tools(self):
        parts = (fixtures.tool_part("alpha_tool", "a" * 100, 10),
                 fixtures.tool_part("beta_tool", "b" * 300, 10))
        export = fixtures.build_export([
            fixtures.user_msg("u"),
            fixtures.assistant_msg(
                "m1", "alpha", fixtures.tokens(output=1000), parts=parts,
                provider="test"),
        ])
        stats, events, _ = run_export(export)
        by_name = stats["cost_by_tool"]
        self.assertAlmostEqual(by_name["alpha_tool"]["gen_cost"], 0.00375,
                               places=9)
        self.assertAlmostEqual(by_name["beta_tool"]["gen_cost"], 0.01125,
                               places=9)
        self.assertAlmostEqual(by_name[parser.BASE_CONTEXT_BUCKET]["total"],
                               0.0, places=9)
        evs = {e["tool_name"]: e for e in tool_events(events)}
        self.assertAlmostEqual(evs["alpha_tool"]["est_cost_attributed"],
                               0.00375, places=9)
        self.assertAlmostEqual(evs["beta_tool"]["est_cost_attributed"],
                               0.01125, places=9)

    def test_context_carry_accumulates(self):
        export = fixtures.build_export([
            fixtures.user_msg("u"),
            fixtures.assistant_msg(
                "m1", "alpha", fixtures.tokens(),
                parts=(fixtures.tool_part("read", {"path": "/a"}, 4000),),
                provider="test"),
            fixtures.assistant_msg(
                "m2", "alpha", fixtures.tokens(input=5000), provider="test"),
            fixtures.assistant_msg(
                "m3", "alpha", fixtures.tokens(input=5000), provider="test"),
        ])
        stats, events, _ = run_export(export)
        read_event = [e for e in tool_events(events)
                      if e["tool_name"] == "read"][0]
        # msg2 and msg3 each charge 0.015 * 1000/5000 = 0.003.
        self.assertAlmostEqual(read_event["est_cost_attributed"], 0.006,
                               places=9)
        base = stats["cost_by_tool"][parser.BASE_CONTEXT_BUCKET]["total"]
        self.assertAlmostEqual(base, 0.024, places=9)
        self.assertAlmostEqual(
            sum(v["total"] for v in stats["cost_by_tool"].values()),
            stats["cost"]["estimated_total"], places=9)

    def test_context_cap(self):
        export = fixtures.build_export([
            fixtures.assistant_msg(
                "m1", "alpha", fixtures.tokens(),
                parts=(fixtures.tool_part("read", {"path": "/a"}, 40000),),
                provider="test"),
            fixtures.assistant_msg(
                "m2", "alpha", fixtures.tokens(input=2000), provider="test"),
        ])
        stats, events, _ = run_export(export)
        read_event = [e for e in tool_events(events)
                      if e["tool_name"] == "read"][0]
        self.assertAlmostEqual(read_event["est_cost_attributed"], 0.006,
                               places=9)
        self.assertAlmostEqual(
            stats["cost_by_tool"][parser.BASE_CONTEXT_BUCKET]["total"], 0.0,
            places=9)

    def test_no_tool_message_goes_to_gen_only(self):
        export = fixtures.build_export([
            fixtures.assistant_msg(
                "m1", "alpha", fixtures.tokens(output=1000), provider="test"),
        ])
        stats, _, _ = run_export(export)
        self.assertAlmostEqual(
            stats["cost_by_tool"][parser.GEN_ONLY_BUCKET]["total"], 0.015,
            places=9)

    def test_unpriced_message_in_middle_is_skipped(self):
        export = fixtures.build_export([
            fixtures.assistant_msg(
                "m1", "alpha", fixtures.tokens(output=1000), provider="test"),
            fixtures.assistant_msg(
                "m2", "mystery", fixtures.tokens(output=1000),
                provider="other"),
            fixtures.assistant_msg(
                "m3", "alpha", fixtures.tokens(output=1000), provider="test"),
        ])
        stats, _, _ = run_export(export)
        self.assertAlmostEqual(stats["cost"]["estimated_total"], 0.03,
                               places=9)
        self.assertEqual(stats["waste"]["skipped_unpriced_messages"], 1)
        self.assertAlmostEqual(
            sum(v["total"] for v in stats["cost_by_tool"].values()), 0.03,
            places=9)


class WasteTest(unittest.TestCase):
    def test_loop_repeats_only_after_first(self):
        parts = tuple(fixtures.tool_part("bash", {"command": "echo hi"}, 10)
                      for _ in range(4))
        export = fixtures.build_export([
            fixtures.assistant_msg(
                "m1", "alpha", fixtures.tokens(output=4000), parts=parts,
                provider="test"),
        ])
        stats, events, _ = run_export(export)
        waste = stats["waste"]
        self.assertEqual(waste["loops"]["event_count"], 3)
        self.assertAlmostEqual(waste["attributed_cost"], 0.045, places=9)
        self.assertEqual(waste["event_count"], 3)

    def test_retry_after_error(self):
        parts = (
            fixtures.tool_part("bash", {"command": "aaaa"}, 10,
                               status="error", error="boom"),
            fixtures.tool_part("bash", {"command": "bbbb"}, 10),
        )
        export = fixtures.build_export([
            fixtures.assistant_msg(
                "m1", "alpha", fixtures.tokens(output=2000), parts=parts,
                provider="test"),
        ])
        stats, events, _ = run_export(export)
        waste = stats["waste"]
        self.assertEqual(waste["retries"]["event_count"], 1)
        self.assertEqual(waste["event_count"], 1)
        self.assertAlmostEqual(waste["attributed_cost"], 0.015, places=9)

    def test_loop_and_retry_overlap_counted_once(self):
        parts = (
            fixtures.tool_part("bash", {"command": "same"}, 10,
                               status="error", error="boom"),
            fixtures.tool_part("bash", {"command": "same"}, 10,
                               status="error", error="boom"),
            fixtures.tool_part("bash", {"command": "same"}, 10),
        )
        export = fixtures.build_export([
            fixtures.assistant_msg(
                "m1", "alpha", fixtures.tokens(output=3000), parts=parts,
                provider="test"),
        ])
        stats, _, _ = run_export(export)
        waste = stats["waste"]
        self.assertEqual(waste["loops"]["event_count"], 2)
        self.assertEqual(waste["retries"]["event_count"], 2)
        self.assertEqual(waste["both"]["event_count"], 2)
        self.assertEqual(waste["event_count"], 2)
        self.assertAlmostEqual(waste["attributed_cost"], 0.03, places=9)

    def test_reasoning_heavy_threshold(self):
        export = fixtures.build_export([
            fixtures.assistant_msg(
                "m1", "alpha", fixtures.tokens(output=500, reasoning=3000),
                parts=(fixtures.text_part("ok"),), provider="test"),
            fixtures.assistant_msg(
                "m2", "alpha", fixtures.tokens(output=500, reasoning=1500),
                parts=(fixtures.text_part("ok"),), provider="test"),
        ])
        stats, _, _ = run_export(export)
        heavy = stats["reasoning_heavy_messages"]
        self.assertEqual([m["message_index"] for m in heavy], [0])

    def test_degenerate_sessions(self):
        for export in (
            fixtures.build_export([]),
            fixtures.build_export([
                fixtures.assistant_msg("m1", "alpha", fixtures.tokens(),
                                       provider="test")]),
            fixtures.build_export([
                fixtures.assistant_msg(
                    "m1", "alpha", fixtures.tokens(),
                    parts=(fixtures.tool_part("read", {"path": "/a"}, 4000),),
                    provider="test"),
                fixtures.assistant_msg(
                    "m2", "alpha", fixtures.tokens(output=1000),
                    provider="test")]),
        ):
            stats, events, _ = run_export(export)
            self.assertGreaterEqual(stats["waste"]["attributed_cost"], 0.0)
            for value in stats["cost_by_tool"].values():
                self.assertFalse(value["total"] != value["total"])  # NaN guard


class InvariantTest(unittest.TestCase):
    def test_invariants_on_synthetic(self):
        export = fixtures.build_export([
            fixtures.user_msg("u"),
            fixtures.assistant_msg(
                "m1", "alpha", fixtures.tokens(
                    input=1000, output=500, reasoning=100, cache_read=2000),
                parts=(fixtures.tool_part("read", {"path": "/a"}, 100),
                       fixtures.tool_part("bash", {"command": "ls"}, 50)),
                provider="test"),
            fixtures.assistant_msg(
                "m2", "beta", fixtures.tokens(
                    input=500, output=300, cache_write=100),
                parts=(fixtures.tool_part("write", {"path": "/b"}, 200),),
                provider="test"),
        ])
        stats, events, _ = run_export(export)
        total = stats["cost"]["estimated_total"]
        self.assertAlmostEqual(
            sum(v["total"] for v in stats["cost_by_tool"].values()), total,
            places=9)
        real = sum(v["total"] for k, v in stats["cost_by_tool"].items()
                   if k not in (parser.GEN_ONLY_BUCKET,
                                parser.BASE_CONTEXT_BUCKET))
        self.assertAlmostEqual(
            real, sum(e.get("est_cost_attributed", 0.0)
                      for e in tool_events(events)), places=9)
        waste = stats["waste"]
        self.assertLessEqual(waste["attributed_cost"], total + 1e-12)
        self.assertGreaterEqual(waste["share_of_session"], 0.0)
        self.assertLessEqual(waste["share_of_session"], 1.0)
        valid = {e["index"] for e in events}
        for idx in waste["event_indices"]:
            self.assertIn(idx, valid)
        for d in stats["cost_drivers"]:
            self.assertIn(d["event_index"], valid)
            self.assertFalse(d["total"] != d["total"])

    def test_invariants_on_samples(self):
        for name in ("OPENCODE_SAMPLE_A", "OPENCODE_SAMPLE_B"):
            sample = helpers.require_sample(name)
            tmp = helpers.make_temp_dir()
            price = tmp / "prices.json"
            import json
            data = helpers.load_json(sample)
            models = sorted({str(m["model"]["id"]) for m in data["messages"]
                             if isinstance(m.get("model"), dict)
                             and m["model"].get("id")})
            helpers.write_json(price, {
                "schema": 1, "unit": parser.PRICE_UNIT,
                "models": {mid: {"input": 3, "output": 15,
                                 "cache_read": 0.3, "cache_write": 3.75}
                           for mid in models}})
            stats, events, _ = run_export(data, price)
            total = stats["cost"]["estimated_total"]
            self.assertAlmostEqual(
                sum(v["total"] for v in stats["cost_by_tool"].values()),
                total, places=6)
            self.assertLessEqual(stats["waste"]["attributed_cost"],
                                 total + 1e-9)


class PerformanceTest(unittest.TestCase):
    def test_synthetic_large_session_is_linear_enough(self):
        messages = [fixtures.user_msg("u")]
        for i in range(5000):
            parts = tuple(fixtures.tool_part(
                "read", {"path": f"/tmp/f{i}-{j}"}, 80) for j in range(4))
            messages.append(fixtures.assistant_msg(
                f"m{i}", "alpha",
                fixtures.tokens(input=100, output=20, cache_read=200),
                parts=parts, provider="test"))
        export = fixtures.build_export(messages)
        started = time.perf_counter()
        stats, events, _ = run_export(export)
        elapsed = time.perf_counter() - started
        self.assertEqual(len(tool_events(events)), 20000)
        self.assertLess(elapsed, 20.0, f"large synthetic run took {elapsed:.1f}s")
        self.assertGreater(stats["cost"]["estimated_total"], 0)

    def test_not_much_slower_than_baseline(self):
        try:
            baseline = helpers.baseline_script()
        except unittest.SkipTest as exc:
            self.skipTest(str(exc))
        sample = helpers.require_sample("OPENCODE_SAMPLE_B")
        tmp = helpers.make_temp_dir()
        base_out = tmp / "base"
        new_out = tmp / "new"
        started = time.perf_counter()
        proc = helpers.run_baseline(baseline, [str(sample), "-o", str(base_out),
                                               "--quiet"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        baseline_time = time.perf_counter() - started
        started = time.perf_counter()
        proc = helpers.run_cli([str(sample), "-o", str(new_out), "--quiet"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        new_time = time.perf_counter() - started
        self.assertLessEqual(new_time, baseline_time * 2 + 0.5,
                             f"new {new_time:.2f}s vs baseline {baseline_time:.2f}s")


if __name__ == "__main__":
    unittest.main()
