"""Scripted demo of the agent shell with a MOCK model (no GPU, no Ollama needed).

    uv run python scripts/shell_demo.py out.svg [out.png]   # record a sample session (png needs rsvg-convert)
    uv run python scripts/shell_demo.py --serve 11999       # fake Ollama HTTP server for manual UI testing:
        OLLAMA_HOST_URL=http://127.0.0.1:11999 uv run atlas --profile homepc

The "model" here is a fixed script; it only shows what a session looks like on screen.
"""

from __future__ import annotations

import json
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

TELEMETRY = '''import sys


def parse(line):
    t, alt, vel = line.strip().split(",")
    return float(t), float(alt), float(vel)


def main(path):
    rows = [parse(l) for l in open(path)]
    apogee = max(rows, key=lambda r: r[1])
    print(f"apogee {apogee[1]:.0f} m at t={apogee[0]:.1f} s")


if __name__ == "__main__":
    main(sys.argv[1])
'''
LOG = "t,alt,vel\n0.0,0,0\n1.0,52,98\n2.0,190,170\n3.0,402,240\n\n4.0,655,262\n5.0,890,201\n6.0,1012,95\n7.0,1031,4\n8.0,990,-60\n"


def call(name, **args):
    return {"function": {"name": name, "arguments": args}}


def scenario(body: dict) -> dict:
    """Reply based on how many tool results the conversation already has."""
    msgs = body["messages"]
    n_tool = sum(1 for m in msgs if m["role"] == "tool")
    if body.get("stream") is False:
        return {"content": "- summary"}
    script = [
        ("I'll reproduce the crash first, then read the parser.",
         [call("update_plan", steps=[{"step": "Reproduce the crash", "status": "in_progress"},
                                     {"step": "Find the root cause", "status": "pending"},
                                     {"step": "Fix and verify", "status": "pending"}])]),
        ("", [call("run_shell", command="python3 telemetry.py flight.log")]),
        ("It dies on the header line. Let me read parse().", [call("read_file", path="telemetry.py", offset=1, limit=12)]),
        ("", [call("notes", action="append",
                   text="root cause: parse() gets the CSV header and blank lines; float('t') raises")]),
        ("", [call("edit_file", path="telemetry.py",
                   old="    rows = [parse(l) for l in open(path)]",
                   new="    lines = open(path).read().splitlines()[1:]          # skip the header\n"
                       "    rows = [parse(l) for l in lines if l.strip()]       # and blank lines")]),
        ("", [call("run_shell", command="python3 telemetry.py flight.log")]),
        ("", [call("update_plan", steps=[{"step": "Reproduce the crash", "status": "done"},
                                         {"step": "Find the root cause", "status": "done"},
                                         {"step": "Fix and verify", "status": "done"}]),
              call("finish", summary="fixed header/blank-line crash", status="done")]),
    ]
    if n_tool < len(script) + 1:
        idx = 0
        count = 0
        for i, (_c, calls) in enumerate(script):
            if count >= n_tool:
                idx = i
                break
            count += len(calls)
        else:
            idx = len(script)
        if idx < len(script):
            content, calls = script[idx]
            out = {"content": content, "tool_calls": calls}
            if idx in (0, 2):
                out["thinking"] = "checking the traceback " * 30
            return out
    return {"content": "**Fixed.** `telemetry.py` crashed because `parse()` was fed the CSV header\n"
                       "(`float('t')` → ValueError) and a blank line.\n"
                       "- Change: `telemetry.py:10` now skips the header and empty lines.\n"
                       "- Verified: `python3 telemetry.py flight.log` → `apogee 1031 m at t=7.0 s`.\n"
                       "Next: you may want `csv.DictReader` if more columns get added."}


def handler_factory():
    import httpx

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": m} for m in (
                "qwen3.5:9b", "gpt-oss:20b", "qwen3-coder:30b", "qwen3.8:27b", "qwen3-embedding:0.6b")]})
        if path == "/api/ps":
            return httpx.Response(200, json={"models": []})
        body = json.loads(request.content or b"{}")
        if path == "/api/embed":
            return httpx.Response(200, json={"embeddings": [[0.1] * 8 for _ in body["input"]]})
        if path == "/api/generate":
            return httpx.Response(200, json={"done": True})
        msg = scenario(body)
        stats = {"eval_count": 61, "eval_duration": 1_000_000_000, "prompt_eval_count": 6412}
        if not body.get("stream"):
            return httpx.Response(200, json={"message": {"role": "assistant", **msg}, "done": True, **stats})
        lines = []
        if msg.get("thinking"):
            lines.append({"message": {"role": "assistant", "content": "", "thinking": msg["thinking"]}, "done": False})
        c = msg.get("content", "")
        for i in range(0, len(c), 6):
            lines.append({"message": {"role": "assistant", "content": c[i:i + 6]}, "done": False})
        if msg.get("tool_calls"):
            lines.append({"message": {"role": "assistant", "content": "", "tool_calls": msg["tool_calls"]}, "done": False})
        lines.append({"message": {"role": "assistant", "content": ""}, "done": True, **stats})
        return httpx.Response(200, content="\n".join(json.dumps(x) for x in lines).encode())
    return handler


def record(svg_out: str, png_out: str | None) -> None:
    import os
    import shutil
    import subprocess

    import httpx
    from rich.console import Console

    work = Path(tempfile.mkdtemp(prefix="atlas_demo_"))
    proj = work / "rocket"
    proj.mkdir()
    (proj / "telemetry.py").write_text(TELEMETRY)
    (proj / "flight.log").write_text(LOG)
    os.environ["ATLAS_DB"] = str(work / "atlas.db")
    os.environ["ATLAS_REPORTS"] = str(work / "reports")
    from atlas.config import load_config
    from atlas.ollama_client import ClientPool, OllamaClient
    from atlas.shell.store import SessionStore
    from atlas.shell.ui import ShellUI

    cfg = load_config("homepc")
    cfg.shell["sandbox"] = str(work / "sandbox")
    cfg.shell["sessions_dir"] = str(work / "sessions")
    cfg.shell["exec_sandbox"] = "off"
    client = OllamaClient("http://mock", transport=httpx.MockTransport(handler_factory()))
    con = Console(record=True, width=104, force_terminal=True, color_system="truecolor", highlight=False)

    def answer(prompt: str) -> str:
        a = "y" if "allow" in prompt else ""
        from rich.markup import escape
        con.print(f"[bold green]{escape(prompt.strip())}[/] {a}")
        return a

    ui = ShellUI(cfg, ClientPool.single(cfg, client), SessionStore(cfg.db_path), proj, console=con,
                 input_fn=answer)
    ui.banner()
    for line in (f"'{proj}/telemetry.py' '{proj}/flight.log'",
                 "why does telemetry.py crash on this log? fix it"):
        con.print(f"[bold green]❯[/] {line.replace(str(proj) + '/', '~/rocket/')}")
        ui.handle_line(line)
    con.print("[reverse] atlas #1 · debug · qwen3-coder:30b · 61.0 tok/s · ctx 6.4k/32k · steps 8 · 2 files [/]")
    svg = con.export_svg(title="atlas — agent shell (mock model)")
    import re
    svg = re.sub(r' textLength="[0-9.]+"', "", svg)      # paths get shortened below; let the font set widths
    svg = svg.replace(str(proj) + "/", "~/rocket/").replace(str(proj), "~/rocket").replace(str(work), "~/atlas")
    Path(svg_out).write_text(svg)
    print("wrote", svg_out)
    if png_out:
        html = Path(svg_out).with_suffix(".html")
        html.write_text("<html><body style='margin:0;background:#0c0c0c'>" + svg + "</body></html>")
        chrome = shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("chromium-browser")
        if chrome:
            h = int(float(svg.split('viewBox="0 0 ')[1].split('"')[0].split()[1])) + 10
            w = int(float(svg.split('viewBox="0 0 ')[1].split('"')[0].split()[0])) + 10
            subprocess.run([chrome, "--headless=new", "--no-sandbox", "--disable-gpu", "--hide-scrollbars",
                            f"--window-size={w},{h}", "--force-device-scale-factor=1.5",
                            f"--screenshot={png_out}", f"file://{html}"], check=True, capture_output=True)
        elif shutil.which("rsvg-convert"):
            subprocess.run(["rsvg-convert", "-z", "1.6", "-b", "#0c0c0c", svg_out, "-o", png_out], check=True)
        html.unlink(missing_ok=True)
        print("wrote", png_out)


def serve(port: int) -> None:
    import os

    import httpx
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    handler = handler_factory()

    class H(BaseHTTPRequestHandler):
        def _go(self, method):
            n = int(self.headers.get("content-length") or 0)
            body = self.rfile.read(n) if n else b""
            r = handler(httpx.Request(method, f"http://x{self.path}", content=body))
            self.send_response(r.status_code)
            self.send_header("content-type", "application/x-ndjson")
            self.end_headers()
            for line in r.content.split(b"\n"):
                self.wfile.write(line + b"\n")
                self.wfile.flush()
                time.sleep(float(os.environ.get("ATLAS_FAKE_DELAY", "0.02")))

        def do_GET(self):
            self._go("GET")

        def do_POST(self):
            self._go("POST")

        def log_message(self, *a):
            pass

    print(f"fake ollama on :{port}")
    ThreadingHTTPServer(("127.0.0.1", port), H).serve_forever()


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] == "--serve":
        serve(int(sys.argv[2]))
    else:
        record(sys.argv[1] if len(sys.argv) > 1 else "atlas_shell.svg", sys.argv[2] if len(sys.argv) > 2 else None)
