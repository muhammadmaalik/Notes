"""Context budget for small local windows: token estimates, output trimming, compaction."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

CHARS_PER_TOKEN = 3.5


def est_tokens(messages: list[dict[str, Any]] | str) -> int:
    if isinstance(messages, str):
        return int(len(messages) / CHARS_PER_TOKEN) + 1
    n = 0
    for m in messages:
        n += len(m.get("content") or "") + 12
        if m.get("tool_calls"):
            n += len(json.dumps(m["tool_calls"], default=str))
        if m.get("thinking"):
            n += len(m["thinking"])
    return int(n / CHARS_PER_TOKEN) + 1


def trim_output(text: str, limit: int, hint: str = "") -> str:
    """Keep head and tail of a long tool output, and say how to see the rest."""
    if len(text) <= limit:
        return text
    head = text[: int(limit * 0.7)]
    tail = text[-int(limit * 0.25):]
    cut = len(text) - len(head) - len(tail)
    note = f"\n\n...[{cut} chars cut{'; ' + hint if hint else ''}]...\n\n"
    return head + note + tail


def split_point(messages: list[dict[str, Any]], keep_recent: int) -> int:
    """Index where the 'recent' tail starts; never splits an assistant tool call from its results."""
    if len(messages) <= keep_recent:
        return 0
    i = len(messages) - keep_recent
    while i > 0 and messages[i].get("role") == "tool":
        i -= 1
    # if we landed on an assistant message carrying tool calls, its results follow: keep it in the tail
    return max(i, 0)


SUMMARY_PROMPT = """You are compressing the working memory of an autonomous coding / reverse-engineering agent.
Summarise the conversation below so the agent can keep working after the old messages are deleted.
Keep: the user's goal(s) and constraints, files examined (with paths and line numbers that mattered),
facts discovered (addresses, function names, error messages, root causes), changes made (file + what),
commands run and their outcome, what failed and why, open questions, and the next intended step.
Drop chit-chat and raw dumps. Use terse bullet points. Max ~400 words."""


def render_for_summary(messages: list[dict[str, Any]], max_chars: int = 24000) -> str:
    parts = []
    for m in messages:
        role = m.get("role", "?")
        content = (m.get("content") or "").strip()
        if role == "tool":
            content = content[:1200] + (" ..." if len(content) > 1200 else "")
            parts.append(f"[tool result {m.get('tool_name', '')}]\n{content}")
        elif m.get("tool_calls"):
            calls = "; ".join(f"{c.get('function', {}).get('name')}({json.dumps(c.get('function', {}).get('arguments'), default=str)[:200]})"
                              for c in m["tool_calls"])
            parts.append(f"[assistant] {content[:600]}\n[calls] {calls}")
        else:
            parts.append(f"[{role}] {content[:2000]}")
    text = "\n\n".join(parts)
    if len(text) > max_chars:   # keep the most recent part; the oldest already has a summary usually
        text = "...\n" + text[-max_chars:]
    return text


def compact(messages: list[dict[str, Any]], keep_recent: int,
            summarise: Callable[[str], str]) -> tuple[list[dict[str, Any]], str] | None:
    """Return (new message list, summary) or None if there is nothing worth compacting."""
    cut = split_point(messages, keep_recent)
    if cut <= 1:
        return None
    old, recent = messages[:cut], messages[cut:]
    try:
        summary = summarise(render_for_summary(old)).strip()
    except Exception as e:   # summariser down: keep a crude digest rather than overflowing the window
        summary = f"(automatic summary failed: {e.__class__.__name__}; crude digest follows)\n" + \
            render_for_summary(old, max_chars=3000)
    if not summary:
        summary = render_for_summary(old, max_chars=3000)
    note = {"role": "user", "content": "[Earlier work, compacted to save context. Your scratchpad notes are in the "
            "system prompt.]\n" + summary, "compacted_summary": True}
    return [note, *recent], summary
