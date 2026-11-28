"""Tab completion: slash commands, model roles, and paths after /add or @."""

from __future__ import annotations

from prompt_toolkit.completion import Completer, Completion, PathCompleter
from prompt_toolkit.document import Document


class ShellCompleter(Completer):
    def __init__(self, ui):
        self.ui = ui
        self.paths = PathCompleter(expanduser=True)

    def get_completions(self, document, complete_event):
        text = document.text_before_cursor
        from .ui import SLASH
        if text.startswith("/") and " " not in text:
            for cmd in SLASH:
                if cmd.startswith(text):
                    yield Completion(cmd, start_position=-len(text))
            return
        if text.startswith("/model "):
            word = text[len("/model "):]
            for role in [*self.ui.cfg.models, *self.ui.cfg.disabled]:
                if role != "embed" and role.startswith(word):
                    yield Completion(role, start_position=-len(word))
            return
        word = text.split(" ")[-1]
        if text.startswith("/add ") or word.startswith(("@", "~/", "./", "/")):
            frag = word[1:] if word.startswith("@") else word
            yield from self.paths.get_completions(Document(frag, len(frag)), complete_event)
