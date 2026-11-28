import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("ATLAS_IGNORE_LOCAL", "1")
os.environ.setdefault("ATLAS_GUI", "1")

from PySide6.QtWidgets import QApplication
from PySide6.QtGui import QPixmap

from atlas.config import load_config
from atlas.gui.app import MainWindow, PermissionDialog
from atlas.memory import Memory
from atlas.ollama_client import ClientPool
from atlas.shell.store import SessionStore
from atlas.runtime import OllamaServer


class FakeClient:
    def __init__(self):
        self.last_stats = {"eval_count": 10, "eval_duration": 1e9}

    def chat_collect(self, model, messages, *, tools=None, options=None, on_token=None, on_thinking=None, should_stop=None):
        return {"role": "assistant", "content": "Hello from Atlas"}

    def embed(self, model, inputs):
        return [[0.0] * 8 for _ in inputs]

    def list_models(self):
        return ["qwen3.5:4b", "qwen3-coder:30b", "qwen3-embedding:0.6b"]

    def unload(self, model: str) -> None:
        pass


class FakePool(ClientPool):
    def __init__(self, cfg):
        super().__init__(cfg, factory=lambda _host: FakeClient())


class FakeServer(OllamaServer):
    def __init__(self, host: str):
        super().__init__(host=host)
        self._running = True

    def running(self) -> bool:
        return True

    def start(self, timeout: float = 30) -> None:
        self._running = True


def main():
    app = QApplication.instance() or QApplication([])
    cfg = load_config("laptop")
    tmp = Path(os.environ.get("TMPDIR", "/tmp")) / "atlas-capture"
    tmp.mkdir(parents=True, exist_ok=True)
    cfg.db_path = tmp / "atlas.db"
    mem = Memory(cfg.db_path)
    store = SessionStore(cfg.db_path)
    pool = FakePool(cfg)
    server = FakeServer(cfg.ollama_host)
    win = MainWindow(cfg, pool, store, mem, server)
    # preload content: user + assistant markdown/code + plan + tool lines
    win._new_chat()
    win.msg_area.add_user("Explain quicksort and show a Python implementation.")
    md = \"\"\"\n# Quicksort\n\n```python\ndef quicksort(a):\n    if len(a) <= 1:\n        return a\n    pivot = a[len(a)//2]\n    left = [x for x in a if x < pivot]\n    mid = [x for x in a if x == pivot]\n    right = [x for x in a if x > pivot]\n    return quicksort(left) + mid + quicksort(right)\n```\n\"\"\"\n    win.msg_area.set_assistant_markdown(md)\n    win.msg_area.add_plan([\n        {\"step\": \"Read files\", \"status\": \"done\"},\n        {\"step\": \"Run tests\", \"status\": \"in_progress\"},\n        {\"step\": \"Fix failures\", \"status\": \"todo\"},\n    ])\n    win.msg_area.add_tool_line(\"[1] run_tests {}\")\n    win.msg_area.add_tool_line(\"[1] ✓ (3.2s)\")\n    win.resize(1100, 720)\n    # capture main window\n    pix: QPixmap = win.grab()\n    out_dir = Path('/opt/cursor/artifacts')\n    out_dir.mkdir(parents=True, exist_ok=True)\n    chat_png = out_dir / 'atlas_chat.png'\n    pix.save(str(chat_png))\n    # capture a permission dialog\n    dlg = PermissionDialog(\"command\", \"Run rm -rf /?\", \"rm -rf /\")\n    dlg.show()\n    pix2 = dlg.grab()\n    perm_png = out_dir / 'atlas_permission.png'\n    pix2.save(str(perm_png))\n    print(str(chat_png))\n    print(str(perm_png))\n\n\n+if __name__ == \"__main__\":\n+    main()\n+\n*** End Patch``` }```"} />
