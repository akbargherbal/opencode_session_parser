# Progress log

Plan: [`docs/COST_ANALYSIS_PLAN.md`](COST_ANALYSIS_PLAN.md).
Branch: `cost-analysis`. Baseline script fingerprint verified before changes.

| Phase | Status | Date | Commit | Tag | Tests | Notes |
|---|---|---|---|---|---|---|
| 0 | done | 2026-12-03 | efb3cdc | `phase-0-complete` | 4 pass | Orientation, samples probed, test scaffolding |
| 1 | done | 2026-12-03 | see phase commit | `phase-1-complete` | 34 pass | Pricing model, cost estimation, docs |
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

### Phase 1

1. **What changed:** added `load_pricing`, `resolve_price`, `estimate_cost` /
   `estimate_cost_parts`, and the `apply_pricing` post-pass; extended
   `build_stats` with `cost.recorded_total`, `estimated_total`, `pricing`,
   `by_model`, `by_agent`, `by_category`, `by_phase`, `calibration` and
   `cache`; added `--pricing` / `--reasoning-policy`; extended report section 4;
   added `prices.example.json`, `docs/PARSER_README.md`,
   `tests/data/prices_test.json`, `tests/test_pricing.py`,
   `tests/test_cost_rollups.py`; updated `README.md`.
2. **Tests:** 30 added (34 total), all passing with both samples. Sample tests
   skip when the env vars are unset.
3. **Sample results:** with fake round prices, A estimated `$3.107306`
   (recorded `$0.000000`), cache hit ratio `0.9738`; B estimated `$4.015731`
   (recorded `$0.000000`), cache hit ratio `0.9700`. All roll-up invariants hold.
4. **Surprises or deviations:** the compaction message in sample B carries
   tokens but is not an assistant message, so it is excluded from estimated cost
   while remaining in the legacy token totals. That is intentional.
5. **Open questions:** none blocking. The user may want `prices.json` to be
   discovered by an environment variable as well; not implemented.
