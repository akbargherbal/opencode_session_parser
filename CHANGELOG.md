# Changelog

## 1.1.0 — 2026-12-03

Cost estimation, cost attribution and plain-English findings. All changes are
additive: existing `stats.json` keys, `events.jsonl` columns and `report.md`
sections keep their names and meanings.

### Added

- **Cost estimation** from a user-supplied price table, even when the export
  records `cost: 0`.
  - New flags: `--pricing PATH` and `--reasoning-policy
    {as_output,included_in_output}`.
  - Default discovery of `prices.json` next to the script; missing pricing never
    fails a run.
  - `prices.example.json` and `tests/data/prices_test.json`.
  - Per-message `est_cost`, `est_cost_parts` and `price_matched_via`; per-event
    `est_cost_message` (message-level, do not sum).
  - New `stats.cost` keys: `recorded_total`, `estimated_total`, `pricing`,
    `by_model`, `by_agent`, `by_category`, `by_phase`, `calibration`,
    `priced_messages`, `skipped_messages`.
  - New `stats.cache` metrics: `hit_ratio` and `savings_usd`.
  - Report section 4 now compares recorded and estimated cost, lists models,
    categories, phases, cache metrics, calibration and assumptions.
- **Cost attribution and waste.**
  - `stats.cost_by_tool`, `stats.cost_drivers`, `stats.waste`,
    `stats.reasoning_heavy_messages`.
  - Per-event `est_cost_attributed`, `est_cost_gen` and `est_cost_ctx`.
  - New report section "Cost attribution (estimate)" with a heuristic caveat.
- **Findings.**
  - `stats.findings` and a "Key findings" section at the top of `report.md`.
  - Ten rules: `waste_share`, `repeat_reads`, `identical_retry`,
    `phase_concentration`, `reasoning_heavy`, `low_cache_hit`,
    `big_output_carry`, `unpriced_models`, `calibration_drift`, `error_rate`,
    plus `no_pricing` when estimation is disabled.
- **Documentation**: `docs/PARSER_README.md` reference, README updates, plan and
  progress notes.
- **Tests**: standard-library `unittest` suite covering pricing, roll-ups,
  attribution, performance, findings and legacy compatibility.
- `--selftest` now exercises cost, attribution and findings with an embedded
  price table.

### Changed

- `SCRIPT_VERSION` is now `1.1.0`.
- `build_stats` gained optional pricing context; existing arguments and output
  keys are unchanged.
- Report outputs now include findings and cost attribution before the numbered
  analysis sections.

### Unchanged

- The price table is never committed (`prices.json` is git-ignored).
- Sample sessions are never copied into the repository.
- The script remains standard-library only.
