"""Phase 3: plain-English findings rules."""

from __future__ import annotations

import json
import unittest
from unittest import mock

from tests import fixtures, helpers

import parse_opencode_session as parser

DATA = helpers.REPO_ROOT / "tests" / "data" / "prices_test.json"
KNOWN_IDS = {rule.__name__.replace("_rule_", "")
             for rule in parser._FINDING_RULES} | {"no_pricing"}


def run_export(export: dict, pricing=DATA):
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


def ids(stats):
    return [f["id"] for f in stats["findings"]]


def minimal_stats(**overrides):
    stats = {
        "cost": {
            "estimated_total": 10.0,
            "pricing": {"supplied": True, "unpriced_models": []},
            "calibration": {},
        },
        "phases": [],
        "waste": {"event_count": 0, "attributed_cost": 0.0,
                  "share_of_session": 0.0, "event_indices": []},
        "files_read": [],
        "retries_after_error": [],
        "counts": {"tool_calls": 0, "errors": 0, "roles": {}},
        "cache": {"hit_ratio": 0.0},
        "tokens": {},
        "errors": [],
        "reasoning_heavy_messages": [],
    }
    for key, value in overrides.items():
        if isinstance(value, dict) and isinstance(stats.get(key), dict):
            stats[key] = {**stats[key], **value}
        else:
            stats[key] = value
    return stats


class PositiveRuleTest(unittest.TestCase):
    def _fire(self, stats, events, message_records, rule_id):
        findings = stats.get("findings")
        if findings is None:
            findings = parser.build_findings(stats, events, message_records)
        matching = [f for f in findings if f["id"] == rule_id]
        self.assertTrue(matching, f"{rule_id} did not fire; got "
                                  f"{[f['id'] for f in findings]}")
        return matching

    def test_waste_share(self):
        parts = tuple(fixtures.tool_part("bash", {"command": "echo hi"}, 10)
                      for _ in range(4))
        stats, _, _ = run_export(fixtures.build_export([
            fixtures.assistant_msg(
                "m1", "alpha", fixtures.tokens(output=4000), parts=parts,
                provider="test")]))
        found = self._fire(stats, [], [], "waste_share")[0]
        self.assertEqual(found["severity"], "high")
        self.assertAlmostEqual(found["est_cost_usd"], 0.045, places=9)

    def test_repeat_reads(self):
        parts = tuple(fixtures.tool_part("read", {"path": "/tmp/same.txt"}, 10)
                      for _ in range(3))
        stats, _, _ = run_export(fixtures.build_export([
            fixtures.assistant_msg(
                "m1", "alpha", fixtures.tokens(output=30), parts=parts,
                provider="test")]))
        found = self._fire(stats, [], [], "repeat_reads")[0]
        self.assertEqual(found["evidence"]["event_indices"], [0, 1, 2])

    def test_identical_retry(self):
        parts = (
            fixtures.tool_part("bash", {"command": "aaaa"}, 10,
                               status="error", error="boom"),
            fixtures.tool_part("bash", {"command": "aaaa"}, 10),
            fixtures.tool_part("bash", {"command": "bbbb"}, 10,
                               status="error", error="boom"),
            fixtures.tool_part("bash", {"command": "bbbb"}, 10),
        )
        stats, _, _ = run_export(fixtures.build_export([
            fixtures.assistant_msg(
                "m1", "alpha", fixtures.tokens(output=40), parts=parts,
                provider="test")]))
        found = self._fire(stats, [], [], "identical_retry")[0]
        self.assertEqual(len(found["evidence"]["event_indices"]), 4)

    def test_phase_concentration(self):
        stats = minimal_stats(phases=[
            {"name": "exploration", "start_event": 0,
             "end_event_exclusive": 10, "est_cost_assigned": 9.0},
            {"name": "working", "start_event": 10,
             "end_event_exclusive": 20, "est_cost_assigned": 1.0},
        ])
        found = self._fire(stats, [], [], "phase_concentration")[0]
        self.assertEqual(found["severity"], "info")

    def test_reasoning_heavy(self):
        stats, _, _ = run_export(fixtures.build_export([
            fixtures.assistant_msg(
                "m1", "alpha", fixtures.tokens(output=500, reasoning=3000),
                parts=(fixtures.text_part("ok"),), provider="test")]))
        self._fire(stats, [], [], "reasoning_heavy")

    def test_low_cache_hit(self):
        messages = [fixtures.assistant_msg(
            f"m{i}", "alpha", fixtures.tokens(input=1000), provider="test")
            for i in range(10)]
        stats, _, _ = run_export(fixtures.build_export(messages))
        found = self._fire(stats, [], [], "low_cache_hit")[0]
        self.assertEqual(found["severity"], "medium")

    def test_big_output_carry(self):
        stats, _, _ = run_export(fixtures.build_export([
            fixtures.assistant_msg(
                "m1", "alpha", fixtures.tokens(),
                parts=(fixtures.tool_part("read", {"path": "/a"}, 4000),),
                provider="test"),
            fixtures.assistant_msg(
                "m2", "alpha", fixtures.tokens(input=5000), provider="test"),
        ]))
        found = self._fire(stats, [], [], "big_output_carry")[0]
        self.assertEqual(found["evidence"]["event_indices"], [0])

    def test_unpriced_models(self):
        stats, _, _ = run_export(fixtures.build_export([
            fixtures.assistant_msg(
                "m1", "mystery", fixtures.tokens(input=1000),
                provider="other")]))
        found = self._fire(stats, [], [], "unpriced_models")[0]
        self.assertEqual(found["severity"], "high")

    def test_calibration_drift(self):
        stats, _, _ = run_export(fixtures.build_export([
            fixtures.assistant_msg(
                "m1", "alpha", fixtures.tokens(input=1000), cost=0.001,
                provider="test")]))
        self._fire(stats, [], [], "calibration_drift")

    def test_error_rate(self):
        parts = tuple(fixtures.tool_part(
            "bash", {"command": f"cmd{i}"}, 10,
            status="error" if i < 2 else "completed",
            error="boom" if i < 2 else None) for i in range(10))
        stats, _, _ = run_export(fixtures.build_export([
            fixtures.assistant_msg(
                "m1", "alpha", fixtures.tokens(output=100), parts=parts,
                provider="test")]))
        found = self._fire(stats, [], [], "error_rate")[0]
        self.assertEqual(len(found["evidence"]["event_indices"]), 2)

    def test_no_pricing_info_finding(self):
        stats, _, _ = run_export(fixtures.build_export([
            fixtures.assistant_msg(
                "m1", "alpha", fixtures.tokens(input=1000), provider="test")]),
            pricing=None)
        found = self._fire(stats, [], [], "no_pricing")[0]
        self.assertEqual(found["severity"], "info")
        self.assertNotIn("waste_share", ids(stats))
        self.assertNotIn("unpriced_models", ids(stats))


class BoundaryTest(unittest.TestCase):
    def _ids(self, stats):
        return [f["id"] for f in parser.build_findings(stats, [], [])]

    def test_waste_share_boundary(self):
        base = minimal_stats()
        base["waste"] = {"share_of_session": 0.10,
                         "attributed_cost": 1.0, "event_indices": [0]}
        self.assertIn("waste_share", self._ids(base))
        base["waste"] = {"share_of_session": 0.0999,
                         "attributed_cost": 1.0, "event_indices": [0]}
        self.assertNotIn("waste_share", self._ids(base))

    def test_low_cache_hit_boundary(self):
        stats = minimal_stats(counts={"roles": {"assistant": 10}},
                              cache={"hit_ratio": 0.30})
        self.assertNotIn("low_cache_hit", self._ids(stats))
        stats["cache"] = {"hit_ratio": 0.2999}
        self.assertIn("low_cache_hit", self._ids(stats))

    def test_phase_concentration_boundary(self):
        stats = minimal_stats(phases=[
            {"name": "p", "start_event": 0, "end_event_exclusive": 1,
             "est_cost_assigned": 5.0}])
        self.assertNotIn("phase_concentration", self._ids(stats))
        stats["phases"][0]["est_cost_assigned"] = 5.01
        self.assertIn("phase_concentration", self._ids(stats))

    def test_error_rate_boundary(self):
        stats = minimal_stats(counts={"tool_calls": 10, "errors": 2,
                                      "roles": {}})
        self.assertIn("error_rate", self._ids(stats))
        stats["counts"]["errors"] = 1
        self.assertNotIn("error_rate", self._ids(stats))


class BehaviourTest(unittest.TestCase):
    def test_clean_session_has_no_non_info_findings(self):
        stats, _, _ = run_export(fixtures.build_export([
            fixtures.user_msg("u"),
            fixtures.assistant_msg(
                "m1", "alpha", fixtures.tokens(input=100, output=50),
                parts=(fixtures.text_part("done"),), provider="test"),
        ]))
        flagged = [f for f in stats["findings"] if f["severity"] != "info"]
        self.assertEqual(flagged, [])

    def test_determinism_and_order_independence(self):
        stats = minimal_stats(files_read=[
            {"path": "/b", "event_index": 3},
            {"path": "/a", "event_index": 1},
            {"path": "/a", "event_index": 2},
            {"path": "/a", "event_index": 4},
            {"path": "/b", "event_index": 5},
            {"path": "/b", "event_index": 6},
        ])
        first = parser.build_findings(stats, [], [])
        second = parser.build_findings(stats, [], [])
        self.assertEqual(json.dumps(first), json.dumps(second))
        stats["files_read"].reverse()
        third = parser.build_findings(stats, [], [])
        self.assertEqual(json.dumps(first), json.dumps(third))

    def test_config_override(self):
        stats = minimal_stats(files_read=[
            {"path": "/a", "event_index": 1},
            {"path": "/a", "event_index": 2},
        ])
        self.assertNotIn("repeat_reads",
                         [f["id"] for f in parser.build_findings(stats, [], [])])
        with mock.patch.dict(parser.FINDINGS_CONFIG,
                             {"repeat_reads": {"min_count": 2}}):
            self.assertIn("repeat_reads",
                          [f["id"] for f in parser.build_findings(stats, [], [])])

    def test_secret_in_path_is_redacted(self):
        secret = "sk-ABCDEFGHIJKLMNOPQRST"
        stats, _, _ = run_export(fixtures.build_export([
            fixtures.assistant_msg(
                "m1", "alpha", fixtures.tokens(output=30),
                parts=tuple(fixtures.tool_part(
                    "read", {"path": f"/tmp/{secret}.txt"}, 10)
                    for _ in range(3)), provider="test")]))
        found = [f for f in stats["findings"] if f["id"] == "repeat_reads"]
        self.assertTrue(found)
        payload = json.dumps(found)
        self.assertNotIn(secret, payload)
        self.assertIn("REDACTED", payload)

    def test_evidence_and_text_limits(self):
        stats, events, _ = run_export(fixtures.build_export([
            fixtures.assistant_msg(
                "m1", "alpha", fixtures.tokens(output=1000),
                parts=tuple(fixtures.tool_part(
                    "bash", {"command": "same"}, 10) for _ in range(4)),
                provider="test")]))
        valid = {e["index"] for e in events}
        for finding in stats["findings"]:
            for idx in finding["evidence"]["event_indices"]:
                self.assertIn(idx, valid)
            for idx in finding["evidence"]["message_indices"]:
                self.assertIn(idx, {m for m in range(stats["counts"]["messages"])})
            self.assertLessEqual(len(finding["detail"]), 400)
            self.assertLessEqual(len(finding["title"]), 400)
            self.assertIn(finding["severity"], ("high", "medium", "low", "info"))


class SampleFindingsTest(unittest.TestCase):
    def test_sample_findings(self):
        for name in ("OPENCODE_SAMPLE_A", "OPENCODE_SAMPLE_B"):
            sample = helpers.require_sample(name)
            data = helpers.load_json(sample)
            tmp = helpers.make_temp_dir()
            price = tmp / "prices.json"
            models = sorted({str(m["model"]["id"]) for m in data["messages"]
                             if isinstance(m.get("model"), dict)
                             and m["model"].get("id")})
            helpers.write_json(price, {
                "schema": 1, "unit": parser.PRICE_UNIT,
                "models": {mid: {"input": 3, "output": 15,
                                 "cache_read": 0.3, "cache_write": 3.75}
                           for mid in models}})
            stats, events, out = run_export(data, price)
            valid_events = {e["index"] for e in events}
            for finding in stats["findings"]:
                self.assertIn(finding["id"], KNOWN_IDS)
                self.assertIn(finding["severity"],
                              ("high", "medium", "low", "info"))
                for idx in finding["evidence"]["event_indices"]:
                    self.assertIn(idx, valid_events)
            report = (out / "report.md").read_text(encoding="utf-8")
            self.assertIn("## Key findings", report)
            self.assertLess(report.index("## Key findings"),
                            report.index("## 1. Narrative summary"))
            self.assertTrue(all(len(line) < 1000
                                for line in report.splitlines()))


if __name__ == "__main__":
    unittest.main()
