from __future__ import annotations

import json
import math
import os
import re
import sys
import threading
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QThread, QTimer, Signal
from PySide6.QtGui import (
    QCloseEvent, QColor, QDragEnterEvent, QDropEvent, QIcon, QKeyEvent, QPainter, QPainterPath, QPen, QPixmap, QFont, QFontMetrics,
)
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QTextBrowser,
    QTextEdit,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .. import __version__
from ..config import Config, load_config
from ..memory import Memory
from ..ollama_client import ClientPool
from ..paths import ensure_data_dir
from ..runtime import OllamaServer, detect_hardware
from ..shell.agent import Events, RunResult, ShellAgent
from ..shell.store import SessionStore
from .markdown import split_blocks, to_html
from .theme import BODY_SIZE_PX, COLUMN_MAX_WIDTH, DEFAULT_PALETTE, build_md_css, build_qss
from .wizard import Wizard

MD_CSS = build_md_css(DEFAULT_PALETTE)
USER_BUBBLE_MAX = 560


# ---- small painted icons (no icon-font / glyph dependence) ------------------------------
def _icon(kind: str, color: str, size: int = 20) -> QIcon:
    scale = 3
    pm = QPixmap(size * scale, size * scale)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    c = QColor(color)
    pen = QPen(c, 2.0 * scale)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    s = size * scale
    m = s * 0.28
    mid = s / 2
    if kind == "plus":
        p.drawLine(QPointF(mid, m), QPointF(mid, s - m))
        p.drawLine(QPointF(m, mid), QPointF(s - m, mid))
    elif kind == "up":
        p.drawLine(QPointF(mid, s - m), QPointF(mid, m))
        p.drawLine(QPointF(mid, m), QPointF(m + 0.5 * scale, mid))
        p.drawLine(QPointF(mid, m), QPointF(s - m - 0.5 * scale, mid))
    elif kind == "stop":
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(c)
        q = s * 0.3
        p.drawRoundedRect(QRectF(q, q, s - 2 * q, s - 2 * q), 2 * scale, 2 * scale)
    elif kind == "pen":
        # rounded square with a gap at the top-right, and a pencil stroke crossing into the gap
        path = QPainterPath()
        r = 3 * scale
        x0, y0, x1, y1 = s * 0.18, s * 0.18, s * 0.82, s * 0.82
        path.moveTo(x1, s * 0.52)
        path.lineTo(x1, y1 - r)
        path.quadTo(x1, y1, x1 - r, y1)
        path.lineTo(x0 + r, y1)
        path.quadTo(x0, y1, x0, y1 - r)
        path.lineTo(x0, y0 + r)
        path.quadTo(x0, y0, x0 + r, y0)
        path.lineTo(s * 0.50, y0)
        p.drawPath(path)
        p.drawLine(QPointF(s * 0.40, s * 0.60), QPointF(s * 0.85, s * 0.15))
    elif kind == "gear":
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(QRectF(s * 0.34, s * 0.34, s * 0.32, s * 0.32))
        for i in range(8):
            ang = math.radians(i * 45)
            p.drawLine(QPointF(mid + math.cos(ang) * s * 0.30, mid + math.sin(ang) * s * 0.30),
                       QPointF(mid + math.cos(ang) * s * 0.40, mid + math.sin(ang) * s * 0.40))
    p.end()
    pm.setDevicePixelRatio(scale)
    return QIcon(pm)


# ---- background run ----------------------------------------------------------------------
class AgentThread(QThread):
    # streamed signals
    token = Signal(str)
    thinking = Signal(str)
    model = Signal(str, str)  # role, model
    tool_start = Signal(int, str, dict)  # step, name, args
    tool_end = Signal(int, str, str, float)  # step, name, result, secs
    output = Signal(str)
    plan = Signal(object)  # list of {step,status}
    event = Signal(str)
    stats = Signal(object)
    assistant_done = Signal()
    finished_result = Signal(object)  # RunResult
    failed = Signal(str)

    def __init__(self, agent: ShellAgent, text: str, until_done: bool, max_steps: int | None):
        super().__init__()
        self.agent = agent
        self.text = text
        self.until_done = until_done
        self.max_steps = max_steps

    def run(self) -> None:
        try:
            ev = Events(
                on_token=lambda t: self.token.emit(t),
                on_thinking=lambda t: self.thinking.emit(t),
                on_model=lambda r, m: self.model.emit(r, m),
                on_tool_start=lambda s, n, a: self.tool_start.emit(s, n, a),
                on_tool_end=lambda s, n, r, sec: self.tool_end.emit(s, n, r, sec),
                on_output=lambda s: self.output.emit(s),
                on_plan=lambda p: self.plan.emit(p),
                on_event=lambda s: self.event.emit(s),
                on_stats=lambda st: self.stats.emit(st),
                on_assistant_done=lambda: self.assistant_done.emit(),
            )
            self.agent.ev = ev
            res = self.agent.run(self.text, until_done=self.until_done, max_steps=self.max_steps)
            self.finished_result.emit(res)
        except Exception as e:  # noqa: BLE001 - surfaced in the UI
            self.failed.emit(str(e))


class PermissionDialog(QMessageBox):
    def __init__(self, kind: str, title: str, preview: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"Atlas permission · {kind}")
        self.setIcon(QMessageBox.Icon.Question)
        self.setText(f"{title}")
        self.setInformativeText(preview[:4000])
        self.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        self.setDefaultButton(QMessageBox.StandardButton.No)
        self._always = QCheckBox("Always allow this kind")
        self.setCheckBox(self._always)

    def result_code(self) -> str:
        btn = self.standardButton(self.clickedButton())
        if btn == QMessageBox.StandardButton.Yes:
            return "a" if self._always.isChecked() else "y"
        return "n"


# ---- message widgets ---------------------------------------------------------------------
class AutoBrowser(QTextBrowser):
    """Rich-text view that is exactly as tall as its content, so only the outer chat area scrolls."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setOpenExternalLinks(False)
        self.document().setDocumentMargin(0)
        self.document().setDefaultStyleSheet(MD_CSS)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(4)
        self._md = None

    def set_markdown(self, md: str) -> None:
        if md == self._md:
            return
        self._md = md
        self.setHtml(to_html(md))
        self._fit()

    def _fit(self) -> None:
        w = self.viewport().width()
        if w <= 0:
            return
        doc = self.document()
        doc.setTextWidth(w)
        h = math.ceil(doc.size().height()) + 2
        if h != self.height():
            self.setFixedHeight(h)

    def resizeEvent(self, e) -> None:  # noqa: N802
        super().resizeEvent(e)
        self._fit()

    def showEvent(self, e) -> None:  # noqa: N802
        super().showEvent(e)
        self._fit()


class CodeBlock(QFrame):
    """A fenced code block: language header + fully visible, wrapped source (no inner scrolling)."""

    def __init__(self, lang: str, code: str, parent=None):
        super().__init__(parent)
        self.setObjectName("codeBlock")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self.hdr = QLabel(lang or "code")
        self.hdr.setObjectName("codeHdr")
        self.body = QLabel()
        self.body.setObjectName("codeText")
        self.body.setTextFormat(Qt.TextFormat.PlainText)
        self.body.setWordWrap(True)
        self.body.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.body.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        lay.addWidget(self.hdr)
        lay.addWidget(self.body)
        self.set_code(lang, code)

    def set_code(self, lang: str, code: str) -> None:
        self.hdr.setText(lang or "code")
        self.body.setText(code.rstrip("\n"))


class AssistantMessage(QWidget):
    """Markdown reply: prose in QTextBrowsers, code in CodeBlocks, rebuilt in place while streaming."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._lay = QVBoxLayout(self)
        self._lay.setContentsMargins(0, 0, 0, 0)
        self._lay.setSpacing(8)
        self._parts: list[tuple[str, QWidget]] = []
        self.markdown = ""

    def set_markdown(self, md: str) -> None:
        self.markdown = md
        segs = split_blocks(md)
        for i, (kind, lang, content) in enumerate(segs):
            if i < len(self._parts) and self._parts[i][0] == kind:
                w = self._parts[i][1]
            else:
                if i < len(self._parts):
                    for _k, old in self._parts[i:]:
                        self._lay.removeWidget(old)
                        old.deleteLater()
                    del self._parts[i:]
                w = AutoBrowser() if kind == "text" else CodeBlock(lang, content)
                self._lay.addWidget(w)
                self._parts.append((kind, w))
            if kind == "text":
                w.set_markdown(content)  # type: ignore[attr-defined]
            else:
                w.set_code(lang, content)  # type: ignore[attr-defined]
        for _k, old in self._parts[len(segs):]:
            self._lay.removeWidget(old)
            old.deleteLater()
        del self._parts[len(segs):]


class UserBubble(QWidget):
    def __init__(self, text: str, parent=None):
        super().__init__(parent)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        lab = QLabel(text)
        lab.setObjectName("userBubble")
        lab.setWordWrap(True)
        lab.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        f = QFont(lab.font())
        f.setPixelSize(BODY_SIZE_PX)
        lab.setFont(f)
        fm = QFontMetrics(f)
        natural = max((fm.horizontalAdvance(line) for line in text.split("\n")), default=0) + 2 * 16 + 6
        lab.setFixedWidth(max(40, min(USER_BUBBLE_MAX, natural)))
        row.addStretch(1)
        row.addWidget(lab, 0, Qt.AlignmentFlag.AlignTop)
        self.label = lab


class StepsLine(QWidget):
    """Muted, collapsed 'Ran N steps ▸' line; click to see the steps."""

    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self.btn = QPushButton()
        self.btn.setObjectName("stepsBtn")
        self.btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn.setFlat(True)
        self.btn.clicked.connect(self._toggle)
        self.body = QLabel()
        self.body.setObjectName("stepsBody")
        self.body.setWordWrap(True)
        self.body.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.body.setVisible(False)
        lay.addWidget(self.btn, 0, Qt.AlignmentFlag.AlignLeft)
        lay.addWidget(self.body)
        self.lines: list[str] = []
        self._refresh()

    def add_step(self, text: str) -> int:
        self.lines.append(text)
        self._refresh()
        return len(self.lines) - 1

    def update_step(self, idx: int, text: str) -> None:
        if 0 <= idx < len(self.lines):
            self.lines[idx] = text
            self._refresh()

    def _toggle(self) -> None:
        self.body.setVisible(not self.body.isVisible())
        self._refresh()

    def _refresh(self) -> None:
        n = len(self.lines)
        arrow = "▾" if self.body.isVisible() else "▸"
        self.btn.setText(f"Ran {n} step{'s' if n != 1 else ''} {arrow}")
        self.body.setText("\n".join(self.lines))


def _short(args: dict | None, limit: int = 70) -> str:
    if not args:
        return ""
    try:
        s = json.dumps(args, ensure_ascii=False)
    except (TypeError, ValueError):
        s = str(args)
    return s if len(s) <= limit else s[: limit - 1] + "…"


class MessageArea(QWidget):
    """The conversation column. Every path (history, streaming, final) renders via AssistantMessage."""

    changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("chatCol")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.v = QVBoxLayout(self)
        self.v.setContentsMargins(0, 8, 0, 8)
        self.v.setSpacing(16)
        self.v.addStretch(1)
        self._cur: AssistantMessage | None = None       # reply currently being streamed
        self._steps: StepsLine | None = None            # steps line for the current run of tool calls
        self._stream = ""
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(50)
        self._timer.timeout.connect(self._flush)
        self.count = 0   # number of user messages shown

    # -- low level
    def _add(self, w: QWidget) -> None:
        self.v.insertWidget(self.v.count() - 1, w)
        self.changed.emit()

    def is_empty(self) -> bool:
        return self.count == 0

    # -- user / assistant
    def add_user(self, text: str) -> None:
        self._end_turn()
        self.count += 1
        self._add(UserBubble(text))

    def add_assistant_start(self, role: str = "", model: str = "") -> None:
        """A new model call begins; its reply gets a fresh message (created on the first token)."""
        self._finish_stream()
        self._cur = None

    def append_token(self, chunk: str) -> None:
        if self._cur is None:
            self._cur = AssistantMessage()
            self._stream = ""
            self._steps = None
            self._add(self._cur)
        self._stream += chunk
        if not self._timer.isActive():
            self._timer.start()

    def _flush(self) -> None:
        if self._cur is not None:
            self._cur.set_markdown(self._stream)
            self.changed.emit()

    def _finish_stream(self) -> None:
        self._timer.stop()
        self._flush()

    def set_assistant_markdown(self, md: str) -> None:
        """Show a complete reply (replaces the streaming message if one is in progress)."""
        self._timer.stop()
        if not (md or "").strip() and self._cur is None:
            return
        if self._cur is None:
            self._cur = AssistantMessage()
            self._steps = None
            self._add(self._cur)
        self._cur.set_markdown(md)
        self._cur = None
        self._stream = ""
        self.changed.emit()

    def _end_turn(self) -> None:
        self._finish_stream()
        self._cur = None
        self._steps = None

    # -- steps
    def add_step(self, text: str) -> int:
        if self._steps is None:
            self._finish_stream()
            self._cur = None
            self._steps = StepsLine()
            self._add(self._steps)
        return self._steps.add_step(text)

    def update_step(self, idx: int, text: str) -> None:
        if self._steps is not None:
            self._steps.update_step(idx, text)

    def add_tool_line(self, text: str) -> None:
        self.add_step(text)

    def add_plan(self, steps: list[dict[str, str]]) -> None:
        for s in steps:
            self.add_step(f"plan: {s.get('step', '')} – {s.get('status', '')}")

    def add_collapsed_line(self, text: str, details: str = "") -> None:
        sl = StepsLine()
        sl.btn.setText(text)
        sl.lines = [ln for ln in re.sub(r"<[^>]+>", "\n", details).split("\n") if ln.strip()]
        sl.body.setText("\n".join(sl.lines))
        self._add(sl)

    def clear_all(self) -> None:
        self._timer.stop()
        while self.v.count() > 1:
            item = self.v.takeAt(0)
            w = item.widget()
            if w:
                w.setParent(None)
                w.deleteLater()
        self._cur = None
        self._steps = None
        self._stream = ""
        self.count = 0
        self.changed.emit()


class ChatView(QScrollArea):
    """The single scrolling region: a centered column (max 760px) that sticks to the bottom."""

    def __init__(self, area: MessageArea, parent=None):
        super().__init__(parent)
        self.setObjectName("scroll")
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.area = area
        wrap = QWidget()
        wrap.setObjectName("contentWrap")
        row = QHBoxLayout(wrap)
        row.setContentsMargins(24, 0, 24, 0)
        row.addStretch(1)
        area.setMaximumWidth(COLUMN_MAX_WIDTH)
        area.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        row.addWidget(area, 100)
        row.addStretch(1)
        self.setWidget(wrap)
        self._stick = True
        bar = self.verticalScrollBar()
        bar.rangeChanged.connect(self._on_range)
        bar.valueChanged.connect(self._on_value)

    def _on_value(self, v: int) -> None:
        bar = self.verticalScrollBar()
        self._stick = v >= bar.maximum() - 40

    def _on_range(self, _lo: int, hi: int) -> None:
        if self._stick:
            self.verticalScrollBar().setValue(hi)

    def to_bottom(self) -> None:
        self._stick = True
        self.verticalScrollBar().setValue(self.verticalScrollBar().maximum())


class MainWindow(QMainWindow):
    perm_request = Signal(object)   # worker thread -> GUI thread: permission prompt

    def __init__(self, cfg: Config, pool: ClientPool, store: SessionStore, mem: Memory, server: OllamaServer):
        super().__init__()
        self.cfg, self.pool, self.store, self.mem, self.server = cfg, pool, store, mem, server
        self.setWindowTitle(f"Atlas v{__version__}")
        self.setAcceptDrops(True)
        ensure_data_dir()  # also migrates repo data to XDG on first GUI run
        self._agent: ShellAgent | None = None
        self._thread: AgentThread | None = None
        self._step_count = 0
        self._step_idx: dict[int, tuple[int, str]] = {}
        self._wizard: Wizard | None = None
        self.perm_request.connect(self._on_perm_request)
        self._setup_ui()
        self._refresh_sessions()
        self._update_state()

    # ---- UI ------------------------------------------------------------------
    def _setup_ui(self) -> None:
        pal = DEFAULT_PALETTE
        root = QWidget()
        rl = QHBoxLayout(root)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(0)
        self.setCentralWidget(root)

        # sidebar
        side = QWidget()
        side.setObjectName("sidebar")
        side.setFixedWidth(260)
        sl = QVBoxLayout(side)
        sl.setContentsMargins(10, 10, 10, 10)
        sl.setSpacing(4)
        brand = QLabel("Atlas")
        brand.setObjectName("brand")
        sl.addWidget(brand)
        self.new_btn = QPushButton("  New chat")
        self.new_btn.setObjectName("newChat")
        self.new_btn.setIcon(_icon("pen", pal.text, 18))
        self.new_btn.setIconSize(QSize(18, 18))
        self.new_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.new_btn.clicked.connect(self._new_chat)
        sl.addWidget(self.new_btn)
        self.chats = QListWidget()
        self.chats.setObjectName("chats")
        self.chats.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.chats.setFrameShape(QFrame.Shape.NoFrame)
        self.chats.itemSelectionChanged.connect(self._on_pick_session)
        sl.addWidget(self.chats, 1)
        self.gear = QToolButton()
        self.gear.setObjectName("gear")
        self.gear.setIcon(_icon("gear", pal.muted, 22))
        self.gear.setIconSize(QSize(22, 22))
        self.gear.setToolTip("Settings")
        self.gear.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(self.gear)
        menu.addAction("First-run wizard", self._open_wizard)
        menu.addAction("Quit", self.close)
        self.gear.setMenu(menu)
        sl.addWidget(self.gear, 0, Qt.AlignmentFlag.AlignLeft)

        # main pane
        main = QWidget()
        main.setObjectName("mainPane")
        self.main_lay = ml = QVBoxLayout(main)
        ml.setContentsMargins(0, 0, 0, 0)
        ml.setSpacing(0)

        top = QWidget()
        top.setObjectName("topBar")
        tl = QHBoxLayout(top)
        tl.setContentsMargins(12, 8, 12, 4)
        self.role_box = QComboBox()
        self.role_box.setObjectName("roleBox")
        self.role_box.setCursor(Qt.CursorShape.PointingHandCursor)
        for r in [r for r in ("fast", "worker", "reasoning", "deep", "heavy") if self.cfg.has_role(r)]:
            self.role_box.addItem(r)
        self.role_box.currentTextChanged.connect(self._switch_role)
        self.status_lbl = QLabel("")
        self.status_lbl.setObjectName("statusDot")
        self.status_lbl.setVisible(False)   # shown only while a run is active
        tl.addWidget(self.role_box)
        tl.addStretch(1)
        tl.addWidget(self.status_lbl)

        self.msg_area = MessageArea()
        self.chat = ChatView(self.msg_area)
        self.msg_area.changed.connect(lambda: None)

        self.placeholder = QLabel("What can I help with?")
        self.placeholder.setObjectName("chatTitle")
        self.placeholder.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter)

        # composer: one rounded pill, + on the left, round send button on the right
        comp = QWidget()
        comp.setObjectName("composer")
        cl = QHBoxLayout(comp)
        cl.setContentsMargins(24, 10, 24, 18)
        self.pill = QFrame()
        self.pill.setObjectName("inputWrap")
        self.pill.setMaximumWidth(COLUMN_MAX_WIDTH)
        self.pill.setFixedHeight(52)
        iw = QHBoxLayout(self.pill)
        iw.setContentsMargins(9, 9, 9, 9)
        iw.setSpacing(6)
        self.attach_btn = QPushButton()
        self.attach_btn.setObjectName("attachBtn")
        self.attach_btn.setIcon(_icon("plus", pal.text, 22))
        self.attach_btn.setIconSize(QSize(22, 22))
        self.attach_btn.setFixedSize(34, 34)
        self.attach_btn.setToolTip("Attach files")
        self.attach_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.attach_btn.clicked.connect(self._attach)
        self.prompt = QTextEdit()
        self.prompt.setObjectName("prompt")
        self.prompt.setFrameShape(QFrame.Shape.NoFrame)
        self.prompt.setAcceptRichText(False)
        self.prompt.setPlaceholderText("Message Atlas")
        self.prompt.document().setDocumentMargin(5)
        self.prompt.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.prompt.installEventFilter(self)
        self.prompt.setFixedHeight(34)
        self.prompt.document().documentLayout().documentSizeChanged.connect(lambda _s: self._auto_grow())
        self.send_btn = QPushButton()
        self.send_btn.setObjectName("sendBtn")
        self.send_btn.setFixedSize(34, 34)
        self.send_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.send_btn.setIconSize(QSize(20, 20))
        self._icon_send = _icon("up", pal.send_fg, 20)
        self._icon_stop = _icon("stop", pal.send_fg, 20)
        self.send_btn.setIcon(self._icon_send)
        self.send_btn.clicked.connect(self._send)
        iw.addWidget(self.attach_btn, 0, Qt.AlignmentFlag.AlignBottom)
        iw.addWidget(self.prompt, 1)
        iw.addWidget(self.send_btn, 0, Qt.AlignmentFlag.AlignBottom)
        cl.addStretch(1)
        cl.addWidget(self.pill, 100)
        cl.addStretch(1)
        self.comp = comp

        # vertical order: top, spacer, title, chat, composer, spacer (see _update_state)
        ml.addWidget(top)
        ml.addStretch(0)
        ml.addWidget(self.placeholder)
        ml.addWidget(self.chat, 1)
        ml.addWidget(comp)
        ml.addStretch(0)

        rl.addWidget(side)
        rl.addWidget(main, 1)
        self.setMinimumSize(QSize(900, 600))
        self.resize(1100, 720)

        self.setStyleSheet(build_qss(DEFAULT_PALETTE))
        icon_path = Path(__file__).resolve().parents[2] / "share" / "icons" / "atlas.png"
        if icon_path.exists():
            self.setWindowIcon(QIcon(str(icon_path)))

    def _auto_grow(self) -> None:
        doc_h = int(self.prompt.document().size().height()) + 1
        h = max(34, min(182, doc_h))
        self.prompt.setFixedHeight(h)
        self.pill.setFixedHeight(h + 18)   # 52px for one line, 200px max

    def _update_state(self) -> None:
        """Empty chat: title + input centered. Otherwise: chat column with the input at the bottom."""
        empty = self.msg_area.is_empty()
        self.placeholder.setVisible(empty)
        self.chat.setVisible(not empty)
        # layout items: 0 top bar, 1 spacer, 2 title, 3 chat, 4 composer, 5 spacer
        self.main_lay.setStretch(1, 1 if empty else 0)
        self.main_lay.setStretch(3, 0 if empty else 1)
        self.main_lay.setStretch(5, 1 if empty else 0)
        self.placeholder.setContentsMargins(0, 0, 0, 14 if empty else 0)
        if not empty:
            self.chat.to_bottom()

    # ---- sessions -------------------------------------------------------------
    @staticmethod
    def _clean_title(text: str) -> str:
        text = text.split("\n\n[Files added:")[0]
        text = " ".join((text or "").split())
        return (text[:60] + "…") if len(text) > 60 else text

    def _session_title(self, s: dict) -> str:
        t = self._clean_title(s.get("title") or "")
        if t:
            return t
        for m in self.store.messages(s["id"]):
            if m.get("role") == "user" and not str(m.get("content", "")).startswith("[auto-check]"):
                t = self._clean_title(str(m.get("content", "")))
                if t:
                    return t
        return "New chat"

    def _refresh_sessions(self) -> None:
        current = self._agent.sid if self._agent else None
        self.chats.blockSignals(True)
        self.chats.clear()
        for s in self.store.recent(50):
            if not s.get("n"):
                continue      # empty sessions are not listed
            it = QListWidgetItem(self._session_title(s))
            it.setData(Qt.ItemDataRole.UserRole, s["id"])
            self.chats.addItem(it)
            if s["id"] == current:
                self.chats.setCurrentItem(it)
        self.chats.blockSignals(False)

    def _running(self) -> bool:
        return bool(self._thread and self._thread.isRunning())

    def _new_chat(self) -> None:
        if self._running():
            return
        if not (self._agent and not self._agent.messages):
            self._ensure_agent(new_session=True)   # keep an untouched empty session instead of piling up more
        self.msg_area.clear_all()
        self.chats.blockSignals(True)
        self.chats.clearSelection()
        self.chats.setCurrentItem(None)
        self.chats.blockSignals(False)
        self._update_state()
        self.prompt.setFocus()

    def _on_pick_session(self) -> None:
        items = self.chats.selectedItems()
        if not items or self._running():
            return
        sid = int(items[0].data(Qt.ItemDataRole.UserRole))
        if self._agent and self._agent.sid == sid:
            return
        self._ensure_agent(use_session=sid)
        self._render_history()

    # ---- agent wiring ---------------------------------------------------------
    def _ask(self, kind: str, title: str, preview: str) -> str:
        """Permission prompt. Called from the agent thread; the dialog must run on the GUI thread."""
        if threading.current_thread() is threading.main_thread():
            dlg = PermissionDialog(kind, title, preview, self)
            dlg.exec()
            return dlg.result_code()
        req = {"args": (kind, title, preview), "event": threading.Event(), "answer": "n"}
        self.perm_request.emit(req)
        req["event"].wait()
        return req["answer"]

    def _on_perm_request(self, req: dict) -> None:
        try:
            dlg = PermissionDialog(*req["args"], self)
            dlg.exec()
            req["answer"] = dlg.result_code()
        finally:
            req["event"].set()

    def _ensure_agent(self, *, new_session: bool = False, use_session: int | None = None) -> None:
        if not self.server.running():
            try:
                self.server.start()
            except Exception as e:  # noqa: BLE001
                QMessageBox.critical(self, "Ollama", str(e))
                return
        if new_session or not self._agent:
            self._agent = ShellAgent(self.cfg, self.pool, self.store, Path.cwd(),
                                     session_id=None if new_session else use_session,
                                     ask=self._ask, auto=False)
        elif use_session is not None and use_session != self._agent.sid:
            self._agent = ShellAgent(self.cfg, self.pool, self.store, Path.cwd(),
                                     session_id=use_session, ask=self._ask, auto=False)
        self.role_box.blockSignals(True)
        self.role_box.setCurrentText(self._agent.role)
        self.role_box.blockSignals(False)

    def _render_history(self) -> None:
        if not self._agent:
            return
        self.msg_area.clear_all()
        for m in self._agent.messages:
            role = m.get("role")
            content = m.get("content") or ""
            if role == "user":
                if content.startswith("[auto-check]"):
                    continue
                self.msg_area.add_user(content.split("\n\n[Files added:")[0])
            elif role == "assistant":
                if content.strip():
                    self.msg_area.set_assistant_markdown(content)
                for call in m.get("tool_calls") or []:
                    fn = call.get("function", {})
                    args = fn.get("arguments")
                    if isinstance(args, str):
                        try:
                            args = json.loads(args)
                        except json.JSONDecodeError:
                            args = {}
                    self.msg_area.add_step(f"{fn.get('name', 'tool')} {_short(args)}".strip())
        self._update_state()

    def _switch_role(self, role: str) -> None:
        if not self._agent:
            return
        try:
            self._agent.set_role(role)
        except KeyError as e:
            QMessageBox.warning(self, "Model not configured", str(e))

    # ---- actions --------------------------------------------------------------
    def _set_running(self, running: bool, text: str = "") -> None:
        self.send_btn.setIcon(self._icon_stop if running else self._icon_send)
        self.attach_btn.setEnabled(not running)
        if text:
            self.status_lbl.setText(text)
        self.status_lbl.setVisible(running)

    def _send(self) -> None:
        text = (self.prompt.toPlainText() or "").rstrip()
        if self._running():
            self._stop()
            return
        if not text:
            return
        self._ensure_agent()
        if not self._agent:
            return
        self.msg_area.add_user(text)
        self.prompt.clear()
        self._update_state()
        self.chat.to_bottom()
        self._set_running(True, "running…")
        self._step_count = 0
        self._step_idx.clear()
        th = AgentThread(self._agent, text, until_done=False, max_steps=self.cfg.max_tool_steps)
        self._thread = th
        th.token.connect(self.msg_area.append_token)
        th.model.connect(self.msg_area.add_assistant_start)
        th.tool_start.connect(self._on_tool_start)
        th.tool_end.connect(self._on_tool_end)
        th.finished_result.connect(self._on_finished)
        th.failed.connect(self._on_failed)
        th.start()

    def _on_tool_start(self, s: int, name: str, args: dict) -> None:
        self._step_count = s
        label = f"{name} {_short(args)}".strip()
        self._step_idx[s] = (self.msg_area.add_step(label), label)

    def _on_tool_end(self, s: int, _name: str, _result: str, secs: float) -> None:
        if s in self._step_idx:
            idx, label = self._step_idx[s]
            self.msg_area.update_step(idx, f"{label}  ·  {secs:.1f}s")

    def _on_failed(self, err: str) -> None:
        self._set_running(False)
        QMessageBox.critical(self, "Error", err)

    def _on_finished(self, res: RunResult) -> None:
        self.status_lbl.setText(res.status)
        self._set_running(False)
        if res.final:
            self.msg_area.set_assistant_markdown(res.final)
        else:
            self.msg_area._finish_stream()
        self._refresh_sessions()

    def _stop(self) -> None:
        if self._agent:
            self._agent.cancel()
        self.status_lbl.setText("stopping…")

    def _attach(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(self, "Attach files")
        if not files:
            return
        self._ensure_agent()
        if self._agent:
            self._agent.add_paths([Path(f) for f in files])
            names = ", ".join(Path(f).name for f in files)
            self.prompt.setPlainText((self.prompt.toPlainText() + f" [{names}]").strip())

    # ---- DnD ------------------------------------------------------------------
    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:
        paths = [Path(u.toLocalFile()) for u in event.mimeData().urls() if u.isLocalFile()]
        if paths:
            self._ensure_agent()
            if self._agent:
                self._agent.add_paths(paths)
                self.prompt.setPlainText((self.prompt.toPlainText() + f" [{', '.join(p.name for p in paths)}]").strip())
        super().dropEvent(event)

    # ---- wizard ---------------------------------------------------------------
    def _open_wizard(self) -> None:
        hw = detect_hardware()
        wiz = Wizard(hw, self.server, self)
        wiz.setWindowFlag(Qt.WindowType.Window, True)
        wiz.finished.connect(lambda _hw: None)
        self._wizard = wiz
        wiz.show()

    # ---- key handling ---------------------------------------------------------
    def eventFilter(self, obj, event):
        if obj is self.prompt and isinstance(event, QKeyEvent):
            if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not (event.modifiers() & Qt.KeyboardModifier.ShiftModifier):
                self._send()
                return True
        return super().eventFilter(obj, event)

    # ---- shutdown -------------------------------------------------------------
    def closeEvent(self, event: QCloseEvent) -> None:
        try:
            if self._thread and self._thread.isRunning():
                self._stop()
                self._thread.wait(5000)
        finally:
            super().closeEvent(event)


def run_gui(profile: str | None = None) -> None:
    # GUI mode toggles XDG data dir relocation and user config
    os.environ.setdefault("ATLAS_GUI", "1")
    ensure_data_dir()
    cfg = load_config(profile)
    pool = ClientPool(cfg)
    mem = Memory(cfg.db_path)
    store = SessionStore(cfg.db_path)
    server = OllamaServer(host=cfg.ollama_host)
    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setStyle("Fusion")
    win = MainWindow(cfg, pool, store, mem, server)
    win.show()
    app.exec()
