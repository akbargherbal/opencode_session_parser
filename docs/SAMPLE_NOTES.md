# Sample session notes (Phase 0)

These notes contain **counts, field names and model ids only**. No message text,
paths, titles or directory names are recorded here. Sample A is the export at
`$OPENCODE_SAMPLE_A`; sample B is `$OPENCODE_SAMPLE_B`. Both were parsed with the
baseline script before any changes.

## Tokens per assistant message

| Question | Sample A | Sample B |
|---|---|---|
| Assistant messages | 57 | 73 |
| Assistant messages carrying `tokens` | 57 | 73 |
| Assistant messages with all-zero token buckets | 0 | 0 |
| Token fields present | `input`, `output`, `reasoning`, `cache.read`, `cache.write` | same |

Every assistant message has per-message tokens. `cache.write` is `0` throughout;
`cache.read` is large. The plan's per-message estimation design is viable.

## Models

| Question | Sample A | Sample B |
|---|---|---|
| Assistant messages with `model.id` | 57 / 57 | 73 / 73 |
| Distinct `model.id` | `deepseek-v4.1-flash-free` | `deepseek-v4.1-flash-free` |
| Distinct `providerID` | `opencode` | `opencode` |
| Model varies within session | no | no |

Both samples use the same single model. The pricing example file is therefore
pre-populated with `opencode/deepseek-v4.1-flash-free` (prices `null`).

## Recorded cost

| Question | Sample A | Sample B |
|---|---|---|
| Sum of recorded `cost` | 0.0 | 0.0 |
| Assistant messages with `cost > 0` | 0 / 57 | 0 / 73 |

The export records `cost: 0` everywhere, which is exactly the gap cost
estimation fills.

## Session tokens vs message tokens

| Bucket | A session | A messages | B session | B messages |
|---|---|---|---|---|
| input | 157,473 | 156,785 | 208,790 | 208,682 |
| output | 15,369 | 13,825 | 18,863 | 18,856 |
| reasoning | 45,799 | 45,630 | 74,706 | 74,635 |
| cache_read | 5,922,432 | 5,817,088 | 6,817,536 | 6,817,152 |
| cache_write | 0 | 0 | 0 | 0 |

The two views agree closely but not exactly (existing `stats["tokens"]` reports
both). Sample B also has one `compaction` message with its own tokens; it is not
an assistant message.

## Parser findings

| Metric | Sample A | Sample B |
|---|---|---|
| Messages | 59 | 76 |
| Events | 123 | 134 |
| Tool events | 68 | 81 |
| Errors | 0 | 2 |
| Loop groups | 2 | 8 |
| Retries after error | 0 | 2 |
| Phases | 3 | 3 |
| Phase names | exploration, working, final_answer | same |

`detect_loops` returns groups with fields `kind`, `tool_name`, `count`,
`event_indices`, `sample`. `kind` is `exact` or `near`; groups can overlap.

`detect_retries` returns records with fields `error_event_index`, `error_tool`,
`error`, `next_event_index`, `next_tool`, `next_status`, `next_action`.

Both detectors already expose event indices, so Phase 2 does not need to extend
their return shapes for the waste union.

## Gate check

- Per-message tokens: **present** in both samples.
- Model id: **present** in both samples.

Neither Phase 0 stop condition applies; continue to Phase 1.
