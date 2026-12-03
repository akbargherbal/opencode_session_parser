"""Synthetic session builders mirroring the shapes in real OpenCode exports."""

from __future__ import annotations

BASE_MS = 1_700_000_000_000


def tokens(input: int = 0, output: int = 0, reasoning: int = 0,
           cache_read: int = 0, cache_write: int = 0) -> dict:
    return {
        "input": input,
        "output": output,
        "reasoning": reasoning,
        "cache": {"read": cache_read, "write": cache_write},
    }


def tool_part(name: str, input: object, output_chars: int = 0,
              status: str = "completed", created: int | None = None,
              completed: int | None = None, error: str | None = None) -> dict:
    state: dict = {"status": status, "input": input}
    if output_chars:
        state["content"] = [{"type": "text", "text": "x" * output_chars}]
    if error is not None:
        state["error"] = error
    part = {
        "type": "tool",
        "name": name,
        "state": state,
        "time": {"created": created or BASE_MS + 100,
                 "completed": completed or BASE_MS + 200},
    }
    return part


def reasoning_part(text: str) -> dict:
    return {"type": "reasoning", "text": text}


def text_part(text: str) -> dict:
    return {"type": "text", "text": text}


def assistant_msg(id: str, model_id: str, tokens: dict, cost: float = 0,
                  parts: tuple | list = (), created: int | None = None,
                  completed: int | None = None, agent: str = "build",
                  provider: str = "test") -> dict:
    created = created if created is not None else BASE_MS
    return {
        "id": id,
        "type": "assistant",
        "agent": agent,
        "model": {"id": model_id, "providerID": provider},
        "cost": cost,
        "tokens": tokens,
        "time": {"created": created,
                 "completed": completed if completed is not None else created + 1000},
        "content": list(parts),
    }


def user_msg(id: str, text: str = "hello", created: int | None = None) -> dict:
    return {
        "id": id,
        "type": "user",
        "text": text,
        "time": {"created": created if created is not None else BASE_MS - 1000},
        "files": [],
    }


def idle_msg(id: str = "msg_idle", outcome: str = "stop") -> dict:
    return {"id": id, "type": "idle", "outcome": outcome,
            "time": {"created": BASE_MS + 100000}}


def build_export(messages: list, info: dict | None = None) -> dict:
    if info is None:
        info = {
            "id": "ses_test",
            "title": "test",
            "directory": "/tmp/test",
            "agent": "build",
            "tokens": {"input": 0, "output": 0,
                       "cache": {"read": 0, "write": 0}},
            "time": {"created": BASE_MS, "completed": BASE_MS + 100000},
        }
    return {"info": info, "messages": messages}
