#!/usr/bin/env python3
"""Regenerate tests/sample_expectations.json from the sample sessions.

Usage (from the repo root):

    export OPENCODE_SAMPLE_A=/path/to/sample_a.json
    export OPENCODE_SAMPLE_B=/path/to/sample_b.json
    python3 tests/make_expectations.py

Writes numbers and model ids only. Never writes message text.
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tests import helpers, oracle  # noqa: E402

OUT = Path(__file__).resolve().parent / "sample_expectations.json"


def collect(path: Path) -> dict:
    data = oracle.load(path)
    with tempfile.TemporaryDirectory(prefix="opencode_expect_") as tmp:
        proc = helpers.parse_sample(path, Path(tmp))
        if proc.returncode != 0:
            raise SystemExit(f"parser failed for {path}: {proc.stderr}")
        stats = helpers.load_json(Path(tmp) / "stats.json")
    return {
        "message_count": oracle.message_count(data),
        "event_count": oracle.event_count(data),
        "tokens": oracle.total_tokens(data),
        "assistant_tokens": oracle.assistant_tokens(data),
        "recorded_cost_total": oracle.recorded_cost_total(data),
        "model_ids": oracle.model_ids(data),
        "per_model_tokens": oracle.per_model_tokens(data),
        "tool_calls": stats["counts"]["tool_calls"],
        "errors": stats["counts"]["errors"],
        "loop_groups": stats["counts"]["loop_groups"],
        "retry_after_error": stats["counts"]["retry_after_error"],
        "phase_count": len(stats["phases"]),
        "phase_names": [p["name"] for p in stats["phases"]],
    }


def main() -> int:
    result = {}
    for key, env in (("sample_a", "OPENCODE_SAMPLE_A"),
                     ("sample_b", "OPENCODE_SAMPLE_B")):
        path = helpers.sample_path(env)
        if path is None:
            print(f"skip {key}: {env} not set", file=sys.stderr)
            continue
        result[key] = collect(path)
    if not result:
        print("no samples available; nothing written", file=sys.stderr)
        return 1
    with open(OUT, "w", encoding="utf-8") as fh:
        json.dump(result, fh, indent=2, sort_keys=True)
        fh.write("\n")
    print(f"wrote {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
