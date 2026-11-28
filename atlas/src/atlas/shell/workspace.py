"""Dropped files: parse paths out of what the user typed, sniff types, index trees, sandbox copies.

Things the user can drop:
  - plain paths, ~/paths, relative paths, globs (src/**/*.c), @mentions (@main.c)
  - drag-and-drop pastes from a terminal: '/a/b c.pdf'  /a/b\\ c.pdf  file:///a/b%20c.pdf
  - folders (indexed recursively, junk dirs skipped), binaries, PDFs, archives, logs
Binaries and archives are copied into the session sandbox so reverse engineering never touches originals.
"""

from __future__ import annotations

import glob
import os
import re
import shlex
import shutil
import tarfile
import zipfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

SKIP_DIRS = {".git", ".hg", ".svn", "node_modules", ".venv", "venv", "__pycache__", ".mypy_cache",
             ".pytest_cache", ".ruff_cache", ".tox", "dist", "build", ".idea", ".vscode", "target", ".cache"}
TEXT_EXT = {".py", ".c", ".h", ".cc", ".cpp", ".hpp", ".rs", ".go", ".java", ".kt", ".js", ".ts", ".tsx",
            ".jsx", ".json", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".md", ".txt", ".rst", ".sh", ".bash",
            ".zsh", ".fish", ".log", ".csv", ".tsv", ".xml", ".html", ".css", ".sql", ".lua", ".rb", ".php",
            ".swift", ".m", ".s", ".asm", ".S", ".ld", ".cmake", ".mk", ".tex", ".bib", ".dts", ".dtsi",
            ".v", ".sv", ".vhd", ".ino", ".proto", ".gradle", ".r", ".jl", ".zig", ".nim", ".hs", ".ml", ".ex",
            ".exs", ".erl", ".dart", ".scala", ".clj", ".patch", ".diff", ".service", ".conf", ".env", ".lock"}
ARCHIVE_EXT = (".zip", ".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tbz2", ".tar.xz", ".txz", ".jar", ".apk", ".whl")
MAGIC = [
    (b"\x7fELF", "elf"), (b"MZ", "pe"), (b"\xcf\xfa\xed\xfe", "macho"), (b"\xfe\xed\xfa\xcf", "macho"),
    (b"\xca\xfe\xba\xbe", "macho/java-class"), (b"%PDF", "pdf"), (b"PK\x03\x04", "zip"),
    (b"\x1f\x8b", "gzip"), (b"BZh", "bzip2"), (b"\xfd7zXZ\x00", "xz"), (b"7z\xbc\xaf\x27\x1c", "7z"),
    (b"Rar!", "rar"), (b"\x89PNG", "png"), (b"\xff\xd8\xff", "jpeg"), (b"GIF8", "gif"),
    (b"SQLite format 3", "sqlite"), (b"\x00asm", "wasm"), (b"dex\n", "dex"), (b"hsqs", "squashfs"),
    (b"\xd0\xcf\x11\xe0", "ole/office"), (b"OggS", "ogg"), (b"RIFF", "riff"), (b"\x1a\x45\xdf\xa3", "mkv/webm"),
]
GLOB_CHARS = set("*?[")


@dataclass
class DroppedFile:
    path: str                 # absolute original path
    kind: str                 # text | elf | pe | pdf | zip | ... | dir | binary
    size: int
    files: int = 1            # for dirs: how many files were indexed
    copy: str | None = None   # sandbox copy (reverse engineering works on this)
    note: str = ""

    def work_path(self) -> str:
        return self.copy or self.path


def sniff(path: Path, head: bytes | None = None) -> str:
    """Cheap file-type guess from magic bytes, then extension, then a text/binary check."""
    if path.is_dir():
        return "dir"
    try:
        if head is None:
            with path.open("rb") as f:
                head = f.read(4096)
    except OSError:
        return "unreadable"
    for magic, kind in MAGIC:
        if head.startswith(magic):
            if kind == "zip" and path.suffix.lower() in (".jar", ".apk", ".whl", ".docx", ".xlsx", ".pptx"):
                return f"zip/{path.suffix.lower()[1:]}"
            return kind
    if len(head) > 262 and head[257:262] == b"ustar":
        return "tar"
    if not head:
        return "empty"
    if b"\x00" in head:
        return "binary"
    try:
        head.decode("utf-8")
        return "text"
    except UnicodeDecodeError as e:
        # a multi-byte char cut at the 4096 boundary is still text
        if e.start > len(head) - 4:
            return "text"
        printable = sum(32 <= b < 127 or b in (9, 10, 13) for b in head) / len(head)
        return "text" if printable > 0.9 else "binary"


def is_texty(kind: str) -> bool:
    return kind in ("text", "empty")


def is_archive(path: Path, kind: str) -> bool:
    return kind in ("zip", "tar", "gzip", "bzip2", "xz") or kind.startswith("zip/") or \
        str(path).lower().endswith(ARCHIVE_EXT)


def human(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


# ----------------------------------------------------------------------------- parsing user input
_TOKEN_RE = re.compile(r"'[^']*'|\"[^\"]*\"|(?:\\ |\S)+")


def _tokens(text: str) -> list[str]:
    try:
        return shlex.split(text, posix=True)
    except ValueError:    # unbalanced quote, e.g. "don't"
        out = []
        for t in _TOKEN_RE.findall(text):
            if len(t) >= 2 and t[0] == t[-1] and t[0] in "'\"":
                t = t[1:-1]
            out.append(t.replace("\\ ", " "))
        return out


def _clean(tok: str) -> str:
    tok = tok.strip().rstrip(",;")
    if tok.startswith("file://"):
        tok = unquote(urlparse(tok).path)
    return os.path.expanduser(tok)


def extract_paths(text: str, cwd: Path, force: bool = False) -> tuple[list[Path], list[str]]:
    """Return (existing paths found in the text, tokens that looked like paths but don't exist)."""
    found: list[Path] = []
    missing: list[str] = []
    for raw in _tokens(text):
        mention = raw.startswith("@") and len(raw) > 1
        tok = _clean(raw[1:] if mention else raw)
        if not tok:
            continue
        looks = force or mention or "/" in tok or raw.startswith(("~", "file://")) or tok.startswith(".")
        if GLOB_CHARS & set(tok) and (looks or "." in tok):
            pattern = tok if os.path.isabs(tok) else str(cwd / tok)
            hits = sorted(glob.glob(pattern, recursive=True))
            if hits:
                found.extend(Path(h) for h in hits)
            else:
                missing.append(raw.rstrip(",;.:"))
            continue
        p = Path(tok) if os.path.isabs(tok) else cwd / tok
        if p.exists() and (looks or "." in Path(tok).name):
            found.append(p)
        elif force or mention or raw.startswith(("~/", "./", "file://")) or (tok.startswith("/") and len(tok) > 1):
            missing.append(raw.rstrip(",;.:"))
    seen, uniq = set(), []
    for p in found:
        r = p.resolve()
        if r not in seen:
            seen.add(r)
            uniq.append(r)
    return uniq, missing


def leftover_words(text: str, cwd: Path) -> str:
    """What remains of the input after removing every token that is an existing path / glob / @mention."""
    rest = []
    for raw in _tokens(text):
        tok = _clean(raw[1:] if raw.startswith("@") and len(raw) > 1 else raw)
        p = Path(tok) if os.path.isabs(tok) else cwd / tok
        if tok and (p.exists() or (GLOB_CHARS & set(tok) and glob.glob(str(p), recursive=True))):
            continue
        rest.append(raw)
    return " ".join(rest).strip()


# ----------------------------------------------------------------------------- workspace
@dataclass
class Workspace:
    cwd: Path
    sandbox: Path                         # data/sandbox/<session>
    copy_max_bytes: int = 512 * 1024 * 1024
    index_max_files: int = 4000
    files: list[DroppedFile] = field(default_factory=list)
    reverse_mode: bool = False

    # -- persistence
    def to_json(self) -> list[dict[str, Any]]:
        return [asdict(f) for f in self.files]

    def load_json(self, items: list[dict[str, Any]] | None) -> None:
        self.files = [DroppedFile(**i) for i in (items or [])]

    # -- adding / dropping
    def add(self, path: Path, copy: bool | None = None) -> DroppedFile:
        path = path.expanduser().resolve()
        for f in self.files:
            if f.path == str(path):
                return f
        kind = sniff(path)
        if path.is_dir():
            n, size = 0, 0
            for fp in self.walk(path):
                n += 1
                try:
                    size += fp.stat().st_size
                except OSError:
                    pass
            df = DroppedFile(str(path), "dir", size, files=n)
            if n >= self.index_max_files:
                df.note = f"large tree: indexed the first {self.index_max_files} files"
        else:
            df = DroppedFile(str(path), kind, path.stat().st_size)
        want_copy = copy if copy is not None else (
            self.reverse_mode or (df.kind not in ("text", "empty", "dir", "pdf") and not df.kind.startswith("png")))
        if want_copy and df.size <= self.copy_max_bytes:
            df.copy = str(self._copy(path))
        self.files.append(df)
        return df

    def drop(self, query: str) -> list[DroppedFile]:
        gone = [f for f in self.files if query in (f.path, Path(f.path).name) or
                (query.isdigit() and self.files.index(f) == int(query) - 1)]
        self.files = [f for f in self.files if f not in gone]
        return gone

    def _copy(self, path: Path) -> Path:
        self.sandbox.mkdir(parents=True, exist_ok=True)
        dst = self.sandbox / "copies" / path.name
        i = 1
        while dst.exists():
            dst = self.sandbox / "copies" / f"{path.stem}-{i}{path.suffix}"
            i += 1
        dst.parent.mkdir(parents=True, exist_ok=True)
        if path.is_dir():
            shutil.copytree(path, dst, ignore=shutil.ignore_patterns(*SKIP_DIRS), symlinks=True)
        else:
            shutil.copy2(path, dst)
        return dst

    def walk(self, root: Path, limit: int | None = None):
        limit = limit or self.index_max_files
        n = 0
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.endswith(".egg-info"))
            for name in sorted(filenames):
                yield Path(dirpath) / name
                n += 1
                if n >= limit:
                    return

    def roots(self) -> list[Path]:
        """Folders the agent may write into (with permission): cwd, sandbox, dropped folders."""
        out = [self.cwd.resolve(), self.sandbox.resolve()]
        for f in self.files:
            p = Path(f.work_path())
            out.append(p if f.kind == "dir" else p.parent)
        return out

    def originals_protected(self) -> set[str]:
        """Originals that have a sandbox copy: edits must go to the copy."""
        return {f.path for f in self.files if f.copy}

    def text_files(self, max_bytes: int = 2_000_000) -> list[Path]:
        out = []
        for f in self.files:
            root = Path(f.work_path())
            items = self.walk(root) if f.kind == "dir" else [root]
            for p in items:
                try:
                    if p.is_file() and p.stat().st_size <= max_bytes and is_texty(sniff(p)):
                        out.append(p)
                except OSError:
                    continue
        return out

    # -- overview for the system prompt
    def overview(self, max_chars: int = 3500) -> str:
        if not self.files:
            return "(no files dropped yet; you can still work in the current folder)"
        lines = []
        for i, f in enumerate(self.files, 1):
            desc = f"{i}. {f.path}  [{f.kind}, {human(f.size)}" + (f", {f.files} files" if f.kind == "dir" else "") + "]"
            if f.copy:
                desc += f"\n   work on the sandbox copy: {f.copy}"
            if f.note:
                desc += f"\n   note: {f.note}"
            lines.append(desc)
        for f in self.files:
            if f.kind == "dir":
                lines.append(f"\nTree of {f.work_path()}:\n" + self.tree(Path(f.work_path()), max_lines=60))
        text = "\n".join(lines)
        return text if len(text) <= max_chars else text[:max_chars] + "\n...(use list_dir / find for more)"

    def tree(self, root: Path, max_lines: int = 80) -> str:
        lines: list[str] = []
        root = root.resolve()
        for p in self.walk(root, limit=max_lines * 4):
            rel = p.relative_to(root)
            try:
                size = human(p.stat().st_size)
            except OSError:
                size = "?"
            lines.append(f"  {rel}  ({size})")
            if len(lines) >= max_lines:
                lines.append("  ...")
                break
        return "\n".join(lines) or "  (empty)"


# ----------------------------------------------------------------------------- archives
def list_archive(path: Path, limit: int = 300) -> str:
    try:
        if zipfile.is_zipfile(path):
            with zipfile.ZipFile(path) as z:
                infos = z.infolist()
                rows = [f"{i.file_size:>10}  {i.filename}" for i in infos[:limit]]
                more = len(infos) - limit
        elif tarfile.is_tarfile(path):
            with tarfile.open(path) as t:
                members = t.getmembers()
                rows = [f"{m.size:>10}  {m.name}{'/' if m.isdir() else ''}" for m in members[:limit]]
                more = len(members) - limit
        else:
            return "ERROR: not a zip or tar archive (try binwalk_scan for firmware images)"
    except (OSError, zipfile.BadZipFile, tarfile.TarError) as e:
        return f"ERROR: {e}"
    return "\n".join(rows) + (f"\n... {more} more entries" if more > 0 else "")


def safe_extract(path: Path, dest: Path) -> str:
    """Extract into dest, refusing absolute paths / .. traversal / links pointing outside."""
    dest.mkdir(parents=True, exist_ok=True)
    dest_r = dest.resolve()
    n = 0
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as z:
            for info in z.infolist():
                target = (dest / info.filename).resolve()
                if dest_r != target and dest_r not in target.parents:
                    return f"ERROR: unsafe path in archive: {info.filename}"
            z.extractall(dest)
            n = len(z.infolist())
    elif tarfile.is_tarfile(path):
        with tarfile.open(path) as t:
            t.extractall(dest, filter="data")   # Python 3.12: blocks traversal, devices, absolute links
            n = len(t.getmembers())
    else:
        return "ERROR: not a zip or tar archive"
    return f"Extracted {n} entries into {dest}"
