"""Tool calls for models without native tool support (or that leak calls into their text).

The JSON fallback asks the model to answer with fenced blocks like

    ```tool
    {"name": "read_file", "arguments": {"path": "main.c", "offset": 1, "limit": 200}}
    ```

We also accept <tool_call>{...}</tool_call> (Qwen/Hermes style), ```json blocks and bare JSON objects
that have a known tool name.
"""

from __future__ import annotations

import json
import re
from typing import Any

FENCE_RE = re.compile(r"```(?:tool|tool_call|json)?\s*\n?(\{.*?\})\s*```", re.S)
TAG_RE = re.compile(r"<tool_call>\s*(\{.*?\})\s*</tool_call>", re.S)


def _objects(text: str) -> list[str]:
    """Balanced top-level {...} spans in text (string-aware)."""
    out, depth, start, in_str, esc = [], 0, -1, False, False
    for i, ch in enumerate(text):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}" and depth:
            depth -= 1
            if depth == 0 and start >= 0:
                out.append(text[start:i + 1])
    return out


def _normalise(obj: Any, known: set[str]) -> dict[str, Any] | None:
    if not isinstance(obj, dict):
        return None
    if "function" in obj and isinstance(obj["function"], dict):
        obj = obj["function"]
    name = obj.get("name") or obj.get("tool") or obj.get("tool_name")
    args = obj.get("arguments", obj.get("args", obj.get("parameters", obj.get("input", {}))))
    if not isinstance(name, str) or (known and name not in known):
        return None
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except json.JSONDecodeError:
            args = {"input": args}
    if not isinstance(args, dict):
        args = {}
    return {"function": {"name": name, "arguments": args}}


def parse_tool_calls(text: str, known: set[str]) -> tuple[list[dict[str, Any]], str]:
    """Return (tool_calls in Ollama format, the text with the call blocks removed)."""
    if not text or "{" not in text:
        return [], text
    calls: list[dict[str, Any]] = []
    spans: list[str] = []
    for rx in (TAG_RE, FENCE_RE):
        for m in rx.finditer(text):
            try:
                c = _normalise(json.loads(m.group(1)), known)
            except json.JSONDecodeError:
                c = None
            if c:
                calls.append(c)
                spans.append(m.group(0))
        if calls:
            break
    if not calls:
        for blob in _objects(text):
            try:
                c = _normalise(json.loads(blob), known)
            except json.JSONDecodeError:
                continue
            if c:
                calls.append(c)
                spans.append(blob)
    rest = text
    for s in spans:
        rest = rest.replace(s, "")
    return calls, rest.strip()


def tools_as_text(schemas: list[dict[str, Any]]) -> str:
    """Tool list + calling convention for the system prompt in JSON-fallback mode."""
    lines = ["You can call tools. To call one, reply with ONE fenced block and nothing after it:",
             "```tool", '{"name": "<tool name>", "arguments": {...}}', "```",
             "You will get the result in the next message. When you are completely done, reply normally "
             "with no tool block (or call finish). Tools:"]
    for s in schemas:
        f = s["function"]
        props = f.get("parameters", {}).get("properties", {})
        req = set(f.get("parameters", {}).get("required", []))
        args = ", ".join(f"{k}{'' if k in req else '?'}: {v.get('type', 'any')}" for k, v in props.items())
        lines.append(f"- {f['name']}({args}): {f['description']}")
    return "\n".join(lines)
