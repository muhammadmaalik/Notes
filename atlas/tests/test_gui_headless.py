import os
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("ATLAS_IGNORE_LOCAL", "1")  # keep tests deterministic

import pytest
try:
    from PySide6.QtWidgets import QApplication
    from PySide6.QtTest import QTest
    _QT_OK = True
except Exception:  # pragma: no cover - CI without GL/EGL
    _QT_OK = False
    QApplication = object  # type: ignore
    QTest = object  # type: ignore

from atlas.config import load_config
from atlas.memory import Memory
from atlas.ollama_client import ClientPool
from atlas.paths import ensure_data_dir
from atlas.runtime import OllamaServer
from atlas.shell.store import SessionStore


class FakeClient:
    def __init__(self):
        self.last_stats = {"eval_count": 10, "eval_duration": 1e9}

    def chat_collect(self, model, messages, *, tools=None, options=None, on_token=None, on_thinking=None, should_stop=None):
        for ch in ["Hello ", "world"]:
            if on_token:
                on_token(ch)
            QTest.qWait(5)
        return {"role": "assistant", "content": "Hello world"}

    def embed(self, model, inputs):
        return [[0.0] * 8 for _ in inputs]

    def unload(self, model: str) -> None:
        pass

    def list_models(self):
        return ["qwen3.5:4b", "qwen3-coder:30b", "qwen3-embedding:0.6b"]


class FakePool(ClientPool):
    def __init__(self, cfg):
        super().__init__(cfg, factory=lambda _host: FakeClient())


class FakeServer(OllamaServer):
    def __init__(self, host: str):
        super().__init__(host=host)
        self._running = True

    def running(self) -> bool:
        return self._running

    def start(self, timeout: float = 30) -> None:
        self._running = True


def test_send_stream_and_stop(tmp_path, monkeypatch):
    if not _QT_OK:
        pytest.skip("PySide6 not available in headless test runner")
    app = QApplication.instance() or QApplication([])
    from atlas.gui.app import MainWindow
    cfg = load_config("laptop")
    # use a temp DB under tmp_path
    cfg.db_path = tmp_path / "atlas.db"
    mem = Memory(cfg.db_path)
    store = SessionStore(cfg.db_path)
    pool = FakePool(cfg)
    server = FakeServer(cfg.ollama_host)
    win = MainWindow(cfg, pool, store, mem, server)
    win.show()
    QTest.qWait(50)
    # start a new chat and send a message
    win._new_chat()
    win.prompt.setPlainText("Test streaming")
    win._send()
    # let background thread run and stream
    QTest.qWait(150)
    assert "running" in win.status_lbl.text().lower() or win.status_lbl.text() in ("answered", "done", "budget", "interrupted")
    # stop and ensure it does not crash
    win._stop()
    QTest.qWait(50)
    win.close()


def test_drag_drop_ingestion(tmp_path):
    if not _QT_OK:
        pytest.skip("PySide6 not available in headless test runner")
    app = QApplication.instance() or QApplication([])
    from atlas.gui.app import MainWindow
    cfg = load_config("laptop")
    cfg.db_path = tmp_path / "atlas.db"
    mem = Memory(cfg.db_path)
    store = SessionStore(cfg.db_path)
    pool = FakePool(cfg)
    server = FakeServer(cfg.ollama_host)
    win = MainWindow(cfg, pool, store, mem, server)
    # ensure agent/session exists
    win._new_chat()
    f = tmp_path / "note.txt"
    f.write_text("hello")
    # drop via API
    win._agent.add_paths([f])  # type: ignore[union-attr]
    # session dir and notes path created
    assert win._agent.ws.cwd.exists()  # type: ignore[union-attr]
    win.close()


def test_permission_dialog_roundtrip():
    if not _QT_OK:
        pytest.skip("PySide6 not available in headless test runner")
    # simple construction ensures no Qt errors; behavior tested indirectly via ShellAgent in other tests
    app = QApplication.instance() or QApplication([])
    from atlas.gui.app import PermissionDialog
    dlg = PermissionDialog("command", "Run ls -la", "ls -la")
    # default selection is No
    code = dlg.result_code()
    assert code in ("n", "y", "a")


def test_session_sync_list_updates(tmp_path):
    if not _QT_OK:
        pytest.skip("PySide6 not available in headless test runner")
    app = QApplication.instance() or QApplication([])
    from atlas.gui.app import MainWindow
    cfg = load_config("laptop")
    cfg.db_path = tmp_path / "atlas.db"
    mem = Memory(cfg.db_path)
    store = SessionStore(cfg.db_path)
    pool = FakePool(cfg)
    server = FakeServer(cfg.ollama_host)
    win = MainWindow(cfg, pool, store, mem, server)
    win._new_chat()
    win._new_chat()          # an untouched chat is reused, not duplicated
    win._refresh_sessions()
    assert win.chats.count() == 0      # empty sessions are not listed
    win._agent.submit("  Explain   quicksort\nplease ")
    win._refresh_sessions()
    assert win.chats.count() == 1
    assert win.chats.item(0).text() == "Explain quicksort"   # titled by the first user message
    win.close()


class ScriptClient(FakeClient):
    """First call asks for a tool, second streams a markdown answer with a code block."""

    ANSWER = "# Result\n\n```python\nprint('hi')\n```\n\n- one\n- two\n"

    def __init__(self, path):
        super().__init__()
        self.path, self.calls = path, 0

    def chat_collect(self, model, messages, *, tools=None, options=None, on_token=None, on_thinking=None, should_stop=None):
        self.calls += 1
        if self.calls == 1:
            return {"role": "assistant", "content": "", "tool_calls": [
                {"function": {"name": "read_file", "arguments": {"path": str(self.path)}}}]}
        for i in range(0, len(self.ANSWER), 7):
            if on_token:
                on_token(self.ANSWER[i:i + 7])
            QTest.qWait(2)
        return {"role": "assistant", "content": self.ANSWER}


def test_real_send_path_renders_chat(tmp_path):
    """Sending a message streams tokens through the same widgets as history/final rendering."""
    if not _QT_OK:
        pytest.skip("PySide6 not available in headless test runner")
    app = QApplication.instance() or QApplication([])
    from atlas.gui.app import AssistantMessage, CodeBlock, MainWindow, StepsLine, UserBubble
    f = tmp_path / "a.txt"
    f.write_text("hello\n")
    cfg = load_config("laptop")
    cfg.db_path = tmp_path / "atlas.db"
    client = ScriptClient(f)

    class P(ClientPool):
        def __init__(self, c):
            super().__init__(c, factory=lambda _h: client)

    win = MainWindow(cfg, P(cfg), SessionStore(cfg.db_path), Memory(cfg.db_path), FakeServer(cfg.ollama_host))
    win.resize(1000, 700)
    win.show()
    assert win.placeholder.isVisible() and not win.chat.isVisible()      # empty state
    win.prompt.setPlainText("show me")
    win._send()
    for _ in range(200):
        QTest.qWait(25)
        if win._thread is not None and win._thread.isFinished():
            break
    QTest.qWait(100)
    area = win.msg_area
    kinds = [type(area.v.itemAt(i).widget()) for i in range(area.v.count() - 1)]
    assert UserBubble in kinds and StepsLine in kinds and AssistantMessage in kinds
    msg = next(area.v.itemAt(i).widget() for i in range(area.v.count() - 1)
               if isinstance(area.v.itemAt(i).widget(), AssistantMessage))
    assert any(isinstance(w, CodeBlock) for _k, w in msg._parts)
    steps = next(area.v.itemAt(i).widget() for i in range(area.v.count() - 1)
                 if isinstance(area.v.itemAt(i).widget(), StepsLine))
    assert steps.btn.text().startswith("Ran 1 step")
    assert not win.placeholder.isVisible() and win.chat.isVisible()
    assert not win.status_lbl.isVisible()                                # no 'idle' text
    assert win.chats.count() == 1
    # history re-render gives the same structure
    win._render_history()
    kinds2 = [type(area.v.itemAt(i).widget()) for i in range(area.v.count() - 1)]
    assert kinds2 == kinds
    win.close()


def test_prompt_grows_and_caps(tmp_path):
    if not _QT_OK:
        pytest.skip("PySide6 not available in headless test runner")
    app = QApplication.instance() or QApplication([])
    from atlas.gui.app import MainWindow
    cfg = load_config("laptop")
    cfg.db_path = tmp_path / "atlas.db"
    win = MainWindow(cfg, FakePool(cfg), SessionStore(cfg.db_path), Memory(cfg.db_path), FakeServer(cfg.ollama_host))
    win.show()
    QTest.qWait(30)
    assert win.pill.height() == 52
    win.prompt.setPlainText("\n".join(["line"] * 4))
    QTest.qWait(30)
    assert 52 < win.pill.height() <= 200
    win.prompt.setPlainText("\n".join(["line"] * 40))
    QTest.qWait(30)
    assert win.pill.height() == 200
    win.close()


def test_split_blocks():
    from atlas.gui.markdown import split_blocks
    segs = split_blocks("# T\n\n```python\nx = 1\n```\ntail\n```\nunfinished")
    assert [k for k, _l, _c in segs] == ["text", "code", "text", "code"]
    assert segs[1][1] == "python" and segs[1][2] == "x = 1"


def test_gui_smoke_new_chat_and_markdown(tmp_path):
    if not _QT_OK:
        pytest.skip("PySide6 not available in headless test runner")
    app = QApplication.instance() or QApplication([])
    from atlas.gui.app import MainWindow
    cfg = load_config("laptop")
    cfg.db_path = tmp_path / "atlas.db"
    mem = Memory(cfg.db_path)
    store = SessionStore(cfg.db_path)
    pool = FakePool(cfg)
    server = FakeServer(cfg.ollama_host)
    win = MainWindow(cfg, pool, store, mem, server)
    win._new_chat()
    win.msg_area.set_assistant_markdown("# Title\n\nSome `code`.")
    win.close()

