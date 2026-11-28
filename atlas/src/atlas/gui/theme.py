"""Theme palette and CSS builders for the Atlas GUI. All colors and fonts live here."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Palette:
    sidebar_bg: str = "#171717"
    main_bg: str = "#212121"
    user_bubble: str = "#2f2f2f"
    input_bg: str = "#2f2f2f"
    hover: str = "#2a2a2a"
    border: str = "#3a3a3a"
    text: str = "#ececec"
    muted: str = "#9b9b9b"
    send_bg: str = "#ffffff"     # white circle
    send_fg: str = "#171717"     # dark arrow
    code_bg: str = "#0d0d0d"
    code_hdr: str = "#2f2f2f"


DEFAULT_PALETTE = Palette()

# Inter if installed (Fedora: `sudo dnf install rsms-inter-fonts`), otherwise the system sans.
SANS_FAMILIES = ["Inter", "Cantarell", "Noto Sans", "DejaVu Sans"]
MONO_FAMILIES = ["JetBrains Mono", "Fira Code", "Source Code Pro", "DejaVu Sans Mono", "monospace"]
BODY_SIZE_PX = 15
CODE_SIZE_PX = 13
TITLE_SIZE_PX = 26
COLUMN_MAX_WIDTH = 760


def _fam(names: list[str]) -> str:
    return ", ".join(f'"{n}"' if " " in n else n for n in names)


SANS_CSS = _fam(SANS_FAMILIES) + ", sans-serif"
MONO_CSS = _fam(MONO_FAMILIES)


def build_qss(p: Palette = DEFAULT_PALETTE) -> str:
    return f"""
* {{ font-family: {SANS_CSS}; font-size: {BODY_SIZE_PX}px; }}
QWidget {{ background: transparent; color: {p.text}; }}
QMainWindow, QDialog {{ background: {p.main_bg}; }}
QToolTip {{ background: {p.user_bubble}; color: {p.text}; border: 1px solid {p.border}; padding: 4px 6px; }}

/* Layout panes */
#mainPane, #scroll, #contentWrap, #chatCol {{ background: {p.main_bg}; }}
#scroll {{ border: none; }}
#scroll > QWidget > QWidget {{ background: {p.main_bg}; }}

/* Sidebar */
#sidebar {{ background: {p.sidebar_bg}; }}
#brand {{ font-size: 16px; font-weight: 600; color: {p.text}; padding: 6px 10px 10px; background: transparent; }}
#brandSub {{ color: {p.muted}; font-size: 14px; background: transparent; }}
QPushButton#newChat {{
    background: transparent; color: {p.text}; border: none; border-radius: 8px;
    padding: 9px 10px; text-align: left;
}}
QPushButton#newChat:hover {{ background: {p.hover}; }}
QListWidget#chats {{ background: transparent; border: none; outline: none; }}
QListWidget#chats::item {{ padding: 8px 10px; border-radius: 8px; color: {p.text}; margin: 1px 0; }}
QListWidget#chats::item:hover {{ background: {p.hover}; }}
QListWidget#chats::item:selected {{ background: {p.user_bubble}; color: {p.text}; }}
QToolButton#gear {{ background: transparent; color: {p.muted}; border: none; border-radius: 8px; padding: 6px 10px; font-size: 18px; }}
QToolButton#gear:hover {{ background: {p.hover}; color: {p.text}; }}
QToolButton#gear::menu-indicator {{ image: none; width: 0px; }}
QMenu {{ background: {p.user_bubble}; color: {p.text}; border: 1px solid {p.border}; border-radius: 8px; padding: 4px; }}
QMenu::item {{ padding: 7px 18px; border-radius: 6px; background: transparent; }}
QMenu::item:selected {{ background: {p.border}; }}

/* Top strip */
#topBar {{ background: {p.main_bg}; }}
QComboBox#roleBox {{ background: transparent; border: none; border-radius: 8px; color: {p.muted}; padding: 6px 10px; min-width: 90px; }}
QComboBox#roleBox:hover {{ background: {p.hover}; color: {p.text}; }}
QComboBox#roleBox::drop-down {{ border: none; width: 16px; }}
QComboBox#roleBox QAbstractItemView {{ background: {p.user_bubble}; color: {p.text}; border: 1px solid {p.border};
    selection-background-color: {p.border}; outline: none; padding: 4px; }}
#statusDot {{ font-size: 13px; color: {p.muted}; padding-right: 10px; }}

/* Messages */
#userBubble {{ background: {p.user_bubble}; color: {p.text}; border-radius: 18px; padding: 10px 16px; }}
QTextBrowser {{ background: transparent; color: {p.text}; border: none; padding: 0; }}
QPushButton#stepsBtn {{ background: transparent; color: {p.muted}; border: none; text-align: left; padding: 2px 0; font-size: 13px; }}
QPushButton#stepsBtn:hover {{ color: {p.text}; }}
#stepsBody {{ color: {p.muted}; font-size: 12px; font-family: {MONO_CSS}; padding: 2px 0 4px 12px; }}
#toolLine {{ color: {p.muted}; font-size: 13px; padding: 2px 0; }}
#codeBlock {{ background: {p.code_bg}; border: 1px solid {p.border}; border-radius: 10px; }}
#codeHdr {{ background: {p.code_hdr}; color: {p.muted}; font-size: 12px; padding: 6px 14px; border: none;
    border-top-left-radius: 9px; border-top-right-radius: 9px; }}
#codeText {{ background: transparent; color: #e6e6e6; font-family: {MONO_CSS}; font-size: {CODE_SIZE_PX}px; padding: 10px 14px; }}

/* Composer pill */
#composer {{ background: transparent; }}
#chatTitle {{ font-size: {TITLE_SIZE_PX}px; font-weight: 500; color: {p.text}; background: transparent; }}
#inputWrap {{ background: {p.input_bg}; border: 1px solid {p.border}; border-radius: 26px; }}
QTextEdit#prompt {{ background: transparent; border: none; color: {p.text}; selection-background-color: {p.border}; }}
QPushButton#attachBtn {{ background: transparent; color: {p.muted}; border: none; border-radius: 17px; }}
QPushButton#attachBtn:hover {{ background: {p.border}; }}
QPushButton#sendBtn {{ background: {p.send_bg}; border: none; border-radius: 17px; }}
QPushButton#sendBtn:hover {{ background: #dcdcdc; }}
QPushButton#sendBtn:disabled {{ background: {p.border}; }}

/* Wizard */
#wizardCard {{ background: {p.sidebar_bg}; border: 1px solid {p.border}; border-radius: 16px; }}
#wizard {{ background: {p.main_bg}; }}
QProgressBar {{ background: {p.code_bg}; border: 1px solid {p.border}; border-radius: 6px; height: 14px; text-align: center; color: {p.text}; font-size: 11px; }}
QProgressBar::chunk {{ background: {p.border}; border-radius: 5px; }}
QCheckBox {{ spacing: 8px; }}
QCheckBox::indicator {{ width: 16px; height: 16px; border-radius: 4px; border: 1px solid {p.border}; background: {p.code_bg}; }}
QCheckBox::indicator:checked {{ background: {p.text}; border-color: {p.text}; }}
QPushButton#primary {{ background: {p.text}; color: {p.sidebar_bg}; border: none; border-radius: 8px; padding: 10px 22px; font-weight: 600; font-size: 14px; }}
QPushButton#primary:hover {{ background: #d4d4d4; }}
QPushButton#primary:disabled {{ background: {p.border}; color: #666; }}
QPushButton#secondary {{ background: transparent; color: {p.text}; border: 1px solid {p.border}; border-radius: 8px; padding: 10px 22px; }}
QPushButton#secondary:hover {{ background: {p.hover}; }}
QMessageBox QPushButton {{ background: {p.user_bubble}; color: {p.text}; border: 1px solid {p.border}; border-radius: 8px; padding: 6px 18px; min-width: 60px; }}
QMessageBox QPushButton:hover {{ background: {p.border}; }}

/* Permission preview */
#permPreview {{ background: {p.code_bg}; border: 1px solid {p.border}; border-radius: 8px; color: {p.text}; font-family: {MONO_CSS}; font-size: 12px; padding: 8px; }}

/* Scrollbars (thin) */
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 0; }}
QScrollBar::handle:vertical {{ background: {p.border}; border-radius: 5px; min-height: 30px; }}
QScrollBar::handle:vertical:hover {{ background: #4a4a4a; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
QScrollBar:horizontal {{ height: 0px; }}
"""


def build_md_css(p: Palette = DEFAULT_PALETTE) -> str:
    """Default stylesheet for assistant text (QTextDocument rich-text subset)."""
    return f"""
body {{ color: {p.text}; }}
p {{ margin-top: 4px; margin-bottom: 8px; line-height: 150%; }}
h1 {{ color: #ffffff; font-size: 22px; font-weight: 600; margin-top: 14px; margin-bottom: 6px; }}
h2 {{ color: #ffffff; font-size: 19px; font-weight: 600; margin-top: 12px; margin-bottom: 6px; }}
h3, h4 {{ color: #ffffff; font-size: 16px; font-weight: 600; margin-top: 10px; margin-bottom: 4px; }}
code {{ background: {p.code_bg}; color: #e6e6e6; font-family: {MONO_CSS}; font-size: {CODE_SIZE_PX}px; }}
a {{ color: {p.text}; }}
ul, ol {{ margin-top: 4px; margin-bottom: 8px; }}
li {{ margin-top: 3px; margin-bottom: 3px; }}
blockquote {{ color: {p.muted}; }}
td, th {{ padding: 5px 10px; }}
"""
