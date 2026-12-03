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
