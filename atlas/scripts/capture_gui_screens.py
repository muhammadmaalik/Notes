import os
import sys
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
    # Output dir: env or argv, default ./docs/screens
    dest = os.environ.get("ATLAS_SCREEN_DIR") or (sys.argv[1] if len(sys.argv) > 1 else None)
    repo_root = Path(__file__).resolve().parents[1]
    out_dir = Path(dest) if dest else (repo_root / "docs" / "screens")
    out_dir.mkdir(parents=True, exist_ok=True)

    # 1) Empty chat
    win.resize(1100, 720)
    win.show()
    QApplication.processEvents()
    win.grab().save(str(out_dir / "chat_empty.png"))

    # 2) A real chat: user bubble, markdown reply (heading, code, list), collapsed steps line
    win._new_chat()
    win.msg_area.add_user("Explain quicksort and show a Python implementation.")
    win._update_state()
    win.msg_area.add_step("run_tests {\"path\": \"tests/\"}")
    win.msg_area.add_step("read_file {\"path\": \"sort.py\"}  \u00b7  0.2s")
    md = (
        "# Quicksort\n\n"
        "Quicksort picks a pivot and partitions the list around it, then sorts each side recursively.\n\n"
        "```python\n"
        "def quicksort(a):\n"
        "    if len(a) <= 1:\n"
        "        return a\n"
        "    pivot = a[len(a) // 2]\n"
        "    left = [x for x in a if x < pivot]\n"
        "    mid = [x for x in a if x == pivot]\n"
        "    right = [x for x in a if x > pivot]\n"
        "    return quicksort(left) + mid + quicksort(right)\n"
        "```\n\n"
        "Things to know:\n\n"
        "- Average time is `O(n log n)`; the worst case is `O(n^2)`.\n"
        "- This version is not in place, so it uses extra memory.\n"
        "- Picking the middle element avoids the sorted-input worst case.\n"
    )
    win.msg_area.set_assistant_markdown(md)
    for _ in range(5):
        QApplication.processEvents()
    win.chat.to_bottom()
    QApplication.processEvents()
    win.grab().save(str(out_dir / "chat_markdown.png"))
    print(str(out_dir / "chat_empty.png"))
    print(str(out_dir / "chat_markdown.png"))


if __name__ == "__main__":
    main()
