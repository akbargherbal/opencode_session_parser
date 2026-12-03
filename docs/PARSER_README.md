# Parser reference

Detailed reference for `parse_opencode_session.py`. See [`../README.md`](../README.md)
for quick start and examples.

## CLI flags

| Flag | Default | Meaning |
|---|---|---|
| `session` | — | session export JSON file |
| `-o, --out` | `out` | output directory |
| `--max-chars` | `400` | max characters per bounded preview |
| `--probe` | off | print export structure only, write nothing |
| `--skill-dir` | none | enable skill-aware analysis for a skill directory |
| `--pricing PATH` | `prices.json` next to the script, if present | price table JSON |
| `--reasoning-policy` | value from the price file (`as_output`) | `as_output` or `included_in_output` |
| `--no-redact` | off | disable secret redaction |
| `--selftest` | off | run the built-in synthetic test |
| `--quiet` | off | suppress progress output |

Without `--pricing`, the parser looks for `prices.json` next to the script. If
neither exists, cost estimation is skipped and the report says so in one line.
A missing price file never fails a run.

## Cost estimation

Cost estimation is independent of the export's recorded `cost` field, which is
often `0`. It prices the token buckets on each **assistant message** using a
user-supplied price table.

### Price file schema

Copy [`../prices.example.json`](../prices.example.json) to `prices.json` and fill
in real prices. Prices are **USD per 1,000,000 tokens**.

```json
{
  "schema": 1,
  "updated": "2026-01-01",
  "unit": "usd_per_1m_tokens",
  "reasoning_policy": "as_output",
  "models": {
    "provider/model-id": {
      "input": 3.0,
      "output": 15.0,
      "cache_read": 0.3,
      "cache_write": 3.75
    }
  },
  "aliases": {"alternate-id": "provider/model-id"}
}
```

Rules:

- `schema` must be `1`; `unit` must be `usd_per_1m_tokens`.
- `input` and `output` are required to price a model. If either is `null`, the
  model is **unpriced**; its messages are excluded from the estimate and listed
  under `stats.cost.pricing.unpriced_models`. Unpriced is never treated as `$0`.
- A missing or `null` `cache_read` / `cache_write` falls back to the `input`
  price. Each fallback is recorded in `stats.cost.pricing.assumptions`.
- A file whose prices are all `null` still loads, is marked
  `placeholder: true`, and prints a warning.
- Malformed JSON, a wrong schema or a non-numeric price raises a clear error.

### `reasoning_policy`

| Value | Meaning |
|---|---|
| `as_output` | reasoning tokens are billed at the output rate, in addition to output tokens |
| `included_in_output` | the provider's output count already includes reasoning, so reasoning is not billed again |

`--reasoning-policy` overrides the value in the file.

### Model matching

For an assistant message with `model.id` and `model.providerID`, prices resolve
in this order:

1. exact `providerID/id` (for example `opencode/deepseek-v4.1-flash-free`)
2. exact `id`
3. `aliases`
4. the same keys with a trailing date or `-latest` suffix stripped

Otherwise the model is unpriced. The match used is stored per message as
`price_matched_via` and per model in `stats.cost.by_model`.

### Worked example

Fake prices per 1M tokens: input `3`, output `15`, cache-read `0.3`,
cache-write `3.75`. Tokens: input `1000`, output `500`, reasoning `200`,
cache-read `2000`, cache-write `100`.

| Policy | Cost |
|---|---|
| `as_output` | `$0.014475` |
| `included_in_output` | `$0.011475` |

### Output fields

Each assistant `message_record` gains:

- `est_cost` — estimated USD for the message (or `null` when unpriced)
- `est_cost_parts` — `input`, `output`, `reasoning`, `cache_read`, `cache_write`
- `price_matched_via` — how the model matched, or `unpriced`

Each event of a priced message gains `est_cost_message`. **This is the
message-level value copied onto every event of that message. Never sum it over
`events`.** Roll up from `message_records` or use the `stats.cost` totals.

`stats.cost` keeps the legacy `total` (recorded cost) and adds:

| Key | Meaning |
|---|---|
| `recorded_total` | recorded cost total, same as `total` |
| `estimated_total` | estimated cost total, `null` when no pricing was supplied |
| `pricing` | `file`, `updated`, `reasoning_policy`, `placeholder`, `unpriced_models`, `assumptions` |
| `by_model` | per model: `messages`, `tokens`, `est_cost`, `price_matched_via` |
| `by_agent` | per agent: `messages`, `est_cost` |
| `by_category` | `input`, `output`, `reasoning`, `cache_read`, `cache_write` -> `est_cost` |
| `by_phase` | estimated cost per phase, plus `unassigned` |
| `calibration` | `messages_compared`, `mean_abs_pct_drift`, `worst`, `hint` |
| `priced_messages` / `skipped_messages` | counts of priced and unpriced assistant messages |

`stats.cache` contains:

- `hit_ratio` — `cache_read / (input + cache_read + cache_write)`, `0` when the
  denominator is zero.
- `savings_usd` — cache-read tokens times the difference between the input and
  cache-read prices, summed per priced message; `null` without pricing.

### Phase assignment

The legacy `phases[].tokens` and `phases[].cost` fields count a message in every
phase that contains any of its events, so they overlap and do not sum to the
session total. Those fields are unchanged.

Estimated cost uses a different rule: each message is assigned to exactly one
phase, the phase containing the message's **first** event. Messages with no
events go to `by_phase.unassigned`. The per-phase result is
`phases[].est_cost_assigned`, deliberately named differently from the overlapping
legacy fields.

### Calibration and cache

Calibration compares recorded and estimated cost for assistant messages where
the export recorded `cost > 0` and the model is priced. It reports the number of
messages compared, the mean absolute percentage drift, and the three worst
messages by index. If drift is consistently above 15%, the report hints that the
`reasoning_policy` may be wrong.

Cache metrics live under `stats.cache` and are also printed in report section 4.

## Cost attribution and waste

Attribution answers "which tool calls cost the money, and how much was wasted on
loops and retries?". It needs a priced session; unpriced messages are skipped and
the skipped count is reported in `stats.waste.skipped_unpriced_messages`.

### Model

For each priced assistant message, the estimate is split into:

- **generation cost** — output plus reasoning tokens;
- **context cost** — input plus cache-read plus cache-write tokens, i.e. the
  context re-read for this call.

**Generation** is split across that message's tool events in proportion to each
event's tool-input size in characters (minimum weight 1). A message with no tool
events sends its generation cost to the pseudo-bucket
`(no tool: text/reasoning)`.

**Context** is carried by earlier tool outputs. Each earlier tool event `i` has
an estimated size `w_i = ceil(output_chars_i / 4)` tokens and stays in context
for later assistant messages. For message `m`, let
`W_m = max(context_tokens_m, sum of w_i over earlier events)`. Event `i` is
charged `ctx_cost(m) * w_i / W_m` for every later message `m`; the remainder goes
to `(base context)` (system prompt, user messages, reasoning, and so on).

The per-event carry uses a suffix sum: each event is charged
`w_i * sum(ctx_cost(m) / W_m for later messages m)`, maintained in one reverse
pass. The implementation is O(n), not a messages-by-events double loop.

### Heuristic caveat

Attribution is an **estimate**. Context cost can be overstated if OpenCode pruned
or compacted old tool outputs, because the model only sees what stayed in context.
The report labels the section accordingly.

### Double-count warning

Two different fields exist and must not be confused:

- `events[].est_cost_message` — the **message-level** estimate copied onto every
  event of that message. Summing it over events multiplies the cost. Never sum it.
- `events[].est_cost_attributed` — the **event-level** share from attribution.
  Summed over tool events it equals the real-tool totals in `cost_by_tool`; it
  does **not** include the two pseudo-buckets or base context.
- `events[].est_cost_gen` / `events[].est_cost_ctx` — the generation and context
  components of `est_cost_attributed`, kept for the findings rules.

Roll up from `message_records`, `stats.cost`, or `stats.cost_by_tool`, never from
`est_cost_message`.

### New `stats.json` keys

| Key | Meaning |
|---|---|
| `cost_by_tool` | per tool name: `calls`, `gen_cost`, `ctx_cost`, `total`, `share_of_session`; includes `(no tool: text/reasoning)` and `(base context)` |
| `cost_drivers` | top 10 tool events by attributed cost: `event_index`, `tool_name`, `output_chars`, `gen_cost`, `ctx_cost`, `total`, redacted `preview` |
| `waste` | `event_count`, `attributed_cost`, `share_of_session`, `event_indices`, plus `loops`, `retries` and `both` breakdowns and `skipped_unpriced_messages` |
| `reasoning_heavy_messages` | assistant messages where reasoning is at least 80% of generation tokens, reasoning is at least 2,000 tokens, and visible text plus tool input is under 400 chars |

Waste is the union of:

- repeated calls inside loop groups: for every group from `detect_loops`, all
  event indices except that group's first call;
- the next tool call after an error, from `detect_retries`.

The retry heuristic takes the next tool call after a failed one whether or not it
is really a retry. Loop and retry sets may overlap; the union is counted once and
the `both` breakdown reports the overlap.

## Findings

`build_findings(stats, events, message_records)` turns the numbers into a short,
prioritised, plain-English list. Each rule is a small pure function; thresholds
live in `FINDINGS_CONFIG` at the top of the script. Findings are stored in
`stats.findings`; `report.md` shows the top 10 at the very top under
**Key findings**.

Finding shape:

```json
{
  "id": "waste_share",
  "severity": "medium",
  "title": "Estimated spend lost to loops and retries",
  "detail": "12.3% of estimated cost was attributed to repeated calls...",
  "evidence": {"event_indices": [14, 22], "message_indices": []},
  "est_cost_usd": 0.42
}
```

| id | Triggers when | Severity |
|---|---|---|
| `waste_share` | waste share of estimated cost is at least `0.10` (high at `0.25`) | medium/high |
| `repeat_reads` | the same file is read at least `3` times | medium |
| `identical_retry` | an error is followed by an identical command, at least `2` times | medium |
| `phase_concentration` | one phase accounts for more than `0.5` of estimated cost | info |
| `reasoning_heavy` | reasoning share of output plus reasoning is at least `0.6`, or any reasoning-heavy messages exist | low |
| `low_cache_hit` | cache hit ratio below `0.30` over at least `10` assistant messages | medium |
| `big_output_carry` | a single tool output's carry cost is at least `0.05` of session cost | medium |
| `unpriced_models` | any model was unpriced | high |
| `calibration_drift` | mean absolute drift between recorded and estimated is above `0.15` | medium |
| `error_rate` | tool error rate is at least `0.2` over at least `10` tool calls | medium |

Without pricing, cost-dependent rules are skipped and one `info` finding,
`no_pricing`, says so.

Ordering is deterministic: severity (`high`, `medium`, `low`, `info`), then
estimated cost descending, then `id`, then evidence indices. Titles and details
are templated from counts, indices, tool names and numbers. Paths and commands
pass through `one_line` and `redact_text` and are length-capped; raw message text
is never included. Every evidence index points at an existing message or event.


