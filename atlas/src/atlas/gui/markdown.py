"""Markdown -> a conservative HTML subset that QTextBrowser can render."""

from __future__ import annotations

import html
import re

try:
    import markdown as _md
except ImportError:  # pragma: no cover
    _md = None

_CODE_FENCE = re.compile(r"```(\w+)?\n(.*?)```", re.S)


def to_html(text: str) -> str:
    if not (text or "").strip():
        return ""
    if _md is not None:
        body = _md.markdown(text, extensions=["fenced_code", "tables", "nl2br", "sane_lists"])
        # tighten code blocks for the Qt stylesheet
        body = body.replace("<pre><code>", '<pre class="code">').replace("</code></pre>", "</pre>")
        return body.replace("<table>", '<table border="1" cellspacing="0" cellpadding="6">')
    return _fallback(text)


def _fallback(text: str) -> str:
    parts, last = [], 0
    for m in _CODE_FENCE.finditer(text):
        parts.append(_inline(text[last:m.start()]))
        parts.append('<pre class="code">' + html.escape(m.group(2).rstrip()) + "</pre>")
        last = m.end()
    parts.append(_inline(text[last:]))
    return "\n".join(parts)


def _inline(text: str) -> str:
    text = html.escape(text)
    text = re.sub(r"`([^`]+)`", r"<code>\1</code>", text)
    text = re.sub(r"\*\*([^*]+)\*\*", r"<b>\1</b>", text)
    text = re.sub(r"(?<!\*)\*([^*]+)\*(?!\*)", r"<i>\1</i>", text)
    paras = re.split(r"\n\s*\n", text.strip())
    return "".join(f"<p>{p.replace(chr(10), '<br>')}</p>" for p in paras if p.strip())


_FENCE_OPEN = re.compile(r"^[ \t]*(`{3,}|~{3,})[ \t]*([\w+#.-]*)[^\n]*$")


def split_blocks(text: str) -> list[tuple[str, str, str]]:
    """Split markdown into [("text", "", md), ("code", lang, source), ...].

    An unterminated fence (a reply that is still streaming) is treated as a code block
    so partial code never flashes as prose.
    """
    out: list[tuple[str, str, str]] = []
    buf: list[str] = []
    code: list[str] | None = None
    lang = ""
    fence = ""
    for line in (text or "").split("\n"):
        if code is None:
            m = _FENCE_OPEN.match(line)
            if m:
                if buf and "".join(buf).strip():
                    out.append(("text", "", "\n".join(buf)))
                buf = []
                fence, lang, code = m.group(1), m.group(2), []
            else:
                buf.append(line)
        else:
            if line.strip().startswith(fence[0] * len(fence)) and not line.strip().strip(fence[0]):
                out.append(("code", lang, "\n".join(code)))
                code = None
            else:
                code.append(line)
    if code is not None:
        out.append(("code", lang, "\n".join(code)))
    elif buf and "".join(buf).strip():
        out.append(("text", "", "\n".join(buf)))
    return out
