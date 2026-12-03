# Progress log

Plan: [`docs/COST_ANALYSIS_PLAN.md`](COST_ANALYSIS_PLAN.md).
Branch: `cost-analysis`. Baseline script fingerprint verified before changes.

| Phase | Status | Date | Commit | Tag | Tests | Notes |
|---|---|---|---|---|---|---|
| 0 | done | 2026-12-03 | efb3cdc | `phase-0-complete` | 4 pass | Orientation, samples probed, test scaffolding |
| 1 | done | 2026-12-03 | 87905ed | `phase-1-complete` | 34 pass | Pricing model, cost estimation, docs |
| 2 | done | 2026-12-03 | 9534a16 | `phase-2-complete` | 48 pass | Cost attribution, waste, reasoning-heavy detection |
| 3 | done | 2026-12-03 | 2f461f8 | `phase-3-complete` | 69 pass | Findings rules, key findings report section |
| 4 | done | 2026-12-03 | see phase commit | `phase-4-complete` | 90 pass (12 skip without samples) | Docs, hardening, version 1.1.0, release |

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

### Phase 2

1. **What changed:** added `_tool_context_weight` and `apply_attribution`
   (generation split by tool-input size, context carry via a suffix sum, O(n)),
   wired it into `run`, added `stats.cost_by_tool`, `cost_drivers`, `waste`,
   `reasoning_heavy_messages`, and the `est_cost_attributed` event field;
   added report section "Cost attribution (estimate)"; added
   `tests/test_attribution.py`; documented the model and caveats in
   `docs/PARSER_README.md`.
2. **Tests:** 14 added (48 total), all passing with both samples. The baseline
   performance comparison passes; the 5,000-message / 20,000-tool-event fixture
   finishes in roughly 2 seconds.
3. **Sample results:** A estimated `$3.107306`, waste `$0.007668` (0.25%);
   B estimated `$4.015731`, waste `$0.199093` (4.96%). Cost-by-tool totals and
   event-level attribution both reconcile to the estimate.
4. **Surprises or deviations:** context carry dominates (A 36.7%, B 38.6% in
   `(base context)`), and large reads/writes drive most of the cost. `write`
   events can have high generation cost because output tokens for a tool call
   are attached to the message that emitted it. No deviation from the plan.
5. **Open questions:** none blocking.

### Phase 3

1. **What changed:** added `FINDINGS_CONFIG`, `_finding`, ten small rule
   functions, `_FINDING_RULES`, `build_findings`, event-level `est_cost_gen` /
   `est_cost_ctx` fields, and the "Key findings" section at the top of
   `report.md`; added `tests/test_findings.py`; documented the rules and
   thresholds in `docs/PARSER_README.md`; updated the README outputs table.
2. **Tests:** 21 added (69 total), all passing with both samples. Coverage
   includes one positive fixture per rule, four boundary tests, determinism,
   config override, secret redaction and evidence integrity.
3. **Sample results:** A has 5 findings (one big-output carry, two repeat-read
   groups, reasoning-heavy, phase concentration) and waste share 0.25%. B has
   5 findings (one big-output carry, two repeat-read groups, reasoning-heavy,
   phase concentration) and waste share 4.96%.
4. **Surprises or deviations:** the samples sit below the waste-share and
   error-rate thresholds, so the headline warning is context cost from large
   reads plus repeated reads, which matches what the reports show. B's
   `craft_checks.py` was read 7 times, a genuinely noisy loop. A's exploration
   phase is 78% of cost; B's is 51.9%, just over the info threshold.
5. **Open questions:** none blocking.

### Phase 4

1. **What changed:** set `SCRIPT_VERSION = "1.1.0"`; extended `--selftest` and
   `make_selftest_export` with an embedded price table and cost/attribution/
   findings assertions; added CLI help examples; added `CHANGELOG.md`; proofread
   README and `docs/PARSER_README.md` and documented the extra event fields;
   added `tests/test_docs.py`, `tests/test_hardening.py` and
   `tests/test_legacy_compat.py`; redacted paths in `detect_files` and stopped
   printing tracebacks for `ValueError` pricing errors.
2. **Tests:** 21 added (90 total). With samples, 90 pass; without samples, 78
   pass and 12 skip. `-W error`, `py_compile`, `--selftest`, docs consistency and
   legacy subset checks all pass.
3. **Sample results:** unchanged estimates (A `$3.107306`, B `$4.015731`),
   waste shares 0.25% and 4.96%, 5 findings each. Legacy `stats.json` keys and
   `events.jsonl` columns are a strict subset of the new output on both samples.
4. **Surprises or deviations:** the legacy `detect_files` path lists were not
   redacted; the hardening scan caught this, so paths are now passed through
   `redact_text`. This is a small behaviour change only when a path contains a
   secret pattern. Everything else is additive.
5. **Open questions:** none blocking. Branch `cost-analysis` is ready for review
   and merge; `main` was never pushed to.
