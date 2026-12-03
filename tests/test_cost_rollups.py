"""Phase 1: roll-up invariants, oracle cross-checks and legacy compatibility."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from tests import fixtures, helpers, oracle

import parse_opencode_session as parser

DATA = helpers.REPO_ROOT / "tests" / "data" / "prices_test.json"


def run_export(export: dict, pricing: Path | None = DATA, policy=None):
    tmp = helpers.make_temp_dir()
    src = tmp / "export.json"
    helpers.write_json(src, export)
    out = tmp / "out"
    kwargs = {}
    if pricing is not None:
        kwargs["pricing_path"] = str(pricing)
    if policy is not None:
        kwargs["reasoning_policy"] = policy
    parser.run(str(src), str(out), quiet=True, **kwargs)
    return helpers.load_json(out / "stats.json"), helpers.load_events(out / "events.jsonl"), out


def parse_full(export: dict):
    tmp = helpers.make_temp_dir()
    src = tmp / "export.json"
    helpers.write_json(src, export)
    info, messages, fmt = parser.load_export(str(src))
    parsed = parser.parse_session(info, messages, fmt, str(src))
    return info, fmt, parsed


def assert_invariants(testcase: unittest.TestCase, stats: dict):
    cost = stats["cost"]
    total = cost["estimated_total"]
    if total is None:
        return
    testcase.assertAlmostEqual(
        sum(v["est_cost"] for v in cost["by_model"].values()), total,
        places=9)
    testcase.assertAlmostEqual(
        sum(v["est_cost"] for v in cost["by_agent"].values()), total,
        places=9)
    testcase.assertAlmostEqual(
        sum(cost["by_category"].values()), total, places=9)
    testcase.assertAlmostEqual(
        sum(cost["by_phase"].values()), total, places=9)
    testcase.assertAlmostEqual(
        sum(p.get("est_cost_assigned", 0.0) for p in stats["phases"]) +
        cost["by_phase"].get("unassigned", 0.0), total, places=9)


class SyntheticInvariantTest(unittest.TestCase):
    def test_mixed_session_invariants(self):
        export = fixtures.build_export([
            fixtures.user_msg("u1"),
            fixtures.assistant_msg(
                "m1", "alpha", fixtures.tokens(
                    input=1000, output=100, reasoning=50, cache_read=2000),
                parts=(fixtures.tool_part("read", {"path": "/a"}, 40),),
                provider="test"),
            fixtures.assistant_msg(
                "m2", "beta", fixtures.tokens(
                    input=500, output=60, cache_write=10),
                provider="test"),
            fixtures.assistant_msg(
                "m3", "mystery", fixtures.tokens(input=100), provider="other"),
            fixtures.idle_msg(),
        ])
        stats, _, _ = run_export(export)
        self.assertGreater(stats["cost"]["estimated_total"], 0)
        self.assertIn("mystery", stats["cost"]["pricing"]["unpriced_models"])
        assert_invariants(self, stats)
        # No attributed values may be negative.
        self.assertTrue(all(v["est_cost"] >= 0
                            for v in stats["cost"]["by_model"].values()))

    def test_overlap_fixture_assigns_once(self):
        export = fixtures.build_export([
            fixtures.user_msg("u1"),
            fixtures.assistant_msg(
                "m1", "alpha", fixtures.tokens(input=1000),
                parts=(fixtures.tool_part("read", {"path": "/a"}, 10),
                       fixtures.tool_part("read", {"path": "/b"}, 10)),
                provider="test"),
        ])
        info, fmt, parsed = parse_full(export)
        events = parsed["events"]
        mrecs = parsed["message_records"]
        ctx = parser.apply_pricing(mrecs, events, parser.load_pricing(str(DATA)))
        phases = [
            {"name": "p1", "start_event": 0, "end_event_exclusive": 2},
            {"name": "p2", "start_event": 2, "end_event_exclusive": 4},
        ]
        pstats = parser.phase_stats(events, mrecs, phases)
        stats = parser.build_stats(info, fmt, parsed, [], [], [], [], [], [],
                                   [], None, phases, pstats, pricing_ctx=ctx)
        by_name = {p["name"]: p for p in stats["phases"]}
        # Legacy fields still overlap: the same message is counted in both phases.
        self.assertEqual(by_name["p1"]["tokens"]["input"], 1000)
        self.assertEqual(by_name["p2"]["tokens"]["input"], 1000)
        # Estimated cost is assigned to exactly one phase (the first event's).
        self.assertAlmostEqual(by_name["p1"]["est_cost_assigned"],
                               0.003, places=9)
        self.assertEqual(by_name["p2"]["est_cost_assigned"], 0.0)
        self.assertAlmostEqual(by_name["p1"]["est_cost_assigned"] +
                               by_name["p2"]["est_cost_assigned"],
                               stats["cost"]["estimated_total"], places=9)

    def test_empty_session(self):
        stats, events, _ = run_export(fixtures.build_export([]))
        self.assertEqual(events, [])
        self.assertEqual(stats["cost"]["estimated_total"], 0.0)
        assert_invariants(self, stats)


class SampleRollupTest(unittest.TestCase):
    def setUp(self):
        self.a = helpers.require_sample("OPENCODE_SAMPLE_A")
        self.b = helpers.require_sample("OPENCODE_SAMPLE_B")

    def _price_file_for(self, sample: Path) -> Path:
        data = oracle.load(sample)
        models = oracle.model_ids(data)
        tmp = helpers.make_temp_dir()
        path = tmp / "prices.json"
        helpers.write_json(path, {
            "schema": 1, "unit": parser.PRICE_UNIT,
            "reasoning_policy": "as_output",
            "models": {mid: {"input": 3, "output": 15,
                             "cache_read": 0.3, "cache_write": 3.75}
                       for mid in models},
            "aliases": {},
        })
        return path

    def test_estimated_total_matches_oracle(self):
        for sample in (self.a, self.b):
            price_path = self._price_file_for(sample)
            stats, _, _ = run_export(helpers.load_json(sample), price_path)
            oracle_data = oracle.load(sample)
            tokens = oracle.assistant_tokens(oracle_data)
            expected = (tokens["input"] * 3 + tokens["output"] * 15 +
                        tokens["reasoning"] * 15 + tokens["cache_read"] * 0.3 +
                        tokens["cache_write"] * 3.75) / 1e6
            self.assertAlmostEqual(stats["cost"]["estimated_total"], expected,
                                   places=6)
            self.assertGreater(stats["cost"]["estimated_total"], 0)
            assert_invariants(self, stats)

    def test_invariants_without_pricing(self):
        for sample in (self.a, self.b):
            stats, _, _ = run_export(helpers.load_json(sample), pricing=None)
            assert_invariants(self, stats)

    def test_legacy_cost_and_tokens_unchanged(self):
        expectations = helpers.load_json(
            helpers.REPO_ROOT / "tests" / "sample_expectations.json")
        for key, sample in (("sample_a", self.a), ("sample_b", self.b)):
            stats, _, _ = run_export(helpers.load_json(sample), pricing=None)
            exp = expectations[key]
            self.assertAlmostEqual(stats["cost"]["total"],
                                   exp["recorded_cost_total"], places=9)
            self.assertAlmostEqual(stats["cost"]["recorded_total"],
                                   exp["recorded_cost_total"], places=9)
            self.assertEqual(stats["tokens"]["computed_from_messages"],
                             exp["tokens"])
            self.assertEqual(stats["counts"]["messages"],
                             exp["message_count"])
            self.assertEqual(stats["counts"]["events"], exp["event_count"])


if __name__ == "__main__":
    unittest.main()
