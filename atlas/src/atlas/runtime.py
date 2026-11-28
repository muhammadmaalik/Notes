"""Managed Ollama, hardware detection, and the model catalog used by the first-run wizard.

Nothing here talks to a cloud API. Pulls go to the local Ollama (`POST /api/pull`).
The GUI starts `ollama serve` as a child process when nothing is already listening;
a system-wide Ollama already running on the same port is reused (and not stopped on exit).
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import stat
import subprocess
import time
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

import httpx

from .system import gpu_stats

# Official Linux amd64 archive (same file the ollama.com install script downloads).
OLLAMA_LINUX_URL = "https://ollama.com/download/ollama-linux-amd64.tgz"
DEFAULT_HOST = "http://127.0.0.1:11434"


# ----------------------------------------------------------------------------- hardware
@dataclass
class GPU:
    name: str
    vram_mb: int


@dataclass
class Hardware:
    gpus: list[GPU]
    ram_mb: int
    source: str = "probe"          # probe | unknown

    @property
    def total_vram_mb(self) -> int:
        return sum(g.vram_mb for g in self.gpus)

    @property
    def profile(self) -> str:
        """Which shipped config fits this machine (homepc / laptop)."""
        # Home PC: 16+12 GB VRAM and plenty of RAM. Laptop: 8 GB + 32 GB is still "laptop".
        if self.total_vram_mb >= 20000 and self.ram_mb >= 24000:
            return "homepc"
        return "laptop"

    def summary(self) -> str:
        if self.gpus:
            g = ", ".join(f"{g.name} ({_gb(g.vram_mb * 1024**2)})" for g in self.gpus)
        else:
            g = "no NVIDIA GPU detected (CPU only)"
        return f"{g} · {_gb(self.ram_mb * 1024**2)} system RAM"


def ram_mb() -> int:
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemTotal:"):
                return int(line.split()[1]) // 1024
    except (OSError, ValueError):
        pass
    return 0


def detect_hardware() -> Hardware:
    ram = ram_mb()
    stats = gpu_stats()
    if stats:
        gpus = [GPU(name=s["name"], vram_mb=int(s["mem_total"] or 0)) for s in stats]
        return Hardware(gpus, ram, "nvidia-smi")
    # nvidia-smi missing: try lspci so the wizard can still say "there's a GPU, install drivers"
    gpus = []
    lspci = shutil.which("lspci")
    if lspci:
        try:
            out = subprocess.run([lspci], capture_output=True, text=True, timeout=5).stdout
        except (subprocess.SubprocessError, OSError):
            out = ""
        for line in out.splitlines():
            if "NVIDIA" in line or "GeForce" in line or "RTX" in line:
                name = line.split(":", 2)[-1].strip()
                name = name.replace("NVIDIA Corporation", "").replace("NVIDIA", "").strip(" []")
                gpus.append(GPU(name=name or "NVIDIA GPU", vram_mb=0))
    return Hardware(gpus, ram, "probe")


def _gb(n_bytes: float) -> str:
    gb = n_bytes / 1024**3
    return f"{gb:.0f} GB" if gb >= 9.5 else f"{gb:.1f} GB"


# ----------------------------------------------------------------------------- model catalog (sizes verified on ollama.com, Nov 2026)
@dataclass
class CatalogModel:
    tag: str
    size_gb: float
    role: str
    title: str
    blurb: str
    required: bool = False          # always recommended (embeddings)
    profiles: tuple[str, ...] = ("laptop", "homepc")
    optional: bool = False          # shown unchecked: heavy / heavy_coder
    min_total_gb: float = 0         # skip recommending if VRAM+RAM is below this


CATALOG: list[CatalogModel] = [
    CatalogModel("qwen3-embedding:0.6b", 0.6, "embed", "Embeddings",
                 "Memory and semantic search over dropped files. Tiny; always install.",
                 required=True),
    CatalogModel("qwen3.5:4b", 2.5, "fast", "Fast (4B)",
                 "Quick summaries and bookkeeping on the laptop.",
                 profiles=("laptop",)),
    CatalogModel("qwen3.5:9b", 6.6, "fast", "Fast (9B)",
                 "Summaries and bookkeeping. Default fast model on the home PC.",
                 profiles=("homepc",)),
    CatalogModel("qwen3-coder:30b", 19.0, "worker", "Worker · Qwen3-Coder 30B-A3B",
                 "Main coding/debug agent. 19 GB MoE (3B active). Fits fully on a 16+12 GB pair; "
                 "on an 8 GB laptop it offloads some layers to RAM.",
                 min_total_gb=28),
    CatalogModel("gpt-oss:20b", 14.0, "reasoning", "Reasoning · gpt-oss 20B",
                 "Stronger general reasoning. Also the worker fallback on the home PC until the coder is pulled.",
                 profiles=("homepc",), min_total_gb=20),
    CatalogModel("qwen3.5:9b", 6.6, "reasoning", "Reasoning (9B)",
                 "Everyday reasoning on the laptop (the 20B does not fit comfortably in 8 GB).",
                 profiles=("laptop",)),
    CatalogModel("qwen3.8:27b", 17.0, "deep", "Deep · Qwen3.8 27B",
                 "Used automatically after a few failed attempts, or when you pick Deep.",
                 profiles=("homepc",), min_total_gb=36),
    CatalogModel("gpt-oss:120b", 65.0, "heavy", "Heavy · gpt-oss 120B",
                 "Optional and slow. 65 GB, so part of it pages from disk. Only on the home PC, via the model picker.",
                 profiles=("homepc",), optional=True, min_total_gb=48),
]


def recommend(hw: Hardware) -> list[CatalogModel]:
    """Models to pre-check in the wizard, given this machine."""
    profile = hw.profile
    total_gb = (hw.total_vram_mb + hw.ram_mb) / 1024
    out, seen = [], set()
    for m in CATALOG:
        if m.optional:
            continue
        if profile not in m.profiles:
            continue
        if m.min_total_gb and total_gb < m.min_total_gb:
            continue
        key = (m.role, m.tag)
        if key in seen:
            continue
        seen.add(key)
        out.append(m)
    # If the 30B worker doesn't fit, still give a usable worker: 9B on small machines.
    if not any(m.role == "worker" for m in out):
        out.append(CatalogModel("qwen3.5:9b", 6.6, "worker", "Worker (9B)",
                                "Fits this machine; pull qwen3-coder:30b later if you add RAM.",
                                profiles=(profile,)))
    return out


def optional_models(hw: Hardware) -> list[CatalogModel]:
    total_gb = (hw.total_vram_mb + hw.ram_mb) / 1024
    return [m for m in CATALOG if m.optional and hw.profile in m.profiles
            and (not m.min_total_gb or total_gb >= m.min_total_gb * 0.8)]


# ----------------------------------------------------------------------------- ollama binary + server
def find_ollama_binary(home: Path | None = None) -> str | None:
    env = os.environ.get("ATLAS_OLLAMA_BIN")
    if env and Path(env).is_file() and os.access(env, os.X_OK):
        return env
    candidates = []
    if home:
        candidates.append(Path(home) / "bin" / "ollama")
    if os.environ.get("ATLAS_HOME"):
        candidates.append(Path(os.environ["ATLAS_HOME"]) / "bin" / "ollama")
    from .paths import default_data_dir
    candidates.append(default_data_dir() / "bin" / "ollama")
    which = shutil.which("ollama")
    if which:
        candidates.append(Path(which))
    for p in candidates:
        if p.is_file() and os.access(p, os.X_OK):
            return str(p)
    return None


def install_ollama_binary(dest: Path, url: str = OLLAMA_LINUX_URL,
                          on_progress: Callable[[int, int], None] | None = None) -> Path:
    """Download the official Linux tarball and extract the `ollama` binary to dest/ollama."""
    dest.mkdir(parents=True, exist_ok=True)
    tgz = dest / "ollama-linux-amd64.tgz"
    _download(url, tgz, on_progress)
    import tarfile
    with tarfile.open(tgz) as tf:
        # archive layout is ./bin/ollama (or just ollama)
        member = next((m for m in tf.getmembers() if Path(m.name).name == "ollama" and m.isfile()), None)
        if member is None:
            raise RuntimeError("The Ollama archive did not contain an 'ollama' binary")
        member.name = "ollama"
        tf.extract(member, dest, filter="data")
    bin_path = dest / "ollama"
    bin_path.chmod(bin_path.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
    tgz.unlink(missing_ok=True)
    return bin_path


def _download(url: str, dest: Path, on_progress: Callable[[int, int], None] | None = None) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    partial = dest.with_suffix(dest.suffix + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": "Atlas/0.5"})
    with urllib.request.urlopen(req, timeout=60) as r, partial.open("wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        done = 0
        while True:
            chunk = r.read(1024 * 256)
            if not chunk:
                break
            f.write(chunk)
            done += len(chunk)
            if on_progress:
                on_progress(done, total)
    partial.replace(dest)


def host_reachable(host: str, timeout: float = 1.5) -> bool:
    try:
        r = httpx.get(host.rstrip("/") + "/api/tags", timeout=timeout)
        return r.status_code == 200
    except httpx.HTTPError:
        return False


def list_pulled(host: str) -> set[str]:
    try:
        r = httpx.get(host.rstrip("/") + "/api/tags", timeout=5)
        r.raise_for_status()
    except httpx.HTTPError:
        return set()
    names = set()
    for m in r.json().get("models", []):
        name = m.get("name") or ""
        names.add(name)
        if name.endswith(":latest"):
            names.add(name[: -len(":latest")])
    return names


def have_model(pulled: set[str], tag: str) -> bool:
    return tag in pulled or f"{tag}:latest" in pulled or tag.removesuffix(":latest") in pulled


@dataclass
class PullProgress:
    tag: str
    status: str = ""
    digest: str = ""
    completed: int = 0
    total: int = 0
    done: bool = False
    error: str = ""

    @property
    def fraction(self) -> float:
        return (self.completed / self.total) if self.total else (1.0 if self.done else 0.0)


def pull_model(host: str, tag: str, on_progress: Callable[[PullProgress], None] | None = None,
               should_stop: Callable[[], bool] | None = None) -> PullProgress:
    """Stream `POST /api/pull` and report layer progress. Raises on failure."""
    prog = PullProgress(tag=tag, status="starting")
    try:
        with httpx.stream("POST", host.rstrip("/") + "/api/pull",
                          json={"name": tag, "stream": True}, timeout=None) as r:
            if r.status_code >= 400:
                body = r.read().decode("utf-8", "replace")[:300]
                raise RuntimeError(f"ollama pull failed ({r.status_code}): {body}")
            for line in r.iter_lines():
                if should_stop and should_stop():
                    raise RuntimeError("pull cancelled")
                if not line.strip():
                    continue
                data = json.loads(line)
                if data.get("error"):
                    raise RuntimeError(str(data["error"]))
                prog.status = data.get("status") or prog.status
                prog.digest = data.get("digest") or prog.digest
                if "total" in data:
                    prog.total = int(data["total"])
                if "completed" in data:
                    prog.completed = int(data["completed"])
                if data.get("status") == "success":
                    prog.done = True
                    prog.fraction  # noqa
                if on_progress:
                    on_progress(prog)
    except httpx.HTTPError as e:
        prog.error = str(e)
        raise RuntimeError(f"ollama pull failed: {e}") from e
    if not prog.done and not prog.error:
        # some versions end without an explicit success after writing the manifest
        prog.done = True
        if on_progress:
            on_progress(prog)
    return prog


def default_models_dir() -> Path | None:
    """Reuse an existing Ollama model store so we don't re-download what is already on disk."""
    env = os.environ.get("OLLAMA_MODELS")
    if env and Path(env).is_dir():
        return Path(env)
    for p in (Path.home() / ".ollama" / "models",
              Path("/usr/share/ollama/.ollama/models"),
              Path("/usr/share/ollama/models")):
        if p.is_dir() and any(p.iterdir()):
            return p
    return None


class OllamaServer:
    """Attach to a running Ollama, or start a bundled/system binary as a child process."""

    def __init__(self, host: str = DEFAULT_HOST, binary: str | None = None,
                 models_dir: Path | None = None):
        self.host = host.rstrip("/")
        self.binary = binary
        self.models_dir = models_dir
        self.proc: subprocess.Popen | None = None
        self.started_by_us = False
        self.log_path: Path | None = None

    def running(self) -> bool:
        return host_reachable(self.host)

    def start(self, timeout: float = 30) -> None:
        if self.running():
            self.started_by_us = False
            return
        binary = self.binary or find_ollama_binary()
        if not binary:
            raise FileNotFoundError(
                "Ollama is not installed and nothing is listening on "
                f"{self.host}. The first-run wizard can download the official binary.")
        from .paths import default_data_dir
        data = default_data_dir()
        (data / "logs").mkdir(parents=True, exist_ok=True)
        self.log_path = data / "logs" / "ollama.log"
        env = os.environ.copy()
        # OLLAMA_HOST is host:port, no scheme
        env["OLLAMA_HOST"] = self.host.replace("http://", "").replace("https://", "")
        models = self.models_dir or default_models_dir() or (data / "ollama" / "models")
        models.mkdir(parents=True, exist_ok=True)
        env["OLLAMA_MODELS"] = str(models)
        log = self.log_path.open("ab")
        self.proc = subprocess.Popen([binary, "serve"], env=env, stdout=log, stderr=subprocess.STDOUT,
                                     stdin=subprocess.DEVNULL, start_new_session=True)
        self.started_by_us = True
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                tail = self.log_path.read_text(errors="replace")[-800:] if self.log_path.exists() else ""
                raise RuntimeError(f"ollama serve exited ({self.proc.returncode}). {tail}")
            if self.running():
                return
            time.sleep(0.2)
        raise RuntimeError(f"ollama serve did not become ready at {self.host} within {timeout:.0f}s")

    def stop(self) -> None:
        if not self.started_by_us or not self.proc:
            return
        self.proc.terminate()
        try:
            self.proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        self.proc = None
        self.started_by_us = False

    def pulled(self) -> set[str]:
        return list_pulled(self.host)
