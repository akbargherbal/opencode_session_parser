# Implementation report: cost estimation, attribution and findings

**Repository:** `akbargherbal/opencode_session_parser`
**Branch:** `cost-analysis`
**Release:** `SCRIPT_VERSION = 1.1.0`
**Final phase tag:** `phase-4-complete` (`6bb5e1e`)

This report covers the four planned phases for adding cost estimation, cost
attribution/waste and plain-English findings to `parse_opencode_session.py`.
It is a docs-only follow-up on `cost-analysis`; the phase tags are unchanged.

## Sessions used for verification

The two sample exports are identified below by their creation time (from
`info.time.created`), message count and short session id. Both use
`opencode/deepseek-v4.1-flash-free` (variant `high`).

| Report name | Export file | Session id | Created (UTC) | Messages | Events | Tool calls | Errors | Loop groups | Retries | Phases |
|---|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|
| **2026-12-03 session** (sample A) | `session-8f7f225b-1db6-4890-aad1-a17a68ec86e4.json` | `ses_dc4970b32` | 2026-12-03 10:17 | 59 | 123 | 68 | 0 | 2 | 0 | 3 |
| **2026-12-02 session** (sample B) | `session-bf1bbaed-dd87-4c62-b823-4c969b2453b8.json` | `ses_dc8dad50e` | 2026-12-02 14:25 | 76 | 134 | 81 | 2 | 8 | 2 | 3 |

Both exports record `cost: 0` on every assistant message and use the same model,
so per-model pricing resolves identically for both. The 2026-12-02 session also
contains one `compaction` message; it carries tokens but is not an assistant
message, so it is excluded from estimated cost while remaining in legacy token
totals.

## Phase 1 — cost estimation

- Added `prices.example.json`, `--pricing PATH`, `--reasoning-policy`.
- Added `load_pricing`, `resolve_price`, `estimate_cost` /
  `estimate_cost_parts`, and the `apply_pricing` post-pass.
- New `stats.cost` keys: `recorded_total`, `estimated_total`, `pricing`,
  `by_model`, `by_agent`, `by_category`, `by_phase`, `calibration`,
  `priced_messages`, `skipped_messages`.
- New `stats.cache`: `hit_ratio`, `savings_usd`.
- Messages gain `est_cost`, `est_cost_parts`, `price_matched_via`; events gain
  `est_cost_message` (message-level, never summed).
- Report section 4 compares recorded and estimated cost and lists cache,
  calibration, assumptions and unpriced models.

For the worked example with fake prices (input 3, output 15, cache-read 0.3,
cache-write 3.75 USD per 1M tokens) the unit tests pin
`$0.014475` for `as_output` and `$0.011475` for `included_in_output`.

## Phase 2 — attribution and waste

- Generation cost (output + reasoning) is split across a message's tool calls by
  tool-input size.
- Context cost (input + cache-read + cache-write) is carried by earlier tool
  outputs. The per-event share uses an O(n) suffix sum, not a messages-by-events
  loop.
- New `stats.cost_by_tool`, `stats.cost_drivers`, `stats.waste`,
  `stats.reasoning_heavy_messages`; events gain `est_cost_attributed`,
  `est_cost_gen`, `est_cost_ctx`.
- Waste is the union of loop repeats (everything after the first call in each
  loop group) and the next tool call after an error, with a `both` breakdown.
- Report section "Cost attribution (estimate)" carries the pruning/compaction
  caveat and the double-count warning.

## Phase 3 — findings

Ten deterministic rules plus `no_pricing`:

`waste_share`, `repeat_reads`, `identical_retry`, `phase_concentration`,
`reasoning_heavy`, `low_cache_hit`, `big_output_carry`, `unpriced_models`,
`calibration_drift`, `error_rate`.

Thresholds live in `FINDINGS_CONFIG`. `report.md` opens with **Key findings**
(top 10); all findings are stored in `stats.findings`. Ordering is by severity,
then estimated cost, then id and evidence indices. Titles/details are templated
from counts and indices; paths and commands are redacted and length-capped.

## Phase 4 — release and hardening

- `SCRIPT_VERSION = 1.1.0`.
- `--selftest` now writes an embedded price table and checks cost, attribution
  totals, event fields, findings and report bounds.
- Added `CHANGELOG.md`, consolidated README and `docs/PARSER_README.md`.
- Added docs-consistency, hardening/redaction, price-file failure-mode and
  recursive legacy-compatibility tests.
- Fixed an existing leak: paths in `detect_files` are now passed through
  `redact_text`, so `stats.json` and `events.jsonl` do not expose secret-shaped
  path fragments.
- `ValueError` pricing errors now print a clear message without a traceback.

## Results

Costs below use one fixed fake table for every model (input 3, output 15,
cache-read 0.3, cache-write 3.75 USD per 1M tokens). They are verification
numbers, not real provider prices.

| Metric | 2026-12-02 session (B) | 2026-12-03 session (A) |
|---|---:|---:|
| Recorded cost | $0.000000 | $0.000000 |
| Estimated cost | $4.015731 | $3.107306 |
| Cache hit ratio | 0.9700 | 0.9738 |
| Cache savings (fake prices) | $18.171648 | $15.706138 |
| Waste cost | $0.199093 | $0.007668 |
| Waste share | 4.96% | 0.25% |
| Findings | 5 | 5 |

### Findings sanity check

- **2026-12-02 session (B):** one large `read` output carries 6.5% of cost; a
  script was read seven times; two related scripts were read three times; three
  messages are reasoning-heavy; exploration is 51.9% of cost. This matches the
  visible loop groups and the 2 tool errors. Waste, error rate and cache rules
  correctly stay below threshold.
- **2026-12-03 session (A):** one large `read` output carries 8.8% of cost; two
  files were read three times; three messages are reasoning-heavy; exploration
  is 78.0% of cost. No errors and very low waste share, so no waste or error-rate
  finding — sensible.

## Verification

| Check | Result |
|---|---|
| `python3 -m unittest discover -s tests -t . -v` with samples | 90 pass |
| Same suite without sample env vars | 78 pass, 12 skip |
| `python3 parse_opencode_session.py --selftest` | pass |
| `python3 -W error parse_opencode_session.py ...` | pass |
| `python3 -m py_compile parse_opencode_session.py` | pass |
| Legacy `stats.json` / `events.jsonl` subset vs original script | pass on both sessions |
| Docs consistency (options and stats keys) | pass |
| Report line length bound (< 1000 chars) | pass |
| Secret scan of `report.md`, `timeline.md`, `stats.json`, `events.jsonl` | pass with redaction |
| `--no-redact` still preserves raw content | pass |

## Repository state

| Tag | Commit | Meaning |
|---|---|---|
| `phase-0-complete` | `efb3cdc` | Baseline and test scaffolding |
| `phase-1-complete` | `dfaaa59` | Pricing and cost estimation |
| `phase-2-complete` | `67ad7db` | Attribution and waste |
| `phase-3-complete` | `794783d` | Findings |
| `phase-4-complete` | `6bb5e1e` | Docs, hardening, 1.1.0 release |

No sample session, generated `out/` content or real `prices.json` is tracked.
`main` was not modified by this work.

## Deviations and open questions

- **Deviation:** the legacy `detect_files` path lists were not redacted; the
  Phase 4 hardening scan caught this and paths are now redacted. This only
  changes output when a path contains a secret-shaped string.
- **Open question:** the shipped price table and `prices.example.json` contain
  `null` placeholders. A real `prices.json` must be supplied to produce
  meaningful dollar estimates.
- **Open question:** sample A/B labels follow the Phase 0 assumption; this
  report uses creation dates instead so the mapping is explicit.
