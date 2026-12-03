"""Phase 4: hardening, artefact safety and price-file behaviour."""

from __future__ import annotations

import json
import re
import unittest

from tests import fixtures, helpers

import parse_opencode_session as parser

DATA = helpers.REPO_ROOT / "tests" / "data" / "prices_test.json"
SECRET = "sk-ABCDEFGHIJKLMNOPQRST"


def secret_export() -> dict:
    command = f"echo {SECRET} && cat /tmp/{SECRET}.txt"
    return fixtures.build_export([
        fixtures.user_msg("u", text=f"use {SECRET}"),
        fixtures.assistant_msg(
            "m1", "alpha", fixtures.tokens(input=1000, output=1000),
            parts=(fixtures.tool_part("bash", {"command": command}, 100),),
            provider="test"),
    ])


class CompileAndWarningsTest(unittest.TestCase):
    def test_py_compile(self):
        proc = helpers.run_python(["-m", "py_compile",
                                   str(helpers.SCRIPT)])
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_selftest_with_warnings_as_errors(self):
        proc = helpers.run_python(["-W", "error", str(helpers.SCRIPT),
                                   "--selftest"])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("SELFTEST PASSED", proc.stdout)

    def test_sample_with_warnings_as_errors(self):
        sample = helpers.require_sample("OPENCODE_SAMPLE_A")
        out = helpers.make_temp_dir()
        proc = helpers.run_python([
            "-W", "error", str(helpers.SCRIPT), str(sample), "-o", str(out),
            "--quiet", "--pricing", str(DATA)])
        self.assertEqual(proc.returncode, 0, proc.stderr)


class ArtefactSafetyTest(unittest.TestCase):
    def _run(self, *extra):
        tmp = helpers.make_temp_dir()
        src = tmp / "export.json"
        helpers.write_json(src, secret_export())
        out = tmp / "out"
        proc = helpers.run_cli([str(src), "-o", str(out), "--quiet",
                                "--pricing", str(DATA), *extra])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return out

    def test_redaction_holds_in_all_artifacts(self):
        out = self._run()
        for name in ("report.md", "timeline.md", "stats.json",
                     "events.jsonl"):
            text = (out / name).read_text(encoding="utf-8")
            self.assertNotIn(SECRET, text, name)
        report = (out / "report.md").read_text(encoding="utf-8")
        self.assertTrue(all(len(line) < 1000
                            for line in report.splitlines()))

    def test_no_redact_keeps_secret(self):
        out = self._run("--no-redact")
        events = (out / "events.jsonl").read_text(encoding="utf-8")
        self.assertIn(SECRET, events)

    def test_report_line_bound_on_sample(self):
        sample = helpers.require_sample("OPENCODE_SAMPLE_B")
        out = helpers.make_temp_dir()
        proc = helpers.run_cli([str(sample), "-o", str(out), "--quiet",
                                "--pricing", str(DATA)])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        report = (out / "report.md").read_text(encoding="utf-8")
        self.assertTrue(all(len(line) < 1000
                            for line in report.splitlines()))

    def test_version_in_stats(self):
        out = self._run()
        stats = helpers.load_json(out / "stats.json")
        self.assertEqual(stats["parser_version"], "1.1.0")


class PriceFileBehaviourTest(unittest.TestCase):
    def _run_with(self, pricing: str):
        tmp = helpers.make_temp_dir()
        src = tmp / "export.json"
        helpers.write_json(src, fixtures.build_export([
            fixtures.assistant_msg(
                "m1", "alpha", fixtures.tokens(input=1000), provider="test")]))
        return helpers.run_cli([str(src), "-o", str(tmp / "out"), "--quiet",
                                "--pricing", pricing])

    def test_missing_file_is_a_clear_error(self):
        tmp = helpers.make_temp_dir()
        proc = self._run_with(str(tmp / "nope.json"))
        self.assertEqual(proc.returncode, 1)
        self.assertIn("pricing file not found", proc.stderr)

    def test_empty_file_is_a_clear_error(self):
        tmp = helpers.make_temp_dir()
        path = tmp / "empty.json"
        path.write_text("", encoding="utf-8")
        proc = self._run_with(str(path))
        self.assertEqual(proc.returncode, 1)
        self.assertIn("valid JSON", proc.stderr)

    def test_malformed_file_is_a_clear_error(self):
        tmp = helpers.make_temp_dir()
        path = tmp / "bad.json"
        path.write_text('{"schema": 1, "unit": "usd_per_1m_tokens", '
                        '"models": []}', encoding="utf-8")
        proc = self._run_with(str(path))
        self.assertEqual(proc.returncode, 1)
        self.assertIn("models", proc.stderr)
        self.assertNotIn("Traceback (most recent call last)", proc.stderr)

    def test_placeholder_file_runs(self):
        proc = self._run_with(str(helpers.REPO_ROOT / "prices.example.json"))
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_absent_pricing_is_not_an_error(self):
        tmp = helpers.make_temp_dir()
        src = tmp / "export.json"
        helpers.write_json(src, fixtures.build_export([
            fixtures.assistant_msg(
                "m1", "alpha", fixtures.tokens(input=1000), provider="test")]))
        out = tmp / "out"
        proc = helpers.run_cli([str(src), "-o", str(out), "--quiet"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        report = (out / "report.md").read_text(encoding="utf-8")
        self.assertIn("No pricing supplied", report)


if __name__ == "__main__":
    unittest.main()
