"""Desktop GUI: first-run wizard + ChatGPT-style agent chat. Launch with `atlas gui`."""

from __future__ import annotations


def run_gui() -> None:
    from .app import main
    main()
