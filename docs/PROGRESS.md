# Progress log

Plan: [`docs/COST_ANALYSIS_PLAN.md`](COST_ANALYSIS_PLAN.md).
Branch: `cost-analysis`. Baseline script fingerprint verified before changes.

| Phase | Status | Date | Commit | Tag | Tests | Notes |
|---|---|---|---|---|---|---|
| 0 | done | 2026-12-03 | a64178a | `phase-0-complete` | 4 pass | Orientation, samples probed, test scaffolding | Orientation, samples probed, test scaffolding |
| 1 | not started | — | — | — | — | Pricing model and cost estimation |
| 2 | not started | — | — | — | — | Cost attribution and waste |
| 3 | not started | — | — | — | — | Findings |
| 4 | not started | — | — | — | — | Docs, hardening, release |

## Phase reports

### Phase 0

1. **What changed:** created `docs/SAMPLE_NOTES.md` (numbers/model ids only),
   `tests/` scaffolding (`fixtures.py`, `helpers.py`, `oracle.py`,
   `make_expectations.py`, `sample_expectations.json`, `test_baseline.py`),
   added the "Running the tests" section to `README.md`, and extended
   `.gitignore` with `out/`, `prices.json` and `*.session.json`.
2. **Tests:** 4 tests, all passing with both samples set. Without samples,
   the two sample tests skip and the self-test/baseline-extraction tests pass.
3. **Sample results:** A: 59 messages, 123 events, 68 tool calls, 0 errors,
   2 loop groups, 0 retries, 3 phases. B: 76 messages, 134 events, 81 tool
   calls, 2 errors, 8 loop groups, 2 retries, 3 phases. Recorded cost is 0.0
   in both.
4. **Surprises or deviations:** none blocking. Both samples use the same model
   (`opencode/deepseek-v4.1-flash-free`). Sample B contains one `compaction`
   message with its own tokens and cost, which is not an assistant message.
   Session-reported tokens differ slightly from the per-message sums (existing
   stats already report both views).
5. **Open questions:** the prompt did not say which file is sample A vs B; the
   larger export by filename order is A and the other is B. Easy to swap.

Phase 0 gate: per-message tokens and model ids are present in both samples, so
neither stop condition applies.
