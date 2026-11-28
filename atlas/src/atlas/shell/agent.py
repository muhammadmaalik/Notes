"""The agent loop: plan -> act (tools) -> observe -> self-check, for as long as the goal needs.

- native Ollama tool calling, JSON-in-text fallback for models without tool support
- step budget (default 200) or --until-done; Ctrl+C stops cleanly and the user can steer or continue
- escalates to the deep model after N consecutive failed steps
- compacts old turns with the fast model when the prompt nears num_ctx; scratchpad notes survive
- every message is persisted to SQLite so `atlas --resume` picks up where it stopped
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from ..config import Config
from ..ollama_client import Cancelled, ClientPool, OllamaError
from ..profile import load_profile, render_profile, user_timezone
from ..prompts import now_line
from .context import SUMMARY_PROMPT, compact, est_tokens, trim_output
from .index import Indexer
from .permissions import AskFn, Permissions
from .prompts import build_shell_prompt, detect_mode
from .store import SessionStore
from .toolparse import parse_tool_calls, tools_as_text
from .tools import ToolContext, build_shell_registry, tool_status
from .workspace import DroppedFile, Workspace, extract_paths

API_KEYS = ("role", "content", "tool_calls", "tool_name", "thinking", "images")
MODES = ("work", "debug", "reverse", "teach")


@dataclass
class Events:
    on_token: Callable[[str], None] | None = None
    on_thinking: Callable[[str], None] | None = None
    on_model: Callable[[str, str], None] | None = None                 # (role, model) at the start of a model call
    on_tool_start: Callable[[int, str, dict], None] | None = None      # (step, name, args)
    on_tool_end: Callable[[int, str, str, float], None] | None = None  # (step, name, result, secs)
    on_output: Callable[[str], None] | None = None                     # live command output
    on_plan: Callable[[list[dict[str, str]]], None] | None = None
    on_event: Callable[[str], None] | None = None                      # status lines
    on_stats: Callable[[dict[str, Any]], None] | None = None           # tok/s, ctx use, steps
    on_assistant_done: Callable[[], None] | None = None                # end of a streamed model message


@dataclass
class RunResult:
    status: str            # done | stuck | need_input | answered | budget | interrupted | error
    final: str = ""
    steps: int = 0
    error: str = ""


@dataclass
class ShellState:
    fails: int = 0
    escalated_left: int = 0
    recent_calls: list[str] = field(default_factory=list)


class ShellAgent:
    def __init__(self, cfg: Config, pool: ClientPool, store: SessionStore, cwd: Path,
                 session_id: int | None = None, events: Events | None = None, ask: AskFn | None = None,
                 auto: bool = False, audit=None, extra_tools=None):
        self.cfg, self.pool, self.store = cfg, pool, store
        self.sh = cfg.shell
        self.ev = events or Events()
        prof = load_profile(cfg.profile_path)      # sensitive keys (immigration, citizenship, ...) are dropped here
        self.call_me = str(prof.get("call_me") or prof.get("name") or "the user")
        self.tz = user_timezone(prof)
        self.profile_text = render_profile(prof)

        cwd = Path(cwd).resolve()
        if session_id is None:
            self.sid = store.create(str(cwd), model_role=self._default_role())
            row = store.get(self.sid)
        else:
            row = store.get(session_id)
            if row is None:
                raise KeyError(f"No shell session #{session_id}")
            self.sid = session_id
            cwd = Path(row["cwd"]) if Path(row["cwd"]).is_dir() else cwd
        self.mode = row["mode"] if row["mode"] in MODES else "work"
        self.role = row["model_role"] or self._default_role()
        self.total_steps = int(row["steps"] or 0)
        self.title = row["title"]

        self.session_dir = cfg.path(self.sh["sessions_dir"]) / str(self.sid)
        self.ws = Workspace(cwd, cfg.path(self.sh["sandbox"]) / str(self.sid),
                            copy_max_bytes=int(self.sh["copy_max_mb"]) * 1024 * 1024,
                            index_max_files=int(self.sh["index_max_files"]))
        self.ws.load_json(row["files"])
        self.ws.reverse_mode = self.mode == "reverse"
        self.perms = Permissions(ask=ask, auto=auto)
        self.ctx = ToolContext(ws=self.ws, perms=self.perms, session_dir=self.session_dir,
                               reports_dir=cfg.reports_dir, shell_cfg=self.sh,
                               on_output=self.ev.on_output, on_event=self.ev.on_event, on_plan=self._plan_changed,
                               plan=list(row["plan"] or []))
        embed = self._embed if "embed" in cfg.models else None
        self.ctx.indexer = Indexer(store, self.sid, self.ws, embed, chunk_chars=int(self.sh["chunk_chars"]),
                                   max_bytes=int(self.sh["embed_max_mb"]) * 1024 * 1024)
        extra_tools = list(extra_tools or [])
        if self.sh.get("web_tools"):      # optional: the chat assistant's web search/fetch (off = fully offline)
            from ..tools.builtin import fetch_url, web_search
            from ..tools.registry import Tool
            extra_tools += [
                Tool("web_search", "Search the web (DuckDuckGo).", {"type": "object", "properties": {
                    "query": {"type": "string"}}, "required": ["query"]}, web_search),
                Tool("fetch_url", "Read a web page's main text.", {"type": "object", "properties": {
                    "url": {"type": "string"}}, "required": ["url"]}, fetch_url)]
        self.registry = build_shell_registry(self.ctx, audit=audit, extra=extra_tools)
        self.messages: list[dict[str, Any]] = store.messages(self.sid)
        self.state = ShellState()
        self.text_mode: set[str] = set() if self.sh.get("tool_mode") != "json" else {"*"}
        self._installed: dict[str, set[str] | None] = {}
        self._warned: set[str] = set()
        self.last_stats: dict[str, Any] = {}
        self._cancel = threading.Event()
        self.tools_status = tool_status()

    # ------------------------------------------------------------------ setup helpers
    def _default_role(self) -> str:
        r = str(self.sh.get("worker_role") or "worker")
        return r if r in self.cfg.models else "reasoning"

    def _embed(self, texts: list[str]) -> list[list[float]]:
        return self.pool.for_role("embed").embed(self.cfg.model_for("embed"), texts)

    def _plan_changed(self, plan: list[dict[str, str]]) -> None:
        self.store.update(self.sid, plan=plan)
        if self.ev.on_plan:
            self.ev.on_plan(plan)

    def _emit(self, text: str) -> None:
        if self.ev.on_event:
            self.ev.on_event(text)

    def cancel(self) -> None:
        """Ask the running loop to stop (Stop button / Ctrl+C). Thread-safe."""
        self._cancel.set()

    def cancelled(self) -> bool:
        return self._cancel.is_set()

    def save(self) -> None:
        self.store.update(self.sid, files=self.ws.to_json(), plan=self.ctx.plan, mode=self.mode,
                          model_role=self.role, steps=self.total_steps, title=self.title)

    @property
    def plan(self) -> list[dict[str, str]]:
        return self.ctx.plan

    # ------------------------------------------------------------------ files
    def add_paths(self, paths: list[Path]) -> list[DroppedFile]:
        added = []
        for p in paths:
            try:
                added.append(self.ws.add(p))
            except OSError as e:
                self._emit(f"could not add {p}: {e}")
        self.save()
        return added

    def ingest(self, text: str, force: bool = False) -> tuple[list[DroppedFile], list[str]]:
        """Pull dropped paths / globs / @mentions out of what the user typed and add them.
        force=True (for /add): every token is a path."""
        paths, missing = extract_paths(text, self.ws.cwd, force=force)
        return self.add_paths(paths), missing

    # ------------------------------------------------------------------ modes / models
    def set_mode(self, mode: str) -> None:
        if mode not in MODES:
            raise ValueError(f"mode must be one of {', '.join(MODES)}")
        self.mode = mode
        self.ws.reverse_mode = mode == "reverse"
        self.save()

    def set_role(self, role: str) -> str:
        """Switch the main model by role name (worker, reasoning, deep, heavy, ...) and return its tag."""
        if role in self.cfg.disabled:
            raise KeyError(f"'{role}' is disabled on this machine: {self.cfg.disabled[role]}")
        if role not in self.cfg.models:
            raise KeyError(f"no '{role}' model in configs/{self.cfg.profile}.yaml "
                           f"(have: {', '.join(r for r in self.cfg.models if r != 'embed')})")
        self.role = role
        if role == "heavy" and self.sh.get("heavy_unload_others", True):
            self._unload_except("heavy")
        self.save()
        return self.model_for(role)

    def _unload_except(self, keep: str) -> None:
        for r in self.cfg.models:
            if r not in (keep, "embed"):
                try:
                    self.pool.for_role(r).unload(self.model_for(r))
                except Exception:
                    pass

    def model_for(self, role: str) -> str:
        """Configured tag, or its fallback if the tag isn't pulled on that Ollama instance."""
        name = self.cfg.model_for(role)
        fb = self.cfg.fallbacks.get(role)
        if not fb:
            return name
        host = self.cfg.host_for(role)
        if host not in self._installed:
            try:
                self._installed[host] = set(self.pool.get(host).list_models())
            except Exception:
                self._installed[host] = None
        have = self._installed[host]
        if have is None or name in have or f"{name}:latest" in have:
            return name
        if role not in self._warned:
            self._warned.add(role)
            self._emit(f"{role} model {name} isn't pulled; using {fb} (run: ollama pull {name})")
        return fb

    def current_role(self) -> str:
        if self.state.escalated_left > 0 and "deep" in self.cfg.models:
            return "deep"
        return self.role

    def options_for(self, role: str) -> dict[str, Any]:
        opts = self.cfg.options_for(role)
        if role in self.cfg.fallbacks and self.model_for(role) != self.cfg.model_for(role):
            # running on the fallback model: use the options of the role that normally runs it
            # (num_gpu tuned for a 30B model would push a 9B model onto the CPU for no reason)
            fb = self.model_for(role)
            twin = next((r for r, m in self.cfg.models.items() if m == fb and r != role), None)
            base = self.cfg.options_for(twin) if twin else {}
            base["num_ctx"] = max(int(base.get("num_ctx", 8192)), 8192)
            opts = base
        opts.setdefault("num_ctx", 8192)
        return opts

    # ------------------------------------------------------------------ prompt assembly
    def system_prompt(self, role: str) -> str:
        notes = ""
        if self.ctx.notes_path.exists():
            notes = self.ctx.notes_path.read_text()[-1800:]
        extra = self.cfg.system_prompt
        model = self.model_for(role)
        if model in self.text_mode or "*" in self.text_mode:
            extra = (extra + "\n\n" if extra else "") + tools_as_text(self.registry.schemas())
        return build_shell_prompt(call_me=self.call_me, cwd=str(self.ws.cwd), mode=self._run_mode,
                                  profile_text=self.profile_text, now_line=now_line(self.tz),
                                  files_overview=self.ws.overview(), plan=self.plan, notes_tail=notes,
                                  tool_status=self.tools_status, extra=extra)

    def api_messages(self, role: str) -> list[dict[str, Any]]:
        model = self.model_for(role)
        text_mode = model in self.text_mode or "*" in self.text_mode
        out: list[dict[str, Any]] = [{"role": "system", "content": self.system_prompt(role)}]
        for m in self.messages:
            if text_mode and m.get("role") == "tool":
                out.append({"role": "user", "content": f"[tool result: {m.get('tool_name', '')}]\n{m.get('content', '')}"})
                continue
            if text_mode and m.get("tool_calls"):
                blocks = "\n".join("```tool\n" + json.dumps({"name": c["function"]["name"],
                                                             "arguments": c["function"].get("arguments", {})}) + "\n```"
                                   for c in m["tool_calls"])
                content = m.get("content") or ""
                out.append({"role": "assistant", "content": content if "```tool" in content else f"{content}\n{blocks}".strip()})
                continue
            clean = {k: v for k, v in m.items() if k in API_KEYS}
            if role != self._thinking_role:   # thinking from one model confuses another; drop it after the turn
                clean.pop("thinking", None)
            out.append(clean)
        return out

    _thinking_role = ""
    _run_mode = "work"

    # ------------------------------------------------------------------ persistence of messages
    def _append(self, msg: dict[str, Any]) -> None:
        self.messages.append(msg)
        self.store.add_message(self.sid, msg)

    def _close_dangling_calls(self) -> None:
        """After an interrupt: every assistant tool call must have a result, or the next request is invalid."""
        if not self.messages:
            return
        for i in range(len(self.messages) - 1, -1, -1):
            m = self.messages[i]
            if m.get("role") == "assistant" and m.get("tool_calls"):
                have = sum(1 for x in self.messages[i + 1:] if x.get("role") == "tool")
                for c in m["tool_calls"][have:]:
                    self._append({"role": "tool", "tool_name": c.get("function", {}).get("name", ""),
                                  "content": "INTERRUPTED by the user before this ran."})
                return
            if m.get("role") != "tool":
                return

    # ------------------------------------------------------------------ compaction
    def context_tokens(self, role: str) -> int:
        tools_tokens = 0 if (self.model_for(role) in self.text_mode) else est_tokens(json.dumps(self.registry.schemas()))
        return est_tokens(self.system_prompt(role)) + est_tokens(self.messages) + tools_tokens

    def maybe_compact(self, role: str, force: bool = False) -> bool:
        num_ctx = int(self.options_for(role)["num_ctx"])
        limit = int(num_ctx * float(self.sh["compact_at"]))
        used = self.context_tokens(role)
        last_prompt = int(self.last_stats.get("prompt_eval_count") or 0)
        if not force and used < limit and last_prompt < limit:
            return False
        result = compact(self.messages, int(self.sh["keep_recent"]), self._summarise)
        if result is None:
            # nothing old enough to summarise: shrink the biggest tool outputs instead
            for m in self.messages:
                if m.get("role") == "tool" and len(m.get("content", "")) > 1500:
                    m["content"] = trim_output(m["content"], 1500, "trimmed to save context; re-run the tool if needed")
            self.store.replace_messages(self.sid, self.messages)
            return False
        self.messages, summary = result
        self.store.replace_messages(self.sid, self.messages)
        self.ctx.session_dir.mkdir(parents=True, exist_ok=True)
        with (self.ctx.session_dir / "compactions.md").open("a") as f:
            f.write(f"\n\n## {time.strftime('%Y-%m-%d %H:%M')}\n{summary}\n")
        self._emit(f"context {used}/{num_ctx} tokens: compacted older turns into a summary")
        return True

    def _summarise(self, text: str) -> str:
        role = "fast" if "fast" in self.cfg.models else self.role
        opts = self.options_for(role)
        opts["num_ctx"] = max(int(opts.get("num_ctx", 8192)), 8192)
        opts["think"] = False if role == "fast" else opts.get("think", False)
        msg = self.pool.for_role(role).chat(self.model_for(role), [
            {"role": "system", "content": SUMMARY_PROMPT}, {"role": "user", "content": text}], options=opts)
        return msg.get("content", "")

    # ------------------------------------------------------------------ model call
    def _call_model(self, role: str) -> dict[str, Any]:
        model = self.model_for(role)
        client = self.pool.for_role(role)
        if self.ev.on_model:
            self.ev.on_model(role, model)
        attempt = 0
        while True:
            text_mode = model in self.text_mode or "*" in self.text_mode
            tools = None if text_mode else self.registry.schemas()
            try:
                t0 = time.monotonic()
                msg = client.chat_collect(model, self.api_messages(role), tools=tools, options=self.options_for(role),
                                          on_token=self.ev.on_token, on_thinking=self.ev.on_thinking,
                                          should_stop=self.cancelled)
                self._thinking_role = role
                st = dict(getattr(client, "last_stats", {}) or {})
                secs = time.monotonic() - t0
                ev_n, ev_d = st.get("eval_count"), st.get("eval_duration")
                st["tok_s"] = (ev_n / (ev_d / 1e9)) if ev_n and ev_d else None
                st["secs"] = secs
                st["model"], st["role"] = model, role
                st["num_ctx"] = self.options_for(role)["num_ctx"]
                self.last_stats = st
                if self.ev.on_stats:
                    self.ev.on_stats(st)
                if self.ev.on_assistant_done:
                    self.ev.on_assistant_done()
                return msg
            except OllamaError as e:
                if "does not support tools" in str(e) and not text_mode:
                    self.text_mode.add(model)
                    self._emit(f"{model} has no native tool calling; switching to JSON tool calls")
                    continue
                attempt += 1
                if attempt > 2:
                    raise
                self._emit(f"model error ({e}); retrying")
            except httpx.HTTPError as e:
                attempt += 1
                if attempt > 2:
                    raise OllamaError(f"{e.__class__.__name__}: {e}") from e
                self._emit(f"connection problem ({e.__class__.__name__}); retrying")
            time.sleep(2 * attempt)

    # ------------------------------------------------------------------ the loop
    def submit(self, text: str) -> tuple[list[DroppedFile], list[str]]:
        """Record a user message (adds any dropped files). Does not run the loop."""
        added, missing = self.ingest(text) if text.strip() else ([], [])
        if text.strip():
            note = ""
            if added:
                note = "\n\n[Files added: " + "; ".join(f"{f.path} ({f.kind})" + (f" -> copy {f.copy}" if f.copy else "")
                                                      for f in added) + "]"
            if missing:
                note += "\n[Not found: " + ", ".join(missing) + "]"
            self._append({"role": "user", "content": text.strip() + note})
            if not self.title:
                self.title = text.strip().splitlines()[0][:80]
            self.save()
        return added, missing

    def run(self, text: str = "", *, until_done: bool = False, max_steps: int | None = None) -> RunResult:
        """Add `text` (if any) as the next user message and work until done / stuck / budget / Ctrl+C."""
        if text.strip():
            self.submit(text)
        self._cancel.clear()
        if not self.messages:
            return RunResult("answered", "Nothing to do yet: drop some files and tell me the goal.")
        last_user = next((m.get("content", "") for m in reversed(self.messages) if m.get("role") == "user"), "")
        self._run_mode = self.mode if self.mode != "work" else (detect_mode(last_user) or "work")
        if self._run_mode == "reverse" and not self.ws.reverse_mode:
            self.ws.reverse_mode = True
        budget = int(max_steps or self.sh["max_steps"])
        steps, nudges = 0, 0
        self.ctx.finished = None
        self.state = ShellState()
        try:
            while True:
                if self.cancelled():
                    self._close_dangling_calls()
                    self.save()
                    return RunResult("interrupted", "", steps)
                if not until_done and steps >= budget:
                    self.save()
                    return RunResult("budget", f"Step budget reached ({budget} steps).", steps)
                role = self.current_role()
                self.maybe_compact(role)
                msg = self._call_model(role)
                content = (msg.get("content") or "").strip()
                calls = msg.get("tool_calls") or []
                if not calls and content:
                    parsed, rest = parse_tool_calls(content, set(self.registry.names()))
                    if parsed:
                        calls, content = parsed, rest if (self.model_for(role) not in self.text_mode) else content
                if self.state.escalated_left > 0:
                    self.state.escalated_left -= 1
                    if self.state.escalated_left == 0:
                        self._emit(f"handing back to {self.role}")

                if not calls:
                    self._append({"role": "assistant", "content": content})
                    if self.ctx.finished:
                        return self._finish(content, steps)
                    open_steps = [s for s in self.plan if s["status"] not in ("done",)]
                    cap = 50 if until_done else int(self.sh["max_nudges"])
                    if open_steps and nudges < cap:
                        nudges += 1
                        self._append({"role": "user", "content":
                                      "[auto-check] Your plan still has open steps: "
                                      + "; ".join(s["step"] for s in open_steps[:5])
                                      + ". Keep working on them with tools. If they are actually done, call update_plan "
                                      "to mark them done; if you are stuck or need me, call finish with the right status."})
                        continue
                    self.save()
                    return RunResult("answered", content, steps)

                nudges = 0
                assistant = {"role": "assistant", "content": content if self.model_for(role) not in self.text_mode
                             else (msg.get("content") or ""), "tool_calls": calls}
                if msg.get("thinking"):
                    assistant["thinking"] = msg["thinking"]
                self._append(assistant)
                for call in calls:
                    fn = call.get("function", {})
                    name = fn.get("name", "")
                    args = fn.get("arguments") or {}
                    if isinstance(args, str):
                        try:
                            args = json.loads(args)
                        except json.JSONDecodeError:
                            args = {}
                    steps += 1
                    self.total_steps += 1
                    if self.ev.on_tool_start:
                        self.ev.on_tool_start(steps, name, args)
                    t0 = time.monotonic()
                    result = self.registry.call(name, args)
                    result = self._observe(name, args, result)
                    if self.ev.on_tool_end:
                        self.ev.on_tool_end(steps, name, result, time.monotonic() - t0)
                    self._append({"role": "tool", "tool_name": name,
                                  "content": trim_output(result, int(self.sh["tool_output_chars"]),
                                                         "page with offset/limit or narrow the query")})
                self.store.update(self.sid, steps=self.total_steps)
                if self.ctx.finished:
                    final = self.ctx.finished.get("summary", "")
                    # one short closing turn so the user gets a proper answer, not just the summary line
                    return self._closing_turn(steps, final)
        except (KeyboardInterrupt, Cancelled):
            self._close_dangling_calls()
            self.save()
            return RunResult("interrupted", "", steps)

    def _observe(self, name: str, args: dict, result: str) -> str:
        """Self-check bookkeeping: failures, repeated calls, escalation to the deep model."""
        sig = name + json.dumps(args, sort_keys=True, default=str)
        self.state.recent_calls = (self.state.recent_calls + [sig])[-8:]
        failed = result.startswith(("ERROR", "BLOCKED")) or (
            name in ("run_shell", "run_python", "run_tests") and result.startswith("[") and not result.startswith("[exit 0"))
        if self.state.recent_calls.count(sig) >= 3 and name not in ("update_plan", "notes"):
            result += ("\n\n[auto-check] You have made this exact call 3 times; the result will not change. "
                       "Step back, re-read your notes and try a different approach.")
            failed = True
        if failed:
            self.state.fails += 1
        elif name not in ("update_plan", "notes"):
            self.state.fails = 0
        esc = int(self.sh["escalate_after"])
        if (self.state.fails >= esc and self.state.escalated_left == 0 and "deep" in self.cfg.models
                and self.current_role() != "deep" and self.role not in ("deep", "heavy")):
            self.state.escalated_left = int(self.sh["escalate_steps"])
            self.state.fails = 0
            if self.cfg.deep_unload_fast and self.cfg.host_for("fast") != self.cfg.host_for("deep"):
                self.pool.for_role("fast").unload(self.model_for("fast"))
            self._emit(f"{esc} failed attempts in a row: handing the next {self.state.escalated_left} model turns "
                       f"to deep ({self.model_for('deep')})")
        return result

    def _closing_turn(self, steps: int, summary: str) -> RunResult:
        status = (self.ctx.finished or {}).get("status", "done")
        try:
            msg = self._call_model(self.current_role())
            content = (msg.get("content") or "").strip()
            parsed, rest = parse_tool_calls(content, set(self.registry.names()))
            if msg.get("tool_calls") or parsed:
                content = rest
        except OllamaError:
            content = ""
        final = content or summary
        self._append({"role": "assistant", "content": final})
        self.save()
        return RunResult(status if status in ("done", "stuck", "need_input") else "done", final, steps)

    def _finish(self, content: str, steps: int) -> RunResult:
        status = (self.ctx.finished or {}).get("status", "done")
        self.save()
        return RunResult(status, content or (self.ctx.finished or {}).get("summary", ""), steps)
