"""The agent shell's tools. Reads run automatically; writes and commands go through Permissions."""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from ..tools.registry import Tier, Tool, ToolRegistry
from .index import Indexer
from .permissions import Permissions, blocked_command, blocked_python
from .runner import jail, run_streaming
from .workspace import Workspace, human, is_archive, list_archive, safe_extract, sniff

READ_MAX_LINES = 400
READ_MAX_CHARS = 24_000

DNF_PACKAGES = {   # tool -> Fedora package
    "file": "file", "strings": "binutils", "objdump": "binutils", "readelf": "binutils", "nm": "binutils",
    "c++filt": "binutils", "xxd": "vim-common", "binwalk": "binwalk", "r2": "radare2", "rizin": "rizin",
    "rg": "ripgrep", "gdb": "gdb", "pandoc": "pandoc", "ltrace": "ltrace", "strace": "strace",
    "bwrap": "bubblewrap", "unzip": "unzip", "7z": "p7zip p7zip-plugins", "checksec": "checksec",
}


def which(name: str) -> str | None:
    return shutil.which(name)


def missing_tool(name: str) -> str:
    pkg = DNF_PACKAGES.get(name, name)
    return f"ERROR: `{name}` is not installed. Tell the user they can install it with: sudo dnf install -y {pkg}"


def tool_status() -> dict[str, bool]:
    names = ["file", "strings", "objdump", "readelf", "nm", "xxd", "binwalk", "r2", "rizin", "rg", "gdb",
             "pandoc", "bwrap"]
    out = {n: which(n) is not None for n in names}
    out["ghidra"] = ghidra_headless() is not None
    return out


def ghidra_headless() -> str | None:
    home = os.environ.get("GHIDRA_HOME") or os.environ.get("GHIDRA_INSTALL_DIR")
    if home:
        p = Path(home) / "support" / "analyzeHeadless"
        if p.exists():
            return str(p)
    return which("analyzeHeadless") or which("ghidra-analyzeHeadless")


def _run(argv: list[str], cwd: Path | None = None, timeout: float = 90) -> tuple[int, str]:
    try:
        r = subprocess.run(argv, cwd=str(cwd) if cwd else None, capture_output=True, timeout=timeout,
                           stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return -1, f"ERROR: `{argv[0]}` timed out after {timeout:.0f}s"
    out = r.stdout.decode("utf-8", errors="replace")
    err = r.stderr.decode("utf-8", errors="replace")
    return r.returncode, (out + (("\n[stderr]\n" + err) if err.strip() and r.returncode else "")).strip()


def unified_diff(old: str, new: str, name: str) -> str:
    d = difflib.unified_diff(old.splitlines(keepends=True), new.splitlines(keepends=True),
                             fromfile=f"a/{name}", tofile=f"b/{name}", n=3)
    return "".join(d) or "(no changes)"


def _page(lines: list[str], offset: int, limit: int) -> tuple[str, int, int]:
    offset = max(1, int(offset or 1))
    limit = max(1, min(int(limit or 200), READ_MAX_LINES))
    sel = lines[offset - 1: offset - 1 + limit]
    body = "\n".join(f"{i:>6}\t{line}" for i, line in enumerate(sel, offset))
    if len(body) > READ_MAX_CHARS:
        body = body[:READ_MAX_CHARS] + "\n...[line block cut at 24k chars; use a smaller limit]"
    return body, offset, offset + len(sel) - 1


@dataclass
class ToolContext:
    ws: Workspace
    perms: Permissions
    session_dir: Path                  # data/sessions/<id>  (notes.md lives here)
    reports_dir: Path
    shell_cfg: dict[str, Any]
    indexer: Indexer | None = None
    on_output: Callable[[str], None] | None = None     # live command output lines
    on_event: Callable[[str], None] | None = None
    on_plan: Callable[[list[dict[str, str]]], None] | None = None
    plan: list[dict[str, str]] = field(default_factory=list)
    finished: dict[str, str] | None = None
    lessons: list[str] = field(default_factory=list)
    snippet_n: int = 0

    @property
    def cwd(self) -> Path:
        return self.ws.cwd

    @property
    def notes_path(self) -> Path:
        return self.session_dir / "notes.md"

    def resolve(self, path: str) -> Path:
        path = os.path.expanduser(str(path or ".").strip())
        p = Path(path) if os.path.isabs(path) else self.cwd / path
        if p.exists():
            return p.resolve()
        # allow just the name of a dropped file
        for f in self.ws.files:
            for cand in (f.work_path(), f.path):
                if Path(cand).name == path:
                    return Path(cand)
                if f.kind == "dir" and (Path(cand) / path).exists():
                    return (Path(cand) / path).resolve()
        return p

    def scope_of(self, p: Path) -> Path:
        rp = p.resolve()
        for root in self.ws.roots():
            if rp == root or root in rp.parents:
                return root
        return rp.parent

    def writable_roots(self) -> list[Path]:
        return self.ws.roots()

    def exec(self, argv: list[str], cwd: Path, timeout: float) -> tuple[int | None, str, float, bool]:
        argv2, jailed = jail(argv, cwd, self.writable_roots(), str(self.shell_cfg.get("exec_sandbox", "auto")))
        code, out, secs = run_streaming(argv2, cwd, timeout, on_line=self.on_output)
        return code, out, secs, jailed


# ============================================================================ READ tools
def make_tools(ctx: ToolContext) -> list[Tool]:
    T = Tool
    S = lambda props, req=(): {"type": "object", "properties": props, "required": list(req)}  # noqa: E731
    s_, i_, b_ = {"type": "string"}, {"type": "integer"}, {"type": "boolean"}
    tools: list[Tool] = []

    def list_dir(path: str = ".", depth: int = 1) -> str:
        p = ctx.resolve(path)
        if not p.is_dir():
            return f"ERROR: not a directory: {p}"
        depth = max(1, min(int(depth or 1), 4))
        lines = []
        base_depth = len(p.parts)
        for fp in ctx.ws.walk(p, limit=600):
            if len(fp.parts) - base_depth > depth:
                continue
            try:
                size = human(fp.stat().st_size)
            except OSError:
                size = "?"
            lines.append(f"{fp.relative_to(p)}  ({size})")
        subdirs = sorted(d.name + "/" for d in p.iterdir() if d.is_dir()) if depth == 1 else []
        return (f"{p}\n" + "\n".join(subdirs + lines))[:READ_MAX_CHARS] if (lines or subdirs) else f"{p} is empty"
    tools.append(T("list_dir", "List a folder (files with sizes, subfolders). depth 1-4.",
                   S({"path": s_, "depth": i_}), list_dir))

    def read_file(path: str, offset: int = 1, limit: int = 200) -> str:
        p = ctx.resolve(path)
        if p.is_dir():
            return list_dir(str(p))
        if not p.is_file():
            return f"ERROR: not found: {p}"
        kind = sniff(p)
        if kind == "pdf":
            return pdf_text(str(p))
        if kind not in ("text", "empty"):
            return (f"{p} is {kind} ({human(p.stat().st_size)}), not text. First bytes:\n"
                    + hexdump(str(p), 0, 128) + "\nUse file_info, strings, elf_info, symbols, disassemble or hexdump.")
        lines = p.read_text(errors="replace").splitlines()
        body, a, b = _page(lines, offset, limit)
        more = f"  (more: offset={b + 1})" if b < len(lines) else ""
        return f"{p}  lines {a}-{b} of {len(lines)}{more}\n{body}"
    tools.append(T("read_file", "Read a text file with line numbers, in pages: offset = first line (1-based), "
                   "limit = number of lines (max 400). PDFs return text; binaries return a hex preview.",
                   S({"path": s_, "offset": i_, "limit": i_}, ["path"]), read_file))

    def grep(pattern: str, path: str = ".", glob: str = "", ignore_case: bool = False, context: int = 0,
             max_results: int = 80) -> str:
        p = ctx.resolve(path)
        max_results = max(1, min(int(max_results or 80), 400))
        if which("rg"):
            argv = ["rg", "-n", "--no-heading", "--color=never", "-m", "50", "--max-columns", "300"]
            if ignore_case:
                argv.append("-i")
            if context:
                argv += ["-C", str(min(int(context), 5))]
            if glob:
                argv += ["-g", glob]
            argv += ["-e", pattern, str(p)]
            code, out = _run(argv, timeout=60)
            if code == 1 and not out:
                return "No matches."
            lines = out.splitlines()
        else:
            try:
                rx = re.compile(pattern, re.I if ignore_case else 0)
            except re.error as e:
                return f"ERROR: bad regex: {e}"
            files = [p] if p.is_file() else [f for f in ctx.ws.walk(p) if not glob or f.match(glob)]
            lines = []
            for f in files:
                try:
                    if sniff(f) != "text":
                        continue
                    for n, line in enumerate(f.read_text(errors="replace").splitlines(), 1):
                        if rx.search(line):
                            lines.append(f"{f}:{n}:{line[:300]}")
                except OSError:
                    continue
                if len(lines) > max_results:
                    break
        if not lines:
            return "No matches."
        extra = f"\n... {len(lines) - max_results} more matches (narrow the pattern or path)" if len(lines) > max_results else ""
        return "\n".join(lines[:max_results]) + extra
    tools.append(T("grep", "Regex search in files (ripgrep). Returns path:line:text. Use glob like '*.c' to filter.",
                   S({"pattern": s_, "path": s_, "glob": s_, "ignore_case": b_, "context": i_, "max_results": i_},
                     ["pattern"]), grep))

    def find(name: str = "*", path: str = ".", kind: str = "") -> str:
        p = ctx.resolve(path)
        hits = []
        for fp in ctx.ws.walk(p, limit=20000):
            if fp.match(name) or fp.name == name:
                if kind and kind not in sniff(fp):
                    continue
                hits.append(f"{fp}  ({human(fp.stat().st_size)})")
                if len(hits) >= 200:
                    break
        return "\n".join(hits) or "No files found."
    tools.append(T("find", "Find files by name glob (e.g. '*.so', 'main.*') under a folder; kind filters by sniffed "
                   "type (elf, text, pdf, zip...).", S({"name": s_, "path": s_, "kind": s_}), find))

    def file_info(path: str) -> str:
        p = ctx.resolve(path)
        if not p.exists():
            return f"ERROR: not found: {p}"
        if p.is_dir():
            n = sum(1 for _ in ctx.ws.walk(p))
            return f"{p}: directory, {n} files (indexed)"
        st = p.stat()
        lines = [f"path: {p}", f"size: {st.st_size} bytes ({human(st.st_size)})", f"kind: {sniff(p)}",
                 f"modified: {datetime.fromtimestamp(st.st_mtime).isoformat(timespec='seconds')}"]
        if which("file"):
            lines.append("file: " + _run(["file", "-b", str(p)])[1])
        if st.st_size <= 512 * 1024 * 1024:
            h = hashlib.sha256()
            with p.open("rb") as f:
                for block in iter(lambda: f.read(1 << 20), b""):
                    h.update(block)
            lines.append(f"sha256: {h.hexdigest()}")
        if sniff(p) == "elf" and which("readelf"):
            hdr = _run(["readelf", "-h", str(p)])[1]
            keep = [ln.strip() for ln in hdr.splitlines() if any(k in ln for k in ("Class", "Machine", "Type", "Entry"))]
            lines += keep
        return "\n".join(lines)
    tools.append(T("file_info", "Identify a file: size, type (magic + `file`), sha256, ELF arch/entry.",
                   S({"path": s_}, ["path"]), file_info))

    def search_code(query: str, k: int = 6) -> str:
        if ctx.indexer is None:
            return "ERROR: semantic index unavailable"
        ctx.indexer.update(ctx.on_event)
        hits = ctx.indexer.search(query, max(1, min(int(k or 6), 12)))
        if not hits:
            return "No relevant chunks (only dropped text files are indexed; try grep)."
        return "\n\n".join(f"[{h['score']}] {h['path']}:{h['start_line']}-{h['end_line']}\n{h['text'][:900]}"
                           for h in hits)
    tools.append(T("search_code", "Semantic search over the dropped text files (meaning, not exact words). "
                   "Returns the best chunks with path:line ranges.", S({"query": s_, "k": i_}, ["query"]), search_code))

    # ---------------------------------------------------------------- reverse engineering
    def hexdump(path: str, offset: int = 0, length: int = 256) -> str:
        p = ctx.resolve(path)
        if not p.is_file():
            return f"ERROR: not a file: {p}"
        offset, length = max(0, int(offset or 0)), max(1, min(int(length or 256), 4096))
        with p.open("rb") as f:
            f.seek(offset)
            data = f.read(length)
        rows = []
        for i in range(0, len(data), 16):
            chunk = data[i:i + 16]
            hx = " ".join(f"{b:02x}" for b in chunk)
            asc = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
            rows.append(f"{offset + i:08x}  {hx:<47}  |{asc}|")
        return "\n".join(rows) or "(no bytes at that offset)"
    tools.append(T("hexdump", "Hex + ASCII dump of bytes at offset (max 4096 bytes).",
                   S({"path": s_, "offset": i_, "length": i_}, ["path"]), hexdump))

    def strings(path: str, min_len: int = 5, match: str = "", offset: int = 1, limit: int = 300) -> str:
        p = ctx.resolve(path)
        if not p.is_file():
            return f"ERROR: not a file: {p}"
        min_len = max(3, int(min_len or 5))
        if which("strings"):
            out = _run(["strings", "-a", "-t", "x", "-n", str(min_len), str(p)], timeout=120)[1].splitlines()
        else:
            data = p.read_bytes()[:256 * 1024 * 1024]
            out = [f"{m.start():7x} {m.group().decode('ascii')}"
                   for m in re.finditer(rb"[\x20-\x7e]{%d,}" % min_len, data)]
        if match:
            try:
                rx = re.compile(match, re.I)
                out = [s for s in out if rx.search(s)]
            except re.error as e:
                return f"ERROR: bad regex: {e}"
        body, a, b = _page(out, offset, limit)
        return f"{len(out)} strings (hex offset first){'' if b >= len(out) else f'; more at offset={b + 1}'}\n{body}"
    tools.append(T("strings", "Printable strings in a binary with hex file offsets; `match` filters by regex; page "
                   "with offset/limit.", S({"path": s_, "min_len": i_, "match": s_, "offset": i_, "limit": i_},
                                           ["path"]), strings))

    def elf_info(path: str, what: str = "summary") -> str:
        p = ctx.resolve(path)
        if not which("readelf"):
            return missing_tool("readelf")
        flags = {"summary": ["-h", "-l"], "headers": ["-h"], "sections": ["-S", "-W"], "segments": ["-l", "-W"],
                 "dynamic": ["-d"], "symbols": ["-s", "-W", "-C"], "relocs": ["-r", "-W"], "notes": ["-n"],
                 "all": ["-a", "-W", "-C"]}.get(what, ["-h", "-l"])
        code, out = _run(["readelf", *flags, str(p)])
        return out[:READ_MAX_CHARS] + ("\n...[cut; ask for a narrower `what`]" if len(out) > READ_MAX_CHARS else "")
    tools.append(T("elf_info", "readelf on an ELF: what = summary | headers | sections | segments | dynamic | symbols | "
                   "relocs | notes | all.", S({"path": s_, "what": s_}, ["path"]), elf_info))

    def symbols(path: str, match: str = "", offset: int = 1, limit: int = 300) -> str:
        p = ctx.resolve(path)
        if which("nm"):
            code, out = _run(["nm", "-C", "-n", str(p)])
            if "no symbols" in out and which("nm"):
                out = _run(["nm", "-C", "-D", "-n", str(p)])[1]
        elif which("readelf"):
            out = _run(["readelf", "-s", "-W", str(p)])[1]
        else:
            return missing_tool("nm")
        rows = out.splitlines()
        if match:
            rows = [r for r in rows if re.search(match, r, re.I)]
        body, a, b = _page(rows, offset, limit)
        return f"{len(rows)} symbols{'' if b >= len(rows) else f'; more at offset={b + 1}'}\n{body}"
    tools.append(T("symbols", "Symbol table (nm -C; falls back to dynamic symbols if stripped). `match` filters.",
                   S({"path": s_, "match": s_, "offset": i_, "limit": i_}, ["path"]), symbols))

    def disassemble(path: str, symbol: str = "", start: str = "", stop: str = "", offset: int = 1,
                    limit: int = 300) -> str:
        p = ctx.resolve(path)
        if not which("objdump"):
            return missing_tool("objdump")
        argv = ["objdump", "-d", "-C", "-M", "intel", "--no-show-raw-insn", "-w"]
        if symbol:
            argv.append(f"--disassemble={symbol}")
        if start:
            argv.append(f"--start-address={start}")
        if stop:
            argv.append(f"--stop-address={stop}")
        code, out = _run([*argv, str(p)], timeout=180)
        if code != 0 and "unrecognized option" in out:   # ARM objdump has no -M intel
            code, out = _run([a for a in argv if a not in ("-M", "intel")] + [str(p)], timeout=180)
        rows = [r for r in out.splitlines() if r.strip()]
        body, a, b = _page(rows, offset, limit)
        return f"{len(rows)} lines{'' if b >= len(rows) else f'; more at offset={b + 1}'}\n{body}"
    tools.append(T("disassemble", "objdump disassembly (Intel syntax). Give symbol (e.g. main) or start/stop "
                   "addresses (0x...). Paged.", S({"path": s_, "symbol": s_, "start": s_, "stop": s_, "offset": i_,
                                                   "limit": i_}, ["path"]), disassemble))

    def shared_libs(path: str) -> str:
        p = ctx.resolve(path)
        if not which("readelf"):
            return missing_tool("readelf")
        out = _run(["readelf", "-d", str(p)])[1]
        needed = re.findall(r"\(NEEDED\).*\[(.+?)\]", out)
        rpath = re.findall(r"\((?:RPATH|RUNPATH)\).*\[(.+?)\]", out)
        cache = _run(["ldconfig", "-p"])[1] if which("ldconfig") else ""
        lines = []
        for lib in needed:
            m = re.search(rf"^\s*{re.escape(lib)} .*=> (\S+)", cache, re.M)
            lines.append(f"{lib} => {m.group(1) if m else 'not found in ld cache'}")
        if rpath:
            lines.append("rpath/runpath: " + ", ".join(rpath))
        return "\n".join(lines) or "No dynamic dependencies (static binary, or not ELF)."
    tools.append(T("shared_libs", "Shared libraries an ELF needs (like ldd, but never executes the binary).",
                   S({"path": s_}, ["path"]), shared_libs))

    def binwalk_scan(path: str) -> str:
        p = ctx.resolve(path)
        if not which("binwalk"):
            return missing_tool("binwalk")
        return _run(["binwalk", str(p)], timeout=300)[1][:READ_MAX_CHARS]
    tools.append(T("binwalk_scan", "Scan a firmware/blob for embedded files and signatures (binwalk, no extraction).",
                   S({"path": s_}, ["path"]), binwalk_scan))

    def r2(path: str, commands: str = "aaa; afl") -> str:
        p = ctx.resolve(path)
        exe = which("r2") or which("radare2") or which("rizin")
        if not exe:
            return missing_tool("r2")
        for c in re.split(r"[;\n]", commands):
            c = c.strip()
            if c.startswith(("w", "o", ".", "#!", "=", "e ", "e=")) or "!" in c or "`" in c or ">" in c or "|" in c:
                return f"ERROR: r2 command `{c}` is not allowed (no writes, shell escapes, pipes or file output)."
        code, out = _run([exe, "-q", "-e", "scr.color=0", "-e", "scr.interactive=false", "-c", commands, str(p)],
                         timeout=300)
        return out[:READ_MAX_CHARS] + ("\n...[cut]" if len(out) > READ_MAX_CHARS else "")
    tools.append(T("r2", "Run read-only radare2/rizin commands, e.g. 'aaa; afl', 'aaa; pdf @ main', 'iz', 'ii', "
                   "'aaa; pdc @ sym.check' (no writes).", S({"path": s_, "commands": s_}, ["path"]), r2))

    def ghidra_decompile(path: str, function: str = "") -> str:
        exe = ghidra_headless()
        if not exe:
            return ("ERROR: Ghidra headless not found. Optional: install Ghidra and set GHIDRA_HOME. "
                    "Use r2 'pdc' or disassemble meanwhile.")
        p = ctx.resolve(path)
        work = ctx.ws.sandbox / "ghidra"
        scripts = work / "scripts"
        scripts.mkdir(parents=True, exist_ok=True)
        (scripts / "AtlasDecompile.java").write_text(GHIDRA_SCRIPT)
        out_file = work / f"{p.name}.decompiled.c"
        argv = [exe, str(work), "atlas_proj", "-import", str(p), "-overwrite", "-scriptPath", str(scripts),
                "-postScript", "AtlasDecompile.java", str(out_file), function or "all", "-deleteProject"]
        if ctx.on_event:
            ctx.on_event("ghidra headless analysis (can take minutes)")
        code, out = _run(argv, timeout=1800)
        if not out_file.exists():
            return f"ERROR: ghidra produced no output (exit {code}).\n{out[-3000:]}"
        text = out_file.read_text(errors="replace")
        return f"decompiled C saved to {out_file} ({len(text)} chars); read more with read_file\n" + text[:READ_MAX_CHARS]
    tools.append(T("ghidra_decompile", "Decompile with Ghidra headless (optional, slow). function name or empty for all.",
                   S({"path": s_, "function": s_}, ["path"]), ghidra_decompile))

    def pdf_text(path: str, pages: str = "1-5") -> str:
        p = ctx.resolve(path)
        try:
            from pypdf import PdfReader
        except ImportError:
            return "ERROR: pypdf not installed (uv sync)"
        try:
            reader = PdfReader(str(p))
        except Exception as e:
            return f"ERROR: cannot open PDF: {e}"
        n = len(reader.pages)
        m = re.match(r"^\s*(\d+)\s*(?:-\s*(\d+))?\s*$", str(pages or "1-5"))
        a, b = (int(m.group(1)), int(m.group(2) or m.group(1))) if m else (1, 5)
        a, b = max(1, a), min(n, b)
        parts = []
        for i in range(a - 1, b):
            try:
                parts.append(f"--- page {i + 1} ---\n{reader.pages[i].extract_text() or ''}")
            except Exception as e:
                parts.append(f"--- page {i + 1} --- (extract failed: {e})")
        text = "\n".join(parts)
        return f"{p.name}: {n} pages, showing {a}-{b}\n" + text[:READ_MAX_CHARS]
    tools.append(T("pdf_text", "Extract text from PDF pages, e.g. pages='1-5' or '12'.",
                   S({"path": s_, "pages": s_}, ["path"]), pdf_text))

    def archive_list(path: str) -> str:
        return list_archive(ctx.resolve(path))
    tools.append(T("archive_list", "List the contents of a zip/tar/tar.gz/jar/apk/whl archive.",
                   S({"path": s_}, ["path"]), archive_list))

    def archive_extract(path: str) -> str:
        p = ctx.resolve(path)
        if not is_archive(p, sniff(p)):
            return "ERROR: not a zip/tar archive (firmware? try binwalk_scan)"
        dest = ctx.ws.sandbox / "extracted" / p.name.replace(".", "_")
        result = safe_extract(p, dest)
        if not result.startswith("ERROR"):
            ctx.ws.add(dest, copy=False)
        return result
    tools.append(T("archive_extract", "Safely extract an archive into the session sandbox (never next to the original). "
                   "The extracted folder is added to the workspace.", S({"path": s_}, ["path"]), archive_extract))

    # ---------------------------------------------------------------- planning / memory
    def update_plan(steps: Any = None, items: Any = None) -> str:
        raw = steps if steps is not None else items
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except json.JSONDecodeError:
                raw = [ln for ln in raw.splitlines() if ln.strip()]
        plan = []
        for it in raw or []:
            if isinstance(it, dict):
                text = str(it.get("step") or it.get("title") or it.get("text") or it.get("task") or "").strip()
                status = str(it.get("status") or "pending").lower().replace(" ", "_")
            else:
                text = str(it).strip()
                status = "pending"
                m = re.match(r"^\s*(?:[-*]\s*)?\[(.)\]\s*(.+)$", text)
                if m:
                    status = {"x": "done", "X": "done", ">": "in_progress", "~": "in_progress", "!": "blocked"}.get(
                        m.group(1), "pending")
                    text = m.group(2)
            if status not in ("pending", "in_progress", "done", "blocked"):
                status = "done" if status in ("completed", "complete", "finished") else "pending"
            if text:
                plan.append({"step": text, "status": status})
        ctx.plan = plan
        if ctx.on_plan:
            ctx.on_plan(plan)
        open_ = sum(1 for s in plan if s["status"] not in ("done",))
        return f"Plan updated: {len(plan)} steps, {open_} open."
    tools.append(T("update_plan", "Set your visible plan/todo list. Call it first, then whenever a step changes. "
                   "steps = [{step, status: pending|in_progress|done|blocked}]. Send the full list each time.",
                   S({"steps": {"type": "array", "items": {"type": "object", "properties": {
                       "step": s_, "status": s_}}}}, ["steps"]), update_plan))

    def notes(action: str = "append", text: str = "") -> str:
        ctx.session_dir.mkdir(parents=True, exist_ok=True)
        if action == "read":
            return ctx.notes_path.read_text() if ctx.notes_path.exists() else "(no notes yet)"
        if not text.strip():
            return "ERROR: text is empty"
        with ctx.notes_path.open("a") as f:
            f.write(f"\n- [{datetime.now().strftime('%H:%M')}] {text.strip()}\n")
        return f"Noted ({ctx.notes_path})."
    tools.append(T("notes", "Your scratchpad that survives context compaction. action=append (save a finding, "
                   "address, root cause, next step) or read.", S({"action": s_, "text": s_}), notes))

    def finish(summary: str, status: str = "done") -> str:
        ctx.finished = {"summary": summary, "status": status}
        return "Finished. Now write your final answer for the user."
    tools.append(T("finish", "Call when the goal is done (status=done), you are stuck (status=stuck), or you need "
                   "the user's input (status=need_input). summary = what you did / found.",
                   S({"summary": s_, "status": s_}, ["summary"]), finish))

    def save_lesson(title: str, markdown: str) -> str:
        ctx.reports_dir.mkdir(parents=True, exist_ok=True)
        slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:60] or "lesson"
        stamp = datetime.now().strftime("%Y-%m-%d-%H%M")
        md = ctx.reports_dir / f"lesson-{stamp}-{slug}.md"
        body = markdown if markdown.lstrip().startswith("# ") else f"# {title}\n\n{markdown}"
        md.write_text(body)
        ctx.lessons.append(str(md))
        out = f"Saved lesson: {md}"
        if which("pandoc"):
            docx = md.with_suffix(".docx")
            code, msg = _run(["pandoc", str(md), "-o", str(docx)], timeout=120)
            out += f"\nSaved docx: {docx}" if code == 0 else f"\n(docx export failed: {msg[:200]})"
        return out
    tools.append(T("save_lesson", "Teach mode: save the finished lesson as Markdown (and .docx if pandoc is installed) "
                   "in data/reports/.", S({"title": s_, "markdown": s_}, ["title", "markdown"]), save_lesson))

    # ============================================================================ CHANGE tools
    def _check_target(p: Path) -> str | None:
        if str(p) in ctx.ws.originals_protected():
            copy = next(f.copy for f in ctx.ws.files if f.path == str(p))
            return f"ERROR: {p} is an original; work on the sandbox copy {copy}"
        return None

    def write_file(path: str, content: str) -> str:
        p = ctx.resolve(path)
        err = _check_target(p)
        if err:
            return err
        if p.exists() and p.is_dir():
            return f"ERROR: {p} is a directory"
        old = p.read_text(errors="replace") if p.exists() else None
        preview = unified_diff(old, content, p.name) if old is not None else \
            f"new file {p} ({len(content)} chars)\n" + "\n".join(f"+{ln}" for ln in content.splitlines()[:40])
        ok, fb = ctx.perms.check("edit", f"write {p}", preview, path=p, scope=ctx.scope_of(p))
        if not ok:
            return "DENIED by the user." + (f" Their note: {fb}" if fb else " Ask or try another approach.")
        p.parent.mkdir(parents=True, exist_ok=True)
        if old is not None:
            backup = ctx.ws.sandbox / "backups" / f"{p.name}.{datetime.now().strftime('%H%M%S')}"
            backup.parent.mkdir(parents=True, exist_ok=True)
            backup.write_text(old)
        p.write_text(content)
        return f"Wrote {p} ({len(content)} chars)" + (" (previous version backed up in the sandbox)" if old else "")
    tools.append(T("write_file", "Create or overwrite a text file (the user sees a diff and approves).",
                   S({"path": s_, "content": s_}, ["path", "content"]), write_file, Tier.CHANGE))

    def edit_file(path: str, old: str, new: str, replace_all: bool = False) -> str:
        p = ctx.resolve(path)
        err = _check_target(p)
        if err:
            return err
        if not p.is_file():
            return f"ERROR: not found: {p}"
        text = p.read_text(errors="replace")
        count = text.count(old) if old else 0
        if count == 0:
            close = difflib.get_close_matches(old.strip().splitlines()[0] if old.strip() else "",
                                              text.splitlines(), n=3, cutoff=0.6)
            hint = ("\nClosest lines:\n" + "\n".join(close)) if close else ""
            return f"ERROR: `old` text not found in {p}. Copy it exactly (whitespace matters) from read_file.{hint}"
        if count > 1 and not replace_all:
            return f"ERROR: `old` appears {count} times in {p}; add surrounding lines to make it unique, or replace_all=true"
        updated = text.replace(old, new) if replace_all else text.replace(old, new, 1)
        diff = unified_diff(text, updated, p.name)
        ok, fb = ctx.perms.check("edit", f"edit {p}", diff, path=p, scope=ctx.scope_of(p))
        if not ok:
            return "DENIED by the user." + (f" Their note: {fb}" if fb else " Ask or try another approach.")
        backup = ctx.ws.sandbox / "backups" / f"{p.name}.{datetime.now().strftime('%H%M%S')}"
        backup.parent.mkdir(parents=True, exist_ok=True)
        backup.write_text(text)
        p.write_text(updated)
        return f"Edited {p} ({count if replace_all else 1} replacement).\n{diff[:3000]}"
    tools.append(T("edit_file", "Edit a file by exact string replacement: `old` must match exactly once (or set "
                   "replace_all). The user sees the diff and approves.",
                   S({"path": s_, "old": s_, "new": s_, "replace_all": b_}, ["path", "old", "new"]),
                   edit_file, Tier.CHANGE))

    def _command(display: str, argv: list[str], cwd: str, timeout: int) -> str:
        wd = ctx.resolve(cwd or ".")
        if not wd.is_dir():
            return f"ERROR: cwd is not a folder: {wd}"
        roots = ctx.ws.roots()
        if not any(wd == r or r in wd.parents for r in roots):
            return f"ERROR: commands may only run inside {', '.join(map(str, roots[:3]))} (or dropped folders)"
        ok, fb = ctx.perms.check("command", f"run: {display}", f"$ {display}\n  (in {wd})")
        if not ok:
            return "DENIED by the user." + (f" Their note: {fb}" if fb else " Ask or try another approach.")
        t = max(5, min(int(timeout or ctx.shell_cfg.get("command_timeout_s", 120)), 3600))
        code, out, secs, jailed = ctx.exec(argv, wd, t)
        status = f"timed out after {t}s" if code is None else f"exit {code}"
        return f"[{status}, {secs:.1f}s{', sandboxed' if jailed else ''}]\n{out.strip() or '(no output)'}"

    def run_shell(command: str, cwd: str = "", timeout: int = 0) -> str:
        why = blocked_command(command)
        if why:
            return f"BLOCKED: {why}. Atlas never runs that; find another way or tell the user."
        return _command(command, ["bash", "-c", command], cwd, timeout)
    tools.append(T("run_shell", "Run a bash command in the project folder (user approves). Output streams live. "
                   "No sudo/rm/network sends.", S({"command": s_, "cwd": s_, "timeout": i_}, ["command"]),
                   run_shell, Tier.CHANGE))

    def run_python(code: str, timeout: int = 0) -> str:
        why = blocked_python(code)
        if why:
            return f"BLOCKED: {why}."
        ctx.snippet_n += 1
        scratch = ctx.ws.sandbox / "scratch"
        scratch.mkdir(parents=True, exist_ok=True)
        f = scratch / f"snippet_{ctx.snippet_n:03d}.py"
        f.write_text(code)
        first = code.strip().splitlines()[0][:80] if code.strip() else ""
        return _command(f"python {f.name}   # {first}", [sys.executable, str(f)], "", timeout)
    tools.append(T("run_python", "Run a Python snippet (parse a file format, decode bytes, compute, test an idea). "
                   "User approves. Print what you need.", S({"code": s_, "timeout": i_}, ["code"]),
                   run_python, Tier.CHANGE))

    def run_tests(command: str = "", path: str = "") -> str:
        wd = ctx.resolve(path or ".")
        cmd = command or detect_test_command(wd)
        if not cmd:
            return "ERROR: no test setup detected; pass command (e.g. 'make test')."
        why = blocked_command(cmd)
        if why:
            return f"BLOCKED: {why}."
        return _command(cmd, ["bash", "-c", cmd], str(wd), int(ctx.shell_cfg.get("command_timeout_s", 120)) * 3)
    tools.append(T("run_tests", "Run the project's tests (auto-detects pytest, cargo, go, npm, make, ctest) or the given "
                   "command. User approves.", S({"command": s_, "path": s_}), run_tests, Tier.CHANGE))

    return tools


def detect_test_command(wd: Path) -> str:
    if (wd / "pyproject.toml").exists() or (wd / "pytest.ini").exists() or (wd / "tests").is_dir():
        if (wd / "uv.lock").exists() and which("uv"):
            return "uv run pytest -q"
        return f"{sys.executable} -m pytest -q" if (wd / "tests").is_dir() else "pytest -q"
    if (wd / "Cargo.toml").exists():
        return "cargo test"
    if (wd / "go.mod").exists():
        return "go test ./..."
    if (wd / "package.json").exists():
        return "npm test --silent"
    if (wd / "CMakeLists.txt").exists() and (wd / "build").is_dir():
        return "ctest --test-dir build --output-on-failure"
    mk = wd / "Makefile"
    if mk.exists() and re.search(r"^test:", mk.read_text(errors="replace"), re.M):
        return "make test"
    return ""


class ShellRegistry(ToolRegistry):
    """Same registry as chat Atlas (forbidden names can't be registered), but the shell's CHANGE tools ask
    for permission themselves (they need to show a diff / command), so the registry doesn't double-ask."""

    def call(self, name: str, args: dict[str, Any] | str | None) -> str:
        if isinstance(args, str):
            try:
                args = json.loads(args or "{}")
            except json.JSONDecodeError:
                return f"ERROR: arguments for {name} were not valid JSON"
        args = args or {}
        if name not in self._tools:
            return f"ERROR: unknown tool '{name}'. Available: {', '.join(self.names())}"
        tool = self._tools[name]
        try:
            result = tool.func(**args)
        except TypeError as e:
            result = f"ERROR: bad arguments for {name}: {e}"
        except KeyboardInterrupt:
            raise
        except Exception as e:   # a tool must never crash the loop
            result = f"ERROR: {e.__class__.__name__}: {e}"
        if self.audit:
            denied = result.startswith(("DENIED", "BLOCKED"))
            self.audit(name, json.dumps(args, default=str)[:4000], tool.tier.value, not denied, result)
        return result


def build_shell_registry(ctx: ToolContext, audit=None, extra: list[Tool] | None = None) -> ShellRegistry:
    reg = ShellRegistry(audit=audit)
    for t in make_tools(ctx) + list(extra or []):
        reg.register(t)
    return reg


GHIDRA_SCRIPT = r"""// Atlas: decompile one function (or all) to a C file.  args: <out_file> <function|all>
import ghidra.app.script.GhidraScript;
import ghidra.app.decompiler.*;
import ghidra.program.model.listing.*;
import java.io.*;

public class AtlasDecompile extends GhidraScript {
    @Override
    public void run() throws Exception {
        String[] args = getScriptArgs();
        String outPath = args.length > 0 ? args[0] : "decompiled.c";
        String want = args.length > 1 ? args[1] : "all";
        DecompInterface ifc = new DecompInterface();
        ifc.openProgram(currentProgram);
        try (PrintWriter out = new PrintWriter(new FileWriter(outPath))) {
            FunctionIterator it = currentProgram.getFunctionManager().getFunctions(true);
            int n = 0;
            while (it.hasNext() && !monitor.isCancelled()) {
                Function f = it.next();
                if (!want.equals("all") && !f.getName().equals(want)) continue;
                DecompileResults res = ifc.decompileFunction(f, 60, monitor);
                if (res != null && res.decompileCompleted()) {
                    out.println("// " + f.getName() + " @ " + f.getEntryPoint());
                    out.println(res.getDecompiledFunction().getC());
                    n++;
                }
                if (want.equals("all") && n >= 400) break;
            }
        }
    }
}
"""
