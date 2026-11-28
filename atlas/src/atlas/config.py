"""Load a YAML profile (laptop / homepc / your own) plus optional <profile>.local.yaml overrides."""

from __future__ import annotations

import copy
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = Path(os.environ.get("ATLAS_CONFIG_DIR", REPO_ROOT / "configs"))
ROLES = ("fast", "worker", "reasoning", "deep", "heavy", "heavy_coder", "embed")

DEFAULT_MEMORY = {"enabled": True, "extract": True, "top_k": 6, "min_similarity": 0.35, "history_turns": 10}
DEFAULT_RESEARCH = {"subqueries": 5, "results_per_query": 5, "max_sources": 8, "max_chars_per_source": 6000,
                    "parallel": 2, "think": "medium", "num_ctx": 32768, "formats": ["md"]}
DEFAULT_SHELL = {
    "worker_role": "worker",        # main model for the agent shell (falls back to reasoning if not configured)
    "max_steps": 200,               # tool steps per goal before asking to continue (--until-done ignores it)
    "escalate_after": 3,            # consecutive failed steps before switching to the deep model
    "escalate_steps": 6,            # how many steps deep keeps the wheel before handing back
    "compact_at": 0.70,             # compact old turns when the prompt reaches this share of num_ctx
    "keep_recent": 8,               # messages kept verbatim when compacting
    "tool_output_chars": 6000,      # longer tool output is cut (head + tail) and the agent pages with offsets
    "command_timeout_s": 120,
    "max_nudges": 3,                # times Atlas is told "your plan still has open items" before it may stop
    "tool_mode": "auto",            # auto | native | json   (json = tool calls parsed from text)
    "sandbox": "data/sandbox",      # copies of binaries/archives for reverse engineering live here
    "sessions_dir": "data/sessions",  # per-session scratchpad notes
    "copy_max_mb": 512,
    "index_max_files": 4000,
    "embed_max_mb": 8,              # how much dropped text gets embedded for semantic search
    "chunk_chars": 1500,
    "exec_sandbox": "auto",         # auto | bwrap | off   (bwrap: read-only /, writable cwd+sandbox, no network)
    "web_tools": False,             # true = also give the shell web_search/fetch_url (queries leave the PC)
}


@dataclass
class Config:
    profile: str
    ollama_host: str
    timeout_s: float
    keep_alive: str
    models: dict[str, str]
    hosts: dict[str, str]
    model_options: dict[str, dict[str, Any]]
    llm_classify: bool
    long_prompt_chars: int
    db_path: Path
    workspace: Path
    reports_dir: Path
    profile_path: Path
    max_tool_steps: int
    system_prompt: str
    memory: dict[str, Any] = field(default_factory=lambda: dict(DEFAULT_MEMORY))
    research: dict[str, Any] = field(default_factory=lambda: dict(DEFAULT_RESEARCH))
    deep_unload_fast: bool = False
    voice_enabled: bool = False
    shell: dict[str, Any] = field(default_factory=lambda: dict(DEFAULT_SHELL))
    fallbacks: dict[str, str] = field(default_factory=dict)    # role -> model used if the main tag isn't pulled
    optional: set[str] = field(default_factory=set)            # roles that are fine to be missing (doctor)
    disabled: dict[str, str] = field(default_factory=dict)     # role -> reason it is switched off here
    raw: dict[str, Any] = field(default_factory=dict)

    def model_for(self, role: str) -> str:
        if role == "deep" and "deep" not in self.models:
            role = "reasoning"
        if role not in self.models and role in self.disabled:
            raise KeyError(f"Role '{role}' is disabled in profile '{self.profile}': {self.disabled[role]}")
        if role not in self.models:
            raise KeyError(f"No model configured for role '{role}' in profile '{self.profile}'")
        return self.models[role]

    def host_for(self, role: str) -> str:
        if role == "deep" and "deep" not in self.models:
            role = "reasoning"
        return self.hosts.get(role, self.ollama_host)

    def has_role(self, role: str) -> bool:
        return role in self.models

    def path(self, p: str) -> Path:
        return _data_path(p)

    def options_for(self, role: str) -> dict[str, Any]:
        if role == "deep" and "deep" not in self.model_options:
            role = "reasoning"
        return dict(self.model_options.get(role, {}))


def _expand(p: str) -> Path:
    """Expand ~ and $VARS; relative paths are relative to the repo root."""
    path = Path(os.path.expandvars(os.path.expanduser(p)))
    return path if path.is_absolute() else (REPO_ROOT / path)


def _data_path(p: str) -> Path:
    """In GUI/packaged mode, config paths under data/ are relocated to $ATLAS_DATA (or ~/.local/share/atlas)."""
    if os.environ.get("ATLAS_DATA") or os.environ.get("ATLAS_GUI") or os.environ.get("ATLAS_HOME"):
        from .paths import default_data_dir, relocate_data_path
        return relocate_data_path(p, default_data_dir())
    return _expand(p)


def _profile_path(p: str) -> Path:
    if os.environ.get("ATLAS_USER_PROFILE"):
        return _expand(os.environ["ATLAS_USER_PROFILE"])
    from .paths import user_config_dir
    user = user_config_dir() / "profile.yaml"
    if user.exists():
        return user
    return _expand(p)


def deep_merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def load_config(profile: str | None = None, path: str | Path | None = None) -> Config:
    """Profile order: explicit path > --profile > $ATLAS_PROFILE > 'laptop'."""
    if path is None:
        profile = profile or os.environ.get("ATLAS_PROFILE", "laptop")
        path = CONFIG_DIR / f"{profile}.yaml"
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"Config not found: {path}")
    data = yaml.safe_load(path.read_text()) or {}
    local = path.with_name(path.stem + ".local.yaml")
    ignore = os.environ.get("ATLAS_IGNORE_LOCAL") == "1" and path.parent.resolve() == Path(CONFIG_DIR).resolve()
    if local.exists() and not ignore:     # tests ignore your configs/*.local.yaml so they can't change results
        data = deep_merge(data, yaml.safe_load(local.read_text()) or {})
    # Packaged/GUI: user overrides live in ~/.config/atlas, not next to the read-only shipped yaml.
    if os.environ.get("ATLAS_IGNORE_LOCAL") != "1":
        from .paths import user_config_dir
        user_local = user_config_dir() / (path.stem + ".local.yaml")
        if user_local.exists() and user_local.resolve() != local.resolve():
            data = deep_merge(data, yaml.safe_load(user_local.read_text()) or {})

    ollama = data.get("ollama", {})
    default_host = os.environ.get("OLLAMA_HOST_URL", ollama.get("host", "http://127.0.0.1:11434"))
    models, hosts, fallbacks, optional, disabled = {}, {}, {}, set(), {}
    for role, spec in (data.get("models") or {}).items():
        if isinstance(spec, dict):
            if spec.get("enabled", True) is False:
                disabled[role] = str(spec.get("reason") or "disabled in config")
                continue
            models[role] = str(spec["name"])
            hosts[role] = str(spec.get("host") or default_host)
            if spec.get("fallback"):
                fallbacks[role] = str(spec["fallback"])
            if spec.get("optional"):
                optional.add(role)
        else:
            models[role] = str(spec)
            hosts[role] = default_host
    router = data.get("router", {})
    paths = data.get("paths", {})
    agent = data.get("agent", {})
    return Config(
        profile=data.get("profile", path.stem),
        ollama_host=default_host,
        timeout_s=float(ollama.get("timeout_s", 300)),
        keep_alive=str(ollama.get("keep_alive", "10m")),
        models=models,
        hosts=hosts,
        model_options=dict(data.get("model_options", {})),
        llm_classify=bool(router.get("llm_classify", False)),
        long_prompt_chars=int(router.get("long_prompt_chars", 700)),
        db_path=_data_path(os.environ.get("ATLAS_DB", paths.get("db", "data/atlas.db"))),
        workspace=_data_path(paths.get("workspace", "data/workspace")),
        reports_dir=_data_path(os.environ.get("ATLAS_REPORTS", paths.get("reports", "data/reports"))),
        profile_path=_profile_path(paths.get("profile", "configs/profile.yaml")),
        max_tool_steps=int(agent.get("max_tool_steps", 5)),
        system_prompt=str(agent.get("system_prompt", "")).strip(),
        memory={**DEFAULT_MEMORY, **(data.get("memory") or {})},
        research={**DEFAULT_RESEARCH, **(data.get("research") or {})},
        deep_unload_fast=bool((data.get("deep") or {}).get("unload_fast", False)),
        voice_enabled=bool((data.get("voice") or {}).get("enabled", False)),
        shell={**DEFAULT_SHELL, **(data.get("shell") or {})},
        fallbacks=fallbacks,
        optional=optional,
        disabled=disabled,
        raw=data,
    )
