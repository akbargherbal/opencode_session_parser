# OpenCode session parser

A reusable, schema-tolerant parser for exported OpenCode chat sessions. It turns
one session JSON export into bounded, inspectable artifacts: a timeline, a
machine-readable event stream, summary statistics, a generic report, and full
copies of selected important artifacts.

- Python 3.10+
- Standard library only (no `pip install`)
- Never prints a whole session; long values are truncated in summaries
- Optional skill-aware analysis for skill-driven workflows

## Quick start

```bash
# Parse a session into ./out
python3 parse_opencode_session.py session.json -o out

# Parse with skill-aware analysis
python3 parse_opencode_session.py session.json -o out \
    --skill-dir ./skills/my-skill

# Estimate cost with a price table (see prices.example.json)
python3 parse_opencode_session.py session.json -o out --pricing prices.json

# Override how reasoning tokens are billed
python3 parse_opencode_session.py session.json -o out --pricing prices.json \
    --reasoning-policy included_in_output

# Inspect structure only, write nothing
python3 parse_opencode_session.py session.json --probe

# Verify the parser itself
python3 parse_opencode_session.py --selftest
```

Run `python3 parse_opencode_session.py --help` for all options.

## Running the tests

The test suite uses only the standard library and `unittest`. Sample-dependent
tests read exports from two environment variables and skip cleanly when they are
unset:

```bash
export OPENCODE_SAMPLE_A=/path/to/sample_a.json
export OPENCODE_SAMPLE_B=/path/to/sample_b.json
python3 -m unittest discover -s tests -t . -v
```

The samples are never copied into the repository. `tests/make_expectations.py`
regenerates the numbers-only expectations file for different samples.

## Outputs

| Path | Contents |
|---|---|
| `timeline.md` | Event-by-event narrative grouped into phases; bounded previews |
| `events.jsonl` | One JSON object per event (one line each) |
| `stats.json` | Counts, tokens, recorded and estimated cost, attribution, waste, findings, timing, phases, detectors, skill analysis |
| `report.md` | Generic automated report: key findings, seven numbered analysis sections, and cost attribution |
| `blobs/*.txt` | Full command/input/output/error for selected important events |

`events.jsonl` is the main file for scripting. Every other artifact cites the
same stable 0-based `index` values. See
[`docs/PARSER_README.md`](docs/PARSER_README.md) for the full field reference,
including the pricing file schema and cost estimation.

## What counts as an event

One event per user message, idle marker, assistant content part, or other
message. An assistant message with a reasoning part, two tool calls and a text
part becomes four events.

Each event carries:

- `index`, `message_index`, `message_id`, `role`
- `event_type`: `user_message`, `idle`, `reasoning`, `text`, `tool`,
  `compaction`, `file`, `patch`, `unrecognized`, `assistant_empty`, `message`
- `part_index`, `part_type`, `tool_name`, `status`
- `timestamp`, `duration_ms`
- message-level token buckets and cost
- bounded `input`, `output`, `command`, `error` plus `*_chars` lengths
- optional `files_read`, `files_written`, `skill_scripts`, `skill_tags`

Message-level tokens are attached to every event from that message so per-phase
sums work; they are not duplicated usage.

## Options

| Flag | Default | Meaning |
|---|---|---|
| `-o, --out` | `out` | output directory |
| `--max-chars` | `400` | max characters per bounded preview |
| `--probe` | off | print structure and exit |
| `--skill-dir` | none | enable skill-aware detectors |
| `--pricing` | `prices.json` if present | price table for cost estimation |
| `--reasoning-policy` | file value (`as_output`) | override how reasoning tokens are billed |
| `--no-redact` | off | disable secret redaction |
| `--selftest` | off | run the built-in synthetic test |
| `--quiet` | off | suppress progress output |

## Export formats accepted

- `{"info": {...}, "messages": [...]}` (usual OpenCode export)
- `{"messages": [...]}` without `info`
- a bare JSON list of messages
- `{"data": {"info": ..., "messages": [...]}}`
- `{"session": ..., "messages": [...]}`

Missing `content`, `tokens`, `time`, `state`, `files` and unknown part types are
tolerated. Unknown part types become `unrecognized` events and are listed in
`stats.json.unrecognized_parts`. Non-object message parts are preserved with a
bounded repr.

## Generic detectors

The core detectors use no skill knowledge:

- **Files read/written** — from read/write tool inputs and shell redirections,
  `tee`, `cp`/`mv`, `sed -i`, and common output flags.
- **Shell commands** — every shell-like call with a bounded command and duration.
- **Repeated work** — exact duplicate tool calls and near-duplicate shell
  commands (similarity ≥ 0.92).
- **Retries** — the next tool call after a failed one.
- **Large outputs** — the biggest tool outputs by character count.
- **Token/cost/timing** — per message, per phase, and session totals, with both
  session-reported and computed values.
- **Findings** — prioritised plain-English warnings for waste, repeated reads,
  retries, low cache reuse, expensive outputs and unpriced models.

## Skill-aware mode (`--skill-dir`)

If you pass a skill directory, the parser additionally reports:

- skill version, scripts, references and assets
- script invocations and parsed `--flags`
- skill document reads
- artifact writes, plus suspicious direct `.abc` writes or `sed -i` edits
- validator lines (`TARGET`, `CRAFT`, `VARIETY`, `PACE`, `DURATION`, errors)
- inferred workflow phases (`orientation`, `intake_and_design`,
  `blueprint_authoring`, `compile_and_inspect`, `patch_rounds`, `final_answer`,
  `packaging`)

Without `--skill-dir`, generic `exploration` / `working` / `final_answer` phases
are used instead.

Example:

```bash
python3 parse_opencode_session.py session.json -o out \
    --skill-dir ./skills/abc-score-writer
```

## Reading the results

```bash
# Count tool calls by name
python3 - <<'PY'
import json, collections
evs = [json.loads(line) for line in open("out/events.jsonl")]
tools = [e for e in evs if e.get("event_type") == "tool"]
print(collections.Counter(e["tool_name"] for e in tools))
PY

# Show the 10 largest tool outputs
python3 - <<'PY'
import json
s = json.load(open("out/stats.json"))
for x in s["largest_tool_outputs"][:10]:
    print(x["event_index"], x["tool_name"], x["output_chars"])
PY
```

Start with `timeline.md` for the narrative, then use `events.jsonl` for exact
citations and `blobs/` for full artifacts.

## Truncation and redaction

- Previews are cut at `--max-chars` and annotated with the original length.
- Full text is written only to `blobs/`, and only for selected events: final
  answers, skill docs, artifacts, large inputs, errors, and tool outputs that
  contain ABC/validation signals.
- API keys, bearer tokens, `sk-...`, `ghp_...`, `github_pat_...` and AWS access
  key shapes are redacted by default.
- Use `--no-redact` only for trusted local analysis.

Note: `blobs/` can contain full user text and tool output. Treat it as sensitive.

## Exit codes

| Code | Meaning |
|---|---|
| `0` | success |
| `1` | parse/write failure |
| `2` | input file not found |
| `2` | argparse usage error |

`--selftest` exits `1` on failure and prints which checks failed.

## Known limitations

- Event order follows export order, not timestamps. A text part can appear
  before an earlier-timestamped tool part from the same message.
- Shell path extraction is heuristic. Arbitrary scripts that write files are not
  traced unless they use a recognizable pattern.
- Token sums depend on what the export recorded; missing fields become 0.
- Skill phase boundaries are inferred and approximate.
- Cost attribution and its findings are estimates. Context cost can be overstated
  when old tool outputs were pruned or compacted, and the retry heuristic counts
  the next tool call after an error whether or not it is really a retry.
- Blob selection is heuristic. If a needed artifact is missing, re-read the
  original export or raise `--max-chars`.
- The generated `report.md` is generic. Curated, session-specific analysis
  should be written separately and preserved outside the output directory if
  you plan to re-run the parser.

## Compatibility

The parser targets the v2.x export shape (`{info, messages}`, `content[]` parts
with `reasoning` / `tool` / `text`). It is deliberately permissive so newer or
older exports usually degrade to `unrecognized` events instead of crashing.
