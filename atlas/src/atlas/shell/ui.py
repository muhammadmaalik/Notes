"""The `atlas` shell: a plain scrolling REPL (prompt_toolkit input + rich output). Works fine over SSH.

Streaming tokens, one compact line per tool call (expand with /show N), live plan checklist,
tok/s + step counter + context use in the bottom toolbar, y/n/a permission prompts with diffs.
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path
from typing import Any

from rich.console import Console
from rich.markup import escape
from rich.syntax import Syntax
from rich.table import Table

from .. import __version__
from ..config import Config
from ..ollama_client import ClientPool, OllamaError
from .agent import Events, RunResult, ShellAgent
from .store import SessionStore
from .tools import DNF_PACKAGES, tool_status
from .workspace import human, leftover_words

SLASH = {
    "/add": "add files/folders/globs:  /add ~/fw.bin src/**/*.c",
    "/drop": "remove a dropped item:  /drop 2  or  /drop main.c",
    "/files": "list dropped files (and their sandbox copies)",
    "/plan": "show the current plan",
    "/model": "show or switch model:  /model  |  /model worker|reasoning|deep|heavy|heavy_coder|fast  |  /model <ollama tag>",
    "/deep": "use the deep model (qwen3.8:27b) as the main worker; /model worker to go back",
    "/heavy": "use the heavy model (gpt-oss:120b, slow, home PC only)",
    "/teach": "teach mode (explanations, lesson saved to data/reports/):  /teach [topic]",
    "/debug": "debug mode (reproduce -> root cause -> fix -> verify):  /debug [goal]",
    "/reverse": "reverse-engineering mode (works on sandbox copies):  /reverse [goal]",
    "/work": "back to the general mode",
    "/auto": "toggle auto-approve for this session (blocked actions stay blocked)",
    "/until": "toggle --until-done (ignore the step budget, keep going until finish)",
    "/steps": "set the step budget:  /steps 400",
    "/compact": "summarise old turns now to free context",
    "/show": "expand a tool result:  /show (last)  |  /show 12",
    "/notes": "show the agent's scratchpad",
    "/thinking": "toggle showing the model's reasoning",
    "/tools": "which reverse-engineering tools are installed",
    "/resume": "resume a session:  /resume (latest here)  |  /resume 7",
    "/sessions": "list recent sessions",
    "/new": "start a fresh session in this folder",
    "/help": "this help",
    "/exit": "quit (Ctrl+D also works)",
}
ICON = {"done": "[green]✔[/]", "in_progress": "[yellow]▶[/]", "blocked": "[red]✖[/]", "pending": "[dim]☐[/]"}


def _short_args(name: str, args: dict[str, Any]) -> str:
    if name == "run_shell":
        return "$ " + str(args.get("command", ""))[:140]
    if name == "run_python":
        first = str(args.get("code", "")).strip().splitlines()
        return "python: " + (first[0][:100] if first else "")
    if name in ("read_file", "strings", "symbols", "disassemble"):
        bits = [str(args.get("path", ""))]
        if args.get("symbol"):
            bits.append(f"@{args['symbol']}")
        if args.get("offset") or args.get("limit"):
            off = int(args.get("offset") or 1)
            bits.append(f"{off}-{off + int(args.get('limit') or 200) - 1}")
        if args.get("match"):
            bits.append(f"/{args['match']}/")
        return " ".join(bits)
    if name == "grep":
        return f"/{args.get('pattern', '')}/ {args.get('path', '.')}" + (f" {args['glob']}" if args.get("glob") else "")
    if name in ("edit_file", "write_file"):
        return str(args.get("path", ""))
    if name == "update_plan":
        return f"{len(args.get('steps') or [])} steps"
    if name == "notes":
        return (str(args.get("action", "append")) + ": " + str(args.get("text", ""))[:80]).strip()
    if name == "finish":
        return str(args.get("status", "done"))
    if name == "r2":
        return f"{args.get('path', '')} '{args.get('commands', '')}'"
    s = ", ".join(f"{k}={str(v)[:50]}" for k, v in args.items())
    return s[:140]


def _result_summary(name: str, result: str) -> tuple[bool, str]:
    first = result.strip().splitlines()[0] if result.strip() else "(empty)"
    bad = result.startswith(("ERROR", "BLOCKED", "DENIED"))
    if name in ("run_shell", "run_python", "run_tests") and result.startswith("["):
        bad = bad or not result.startswith("[exit 0")
        return not bad, first.strip("[]").split(",")[0] + (", sandboxed" if "sandboxed" in first else "")
    if bad:
        return False, first[:160]
    if name == "finish":
        return True, "finished"
    n = result.count("\n") + 1
    if name in ("read_file", "grep", "strings", "symbols", "disassemble", "list_dir", "find"):
        return True, f"{n} lines"
    return True, first[:120]


class Renderer:
    """Implements the agent's Events for a terminal."""

    def __init__(self, console: Console, show_thinking: bool = False, max_live_lines: int = 30):
        self.c = console
        self.show_thinking = show_thinking
        self.max_live_lines = max_live_lines
        self.results: list[tuple[int, str, dict, str]] = []
        self.stats: dict[str, Any] = {}
        self.model = ""
        self._streaming = False
        self._thinking = 0
        self._live_lines = 0
        self._in_tool_block = False
        self._pending = ""
        self.step_budget = 200

    # -- streaming text
    def _out(self, s: str, style: str | None = None) -> None:
        self.c.print(s, end="", markup=False, highlight=False, style=style, soft_wrap=True)
        self.c.file.flush()

    def _end_stream(self) -> None:
        if self._thinking:
            self._out(f" ({self._thinking} chars)\n" if not self.show_thinking else "\n", "dim")
            self._thinking = 0
        if self._streaming:
            if self._pending and not self._in_tool_block:
                self._out(self._pending)
            self._pending = ""
            self._out("\n")
            self._streaming = False
        self._in_tool_block = False

    def on_thinking(self, chunk: str) -> None:
        if not self._thinking:
            self._out("  · thinking" + (":\n" if self.show_thinking else ""), "dim")
        self._thinking += len(chunk)
        if self.show_thinking:
            self._out(chunk, "dim")
        elif self._thinking // 300 != (self._thinking - len(chunk)) // 300:
            self._out(".", "dim")

    def on_token(self, chunk: str) -> None:
        if self._thinking:
            self._out(f" ({self._thinking} chars)\n" if not self.show_thinking else "\n", "dim")
            self._thinking = 0
        # hide ```tool {...}``` blocks from JSON-fallback models; they show up as tool lines instead
        text = self._pending + chunk
        self._pending = ""
        out = []
        while text:
            if self._in_tool_block:
                j = text.find("```", 0)
                if j < 0:
                    text = ""
                    break
                text = text[j + 3:]
                self._in_tool_block = False
                continue
            i = text.find("```tool")
            if i < 0:
                k = text.rfind("`")
                if k >= 0 and len(text) - k < 7:     # maybe the start of ```tool split across chunks
                    out.append(text[:k])
                    self._pending = text[k:]
                else:
                    out.append(text)
                text = ""
            else:
                out.append(text[:i])
                text = text[i + 7:]
                self._in_tool_block = True
        s = "".join(out)
        if s:
            if not self._streaming:
                s = s.lstrip("\n")
                if not s:
                    return
                self._streaming = True
            self._out(s)

    def on_assistant_done(self) -> None:
        self._end_stream()

    def on_model(self, role: str, model: str) -> None:
        if model != self.model:
            self._end_stream()
            self.c.print(f"[dim]● {role} · {model}[/]")
            self.model = model

    # -- tools
    def on_tool_start(self, step: int, name: str, args: dict) -> None:
        self._end_stream()
        self._live_lines = 0
        self.c.print(f"[cyan]⏺[/] [dim]{step:>3}/{self.step_budget}[/] [bold]{name}[/] {escape(_short_args(name, args))}")

    def on_output(self, line: str) -> None:
        self._live_lines += 1
        if self._live_lines <= self.max_live_lines:
            self.c.print(f"[dim]  │ {escape(line[:220])}[/]")
        elif self._live_lines == self.max_live_lines + 1:
            self.c.print("[dim]  │ … (more output hidden; /show to expand)[/]")

    def on_tool_end(self, step: int, name: str, result: str, secs: float) -> None:
        self.results.append((step, name, {}, result))
        ok, summary = _result_summary(name, result)
        mark = "[green]✓[/]" if ok else ("[yellow]⊘[/]" if result.startswith(("DENIED", "BLOCKED")) else "[red]✗[/]")
        self.c.print(f"    {mark} [dim]{escape(summary)} · {secs:.1f}s[/]")

    def on_plan(self, plan: list[dict[str, str]]) -> None:
        self._end_stream()
        self.print_plan(plan)

    def print_plan(self, plan: list[dict[str, str]]) -> None:
        if not plan:
            self.c.print("[dim]  (no plan yet)[/]")
            return
        done = sum(1 for s in plan if s["status"] == "done")
        self.c.print(f"  [bold]Plan[/] [dim]{done}/{len(plan)}[/]")
        for s in plan:
            style = "dim strike" if s["status"] == "done" else ""
            txt = escape(s["step"])
            self.c.print(f"   {ICON.get(s['status'], '☐')} " + (f"[{style}]{txt}[/]" if style else txt))

    def on_event(self, text: str) -> None:
        self._end_stream()
        self.c.print(f"[magenta]  · {escape(text)}[/]")

    def on_stats(self, st: dict[str, Any]) -> None:
        self.stats = st

    def events(self) -> Events:
        return Events(on_token=self.on_token, on_thinking=self.on_thinking, on_model=self.on_model,
                      on_tool_start=self.on_tool_start, on_tool_end=self.on_tool_end, on_output=self.on_output,
                      on_plan=self.on_plan, on_event=self.on_event, on_stats=self.on_stats,
                      on_assistant_done=self.on_assistant_done)


class ShellUI:
    def __init__(self, cfg: Config, pool: ClientPool, store: SessionStore, cwd: Path, *,
                 session_id: int | None = None, auto: bool = False, until_done: bool = False,
                 max_steps: int | None = None, console: Console | None = None, input_fn=None, audit=None):
        self.cfg, self.pool, self.store, self.cwd = cfg, pool, store, cwd
        self.c = console or Console(highlight=False)
        self.r = Renderer(self.c)
        self.until_done = until_done
        self.max_steps = int(max_steps or cfg.shell["max_steps"])
        self.r.step_budget = self.max_steps
        self.audit = audit
        self._input_fn = input_fn
        self._session = None
        self.last_status = ""
        self.agent = self._make_agent(session_id, auto)

    # ------------------------------------------------------------------ agent
    def _make_agent(self, session_id: int | None, auto: bool) -> ShellAgent:
        return ShellAgent(self.cfg, self.pool, self.store, self.cwd, session_id=session_id, events=self.r.events(),
                          ask=self.ask, auto=auto, audit=self.audit)

    # ------------------------------------------------------------------ input
    def _prompt_session(self):
        if self._session is None and self._input_fn is None and sys.stdin.isatty():
            try:
                from prompt_toolkit import PromptSession
                from prompt_toolkit.history import FileHistory

                from .completion import ShellCompleter
                hist = self.cfg.path("data/shell_history")
                hist.parent.mkdir(parents=True, exist_ok=True)
                self._session = PromptSession(history=FileHistory(str(hist)), completer=ShellCompleter(self),
                                              complete_while_typing=False, bottom_toolbar=self.toolbar,
                                              enable_suspend=True)
            except Exception:
                self._session = False
        return self._session or None

    def read(self, prompt: str = "❯ ") -> str:
        if self._input_fn:
            return self._input_fn(prompt)
        s = self._prompt_session()
        if s:
            from prompt_toolkit.formatted_text import ANSI
            return s.prompt(ANSI(f"\033[1;32m{prompt}\033[0m"))
        return input(prompt)

    def toolbar(self):
        from prompt_toolkit.formatted_text import HTML
        a = self.agent
        st = self.r.stats
        model = st.get("model") or a.model_for(a.role)
        tok = f"{st['tok_s']:.1f} tok/s" if st.get("tok_s") else "– tok/s"
        ctx = st.get("prompt_eval_count")
        num_ctx = int(a.options_for(a.role).get("num_ctx", 0))
        ctxs = f"ctx {ctx / 1000:.1f}k/{num_ctx // 1000}k" if ctx else f"ctx –/{num_ctx // 1000}k"
        flags = (" · <b>AUTO</b>" if a.perms.auto else "") + (" · until-done" if self.until_done else "")
        return HTML(f" atlas #{a.sid} · {a.mode} · {model} · {tok} · {ctxs} · steps {a.total_steps} · "
                    f"{len(a.ws.files)} files{flags} ")

    def ask(self, kind: str, title: str, preview: str) -> str:
        self.r._end_stream()
        self.c.print(f"[bold yellow]? Atlas wants to {escape(title)}[/]")
        if kind == "edit" and preview.startswith(("---", "@@")):
            lines = preview.splitlines()
            shown = "\n".join(lines[:80]) + (f"\n… {len(lines) - 80} more diff lines" if len(lines) > 80 else "")
            self.c.print(Syntax(shown, "diff", theme="ansi_dark", background_color="default"))
        else:
            self.c.print(f"[dim]{escape(preview[:3000])}[/]")
        scope = "edits in this folder" if kind == "edit" else "commands this session"
        try:
            ans = self.read(f"  allow? [y]es / [n]o / [a]ll {scope} / or type what to do instead: ")
        except (EOFError, KeyboardInterrupt):
            return "n"
        return ans.strip() or "n"

    # ------------------------------------------------------------------ banner / commands
    def banner(self) -> None:
        a = self.agent
        roles = []
        for role in ("worker", "reasoning", "deep", "heavy"):
            if role in self.cfg.models:
                tag = self.cfg.model_for(role)
                used = a.model_for(role)
                roles.append(f"{role}={used}" + (f" [dim](wanted {tag})[/]" if used != tag else ""))
            elif role in self.cfg.disabled:
                roles.append(f"[dim]{role}=off[/]")
        self.c.print(f"[bold cyan]Atlas shell[/] v{__version__} · {self.cfg.profile} · fully local · "
                     f"session #{a.sid} · {escape(str(a.ws.cwd))}")
        self.c.print("[dim]" + " · ".join(roles) + "[/]")
        self.c.print("[dim]Drop files/folders (drag them in, paths, globs, @file), then say what you want: "
                     "debug, reverse engineer, or teach me. /help · Ctrl+C interrupts · Ctrl+D quits[/]")
        if a.messages:
            self.c.print(f"[dim]resumed: {len(a.messages)} messages, {a.total_steps} steps, "
                         f"{len(a.ws.files)} files[/]")
            if a.plan:
                self.r.print_plan(a.plan)

    def print_help(self) -> None:
        t = Table(show_header=False, box=None, padding=(0, 2))
        for k, v in SLASH.items():
            t.add_row(f"[cyan]{k}[/]", v)
        self.c.print(t)
        self.c.print("[dim]Approvals: y = once, a = all edits in that folder / all commands this session, "
                     "anything else = no (your text is passed to Atlas as the reason).[/]")

    def print_files(self) -> None:
        a = self.agent
        if not a.ws.files:
            self.c.print("[dim]No files yet. Drag files into the terminal, or /add <path>.[/]")
            return
        for i, f in enumerate(a.ws.files, 1):
            line = f"{i:>2}. {escape(f.path)}  [dim]{f.kind} · {human(f.size)}" + \
                (f" · {f.files} files" if f.kind == "dir" else "") + "[/]"
            if f.copy:
                line += f"\n    [dim]sandbox copy → {escape(f.copy)}[/]"
            self.c.print(line)

    def handle_slash(self, text: str) -> str | None:
        """Run a slash command. Returns a goal to run (for /teach topic etc.) or None."""
        cmd, _, arg = text.partition(" ")
        cmd, arg = cmd.lower(), arg.strip()
        a = self.agent
        if cmd in ("/help", "/?"):
            self.print_help()
        elif cmd == "/add":
            if not arg:
                self.c.print("[dim]usage: /add <paths, folders or globs>[/]")
                return None
            added, missing = a.ingest(arg, force=True)
            for f in added:
                self.c.print(f"[green]+[/] {escape(f.path)} [dim]({f.kind}, {human(f.size)})[/]")
            for m in missing:
                self.c.print(f"[red]not found:[/] {escape(m)}")
        elif cmd == "/drop":
            gone = a.ws.drop(arg)
            a.save()
            self.c.print("\n".join(f"[yellow]-[/] {escape(g.path)}" for g in gone) or "[red]no match[/]")
        elif cmd == "/files":
            self.print_files()
        elif cmd == "/plan":
            self.r.print_plan(a.plan)
        elif cmd == "/model":
            self._model(arg)
        elif cmd == "/deep":
            self._model("deep")
            return arg or None
        elif cmd == "/heavy":
            self._model("heavy")
            return arg or None
        elif cmd in ("/teach", "/debug", "/reverse", "/work"):
            a.set_mode(cmd[1:])
            self.c.print(f"[dim]mode: {a.mode}[/]")
            return arg or None
        elif cmd == "/auto":
            a.perms.auto = (arg != "off") if arg else not a.perms.auto
            self.c.print(f"[dim]auto-approve: {'ON (blocked actions stay blocked)' if a.perms.auto else 'off'}[/]")
        elif cmd == "/until":
            self.until_done = not self.until_done
            self.c.print(f"[dim]until-done: {'on' if self.until_done else 'off'}[/]")
        elif cmd == "/steps":
            if arg.isdigit():
                self.max_steps = self.r.step_budget = int(arg)
            self.c.print(f"[dim]step budget: {self.max_steps}[/]")
        elif cmd == "/compact":
            ok = a.maybe_compact(a.role, force=True)
            self.c.print("[dim]compacted[/]" if ok else "[dim]nothing old enough to compact[/]")
        elif cmd == "/show":
            self._show(arg)
        elif cmd == "/notes":
            p = a.ctx.notes_path
            self.c.print(escape(p.read_text()) if p.exists() else "[dim](no notes yet)[/]")
        elif cmd == "/thinking":
            self.r.show_thinking = not self.r.show_thinking
            self.c.print(f"[dim]show thinking: {'on' if self.r.show_thinking else 'off'}[/]")
        elif cmd == "/tools":
            for name, ok in tool_status().items():
                hint = "" if ok else f"  [dim]sudo dnf install -y {DNF_PACKAGES.get(name, name)}[/]" if name != "ghidra" \
                    else "  [dim]optional: install Ghidra, set GHIDRA_HOME[/]"
                self.c.print(f"  {'[green]✓' if ok else '[red]✗'} {name}[/]{hint}")
        elif cmd == "/sessions":
            self._sessions()
        elif cmd == "/resume":
            row = self.store.get(int(arg)) if arg.isdigit() else self.store.latest(str(self.cwd))
            if not row:
                self.c.print("[red]no such session[/]")
            else:
                self.agent = self._make_agent(row["id"], a.perms.auto)
                self.banner()
        elif cmd == "/new":
            self.agent = self._make_agent(None, a.perms.auto)
            self.c.print(f"[dim]new session #{self.agent.sid}[/]")
        else:
            self.c.print(f"[red]unknown command {escape(cmd)}[/] (/help)")
        return None

    def _model(self, arg: str) -> None:
        a = self.agent
        if not arg:
            for role in self.cfg.models:
                if role == "embed":
                    continue
                cur = " [green]← main[/]" if role == a.role else ""
                self.c.print(f"  {role:<12} {a.model_for(role)}{cur}")
            for role, why in self.cfg.disabled.items():
                self.c.print(f"  [dim]{role:<12} off: {escape(why)}[/]")
            return
        if arg not in self.cfg.models and arg not in self.cfg.disabled and ":" in arg:
            self.cfg.models["custom"] = arg
            self.cfg.hosts["custom"] = self.cfg.host_for(a.role)
            self.cfg.model_options.setdefault("custom", self.cfg.options_for(a.role))
            arg = "custom"
        try:
            tag = a.set_role(arg)
        except KeyError as e:
            self.c.print(f"[red]{escape(str(e.args[0]))}[/]")
            return
        extra = " [yellow](slow: expect a few tok/s; first load takes minutes)[/]" if arg == "heavy" else ""
        self.c.print(f"[dim]main model: {arg} · {tag}[/]{extra}")

    def _show(self, arg: str) -> None:
        if not self.r.results:
            self.c.print("[dim]no tool results yet[/]")
            return
        if arg.isdigit():
            hits = [r for r in self.r.results if r[0] == int(arg)]
            item = hits[-1] if hits else None
        else:
            item = self.r.results[-1]
        if not item:
            self.c.print("[red]no such step[/]")
            return
        step, name, _args, result = item
        self.c.rule(f"step {step} · {name}", style="dim")
        self.c.print(escape(result), soft_wrap=True)
        self.c.rule(style="dim")

    def _sessions(self) -> None:
        t = Table("id", "updated", "mode", "steps", "msgs", "folder", "title")
        for s in self.store.recent(15):
            t.add_row(str(s["id"]), s["updated_at"], s["mode"], str(s["steps"]), str(s["n"]),
                      escape(s["cwd"][-30:]), escape((s["title"] or "")[:40]))
        self.c.print(t)

    # ------------------------------------------------------------------ running goals
    def run_goal(self, text: str) -> RunResult:
        a = self.agent
        t0 = time.monotonic()
        try:
            res = a.run(text, until_done=self.until_done, max_steps=self.max_steps)
        except OllamaError as e:
            self.r._end_stream()
            self.c.print(f"[red]{escape(str(e))}[/]")
            self.last_status = "error"
            return RunResult("error", error=str(e))
        self.r._end_stream()
        self.last_status = res.status
        a.store.update(a.sid, status=res.status)
        st = self.r.stats
        tok = f" · {st['tok_s']:.1f} tok/s" if st.get("tok_s") else ""
        self.c.print(f"[dim]── {res.status} · {res.steps} steps · {time.monotonic() - t0:.0f}s{tok}[/]")
        if res.status == "interrupted":
            self.c.print("[yellow]⏸ interrupted.[/] Type to steer Atlas, press Enter to let it continue, "
                         "or /plan, /files, /model. ")
        elif res.status == "budget":
            self.c.print(f"[yellow]Step budget reached.[/] Press Enter to give it {self.max_steps} more steps, "
                         "or type new instructions. (/until removes the limit)")
        elif res.status == "stuck":
            self.c.print("[yellow]Atlas says it's stuck.[/] Give it a hint, more files, or try /deep.")
        for p in a.ctx.lessons:
            self.c.print(f"[green]lesson saved:[/] {escape(p)}")
        a.ctx.lessons.clear()
        return res

    def handle_line(self, line: str) -> bool:
        """Process one input line. Returns False to quit."""
        text = line.strip()
        if text.lower() in ("/exit", "/quit", "exit", "quit"):
            return False
        if not text:
            if self.last_status in ("interrupted", "budget"):
                self.run_goal("")
            return True
        if text.startswith("/") and not os.path.exists(text.split()[0]):
            goal = self.handle_slash(text)
            if goal:
                self.run_goal(goal)
            return True
        # pure drag-and-drop (only paths): add them, don't start working yet
        added, missing = self.agent.ingest(text)
        leftover = leftover_words(text, self.agent.ws.cwd)
        if missing:
            ssh = " (over SSH, dropped paths must exist on THIS machine: scp them over first)" \
                if os.environ.get("SSH_CONNECTION") else ""
            self.c.print(f"[yellow]not found:[/] {escape(', '.join(missing))}{ssh}")
            if not added and all(w.strip("'\"") in missing or w in missing for w in leftover.split()):
                return True
        if added and len(leftover.strip(" '\"@,")) < 2 and not missing:
            for f in added:
                self.c.print(f"[green]+[/] {escape(f.path)} [dim]({f.kind}, {human(f.size)}"
                             + (", copy in sandbox" if f.copy else "") + ")[/]")
            self.c.print("[dim]Added. What should I do with them?[/]")
            return True
        for f in added:
            self.c.print(f"[green]+[/] {escape(f.path)} [dim]({f.kind})[/]")
        self.run_goal(text)
        return True

    def loop(self, first_goal: str | None = None) -> None:
        self.banner()
        if first_goal:
            self.handle_line(first_goal)
        ctrl_c = 0.0
        while True:
            try:
                line = self.read()
            except KeyboardInterrupt:
                if time.monotonic() - ctrl_c < 2:
                    break
                ctrl_c = time.monotonic()
                self.c.print("[dim](Ctrl+C again to quit, or Ctrl+D)[/]")
                continue
            except EOFError:
                break
            if not self.handle_line(line):
                break
        self.agent.save()
        self.c.print(f"[dim]session #{self.agent.sid} saved · resume with: atlas --resume[/]")
