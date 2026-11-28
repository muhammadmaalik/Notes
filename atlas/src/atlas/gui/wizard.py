"""First-run wizard: detect hardware, pick models, download them with progress."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QCheckBox, QHBoxLayout, QLabel, QProgressBar, QPushButton, QScrollArea,
    QSizePolicy, QVBoxLayout, QWidget,
)

from .. import __version__
from ..paths import save_settings
from ..runtime import (
    CATALOG, CatalogModel, Hardware, OllamaServer, PullProgress, _gb,
    find_ollama_binary, have_model, install_ollama_binary, optional_models,
    recommend,
)


class DownloadWorker(QThread):
    """Install the Ollama binary if needed, start the server, pull selected tags."""

    status = Signal(str)
    binary_progress = Signal(int, int)
    pull_progress = Signal(object)          # PullProgress
    pull_started = Signal(str)
    finished_ok = Signal()
    failed = Signal(str)

    def __init__(self, server: OllamaServer, tags: list[str], need_binary: Path | None,
                 parent=None):
        super().__init__(parent)
        self.server, self.tags, self.need_binary = server, tags, need_binary
        self._stop = False

    def cancel(self) -> None:
        self._stop = True

    def run(self) -> None:
        try:
            if self.need_binary:
                self.status.emit("Downloading the official Ollama binary…")
                bin_path = install_ollama_binary(
                    self.need_binary, on_progress=lambda d, t: self.binary_progress.emit(d, t))
                self.server.binary = str(bin_path)
            if self._stop:
                return
            self.status.emit("Starting Ollama…")
            self.server.start()
            pulled = self.server.pulled()
            for tag in self.tags:
                if self._stop:
                    return
                if have_model(pulled, tag):
                    self.status.emit(f"{tag} is already installed")
                    continue
                self.pull_started.emit(tag)
                self.status.emit(f"Downloading {tag}…")
                pull_model = __import__("atlas.runtime", fromlist=["pull_model"]).pull_model
                pull_model(self.server.host, tag,
                           on_progress=lambda p: self.pull_progress.emit(p),
                           should_stop=lambda: self._stop)
                pulled.add(tag)
            self.finished_ok.emit()
        except Exception as e:  # noqa: BLE001 - shown in the wizard
            self.failed.emit(str(e))


class Wizard(QWidget):
    finished = Signal(object)      # Hardware (and settings already saved)

    def __init__(self, hw: Hardware, server: OllamaServer, parent=None):
        super().__init__(parent)
        self.hw, self.server = hw, server
        self.setObjectName("wizard")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._page = 0
        self._checks: dict[str, QCheckBox] = {}
        self._bars: dict[str, QProgressBar] = {}
        self._worker: DownloadWorker | None = None
        self._build()
        self._show_page(0)

    # ------------------------------------------------------------------ layout
    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(36, 28, 36, 24)
        root.setSpacing(16)

        brand = QLabel("Atlas")
        brand.setObjectName("brand")
        sub = QLabel(f"Fully local · v{__version__}")
        sub.setObjectName("brandSub")
        root.addWidget(brand)
        root.addWidget(sub)

        self.card = QWidget()
        self.card.setObjectName("wizardCard")
        self.card_l = QVBoxLayout(self.card)
        self.card_l.setContentsMargins(24, 22, 24, 22)
        self.card_l.setSpacing(12)
        root.addWidget(self.card, 1)

        btns = QHBoxLayout()
        btns.addStretch(1)
        self.back = QPushButton("Back")
        self.back.setObjectName("secondary")
        self.back.clicked.connect(self._back)
        self.next = QPushButton("Continue")
        self.next.setObjectName("primary")
        self.next.clicked.connect(self._next)
        btns.addWidget(self.back)
        btns.addWidget(self.next)
        root.addLayout(btns)

        self.p_welcome = self._page_welcome()
        self.p_models = self._page_models()
        self.p_download = self._page_download()
        self.p_done = self._page_done()
        for p in (self.p_welcome, self.p_models, self.p_download, self.p_done):
            self.card_l.addWidget(p)
            p.hide()

    def _show_page(self, i: int) -> None:
        self._page = i
        for n, p in enumerate((self.p_welcome, self.p_models, self.p_download, self.p_done)):
            p.setVisible(n == i)
        self.back.setEnabled(i == 1)
        self.back.setVisible(i < 2)
        if i == 0:
            self.next.setText("Continue")
            self.next.setEnabled(True)
        elif i == 1:
            self.next.setText("Download")
            self.next.setEnabled(True)
            self._refresh_total()
        elif i == 2:
            self.next.setText("Working…")
            self.next.setEnabled(False)
        else:
            self.next.setText("Open Atlas")
            self.next.setEnabled(True)
            self.back.hide()

    def _page_welcome(self) -> QWidget:
        w = QWidget()
        l = QVBoxLayout(w)
        l.setContentsMargins(0, 0, 0, 0)
        title = QLabel("Welcome. Let's set Atlas up on this machine.")
        title.setWordWrap(True)
        title.setStyleSheet("font-size: 22px; font-weight: 600;")
        body = QLabel(
            "Atlas runs entirely on your computer. Chat, files and models never leave it.\n\n"
            f"<b>What I can see:</b> {self.hw.summary()}<br>"
            f"<b>Recommended profile:</b> <code>{self.hw.profile}</code>"
            + (" — home PC (both GPUs)." if self.hw.profile == "homepc" else
               " — a laptop-sized GPU, with larger models partly in RAM.")
            + "<br><br>Next you'll pick which models to download. Nothing is sent to the cloud; "
              "files come from ollama.com onto this machine."
        )
        body.setWordWrap(True)
        body.setTextFormat(Qt.TextFormat.RichText)
        l.addWidget(title)
        l.addWidget(body)
        l.addStretch(1)
        return w

    def _page_models(self) -> QWidget:
        w = QWidget()
        l = QVBoxLayout(w)
        l.setContentsMargins(0, 0, 0, 0)
        l.addWidget(QLabel("Choose models to install now. You can add more later."))
        rec = recommend(self.hw)
        opt = optional_models(self.hw)
        rec_tags = {m.tag for m in rec}
        # unique by tag, recommended first
        shown: list[CatalogModel] = []
        seen = set()
        for m in rec + opt + [m for m in CATALOG if self.hw.profile in m.profiles]:
            if m.tag in seen:
                continue
            seen.add(m.tag)
            shown.append(m)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(scroll.Shape.NoFrame)
        inner = QWidget()
        il = QVBoxLayout(inner)
        il.setContentsMargins(0, 0, 8, 0)
        for m in shown:
            row = QCheckBox(f"{m.title}   ·   {m.tag}   ·   {m.size_gb:g} GB")
            row.setChecked(m.tag in rec_tags or m.required)
            if m.required:
                row.setEnabled(False)
            tip = m.blurb + ("  (optional)" if m.optional else "")
            row.setToolTip(tip)
            note = QLabel(m.blurb)
            note.setObjectName("brandSub")
            note.setWordWrap(True)
            note.setStyleSheet("color:#8b8b90; font-size:12px; padding-left:26px; padding-bottom:8px;")
            row.stateChanged.connect(lambda *_: self._refresh_total())
            self._checks[m.tag] = row
            il.addWidget(row)
            il.addWidget(note)
        il.addStretch(1)
        scroll.setWidget(inner)
        l.addWidget(scroll, 1)
        self.total_lbl = QLabel()
        self.total_lbl.setStyleSheet("color:#8b8b90;")
        l.addWidget(self.total_lbl)
        return w

    def _selected(self) -> list[tuple[str, float]]:
        size = {m.tag: m.size_gb for m in CATALOG}
        return [(tag, size.get(tag, 0)) for tag, cb in self._checks.items() if cb.isChecked()]

    def _refresh_total(self) -> None:
        items = self._selected()
        total = sum(s for _, s in items)
        self.total_lbl.setText(f"{len(items)} models · about {total:.1f} GB to download (already-installed ones are skipped).")

    def _page_download(self) -> QWidget:
        w = QWidget()
        l = QVBoxLayout(w)
        l.setContentsMargins(0, 0, 0, 0)
        self.dl_status = QLabel("Starting…")
        self.dl_status.setWordWrap(True)
        l.addWidget(self.dl_status)
        self.dl_list = QVBoxLayout()
        l.addLayout(self.dl_list)
        l.addStretch(1)
        self.bin_bar = QProgressBar()
        self.bin_bar.setRange(0, 100)
        self.bin_bar.hide()
        l.addWidget(self.bin_bar)
        return w

    def _page_done(self) -> QWidget:
        w = QWidget()
        l = QVBoxLayout(w)
        l.setContentsMargins(0, 0, 0, 0)
        title = QLabel("You're ready.")
        title.setStyleSheet("font-size: 22px; font-weight: 600;")
        body = QLabel(
            "Atlas is installed and the models you picked are on this machine.\n\n"
            "Drop files onto the chat, type a goal, and Atlas will plan, read, run commands "
            "and ask before it changes anything. A Stop button interrupts a run; chats are kept "
            "in the sidebar.\n\n"
            "Nothing is sent to a cloud API."
        )
        body.setWordWrap(True)
        l.addWidget(title)
        l.addWidget(body)
        l.addStretch(1)
        return w

    # ------------------------------------------------------------------ navigation
    def _back(self) -> None:
        if self._page == 1:
            self._show_page(0)

    def _next(self) -> None:
        if self._page == 0:
            self._show_page(1)
        elif self._page == 1:
            self._start_download()
        elif self._page == 3:
            self._finish()

    def _start_download(self) -> None:
        tags = [t for t, _ in self._selected()]
        self._show_page(2)
        # progress bars, one per tag
        while self.dl_list.count():
            item = self.dl_list.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self._bars.clear()
        for tag, size in self._selected():
            lbl = QLabel(f"{tag}  ({size:g} GB)")
            bar = QProgressBar()
            bar.setRange(0, 100)
            bar.setValue(0)
            self._bars[tag] = bar
            self.dl_list.addWidget(lbl)
            self.dl_list.addWidget(bar)

        need_bin = None
        if not self.server.running() and not (self.server.binary or find_ollama_binary()):
            from ..paths import default_data_dir
            need_bin = default_data_dir() / "bin"
            self.bin_bar.show()
        self._worker = DownloadWorker(self.server, tags, need_bin, self)
        self._worker.status.connect(self.dl_status.setText)
        self._worker.binary_progress.connect(self._on_bin)
        self._worker.pull_progress.connect(self._on_pull)
        self._worker.failed.connect(self._on_fail)
        self._worker.finished_ok.connect(lambda: self._show_page(3))
        self._worker.start()

    def _on_bin(self, done: int, total: int) -> None:
        self.bin_bar.show()
        self.bin_bar.setValue(int(100 * done / total) if total else 0)
        self.bin_bar.setFormat(f"Ollama binary  {_gb(done)} / {_gb(total) if total else '?'}")

    def _on_pull(self, prog: PullProgress) -> None:
        bar = self._bars.get(prog.tag)
        if not bar:
            return
        if prog.total:
            bar.setValue(int(100 * prog.completed / prog.total))
            bar.setFormat(f"{prog.status}  {_gb(prog.completed)} / {_gb(prog.total)}")
        elif prog.done:
            bar.setValue(100)
            bar.setFormat("done")
        else:
            bar.setFormat(prog.status or "…")

    def _on_fail(self, err: str) -> None:
        self.dl_status.setText(f"Something went wrong:\n{err}\n\nYou can go back and try again, or open Atlas and pull models later.")
        self.next.setText("Open anyway")
        self.next.setEnabled(True)
        self.back.setVisible(True)
        self.back.setEnabled(True)
        # Back from a failed download returns to the model list; Next opens the app.
        self.back.clicked.disconnect()
        self.back.clicked.connect(lambda: self._show_page(1))
        self._page = 3  # so Next calls _finish

    def _finish(self) -> None:
        save_settings({
            "first_run_done": True,
            "profile": self.hw.profile,
            "managed_ollama": True,
        })
        self.finished.emit(self.hw)
