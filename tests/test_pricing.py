"""Phase 1: pricing file handling and cost estimation."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from tests import fixtures, helpers

import parse_opencode_session as parser

DATA = helpers.REPO_ROOT / "tests" / "data" / "prices_test.json"


def run_export(export: dict, pricing: Path | None = None,
               policy: str | None = None):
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
    return helpers.load_json(out / "stats.json"), helpers.load_events(out / "events.jsonl")


def parse_export(export: dict):
    tmp = helpers.make_temp_dir()
    src = tmp / "export.json"
    helpers.write_json(src, export)
    info, messages, fmt = parser.load_export(str(src))
    return parser.parse_session(info, messages, fmt, str(src))


def pricing_from_obj(obj: dict) -> dict:
    tmp = helpers.make_temp_dir()
    path = tmp / "prices.json"
    helpers.write_json(path, obj)
    return parser.load_pricing(str(path))


class WorkedExampleTest(unittest.TestCase):
    tokens = {"input": 1000, "output": 500, "reasoning": 200,
              "cache_read": 2000, "cache_write": 100}
    price = {"input": 3.0, "output": 15.0,
             "cache_read": 0.3, "cache_write": 3.75}

    def test_as_output(self):
        self.assertAlmostEqual(
            parser.estimate_cost(self.tokens, self.price, "as_output"),
            0.014475, places=9)

    def test_included_in_output(self):
        self.assertAlmostEqual(
            parser.estimate_cost(self.tokens, self.price, "included_in_output"),
            0.011475, places=9)

    def test_zero_tokens(self):
        zero = {k: 0 for k in parser._COST_FIELDS}
        self.assertEqual(parser.estimate_cost(zero, self.price), 0.0)

    def test_missing_cache_prices_fall_back_to_input(self):
        price = {"input": 3.0, "output": 15.0,
                 "cache_read": None, "cache_write": None}
        tokens = {"input": 0, "output": 0, "reasoning": 0,
                  "cache_read": 1000, "cache_write": 100}
        parts = parser.estimate_cost_parts(tokens, price)
        self.assertAlmostEqual(parts["cache_read"], 0.003, places=12)
        self.assertAlmostEqual(parts["cache_write"], 0.0003, places=12)


class ResolvePriceTest(unittest.TestCase):
    def setUp(self):
        self.pricing = parser.load_pricing(str(DATA))

    def test_provider_qualified(self):
        price, via = parser.resolve_price(
            self.pricing, {"id": "alpha", "providerID": "test"})
        self.assertEqual(price["input"], 3.0)
        self.assertEqual(via, "provider/id")

    def test_exact_id(self):
        price, via = parser.resolve_price(self.pricing, {"id": "test/alpha"})
        self.assertIsNotNone(price)
        self.assertEqual(via, "id")

    def test_alias(self):
        price, via = parser.resolve_price(
            self.pricing, {"id": "alpha-latest", "providerID": "test"})
        self.assertIsNotNone(price)
        self.assertEqual(via, "alias:alpha-latest")

    def test_date_suffix_stripped(self):
        price, via = parser.resolve_price(
            self.pricing, {"id": "alpha-2025-01-01", "providerID": "test"})
        self.assertIsNotNone(price)
        self.assertIn("stripped", via)

    def test_unknown_is_unpriced(self):
        price, via = parser.resolve_price(
            self.pricing, {"id": "nope", "providerID": "test"})
        self.assertIsNone(price)
        self.assertEqual(via, "unpriced")

    def test_null_input_output_is_unusable(self):
        pricing = pricing_from_obj({
            "schema": 1, "unit": parser.PRICE_UNIT, "models": {
                "test/empty": {"input": None, "output": 5,
                               "cache_read": None, "cache_write": None}},
        })
        price, _ = parser.resolve_price(pricing, {"id": "empty",
                                                  "providerID": "test"})
        self.assertFalse(parser.price_is_usable(price))


class PricingFileTest(unittest.TestCase):
    def _write(self, content: str) -> Path:
        tmp = helpers.make_temp_dir()
        path = tmp / "prices.json"
        path.write_text(content, encoding="utf-8")
        return path

    def test_bad_json(self):
        with self.assertRaises(ValueError) as ctx:
            parser.load_pricing(str(self._write("{not json")))
        self.assertIn("valid JSON", str(ctx.exception))

    def test_wrong_schema(self):
        with self.assertRaises(ValueError) as ctx:
            parser.load_pricing(str(self._write(
                json.dumps({"schema": 2, "unit": parser.PRICE_UNIT,
                            "models": {}}))))
        self.assertIn("schema", str(ctx.exception))

    def test_non_numeric_price(self):
        with self.assertRaises(ValueError) as ctx:
            parser.load_pricing(str(self._write(json.dumps({
                "schema": 1, "unit": parser.PRICE_UNIT,
                "models": {"x": {"input": "three", "output": 4}}})))) 
        self.assertIn("must be a number", str(ctx.exception))

    def test_placeholder_warns_but_loads(self):
        pricing = parser.load_pricing(
            str(helpers.REPO_ROOT / "prices.example.json"))
        self.assertTrue(pricing["placeholder"])


class EstimationBehaviourTest(unittest.TestCase):
    def test_unpriced_model_is_excluded_not_zero(self):
        export = fixtures.build_export([
            fixtures.assistant_msg(
                "m1", "alpha", fixtures.tokens(input=1000), provider="test"),
            fixtures.assistant_msg(
                "m2", "mystery", fixtures.tokens(input=1000),
                provider="other"),
        ])
        stats, _ = run_export(export, DATA)
        cost = stats["cost"]
        self.assertAlmostEqual(cost["estimated_total"], 0.003, places=9)
        self.assertIn("mystery", cost["pricing"]["unpriced_models"])
        self.assertEqual(cost["priced_messages"], 1)
        self.assertEqual(cost["skipped_messages"], 1)
        self.assertNotIn("mystery", cost["by_model"])

    def test_placeholder_file_runs(self):
        export = fixtures.build_export([
            fixtures.assistant_msg(
                "m1", "opencode/deepseek-v4.1-flash-free",
                fixtures.tokens(input=1000), provider="opencode"),
        ])
        stats, _ = run_export(
            export, helpers.REPO_ROOT / "prices.example.json")
        self.assertTrue(stats["cost"]["pricing"]["placeholder"])
        self.assertEqual(stats["cost"]["estimated_total"], 0.0)

    def test_no_pricing_supplied(self):
        export = fixtures.build_export([
            fixtures.assistant_msg(
                "m1", "alpha", fixtures.tokens(input=1000), provider="test"),
        ])
        stats, _ = run_export(export)
        self.assertIsNone(stats["cost"]["estimated_total"])
        self.assertFalse(stats["cost"]["pricing"]["supplied"])
        tmp = helpers.make_temp_dir()
        src = tmp / "export.json"
        helpers.write_json(src, export)
        out = tmp / "out"
        parser.run(str(src), str(out), quiet=True)
        report = (out / "report.md").read_text(encoding="utf-8")
        self.assertIn("No pricing supplied", report)

    def test_missing_tokens_and_model_do_not_crash(self):
        export = fixtures.build_export([
            {"id": "notokens", "type": "assistant",
             "model": {"id": "alpha", "providerID": "test"},
             "content": [{"type": "text", "text": "hi"}]},
            {"id": "nomodel", "type": "assistant",
             "tokens": fixtures.tokens(input=1000),
             "content": [{"type": "text", "text": "hi"}]},
        ])
        stats, _ = run_export(export, DATA)
        self.assertEqual(stats["cost"]["estimated_total"], 0.0)
        self.assertIn("unknown", stats["cost"]["pricing"]["unpriced_models"])

    def test_mixed_model_total(self):
        export = fixtures.build_export([
            fixtures.assistant_msg(
                "m1", "alpha", fixtures.tokens(input=1000, output=100),
                provider="test"),
            fixtures.assistant_msg(
                "m2", "beta", fixtures.tokens(input=1000, output=100),
                provider="test"),
        ])
        stats, _ = run_export(export, DATA)
        expected = (1000 * 3 + 100 * 15) / 1e6 + (1000 * 1 + 100 * 4) / 1e6
        self.assertAlmostEqual(stats["cost"]["estimated_total"], expected,
                               places=9)
        self.assertEqual(set(stats["cost"]["by_model"]),
                         {"alpha", "beta"})

    def test_policy_override(self):
        export = fixtures.build_export([
            fixtures.assistant_msg(
                "m1", "alpha", fixtures.tokens(output=1000, reasoning=1000),
                provider="test"),
        ])
        as_output, _ = run_export(export, DATA)
        included, _ = run_export(export, DATA, policy="included_in_output")
        self.assertAlmostEqual(as_output["cost"]["estimated_total"],
                               0.03, places=9)
        self.assertAlmostEqual(included["cost"]["estimated_total"],
                               0.015, places=9)

    def test_double_count_guard(self):
        parts = (fixtures.tool_part("read", {"path": "/a"}, 10),
                 fixtures.tool_part("read", {"path": "/b"}, 10),
                 fixtures.tool_part("bash", {"command": "ls"}, 10))
        export = fixtures.build_export([
            fixtures.assistant_msg(
                "m1", "alpha", fixtures.tokens(input=1000, output=100),
                parts=parts, provider="test"),
        ])
        stats, events = run_export(export, DATA)
        expected = (1000 * 3 + 100 * 15) / 1e6
        self.assertAlmostEqual(stats["cost"]["estimated_total"], expected,
                               places=9)
        # Every event repeats the same message-level value; summing would 3x it.
        message_events = [e for e in events if e.get("est_cost_message")]
        self.assertEqual(len(message_events), 3)
        self.assertTrue(all(abs(e["est_cost_message"] - expected) < 1e-12
                            for e in message_events))


class CalibrationAndCacheTest(unittest.TestCase):
    def test_calibration(self):
        export = fixtures.build_export([
            fixtures.assistant_msg(
                "m1", "alpha", fixtures.tokens(input=1000), cost=0.003,
                provider="test"),
            fixtures.assistant_msg(
                "m2", "alpha", fixtures.tokens(input=2000), cost=0.003,
                provider="test"),
        ])
        stats, _ = run_export(export, DATA)
        cal = stats["cost"]["calibration"]
        self.assertEqual(cal["messages_compared"], 2)
        self.assertAlmostEqual(cal["mean_abs_pct_drift"], 0.5, places=9)
        self.assertEqual(cal["worst"][0]["message_index"], 1)
        self.assertAlmostEqual(cal["worst"][0]["drift_pct"], 1.0, places=9)

    def test_cache_metrics(self):
        export = fixtures.build_export([
            fixtures.assistant_msg(
                "m1", "alpha", fixtures.tokens(input=1000, cache_read=1000),
                provider="test"),
            fixtures.assistant_msg(
                "m2", "alpha", fixtures.tokens(input=1000, cache_read=3000),
                provider="test"),
        ])
        stats, _ = run_export(export, DATA)
        self.assertAlmostEqual(stats["cache"]["hit_ratio"], 4000 / 6000,
                               places=12)
        self.assertAlmostEqual(stats["cache"]["savings_usd"], 0.0108,
                               places=12)

    def test_cache_divide_by_zero(self):
        export = fixtures.build_export([
            fixtures.assistant_msg("m1", "alpha", fixtures.tokens(),
                                   provider="test"),
        ])
        stats, _ = run_export(export, DATA)
        self.assertEqual(stats["cache"]["hit_ratio"], 0.0)


if __name__ == "__main__":
    unittest.main()
