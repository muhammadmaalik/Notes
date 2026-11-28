"""Dark theme for the Atlas desktop app."""

QSS = """
* { font-family: "Cantarell", "Noto Sans", "IBM Plex Sans", "Segoe UI", sans-serif; font-size: 14px; }
QMainWindow, QDialog, QWidget { background: #161618; color: #e8e8ea; }
QLabel { color: #e8e8ea; }

/* sidebar */
#sidebar { background: #101012; border-right: 1px solid #2a2a2e; }
#brand { font-size: 18px; font-weight: 600; color: #3db88a; padding: 4px 0; }
#brandSub { color: #8b8b90; font-size: 11px; }
QPushButton#newChat {
    background: #3db88a; color: #0e1210; border: none; border-radius: 8px;
    padding: 8px 12px; font-weight: 600;
}
QPushButton#newChat:hover { background: #4cc898; }
QListWidget#chats {
    background: transparent; border: none; outline: none; padding: 4px;
}
QListWidget#chats::item {
    padding: 10px 10px; border-radius: 8px; color: #c8c8cc; margin: 1px 4px;
}
QListWidget#chats::item:selected { background: #1e2a26; color: #e8e8ea; }
QListWidget#chats::item:hover { background: #1a1a1e; }

/* top bar */
#topBar { background: #161618; border-bottom: 1px solid #2a2a2e; }
QComboBox {
    background: #1c1c1f; border: 1px solid #2a2a2e; border-radius: 8px;
    padding: 6px 10px; color: #e8e8ea; min-width: 180px;
}
QComboBox::drop-down { border: none; width: 20px; }
QComboBox QAbstractItemView { background: #1c1c1f; color: #e8e8ea; selection-background-color: #1e2a26; }
#statusDot { font-size: 11px; color: #8b8b90; }
QPushButton#stopBtn {
    background: #3a2020; color: #ff8a8a; border: 1px solid #5a3030;
    border-radius: 8px; padding: 6px 14px; font-weight: 600;
}
QPushButton#stopBtn:hover { background: #4a2828; }
QPushButton#stopBtn:disabled { background: #1c1c1f; color: #555; border-color: #2a2a2e; }

/* messages */
#scroll { background: #161618; border: none; }
#scroll > QWidget > QWidget { background: #161618; }
#userBubble {
    background: #1e3d32; color: #e8e8ea; border-radius: 14px;
    padding: 10px 14px;
}
QTextBrowser {
    background: transparent; color: #e8e8ea; border: none; padding: 0;
}
#toolLine { color: #8b8b90; font-size: 12px; padding: 2px 0; }
#planBox { background: #1a1a1e; border: 1px solid #2a2a2e; border-radius: 10px; padding: 8px 10px; }
#fileChip {
    background: #1c1c1f; border: 1px solid #2a2a2e; border-radius: 8px;
    padding: 4px 8px; color: #c8c8cc; font-size: 12px;
}

/* composer */
#composer { background: #161618; border-top: 1px solid #2a2a2e; }
#inputWrap {
    background: #1c1c1f; border: 1px solid #2a2a2e; border-radius: 14px;
}
#inputWrap:focus-within { border: 1px solid #3db88a; }
QTextEdit#prompt {
    background: transparent; border: none; color: #e8e8ea; padding: 8px;
    selection-background-color: #1e3d32;
}
QPushButton#sendBtn {
    background: #3db88a; color: #0e1210; border: none; border-radius: 8px;
    padding: 8px 16px; font-weight: 600; min-width: 72px;
}
QPushButton#sendBtn:hover { background: #4cc898; }
QPushButton#sendBtn:disabled { background: #2a2a2e; color: #666; }
QPushButton#attachBtn {
    background: transparent; color: #8b8b90; border: none; border-radius: 8px; padding: 6px 10px;
}
QPushButton#attachBtn:hover { background: #1c1c1f; color: #e8e8ea; }

/* wizard */
#wizardCard {
    background: #1c1c1f; border: 1px solid #2a2a2e; border-radius: 16px;
}
QProgressBar {
    background: #101012; border: 1px solid #2a2a2e; border-radius: 6px; height: 14px; text-align: center;
    color: #e8e8ea; font-size: 11px;
}
QProgressBar::chunk { background: #3db88a; border-radius: 5px; }
QCheckBox { spacing: 8px; }
QCheckBox::indicator { width: 16px; height: 16px; border-radius: 4px; border: 1px solid #4a4a50; background: #101012; }
QCheckBox::indicator:checked { background: #3db88a; border-color: #3db88a; }
QPushButton#primary {
    background: #3db88a; color: #0e1210; border: none; border-radius: 8px;
    padding: 10px 22px; font-weight: 600; font-size: 14px;
}
QPushButton#primary:hover { background: #4cc898; }
QPushButton#primary:disabled { background: #2a2a2e; color: #666; }
QPushButton#secondary {
    background: transparent; color: #c8c8cc; border: 1px solid #2a2a2e;
    border-radius: 8px; padding: 10px 22px;
}
QPushButton#secondary:hover { background: #1c1c1f; }

/* permission dialog */
#permPreview {
    background: #101012; border: 1px solid #2a2a2e; border-radius: 8px;
    color: #d0d0d4; font-family: "JetBrains Mono", "Fira Code", "Source Code Pro", monospace;
    font-size: 12px; padding: 8px;
}
"""

MD_CSS = """
body { color: #e8e8ea; font-size: 14.5px; }
p { margin: 0.45em 0; }
h1,h2,h3,h4 { color: #f2f2f4; margin: 0.8em 0 0.35em; }
code { background: #101012; color: #d4f0e4; padding: 1px 5px; border-radius: 4px;
       font-family: "JetBrains Mono", "Fira Code", "Source Code Pro", monospace; font-size: 13px; }
pre.code, pre { background: #101012; border: 1px solid #2a2a2e; border-radius: 8px;
        padding: 10px 12px; color: #d4f0e4;
        font-family: "JetBrains Mono", "Fira Code", "Source Code Pro", monospace; font-size: 12.5px; }
a { color: #3db88a; }
ul, ol { margin: 0.3em 0 0.3em 1.2em; }
li { margin: 0.15em 0; }
blockquote { border-left: 3px solid #3db88a; margin: 0.5em 0; padding: 0.1em 0.8em; color: #b8b8bc; }
table { border-collapse: collapse; }
td, th { border: 1px solid #2a2a2e; padding: 4px 8px; }
"""
