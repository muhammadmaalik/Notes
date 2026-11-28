"""Agent shell: loop, tool calling, JSON fallback, nudges, escalation, budget, interrupt/resume, teach."""

import json
from pathlib import Path

import httpx
import pytest

from atlas.shell.agent import ShellAgent
from atlas.shell.store import SessionStore
from atlas.shell.toolparse import parse_tool_calls, tools_as_text
from conftest import FakeOllama


def call(name, **args):
    return {"function": {"name": name, "arguments": args}}


def tc(*calls, content=""):
    return {"role": "assistant", "content": content, "tool_calls": list(calls)}


def make(shcfg, fake, proj, **kw):
    store = kw.pop("store", None) or SessionStore(shcfg.db_path)
    return ShellAgent(shcfg, fake.pool(shcfg), store, proj, **kw)


def test_loop_plans_reads_edits_and_answers(shcfg, proj):
    fake = FakeOllama(replies=[
        tc(call("update_plan", steps=[{"step": "read main.py", "status": "in_progress"},
                                      {"step": "fix add()", "status": "pending"}]), content="Let me look."),
        tc(call("read_file", path="main.py")),
        tc(call("edit_file", path="main.py", old="return a - b", new="return a + b")),
        tc(call("update_plan", steps=[{"step": "read main.py", "status": "done"},
                                      {"step": "fix add()", "status": "done"}])),
        {"content": "Fixed: add() subtracted instead of adding (main.py:2)."},
    ])
    tokens = []
    from atlas.shell.agent import Events
    a = make(shcfg, fake, proj, auto=True, events=Events(on_token=tokens.append))
    res = a.run("fix the bug in main.py")
    assert res.status == "answered" and "main.py:2" in res.final
    assert res.steps == 4
    assert "return a + b" in (proj / "main.py").read_text()
    # the read result went back to the model as a tool message
    tool_msgs = [m for m in fake.requests[2]["messages"] if m["role"] == "tool"]
    assert tool_msgs and "return a - b" in tool_msgs[-1]["content"] and tool_msgs[-1]["tool_name"] == "read_file"
    # tools were offered natively, streaming was used, and the plan is persisted
    assert fake.requests[0]["tools"] and fake.requests[0]["stream"] is True
    assert all(s["status"] == "done" for s in a.store.get(a.sid)["plan"])
    assert "".join(tokens).startswith("Let me look.")
    # main.py was mentioned by name -> it was ingested as a dropped file
    assert any(f.path.endswith("main.py") for f in a.ws.files)
    # laptop worker qwen3-coder:30b isn't "pulled" in the fake -> fallback model is used
    assert fake.requests[0]["model"] == "qwen3.5:9b"
    assert "num_gpu" not in fake.requests[0]["options"]


def test_json_fallback_when_model_has_no_tool_support(shcfg, proj):
    fake = FakeOllama()
    seen = []

    def handler(request: httpx.Request):
        body = json.loads(request.content or b"{}")
        if request.url.path == "/api/chat":
            seen.append(body)
            if body.get("tools"):
                return httpx.Response(400, json={"error": "registry.ollama.ai/library/x does not support tools"})
            n = len(seen)
            if n == 2:
                content = 'Reading it.\n```tool\n{"name": "read_file", "arguments": {"path": "main.py"}}\n```'
            else:
                content = "add() returns a - b; it should be a + b."
            lines = [{"message": {"role": "assistant", "content": content}, "done": False},
                     {"message": {"role": "assistant", "content": ""}, "done": True}]
            return httpx.Response(200, content="\n".join(json.dumps(x) for x in lines).encode())
        return fake.handler(request)

    from atlas.ollama_client import ClientPool, OllamaClient
    client = OllamaClient("http://fake:11434", transport=httpx.MockTransport(handler))
    a = ShellAgent(shcfg, ClientPool.single(shcfg, client), SessionStore(shcfg.db_path), proj)
    res = a.run("what is wrong in main.py?")
    assert res.status == "answered" and "a + b" in res.final
    assert len(seen) == 3 and not seen[1].get("tools")
    assert "```tool" in seen[1]["messages"][0]["content"]           # tool list moved into the system prompt
    last = seen[2]["messages"]
    assert last[-1]["role"] == "user" and "[tool result: read_file]" in last[-1]["content"]
    assert "return a - b" in last[-1]["content"]


def test_parse_tool_calls_formats():
    known = {"read_file", "grep"}
    calls, rest = parse_tool_calls('ok\n<tool_call>{"name": "grep", "arguments": {"pattern": "x"}}</tool_call>', known)
    assert calls[0]["function"] == {"name": "grep", "arguments": {"pattern": "x"}} and rest == "ok"
    calls, _ = parse_tool_calls('```json\n{"tool": "read_file", "args": "{\\"path\\": \\"a\\"}"}\n```', known)
    assert calls[0]["function"]["arguments"] == {"path": "a"}
    calls, _ = parse_tool_calls('I will call {"name": "read_file", "arguments": {"path": "b {x}"}} now', known)
    assert calls[0]["function"]["arguments"]["path"] == "b {x}"
    assert parse_tool_calls('{"name": "rm_rf", "arguments": {}}', known)[0] == []
    assert parse_tool_calls("plain answer with {braces}", known)[0] == []
    assert "read_file(path: string" in tools_as_text([{"type": "function", "function": {
        "name": "read_file", "description": "d", "parameters": {"properties": {"path": {"type": "string"}},
                                                               "required": ["path"]}}}])


def test_leaked_tool_call_in_content_is_executed(shcfg, proj):
    fake = FakeOllama(replies=[
        {"content": '<tool_call>{"name": "read_file", "arguments": {"path": "main.py"}}</tool_call>'},
        {"content": "done"},
    ])
    a = make(shcfg, fake, proj)
    res = a.run("read main.py")
    assert res.steps == 1 and res.final == "done"
    assert any(m["role"] == "tool" for m in fake.requests[1]["messages"])


def test_nudges_when_plan_has_open_steps(shcfg, proj):
    fake = FakeOllama(replies=[
        tc(call("update_plan", steps=["[ ] step one", "[ ] step two"])),
        {"content": "I will now do step one."},          # stops early -> nudged
        tc(call("finish", summary="both steps done", status="done")),
        {"content": "All done: both steps."},
    ])
    a = make(shcfg, fake, proj)
    res = a.run("do the two things")
    assert res.status == "done" and res.final == "All done: both steps."
    nudge = [m for m in fake.requests[2]["messages"] if m["role"] == "user" and "[auto-check]" in m["content"]]
    assert nudge and "step one" in nudge[0]["content"]


def test_escalates_to_deep_after_failures(shcfg, proj):
    shcfg.models["deep"] = "qwen3.8:27b"
    fake = FakeOllama(models=("qwen3.5:4b", "qwen3.5:9b", "qwen3.8:27b"), replies=[
        tc(call("read_file", path="nope1.py")),
        tc(call("read_file", path="nope2.py")),
        tc(call("read_file", path="nope3.py")),
        {"content": "found it"},
    ])
    events = []
    from atlas.shell.agent import Events
    a = make(shcfg, fake, proj, events=Events(on_event=events.append))
    res = a.run("find the config")
    assert res.final == "found it"
    assert [r["model"] for r in fake.requests] == ["qwen3.5:9b"] * 3 + ["qwen3.8:27b"]
    assert any("deep" in e for e in events)


def test_step_budget_and_continue(shcfg, proj):
    fake = FakeOllama(responder=lambda body: tc(call("list_dir", path=".")) if len(fake.requests) < 4
                      else {"content": "listed"})
    a = make(shcfg, fake, proj)
    res = a.run("list stuff", max_steps=2)
    assert res.status == "budget" and res.steps == 2
    res = a.run("", max_steps=10)       # Enter = keep going
    assert res.status == "answered" and res.final == "listed"


def test_interrupt_closes_dangling_calls_and_resume(shcfg, proj, monkeypatch):
    fake = FakeOllama(replies=[
        tc(call("update_plan", steps=[{"step": "look", "status": "in_progress"}]),
           call("list_dir", path="."), call("read_file", path="main.py")),
    ])
    store = SessionStore(shcfg.db_path)
    a = make(shcfg, fake, proj, store=store)
    real = a.registry.call

    def boom(name, args):
        if name == "list_dir":
            raise KeyboardInterrupt
        return real(name, args)
    monkeypatch.setattr(a.registry, "call", boom)
    res = a.run("look at main.py")
    assert res.status == "interrupted"
    tools = [m for m in a.messages if m["role"] == "tool"]
    assert len(tools) == 3 and tools[-1]["content"].startswith("INTERRUPTED")

    # resume in a new process: same messages, plan and files
    fake2 = FakeOllama(replies=[tc(call("update_plan", steps=[{"step": "look", "status": "done"}])),
                                {"content": "resumed and finished"}])
    b = ShellAgent(shcfg, fake2.pool(shcfg), SessionStore(shcfg.db_path), Path("/"), session_id=a.sid)
    assert b.ws.cwd == proj.resolve()
    assert b.plan == [{"step": "look", "status": "in_progress"}]
    assert any(f.path.endswith("main.py") for f in b.ws.files)
    assert len(b.messages) == len(a.messages)
    res = b.run("actually just summarise")
    assert res.final == "resumed and finished"
    sent = fake2.requests[0]["messages"]
    assert sent[1]["content"].startswith("look at main.py") and sent[-1]["content"] == "actually just summarise"


def test_teach_mode_prompt_and_lesson(shcfg, proj):
    fake = FakeOllama(replies=[
        tc(call("save_lesson", title="How add() works", markdown="## Summary\nadd returns a-b (bug).")),
        {"content": "Lesson saved."},
    ])
    a = make(shcfg, fake, proj)
    res = a.run("teach me how main.py works")
    assert "Mode: TEACH" in fake.requests[0]["messages"][0]["content"]
    lessons = list(shcfg.reports_dir.glob("lesson-*how-add-works.md"))
    assert lessons and lessons[0].read_text().startswith("# How add() works")
    assert res.final == "Lesson saved."
    a.set_mode("reverse")
    assert a.store.get(a.sid)["mode"] == "reverse" and a.ws.reverse_mode


def test_system_prompt_respects_profile_and_hides_sensitive(shcfg, proj, tmp_path):
    prof = tmp_path / "profile.yaml"
    prof.write_text("name: Muhammad\ncall_me: Muhammad\nimmigration: secret-status\ncitizenship: x\n"
                    "interests: [rockets]\n")
    shcfg.profile_path = prof
    fake = FakeOllama(replies=[{"content": "hi"}])
    a = make(shcfg, fake, proj)
    a.run("hello")
    sp = fake.requests[0]["messages"][0]["content"]
    assert "Muhammad" in sp and "rockets" in sp
    assert "secret-status" not in sp and "immigration" not in sp.lower() and "citizenship" not in sp.lower()


def test_heavy_role_disabled_on_laptop_and_model_switch(shcfg, proj):
    fake = FakeOllama()
    a = make(shcfg, fake, proj)
    with pytest.raises(KeyError, match="disabled"):
        a.set_role("heavy")
    assert a.set_role("reasoning") == "qwen3.5:9b"
    assert a.store.get(a.sid)["model_role"] == "reasoning"
