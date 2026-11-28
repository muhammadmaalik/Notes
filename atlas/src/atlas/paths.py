"""Where Atlas keeps its data and user config.

Dev (`uv run atlas` in the repo): data stays in the checkout's data/ folder, same as before.
GUI / packaged app (`ATLAS_GUI=1` or `ATLAS_HOME` or `ATLAS_DATA`):
  data    -> $ATLAS_DATA or ~/.local/share/atlas
  config  -> ~/.config/atlas  (settings, profile.yaml, <profile>.local.yaml)
If the GUI finds an existing repo database and the XDG data dir is empty, it is copied over once.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from .config import REPO_ROOT

KNOWN_REPO_DATA = (
    Path.home() / "Desktop/Notes/Notes/atlas/data",
    Path.home() / "Desktop/Notes/atlas/data",
    REPO_ROOT / "data",
)


def gui_mode() -> bool:
    return bool(os.environ.get("ATLAS_GUI") or os.environ.get("ATLAS_HOME") or os.environ.get("ATLAS_DATA"))


def user_config_dir() -> Path:
    if os.environ.get("ATLAS_USER_CONFIG"):
        return Path(os.path.expanduser(os.environ["ATLAS_USER_CONFIG"]))
    xdg = os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))
    return Path(xdg) / "atlas"


def default_data_dir() -> Path:
    if os.environ.get("ATLAS_DATA"):
        return Path(os.path.expanduser(os.environ["ATLAS_DATA"]))
    xdg = os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local/share"))
    return Path(xdg) / "atlas"


def repo_data_to_migrate() -> Path | None:
    """An existing Atlas checkout with a database, if the XDG dir doesn't have one yet."""
    dest = default_data_dir() / "atlas.db"
    if dest.exists():
        return None
    seen = set()
    for p in KNOWN_REPO_DATA:
        try:
            p = p.resolve()
        except OSError:
            continue
        if p in seen:
            continue
        seen.add(p)
        if (p / "atlas.db").is_file():
            return p
    return None


def migrate_repo_data(src: Path, dest: Path) -> Path:
    """Copy src (a data/ folder) into dest. Existing dest files are not overwritten."""
    dest.mkdir(parents=True, exist_ok=True)
    for item in src.iterdir():
        target = dest / item.name
        if target.exists():
            continue
        if item.is_dir():
            shutil.copytree(item, target, symlinks=True, dirs_exist_ok=True)
        else:
            shutil.copy2(item, target)
    (dest / ".migrated_from").write_text(str(src) + "\n")
    return dest


def ensure_data_dir() -> Path:
    """Resolve the data dir, migrating a repo database into it when running the GUI."""
    dest = default_data_dir()
    dest.mkdir(parents=True, exist_ok=True)
    src = repo_data_to_migrate()
    if src is not None and gui_mode():
        migrate_repo_data(src, dest)
    for sub in ("reports", "workspace", "sandbox", "sessions", "ollama"):
        (dest / sub).mkdir(exist_ok=True)
    return dest


def relocate_data_path(p: str, data_root: Path) -> Path:
    """Turn a config path like data/atlas.db into data_root/atlas.db. Absolute paths are left alone."""
    path = Path(os.path.expandvars(os.path.expanduser(p)))
    if path.is_absolute():
        return path
    parts = path.parts
    if parts and parts[0] == "data":
        path = Path(*parts[1:]) if len(parts) > 1 else Path(".")
    return data_root / path


def settings_path() -> Path:
    return user_config_dir() / "settings.yaml"


def load_settings() -> dict:
    import yaml
    p = settings_path()
    if not p.exists():
        return {}
    return yaml.safe_load(p.read_text()) or {}


def save_settings(data: dict) -> None:
    import yaml
    p = settings_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True))
