# Implementation Plan: Cost Estimation, Waste Attribution and Findings for `parse_opencode_session.py`

**Audience:** an AI coding agent working in the repo that contains `parse_opencode_session.py`.
**Goal:** add three features to the parser, with tests, without breaking existing behaviour.

| # | Feature | One-line description |
|---|---------|----------------------|
| 1 | Cost estimation | Estimate session cost from a user-supplied price table, even when the export's recorded `cost` is 0 |
| 2 | Waste attribution | Attribute cost to tools and tool calls, and quantify spend lost to loops and retries |
| 3 | Findings | A short, plain-English "what went wrong / what to fix" section at the top of `report.md` |

Sample sessions are referred to below as sample A and sample B. Their paths are supplied in the opening prompt and must be exported as the environment variables `OPENCODE_SAMPLE_A` and `OPENCODE_SAMPLE_B`.

---

## Housekeeping: continuous execution and GitHub checkpoints (read first)

### Work continuously

Work through the phases **continuously and in order, without waiting for approval between phases**, until Phase 4 is complete. Stop early **only** if (a) the user tells you to pause, or (b) a stop condition in this plan is hit (the Phase 0 gate, or any contradiction between a sample session and the plan's assumptions). Before stopping for either reason, commit and push your work-in-progress and update the progress log (below) so nothing is lost.

### Why checkpoints matter

A single agent session can run out of tokens or context mid-plan. Every phase therefore ends with a **pushed checkpoint** that a fresh session can resume from. A phase is **not done** until its checkpoint is on GitHub.

### Repository facts (verified)

| Item | Value |
|------|-------|
| Remote | `https://github.com/akbargherbal/opencode_session_parser.git` |
| Existing branch | `main`, one commit (`9a0909e Initial Commit`) |
| Existing files | `parse_opencode_session.py`, `README.md`, `.gitignore` (no `docs/`, no `tests/`) |
| Baseline script fingerprint | SHA-256 `292368291629b22f16fde62b2ab28154e8029ee8ccba03c0497a27fa2e086e41` (2,322 lines, 95,449 bytes) |

Before changing anything, confirm that `sha256sum parse_opencode_session.py` matches the fingerprint above. If it does not, stop and report: the script has changed since this plan was written.

### Repository setup (do this before Phase 0 task 1)

1. Get a working checkout: clone the remote, or use the existing checkout if you are already inside it. Then create and switch to the work branch **`cost-analysis`** from `main`.
2. Copy this plan into the repo as `docs/COST_ANALYSIS_PLAN.md` and commit it first. A resumed session needs to find it there.
3. Extend `.gitignore` (keep the existing entries) with: `out/`, `prices.json`, `*.session.json`, and `local_workspace/`. The last one is already ignored, so skip it if present. Sample sessions, scratch outputs and the user's real price file must never be committed.
4. Create `docs/PROGRESS.md` (Markdown), the **progress log**, with one row per phase: status (`not started` / `in progress` / `done`), date, commit SHA, tag, test counts, and one line of notes. Update it at the end of every phase and whenever you stop.

### Checkpoint procedure (end of every phase)

1. Run the full test suite (`python3 -m unittest discover -s tests -t . -v`, run from the repo root) with the sample env vars set, plus `python3 parse_opencode_session.py --selftest`. **Do not tag a phase as done if anything fails.**
2. Review `git status` and `git diff --cached --stat`. Confirm that **no sample session, no generated `out/` content and no real price file is staged**.
3. Update `docs/PROGRESS.md`, then commit with the message `phase N: <summary>`.
4. Push the branch: `git push -u origin cost-analysis`.
5. Create and push a tag: `phase-N-complete` (for example `git tag phase-1-complete && git push origin phase-1-complete`).
6. Verify the push landed: `git ls-remote origin cost-analysis` returns the SHA of your local `HEAD`.
7. Continue straight on to the next phase.

**Also push after any substantial sub-step** inside the larger phases (for example the code in 1.2, then the tests in 1.4), using commit messages prefixed `wip:`. These are insurance only: they carry no tag, and a phase is still not done until the procedure above has passed.

### Git rules

- **Push only to `cost-analysis`** and to `phase-*` tags. Never push to `main`, never force-push, never rewrite history. The user will review and merge.
- **Authentication:** the user is already authenticated through the `GH_TOKEN` environment variable. Use whatever credential setup is already in place (for example the `gh` CLI or a credential helper). **Never print, echo, log or commit the token, and never embed it in a remote URL or in `.git/config`.** Check access early with `git ls-remote origin`. If auth fails, stop, report it, and wait; do not look for workarounds.
- Commit in small, logical steps. Keep messages short and factual.

### Resuming after an interrupted session

A new session continues from the checkpoint, it does not restart: check out `cost-analysis`, read `docs/PROGRESS.md` and `git log --oneline`, run the test suite to confirm the state is green, then continue at the first phase not marked `done` (re-doing any half-finished sub-step from its last `wip:` commit).

---

## Ground rules (apply to every phase)

1. **Standard library only.** No new dependencies. Tests use `unittest`.
2. **Additive changes.** Existing keys in `stats.json`, existing columns in `events.jsonl`, and existing `report.md` sections must keep their names and meanings. New data goes in new keys or new sections. Bump `SCRIPT_VERSION` once, in Phase 4.
3. **Never print or store whole messages or tool outputs.** Keep the existing truncation (`truncate`, `one_line`) and redaction (`redact_text`) on every new string that can contain session content. Prefer indices and counts over text.
4. **Schema tolerance.** The parser deliberately tolerates missing or odd fields (see `get_any`, `normalize_tokens`, the `unrecognized` event type). New code must not crash on a message with no `tokens`, no `model`, or no `time`.
5. **Do not invent prices.** Never hardcode real-world prices in the script. The shipped price file has `null` placeholders. Test fixtures use round fake numbers.
6. **Do not copy the sample sessions into the repo.** They may contain secrets or private content. Tests read them from the paths given by environment variables (`OPENCODE_SAMPLE_A`, `OPENCODE_SAMPLE_B`) and **skip with a clear message if unset**. Anything derived from them that gets committed must be numbers and structure only (no text).
7. **Beware the double-counting trap.** In `parse_session`, the per-message token fields are copied onto *every event* of that message (the `common` dict). **Never sum tokens or cost over `events`.** Always roll up from `message_records`. New per-event cost fields must be explicitly named so they cannot be confused with message-level ones (see Phase 2).
8. **Work in order, continuously.** Finish each phase, then follow the checkpoint procedure in the Housekeeping section (tests, commit, push, tag, progress log) and move straight on to the next one. Do not wait for approval between phases.
9. **Stop and report instead of guessing** if a sample session contradicts an assumption in this plan (see the gate in Phase 0). Push work-in-progress and update `docs/PROGRESS.md` before stopping.
10. **Docs travel with the code.** Each phase updates the documentation for what it adds, **in the same checkpoint**, so the pushed branch is never ahead of its docs. Phase 4 consolidates and verifies; it is not where documentation starts.

    | Phase | Docs to update in that phase |
    |-------|------------------------------|
    | 0 | `README.md`: a short "Running the tests" section (env vars and the `unittest` command) |
    | 1 | `README.md`: new flags (`--pricing`, `--reasoning-policy`) with an example, a pointer to `prices.example.json`. `docs/PARSER_README.md` (**create it now if it does not exist**): "Cost estimation" section covering the price file schema, `reasoning_policy`, matching rules, calibration, cache metrics, and the new `stats["cost"]` / `stats["cache"]` fields |
    | 2 | `docs/PARSER_README.md`: "Cost attribution and waste" section covering the model, the heuristic caveat, the double-count warning, and the new `stats.json` keys and `events.jsonl` fields (`est_cost_message` vs `est_cost_attributed`) |
    | 3 | `docs/PARSER_README.md`: "Findings" section with the rules and thresholds table. `README.md`: update the **Outputs table and the description of `report.md` and `stats.json`**, which will otherwise be stale |
    | 4 | Consolidate, proofread, add `CHANGELOG.md`, and run the verification checks in Phase 4 |

    Also fix any README text that a phase makes untrue (for example "report answering seven analysis questions"), not just add new text.

---

## Phase 0: Orientation, baseline and test scaffolding

**Purpose:** understand the code and the data, lock in current behaviour, and build the test harness. No functional changes.

### Tasks

**Before task 1:** complete the repository setup in the Housekeeping section (branch, plan copied into `docs/`, `.gitignore`, progress log, fingerprint check, `git ls-remote` auth check).

1. **Read the script.** Focus on: `normalize_tokens`, `parse_session` (how `message_records` and `events` are built), `detect_loops`, `detect_retries`, `detect_large_outputs`, `phase_stats`, `build_stats`, `build_report`, `run`, `make_selftest_export`, `selftest`, `main`. Note the return shapes of each `detect_*` function. You will need to know whether they include event indices.
2. **Probe the samples.** Run `python3 parse_opencode_session.py "$OPENCODE_SAMPLE_A" --probe` and the same for `"$OPENCODE_SAMPLE_B"`.
3. **Run the baseline.** Run the script normally on both samples into scratch directories outside the repo (for example `/tmp/baseline_a`). Also run `--selftest`. Both must pass before you change anything.
4. **Answer these questions about the samples** and write the answers to `docs/SAMPLE_NOTES.md` (Markdown; counts, field names and model ids only. No message text, file paths, session titles or directories):
   - Do assistant messages carry `tokens` (input, output, reasoning, cache read, cache write)? Are any all-zero?
   - Is `model.id` present on assistant messages? What distinct `model.id` and `providerID` values appear? Do they vary within a session?
   - Is the recorded `cost` nonzero anywhere? On what fraction of assistant messages?
   - Do session-level `info.tokens` and the sum of message tokens agree? (Existing stats already compare them.)
   - How many tool events, loop groups, retries-after-error and phases does the parser find?
   - What do the outputs of `detect_loops` and `detect_retries` contain (field names)?
5. **Create the test scaffolding:**
   ```
   tests/
     __init__.py
     fixtures.py          # synthetic session builders (see below)
     helpers.py           # repo-root sys.path setup, run_cli(), baseline_script()
     oracle.py            # independent raw-JSON calculators used to cross-check the parser
     sample_expectations.json   # numbers only, generated from the samples (see below)
     test_baseline.py
   ```
   - `fixtures.py` provides small builders that mirror the shapes used by `make_selftest_export`: `assistant_msg(id, model_id, tokens, cost=0, parts=(), created=None, completed=None, agent="build")`, `tool_part(name, input, output_chars, status="completed", created=None, completed=None)`, `reasoning_part(text)`, `text_part(text)`, `build_export(messages, info=None)`. Verify the shapes against the real samples and adjust if they differ.
   - `helpers.py` makes tests independent of the working directory: it puts the repo root (found via `Path(__file__).parents[1]`) on `sys.path`, provides `run_cli(args)` (runs the script as a subprocess), and provides `baseline_script()`, which extracts the **original** script with `git show 9a0909e:parse_opencode_session.py` into a temp directory. Tests that need it (Phase 2 performance, Phase 4 compatibility) must skip cleanly if git or that commit is unavailable. Never rely on baseline output files kept in `/tmp`: a resumed session will not have them.
   - `oracle.py` contains minimal, deliberately simple functions that read the raw export JSON directly (not the parser's internals): total tokens per bucket, per-model token totals, recorded cost total, message count. They exist so that later tests can say "the parser's number equals an independently computed number".
   - `sample_expectations.json` holds, per sample: message count, event count, token totals per bucket, recorded cost total, distinct model ids, loop-group count, retry count, phase count. **Numbers and model ids only.** Generate it with a small helper script (`tests/make_expectations.py`) that you also commit, so the user can regenerate it for other samples.
   - `test_baseline.py` asserts: both samples (if env vars set) still produce the expectations above; `--selftest` passes; the output files exist.
6. **Document how to run tests** in a short "Running the tests" section of `README.md`, and in a comment at the top of `tests/__init__.py`:
   ```bash
   export OPENCODE_SAMPLE_A=/path/to/sample_a.json
   export OPENCODE_SAMPLE_B=/path/to/sample_b.json
   python3 -m unittest discover -s tests -t . -v
   ```

### Gate: stop and report if any of these is true

- Assistant messages have **no per-message tokens** in either sample (only session-level). The plan then needs a fallback design (session-level estimation only), so report back before continuing.
- There is **no model id** anywhere. Pricing per model is impossible without a user-supplied default, so report before continuing.

### Done when

- Baseline run and `--selftest` pass; `docs/SAMPLE_NOTES.md` exists and answers every question above; `tests/` runs green with the samples set and green (with skips) without them; README has the test instructions. Checkpoint pushed and tagged `phase-0-complete`.

---

## Phase 1: Pricing model and cost estimation

**Purpose:** compute an estimated cost per assistant message and roll it up, independent of the recorded `cost` field.

### 1.1 Price file

Create `prices.example.json` in the repo root (the user copies it to `prices.json` and fills it in):

```json
{
  "schema": 1,
  "updated": "YYYY-MM-DD",
  "unit": "usd_per_1m_tokens",
  "reasoning_policy": "as_output",
  "models": {
    "provider/model-id": {"input": null, "output": null, "cache_read": null, "cache_write": null}
  },
  "aliases": {"alternate-id": "provider/model-id"}
}
```

- Pre-populate the `models` keys with the **actual distinct model ids found in the samples** (from Phase 0), all prices `null`.
- `null` input or output means **unpriced** (never treated as 0).
- A missing or `null` `cache_read` / `cache_write` falls back to the `input` price and the fallback is recorded in an `assumptions` list in the output.
- `reasoning_policy`:
  - `as_output`: reasoning tokens are billed at the output rate in addition to output tokens.
  - `included_in_output`: the provider's output count already includes reasoning, so reasoning tokens are **not** billed again.
  - Allow `--reasoning-policy` on the CLI to override the file.

### 1.2 Code

Add (names are suggestions; keep them cohesive and small):

- `load_pricing(path) -> dict`: validate `schema`, `unit`, types; raise a clear error on malformed files. Warn (do not fail) when every price is `null` ("pricing file is still a placeholder").
- `resolve_price(pricing, model) -> tuple[dict | None, str]`: returns `(price, matched_via)`. Resolution order: exact `providerID/id`, exact `id`, `aliases`, `id` with a trailing date or `-latest` suffix stripped, else `(None, "unpriced")`.
- `estimate_cost(tokens, price, reasoning_policy) -> float`: USD, unrounded.
- Implement pricing as a **post-pass**, `apply_pricing(message_records, events, pricing, policy)`, called from `run()` after `parse_session`, rather than threading pricing through `parse_session` (smaller diff, no signature change). It gives each assistant `message_record` the fields `est_cost`, `est_cost_parts` (input, output, reasoning, cache_read, cache_write) and `price_matched_via`, and gives each event of that message the message-level value under the name `est_cost_message` (documented as *message-level, do not sum*).
- Extend `build_stats` with new keys. **Keep `stats["cost"]["total"]` meaning "recorded total"** and add:

```
stats["cost"]["recorded_total"]         # same as "total", explicit name
stats["cost"]["estimated_total"]        # null when no pricing supplied
stats["cost"]["pricing"]                # {file, updated, reasoning_policy, placeholder, unpriced_models, assumptions}
stats["cost"]["by_model"]               # {model_id: {messages, tokens, est_cost}}
stats["cost"]["by_agent"]
stats["cost"]["by_category"]            # input / output / reasoning / cache_read / cache_write -> est_cost
stats["cost"]["by_phase"]               # keyed by phase name, plus an "unassigned" bucket (see phase rule below)
stats["cost"]["calibration"]            # see below
stats["cache"]                          # {hit_ratio, savings_usd}
```

- **Phase assignment rule (important):** the existing `phase_stats` counts a message in *every* phase that contains any of its events, so its `tokens` and `cost` fields overlap between phases and do not sum to the session total. **Do not change those fields** (additive rule). For estimated cost, assign each message to **exactly one** phase: the phase containing the message's *first* event (`message_records[i]["event_indices"][0]`). Messages with no events go to an `unassigned` bucket. Add the result to each `phases[]` entry as `est_cost_assigned` (a new name on purpose, so it is not confused with the overlapping fields beside it) and use the same rule for `by_phase`. Document the difference in the docs.
- **Calibration:** for assistant messages where recorded `cost > 0` and the model is priced, compare recorded vs estimated. Report `messages_compared`, `mean_abs_pct_drift`, and the 3 worst messages (by index, not content). If drift is consistently large, the report should hint that `reasoning_policy` may be wrong.
- **Cache metrics:** `hit_ratio = cache_read / (input + cache_read + cache_write)` (guard divide-by-zero). `savings_usd = cache_read_tokens * (input_price - cache_read_price) / 1e6`, summed per message with that message's price, only for priced messages.
- **CLI:** `--pricing PATH` and `--reasoning-policy {as_output,included_in_output}`. If `--pricing` is not given, use `prices.json` next to the script if it exists; otherwise estimation is skipped and the report says so in one line. Never fail the run because pricing is absent.
- **Report:** extend section "4. Token and cost accounting" with a recorded vs estimated table, by-model and by-category tables, the cache metrics, the calibration line, and the list of unpriced models. Keep every table row bounded.

### 1.3 Worked example (use it as a unit test)

Fixture prices (fake, USD per 1M tokens): input `3`, output `15`, cache_read `0.3`, cache_write `3.75`.
Tokens: input `1000`, output `500`, reasoning `200`, cache_read `2000`, cache_write `100`.

| Policy | Calculation (per 1M) | Result |
|--------|----------------------|--------|
| `as_output` | 1000×3 + (500+200)×15 + 2000×0.3 + 100×3.75 = 3000 + 10500 + 600 + 375 = 14475 | **$0.014475** |
| `included_in_output` | 1000×3 + 500×15 + 2000×0.3 + 100×3.75 = 3000 + 7500 + 600 + 375 = 11475 | **$0.011475** |

### 1.4 Tests (`tests/test_pricing.py`, `tests/test_cost_rollups.py`)

Add `tests/data/prices_test.json` with the fake prices above plus a second model and an alias.

**Unit tests (synthetic, always run):**
- The two worked-example values above (use `assertAlmostEqual(places=9)`).
- Zero tokens gives `0.0`. Missing `cache_*` prices fall back to the input price and record an assumption.
- `resolve_price`: exact id, provider-qualified id, alias, date-suffix stripping, and unknown model gives `(None, "unpriced")`.
- Unpriced model: the message is excluded from `estimated_total`, listed in `unpriced_models`, and **not** counted as $0.
- `null` input/output price is treated as unpriced.
- Malformed price file (wrong `schema`, non-numeric price, bad JSON) gives a clear error, not a traceback from deep inside.
- Placeholder file (all `null`) runs successfully and sets `placeholder: true`.
- No pricing supplied: run succeeds, `estimated_total` is `null`, report contains the one-line notice.
- Mixed-model session: two models with different prices, expected total computed by hand.
- Message with missing `tokens` or `model`: no crash, contributes 0 or unpriced respectively.
- Calibration: build a message whose recorded cost equals the estimate (drift 0) and one that differs by a known percentage; assert the reported drift.
- Cache metrics: hand-computed `hit_ratio` and `savings_usd` on a 2-message fixture; divide-by-zero case (all tokens 0).
- **Double-count guard:** a message with 3 tool parts must contribute its cost **once** to `estimated_total`.

**Invariant tests (synthetic and samples):**
- `sum(by_model.est_cost) == sum(by_agent.est_cost) == sum(by_category.est_cost) == sum(by_phase.est_cost) + unassigned == estimated_total` (tolerance `1e-9`, only over priced messages), and `sum(phases[].est_cost_assigned) + unassigned == estimated_total`.
- **Overlap fixture:** a message whose events straddle a phase boundary is counted in exactly one phase's `est_cost_assigned` (while the legacy `tokens` field still overlaps, unchanged).
- **Oracle cross-check:** `estimated_total` equals the cost recomputed from raw JSON via `tests/oracle.py` plus the same price file.
- `stats["cost"]["total"]` and all legacy keys are unchanged vs `sample_expectations.json`.

**Sample tests (skip if env var unset):**
- With a test price file that lists the sample's real model ids with fake round prices: run succeeds, `estimated_total > 0` (if tokens > 0), and all invariants hold.
- Without any price file: legacy outputs identical to Phase 0 expectations.

### Done when

- All Phase 1 tests pass; the baseline tests still pass; `report.md` for both samples shows the new section sensibly; no output line is longer than 1,000 characters; README and `docs/PARSER_README.md` updated per ground rule 10. Checkpoint pushed and tagged `phase-1-complete`.

---

## Phase 2: Cost attribution and waste

**Purpose:** answer "which tool calls cost the money, and how much was wasted on loops and retries?" Requires Phase 1 (priced messages). If a message is unpriced, skip it and report the skipped count.

### 2.1 Attribution model (implement exactly this so results are explainable and sum-preserving)

For each priced **assistant message** `m`, split its estimated cost into two parts:

- `gen_cost(m)` = cost of output + reasoning tokens (generation).
- `ctx_cost(m)` = cost of input + cache_read + cache_write tokens (the context re-read for this call).

**Generation cost:**
- If `m` has tool events: split `gen_cost(m)` among them proportionally to each event's tool-input size in characters (minimum weight 1).
- Otherwise it goes to the pseudo-bucket `(no tool: text/reasoning)`.

**Context cost:**
- `ctx_tokens(m) = input + cache_read + cache_write`.
- Each tool event `i` in an **earlier** message has an estimated size `w_i = ceil(output_chars_i / CHARS_PER_TOKEN)` (module constant, `CHARS_PER_TOKEN = 4`) and remains "in context" for all later assistant messages.
- Let `W_m = max(ctx_tokens(m), sum of w_i over events from earlier messages)`.
- Event `i` is charged `ctx_cost(m) * w_i / W_m` for every later message `m`. The remainder goes to the pseudo-bucket `(base context)` (system prompt, user messages, reasoning, and so on).
- Because `W_m` depends only on a prefix sum, compute per-event shares with **a suffix-sum technique in O(n)**, not an O(messages × events) double loop. Add a comment explaining the technique.

**Invariant (must hold and be tested):** summed over all tool events plus the two pseudo-buckets, attributed cost equals `estimated_total` (over priced messages) within `1e-9`.

State the heuristics clearly in the docs: attribution is an **estimate**. It can overstate context cost if OpenCode pruned or compacted old tool outputs, because the model only sees what stayed in context. Label it that way in the report.

### 2.2 Outputs

Add to `stats.json` (new keys) and to `report.md` (new section "Cost attribution"):

- `cost_by_tool`: for each tool name: calls, `gen_cost`, `ctx_cost`, `total`, `share_of_session`, plus the two pseudo-buckets.
- `cost_drivers`: top 10 tool events by total attributed cost: `event_index`, `tool_name`, `output_chars`, `gen_cost`, `ctx_cost`, `total`, and a `one_line`, redacted preview of the command or path (reuse `one_line` and `redact_text`).
- `waste`: the attributed total of the **union** of event indices that are
  - repeated calls inside loop groups: for every group from `detect_loops` (exact and near groups can overlap), take `event_indices[1:]`, meaning everything except that group's first call, and union the results across groups; and
  - the next tool call after an error (from `detect_retries`). This is the parser's heuristic: it takes the next tool call after a failed one, whether or not it is really a retry. The docs must say so.

  Report `event_count`, `attributed_cost`, `share_of_session`, and the breakdown `loops` vs `retries` (events in both counted once, listed under `both`). If `detect_loops` or `detect_retries` do not return event indices, extend them **additively** to include them.
- `reasoning_heavy_messages`: assistant messages where reasoning share of generation tokens is at least `0.8`, reasoning tokens are at least `2000`, and visible text plus tool-input chars are under `400`. Constants at module top. Report indices, token counts and cost, no content.

Add to each tool-call event in `events.jsonl` the field `est_cost_attributed` (event-level, **does** sum to the session total together with the pseudo-bucket totals in stats; document this next to `est_cost_message`).

### 2.3 Tests (`tests/test_attribution.py`)

**Hand-computed synthetic fixtures (always run):**
1. *Single message, two tools:* tokens and prices chosen so `gen_cost` is a round number. Tool inputs 100 and 300 chars give a 25% / 75% split. Assert exact attributed values.
2. *Context carry:* message 1 calls `read` with 4,000 chars of output (w = 1,000 tokens). Message 2 has `ctx_tokens = 5,000`. Expected: the `read` event is charged `ctx_cost(2) * 1000/5000`, and `(base context)` gets the rest. Add message 3 and assert the charge accumulates across messages.
3. *Cap case:* tool outputs larger than `ctx_tokens`; assert shares scale down, `(base context)` is 0, and the sum is preserved.
4. *No-tool message:* all its cost lands in `(no tool: text/reasoning)`.
5. *Unpriced message in the middle:* skipped and counted; the invariant still holds over the priced ones.
6. *Loop fixture:* the same `bash` command run 4 times: 3 repeats are waste, the first is not. *Retry fixture:* error followed by a different call: the next call is counted as retry waste. *Overlap fixture:* an event that is both a loop repeat and a retry is counted once.
7. *Reasoning-heavy fixture:* one message above the thresholds and one just below; only the first is flagged.
8. *Empty and degenerate sessions:* no tool calls, no messages, a single message, and a message with zero context tokens while earlier tool outputs exist (guard the division by `W_m` when it is 0). No crash, sensible zeros.

**Invariants (synthetic and samples):**
- Sum of attributed cost (tools + both pseudo-buckets) equals `estimated_total` within `1e-9`.
- `waste.attributed_cost <= estimated_total` and `waste.share_of_session` is in `[0, 1]`.
- `cost_by_tool` totals equal the sum of its events' `est_cost_attributed`.
- Every `event_index` in `cost_drivers` and in waste exists in `events.jsonl`.
- No attributed value is negative or NaN.

**Performance test (samples, skipped if unset):** run the original script (`baseline_script()`) and the new script on the larger sample in the same test, and require the new run to take at most 2x as long. Also include a synthetic 5,000-message and 20,000-tool-event fixture that must finish in a few seconds (this catches an accidental O(n²) implementation).

### Done when

- All tests pass; the invariant holds on both samples; the report section reads clearly and carries the "estimate" caveat; docs updated per ground rule 10. Checkpoint pushed and tagged `phase-2-complete`.

---

## Phase 3: Findings (plain-English summary)

**Purpose:** turn the numbers into a short prioritised list at the top of `report.md`.

### 3.1 Design

- Add `build_findings(stats, events, message_records) -> list[dict]` as a thin runner over small, pure **rule functions** (one per rule), each returning zero or more findings.
- Finding shape: `{"id": "...", "severity": "high|medium|low|info", "title": "...", "detail": "...", "evidence": {"event_indices": [...], "message_indices": [...]}, "est_cost_usd": float | null}`.
- Thresholds live in one dict, `FINDINGS_CONFIG`, at module top (never inline magic numbers).
- Output is deterministic: sort by severity, then `est_cost_usd` descending, then `id`. Show at most 10 in the report, but store all in `stats["findings"]`.
- `title` and `detail` are templated from counts, indices, tool names and numbers. If a path or command appears, pass it through `one_line` + `redact_text` and cap its length. No raw message text.

### 3.2 Rules

| id | Triggers when | Severity |
|----|---------------|----------|
| `waste_share` | waste share of estimated cost is at least `0.10` (high at `0.25`) | medium/high |
| `repeat_reads` | the same file is read at least `3` times | medium |
| `identical_retry` | an error is followed by an identical command, at least `2` times | medium |
| `phase_concentration` | one phase accounts for more than `0.5` of estimated cost (use `est_cost_assigned`) | info |
| `reasoning_heavy` | reasoning share of output tokens is at least `0.6`, or any reasoning-heavy messages exist | low |
| `low_cache_hit` | cache hit ratio below `0.30` over at least `10` assistant messages | medium |
| `big_output_carry` | a single tool output's carry cost is at least `0.05` of session cost | medium |
| `unpriced_models` | any model was unpriced | high (it makes the estimate incomplete) |
| `calibration_drift` | mean absolute drift between recorded and estimated is above `0.15` | medium |
| `error_rate` | tool error rate is at least `0.2` over at least `10` tool calls | medium |

Skip rules that depend on pricing when no pricing was supplied, and add one `info` finding: "No pricing supplied; cost-based findings skipped."

### 3.3 Report

Insert a section at the very top of `report.md`, before the existing numbered sections: **"Key findings"**, a short list (severity, title, detail, estimated cost, evidence pointers like "events 14, 22, 31"). If there are none, say so in one line.

### 3.4 Tests (`tests/test_findings.py`)

- **One positive fixture per rule**, built with `tests/fixtures.py`, asserting exactly that rule fires with correct `evidence` indices and a hand-computable `est_cost_usd` where applicable.
- **Boundary tests** for at least three rules (just below and exactly at the threshold) to pin `>=` vs `>` semantics.
- **Negative fixture:** a clean, small session triggers no findings other than possible `info` ones.
- **Determinism:** running twice gives identical ordering; shuffling the order of equal-severity inputs does not change output.
- **Config override:** changing a threshold in `FINDINGS_CONFIG` changes behaviour (use `unittest.mock.patch.dict`).
- **Evidence integrity (samples and synthetic):** every index in `evidence` exists; no finding text exceeds 400 characters; no finding contains a string matching the script's `_SECRET_PATTERNS` (feed a fixture whose command contains a fake `sk-...` key and assert it is redacted in the finding).
- **Samples (skipped if unset):** `build_findings` runs without exceptions; every finding has a known `id` and valid severity; the findings section appears at the top of `report.md`; report line-length bound holds.

### Done when

- All tests pass; reading the findings for each sample, a human would agree they are accurate (include your own one-paragraph sanity check of each sample's findings in your phase report, noting any that look wrong or noisy and how you tuned thresholds); docs updated per ground rule 10, including the README Outputs table. Checkpoint pushed and tagged `phase-3-complete`.

---

## Phase 4: Documentation, hardening and release

### Tasks

1. **Docs consolidation and verification** (Markdown). Documentation was written phase by phase (ground rule 10); now make it complete and accurate:
   - Proofread `README.md` and `docs/PARSER_README.md` end to end for consistency, stale statements and broken links. The script's docstring references `docs/PARSER_README.md`, so make sure that path is correct and the file covers: all CLI flags, price file schema and `reasoning_policy`, the cost and attribution method (with the heuristic caveat and the double-count warning), the findings rules and thresholds table, all new `stats.json` and `events.jsonl` fields, and how to run tests.
   - Confirm `README.md` has the updated Quick start (new flags), Outputs table and descriptions of `report.md` / `stats.json`, plus a link to `docs/PARSER_README.md`.
   - Add `CHANGELOG.md` with a `1.1.0` entry listing every user-visible addition.
   - **Run every command shown in the docs** against a sample (or the synthetic fixture) and confirm it works as written.
   - Add a small **docs-consistency test**: every long option listed by `--help` appears in `README.md` or `docs/PARSER_README.md`, and every top-level `stats.json` key introduced by this plan is mentioned in `docs/PARSER_README.md`.
2. **Version:** set `SCRIPT_VERSION = "1.1.0"`. Assert it appears in `stats.json`.
3. **Self-test:** extend `--selftest` and `make_selftest_export` with a tiny embedded price table and cost, attribution and findings checks, so the single-file self-test remains meaningful without the `tests/` folder.
4. **CLI help:** make sure `--help` documents every new flag with an example.
5. **Hardening checks** (add as tests where practical):
   - Run on both samples with `--no-redact` and with redaction; confirm new outputs still honour the flag.
   - Scan every generated artifact (`report.md`, `timeline.md`, `stats.json`, `events.jsonl`) for the secret patterns; none may appear.
   - No line in `report.md` exceeds 1,000 characters.
   - Run with `-W error` to surface warnings and `python3 -m py_compile` on the script.
   - Run with a missing, empty, malformed and placeholder price file; each must behave as specified in Phase 1.
6. **Legacy-compatibility test:** run the **original** script (`baseline_script()`) and the new script on each sample, then assert a recursive **subset** relationship: every key path present in the original `stats.json` exists in the new one with an equal value, where dicts may gain new keys, and list-of-dict entries (for example `phases[]`) are compared element by element with the same subset rule. Ignore only `parser_version` and `generated_at` (verified as the only run-dependent fields). Apply the same subset rule to the columns of `events.jsonl`, line by line. Skip with a clear message if `baseline_script()` is unavailable.

### Done when

- Full suite is green with and without samples; docs updated; `--selftest` passes; the final checkpoint is pushed and tagged `phase-4-complete`; `docs/PROGRESS.md` shows every phase `done`; docs verified (including the docs-consistency test); the final summary is written (see Phase reports).

---

## Out of scope (do not implement unless asked)

Context-growth charts and compaction detection, batch and directory mode, `--compare` between sessions, CSV/SQLite export, wall-time breakdown (model vs tool vs idle), CI gating flags (`--max-cost`), HTML report with SVG charts, and splitting the script into a package. Note any that your work makes easier in the final report, but do not start them.

## Phase reports

You do not pause for feedback, but you do write a short report at the end of every phase. Put it in the `docs/PROGRESS.md` row/notes for that phase (so it is pushed with the checkpoint) and print it in your session output. Keep it short:

1. **What changed:** files and functions.
2. **Tests:** how many added, how many pass, anything skipped and why.
3. **Sample results:** key numbers for each sample (estimated total, recorded total, waste share, number of findings). Numbers only.
4. **Surprises or deviations** from this plan, and any decision you made that the plan did not cover.
5. **Open questions** for the user (collect them; do not block on them unless a stop condition applies).

After Phase 4, finish with a single consolidated summary covering all phases, the final tag, and the branch ready for the user to review and merge.

If a stop condition is hit, report immediately instead of continuing.
