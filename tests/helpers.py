"""Test helpers: repo-root imports, CLI runner and baseline script extraction."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "parse_opencode_session.py"
BASELINE_COMMIT = "9a0909e"

if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def run_cli(args: list[str], timeout: int = 120) -> subprocess.CompletedProcess:
    """Run the parser as a subprocess and capture output."""
    return subprocess.run(
        [sys.executable, str(SCRIPT), *map(str, args)],
        cwd=str(REPO_ROOT), capture_output=True, text=True, timeout=timeout,
    )


def run_python(args: list[str], timeout: int = 120) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, *map(str, args)],
        cwd=str(REPO_ROOT), capture_output=True, text=True, timeout=timeout,
    )


def sample_path(name: str) -> Path | None:
    value = os.environ.get(name)
    return Path(value) if value else None


def require_sample(name: str) -> Path:
    path = sample_path(name)
    if path is None:
        raise unittest.SkipTest(f"{name} is not set")
    if not path.is_file():
        raise unittest.SkipTest(f"{name} does not point to a file: {path}")
    return path


def parse_sample(path: Path, out_dir: Path, *extra: str) -> subprocess.CompletedProcess:
    return run_cli([str(path), "-o", str(out_dir), "--quiet", *extra])


def load_json(path: Path) -> dict:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def load_events(path: Path) -> list[dict]:
    with open(path, encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def baseline_script() -> Path:
    """Extract the original script from git into a temp dir.

    Raises ``unittest.SkipTest`` when git or the baseline commit is unavailable.
    """
    if shutil.which("git") is None:
        raise unittest.SkipTest("git is not available")
    proc = subprocess.run(
        ["git", "show", f"{BASELINE_COMMIT}:parse_opencode_session.py"],
        cwd=str(REPO_ROOT), capture_output=True, text=True,
    )
    if proc.returncode != 0 or not proc.stdout:
        raise unittest.SkipTest(
            f"baseline commit {BASELINE_COMMIT} is not available")
    tmp = Path(tempfile.mkdtemp(prefix="opencode_baseline_"))
    dest = tmp / "parse_opencode_session.py"
    dest.write_text(proc.stdout, encoding="utf-8")
    return dest


def run_baseline(script: Path, args: list[str], timeout: int = 120) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(script), *map(str, args)],
        cwd=str(REPO_ROOT), capture_output=True, text=True, timeout=timeout,
    )


def write_json(path: Path, obj: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, indent=2, sort_keys=True)
        fh.write("\n")


def make_temp_dir(prefix: str = "opencode_test_") -> Path:
    return Path(tempfile.mkdtemp(prefix=prefix))
