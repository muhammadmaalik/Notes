"""Permission policy for the agent shell.

Tiers (same as the rest of Atlas):
  READ     reads, searches, analysis of files            -> run automatically
  CHANGE   write/edit files, run shell/python/tests      -> show diff/command, ask y/N
           (per-session "allow all edits in this folder" / "allow all commands" / --auto skip the question)
  BLOCKED  delete, sudo, network sends, payments, killing processes, pushing code -> never run
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

# commands that are never run, whatever the user's auto settings are
BLOCKED_COMMANDS = {
    "rm": "deleting files", "rmdir": "deleting folders", "shred": "destroying files", "unlink": "deleting files",
    "sudo": "root access", "su": "root access", "doas": "root access", "pkexec": "root access",
    "dd": "raw disk writes", "mkfs": "formatting disks", "fdisk": "partitioning", "parted": "partitioning",
    "wipefs": "wiping disks", "shutdown": "power control", "reboot": "power control", "poweroff": "power control",
    "halt": "power control", "kill": "killing processes", "pkill": "killing processes", "killall": "killing processes",
    "ssh": "remote access", "scp": "sending files over the network", "sftp": "sending files", "ftp": "network sends",
    "nc": "raw network", "ncat": "raw network", "netcat": "raw network", "socat": "raw network",
    "telnet": "remote access", "mail": "sending mail", "mailx": "sending mail", "sendmail": "sending mail",
    "mutt": "sending mail", "chown": "changing ownership", "crontab": "scheduling jobs", "systemctl": "system services",
    "passwd": "changing passwords", "useradd": "user accounts", "userdel": "user accounts", "visudo": "root config",
}
BLOCKED_PATTERNS = [
    (re.compile(r"\bgit\s+(push|clean|reset\s+--hard)\b"), "pushing code / discarding work"),
    (re.compile(r"\b(curl|wget|http|httpie)\b.*(\s-X\s*(POST|PUT|PATCH|DELETE)|\s--data|\s-d\s|\s-F\s|\s--form|\s-T\s|\s--upload|--post)", re.I),
     "network sends (uploads/POSTs)"),
    (re.compile(r"\brsync\b.*\S+:\S*"), "copying to a remote host"),
    (re.compile(r"\bfind\b.*\s-(delete|exec\s+rm)\b"), "deleting files"),
    (re.compile(r"\bchmod\s+(-R\s+)?[0-7]*\s+/(\s|$)"), "changing permissions on /"),
    (re.compile(r">\s*/dev/(sd|nvme|mmcblk)"), "raw disk writes"),
    (re.compile(r":\(\)\s*\{"), "fork bomb"),
    (re.compile(r"\b(stripe|paypal|venmo|purchase|checkout)\b", re.I), "payments"),
]
PY_BLOCKED = [
    (re.compile(r"\b(os\.(remove|unlink|rmdir|removedirs)|shutil\.rmtree|\.unlink\(|\.rmdir\()"), "deleting files"),
    (re.compile(r"\b(smtplib|ftplib|paramiko|telnetlib)\b"), "network sends"),
    (re.compile(r"\brequests\.(post|put|patch|delete)\b|\bhttpx\.(post|put|patch|delete)\b"), "network sends"),
    (re.compile(r"\bos\.(kill|killpg)\b|\bsubprocess\b.*\b(sudo|rm)\b"), "killing processes / sudo / rm"),
]


def _segments(command: str) -> list[list[str]]:
    """Split a shell line into simple commands (on | ; && || and newlines), tokenised."""
    parts = re.split(r"\|\||&&|[|;\n]|\$\(|`", command)
    out = []
    for p in parts:
        try:
            toks = shlex.split(p, posix=True)
        except ValueError:
            toks = p.split()
        # skip env assignments like FOO=1 cmd
        while toks and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", toks[0]):
            toks = toks[1:]
        if toks:
            out.append(toks)
    return out


def blocked_command(command: str) -> str | None:
    """Reason the command is blocked, or None."""
    for toks in _segments(command):
        exe = Path(toks[0]).name
        if exe in ("env", "nohup", "time", "nice", "xargs", "exec", "command", "builtin", "timeout", "stdbuf") and len(toks) > 1:
            rest = [t for t in toks[1:] if not t.startswith("-") and not re.match(r"^\d+[smh]?$", t)]
            exe = Path(rest[0]).name if rest else exe
        if exe.startswith("mkfs"):
            exe = "mkfs"
        if exe in BLOCKED_COMMANDS:
            return f"`{exe}` is blocked ({BLOCKED_COMMANDS[exe]})"
        if exe in ("bash", "sh", "zsh") and "-c" in toks:
            inner = toks[toks.index("-c") + 1] if toks.index("-c") + 1 < len(toks) else ""
            why = blocked_command(inner)
            if why:
                return why
    for rx, why in BLOCKED_PATTERNS:
        if rx.search(command):
            return f"blocked ({why})"
    return None


def blocked_python(code: str) -> str | None:
    for rx, why in PY_BLOCKED:
        if rx.search(code):
            return f"blocked ({why})"
    return None


AskFn = Callable[[str, str, str], str]   # (kind, title, preview) -> "y" | "n" | "a" | "n:<feedback>"


@dataclass
class Permissions:
    ask: AskFn | None = None
    auto: bool = False                       # --auto: trusted run, no questions (blocked stays blocked)
    allow_edit_dirs: set[str] = field(default_factory=set)
    allow_commands: bool = False
    log: list[tuple[str, str, bool]] = field(default_factory=list)

    def check(self, kind: str, title: str, preview: str, path: Path | None = None,
              scope: Path | None = None) -> tuple[bool, str]:
        """kind: 'edit' | 'command'. Returns (allowed, feedback-for-the-model)."""
        if self.auto:
            self.log.append((kind, title, True))
            return True, ""
        if kind == "edit" and path is not None:
            rp = path.resolve()
            for d in self.allow_edit_dirs:
                dp = Path(d)
                if rp == dp or dp in rp.parents:
                    self.log.append((kind, title, True))
                    return True, ""
        if kind == "command" and self.allow_commands:
            self.log.append((kind, title, True))
            return True, ""
        if self.ask is None:
            self.log.append((kind, title, False))
            return False, ""
        answer = (self.ask(kind, title, preview) or "n").strip()
        low = answer.lower()
        if low in ("y", "yes"):
            ok, fb = True, ""
        elif low in ("a", "all", "always"):
            ok, fb = True, ""
            if kind == "edit" and path is not None:
                self.allow_edit_dirs.add(str((scope or path.parent).resolve()))
            elif kind == "command":
                self.allow_commands = True
        else:
            ok = False
            fb = answer[2:].strip() if low.startswith("n:") else ("" if low in ("n", "no", "") else answer)
        self.log.append((kind, title, ok))
        return ok, fb
