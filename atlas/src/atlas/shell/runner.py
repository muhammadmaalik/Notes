"""Run commands for the agent: cwd-scoped, timeout, streaming output, optional bubblewrap jail."""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path

_BWRAP_OK: bool | None = None


def bwrap_available() -> bool:
    global _BWRAP_OK
    if _BWRAP_OK is None:
        exe = shutil.which("bwrap")
        if not exe:
            _BWRAP_OK = False
        else:
            try:
                _BWRAP_OK = subprocess.run([exe, "--ro-bind", "/", "/", "--dev", "/dev", "--unshare-net", "true"],
                                           capture_output=True, timeout=10).returncode == 0
            except (OSError, subprocess.SubprocessError):
                _BWRAP_OK = False
    return _BWRAP_OK


def jail(argv: list[str], cwd: Path, writable: list[Path], mode: str = "auto") -> tuple[list[str], bool]:
    """Wrap argv in bwrap: read-only filesystem except `writable`, no network. Returns (argv, jailed)."""
    if mode == "off" or (mode == "auto" and not bwrap_available()) or (mode == "bwrap" and not bwrap_available()):
        return argv, False
    cmd = ["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp",
           "--unshare-net", "--die-with-parent"]
    seen = set()
    cache = Path.home() / ".cache"
    for w in [*writable, cache]:
        try:
            w = w.resolve()
        except OSError:
            continue
        if w.exists() and str(w) not in seen and str(w) != "/":
            seen.add(str(w))
            cmd += ["--bind", str(w), str(w)]
    cmd += ["--chdir", str(cwd), *argv]
    return cmd, True


def run_streaming(argv: list[str], cwd: Path, timeout: float, on_line: Callable[[str], None] | None = None,
                  max_chars: int = 200_000, env: dict[str, str] | None = None) -> tuple[int | None, str, float]:
    """Run argv, stream merged stdout/stderr line by line. Returns (exit code or None on timeout, output, secs)."""
    t0 = time.monotonic()
    proc = subprocess.Popen(argv, cwd=str(cwd), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            stdin=subprocess.DEVNULL, start_new_session=True, env=env or os.environ.copy())
    chunks: list[str] = []
    size = [0]

    def reader() -> None:
        assert proc.stdout is not None
        for raw in iter(proc.stdout.readline, b""):
            line = raw.decode("utf-8", errors="replace")
            if size[0] < max_chars:
                chunks.append(line)
                size[0] += len(line)
            if on_line:
                try:
                    on_line(line.rstrip("\n"))
                except Exception:
                    pass

    th = threading.Thread(target=reader, daemon=True)
    th.start()
    code: int | None
    try:
        code = proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        _stop(proc)
        code = None
    except KeyboardInterrupt:      # Ctrl+C: stop the child's whole process group, then let the loop handle it
        _stop(proc)
        raise
    th.join(timeout=2)
    out = "".join(chunks)
    if size[0] >= max_chars:
        out += "\n...[output capped]"
    return code, out, time.monotonic() - t0


def _stop(proc: subprocess.Popen) -> None:
    try:
        os.killpg(proc.pid, signal.SIGTERM)
        proc.wait(timeout=3)
    except (ProcessLookupError, subprocess.TimeoutExpired, PermissionError):
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
