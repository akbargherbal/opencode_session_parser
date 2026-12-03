"""Phase 4: legacy compatibility against the original script."""

from __future__ import annotations

import unittest

from tests import helpers

IGNORED_TOP_LEVEL = {"parser_version", "generated_at"}


def assert_subset(testcase: unittest.TestCase, old, new, path="root"):
    if isinstance(old, dict):
        for key, value in old.items():
            if path == "root" and key in IGNORED_TOP_LEVEL:
                continue
            testcase.assertIn(key, new, f"{path}.{key} missing")
            assert_subset(testcase, value, new[key], f"{path}.{key}")
    elif isinstance(old, list):
        testcase.assertEqual(len(old), len(new), f"{path} length changed")
        for i, (a, b) in enumerate(zip(old, new)):
            assert_subset(testcase, a, b, f"{path}[{i}]")
    else:
        testcase.assertEqual(old, new, f"{path} changed")


class LegacyCompatibilityTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            cls.baseline = helpers.baseline_script()
        except unittest.SkipTest as exc:
            raise unittest.SkipTest(str(exc))

    def _check(self, sample_path):
        tmp = helpers.make_temp_dir()
        base_out = tmp / "baseline"
        new_out = tmp / "new"
        proc = helpers.run_baseline(
            self.baseline, [str(sample_path), "-o", str(base_out), "--quiet"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        proc = helpers.run_cli(
            [str(sample_path), "-o", str(new_out), "--quiet"])
        self.assertEqual(proc.returncode, 0, proc.stderr)

        old_stats = helpers.load_json(base_out / "stats.json")
        new_stats = helpers.load_json(new_out / "stats.json")
        assert_subset(self, old_stats, new_stats)

        old_events = helpers.load_events(base_out / "events.jsonl")
        new_events = helpers.load_events(new_out / "events.jsonl")
        self.assertEqual(len(old_events), len(new_events))
        for i, (old, new) in enumerate(zip(old_events, new_events)):
            assert_subset(self, old, new, f"events[{i}]")

    def test_sample_a(self):
        path = helpers.require_sample("OPENCODE_SAMPLE_A")
        self._check(path)

    def test_sample_b(self):
        path = helpers.require_sample("OPENCODE_SAMPLE_B")
        self._check(path)


if __name__ == "__main__":
    unittest.main()
