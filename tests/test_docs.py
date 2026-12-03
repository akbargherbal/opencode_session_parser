"""Phase 4: documentation consistency checks."""

from __future__ import annotations

import re
import unittest

from tests import helpers

import parse_opencode_session as parser

STATS_KEYS = ("cost", "cache", "cost_by_tool", "cost_drivers", "waste",
              "reasoning_heavy_messages", "findings")


class DocsConsistencyTest(unittest.TestCase):
    def setUp(self):
        self.readme = (helpers.REPO_ROOT / "README.md").read_text(
            encoding="utf-8")
        self.parser_readme = (helpers.REPO_ROOT / "docs" / "PARSER_README.md")
        self.parser_text = self.parser_readme.read_text(encoding="utf-8")
        self.docs = self.readme + "\n" + self.parser_text

    def test_every_long_option_is_documented(self):
        proc = helpers.run_cli(["--help"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        options = set(re.findall(r"--[a-z][a-z0-9-]*", proc.stdout))
        self.assertIn("--pricing", options)
        self.assertIn("--reasoning-policy", options)
        missing = sorted(opt for opt in options if opt not in self.docs)
        self.assertEqual(missing, [], f"undocumented options: {missing}")

    def test_new_stats_keys_are_documented(self):
        missing = [key for key in STATS_KEYS
                   if key not in self.parser_text]
        self.assertEqual(missing, [], f"undocumented stats keys: {missing}")

    def test_new_event_fields_are_documented(self):
        for field in ("est_cost_message", "est_cost_attributed"):
            self.assertIn(field, self.parser_text)

    def test_doc_links_resolve(self):
        self.assertTrue((helpers.REPO_ROOT / "docs" /
                         "PARSER_README.md").is_file())
        self.assertTrue((helpers.REPO_ROOT / "prices.example.json").is_file())
        self.assertIn("docs/PARSER_README.md", self.readme)
        self.assertIn("../prices.example.json", self.parser_text)

    def test_test_instructions_present(self):
        self.assertIn("Running the tests", self.readme)
        self.assertIn("OPENCODE_SAMPLE_A", self.readme)
        self.assertIn("OPENCODE_SAMPLE_B", self.readme)
        self.assertIn("unittest discover -s tests -t .", self.readme)

    def test_changelog_matches_version(self):
        changelog = (helpers.REPO_ROOT / "CHANGELOG.md").read_text(
            encoding="utf-8")
        self.assertIn(parser.SCRIPT_VERSION, changelog)

    def test_new_flags_have_examples(self):
        proc = helpers.run_cli(["--help"])
        self.assertIn("--pricing prices.json", proc.stdout)
        self.assertIn("--reasoning-policy included_in_output", proc.stdout)


if __name__ == "__main__":
    unittest.main()
