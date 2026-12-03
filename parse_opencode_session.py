#!/usr/bin/env python3
"""Parse an exported OpenCode chat session into inspectable artifacts.

This is a schema-tolerant, standard-library-only parser.  It deliberately never
prints whole messages or tool outputs: every long value is truncated in the
summary files, and selected artifacts are written to ``blobs/`` instead.

Typical use::

    python3 parse_opencode_session.py session.json -o out \
        --skill-dir ./skills/abc-score-writer

The output directory contains timeline.md, events.jsonl, stats.json,
report.md and blobs/.  See docs/PARSER_README.md for details.
"""

from __future__ import annotations

import argparse
import collections
import hashlib
import json
import os
import re
import shlex
import statistics
import sys
import tempfile
import time
import traceback
from datetime import datetime, timezone
from typing import Any, Iterable, Optional

SCRIPT_VERSION = "1.1.0"
DEFAULT_MAX_CHARS = 400

ASSISTANT_ROLES = ("assistant", "ai", "model")
REASONING_POLICIES = ("as_output", "included_in_output")
PRICE_UNIT = "usd_per_1m_tokens"
CHARS_PER_TOKEN = 4  # Phase 2: rough context-size estimate for tool outputs
REASONING_HEAVY_SHARE = 0.8
REASONING_HEAVY_TOKENS = 2000
REASONING_HEAVY_VISIBLE_CHARS = 400
GEN_ONLY_BUCKET = "(no tool: text/reasoning)"
BASE_CONTEXT_BUCKET = "(base context)"

# Phase 3: one place for every finding threshold (never inline magic numbers).
FINDINGS_CONFIG = {
    "waste_share": {"medium": 0.10, "high": 0.25},
    "repeat_reads": {"min_count": 3},
    "identical_retry": {"min_count": 2},
    "phase_concentration": {"share": 0.50},
    "reasoning_heavy": {"output_share": 0.60},
    "low_cache_hit": {"max_hit_ratio": 0.30, "min_messages": 10},
    "big_output_carry": {"share": 0.05, "max_findings": 3},
    "calibration_drift": {"max_mean_abs_pct": 0.15},
    "error_rate": {"min_rate": 0.20, "min_calls": 10},
}
SEVERITY_ORDER = {"high": 0, "medium": 1, "low": 2, "info": 3}

# ---------------------------------------------------------------------------
# small utilities
# ---------------------------------------------------------------------------


def as_list(value: Any) -> list:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, tuple):
        return list(value)
    return [value]


def get_any(d: Any, *keys: str, default: Any = None) -> Any:
    if not isinstance(d, dict):
        return default
    for key in keys:
        if key in d and d[key] is not None:
            return d[key]
    return default


def canon(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True,
                          separators=(",", ":"))
    except Exception:
        return repr(value)


def text_of(value: Any, pretty: bool = True) -> str:
    """Turn an arbitrary JSON-ish value into bounded-input text."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    try:
        return json.dumps(value, ensure_ascii=False, indent=2 if pretty else None,
                          sort_keys=False)
    except Exception:
        return repr(value)


def one_line(value: Any, limit: int = 160) -> str:
    text = re.sub(r"\s+", " ", text_of(value, pretty=False)).strip()
    if len(text) > limit:
        text = text[:limit] + "..."
    return text


def truncate(text: Any, max_chars: int = DEFAULT_MAX_CHARS) -> str:
    if text is None:
        return ""
    if not isinstance(text, str):
        text = text_of(text)
    n = len(text)
    if n <= max_chars:
        return text
    return text[:max_chars] + f"\n... [truncated; original {n} chars]"


def ms_to_iso(ms: Any) -> str:
    if not isinstance(ms, (int, float)) or ms <= 0:
        return ""
    try:
        return datetime.fromtimestamp(ms / 1000.0, timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ")
    except Exception:
        return str(ms)


def fmt_duration(ms: Any) -> str:
    if not isinstance(ms, (int, float)) or ms < 0:
        return ""
    if ms < 1000:
        return f"{int(ms)} ms"
    if ms < 60_000:
        return f"{ms / 1000.0:.1f} s"
    return f"{ms / 60_000.0:.1f} min"


def human_int(n: Any) -> str:
    try:
        return f"{int(n):,}"
    except Exception:
        return str(n)


# ---------------------------------------------------------------------------
# redaction and truncation policy
# ---------------------------------------------------------------------------

_SECRET_PATTERNS = [
    (re.compile(r"(?i)\b(api[_-]?key|secret|token|password|passwd|authorization)"
                r"\b(\s*[:=]\s*)([\"']?)([^\s\"',;}\]]{6,})"),
     lambda m: f"{m.group(1)}{m.group(2)}{m.group(3)}***REDACTED***"),
    (re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{8,}"),
     lambda m: "Bearer ***REDACTED***"),
    (re.compile(r"\b(sk-[A-Za-z0-9_-]{12,}|ghp_[A-Za-z0-9]{20,}|"
                r"github_pat_[A-Za-z0-9_]{20,}|AKIA[0-9A-Z]{16})\b"),
     lambda m: "***REDACTED***"),
]


def redact_text(text: str, enabled: bool = True) -> str:
    if not enabled or not text:
        return text
    for pattern, repl in _SECRET_PATTERNS:
        try:
            text = pattern.sub(repl, text)
        except Exception:
            pass
    return text


# ---------------------------------------------------------------------------
# export loading and format detection
# ---------------------------------------------------------------------------


def load_export(path: str) -> tuple[dict, list, dict]:
    """Return (info, messages, format_info).

    Supports ``{"info": ..., "messages": [...]}``, ``{"messages": [...]}``,
    ``{"data": {...}}`` and a bare list of messages.  Format detection is
    recorded rather than assumed.
    """
    size = os.path.getsize(path)
    with open(path, "r", encoding="utf-8") as fh:
        data = json.load(fh)

    info: dict = {}
    messages: list = []
    fmt = {"top_type": type(data).__name__, "top_keys": [], "shape": "unknown"}

    if isinstance(data, list):
        messages = data
        fmt["shape"] = "bare-list"
    elif isinstance(data, dict):
        fmt["top_keys"] = list(data.keys())
        if isinstance(data.get("messages"), list):
            messages = data["messages"]
            info = data.get("info") if isinstance(data.get("info"), dict) else {}
            fmt["shape"] = "info+messages" if info else "messages"
        elif isinstance(data.get("data"), dict):
            inner = data["data"]
            fmt["inner_keys"] = list(inner.keys()) if isinstance(inner, dict) else []
            if isinstance(inner.get("messages"), list):
                messages = inner["messages"]
                info = inner.get("info") if isinstance(inner.get("info"), dict) else {}
                fmt["shape"] = "data.info+messages"
            elif isinstance(inner.get("session"), dict) and isinstance(
                    inner.get("messages"), list):
                info = inner["session"]
                messages = inner["messages"]
                fmt["shape"] = "data.session+messages"
        elif isinstance(data.get("session"), dict) and isinstance(
                data.get("messages"), list):
            info = data["session"]
            messages = data["messages"]
            fmt["shape"] = "session+messages"
        elif isinstance(data.get("id"), str) and ("content" in data or "text" in data):
            messages = [data]
            fmt["shape"] = "single-message"
        else:
            # Last resort: find the first list value that looks like messages.
            for key, value in data.items():
                if isinstance(value, list) and value and all(
                        isinstance(x, dict) for x in value[:5]):
                    messages = value
                    fmt["shape"] = f"dict[{key}]-as-messages"
                    break
    fmt["file_size"] = size
    fmt["message_count"] = len(messages)
    return info, messages, fmt


def probe_export(path: str, max_chars: int = 80) -> None:
    """Print structure, never full content."""
    size = os.path.getsize(path)
    print(f"FILE {path}")
    print(f"  size={size:,} bytes")
    info, messages, fmt = load_export(path)
    print(f"  shape={fmt.get('shape')} top_type={fmt.get('top_type')}")
    print(f"  top_keys={fmt.get('top_keys')}")
    print(f"  info_keys={sorted(info.keys())}")
    print(f"  messages={len(messages)}")

    roles = collections.Counter()
    part_types = collections.Counter()
    part_keys = collections.defaultdict(set)
    part_sizes = collections.defaultdict(list)
    msg_keys = set()
    token_paths = collections.Counter()
    time_paths = collections.Counter()
    errors = 0
    for m in messages:
        if not isinstance(m, dict):
            continue
        roles[str(m.get("type") or m.get("role") or "?")] += 1
        msg_keys |= set(m.keys())
        if m.get("tokens"):
            token_paths["message.tokens"] += 1
        if m.get("time"):
            time_paths["message.time"] += 1
        for p in message_parts(m):
            if not isinstance(p, dict):
                part_types["<non-dict>"] += 1
                continue
            t = str(p.get("type") or classify_part(p))
            part_types[t] += 1
            part_keys[t] |= set(p.keys())
            try:
                length = len(text_of(p))
            except Exception:
                length = 0
            part_sizes[t].append(length)
            if p.get("type") == "tool":
                st = p.get("state") if isinstance(p.get("state"), dict) else {}
                if st.get("error") or st.get("status") in ("error", "failed"):
                    errors += 1
                if st.get("content") is not None:
                    token_paths["tool.state.content"] += 1
                if p.get("time"):
                    time_paths["tool.time"] += 1

    print(f"  roles={dict(roles)}")
    print(f"  message_key_union={sorted(msg_keys)}")
    print(f"  part_types={dict(part_types)}")
    print(f"  errors={errors}")
    print(f"  token_paths={dict(token_paths)}")
    print(f"  time_paths={dict(time_paths)}")
    for t in sorted(part_types):
        keys = sorted(part_keys.get(t, set()))
        sizes = part_sizes.get(t, [])
        if sizes:
            print(f"  part {t!r}: keys={keys} n={len(sizes)} "
                  f"size_min={min(sizes)} size_max={max(sizes)} "
                  f"size_median={int(statistics.median(sizes))}")
        else:
            print(f"  part {t!r}: keys={keys}")

    print("\n  first message of each role (bounded):")
    seen = set()
    for i, m in enumerate(messages):
        if not isinstance(m, dict):
            continue
        role = str(m.get("type") or m.get("role") or "?")
        if role in seen:
            continue
        seen.add(role)
        print(f"    [{i}] role={role} keys={sorted(m.keys())}")
        if m.get("text"):
            print(f"         text={truncate(m.get('text'), max_chars)!r}")
        parts = message_parts(m)
        print(f"         parts={len(parts)} types="
              f"{[str(p.get('type') or classify_part(p)) for p in parts[:6] if isinstance(p, dict)]}")
        if m.get("tokens"):
            print(f"         tokens={truncate(text_of(m.get('tokens')), max_chars)}")
        if m.get("time"):
            print(f"         time={truncate(text_of(m.get('time')), max_chars)}")

    print("\n  tool examples (bounded):")
    shown = 0
    for i, m in enumerate(messages):
        for p in message_parts(m):
            if isinstance(p, dict) and p.get("type") == "tool":
                st = p.get("state") if isinstance(p.get("state"), dict) else {}
                print(f"    [{i}] name={p.get('name')!r} keys={sorted(p.keys())}")
                print(f"         state_keys={sorted(st.keys())}")
                print(f"         input={truncate(text_of(st.get('input')), max_chars)!r}")
                content = st.get("content")
                print(f"         content_type={type(content).__name__} "
                      f"content_len={len(content) if hasattr(content, '__len__') else 0}")
                print(f"         status={st.get('status')!r} error="
                      f"{truncate(text_of(st.get('error')), max_chars)!r}")
                print(f"         time={truncate(text_of(p.get('time')), max_chars)}")
                shown += 1
                break
        if shown >= 3:
            break


# ---------------------------------------------------------------------------
# message / part helpers
# ---------------------------------------------------------------------------


def message_parts(message: Any) -> list:
    if not isinstance(message, dict):
        return []
    content = message.get("content")
    if isinstance(content, list):
        return content
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    parts = message.get("parts")
    if isinstance(parts, list):
        return parts
    return []


def classify_part(part: Any) -> str:
    if not isinstance(part, dict):
        return "unrecognized"
    if part.get("type"):
        return str(part.get("type"))
    if "name" in part and ("state" in part or "input" in part or "args" in part):
        return "tool"
    if "text" in part:
        return "text"
    return "unrecognized"


def normalize_role(message: Any) -> str:
    if not isinstance(message, dict):
        return "unknown"
    return str(message.get("type") or message.get("role") or "unknown")


def normalize_tokens(tokens: Any) -> dict:
    t = tokens if isinstance(tokens, dict) else {}
    cache = t.get("cache") if isinstance(t.get("cache"), dict) else {}
    def num(key: str, source: dict = t) -> int:
        value = source.get(key)
        try:
            return int(value)
        except Exception:
            return 0
    return {
        "input": num("input"),
        "output": num("output"),
        "reasoning": num("reasoning"),
        "cache_read": num("read", cache),
        "cache_write": num("write", cache),
    }


def tokens_total(t: dict) -> int:
    return sum(int(t.get(k) or 0) for k in
               ("input", "output", "reasoning", "cache_read", "cache_write"))


# ---------------------------------------------------------------------------
# pricing and cost estimation (Phase 1)
# ---------------------------------------------------------------------------

_PRICE_FIELDS = ("input", "output", "cache_read", "cache_write")
_COST_FIELDS = ("input", "output", "reasoning", "cache_read", "cache_write")


def _model_suffix_stripped(value: str) -> str:
    """Strip a trailing date or ``-latest`` suffix from a model id."""
    stripped = re.sub(r"[-@:]latest$", "", value, flags=re.I)
    stripped = re.sub(
        r"[-@](?:v?\d{4}[-.]?\d{2}[-.]?\d{2}|\d{8})$", "", stripped)
    return stripped


def load_pricing(path: str) -> dict:
    """Load and validate a pricing file.  Raises ``ValueError`` when malformed."""
    if not os.path.isfile(path):
        raise ValueError(f"pricing file not found: {path}")
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except json.JSONDecodeError as exc:
        raise ValueError(f"pricing file is not valid JSON: {exc}") from exc
    except OSError as exc:
        raise ValueError(f"cannot read pricing file: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("pricing file must contain a JSON object")
    schema = data.get("schema")
    if schema != 1:
        raise ValueError(
            f"pricing file schema must be 1 (got {schema!r})")
    unit = data.get("unit")
    if unit != PRICE_UNIT:
        raise ValueError(
            f"pricing file unit must be {PRICE_UNIT!r} (got {unit!r})")
    models_raw = data.get("models", {})
    if not isinstance(models_raw, dict):
        raise ValueError("pricing file 'models' must be an object")
    models: dict[str, dict] = {}
    for key, entry in models_raw.items():
        if not isinstance(entry, dict):
            raise ValueError(f"price entry for {key!r} must be an object")
        norm: dict[str, Optional[float]] = {}
        for field in _PRICE_FIELDS:
            value = entry.get(field)
            if value is None:
                norm[field] = None
                continue
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(
                    f"price for {key!r}.{field} must be a number or null "
                    f"(got {value!r})")
            if value < 0:
                raise ValueError(
                    f"price for {key!r}.{field} must not be negative")
            norm[field] = float(value)
        models[str(key)] = norm
    aliases_raw = data.get("aliases") or {}
    if not isinstance(aliases_raw, dict):
        raise ValueError("pricing file 'aliases' must be an object")
    aliases = {str(k): str(v) for k, v in aliases_raw.items()}
    policy = data.get("reasoning_policy") or "as_output"
    if policy not in REASONING_POLICIES:
        raise ValueError(
            f"reasoning_policy must be one of {REASONING_POLICIES} "
            f"(got {policy!r})")
    placeholder = (not models) or all(
        all(value is None for value in entry.values())
        for entry in models.values())
    if placeholder:
        print("warning: pricing file is still a placeholder (all prices null)",
              file=sys.stderr)
    return {
        "schema": 1,
        "updated": data.get("updated"),
        "unit": unit,
        "reasoning_policy": policy,
        "models": models,
        "aliases": aliases,
        "file": path,
        "placeholder": placeholder,
    }


def _lookup_price(models: dict, aliases: dict, key: str) -> tuple[Optional[dict], str]:
    if key in models:
        return models[key], key
    target = aliases.get(key)
    if target and target in models:
        return models[target], f"alias:{key}"
    return None, ""


def resolve_price(pricing: dict, model: Any) -> tuple[Optional[dict], str]:
    """Resolve a model to a price entry.

    Resolution order: exact ``providerID/id``, exact ``id``, aliases, then the
    same keys with a trailing date or ``-latest`` suffix stripped.
    """
    pricing = pricing or {}
    models = pricing.get("models") or {}
    aliases = pricing.get("aliases") or {}
    model = model if isinstance(model, dict) else {}
    mid = str(model.get("id")) if model.get("id") else ""
    provider = str(model.get("providerID")) if model.get("providerID") else ""
    keys: list[tuple[str, str]] = []
    if mid and provider:
        keys.append((f"{provider}/{mid}", "provider/id"))
    if mid:
        keys.append((mid, "id"))
    for key, label in keys:
        price, via = _lookup_price(models, aliases, key)
        if price is not None:
            matched = via if via.startswith("alias:") else label
            return dict(price), matched
    for key, label in keys:
        stripped = _model_suffix_stripped(key)
        if stripped and stripped != key:
            price, via = _lookup_price(models, aliases, stripped)
            if price is not None:
                matched = via if via.startswith("alias:") else f"{label}-stripped"
                return dict(price), matched
    return None, "unpriced"


def price_is_usable(price: Optional[dict]) -> bool:
    """A price can be used only when both input and output are set."""
    return bool(price) and price.get("input") is not None \
        and price.get("output") is not None


def estimate_cost_parts(tokens: dict, price: dict,
                        reasoning_policy: str = "as_output") -> dict:
    """Return USD cost per token category (unrounded)."""
    price = price or {}
    tokens = tokens or {}

    def num(key: str) -> int:
        try:
            return int(tokens.get(key) or 0)
        except Exception:
            return 0

    input_price = float(price.get("input") or 0)
    output_price = float(price.get("output") or 0)
    cache_read_price = price.get("cache_read")
    cache_write_price = price.get("cache_write")
    cache_read_price = input_price if cache_read_price is None else float(cache_read_price)
    cache_write_price = input_price if cache_write_price is None else float(cache_write_price)
    reasoning_tokens = num("reasoning")
    reasoning_cost = (reasoning_tokens * output_price / 1e6
                      if reasoning_policy == "as_output" else 0.0)
    return {
        "input": num("input") * input_price / 1e6,
        "output": num("output") * output_price / 1e6,
        "reasoning": reasoning_cost,
        "cache_read": num("cache_read") * cache_read_price / 1e6,
        "cache_write": num("cache_write") * cache_write_price / 1e6,
    }


def estimate_cost(tokens: dict, price: dict,
                  reasoning_policy: str = "as_output") -> float:
    """Estimate USD cost for one token bundle.  Unrounded."""
    return sum(estimate_cost_parts(tokens, price, reasoning_policy).values())


def _empty_pricing_context() -> dict:
    return {
        "supplied": False,
        "file": None,
        "updated": None,
        "reasoning_policy": None,
        "placeholder": None,
        "unpriced_models": [],
        "assumptions": [],
        "estimated_total": None,
        "priced_messages": 0,
        "skipped_messages": 0,
        "by_model": {},
        "by_agent": {},
        "by_category": {},
        "calibration": {
            "messages_compared": 0,
            "mean_abs_pct_drift": None,
            "worst": [],
            "hint": "",
        },
        "cache": {"hit_ratio": 0.0, "savings_usd": None},
    }


def apply_pricing(message_records: list[dict], events: list[dict],
                  pricing: Optional[dict],
                  reasoning_policy: Optional[str] = None) -> dict:
    """Post-pass that adds ``est_cost`` fields to messages and events.

    Never sum ``est_cost_message`` over events: it is copied from the message
    and repeated on every event of that message (the same trap as token fields).
    """
    ctx = _empty_pricing_context()
    for mrec in message_records:
        mrec["est_cost"] = None
        mrec["est_cost_parts"] = None
        mrec["price_matched_via"] = "unpriced"
    for ev in events:
        ev["est_cost_message"] = None

    policy = reasoning_policy or (
        (pricing or {}).get("reasoning_policy") or "as_output")
    assistant = [m for m in message_records
                 if m.get("role") in ASSISTANT_ROLES]

    if not pricing:
        # Cache hit ratio is meaningful without prices; savings is not.
        total_input = sum(int(m["tokens"].get("input") or 0) for m in assistant)
        total_read = sum(int(m["tokens"].get("cache_read") or 0) for m in assistant)
        total_write = sum(int(m["tokens"].get("cache_write") or 0) for m in assistant)
        denom = total_input + total_read + total_write
        ctx["cache"] = {
            "hit_ratio": (total_read / denom) if denom else 0.0,
            "savings_usd": None,
        }
        ctx["cache_messages"] = len(assistant)
        return ctx

    ctx.update({
        "supplied": True,
        "file": pricing.get("file"),
        "updated": pricing.get("updated"),
        "reasoning_policy": policy,
        "placeholder": bool(pricing.get("placeholder")),
    })

    unpriced_models: set[str] = set()
    assumptions: list[dict] = []
    assumption_keys: set[tuple] = set()
    by_model: dict[str, dict] = {}
    by_agent: dict[str, dict] = {}
    by_category = {field: 0.0 for field in _COST_FIELDS}
    estimated_total = 0.0
    priced_messages = 0
    skipped = 0
    savings = 0.0
    cache_input = cache_read = cache_write = 0

    for mrec in assistant:
        tokens = mrec.get("tokens") or {}
        model = mrec.get("model") if isinstance(mrec.get("model"), dict) else {}
        mid = str(model.get("id")) if model.get("id") else "unknown"
        price, via = resolve_price(pricing, model)
        mrec["price_matched_via"] = via
        if not price_is_usable(price):
            unpriced_models.add(mid)
            skipped += 1
            continue
        parts = estimate_cost_parts(tokens, price, policy)
        total = sum(parts.values())
        mrec["est_cost"] = total
        mrec["est_cost_parts"] = parts
        priced_messages += 1
        estimated_total += total
        for idx in mrec.get("event_indices") or []:
            if 0 <= idx < len(events):
                events[idx]["est_cost_message"] = total

        for field in _COST_FIELDS:
            by_category[field] += parts.get(field) or 0.0

        if price.get("cache_read") is None:
            key = (mid, "cache_read")
            if key not in assumption_keys:
                assumption_keys.add(key)
                assumptions.append({"model": mid, "field": "cache_read",
                                    "fallback": "input"})
        if price.get("cache_write") is None:
            key = (mid, "cache_write")
            if key not in assumption_keys:
                assumption_keys.add(key)
                assumptions.append({"model": mid, "field": "cache_write",
                                    "fallback": "input"})

        tokens_copy = {k: int(tokens.get(k) or 0) for k in
                       ("input", "output", "reasoning",
                        "cache_read", "cache_write")}
        entry = by_model.setdefault(mid, {
            "messages": 0,
            "tokens": {k: 0 for k in tokens_copy},
            "est_cost": 0.0,
            "price_matched_via": via,
        })
        entry["messages"] += 1
        for key in tokens_copy:
            entry["tokens"][key] += tokens_copy[key]
        entry["est_cost"] += total

        agent = str(mrec.get("agent") or "unknown")
        aentry = by_agent.setdefault(agent, {"messages": 0, "est_cost": 0.0})
        aentry["messages"] += 1
        aentry["est_cost"] += total

        cr = int(tokens.get("cache_read") or 0)
        cache_input += int(tokens.get("input") or 0)
        cache_read += cr
        cache_write += int(tokens.get("cache_write") or 0)
        cr_price = price.get("cache_read")
        cr_price = float(price["input"]) if cr_price is None else float(cr_price)
        savings += cr * (float(price["input"]) - cr_price) / 1e6

    # Calibration against recorded costs (only where the export has a cost).
    compared = []
    for mrec in assistant:
        recorded = mrec.get("cost")
        estimated = mrec.get("est_cost")
        if not isinstance(recorded, (int, float)) or recorded <= 0:
            continue
        if estimated is None:
            continue
        drift = abs(float(estimated) - float(recorded)) / float(recorded)
        compared.append({
            "message_index": mrec["message_index"],
            "recorded": float(recorded),
            "estimated": float(estimated),
            "drift_pct": drift,
        })
    worst = sorted(compared, key=lambda x: x["drift_pct"], reverse=True)[:3]
    mean_drift = (sum(x["drift_pct"] for x in compared) / len(compared)
                  if compared else None)
    hint = ""
    if mean_drift is not None and mean_drift > 0.15:
        hint = ("estimated costs drift from recorded costs; the "
                "reasoning_policy setting may be wrong")
    calibration = {
        "messages_compared": len(compared),
        "mean_abs_pct_drift": mean_drift,
        "worst": worst,
        "hint": hint,
    }

    denom = cache_input + cache_read + cache_write
    ctx.update({
        "unpriced_models": sorted(unpriced_models),
        "assumptions": assumptions,
        "estimated_total": estimated_total,
        "priced_messages": priced_messages,
        "skipped_messages": skipped,
        "by_model": by_model,
        "by_agent": by_agent,
        "by_category": by_category,
        "calibration": calibration,
        "cache": {
            "hit_ratio": (cache_read / denom) if denom else 0.0,
            "savings_usd": savings,
        },
        "cache_messages": len(assistant),
    })
    return ctx


def _tool_context_weight(ev: dict) -> int:
    """Estimated tokens a tool output occupies in later context."""
    chars = int(ev.get("output_chars") or 0)
    return (chars + CHARS_PER_TOKEN - 1) // CHARS_PER_TOKEN


def apply_attribution(message_records: list[dict], events: list[dict],
                      loops: list[dict], retries: list[dict],
                      pricing_ctx: Optional[dict],
                      do_redact: bool = True) -> dict:
    """Attribute estimated cost to tool events, loops and retries.

    Cost of one message = generation (output + reasoning) + context (input +
    cache read + cache write).  Generation is split across that message's tool
    calls by tool-input size; context is split across earlier tool outputs by
    their estimated context weight.

    The context carry is computed with a suffix sum: each event's charge is
    ``w_i * sum(ctx_cost(m) / W_m for later messages m)``.  Walking messages in
    reverse maintains that sum in O(1) per message, so the whole pass is O(n)
    instead of a messages-by-events double loop.
    """
    result = {
        "supplied": False,
        "cost_by_tool": {},
        "cost_drivers": [],
        "waste": {
            "event_count": 0,
            "attributed_cost": 0.0,
            "share_of_session": 0.0,
            "event_indices": [],
            "loops": {"event_count": 0, "attributed_cost": 0.0},
            "retries": {"event_count": 0, "attributed_cost": 0.0},
            "both": {"event_count": 0, "attributed_cost": 0.0},
            "skipped_unpriced_messages": 0,
        },
        "reasoning_heavy_messages": [],
    }
    tool_events = [e for e in events if e.get("event_type") == "tool"]
    for ev in tool_events:
        ev["est_cost_attributed"] = 0.0
        ev["est_cost_gen"] = 0.0
        ev["est_cost_ctx"] = 0.0

    total = (pricing_ctx or {}).get("estimated_total")
    if not pricing_ctx or not pricing_ctx.get("supplied") or total is None:
        return result

    result["supplied"] = True
    assistant = [m for m in message_records
                 if m.get("role") in ASSISTANT_ROLES]
    priced = [m for m in assistant if m.get("est_cost") is not None]
    priced_indices = {m["message_index"] for m in priced}
    event_by_index = {e["index"]: e for e in tool_events}

    # Weight of each tool output, grouped by the message that produced it.
    weight_by_message: dict[int, int] = collections.defaultdict(int)
    for ev in tool_events:
        weight_by_message[int(ev.get("message_index") or 0)] += \
            _tool_context_weight(ev)

    # Prefix sum: total output weight produced by messages before message i.
    max_index = max((int(m.get("message_index") or 0) for m in message_records),
                    default=-1)
    prefix = [0] * (max_index + 2)
    running = 0
    for m in message_records:
        mi = int(m.get("message_index") or 0)
        prefix[mi] = running
        running += weight_by_message.get(mi, 0)
    if max_index + 1 < len(prefix):
        prefix[max_index + 1] = running

    def ctx_of(mrec: dict) -> float:
        parts = mrec.get("est_cost_parts") or {}
        return sum(float(parts.get(k) or 0.0)
                   for k in ("input", "cache_read", "cache_write"))

    def gen_of(mrec: dict) -> float:
        parts = mrec.get("est_cost_parts") or {}
        return sum(float(parts.get(k) or 0.0)
                   for k in ("output", "reasoning"))

    # Suffix pass: factor_after[j] = sum of ctx_cost/W over priced assistant
    # messages later than message j.
    factor_after: dict[int, float] = {}
    ctx_share_by_message: dict[int, float] = {}
    for mrec in priced:
        mi = int(mrec.get("message_index") or 0)
        ctx_tokens = (int(mrec["tokens"].get("input") or 0) +
                      int(mrec["tokens"].get("cache_read") or 0) +
                      int(mrec["tokens"].get("cache_write") or 0))
        w_total = prefix[mi] if mi < len(prefix) else 0
        denominator = max(ctx_tokens, w_total)
        ctx_share_by_message[mi] = (ctx_of(mrec) / denominator
                                    if denominator else 0.0)
    running_share = 0.0
    for mrec in reversed(message_records):
        mi = int(mrec.get("message_index") or 0)
        factor_after[mi] = running_share
        if mi in priced_indices:
            running_share += ctx_share_by_message.get(mi, 0.0)

    by_tool: dict[str, dict] = {}
    for ev in tool_events:
        name = str(ev.get("tool_name") or "unknown")
        entry = by_tool.setdefault(name, {
            "calls": 0, "gen_cost": 0.0, "ctx_cost": 0.0,
            "total": 0.0, "share_of_session": 0.0,
        })
        entry["calls"] += 1

    base_context = 0.0
    gen_only = 0.0
    for mrec in priced:
        mi = int(mrec.get("message_index") or 0)
        tool_indices = [i for i in mrec.get("event_indices") or []
                        if i in event_by_index]
        gen = gen_of(mrec)
        if tool_indices:
            weights = [max(1, int(event_by_index[i].get("input_chars") or 0))
                       for i in tool_indices]
            weight_sum = sum(weights)
            for idx, weight in zip(tool_indices, weights):
                share = gen * weight / weight_sum
                ev = event_by_index[idx]
                name = str(ev.get("tool_name") or "unknown")
                by_tool[name]["gen_cost"] += share
                ev["est_cost_attributed"] += share
                ev["est_cost_gen"] += share
        else:
            gen_only += gen

        ctx = ctx_of(mrec)
        ctx_tokens = (int(mrec["tokens"].get("input") or 0) +
                      int(mrec["tokens"].get("cache_read") or 0) +
                      int(mrec["tokens"].get("cache_write") or 0))
        w_total = prefix[mi] if mi < len(prefix) else 0
        denominator = max(ctx_tokens, w_total)
        carry = ctx * (w_total / denominator) if denominator else 0.0
        base_context += max(0.0, ctx - carry)

    # Charge context carry to every earlier tool event via the suffix factor.
    for ev in tool_events:
        mi = int(ev.get("message_index") or 0)
        charge = _tool_context_weight(ev) * factor_after.get(mi, 0.0)
        if charge:
            name = str(ev.get("tool_name") or "unknown")
            by_tool[name]["ctx_cost"] += charge
            ev["est_cost_attributed"] += charge
            ev["est_cost_ctx"] += charge

    by_tool[GEN_ONLY_BUCKET] = {
        "calls": 0, "gen_cost": gen_only, "ctx_cost": 0.0,
        "total": gen_only, "share_of_session": 0.0,
    }
    by_tool[BASE_CONTEXT_BUCKET] = {
        "calls": 0, "gen_cost": 0.0, "ctx_cost": base_context,
        "total": base_context, "share_of_session": 0.0,
    }
    for entry in by_tool.values():
        entry["total"] = entry["gen_cost"] + entry["ctx_cost"]
        entry["share_of_session"] = (entry["total"] / total) if total else 0.0

    drivers = []
    ranked = sorted(tool_events,
                    key=lambda e: e.get("est_cost_attributed") or 0.0,
                    reverse=True)
    for ev in ranked[:10]:
        preview = ev.get("command") or ev.get("input") or ""
        drivers.append({
            "event_index": ev["index"],
            "tool_name": ev.get("tool_name"),
            "output_chars": ev.get("output_chars"),
            "gen_cost": 0.0,
            "ctx_cost": 0.0,
            "total": ev.get("est_cost_attributed") or 0.0,
            "preview": one_line(redact_text(str(preview), do_redact), 120),
        })
    # Fill per-event generation/context split exactly.
    gen_by_event: dict[int, float] = collections.defaultdict(float)
    ctx_by_event: dict[int, float] = collections.defaultdict(float)
    for mrec in priced:
        tool_indices = [i for i in mrec.get("event_indices") or []
                        if i in event_by_index]
        if not tool_indices:
            continue
        weights = [max(1, int(event_by_index[i].get("input_chars") or 0))
                   for i in tool_indices]
        weight_sum = sum(weights)
        gen = gen_of(mrec)
        for idx, weight in zip(tool_indices, weights):
            gen_by_event[idx] += gen * weight / weight_sum
    for ev in tool_events:
        mi = int(ev.get("message_index") or 0)
        ctx_by_event[ev["index"]] += (_tool_context_weight(ev) *
                                      factor_after.get(mi, 0.0))
    for driver in drivers:
        idx = driver["event_index"]
        driver["gen_cost"] = gen_by_event.get(idx, 0.0)
        driver["ctx_cost"] = ctx_by_event.get(idx, 0.0)

    loop_set: set[int] = set()
    for group in loops or []:
        loop_set.update(int(i) for i in (group.get("event_indices") or [])[1:])
    retry_set = {int(r["next_event_index"]) for r in retries or []
                 if r.get("next_event_index") is not None}
    union = loop_set | retry_set
    union = {i for i in union if i in event_by_index}
    loop_set &= event_by_index.keys()
    retry_set &= event_by_index.keys()

    def cost_of(indices: set[int]) -> float:
        return sum(float(event_by_index[i].get("est_cost_attributed") or 0.0)
                   for i in indices)

    waste_cost = cost_of(union)
    result["cost_by_tool"] = by_tool
    result["cost_drivers"] = drivers
    result["waste"] = {
        "event_count": len(union),
        "attributed_cost": waste_cost,
        "share_of_session": (waste_cost / total) if total else 0.0,
        "event_indices": sorted(union),
        "loops": {"event_count": len(loop_set),
                  "attributed_cost": cost_of(loop_set)},
        "retries": {"event_count": len(retry_set),
                    "attributed_cost": cost_of(retry_set)},
        "both": {"event_count": len(loop_set & retry_set),
                 "attributed_cost": cost_of(loop_set & retry_set)},
        "skipped_unpriced_messages": pricing_ctx.get("skipped_messages", 0),
    }

    heavy = []
    for mrec in assistant:
        tokens = mrec.get("tokens") or {}
        reasoning = int(tokens.get("reasoning") or 0)
        output = int(tokens.get("output") or 0)
        generation = reasoning + output
        share = (reasoning / generation) if generation else 0.0
        visible = int(mrec.get("text_chars") or 0)
        for idx in mrec.get("event_indices") or []:
            ev = events[idx] if 0 <= idx < len(events) else {}
            if ev.get("event_type") == "tool":
                visible += int(ev.get("input_chars") or 0)
        if (share >= REASONING_HEAVY_SHARE and
                reasoning >= REASONING_HEAVY_TOKENS and
                visible < REASONING_HEAVY_VISIBLE_CHARS):
            heavy.append({
                "message_index": mrec["message_index"],
                "reasoning_tokens": reasoning,
                "output_tokens": output,
                "generation_tokens": generation,
                "reasoning_share": share,
                "visible_chars": visible,
                "est_cost": mrec.get("est_cost"),
            })
    result["reasoning_heavy_messages"] = heavy
    return result


# ---------------------------------------------------------------------------
# findings: plain-English rules over the computed stats (Phase 3)
# ---------------------------------------------------------------------------


def _finding(rule_id: str, severity: str, title: str, detail: str,
             event_indices: Optional[list[int]] = None,
             message_indices: Optional[list[int]] = None,
             est_cost_usd: Optional[float] = None) -> dict:
    return {
        "id": rule_id,
        "severity": severity,
        "title": one_line(title, 160),
        "detail": one_line(detail, 300),
        "evidence": {
            "event_indices": sorted(set(event_indices or [])),
            "message_indices": sorted(set(message_indices or [])),
        },
        "est_cost_usd": est_cost_usd,
    }


def _event_cost(events: list[dict], indices: list[int]) -> float:
    by_index = {e["index"]: e for e in events}
    total = 0.0
    for idx in set(indices):
        ev = by_index.get(idx)
        if ev:
            total += float(ev.get("est_cost_attributed") or 0.0)
    return total


def _rule_waste_share(stats, events, message_records, config):
    total = (stats.get("cost") or {}).get("estimated_total")
    waste = stats.get("waste") or {}
    if not total:
        return []
    share = float(waste.get("share_of_session") or 0.0)
    thresholds = config["waste_share"]
    if share >= thresholds["high"]:
        severity = "high"
    elif share >= thresholds["medium"]:
        severity = "medium"
    else:
        return []
    return [_finding(
        "waste_share", severity,
        "Estimated spend lost to loops and retries",
        f"{share:.1%} of estimated cost was attributed to repeated calls or "
        f"retry-after-error events.",
        event_indices=waste.get("event_indices") or [],
        est_cost_usd=float(waste.get("attributed_cost") or 0.0),
    )]


def _rule_repeat_reads(stats, events, message_records, config):
    minimum = config["repeat_reads"]["min_count"]
    grouped: dict[str, list[int]] = collections.defaultdict(list)
    for item in stats.get("files_read") or []:
        path = str(item.get("path") or "")
        idx = item.get("event_index")
        if path and isinstance(idx, int):
            grouped[path].append(idx)
    findings = []
    for path, indices in grouped.items():
        if len(indices) < minimum:
            continue
        safe = one_line(redact_text(path), 120)
        findings.append(_finding(
            "repeat_reads", "medium",
            "The same file was read repeatedly",
            f"`{safe}` was read {len(indices)} times.",
            event_indices=indices,
            est_cost_usd=_event_cost(events, indices),
        ))
    return findings


def _rule_identical_retry(stats, events, message_records, config):
    minimum = config["identical_retry"]["min_count"]
    by_index = {e["index"]: e for e in events}
    pairs = []
    for retry in stats.get("retries_after_error") or []:
        err = by_index.get(retry.get("error_event_index"))
        nxt = by_index.get(retry.get("next_event_index"))
        if not err or not nxt:
            continue
        err_payload = (err.get("command") or err.get("input") or "").strip()
        nxt_payload = (nxt.get("command") or nxt.get("input") or "").strip()
        if not err_payload or err_payload != nxt_payload:
            continue
        if (err.get("tool_name") or "") != (nxt.get("tool_name") or ""):
            continue
        pairs.append((err["index"], nxt["index"]))
    if len(pairs) < minimum:
        return []
    event_indices = [i for pair in pairs for i in pair]
    preview = ""
    if pairs:
        first = by_index.get(pairs[0][1]) or {}
        preview = one_line(redact_text(
            first.get("command") or first.get("input") or ""), 100)
    return [_finding(
        "identical_retry", "medium",
        "Failures were retried with an identical command",
        f"{len(pairs)} error(s) were followed by the same command"
        + (f": `{preview}`" if preview else "."),
        event_indices=event_indices,
        est_cost_usd=_event_cost(events, [p[1] for p in pairs]),
    )]


def _rule_phase_concentration(stats, events, message_records, config):
    threshold = config["phase_concentration"]["share"]
    total = (stats.get("cost") or {}).get("estimated_total")
    if not total:
        return []
    best = None
    for phase in stats.get("phases") or []:
        value = float(phase.get("est_cost_assigned") or 0.0)
        if best is None or value > best[1]:
            best = (phase.get("name"), value, phase)
    if not best or best[1] <= threshold * total:
        return []
    name, value, phase = best
    start = phase.get("start_event")
    end = phase.get("end_event_exclusive")
    message_indices = []
    for mrec in message_records:
        indices = mrec.get("event_indices") or []
        if indices and isinstance(start, int) and isinstance(end, int) \
                and start <= indices[0] < end:
            message_indices.append(mrec["message_index"])
    return [_finding(
        "phase_concentration", "info",
        "Estimated cost is concentrated in one phase",
        f"Phase `{_cell(name, 60)}` accounts for {value / total:.1%} of "
        f"estimated cost.",
        message_indices=message_indices,
        est_cost_usd=value,
    )]


def _rule_reasoning_heavy(stats, events, message_records, config):
    threshold = config["reasoning_heavy"]["output_share"]
    heavy = stats.get("reasoning_heavy_messages") or []
    token_share = float((stats.get("tokens") or {}).get(
        "reasoning_share_of_output") or 0.0)
    if not heavy and token_share < threshold:
        return []
    indices = [m["message_index"] for m in heavy]
    cost = sum(float(m.get("est_cost") or 0.0) for m in heavy)
    detail = (f"{len(heavy)} message(s) are mostly reasoning"
              if heavy else
              f"Reasoning is {token_share:.1%} of output plus reasoning tokens")
    return [_finding(
        "reasoning_heavy", "low",
        "Reasoning dominates generation",
        detail + ".",
        message_indices=indices,
        est_cost_usd=cost if heavy else None,
    )]


def _rule_low_cache_hit(stats, events, message_records, config):
    thresholds = config["low_cache_hit"]
    assistant_count = int((stats.get("counts") or {}).get(
        "roles", {}).get("assistant", 0))
    if assistant_count < thresholds["min_messages"]:
        return []
    hit_ratio = float((stats.get("cache") or {}).get("hit_ratio") or 0.0)
    if hit_ratio >= thresholds["max_hit_ratio"]:
        return []
    return [_finding(
        "low_cache_hit", "medium",
        "Cache reuse is low",
        f"Cache hit ratio is {hit_ratio:.1%} over {assistant_count} assistant "
        f"messages.",
    )]


def _rule_big_output_carry(stats, events, message_records, config):
    total = (stats.get("cost") or {}).get("estimated_total")
    if not total:
        return []
    threshold = config["big_output_carry"]["share"]
    candidates = []
    for ev in events:
        if ev.get("event_type") != "tool":
            continue
        carry = float(ev.get("est_cost_ctx") or 0.0)
        if carry >= threshold * total:
            candidates.append((carry, ev))
    candidates.sort(key=lambda item: (-item[0], item[1]["index"]))
    findings = []
    for carry, ev in candidates[:config["big_output_carry"]["max_findings"]]:
        preview = one_line(redact_text(
            ev.get("command") or ev.get("input") or ""), 100)
        findings.append(_finding(
            "big_output_carry", "medium",
            "A large tool output is expensive to carry in context",
            f"Event [{ev['index']}] ({ev.get('tool_name')}, "
            f"{human_int(ev.get('output_chars'))} output chars) carries "
            f"{carry / total:.1%} of estimated cost"
            + (f": `{preview}`" if preview else "."),
            event_indices=[ev["index"]],
            est_cost_usd=carry,
        ))
    return findings


def _rule_unpriced_models(stats, events, message_records, config):
    models = ((stats.get("cost") or {}).get("pricing") or {}).get(
        "unpriced_models") or []
    if not models:
        return []
    safe = ", ".join(f"`{_cell(m, 60)}`" for m in models[:10])
    return [_finding(
        "unpriced_models", "high",
        "Some models have no price",
        f"The estimate is incomplete: {len(models)} model(s) are unpriced: {safe}.",
    )]


def _rule_calibration_drift(stats, events, message_records, config):
    cal = ((stats.get("cost") or {}).get("calibration") or {})
    drift = cal.get("mean_abs_pct_drift")
    if drift is None or float(drift) <= config["calibration_drift"]["max_mean_abs_pct"]:
        return []
    return [_finding(
        "calibration_drift", "medium",
        "Estimated costs drift from recorded costs",
        f"Mean absolute drift is {float(drift):.1%} across "
        f"{cal.get('messages_compared', 0)} messages; check the "
        f"reasoning_policy setting.",
    )]


def _rule_error_rate(stats, events, message_records, config):
    thresholds = config["error_rate"]
    counts = stats.get("counts") or {}
    calls = int(counts.get("tool_calls") or 0)
    errors = int(counts.get("errors") or 0)
    if calls < thresholds["min_calls"]:
        return []
    rate = errors / calls
    if rate < thresholds["min_rate"]:
        return []
    indices = [e["event_index"] for e in (stats.get("errors") or [])
               if isinstance(e.get("event_index"), int)]
    return [_finding(
        "error_rate", "medium",
        "Tool calls fail often",
        f"{errors} of {calls} tool calls failed ({rate:.1%}).",
        event_indices=indices,
    )]


_FINDING_RULES = (
    _rule_waste_share,
    _rule_repeat_reads,
    _rule_identical_retry,
    _rule_phase_concentration,
    _rule_reasoning_heavy,
    _rule_low_cache_hit,
    _rule_big_output_carry,
    _rule_unpriced_models,
    _rule_calibration_drift,
    _rule_error_rate,
)

_PRICING_RULES = {"waste_share", "phase_concentration", "big_output_carry",
                  "unpriced_models", "calibration_drift"}


def build_findings(stats: dict, events: list[dict],
                   message_records: list[dict]) -> list[dict]:
    """Run the finding rules and return a deterministic, prioritised list."""
    pricing_supplied = bool(((stats.get("cost") or {}).get("pricing") or {}).get(
        "supplied"))
    findings: list[dict] = []
    for rule in _FINDING_RULES:
        name = rule.__name__.replace("_rule_", "")
        if name in _PRICING_RULES and not pricing_supplied:
            continue
        try:
            findings.extend(rule(stats, events, message_records,
                                 FINDINGS_CONFIG))
        except Exception:
            # A finding rule must never break the run.
            continue
    if not pricing_supplied:
        findings.append(_finding(
            "no_pricing", "info",
            "No pricing supplied; cost-based findings skipped",
            "Pass `--pricing PATH` to enable cost, waste and calibration "
            "findings.",
        ))

    def sort_key(f: dict) -> tuple:
        cost = f.get("est_cost_usd")
        return (
            SEVERITY_ORDER.get(f.get("severity"), 9),
            -(float(cost) if isinstance(cost, (int, float)) else -1.0),
            str(f.get("id")),
            tuple(f.get("evidence", {}).get("event_indices") or []),
            tuple(f.get("evidence", {}).get("message_indices") or []),
            str(f.get("title")),
        )

    findings.sort(key=sort_key)
    return findings


def tool_status(part: dict, state: dict) -> str:
    status = state.get("status") or part.get("status")
    if state.get("error") or part.get("error"):
        return "error"
    if not status:
        return "unknown"
    return str(status)


def extract_error(part: dict, state: dict) -> str:
    for value in (state.get("error"), part.get("error"),
                  (part.get("metadata") or {}).get("error")
                  if isinstance(part.get("metadata"), dict) else None):
        if not value:
            continue
        if isinstance(value, dict):
            msg = value.get("message") or value.get("error") or value.get("type")
            if msg:
                return str(msg)
            return text_of(value)
        return str(value)
    if tool_status(part, state) in ("error", "failed"):
        text = tool_output_text(state)
        return text or "tool failed without a recorded error"
    return ""


def tool_output_text(state: dict) -> str:
    chunks: list[str] = []
    content = state.get("content")
    if isinstance(content, str):
        chunks.append(content)
    elif isinstance(content, list):
        for item in content:
            if isinstance(item, str):
                chunks.append(item)
            elif isinstance(item, dict):
                itype = item.get("type")
                if itype == "text" or "text" in item:
                    chunks.append(str(item.get("text") or ""))
                elif itype == "file":
                    chunks.append(
                        f"[file {item.get('filename') or item.get('name') or '?'}]")
                else:
                    chunks.append(text_of(item, pretty=False))
            else:
                chunks.append(str(item))
    for key in ("output", "stdout", "stderr", "result", "message"):
        value = state.get(key)
        if value:
            if isinstance(value, (dict, list)):
                chunks.append(text_of(value))
            else:
                chunks.append(str(value))
    return "\n".join(c for c in chunks if c)


def extract_tool_input(part: dict, state: dict) -> Any:
    for value in (state.get("input"), state.get("args"), part.get("input"),
                  part.get("args"), part.get("arguments")):
        if value is not None:
            return value
    return {}


def extract_command(name: str, tool_input: Any) -> str:
    if isinstance(tool_input, str):
        return tool_input
    if not isinstance(tool_input, dict):
        return ""
    for key in ("command", "cmd", "script", "shell", "input"):
        value = tool_input.get(key)
        if isinstance(value, str) and value.strip():
            return value
    args = tool_input.get("args")
    if isinstance(args, list) and args and all(isinstance(x, str) for x in args):
        return " ".join(args)
    return ""


def extract_paths(tool_input: Any) -> list[str]:
    if not isinstance(tool_input, dict):
        return []
    values = []
    for key in ("path", "filePath", "file_path", "filename", "file",
                "target", "target_file", "absolute_path"):
        value = tool_input.get(key)
        if isinstance(value, str):
            values.append(value)
    for key in ("paths", "files"):
        value = tool_input.get(key)
        if isinstance(value, list):
            values.extend(str(x) for x in value if isinstance(x, str))
    return values


def summarize_files(files: Any) -> list[dict]:
    out = []
    for f in as_list(files):
        if not isinstance(f, dict):
            continue
        data = f.get("data")
        size = len(data) if isinstance(data, str) else 0
        if isinstance(data, str) and f.get("encoding") == "base64":
            size = int(size * 3 / 4)
        source = f.get("source") if isinstance(f.get("source"), dict) else {}
        out.append({
            "name": f.get("name") or f.get("filename") or f.get("path"),
            "mime": f.get("mime") or f.get("mimeType"),
            "size_chars": size,
            "source": source.get("uri") or source.get("path"),
            "mention": one_line(f.get("mention"), 120) if f.get("mention") else "",
        })
    return out


# ---------------------------------------------------------------------------
# core parsing
# ---------------------------------------------------------------------------


def _part_duration_ms(part: dict, msg_time: dict) -> int:
    pt = part.get("time") if isinstance(part.get("time"), dict) else {}
    try:
        start = pt.get("created") or msg_time.get("created")
        end = pt.get("completed") or pt.get("ran")
        if isinstance(start, (int, float)) and isinstance(end, (int, float)) and end >= start:
            return int(end - start)
    except Exception:
        pass
    return 0


def _message_duration_ms(message: dict) -> int:
    mt = message.get("time") if isinstance(message.get("time"), dict) else {}
    try:
        start = mt.get("created")
        end = mt.get("completed") or mt.get("updated")
        if isinstance(start, (int, float)) and isinstance(end, (int, float)) and end >= start:
            return int(end - start)
    except Exception:
        pass
    return 0


def parse_session(info: dict, messages: list, fmt: dict, path: str,
                  max_chars: int = DEFAULT_MAX_CHARS,
                  do_redact: bool = True) -> dict:
    """Normalize a session into events, message records and full-text side stores."""
    events: list[dict] = []
    full_store: dict[int, dict] = {}
    malformed: list[dict] = []
    unrecognized: list[dict] = []
    message_records: list[dict] = []
    errors: list[dict] = []

    def add_event(ev: dict, full_input: str = "", full_output: str = "",
                  full_command: str = "", full_error: str = "") -> None:
        ev["index"] = len(events)
        ev["input"] = truncate(redact_text(full_input, do_redact), max_chars)
        ev["output"] = truncate(redact_text(full_output, do_redact), max_chars)
        ev["error"] = truncate(redact_text(full_error, do_redact), max_chars)
        ev["command"] = truncate(redact_text(full_command, do_redact), max_chars)
        ev["input_chars"] = len(full_input)
        ev["output_chars"] = len(full_output)
        ev["error_chars"] = len(full_error)
        ev["command_chars"] = len(full_command)
        full_store[ev["index"]] = {
            "input": full_input, "output": full_output,
            "command": full_command, "error": full_error,
        }
        events.append(ev)

    for mi, message in enumerate(messages):
        try:
            if not isinstance(message, dict):
                raise ValueError(f"message is {type(message).__name__}, not an object")
            role = normalize_role(message)
            mid = str(message.get("id") or f"message-{mi}")
            mt = message.get("time") if isinstance(message.get("time"), dict) else {}
            toks = normalize_tokens(message.get("tokens"))
            cost = message.get("cost") if isinstance(message.get("cost"), (int, float)) else 0
            model = message.get("model") if isinstance(message.get("model"), dict) else {}
            duration = _message_duration_ms(message)
            parts = message_parts(message)
            mrec = {
                "message_index": mi,
                "message_id": mid,
                "role": role,
                "agent": message.get("agent"),
                "model": model,
                "tokens": toks,
                "tokens_total": tokens_total(toks),
                "cost": cost,
                "duration_ms": duration,
                "created_ms": mt.get("created"),
                "completed_ms": mt.get("completed"),
                "created_iso": ms_to_iso(mt.get("created")),
                "completed_iso": ms_to_iso(mt.get("completed")),
                "part_count": len(parts),
                "event_indices": [],
                "tool_names": [],
                "text_chars": 0,
                "reasoning_chars": 0,
                "tool_output_chars": 0,
            }
            message_records.append(mrec)
            common = {
                "message_index": mi,
                "message_id": mid,
                "role": role,
                "agent": message.get("agent"),
                "model_id": model.get("id"),
                "model_provider": model.get("providerID"),
                "model_variant": model.get("variant"),
                "tokens_input": toks["input"],
                "tokens_output": toks["output"],
                "tokens_reasoning": toks["reasoning"],
                "tokens_cache_read": toks["cache_read"],
                "tokens_cache_write": toks["cache_write"],
                "tokens_total": tokens_total(toks),
                "cost": cost,
                "message_duration_ms": duration,
                "message_created_ms": mt.get("created"),
                "message_completed_ms": mt.get("completed"),
            }

            if role in ("user", "human"):
                files = summarize_files(message.get("files"))
                text = message.get("text")
                if text is None:
                    text = "\n".join(
                        str(p.get("text", "")) for p in parts
                        if isinstance(p, dict) and p.get("type") == "text")
                ev = dict(common)
                ev.update({
                    "event_type": "user_message",
                    "part_index": None,
                    "part_type": "user",
                    "tool_name": "",
                    "tool_id": "",
                    "status": "completed",
                    "timestamp_ms": mt.get("created"),
                    "timestamp": ms_to_iso(mt.get("created")),
                    "duration_ms": 0,
                    "files": files,
                    "files_count": len(files),
                    "agents": message.get("agents") or [],
                    "is_first_part": True,
                    "message_part_count": 1,
                })
                add_event(ev, full_output=str(text or ""))
                mrec["event_indices"].append(ev["index"])
                mrec["text_chars"] += len(str(text or ""))

            elif role in ("idle", "stop"):
                ev = dict(common)
                ev.update({
                    "event_type": "idle",
                    "part_index": None,
                    "part_type": role,
                    "tool_name": "",
                    "tool_id": "",
                    "status": str(message.get("outcome") or "idle"),
                    "timestamp_ms": mt.get("created"),
                    "timestamp": ms_to_iso(mt.get("created")),
                    "duration_ms": 0,
                    "is_first_part": True,
                    "message_part_count": 1,
                })
                add_event(ev, full_output=str(message.get("outcome") or ""))
                mrec["event_indices"].append(ev["index"])

            elif role in ("assistant", "ai", "model"):
                if not parts and message.get("text"):
                    parts = [{"type": "text", "text": message.get("text")}]
                if not parts:
                    ev = dict(common)
                    ev.update({
                        "event_type": "assistant_empty",
                        "part_index": None,
                        "part_type": "assistant",
                        "tool_name": "",
                        "tool_id": "",
                        "status": str(message.get("finish") or "empty"),
                        "timestamp_ms": mt.get("created"),
                        "timestamp": ms_to_iso(mt.get("created")),
                        "duration_ms": duration,
                        "is_first_part": True,
                        "message_part_count": 0,
                    })
                    add_event(ev)
                    mrec["event_indices"].append(ev["index"])
                for pi, part in enumerate(parts):
                    if not isinstance(part, dict):
                        ev = dict(common)
                        ev.update({
                            "event_type": "unrecognized",
                            "part_index": pi,
                            "part_type": "<non-dict>",
                            "tool_name": "",
                            "tool_id": "",
                            "status": "unparsed",
                            "timestamp_ms": mt.get("created"),
                            "timestamp": ms_to_iso(mt.get("created")),
                            "duration_ms": 0,
                            "is_first_part": pi == 0,
                            "message_part_count": len(parts),
                        })
                        add_event(ev, full_output=repr(part))
                        mrec["event_indices"].append(ev["index"])
                        unrecognized.append({
                            "event_index": ev["index"], "message_id": mid,
                            "part_type": "<non-dict>", "keys": [],
                            "reason": "part was not a JSON object",
                            "sample": one_line(repr(part), 180),
                        })
                        continue

                    ptype = classify_part(part)
                    pt = part.get("time") if isinstance(part.get("time"), dict) else {}
                    dur = _part_duration_ms(part, mt)
                    ts = pt.get("created") or mt.get("created")
                    base = dict(common)
                    base.update({
                        "part_index": pi,
                        "part_type": ptype,
                        "timestamp_ms": ts,
                        "timestamp": ms_to_iso(ts),
                        "duration_ms": dur,
                        "is_first_part": pi == 0,
                        "message_part_count": len(parts),
                        "part_keys": sorted(part.keys()),
                    })

                    if ptype == "tool":
                        state = part.get("state") if isinstance(part.get("state"), dict) else {}
                        tool_name = str(part.get("name") or part.get("tool") or "unknown")
                        tool_input = extract_tool_input(part, state)
                        command = extract_command(tool_name, tool_input)
                        output = tool_output_text(state)
                        err = extract_error(part, state)
                        status = tool_status(part, state)
                        full_input = text_of(tool_input)
                        ev = dict(base)
                        ev.update({
                            "event_type": "tool",
                            "tool_name": tool_name,
                            "tool_id": str(part.get("id") or state.get("id") or ""),
                            "status": status,
                            "executed": part.get("executed"),
                            "tool_metadata": state.get("metadata") if isinstance(
                                state.get("metadata"), dict) else {},
                        })
                        add_event(ev, full_input=full_input, full_output=output,
                                  full_command=command, full_error=err)
                        mrec["event_indices"].append(ev["index"])
                        mrec["tool_names"].append(tool_name)
                        mrec["tool_output_chars"] += len(output)
                        if status in ("error", "failed") or err:
                            errors.append({
                                "event_index": ev["index"],
                                "message_id": mid,
                                "tool_name": tool_name,
                                "tool_id": ev["tool_id"],
                                "status": status,
                                "error": one_line(err, 300),
                                "command": one_line(command, 220),
                                "input": one_line(full_input, 220),
                            })

                    elif ptype in ("reasoning", "text", "thinking", "analysis"):
                        text = (part.get("text") or part.get("summary")
                                or part.get("content") or "")
                        if not isinstance(text, str):
                            text = text_of(text)
                        ev = dict(base)
                        ev.update({
                            "event_type": "reasoning" if ptype in (
                                "reasoning", "thinking", "analysis") else "text",
                            "tool_name": "",
                            "tool_id": "",
                            "status": "completed",
                        })
                        if isinstance(part.get("native"), dict):
                            ev["native_reasoning_field"] = part["native"].get("reasoningField")
                        add_event(ev, full_output=text)
                        mrec["event_indices"].append(ev["index"])
                        if ev["event_type"] == "reasoning":
                            mrec["reasoning_chars"] += len(text)
                        else:
                            mrec["text_chars"] += len(text)

                    elif ptype in ("compaction",):
                        ev = dict(base)
                        ev.update({
                            "event_type": "compaction",
                            "tool_name": "",
                            "tool_id": "",
                            "status": str(part.get("status") or "completed"),
                        })
                        add_event(ev, full_output=text_of(part))
                        mrec["event_indices"].append(ev["index"])

                    elif ptype in ("file", "patch"):
                        ev = dict(base)
                        ev.update({
                            "event_type": ptype,
                            "tool_name": "",
                            "tool_id": "",
                            "status": "completed",
                        })
                        add_event(ev, full_input=text_of(part.get("input") or ""),
                                  full_output=text_of(part))
                        mrec["event_indices"].append(ev["index"])

                    else:
                        ev = dict(base)
                        ev.update({
                            "event_type": "unrecognized",
                            "tool_name": "",
                            "tool_id": "",
                            "status": "unrecognized",
                        })
                        add_event(ev, full_output=text_of(part))
                        mrec["event_indices"].append(ev["index"])
                        unrecognized.append({
                            "event_index": ev["index"], "message_id": mid,
                            "part_type": ptype, "keys": sorted(part.keys()),
                            "reason": "unknown part type (preserved, not parsed)",
                            "sample": one_line(text_of(part), 180),
                        })

            else:
                # system/developer/other roles: keep a bounded record
                ev = dict(common)
                ev.update({
                    "event_type": "message",
                    "part_index": None,
                    "part_type": role,
                    "tool_name": "",
                    "tool_id": "",
                    "status": "completed",
                    "timestamp_ms": mt.get("created"),
                    "timestamp": ms_to_iso(mt.get("created")),
                    "duration_ms": duration,
                    "is_first_part": True,
                    "message_part_count": len(parts),
                })
                add_event(ev, full_output=str(message.get("text") or text_of(parts)))
                mrec["event_indices"].append(ev["index"])

        except Exception as exc:
            malformed.append({
                "message_index": mi,
                "message_id": message.get("id") if isinstance(message, dict) else None,
                "error": f"{type(exc).__name__}: {exc}",
                "traceback_tail": traceback.format_exc().splitlines()[-3:],
            })
            continue

    return {
        "events": events,
        "full_store": full_store,
        "malformed_messages": malformed,
        "unrecognized_parts": unrecognized,
        "message_records": message_records,
        "errors": errors,
    }


# ---------------------------------------------------------------------------
# generic detectors (no skill knowledge)
# ---------------------------------------------------------------------------

SHELL_NAMES = {"shell", "bash", "sh", "zsh", "terminal", "exec", "run",
               "command", "cmd", "process"}
READ_NAMES = {"read", "view", "open", "open_file", "read_file", "cat_file"}
WRITE_NAMES = {"write", "edit", "patch", "multiedit", "apply_patch",
               "create", "create_file", "write_file", "replace"}
SEARCH_NAMES = {"grep", "glob", "search", "find", "rg", "ripgrep"}


def is_shell_tool(name: str) -> bool:
    return (name or "").lower() in SHELL_NAMES or bool(
        re.search(r"(bash|shell|terminal|exec|command)", name or "", re.I))


def is_read_tool(name: str) -> bool:
    return (name or "").lower() in READ_NAMES


def is_write_tool(name: str) -> bool:
    return (name or "").lower() in WRITE_NAMES


def _clean_path(path: str) -> str:
    if not path:
        return ""
    p = path.strip().strip("'\"`").rstrip(".,);]")
    p = p.replace("\\", "/")
    if not p or p in ("/dev/null", "null", "-", "NUL", "=", "=="):
        return ""
    if p.startswith("=") or ("=" in p and "/" not in p):
        return ""
    if p.startswith("$") or p.startswith("<") or p.startswith("("):
        return ""
    if len(p) > 300:
        return ""
    if re.fullmatch(r"[0-9eE.+-]+:?", p):
        return ""
    return p


def _path_like(token: str) -> bool:
    if not token or token.startswith("-"):
        return False
    if token in ("|", "&&", "||", ";", ">", ">>"):
        return False
    if token.startswith(("http://", "https://", "file://")):
        return True
    return ("/" in token or "." in token) and not token.startswith("--")


def _shell_tokens(segment: str) -> list[str]:
    try:
        return shlex.split(segment, posix=True)
    except Exception:
        return segment.split()


def reads_from_command(command: str) -> list[str]:
    if not command:
        return []
    out = []
    pattern = re.compile(
        r"(?:^|[;&|]\s*|\b)(cat|head|tail|less|more|sed|awk|grep|rg)\s+([^\n;&|]+)",
        re.I)
    for m in pattern.finditer(command):
        cmd = m.group(1).lower()
        body = m.group(2)
        tokens = _shell_tokens(body)
        candidates = []
        for tok in tokens:
            if tok.startswith("-"):
                continue
            if re.fullmatch(r"\d+(?:,\d+)?[a-z]?", tok):
                continue
            if _path_like(tok):
                candidates.append(tok)
        if not candidates:
            continue
        if cmd in ("sed", "awk"):
            out.append(candidates[-1])
        elif cmd in ("grep", "rg"):
            out.append(candidates[-1])
        elif cmd in ("head", "tail"):
            out.append(candidates[-1])
        else:
            out.extend(candidates)
    # explicit "read" style commands are already covered by the read tool
    return sorted(set(_clean_path(p) for p in out if _clean_path(p)))


def writes_from_command(command: str) -> list[str]:
    if not command:
        return []
    out = []

    def add(p: str) -> None:
        p = _clean_path(p)
        if p:
            out.append(p)

    for m in re.finditer(r"(?:^|\s)(?:>>?|1>>?|2>>?)\s*([^\s|;&<>]+)", command):
        add(m.group(1))
    for m in re.finditer(r"(?:^|\s)tee(?:\s+-a)?\s+([^\s|;&]+)", command):
        add(m.group(1))
    # Only genuine output flags.  Inputs such as --skeleton/--intake/--fill are
    # deliberately excluded: treating them as writes inflated files_written.
    for m in re.finditer(r"(?:^|\s)(?:--out|--output|--report|--validation-out|"
                         r"--write|--result)\s+([^\s|;&]+)", command):
        add(m.group(1))
    # Bare -o is an output only when not a tool's own flag (unzip/apt/curl -o).
    if not re.search(r"\b(?:unzip|apt-get|apt|curl|wget)\b", command):
        for m in re.finditer(r"(?:^|\s)-o\s+([^\s|;&]+)", command):
            add(m.group(1))
    for m in re.finditer(r"(?:^|\s)(?:cp|mv)\s+(?:-[^\s]+\s+)*"
                         r"([^\s|;&]+)\s+([^\s|;&]+)", command):
        add(m.group(2))
    for m in re.finditer(r"\bopen\(\s*['\"]([^'\"]+)['\"]\s*,\s*['\"][wa+]", command):
        add(m.group(1))
    for m in re.finditer(r"\bPath\(\s*['\"]([^'\"]+)['\"]\s*\)\s*\.write_text", command):
        add(m.group(1))
    for m in re.finditer(r"\bsed\s+-i[^\s]*\s+[^\s]+\s+([^\s|;&]+)", command):
        add(m.group(1))
    for m in re.finditer(r"\btouch\s+([^\s|;&]+)", command):
        add(m.group(1))
    seen = set()
    uniq = []
    for p in out:
        if p not in seen:
            seen.add(p)
            uniq.append(p)
    return uniq


def paths_from_patch(text: str) -> list[str]:
    out = []
    for pat in (r"^\+\+\+\s+(?:b/)?(.+)$", r"^\*\*\*\s+(?:Update|Add|Delete) File:\s*(.+)$",
                r"^---\s+a/(.+)$"):
        for m in re.finditer(pat, text or "", re.M):
            p = _clean_path(m.group(1).strip())
            if p:
                out.append(p)
    return sorted(set(out))


def detect_files(events: list[dict], full_store: dict,
                 do_redact: bool = True) -> tuple[list[dict], list[dict]]:
    reads: list[dict] = []
    writes: list[dict] = []
    seen_r = set()
    seen_w = set()

    def add_read(idx: int, path: str, via: str) -> None:
        p = _clean_path(path)
        if not p or p.startswith("file://"):
            return
        key = (idx, p)
        if key in seen_r:
            return
        seen_r.add(key)
        safe = redact_text(p, do_redact)
        reads.append({"event_index": idx, "path": safe, "via": via})
        events[idx].setdefault("files_read", []).append(safe)

    def add_write(idx: int, path: str, via: str) -> None:
        p = _clean_path(path)
        if not p or p.startswith("file://"):
            return
        key = (idx, p)
        if key in seen_w:
            return
        seen_w.add(key)
        safe = redact_text(p, do_redact)
        writes.append({"event_index": idx, "path": safe, "via": via})
        events[idx].setdefault("files_written", []).append(safe)

    for ev in events:
        idx = ev["index"]
        if ev.get("event_type") != "tool":
            if ev.get("event_type") == "file":
                text = full_store.get(idx, {}).get("output", "")
                for p in paths_from_patch(text):
                    add_read(idx, p, "file-part")
            if ev.get("event_type") == "patch":
                text = full_store.get(idx, {}).get("output", "")
                for p in paths_from_patch(text):
                    add_write(idx, p, "patch-part")
            continue
        name = ev.get("tool_name") or ""
        command = full_store.get(idx, {}).get("command", "")
        input_text = full_store.get(idx, {}).get("input", "")
        paths = extract_paths_from_input_text(input_text)
        if is_read_tool(name):
            for p in paths:
                add_read(idx, p, name)
        if is_write_tool(name):
            for p in paths:
                add_write(idx, p, name)
        if is_shell_tool(name) or command:
            for p in reads_from_command(command):
                add_read(idx, p, "shell")
            for p in writes_from_command(command):
                add_write(idx, p, "shell")
    return reads, writes


def extract_paths_from_input_text(input_text: str) -> list[str]:
    try:
        obj = json.loads(input_text)
        return extract_paths(obj)
    except Exception:
        return []


def detect_shell_commands(events: list[dict], full_store: dict) -> list[dict]:
    out = []
    for ev in events:
        if ev.get("event_type") != "tool":
            continue
        name = ev.get("tool_name") or ""
        command = full_store.get(ev["index"], {}).get("command", "")
        if not command and not is_shell_tool(name):
            continue
        out.append({
            "event_index": ev["index"],
            "message_id": ev.get("message_id"),
            "tool_name": name,
            "status": ev.get("status"),
            "duration_ms": ev.get("duration_ms"),
            "command": truncate(command, 500),
            "command_chars": len(command),
        })
    return out


def _tool_signature(ev: dict, full_store: dict) -> str:
    name = ev.get("tool_name") or ""
    inp = full_store.get(ev["index"], {}).get("input", "")
    cmd = full_store.get(ev["index"], {}).get("command", "")
    payload = cmd if cmd else inp
    payload = re.sub(r"\s+", " ", payload).strip()
    h = hashlib.sha1(payload.encode("utf-8", "replace")).hexdigest()[:16]
    return f"{name}|{h}"


def _fuzzy_command(ev: dict, full_store: dict) -> str:
    cmd = full_store.get(ev["index"], {}).get("command", "")
    if not cmd:
        cmd = full_store.get(ev["index"], {}).get("input", "")
    cmd = re.sub(r"\s+", " ", cmd).strip()
    cmd = re.sub(r"/content/chat/\S+", "<path>", cmd)
    cmd = re.sub(r"\b\d+(?:\.\d+)?\b", "<n>", cmd)
    return cmd


def detect_loops(events: list[dict], full_store: dict) -> list[dict]:
    tools = [e for e in events if e.get("event_type") == "tool"]
    exact: dict[str, list[int]] = collections.defaultdict(list)
    for ev in tools:
        exact[_tool_signature(ev, full_store)].append(ev["index"])

    groups = []
    for sig, indices in exact.items():
        if len(indices) > 1:
            first = events[indices[0]]
            groups.append({
                "kind": "exact",
                "tool_name": first.get("tool_name"),
                "count": len(indices),
                "event_indices": indices,
                "sample": one_line(full_store.get(indices[0], {}).get("command")
                                   or full_store.get(indices[0], {}).get("input"), 240),
            })

    # Near-identical shell calls (same tool, command similarity >= 0.92).
    shell = [e for e in tools if is_shell_tool(e.get("tool_name") or "")]
    used = set()
    for i in range(len(shell)):
        if shell[i]["index"] in used:
            continue
        base = _fuzzy_command(shell[i], full_store)
        if len(base) < 20:
            continue
        group = [shell[i]["index"]]
        for j in range(i + 1, len(shell)):
            if shell[j]["index"] in used:
                continue
            other = _fuzzy_command(shell[j], full_store)
            if not other:
                continue
            try:
                import difflib
                ratio = difflib.SequenceMatcher(None, base, other).ratio()
            except Exception:
                ratio = 0.0
            if ratio >= 0.92:
                group.append(shell[j]["index"])
        if len(group) > 1:
            used.update(group)
            groups.append({
                "kind": "near",
                "tool_name": shell[i].get("tool_name"),
                "count": len(group),
                "event_indices": group,
                "sample": one_line(base, 240),
            })
    # Drop near groups that duplicate exact groups.
    exact_sets = {tuple(g["event_indices"]) for g in groups if g["kind"] == "exact"}
    groups = [g for g in groups if not (g["kind"] == "near" and
                                        tuple(g["event_indices"]) in exact_sets)]
    groups.sort(key=lambda g: (-g["count"], g["event_indices"][0]))
    return groups


def detect_retries(events: list[dict], errors: list[dict],
                   full_store: dict) -> list[dict]:
    out = []
    tool_positions = {e["index"]: i for i, e in enumerate(events)
                      if e.get("event_type") == "tool"}
    for err in errors:
        idx = err["event_index"]
        pos = tool_positions.get(idx)
        if pos is None:
            continue
        next_calls = []
        for ev in events[idx + 1: idx + 8]:
            if ev.get("event_type") == "tool":
                next_calls.append(ev)
                break
        if next_calls:
            nxt = next_calls[0]
            out.append({
                "error_event_index": idx,
                "error_tool": err.get("tool_name"),
                "error": err.get("error"),
                "next_event_index": nxt["index"],
                "next_tool": nxt.get("tool_name"),
                "next_status": nxt.get("status"),
                "next_action": one_line(
                    full_store.get(nxt["index"], {}).get("command")
                    or full_store.get(nxt["index"], {}).get("input"), 240),
            })
    return out


def detect_large_outputs(events: list[dict], limit: int = 10) -> list[dict]:
    tools = [e for e in events if e.get("event_type") == "tool"]
    tools.sort(key=lambda e: e.get("output_chars") or 0, reverse=True)
    return [{
        "event_index": e["index"],
        "tool_name": e.get("tool_name"),
        "status": e.get("status"),
        "output_chars": e.get("output_chars"),
        "input_chars": e.get("input_chars"),
        "command": one_line(e.get("command"), 160),
        "output_preview": truncate(e.get("output"), 160),
    } for e in tools[:limit]]


def top_messages(message_records: list[dict], limit: int = 10) -> list[dict]:
    def weight(m: dict) -> int:
        return int(m.get("tokens_total") or 0)
    ranked = sorted(message_records, key=weight, reverse=True)
    return [{
        "message_index": m["message_index"],
        "message_id": m["message_id"],
        "role": m["role"],
        "tokens": m["tokens"],
        "tokens_total": m["tokens_total"],
        "cost": m["cost"],
        "tool_output_chars": m["tool_output_chars"],
        "text_chars": m["text_chars"],
        "reasoning_chars": m["reasoning_chars"],
    } for m in ranked[:limit]]


# ---------------------------------------------------------------------------
# optional skill-aware plugin layer
# ---------------------------------------------------------------------------

FLAG_RE = re.compile(
    r"(?<![\w-])(--[A-Za-z0-9][\w-]*)(?:[ =]"
    r"(?:\"([^\"]*)\"|'([^']*)'|([^\s;&|]+)))?")
SCRIPT_RE = re.compile(r"(?:^|[\s/])(scripts/[A-Za-z0-9_]+\.py)")


def load_skill_info(skill_dir: str) -> dict:
    info = {
        "skill_dir": os.path.abspath(skill_dir),
        "exists": os.path.isdir(skill_dir),
        "version": None,
        "scripts": [],
        "references": [],
        "assets": [],
        "skill_md_chars": 0,
        "readme_chars": 0,
    }
    if not info["exists"]:
        return info
    skill_md = os.path.join(skill_dir, "SKILL.md")
    if os.path.isfile(skill_md):
        text = open(skill_md, "r", encoding="utf-8", errors="replace").read()
        info["skill_md_chars"] = len(text)
        m = re.search(r"(?m)^version:\s*[\"']?([^\"'\n]+)", text)
        if m:
            info["version"] = m.group(1).strip()
    readme = os.path.join(skill_dir, "README.md")
    if os.path.isfile(readme):
        info["readme_chars"] = os.path.getsize(readme)
    for sub, key in (("scripts", "scripts"), ("references", "references"),
                     ("assets", "assets")):
        folder = os.path.join(skill_dir, sub)
        if os.path.isdir(folder):
            info[key] = sorted(os.listdir(folder))
    return info


def _flags_in_segment(segment: str) -> dict:
    flags = {}
    for m in FLAG_RE.finditer(segment):
        name = m.group(1)
        value = m.group(2) if m.group(2) is not None else (
            m.group(3) if m.group(3) is not None else m.group(4))
        flags[name] = value if value is not None else True
    return flags


def _is_skill_doc(path: str) -> bool:
    p = (path or "").replace("\\", "/")
    base = os.path.basename(p)
    return (base in ("SKILL.md", "README.md", "CHANGELOG.md", "PROGRESS.md",
                     "feedback.md")
            or "/references/" in p or p.startswith("references/")
            or "/assets/" in p or p.startswith("assets/")
            or "/skills/" in p or p.startswith("skills/"))


def _is_artifact(path: str) -> bool:
    p = (path or "").replace("\\", "/")
    base = os.path.basename(p)
    if base in ("blueprint_skeleton.json", "fill.json", "intake.json",
                "form.json", "song.report.json", "song.validation.abc",
                "song.abc", "song.mid"):
        return True
    if re.search(r"\.(?:abc|mid|json)$", p) and (
            "/work/" in p or p.startswith("work/") or "/out/" in p
            or p.startswith("out/")):
        return True
    return False


def analyze_skill(events: list[dict], full_store: dict, skill_dir: str) -> dict:
    skill = load_skill_info(skill_dir)
    scripts = set(skill.get("scripts") or [])
    script_calls: list[dict] = []
    doc_reads: list[dict] = []
    artifact_writes: list[dict] = []
    hand_written_abc: list[dict] = []
    direct_abc_edits: list[dict] = []
    compile_invocations: list[dict] = []
    inspect_invocations: list[dict] = []
    validator_lines: list[dict] = []

    read_seen = set()
    write_seen = set()

    for ev in events:
        idx = ev["index"]
        full = full_store.get(idx, {})
        command = full.get("command", "")
        input_text = full.get("input", "")
        output = full.get("output", "")
        error = full.get("error", "")
        all_text = "\n".join(x for x in (command, input_text, output, error) if x)
        tags = []
        scripts_here = []
        refs_here = []
        assets_here = []

        # Script calls: search the command, then parse flags per command segment.
        segments = [s for s in re.split(r"(?:&&|\|\||;|\n)", command) if s.strip()]
        for seg in segments:
            for m in SCRIPT_RE.finditer(seg):
                script = os.path.basename(m.group(1))
                flags = _flags_in_segment(seg)
                scripts_here.append(script)
                call = {
                    "event_index": idx,
                    "message_id": ev.get("message_id"),
                    "script": script,
                    "flags": flags,
                    "argv": one_line(seg.strip(), 300),
                    "status": ev.get("status"),
                }
                script_calls.append(call)
                if script == "compile_abc.py":
                    compile_invocations.append({
                        "event_index": idx, "flags": flags,
                        "check": bool(flags.get("--check")),
                        "full": bool(flags.get("-o") or flags.get("--out")),
                        "argv": one_line(seg.strip(), 260),
                    })
                if script == "validate_and_inspect.py":
                    inspect_invocations.append({
                        "event_index": idx, "argv": one_line(seg.strip(), 260),
                    })
                tags.append(f"script:{script}")
                if flags.get("--check"):
                    tags.append("dry-run")
        if scripts_here:
            ev["skill_scripts"] = scripts_here

        for m in re.finditer(r"references/([A-Za-z0-9_.-]+\.md)", all_text):
            refs_here.append(m.group(1))
        for m in re.finditer(r"assets/([A-Za-z0-9_.-]+)", all_text):
            assets_here.append(m.group(1))
        if refs_here:
            ev["skill_references"] = sorted(set(refs_here))
        if assets_here:
            ev["skill_assets"] = sorted(set(assets_here))
        for name in sorted(set(refs_here)):
            tags.append(f"ref:{name}")
        for name in sorted(set(assets_here)):
            tags.append(f"asset:{name}")

        # Files read/written detected by the generic layer.
        for path in ev.get("files_read") or []:
            if _is_skill_doc(path):
                key = (idx, path)
                if key not in read_seen:
                    read_seen.add(key)
                    doc_reads.append({
                        "event_index": idx,
                        "path": path,
                        "via": "read",
                        "kind": ("skill" if os.path.basename(path) == "SKILL.md"
                                 else "reference" if "/references/" in path
                                 else "asset" if "/assets/" in path
                                 else "doc"),
                    })
                tags.append(f"read:{os.path.basename(path)}")
        for path in ev.get("files_written") or []:
            if _is_artifact(path):
                key = (idx, path)
                if key not in write_seen:
                    write_seen.add(key)
                    artifact_writes.append({
                        "event_index": idx,
                        "path": path,
                        "via": "tool",
                    })
                tags.append(f"write:{os.path.basename(path)}")

        # Hand-written ABC: direct content writes, not compiler output copies.
        if command:
            if re.search(r"(?:cat|tee|printf|echo)\b[^\n]*>{1,2}\s*\S+\.abc", command) \
                    or re.search(r"\bopen\(\s*['\"][^'\"]+\.abc['\"]\s*,\s*['\"][wa+]", command):
                hand_written_abc.append({
                    "event_index": idx,
                    "reason": "shell wrote directly to a .abc file",
                    "command": one_line(command, 260),
                })
            if re.search(r"\bsed\s+-i[^\n]*\.abc", command):
                direct_abc_edits.append({
                    "event_index": idx,
                    "reason": "sed -i edited a .abc file",
                    "command": one_line(command, 260),
                })
        if is_write_tool(ev.get("tool_name") or ""):
            for path in extract_paths_from_input_text(input_text):
                if path.lower().endswith(".abc"):
                    hand_written_abc.append({
                        "event_index": idx,
                        "reason": f"{ev.get('tool_name')} wrote a .abc file directly",
                        "command": one_line(path, 200),
                    })

        if output:
            for line in output.splitlines():
                stripped = line.strip()
                if not stripped or len(stripped) > 500:
                    continue
                if re.search(r"\b(?:TARGET|DURATION|CRAFT|VARIETY|PACE|ERRORS|"
                             r"WARNINGS|CHECK FAILED|CHECK OK|FLAGS)\b", stripped):
                    kind = "other"
                    if "CHECK FAILED" in stripped or re.search(
                            r"\b(?:bar_sum|syl_mismatch|no_syl|range|grid|bad_|"
                            r"breath_space|DURATION unrepresentable)\b", stripped):
                        kind = "hard"
                    elif stripped.startswith("TARGET") or "TARGET edited" in stripped:
                        kind = "target"
                    elif "DURATION" in stripped:
                        kind = "duration"
                    elif "CRAFT" in stripped:
                        kind = "craft"
                    elif "VARIETY" in stripped:
                        kind = "variety"
                    elif "PACE" in stripped:
                        kind = "pace"
                    validator_lines.append({
                        "event_index": idx,
                        "kind": kind,
                        "line": stripped,
                    })

        if tags:
            ev.setdefault("skill_tags", [])
            for tag in tags:
                if tag not in ev["skill_tags"]:
                    ev["skill_tags"].append(tag)

    # de-duplicate validator lines while preserving first occurrence
    seen_lines = set()
    unique_validator = []
    for item in validator_lines:
        key = (item["event_index"], item["line"])
        if key in seen_lines:
            continue
        seen_lines.add(key)
        unique_validator.append(item)

    script_counts = collections.Counter(c["script"] for c in script_calls)
    phases = build_skill_phases(events, script_calls, compile_invocations,
                                inspect_invocations)

    return {
        "skill": skill,
        "script_calls": script_calls,
        "script_counts": dict(script_counts),
        "doc_reads": doc_reads,
        "artifact_writes": artifact_writes,
        "hand_written_abc": hand_written_abc,
        "direct_abc_edits": direct_abc_edits,
        "compile_invocations": compile_invocations,
        "inspect_invocations": inspect_invocations,
        "validator_lines": unique_validator,
        "phases": phases,
    }


def build_skill_phases(events: list[dict], script_calls: list[dict],
                       compiles: list[dict], inspects: list[dict]) -> list[dict]:
    def first(pred, default=None):
        for ev in events:
            if pred(ev):
                return ev["index"]
        return default

    intake = first(lambda e: any(
        c["event_index"] == e["index"] and c["script"] == "intake_lyrics.py"
        for c in script_calls))
    authoring = first(lambda e: any(
        c["event_index"] == e["index"] and c["script"] == "author_fill.py"
        for c in script_calls) or "build_fill" in (e.get("command") or "")
        or "fill.json" in (e.get("files_written") or []))
    compile_check = None
    for c in compiles:
        if c.get("check"):
            compile_check = c["event_index"]
            break
    first_compile = compiles[0]["event_index"] if compiles else None
    first_inspect = inspects[0]["event_index"] if inspects else None
    patch = None
    if first_inspect is not None:
        for ev in events:
            if ev["index"] <= first_inspect:
                continue
            if any(p in (ev.get("files_written") or []) for p in
                   ("work/fill.json", "fill.json", "work/blueprint_skeleton.json",
                    "blueprint_skeleton.json")) or any(
                    s in (ev.get("skill_scripts") or [])
                    for s in ("rhythmize.py", "craft_pitch.py")):
                patch = ev["index"]
                break

    text_events = [e for e in events if e.get("event_type") == "text"]
    user_events = [e for e in events if e.get("event_type") == "user_message"]
    final_start = None
    packaging_start = None
    if len(text_events) >= 2:
        final_start = text_events[-2]["index"]
        packaging_start = (user_events[1]["index"] if len(user_events) >= 2
                           else text_events[-1]["index"])
    elif text_events:
        final_start = text_events[-1]["index"]
    if final_start is None:
        final_start = len(events)

    total = len(events)
    bounds = []
    if intake is None:
        intake = 0
    bounds.append(("orientation", 0, max(0, intake)))
    if authoring is None:
        authoring = compile_check if compile_check is not None else final_start
    bounds.append(("intake_and_design", intake, max(intake, authoring)))
    if compile_check is None:
        compile_check = first_compile if first_compile is not None else final_start
    bounds.append(("blueprint_authoring", authoring, max(authoring, compile_check)))
    if patch is None:
        patch = final_start
    bounds.append(("compile_and_inspect", compile_check, max(compile_check, patch)))
    bounds.append(("patch_rounds", patch, max(patch, final_start)))
    if packaging_start is not None and packaging_start >= final_start:
        bounds.append(("final_answer", final_start, packaging_start))
        bounds.append(("packaging", packaging_start, total))
    else:
        bounds.append(("final_answer", final_start, total))

    phases = []
    for name, start, end in bounds:
        start = max(0, min(start, total))
        end = max(start, min(end, total))
        if start == end and phases:
            continue
        phases.append({"name": name, "start_event": start,
                       "end_event_exclusive": end})
    return phases


def phase_stats(events: list[dict], message_records: list[dict],
                phases: list[dict]) -> list[dict]:
    first_event_for_message = {}
    for m in message_records:
        if m.get("event_indices"):
            first_event_for_message[m["message_index"]] = m["event_indices"][0]
    out = []
    for phase in phases:
        start = phase["start_event"]
        end = phase["end_event_exclusive"]
        mids = sorted({ev["message_index"] for ev in events[start:end]})
        msgs = [m for m in message_records if m["message_index"] in mids]
        tok = {k: sum(int(m["tokens"].get(k) or 0) for m in msgs)
               for k in ("input", "output", "reasoning", "cache_read", "cache_write")}
        tools = [e for e in events[start:end] if e.get("event_type") == "tool"]
        errors = [e for e in tools if e.get("status") in ("error", "failed")]
        durations = [m["duration_ms"] for m in msgs if m.get("duration_ms")]
        out.append({
            "name": phase["name"],
            "start_event": start,
            "end_event_exclusive": end,
            "message_count": len(msgs),
            "tool_calls": len(tools),
            "errors": len(errors),
            "tokens": tok,
            "tokens_total": sum(tok.values()),
            "cost": sum(float(m.get("cost") or 0) for m in msgs),
            "message_duration_ms": sum(durations),
            "tool_output_chars": sum(int(e.get("output_chars") or 0) for e in tools),
            "reasoning_chars": sum(int(e.get("output_chars") or 0)
                                   for e in events[start:end]
                                   if e.get("event_type") == "reasoning"),
        })
    return out


def fallback_phases(events: list[dict]) -> list[dict]:
    total = len(events)
    first_verify = None
    for ev in events:
        if ev.get("event_type") == "tool" and re.search(
                r"\b(test|pytest|compile|lint|validate|check|inspect)\b",
                (ev.get("command") or "") + " " + (ev.get("tool_name") or ""), re.I):
            first_verify = ev["index"]
            break
    if first_verify is None:
        first_verify = int(total * 0.8)
    text_events = [e for e in events if e.get("event_type") == "text"]
    final_start = text_events[-1]["index"] if text_events else total
    phases = [
        {"name": "exploration", "start_event": 0, "end_event_exclusive": max(1, first_verify)},
        {"name": "working", "start_event": max(1, first_verify),
         "end_event_exclusive": max(first_verify, final_start)},
        {"name": "final_answer", "start_event": final_start,
         "end_event_exclusive": total},
    ]
    return [p for p in phases if p["end_event_exclusive"] > p["start_event"]]



# ---------------------------------------------------------------------------
# blob selection and output writers
# ---------------------------------------------------------------------------


def select_blobs(events: list[dict], full_store: dict,
                 skill_analysis: Optional[dict]) -> list[dict]:
    """Pick artifacts worth preserving in full, with a human-readable reason."""
    chosen: list[dict] = []
    seen: set[int] = set()

    def add(idx: int, reason: str, kind: str) -> None:
        if idx in seen:
            return
        full = full_store.get(idx, {})
        if not (full.get("output") or full.get("input") or full.get("command")):
            return
        seen.add(idx)
        ev = events[idx]
        chosen.append({
            "event_index": idx,
            "reason": reason,
            "kind": kind,
            "tool_name": ev.get("tool_name"),
            "output_chars": ev.get("output_chars"),
            "input_chars": ev.get("input_chars"),
            "command": one_line(ev.get("command"), 200),
        })

    # The final assistant text (the deliverable answer).
    text_events = [e for e in events if e.get("event_type") == "text"]
    if text_events:
        add(text_events[-1]["index"], "final assistant answer (full text)", "answer")
        if len(text_events) > 1:
            add(text_events[-2]["index"], "penultimate assistant answer", "answer")

    # Skill inputs/documents mentioned in the session.
    if skill_analysis:
        for item in skill_analysis.get("doc_reads") or []:
            add(item["event_index"], f"skill doc read: {item['path']}", "doc")
        for item in skill_analysis.get("artifact_writes") or []:
            add(item["event_index"], f"artifact written: {item['path']}", "artifact")

    # Large tool outputs that likely contain the final ABC / validator report.
    for ev in sorted((e for e in events if e.get("event_type") == "tool"),
                     key=lambda e: (e.get("output_chars") or 0), reverse=True)[:6]:
        idx = ev["index"]
        out = full_store.get(idx, {}).get("output", "")
        if re.search(r"^(?:X:|%ABC|T:)|abc2midi|CHECK|VALIDATION|TARGET|CRAFT",
                     out, re.M):
            add(idx, "tool output containing ABC/validation signal", "tool-output")

    # Error outputs.
    for ev in events:
        if ev.get("event_type") == "tool" and (
                ev.get("status") in ("error", "failed") or ev.get("error_chars")):
            add(ev["index"], "tool error output", "error")

    # Very large inputs (authoring scripts emitted via heredoc / write).
    for ev in sorted((e for e in events if e.get("event_type") == "tool"),
                     key=lambda e: (e.get("input_chars") or 0), reverse=True)[:3]:
        if (ev.get("input_chars") or 0) > 2000:
            add(ev["index"], "large tool input (generated script/content)", "tool-input")

    chosen.sort(key=lambda c: c["event_index"])
    return chosen


def write_blobs(out_dir: str, full_store: dict, blobs: list[dict]) -> list[dict]:
    blob_dir = os.path.join(out_dir, "blobs")
    os.makedirs(blob_dir, exist_ok=True)
    manifest = []
    for item in blobs:
        idx = item["event_index"]
        full = full_store.get(idx, {})
        parts = []
        if full.get("command"):
            parts.append("### command\n" + full["command"])
        if full.get("input"):
            parts.append("### input\n" + full["input"])
        if full.get("output"):
            parts.append("### output\n" + full["output"])
        if full.get("error"):
            parts.append("### error\n" + full["error"])
        body = "\n\n".join(parts) if parts else "(empty)"
        name = f"e{idx:04d}_{item['kind']}.txt"
        path = os.path.join(blob_dir, name)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(body)
        entry = dict(item)
        entry["blob"] = f"blobs/{name}"
        entry["bytes"] = len(body.encode("utf-8"))
        manifest.append(entry)
    return manifest


def build_stats(info: dict, fmt: dict, parsed: dict, reads: list[dict],
                writes: list[dict], shells: list[dict], loops: list[dict],
                retries: list[dict], large: list[dict], top_msgs: list[dict],
                skill_analysis: Optional[dict], phases: list[dict],
                phase_stats_list: list[dict],
                pricing_ctx: Optional[dict] = None) -> dict:
    events = parsed["events"]
    messages = parsed["message_records"]
    session_tokens = normalize_tokens(info.get("tokens") if isinstance(info, dict) else None)
    token_keys = ("input", "output", "reasoning", "cache_read", "cache_write")
    computed_tokens = {k: sum(int(m["tokens"].get(k) or 0) for m in messages)
                       for k in token_keys}
    roles = collections.Counter(m["role"] for m in messages)
    part_types = collections.Counter(e.get("part_type") for e in events)
    event_types = collections.Counter(e.get("event_type") for e in events)
    tool_names = collections.Counter(e["tool_name"] for e in events
                                     if e.get("event_type") == "tool")
    tool_status = collections.Counter(e.get("status") for e in events
                                      if e.get("event_type") == "tool")
    costs = [float(m.get("cost") or 0) for m in messages]
    created = [m["created_ms"] for m in messages if isinstance(m.get("created_ms"), (int, float))]
    completed = [m["completed_ms"] for m in messages
                 if isinstance(m.get("completed_ms"), (int, float))]
    wall_ms = (max(completed) - min(created)) if created and completed else 0
    tool_durations = [e["duration_ms"] for e in events
                      if e.get("event_type") == "tool" and e.get("duration_ms")]
    msg_durations = [m["duration_ms"] for m in messages if m.get("duration_ms")]

    pricing_ctx = pricing_ctx or _empty_pricing_context()
    recorded_total = round(sum(costs), 6)
    by_phase: dict[str, float] = {}
    for p in phase_stats_list:
        p["est_cost_assigned"] = 0.0
        by_phase.setdefault(p.get("name"), 0.0)
    for mrec in messages:
        estimated = mrec.get("est_cost")
        if estimated is None:
            continue
        first_event = (mrec.get("event_indices") or [None])[0]
        phase_name = None
        if first_event is not None:
            for p in phases:
                if p["start_event"] <= first_event < p["end_event_exclusive"]:
                    phase_name = p["name"]
                    break
        if phase_name is None:
            by_phase["unassigned"] = by_phase.get("unassigned", 0.0) + estimated
            continue
        by_phase[phase_name] = by_phase.get(phase_name, 0.0) + estimated
        for p in phase_stats_list:
            if p.get("name") == phase_name:
                p["est_cost_assigned"] += estimated
    cost_block = {
        "total": recorded_total,
        "nonzero_messages": sum(1 for c in costs if c),
        "recorded_total": recorded_total,
        "estimated_total": pricing_ctx.get("estimated_total"),
        "pricing": {
            "supplied": bool(pricing_ctx.get("supplied")),
            "file": pricing_ctx.get("file"),
            "updated": pricing_ctx.get("updated"),
            "reasoning_policy": pricing_ctx.get("reasoning_policy"),
            "placeholder": pricing_ctx.get("placeholder"),
            "unpriced_models": pricing_ctx.get("unpriced_models") or [],
            "assumptions": pricing_ctx.get("assumptions") or [],
        },
        "priced_messages": pricing_ctx.get("priced_messages") or 0,
        "skipped_messages": pricing_ctx.get("skipped_messages") or 0,
        "by_model": pricing_ctx.get("by_model") or {},
        "by_agent": pricing_ctx.get("by_agent") or {},
        "by_category": pricing_ctx.get("by_category") or {},
        "by_phase": by_phase,
        "calibration": pricing_ctx.get("calibration") or
        _empty_pricing_context()["calibration"],
    }

    return {
        "parser_version": SCRIPT_VERSION,
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "input": {
            "format": fmt,
            "session_id": info.get("id") if isinstance(info, dict) else None,
            "session_title": info.get("title") if isinstance(info, dict) else None,
            "directory": info.get("directory") if isinstance(info, dict) else None,
            "agent": info.get("agent") if isinstance(info, dict) else None,
            "model": info.get("model") if isinstance(info, dict) else None,
            "info_keys": sorted(info.keys()) if isinstance(info, dict) else [],
            "session_time": info.get("time") if isinstance(info, dict) else None,
        },
        "counts": {
            "messages": len(messages),
            "events": len(events),
            "roles": dict(roles),
            "part_types": dict(part_types),
            "event_types": dict(event_types),
            "tool_calls": sum(1 for e in events if e.get("event_type") == "tool"),
            "tool_names": dict(tool_names),
            "tool_status": dict(tool_status),
            "errors": len(parsed["errors"]),
            "unrecognized_parts": len(parsed["unrecognized_parts"]),
            "malformed_messages": len(parsed["malformed_messages"]),
            "files_read": len(reads),
            "files_written": len(writes),
            "shell_commands": len(shells),
            "loop_groups": len(loops),
            "retry_after_error": len(retries),
        },
        "tokens": {
            "session_reported": session_tokens,
            "computed_from_messages": computed_tokens,
            "session_total": tokens_total(session_tokens),
            "computed_total": tokens_total(computed_tokens),
            "reasoning_share_of_output": round(
                computed_tokens["reasoning"] /
                max(1, computed_tokens["output"] + computed_tokens["reasoning"]), 4),
        },
        "cost": cost_block,
        "cache": pricing_ctx.get("cache") or {"hit_ratio": 0.0,
                                              "savings_usd": None},
        "timing": {
            "wall_clock_ms": wall_ms,
            "wall_clock_human": fmt_duration(wall_ms),
            "first_message": ms_to_iso(min(created)) if created else "",
            "last_completion": ms_to_iso(max(completed)) if completed else "",
            "sum_tool_duration_ms": sum(tool_durations),
            "sum_message_duration_ms": sum(msg_durations),
            "tool_duration_p50_ms": int(statistics.median(tool_durations)) if tool_durations else 0,
            "tool_duration_max_ms": max(tool_durations) if tool_durations else 0,
        },
        "phases": phase_stats_list,
        "top_messages_by_tokens": top_msgs,
        "largest_tool_outputs": large,
        "files_read": reads,
        "files_written": writes,
        "repeated_tool_calls": loops,
        "retries_after_error": retries,
        "errors": parsed["errors"],
        "unrecognized_parts": parsed["unrecognized_parts"],
        "malformed_messages": parsed["malformed_messages"],
        "skill": skill_analysis,
        "blobs": None,  # filled by caller
    }


def write_timeline(out_dir: str, events: list[dict], full_store: dict,
                   phases: list[dict], max_chars: int) -> None:
    def phase_for(idx: int) -> str:
        for p in phases:
            if p["start_event"] <= idx < p["end_event_exclusive"]:
                return p["name"]
        return "?"

    lines = ["# Timeline", ""]
    lines.append(f"Events: {len(events)}  |  "
                 f"Generated by parser v{SCRIPT_VERSION}")
    lines.append("")
    lines.append("Format: `[event] time role/tool status — preview`")
    lines.append("")
    current_phase = None
    for ev in events:
        ph = phase_for(ev["index"])
        if ph != current_phase:
            lines.append("")
            lines.append(f"## Phase: {ph} (events "
                         f"{next(p['start_event'] for p in phases if p['name'] == ph)}"
                         f"–{next(p['end_event_exclusive'] for p in phases if p['name'] == ph) - 1})")
            lines.append("")
            current_phase = ph
        ts = ev.get("timestamp") or ""
        clock = ts[11:19] if len(ts) >= 19 else "--:--:--"
        role = ev.get("role")
        etype = ev.get("event_type")
        status = ev.get("status")
        dur = fmt_duration(ev.get("duration_ms"))
        head = f"[{ev['index']:>3}] {clock} {role}/{etype}"
        if ev.get("tool_name"):
            head += f" {ev['tool_name']}"
        if status:
            head += f" {status}"
        flag = "!"
        if etype in ("tool",) and status in ("error", "failed"):
            head += f"  {flag}"
        if dur:
            head += f"  ({dur})"
        lines.append(head)
        if etype == "user_message":
            preview = truncate(ev.get("output"), min(max_chars, 360)).replace("\n", " ")
            lines.append(f"    user: {preview}")
            if ev.get("files_count"):
                names = ", ".join(str(f.get("name")) for f in ev.get("files") or [])
                lines.append(f"    files({ev['files_count']}): {names[:200]}")
        elif etype == "text":
            preview = truncate(ev.get("output"), min(max_chars, 500)).replace("\n", " ")
            lines.append(f"    text: {preview}")
        elif etype == "reasoning":
            preview = truncate(ev.get("output"), min(max_chars, 300)).replace("\n", " ")
            lines.append(f"    reasoning: {preview}")
        elif etype == "tool":
            cmd = ev.get("command") or ""
            if cmd:
                lines.append("    cmd: " + one_line(cmd, 240))
            if ev.get("output_chars"):
                outp = truncate(ev.get("output"), min(max_chars, 300)).replace("\n", " ")
                lines.append(f"    out({ev['output_chars']}c): {outp}")
            if ev.get("error"):
                lines.append(f"    error: {one_line(ev.get('error'), 240)}")
            for tag in ev.get("skill_tags") or []:
                lines.append(f"    tag: {tag}")
        elif etype == "idle":
            lines.append(f"    idle: {one_line(ev.get('output'), 200)}")
        elif etype in ("unrecognized", "assistant_empty", "compaction", "patch", "file"):
            preview = truncate(ev.get("output"), min(max_chars, 300)).replace("\n", " ")
            lines.append(f"    {etype}: {preview}")
        lines.append("")
    with open(os.path.join(out_dir, "timeline.md"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines))


def write_events_jsonl(out_dir: str, events: list[dict]) -> None:
    # JSONL omits the `output` truncation marker formatting x already applied; fine.
    with open(os.path.join(out_dir, "events.jsonl"), "w", encoding="utf-8") as fh:
        for ev in events:
            fh.write(json.dumps(ev, ensure_ascii=False) + "\n")


def write_json(path: str, obj: Any) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=2)
        fh.write("\n")


# ---------------------------------------------------------------------------
# report generation (generic; the seven analysis questions)
# ---------------------------------------------------------------------------


def _cell(value: Any, limit: int = 80) -> str:
    text = one_line(value, limit)
    return text.replace("|", "\\|")


def _fmt_usd(value: Any) -> str:
    if value is None:
        return "n/a"
    try:
        return f"${float(value):.6f}"
    except Exception:
        return str(value)


def build_report(stats: dict, events: list[dict], phases: list[dict],
                 phase_stats_list: list[dict], blobs: list[dict]) -> str:
    counts = stats["counts"]
    tokens = stats["tokens"]
    timing = stats["timing"]
    skill = stats.get("skill")
    L: list[str] = []
    L.append("# Session analysis report")
    L.append("")
    L.append(f"- Parser: v{SCRIPT_VERSION}; generated {stats['generated_at']}")
    L.append(f"- Session: `{stats['input'].get('session_id')}`")
    L.append(f"- Directory: `{stats['input'].get('directory')}`")
    L.append(f"- Export format: `{stats['input']['format'].get('shape')}` "
             f"({stats['input']['format'].get('file_size')} bytes)")
    L.append(f"- Messages: {counts['messages']}; events: {counts['events']}; "
             f"tool calls: {counts['tool_calls']}; errors: {counts['errors']}")
    L.append(f"- Tokens (computed): {human_int(tokens['computed_total'])} "
             f"(in {human_int(tokens['computed_from_messages']['input'])}, "
             f"out {human_int(tokens['computed_from_messages']['output'])}, "
             f"reasoning {human_int(tokens['computed_from_messages']['reasoning'])}, "
             f"cache-read {human_int(tokens['computed_from_messages']['cache_read'])})")
    L.append(f"- Cost recorded: {stats['cost']['total']}")
    if stats["cost"].get("estimated_total") is not None:
        L.append(f"- Cost estimated: {_fmt_usd(stats['cost']['estimated_total'])}")
    L.append(f"- Wall clock: {timing['wall_clock_human'] or 'unknown'}")
    L.append("")

    L.append("## Key findings")
    L.append("")
    findings = stats.get("findings") or []
    if findings:
        for finding in findings[:10]:
            pointer_parts = []
            evidence = finding.get("evidence") or {}
            if evidence.get("event_indices"):
                pointer_parts.append("events " + ", ".join(
                    str(i) for i in evidence["event_indices"][:12]))
            if evidence.get("message_indices"):
                pointer_parts.append("messages " + ", ".join(
                    str(i) for i in evidence["message_indices"][:12]))
            pointer = (" Evidence: " + "; ".join(pointer_parts) + "."
                       if pointer_parts else "")
            cost = finding.get("est_cost_usd")
            cost_text = (f" Estimated cost {_fmt_usd(cost)}."
                         if isinstance(cost, (int, float)) else "")
            L.append(f"- **[{finding['severity'].title()}] "
                     f"{finding['title']}** — {finding['detail']}"
                     f"{cost_text}{pointer}")
    else:
        L.append("_No findings._")
    L.append("")

    L.append("## 1. Narrative summary")
    L.append("")
    if stats.get("skill"):
        L.append(f"Skill plugin active for `{skill['skill'].get('skill_dir')}` "
                 f"(SKILL.md version `{skill['skill'].get('version')}`).")
        L.append("")
    L.append("Phase boundaries:")
    L.append("")
    L.append("| Phase | Events | Messages | Tools | Errors | Tokens | Wall |")
    L.append("|---|---|---|---|---|---|---|")
    for p in phase_stats_list:
        L.append(f"| {p['name']} | {p['start_event']}–{p['end_event_exclusive'] - 1} | "
                 f"{p['message_count']} | {p['tool_calls']} | {p['errors']} | "
                 f"{human_int(p['tokens_total'])} | {fmt_duration(p['message_duration_ms'])} |")
    L.append("")
    # Bounded narrative: user asks + first few text previews.
    users = [e for e in events if e.get("event_type") == "user_message"]
    L.append("User requests (bounded):")
    L.append("")
    for e in users:
        L.append(f"- `[{e['index']}]` {one_line(e.get('output'), 240)}")
    L.append("")
    texts = [e for e in events if e.get("event_type") == "text"]
    L.append("Assistant text turns (bounded):")
    L.append("")
    for e in texts:
        L.append(f"- `[{e['index']}]` {one_line(e.get('output'), 240)}")
    L.append("")

    L.append("## 2. Workflow conformance")
    L.append("")
    if skill:
        L.append("Detected skill script invocations:")
        L.append("")
        if skill.get("script_counts"):
            L.append("| Script | Count |")
            L.append("|---|---|")
            for name, n in sorted(skill["script_counts"].items()):
                L.append(f"| `{name}` | {n} |")
        else:
            L.append("_No skill scripts detected in shell commands._")
        L.append("")
        L.append("Skill documents read:")
        L.append("")
        if skill.get("doc_reads"):
            for d in skill["doc_reads"]:
                L.append(f"- `[{d['event_index']}]` {d['kind']}: `{d['path']}`")
        else:
            L.append("_None detected._")
        L.append("")
        L.append("Compiler/inspection invocations:")
        L.append("")
        collect = (skill.get("compile_invocations") or []) + \
                  (skill.get("inspect_invocations") or [])
        if collect:
            for c in collect:
                L.append(f"- `[{c['event_index']}]` {one_line(c.get('argv'), 200)}")
        else:
            L.append("_None detected._")
        L.append("")
        if skill.get("hand_written_abc") or skill.get("direct_abc_edits"):
            L.append("Suspicious direct ABC manipulation (bypassing the compiler):")
            L.append("")
            for item in (skill.get("hand_written_abc") or []) + \
                        (skill.get("direct_abc_edits") or []):
                L.append(f"- `[{item['event_index']}]` {item['reason']}")
            L.append("")
    else:
        L.append("_No `--skill-dir` supplied; skill conformance not assessed._")
        L.append("")

    L.append("## 3. Decision quality signals")
    L.append("")
    loops = stats.get("repeated_tool_calls") or []
    L.append(f"- Repeated/near-repeated tool groups: {len(loops)}")
    for g in loops[:8]:
        L.append(f"  - {g['kind']} x{g['count']} {g['tool_name']}: "
                 f"events {g['event_indices'][:10]} — {one_line(g.get('sample'), 160)}")
    L.append(f"- Tool retries after an error: {len(stats.get('retries_after_error') or [])}")
    for r in (stats.get("retries_after_error") or [])[:8]:
        L.append(f"  - error@[{r['error_event_index']}] -> next@[{r['next_event_index']}] "
                 f"{r['next_tool']}: {one_line(r.get('next_action'), 140)}")
    L.append("")

    L.append("## 4. Token and cost accounting")
    L.append("")
    L.append("| Bucket | Value |")
    L.append("|---|---|")
    for k in ("input", "output", "reasoning", "cache_read", "cache_write"):
        L.append(f"| computed {k} | {human_int(tokens['computed_from_messages'][k])} |")
        L.append(f"| session-reported {k} | "
                 f"{human_int(tokens['session_reported'].get(k, 0))} |")
    L.append("")
    L.append("Top messages by tokens:")
    L.append("")
    L.append("| msg | role | total | out | reasoning | cache-read | tool-out chars |")
    L.append("|---|---|---|---|---|---|---|")
    for m in (stats.get("top_messages_by_tokens") or [])[:10]:
        t = m["tokens"]
        L.append(f"| {m['message_index']} | {m['role']} | {human_int(m['tokens_total'])} | "
                 f"{human_int(t['output'])} | {human_int(t['reasoning'])} | "
                 f"{human_int(t['cache_read'])} | {human_int(m['tool_output_chars'])} |")
    L.append("")

    cost = stats.get("cost") or {}
    pricing = cost.get("pricing") or {}
    cache = stats.get("cache") or {}
    if not pricing.get("supplied"):
        L.append("_No pricing supplied; cost estimation skipped. Pass "
                 "`--pricing PATH` (see `prices.example.json`) to estimate cost._")
        L.append("")
    else:
        L.append("Recorded vs estimated cost:")
        L.append("")
        L.append("| Metric | Value |")
        L.append("|---|---|")
        L.append(f"| recorded total | {_fmt_usd(cost.get('recorded_total', cost.get('total')))} |")
        L.append(f"| estimated total | {_fmt_usd(cost.get('estimated_total'))} |")
        L.append(f"| messages priced | {cost.get('priced_messages', 0)} |")
        L.append(f"| messages skipped (unpriced) | {cost.get('skipped_messages', 0)} |")
        L.append(f"| reasoning policy | `{pricing.get('reasoning_policy')}` |")
        if pricing.get("placeholder"):
            L.append("| note | price file is still a placeholder (all prices null) |")
        L.append("")

        by_model = sorted((cost.get("by_model") or {}).items(),
                          key=lambda kv: kv[1].get("est_cost") or 0, reverse=True)
        if by_model:
            L.append("Estimated cost by model (top 10):")
            L.append("")
            L.append("| Model | Messages | Estimated | Matched via |")
            L.append("|---|---|---|---|")
            for model_id, entry in by_model[:10]:
                L.append(f"| `{_cell(model_id, 60)}` | {entry.get('messages', 0)} | "
                         f"{_fmt_usd(entry.get('est_cost'))} | "
                         f"`{_cell(entry.get('price_matched_via'), 40)}` |")
            L.append("")

        by_category = cost.get("by_category") or {}
        if by_category:
            L.append("Estimated cost by token category:")
            L.append("")
            L.append("| Category | Estimated |")
            L.append("|---|---|")
            for key in _COST_FIELDS:
                L.append(f"| {key} | {_fmt_usd(by_category.get(key))} |")
            L.append("")

        by_phase = cost.get("by_phase") or {}
        if by_phase:
            L.append("Estimated cost by phase (each message assigned once; the "
                     "legacy phase `tokens`/`cost` fields overlap):")
            L.append("")
            L.append("| Phase | Estimated |")
            L.append("|---|---|")
            for name in sorted(by_phase):
                L.append(f"| {_cell(name, 40)} | {_fmt_usd(by_phase[name])} |")
            L.append("")

        L.append(f"- Cache hit ratio: {cache.get('hit_ratio', 0.0):.4f}")
        L.append(f"- Cache savings: {_fmt_usd(cache.get('savings_usd'))}")
        cal = cost.get("calibration") or {}
        if cal.get("messages_compared"):
            L.append(f"- Calibration: compared {cal['messages_compared']} recorded-cost "
                     f"messages, mean absolute drift "
                     f"{cal['mean_abs_pct_drift']:.2%}.")
            for worst in cal.get("worst") or []:
                L.append(f"  - message [{worst['message_index']}]: recorded "
                         f"{_fmt_usd(worst['recorded'])}, estimated "
                         f"{_fmt_usd(worst['estimated'])} "
                         f"({worst['drift_pct']:.2%} drift)")
            if cal.get("hint"):
                L.append(f"  - {cal['hint']}.")
        else:
            L.append("- Calibration: no recorded costs to compare against.")
        if pricing.get("unpriced_models"):
            L.append("- Unpriced models (excluded from the estimate): " +
                     ", ".join(f"`{_cell(m, 60)}`"
                               for m in pricing["unpriced_models"][:10]))
        if pricing.get("assumptions"):
            L.append("- Price assumptions: " + "; ".join(
                f"{a.get('model')} {a.get('field')} -> {a.get('fallback')}"
                for a in pricing["assumptions"][:10]))
        L.append("")

    L.append("## Cost attribution (estimate)")
    L.append("")
    cost_by_tool = stats.get("cost_by_tool") or {}
    pricing = (stats.get("cost") or {}).get("pricing") or {}
    if not pricing.get("supplied") or not cost_by_tool:
        L.append("_No pricing supplied; cost attribution skipped._")
        L.append("")
    else:
        L.append("_Attribution is an estimate. Context cost can be overstated when "
                 "OpenCode pruned or compacted old tool outputs, because the model "
                 "only sees what stayed in context. `est_cost_message` is repeated "
                 "per event and must not be summed; `est_cost_attributed` is the "
                 "event-level share._")
        L.append("")
        real_tools = [(name, entry) for name, entry in cost_by_tool.items()
                      if name not in (GEN_ONLY_BUCKET, BASE_CONTEXT_BUCKET)]
        real_tools.sort(key=lambda kv: kv[1].get("total") or 0, reverse=True)
        L.append("Cost by tool (top 12):")
        L.append("")
        L.append("| Tool | Calls | Generation | Context | Total | Share |")
        L.append("|---|---|---|---|---|---|")
        for name, entry in real_tools[:12]:
            L.append(f"| `{_cell(name, 40)}` | {entry.get('calls', 0)} | "
                     f"{_fmt_usd(entry.get('gen_cost'))} | "
                     f"{_fmt_usd(entry.get('ctx_cost'))} | "
                     f"{_fmt_usd(entry.get('total'))} | "
                     f"{entry.get('share_of_session', 0.0):.2%} |")
        L.append("")
        for name in (GEN_ONLY_BUCKET, BASE_CONTEXT_BUCKET):
            entry = cost_by_tool.get(name) or {}
            L.append(f"- {name}: {_fmt_usd(entry.get('total'))} "
                     f"({entry.get('share_of_session', 0.0):.2%})")
        L.append("")

        drivers = stats.get("cost_drivers") or []
        if drivers:
            L.append("Top cost-driving tool events:")
            L.append("")
            L.append("| Event | Tool | Output chars | Generation | Context | Total | Preview |")
            L.append("|---|---|---|---|---|---|---|")
            for d in drivers[:10]:
                L.append(f"| {d['event_index']} | `{_cell(d.get('tool_name'), 30)}` | "
                         f"{human_int(d.get('output_chars'))} | "
                         f"{_fmt_usd(d.get('gen_cost'))} | "
                         f"{_fmt_usd(d.get('ctx_cost'))} | "
                         f"{_fmt_usd(d.get('total'))} | "
                         f"{_cell(d.get('preview'), 60)} |")
            L.append("")

        waste = stats.get("waste") or {}
        L.append(f"- Waste: {waste.get('event_count', 0)} events, "
                 f"{_fmt_usd(waste.get('attributed_cost'))} "
                 f"({waste.get('share_of_session', 0.0):.2%} of estimated cost).")
        L.append(f"  - loop repeats: {waste.get('loops', {}).get('event_count', 0)} events, "
                 f"{_fmt_usd(waste.get('loops', {}).get('attributed_cost'))}")
        L.append(f"  - retry-after-error: {waste.get('retries', {}).get('event_count', 0)} events, "
                 f"{_fmt_usd(waste.get('retries', {}).get('attributed_cost'))}")
        L.append(f"  - in both: {waste.get('both', {}).get('event_count', 0)} events, "
                 f"{_fmt_usd(waste.get('both', {}).get('attributed_cost'))}")
        heavy = stats.get("reasoning_heavy_messages") or []
        if heavy:
            L.append("- Reasoning-heavy messages: " + ", ".join(
                f"[{m['message_index']}] ({human_int(m['reasoning_tokens'])} "
                f"reasoning tokens, {_fmt_usd(m.get('est_cost'))})"
                for m in heavy[:10]))
        else:
            L.append("- Reasoning-heavy messages: none above the thresholds.")
        L.append("")

    L.append("## 5. Friction and failures")
    L.append("")
    L.append(f"- Recorded errors: {len(stats.get('errors') or [])}")
    for err in (stats.get("errors") or [])[:12]:
        L.append(f"  - `[{err['event_index']}]` {err.get('tool_name')} "
                 f"{err.get('status')}: {one_line(err.get('error'), 200)}")
    L.append("")
    L.append("Largest tool outputs (potential context bloat):")
    L.append("")
    for o in (stats.get("largest_tool_outputs") or [])[:6]:
        L.append(f"- `[{o['event_index']}]` {o['tool_name']} {o['output_chars']}c: "
                 f"{one_line(o.get('command'), 140)}")
    L.append("")
    L.append(f"- Unrecognized parts: {counts['unrecognized_parts']}")
    L.append(f"- Malformed messages: {counts['malformed_messages']}")
    L.append("")

    L.append("## 6. Quality hypotheses")
    L.append("")
    L.append("_These are prompts for human review, not verdicts._")
    L.append("- **[inferred]** Check whether metric-driven rewrites changed musical intent.")
    L.append("- **[inferred]** Check whether validator passes (TARGET/CRAFT) were chased "
             "at the expense of line-level craft.")
    L.append("- **[inferred]** Look for manual file edits that bypass the skill's compiler.")
    L.append("- **[inferred]** High cache-read share suggests long agent loops; inspect "
             "repeated context.")
    L.append("")

    L.append("## 7. Observability gaps")
    L.append("")
    L.append(f"- Session-reported tokens present: "
             f"{'yes' if tokens['session_total'] else 'no'}")
    L.append(f"- Cost present and non-zero: "
             f"{'yes' if stats['cost']['nonzero_messages'] else 'no'}")
    L.append(f"- Idle/finish outcomes present: "
             f"{counts['roles'].get('idle', 0)} idle messages")
    L.append("- Whether final artifacts actually satisfy the original brief cannot be "
             "verified from the transcript alone; inspect the blobs.")
    L.append("")

    L.append("## Appendix: preserved blobs")
    L.append("")
    if blobs:
        L.append("| Event | Kind | Reason | File | Bytes |")
        L.append("|---|---|---|---|---|")
        for b in blobs:
            L.append(f"| {b['event_index']} | {b['kind']} | {_cell(b['reason'], 60)} | "
                     f"`{b['blob']}` | {human_int(b['bytes'])} |")
    else:
        L.append("_No blobs selected._")
    L.append("")
    return "\n".join(L)


# ---------------------------------------------------------------------------
# orchestration
# ---------------------------------------------------------------------------


def run(path: str, out_dir: str, max_chars: int = DEFAULT_MAX_CHARS,
        skill_dir: Optional[str] = None, do_redact: bool = True,
        quiet: bool = False, pricing_path: Optional[str] = None,
        reasoning_policy: Optional[str] = None) -> dict:
    os.makedirs(out_dir, exist_ok=True)
    info, messages, fmt = load_export(path)
    parsed = parse_session(info, messages, fmt, path, max_chars, do_redact)
    events = parsed["events"]
    full_store = parsed["full_store"]

    pricing = None
    if pricing_path is None:
        default_pricing = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                       "prices.json")
        if os.path.isfile(default_pricing):
            pricing_path = default_pricing
    if pricing_path:
        pricing = load_pricing(pricing_path)
    pricing_ctx = apply_pricing(parsed["message_records"], events, pricing,
                                reasoning_policy)

    reads, writes = detect_files(events, full_store, do_redact)
    shells = detect_shell_commands(events, full_store)
    loops = detect_loops(events, full_store)
    retries = detect_retries(events, parsed["errors"], full_store)
    large = detect_large_outputs(events)
    top_msgs = top_messages(parsed["message_records"])

    skill_analysis = None
    if skill_dir:
        skill_analysis = analyze_skill(events, full_store, skill_dir)
        phases = skill_analysis["phases"]
    else:
        phases = fallback_phases(events)
    pstats = phase_stats(events, parsed["message_records"], phases)

    blobs = select_blobs(events, full_store, skill_analysis)
    blob_manifest = write_blobs(out_dir, full_store, blobs)

    stats = build_stats(info, fmt, parsed, reads, writes, shells, loops, retries,
                        large, top_msgs, skill_analysis, phases, pstats,
                        pricing_ctx=pricing_ctx)
    attribution = apply_attribution(parsed["message_records"], events, loops,
                                    retries, pricing_ctx, do_redact)
    stats["cost_by_tool"] = attribution["cost_by_tool"]
    stats["cost_drivers"] = attribution["cost_drivers"]
    stats["waste"] = attribution["waste"]
    stats["reasoning_heavy_messages"] = attribution["reasoning_heavy_messages"]
    stats["findings"] = build_findings(stats, events,
                                       parsed["message_records"])
    stats["blobs"] = blob_manifest
    stats["phases"] = pstats

    write_timeline(out_dir, events, full_store, phases, max_chars)
    write_events_jsonl(out_dir, events)
    write_json(os.path.join(out_dir, "stats.json"), stats)
    report = build_report(stats, events, phases, pstats, blob_manifest)
    with open(os.path.join(out_dir, "report.md"), "w", encoding="utf-8") as fh:
        fh.write(report)

    if not quiet:
        print(f"wrote {out_dir}/timeline.md ({len(events)} events)")
        print(f"wrote {out_dir}/events.jsonl")
        print(f"wrote {out_dir}/stats.json")
        print(f"wrote {out_dir}/report.md")
        print(f"wrote {out_dir}/blobs/ ({len(blob_manifest)} artifacts)")
    return stats


# ---------------------------------------------------------------------------
# self test
# ---------------------------------------------------------------------------


def make_selftest_export() -> dict:
    """A synthetic mini-export that exercises tolerance paths."""
    return {
        "info": {
            "id": "ses_selftest",
            "title": "selftest",
            "directory": "/tmp/selftest",
            "agent": "build",
            "tokens": {"input": 100, "output": 40,
                        "cache": {"read": 10, "write": 0}},
            "time": {"created": 1700000000000, "completed": 1700000060000},
        },
        "pricing": {
            "schema": 1,
            "updated": "2026-01-01",
            "unit": "usd_per_1m_tokens",
            "reasoning_policy": "as_output",
            "models": {
                "test/model": {"input": 3, "output": 15,
                               "cache_read": 0.3, "cache_write": 3.75},
            },
            "aliases": {},
        },
        "messages": [
            {
                "id": "msg_user",
                "type": "user",
                "text": "Please read big.txt and summarize it.",
                "time": {"created": 1700000000000},
                "files": [
                    {"name": "brief.txt", "mime": "text/plain",
                     "data": "aGVsbG8=", "source": {"uri": "file:///tmp/brief.txt"}},
                ],
            },
            {
                "id": "msg_asst",
                "type": "assistant",
                "agent": "build",
                "model": {"id": "test/model", "providerID": "test"},
                "cost": 0,
                "tokens": {"input": 100, "output": 40, "reasoning": 15,
                            "cache": {"read": 10, "write": 0}},
                "time": {"created": 1700000001000, "completed": 1700000005000},
                "content": [
                    {"type": "reasoning", "text": "I should read the file first.",
                     "time": {"created": 1700000001000, "completed": 1700000001500}},
                    {
                        "type": "tool", "name": "read",
                        "state": {"status": "completed",
                                   "input": {"path": "/tmp/selftest/big.txt"},
                                   "content": "x" * 5000},
                        "time": {"created": 1700000001500, "completed": 1700000002500},
                    },
                    # Unknown part type: must be preserved, not crash.
                    {"type": "hologram", "payload": {"hello": "world"}},
                    # Part missing type but has tool-ish shape.
                    {"name": "shell",
                     "state": {"status": "error", "input": {"command": "cat missing.txt"},
                                "error": "No such file: missing.txt"}},
                    {"type": "text", "text": "I could not read the file."},
                ],
            },
            # Missing many fields on purpose.
            {"type": "assistant", "content": [{"type": "text", "text": "recovered"}]},
            {"type": "idle", "outcome": "stop"},
        ],
    }


def selftest() -> int:
    tmp = tempfile.mkdtemp(prefix="opencode_selftest_")
    src = os.path.join(tmp, "export.json")
    export = make_selftest_export()
    write_json(src, export)
    price_path = os.path.join(tmp, "prices.json")
    write_json(price_path, export["pricing"])
    out = os.path.join(tmp, "out")
    failures = []

    def check(cond: bool, label: str) -> None:
        print(("PASS " if cond else "FAIL ") + label)
        if not cond:
            failures.append(label)

    stats = run(src, out, max_chars=120, quiet=True, pricing_path=price_path)
    events_path = os.path.join(out, "events.jsonl")
    check(os.path.isfile(events_path), "events.jsonl written")
    check(os.path.isfile(os.path.join(out, "timeline.md")), "timeline.md written")
    check(os.path.isfile(os.path.join(out, "stats.json")), "stats.json written")
    check(os.path.isfile(os.path.join(out, "report.md")), "report.md written")
    check(os.path.isdir(os.path.join(out, "blobs")), "blobs/ written")

    with open(events_path, encoding="utf-8") as fh:
        evs = [json.loads(line) for line in fh]
    check(any(e.get("event_type") == "unrecognized" for e in evs),
          "unknown part type preserved as unrecognized event")
    check(stats["counts"]["errors"] >= 1, "tool error detected")
    check(stats["counts"]["unrecognized_parts"] >= 1, "unrecognized part counted")
    unknown = [e for e in evs if e.get("event_type") == "unrecognized"]
    check(all(len(e.get("output", "")) < 400 for e in unknown),
          "unrecognized part output is truncated")
    check(all(len(e.get("output", "") or "") < 500 for e in evs),
          "no event output exceeds bounded size")
    # The part missing `type` but tool-shaped should be classified as tool.
    fallback_tool = [e for e in evs if e.get("tool_name") == "shell"]
    check(bool(fallback_tool), "type-less tool part classified as tool")
    # Missing-field message must still produce an event (no crash).
    check(len(stats["malformed_messages"]) == 0, "no message marked malformed in selftest")
    check(stats["counts"]["events"] >= 6, "all parts flattened to events")
    check(stats["tokens"]["computed_total"] > 0, "tokens computed from messages")
    # Cost estimation, attribution and findings must remain meaningful in the
    # single-file self-test, without the tests/ folder.
    check(stats["parser_version"] == SCRIPT_VERSION,
          f"parser version is {SCRIPT_VERSION}")
    estimated = stats["cost"]["estimated_total"]
    check(isinstance(estimated, (int, float)) and estimated > 0,
          "estimated cost computed from embedded prices")
    check(stats["cost"]["pricing"]["supplied"] is True,
          "embedded price table was loaded")
    attributed = sum(v.get("total") or 0.0
                     for v in (stats["cost_by_tool"] or {}).values())
    check(abs(attributed - float(estimated or 0.0)) < 1e-9,
          "attribution totals equal estimated cost")
    tool_events = [e for e in evs if e.get("event_type") == "tool"]
    check(all(isinstance(e.get("est_cost_attributed"), (int, float))
              for e in tool_events),
          "tool events carry est_cost_attributed")
    check(any(e.get("est_cost_message") is not None for e in evs),
          "message-level est_cost_message attached to events")
    check(isinstance(stats.get("findings"), list),
          "findings list present")
    check(all(f.get("id") != "no_pricing" for f in stats.get("findings") or []),
          "cost findings enabled by embedded prices")
    with open(os.path.join(out, "report.md"), encoding="utf-8") as fh:
        report = fh.read()
    check("## Key findings" in report, "report has a key findings section")
    check(all(len(line) < 1000 for line in report.splitlines()),
          "report line length stays bounded")

    print()
    if failures:
        print(f"SELFTEST FAILED ({len(failures)}): {failures}")
        print(f"artifacts kept at {out}")
        return 1
    print("SELFTEST PASSED")
    return 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(
        description="Parse an exported OpenCode session into bounded artifacts.")
    ap.add_argument("session", nargs="?", help="session export JSON file")
    ap.add_argument("-o", "--out", default="out", help="output directory (default: out)")
    ap.add_argument("--max-chars", type=int, default=DEFAULT_MAX_CHARS,
                    help=f"max chars per bounded preview (default {DEFAULT_MAX_CHARS})")
    ap.add_argument("--probe", action="store_true",
                    help="print export structure only, then exit")
    ap.add_argument("--skill-dir", default=None,
                    help="optional skill directory for skill-aware analysis")
    ap.add_argument("--pricing", default=None, metavar="PATH",
                    help="price table JSON (default: prices.json next to the "
                         "script, if present); see prices.example.json, "
                         "e.g. --pricing prices.json")
    ap.add_argument("--reasoning-policy",
                    choices=list(REASONING_POLICIES), default=None,
                    help="override the price file's reasoning_policy: as_output "
                         "bills reasoning at the output rate; "
                         "included_in_output does not "
                         "(e.g. --reasoning-policy included_in_output)")
    ap.add_argument("--no-redact", action="store_true",
                    help="disable secret redaction in summaries")
    ap.add_argument("--selftest", action="store_true",
                    help="run synthetic self test and exit")
    ap.add_argument("--quiet", action="store_true", help="suppress progress output")
    args = ap.parse_args(argv)

    if args.selftest:
        return selftest()

    if not args.session:
        ap.error("a session JSON path is required (or use --selftest)")

    if not os.path.isfile(args.session):
        print(f"error: not found: {args.session}", file=sys.stderr)
        return 2

    if args.probe:
        probe_export(args.session, max_chars=min(args.max_chars, 200))
        return 0

    if args.skill_dir and not os.path.isdir(args.skill_dir):
        print(f"warning: skill dir not found: {args.skill_dir}", file=sys.stderr)

    try:
        run(args.session, args.out, max_chars=args.max_chars,
            skill_dir=args.skill_dir, do_redact=not args.no_redact,
            quiet=args.quiet, pricing_path=args.pricing,
            reasoning_policy=args.reasoning_policy)
    except Exception as exc:
        print(f"error: {type(exc).__name__}: {exc}", file=sys.stderr)
        if not isinstance(exc, ValueError):
            traceback.print_exc()
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
