"""Independent raw-JSON calculators used to cross-check parser output.

These deliberately do not import the parser. They implement the simple,
documented meaning of the export fields so tests can say "the parser's number
equals a number computed directly from the raw JSON".
"""

from __future__ import annotations

import json

BUCKETS = ("input", "output", "reasoning", "cache_read", "cache_write")


def load(path) -> dict:
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    if isinstance(data, dict) and isinstance(data.get("data"), dict):
        data = data["data"]
    return data


def messages_of(data: dict) -> list:
    return data.get("messages") or []


def _tokens(message: dict) -> dict:
    raw = message.get("tokens")
    t = raw if isinstance(raw, dict) else {}
    cache = t.get("cache") if isinstance(t.get("cache"), dict) else {}

    def num(value) -> int:
        try:
            return int(value)
        except Exception:
            return 0

    return {
        "input": num(t.get("input")),
        "output": num(t.get("output")),
        "reasoning": num(t.get("reasoning")),
        "cache_read": num(cache.get("read")),
        "cache_write": num(cache.get("write")),
    }


def message_count(data: dict) -> int:
    return len(messages_of(data))


def event_count(data: dict) -> int:
    """Mirror the documented flattening: one event per part, at least one."""
    total = 0
    for message in messages_of(data):
        role = str(message.get("type") or message.get("role") or "")
        if role in ("user", "human", "idle", "stop"):
            total += 1
        elif role in ("assistant", "ai", "model"):
            content = message.get("content")
            parts = content if isinstance(content, list) else []
            if not parts and message.get("text"):
                parts = [{"type": "text"}]
            total += max(1, len(parts))
        else:
            total += 1
    return total


def total_tokens(data: dict) -> dict:
    out = {k: 0 for k in BUCKETS}
    for message in messages_of(data):
        for key, value in _tokens(message).items():
            out[key] += value
    return out


def assistant_tokens(data: dict) -> dict:
    out = {k: 0 for k in BUCKETS}
    for message in messages_of(data):
        if str(message.get("type") or "") == "assistant":
            for key, value in _tokens(message).items():
                out[key] += value
    return out


def per_model_tokens(data: dict) -> dict:
    out: dict[str, dict] = {}
    for message in messages_of(data):
        if str(message.get("type") or "") != "assistant":
            continue
        model = message.get("model") if isinstance(message.get("model"), dict) else {}
        mid = model.get("id")
        if not mid:
            continue
        entry = out.setdefault(str(mid), {"messages": 0,
                                          **{k: 0 for k in BUCKETS}})
        entry["messages"] += 1
        for key, value in _tokens(message).items():
            entry[key] += value
    return out


def recorded_cost_total(data: dict) -> float:
    total = 0.0
    for message in messages_of(data):
        cost = message.get("cost")
        if isinstance(cost, (int, float)):
            total += float(cost)
    return total


def model_ids(data: dict) -> list[str]:
    ids = set()
    for message in messages_of(data):
        model = message.get("model") if isinstance(message.get("model"), dict) else {}
        if model.get("id"):
            ids.add(str(model["id"]))
    return sorted(ids)
