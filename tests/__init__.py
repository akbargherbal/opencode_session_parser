"""Tests for the OpenCode session parser.

Run from the repository root:

    export OPENCODE_SAMPLE_A=/path/to/sample_a.json
    export OPENCODE_SAMPLE_B=/path/to/sample_b.json
    python3 -m unittest discover -s tests -t . -v

Sample-dependent tests skip cleanly when those variables are unset. Standard
library only.
"""
