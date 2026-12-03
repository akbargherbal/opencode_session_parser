"""Phase 0 baseline tests: lock in existing parser behaviour."""

from __future__ import annotations

import unittest

from tests import helpers, oracle


class SelftestTest(unittest.TestCase):
    def test_selftest_passes(self):
        proc = helpers.run_cli(["--selftest"])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("SELFTEST PASSED", proc.stdout)


class BaselineSampleTest(unittest.TestCase):
    def _check_sample(self, env_name: str, key: str):
        path = helpers.require_sample(env_name)
        expectations = helpers.load_json(
            helpers.REPO_ROOT / "tests" / "sample_expectations.json")
        self.assertIn(key, expectations)
        expected = expectations[key]
        data = oracle.load(path)

        out = helpers.make_temp_dir("opencode_baseline_")
        proc = helpers.parse_sample(path, out)
        self.assertEqual(proc.returncode, 0, proc.stderr)

        for name in ("timeline.md", "events.jsonl", "stats.json", "report.md"):
            self.assertTrue((out / name).is_file(), name)
        self.assertTrue((out / "blobs").is_dir())

        stats = helpers.load_json(out / "stats.json")
        events = helpers.load_events(out / "events.jsonl")

        self.assertEqual(stats["counts"]["messages"], expected["message_count"])
        self.assertEqual(stats["counts"]["events"], expected["event_count"])
        self.assertEqual(oracle.event_count(data), expected["event_count"])
        self.assertEqual(stats["tokens"]["computed_from_messages"],
                         expected["tokens"])
        self.assertEqual(oracle.total_tokens(data), expected["tokens"])
        self.assertAlmostEqual(stats["cost"]["total"],
                               expected["recorded_cost_total"], places=9)
        self.assertAlmostEqual(oracle.recorded_cost_total(data),
                               expected["recorded_cost_total"], places=9)
        self.assertEqual(sorted({e["model_id"] for e in events
                                 if e.get("model_id")}),
                         expected["model_ids"])
        self.assertEqual(stats["counts"]["tool_calls"], expected["tool_calls"])
        self.assertEqual(stats["counts"]["errors"], expected["errors"])
        self.assertEqual(stats["counts"]["loop_groups"],
                         expected["loop_groups"])
        self.assertEqual(stats["counts"]["retry_after_error"],
                         expected["retry_after_error"])
        self.assertEqual(len(stats["phases"]), expected["phase_count"])
        self.assertEqual([p["name"] for p in stats["phases"]],
                         expected["phase_names"])

    def test_sample_a(self):
        self._check_sample("OPENCODE_SAMPLE_A", "sample_a")

    def test_sample_b(self):
        self._check_sample("OPENCODE_SAMPLE_B", "sample_b")


class BaselineScriptTest(unittest.TestCase):
    def test_baseline_script_is_extractable(self):
        try:
            script = helpers.baseline_script()
        except unittest.SkipTest as exc:
            self.skipTest(str(exc))
        self.assertTrue(script.is_file())
        self.assertGreater(script.stat().st_size, 10_000)


if __name__ == "__main__":
    unittest.main()
