"""Semantic search over dropped text files (qwen3-embedding via Ollama), keyword fallback without it."""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Callable
from pathlib import Path

from ..memory import cosine
from .store import SessionStore
from .workspace import Workspace

EmbedFn = Callable[[list[str]], list[list[float]]]
_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]{2,}")


def chunk_text(text: str, chunk_chars: int = 1500) -> list[tuple[int, int, str]]:
    """Split on line boundaries into ~chunk_chars pieces. Returns (start_line, end_line, text)."""
    lines = text.splitlines()
    out, buf, start, size = [], [], 1, 0
    for i, line in enumerate(lines, 1):
        buf.append(line)
        size += len(line) + 1
        if size >= chunk_chars:
            out.append((start, i, "\n".join(buf)))
            # one line of overlap keeps a function signature next to its body
            buf, start, size = [line], i, len(line) + 1
    if buf and (len(buf) > 1 or not out):
        out.append((start, len(lines) or 1, "\n".join(buf)))
    return out


class Indexer:
    def __init__(self, store: SessionStore, sid: int, ws: Workspace, embed: EmbedFn | None,
                 chunk_chars: int = 1500, max_bytes: int = 8 * 1024 * 1024, batch: int = 32):
        self.store, self.sid, self.ws, self.embed = store, sid, ws, embed
        self.chunk_chars, self.max_bytes, self.batch = chunk_chars, max_bytes, batch
        self.embed_ok = embed is not None

    def update(self, on_event: Callable[[str], None] | None = None) -> int:
        """Index text files that are not indexed yet. Returns the number of new chunks."""
        done = self.store.indexed_paths(self.sid)
        todo = [p for p in self.ws.text_files() if str(p) not in done]
        rows, budget = [], self.max_bytes
        for p in todo:
            try:
                text = p.read_text(errors="replace")
            except OSError:
                continue
            if budget <= 0:
                break
            budget -= len(text)
            for a, b, t in chunk_text(text, self.chunk_chars):
                rows.append((str(p), a, b, t))
        if not rows:
            return 0
        if on_event:
            on_event(f"indexing {len(rows)} chunks from {len(todo)} files" + (" (embeddings)" if self.embed_ok else ""))
        out = []
        for i in range(0, len(rows), self.batch):
            part = rows[i:i + self.batch]
            vecs: list[list[float] | None] = [None] * len(part)
            if self.embed_ok:
                try:
                    got = self.embed([f"{Path(p).name}\n{t}" for p, _a, _b, t in part])
                    if len(got) == len(part):
                        vecs = got
                except Exception as e:
                    self.embed_ok = False
                    if on_event:
                        on_event(f"embeddings unavailable ({e.__class__.__name__}); using keyword search")
            out.extend((p, a, b, t, v) for (p, a, b, t), v in zip(part, vecs))
        self.store.add_chunks(self.sid, out)
        return len(out)

    def search(self, query: str, k: int = 6) -> list[dict]:
        chunks = self.store.chunks(self.sid)
        if not chunks:
            return []
        qv = None
        if self.embed_ok and any(c["embedding"] for c in chunks):
            try:
                qv = self.embed([query])[0]
            except Exception:
                qv = None
        if qv is not None:
            scored = [(cosine(qv, c["embedding"]) if c["embedding"] else 0.0, c) for c in chunks]
        else:
            scored = [(s, c) for s, c in zip(bm25([c["text"] for c in chunks], query), chunks)]
        scored.sort(key=lambda x: -x[0])
        return [c | {"score": round(s, 3)} for s, c in scored[:k] if s > 0]


def bm25(docs: list[str], query: str, k1: float = 1.4, b: float = 0.75) -> list[float]:
    toks = [[w.lower() for w in _WORD.findall(d)] for d in docs]
    q = [w.lower() for w in _WORD.findall(query)]
    if not q:
        return [0.0] * len(docs)
    n = len(docs)
    avg = sum(len(t) for t in toks) / max(n, 1) or 1
    df = Counter(w for t in toks for w in set(t))
    scores = []
    for t in toks:
        tf = Counter(t)
        s = 0.0
        for w in q:
            if w not in tf:
                continue
            idf = math.log(1 + (n - df[w] + 0.5) / (df[w] + 0.5))
            s += idf * tf[w] * (k1 + 1) / (tf[w] + k1 * (1 - b + b * len(t) / avg))
        scores.append(s)
    return scores
