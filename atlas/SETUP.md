## Desktop app (v1, PySide6)

A native desktop app is included. It shares the same SQLite sessions as the agent shell and never uses cloud APIs.

- Left sidebar: recent shell sessions (new/rename/delete with confirmation)
- Main pane: streaming Markdown with code blocks and copy-ready formatting
- Composer: multiline input (Enter sends; Shift+Enter newline), Attach button, drag-and-drop of files/folders
- Top bar: model/mode picker, Stop button
- Plan box and collapsible tool-call steps with live updates
- Native permission dialogs with diffs/command previews and the same safety tiers as the shell
- Work runs off the UI thread; the UI never blocks

First run shows a wizard that detects your GPU and RAM, recommends models (by size), installs/starts Ollama on demand, and downloads selected models with progress bars. Models are never bundled; they are downloaded on first run. User data lives under `~/.local/share/atlas` (XDG).

### Run from source

```bash
# Fedora 44: Qt runtime libs
sudo dnf install -y qt6-qtbase-gui mesa-libEGL libxkbcommon xcb-util xcb-util-wm xcb-util-keysyms xcb-util-image

# In the repo:
uv run atlas gui                # opens the desktop app
```

If you see an error about `libEGL.so.1` or other Qt/X11 libs, install the packages above and try again.

### One-file build (developer convenience)

```bash
uv run python -m pip install --user pyinstaller
~/.local/bin/pyinstaller -F -n atlas-gui --add-data share/icons/atlas.png:share/icons scripts/atlas_gui_entry.py
# The single binary is at dist/atlas-gui
```

On Fedora, place it somewhere on your `PATH` (e.g. `~/.local/bin`) and create a desktop entry:

```bash
install -Dm755 dist/atlas-gui ~/.local/bin/atlas-gui
cat > ~/.local/share/applications/atlas.desktop <<'DESK'
[Desktop Entry]
Type=Application
Name=Atlas
Comment=Fully local AI assistant (Ollama)
Exec=atlas-gui
Icon=atlas
Categories=Utility;Development;AI;
Terminal=false
StartupWMClass=Atlas
DESK
install -Dm644 share/icons/atlas.png ~/.local/share/icons/hicolor/128x128/apps/atlas.png
update-desktop-database ~/.local/share/applications || true
```

Rationale vs Flatpak: the app manages Ollama itself (downloads the official binary on first run and starts/stops `ollama serve`). Flatpak sandboxes and driver/runtime mismatches can complicate CUDA on Fedora/NVIDIA. An AppImage or RPM that runs on the host has direct access to the CUDA stack already working on your machine, which is simpler and more reliable for GPU acceleration.

### AppImage (preferred single-file package)

This repo includes an `appimage-builder.yml` recipe. Building the AppImage on Fedora:

```bash
python3 -m pip install --user appimage-builder
~/.local/bin/appimage-builder --recipe appimage-builder.yml
# Produces Atlas-*.AppImage
```

Notes:
- AppImage bundles the Python runtime and the app. GPU drivers are NOT bundled; the host’s NVIDIA driver + CUDA libs are used, which is desirable on Fedora.
- If you prefer RPM packaging, use `fpm` to wrap `dist/atlas-gui` plus the `.desktop` and icon into an RPM that installs into `/usr/bin`, `/usr/share/applications`, and `/usr/share/icons`. (Not included here to keep dependencies light.)

### Known limits (desktop app)

- Headless CI machines often lack `libEGL`/Qt GL stubs, so headless screenshot tests are skipped when Qt isn’t fully available. On Fedora 44 with the NVIDIA driver installed, the app runs with Wayland out of the box.
- The first-run wizard downloads the official Ollama binary from `ollama.com`. If the box has a system-wide `ollama` already running, it is reused and never stopped by Atlas.

# Atlas: setup and usage (v0.4: agent shell)

Atlas is a fully local AI agent built on [Ollama](https://ollama.com). It runs on Muhammad's
Fedora 44 machines. Nothing is sent to any cloud API.

Repo: `~/Desktop/Notes/Notes/atlas`. All data lives in `atlas/data/` (SQLite, reports, sandbox, sessions).

## New in v0.4: the agent shell (`atlas`)

![Atlas agent shell, sample session with a mock model](docs/atlas_shell.png)

Run `atlas` in any folder, drop in files, folders, binaries, PDFs, logs or archives, and say what you
want. Atlas makes a plan, then loops: read → run → check → fix, for as long as the job needs. It stops
when it's done, stuck, or needs your decision, and every write or command waits for your OK.

```bash
cd ~/projects/watch-fw
atlas                                  # new session here (alias below; or: uv run --project ~/Desktop/Notes/Notes/atlas atlas)
atlas --resume                         # continue the latest session in this folder
atlas --session 7                      # continue session #7 (list: atlas sessions)
atlas --auto --until-done              # trusted run: no questions, no step limit (blocked actions stay blocked)
atlas do "why does this segfault?" build/watchd src/ --auto     # one goal from the command line
atlas tui                              # the old chat dashboard
```

Over SSH from the laptop: `ssh -t muhammadmaalik@100.114.96.13 'cd ~/some/project && ~/.local/bin/uv run --project ~/Desktop/Notes/Notes/atlas atlas --profile homepc'`.
It's a plain scrolling REPL (no full-screen layout), so it behaves in any terminal, tmux or SSH session.

**Dropping files.** Drag files into the terminal (the pasted `'/path/with spaces'`, `/path\ with\ spaces` and
`file:///...` forms all work), type paths or globs (`src/**/*.c`), or mention them (`@main.c`). A line
that only contains paths just adds them; a line with words is also the goal. `/add`, `/drop`, `/files`.
Over SSH, dropped paths must exist on the machine running Atlas. If you drag a laptop file into an SSH
window, Atlas will say it can't find it, so copy it over first:
`scp ~/Downloads/fw.bin muhammadmaalik@100.114.96.13:~/inbox/`.
Binaries, archives and anything in reverse mode are **copied into `data/sandbox/<session>/`** and Atlas
works on the copies; the originals can't be edited.

**What it can do (tools).**

| Kind | Tools | Approval |
|---|---|---|
| Look | `list_dir`, `read_file` (pages by line: offset/limit), `grep` (ripgrep), `find`, `file_info` (magic, `file`, sha256), `search_code` (semantic search over dropped files with qwen3-embedding; keyword BM25 if embeddings are down) | automatic |
| Reverse engineer | `strings`, `hexdump`, `elf_info` (readelf), `symbols` (nm), `disassemble` (objdump, Intel syntax), `shared_libs` (like ldd but never runs the binary), `binwalk_scan`, `r2` (radare2/rizin, read-only commands only), `ghidra_decompile` (optional, headless), `pdf_text`, `archive_list`, `archive_extract` (safe extraction into the sandbox) | automatic |
| Think | `update_plan` (the live checklist you see), `notes` (scratchpad that survives compaction), `finish`, `save_lesson` | automatic |
| Change | `edit_file` (exact string replace, you see the diff), `write_file` (diff or preview), `run_shell`, `run_python`, `run_tests` (auto-detects pytest/cargo/go/npm/make/ctest) | asks y/N |
| Never | delete (`rm`, `shred`, `find -delete`...), `sudo`/`su`, network sends (`scp`, `ssh`, `curl -X POST`/`--data`, `git push`, mail), `kill`, disk tools, payments | blocked, even with `--auto` |

Approval prompt answers: `y` once · `a` all edits in that folder / all commands this session · `n` no ·
or type a sentence (e.g. `n: use the copy instead`), which is passed to Atlas as the reason. Every
overwritten file is backed up to `data/sandbox/<session>/backups/` first. If `bubblewrap` is installed,
commands also run in a jail: read-only filesystem except the project folder, the sandbox and `~/.cache`,
and no network at all (`exec_sandbox: auto` in the config).

**Modes.** Picked from your wording, or set them with a slash command:
- `/debug`: reproduce, find the root cause with evidence, make the smallest fix, re-run to prove it.
- `/reverse`: sandbox copies only. It works through strings, ELF info, symbols and disassembly/r2, then decodes data with Python.
- `/teach`: builds a concept outline, explains step by step with `path:line` references into your files,
  gives an optional quiz, and saves a readable lesson to `data/reports/lesson-*.md` (plus `.docx` if pandoc is installed).

**Long jobs.**
- **Step budget:** the default is 200 tool steps per goal (`/steps 400`, `--steps`). `--until-done` or `/until` removes the limit.
- **Ctrl+C:** stops cleanly at any point, even mid-sentence or mid-command. Then type to steer, or press Enter to let it continue.
- **Sessions:** saved to SQLite after every message. `atlas --resume` restores the plan, the files and the history.
- **Context:** when the prompt reaches 70% of `num_ctx`, the fast model compacts the old turns into a summary. The notes file and `compactions.md` are kept in `data/sessions/<id>/`.
- **Escalation:** after 3 failed steps in a row, the deep model (qwen3.8:27b) takes over for 6 turns, then hands back.
- **Nudges:** if the model stops while its plan still has open steps, Atlas tells it to continue (3 times, or until done with `--until-done`).
- **No native tool calling?** If a model lacks it, Atlas switches to JSON tool calls in the text automatically.

**Optional web tools.** These are off by default, so nothing leaves the PC. Set `shell: {web_tools: true}` in
`configs/<machine>.local.yaml` to give the shell the old `web_search`/`fetch_url` tools. Research reports
are still available via `atlas research`.

**Slash commands:** `/add /drop /files /plan /model /deep /heavy /teach /debug /reverse /work /auto /until /steps
/compact /show [N] /notes /thinking /tools /resume [id] /sessions /new /help /exit`. Tab completes commands,
model roles and paths. The bottom bar shows the session, mode, model, tok/s, context use, steps and the file count.

### Models for the shell (per machine, in `configs/<machine>.yaml`)

| Role | Home PC (5070 Ti 16 GB + 3060 12 GB + 32 GB RAM) | Laptop (5060 8 GB + 32 GB RAM) | Used for |
|---|---|---|---|
| `worker` | `qwen3-coder:30b` (Qwen3-Coder-30B-A3B MoE, Q4_K_M, **19 GB**), fully on the two GPUs, `num_ctx 32768` | same model, `num_gpu: 14` (rest in RAM), `num_ctx 16384` | main agent |
| fallback | `gpt-oss:20b` until you pull the coder | `qwen3.5:9b` | automatic |
| `fast` | `qwen3.5:9b` | `qwen3.5:4b` | compaction summaries |
| `deep` | `qwen3.8:27b` | `qwen3.5:9b` | `/deep`, and when stuck |
| `heavy` | `gpt-oss:120b` (**65 GB**), optional, `/heavy` only | disabled (prints why) | hard problems, slowly |
| `heavy_coder` | `frob/qwen3-coder-next:80b-a3b-q4_K_M` (**48 GB**), optional, `/model heavy_coder` | none | big coder with partial CPU offload |

```bash
ollama pull qwen3-coder:30b                 # recommended worker (both machines)
uv run atlas doctor --profile homepc        # shows ~ for "using the fallback", - for optional roles not pulled
uv run atlas bench --role worker            # load time, prompt tok/s, generation tok/s, GPU/CPU split
```

**gpt-oss:120b (try it, expect it to be slow).** It's 65 GB, which is more than 28 GB of VRAM plus 32 GB
of RAM. Ollama memory-maps the weights, so whatever doesn't fit is paged from the NVMe. Expect a
multi-minute first load and roughly **a few tokens per second, maybe less**. It's off by default and
only runs when you choose `/heavy` (or `/model heavy`). When you pick it, Atlas unloads the other
models first.
```bash
ollama pull gpt-oss:120b
uv run atlas bench --role heavy --runs 2 --tokens 128      # measure it on your box
```
Tune `model_options.heavy` in `configs/homepc.local.yaml`:
- `num_gpu` is the number of layers on the GPUs (it has 36). 13 fits in 28 GB alongside the KV cache. Raise it while `nvtop` shows free VRAM, and lower it if loading fails with out-of-memory.
- `num_ctx: 8192` keeps the KV cache small.
- `keep_alive: 5m` frees the memory soon after you stop using it.

The `heavy_coder` (Qwen3-Coder-Next, 80B total but only 3B active, 48 GB) usually beats it on speed by
a wide margin for code, because only 3B parameters are active per token. It's a community upload of the
official `qwen3-coder-next:q4_K_M` (52 GB). A smaller option is `hf.co/unsloth/Qwen3-Coder-Next-GGUF:IQ4_XS`
(42.7 GB), which you can set as the `heavy_coder` name.

**GPU pinning and the shell.** `qwen3-coder:30b` (19 GB) needs both GPUs. Without pinning, Ollama
spreads it over the 5070 Ti and the 3060 automatically, which is best for the shell. With pinning
applied, the main instance can still use the 3060 unless you used `--strict`.

### Reverse-engineering tools (not auto-installed)

Atlas reports any missing tools (`/tools`) and never installs anything itself. Install them with:
```bash
sudo dnf install -y binutils file vim-common ripgrep binwalk radare2 gdb strace ltrace bubblewrap pandoc p7zip p7zip-plugins
# optional: rizin (alternative to radare2) and Ghidra (set GHIDRA_HOME=/path/to/ghidra for ghidra_decompile)
```

## Chat dashboard (`atlas tui`)

![Atlas TUI](docs/atlas_tui.png)

A full-screen Textual app that works over SSH (plain terminal, no X/Wayland needed).

```bash
uv run atlas tui                  # opens the dashboard
uv run atlas tui --last           # resume the most recent conversation
uv run atlas tui --resume 12      # open conversation #12
ssh homepc -t 'cd ~/Desktop/Notes/Notes/atlas && uv run atlas tui'   # from the laptop
```

| Area | What it does |
|---|---|
| Chat pane | Streaming Markdown. Each reply starts with a header line: route (fast/reason/deep/research), model, and why it was routed there, plus tools used. Thinking is a collapsed "Thinking (N chars)" block you can click/Enter to open |
| Input | `/` + **Tab** completes commands (`/fast /reason /deep /auto /research /remember /forget /memory /new /help /thinking`), grey inline suggestion, **↑/↓** history |
| Mode | `Mode` selector bottom-left (auto / fast / reason / deep). `ctrl+t` cycles it; typing `/deep` alone also switches |
| Side panel (`F2`) | **Chats** (resume any past conversation, New chat) · **Deadlines** (`ctrl+d`: list, add with "fri 5pm"-style dates, mark done) · **Memory** (list facts, save one, forget selected) · **Reports** (`ctrl+r`: list `data/reports`, Enter opens a Markdown viewer, `t` table of contents, Esc back) · **System** (`ctrl+s`: per-GPU util/VRAM/temp/power from `nvidia-smi` every 2 s, Ollama reachability per host, loaded models from `/api/ps` with GPU vs CPU split) |
| Tool confirmation | Tools that change files pop a modal: `y` allows, `n`/Esc/Enter denies (Deny is focused by default) |
| Research | Runs in a worker thread with a progress line (planning → searching (k) → reading N/8 bar → writing report… chars). The UI stays responsive; the full report goes to `data/reports/`, the chat shows the summary and path |
| Degrades gracefully | No `nvidia-smi` → System tab says so. Ollama down → red banner at the top with the fix; failed replies show the error inline |
| Keys | `ctrl+q`/`ctrl+c` quit · `F1` help · `F2` panel · `ctrl+n` new chat · `ctrl+t` mode · `ctrl+r`/`ctrl+d`/`ctrl+s` tabs · `ctrl+p` command palette (themes etc.) · `Esc` back to the input |

SSH tips: use a truecolor terminal (GNOME Terminal, Konsole, kitty, WezTerm all are). If colors look
flat, `export COLORTERM=truecolor`; inside tmux add `set -g default-terminal "tmux-256color"` and
`set -as terminal-features ",*:RGB"`. Mouse works over SSH; to select text with the mouse hold
`Shift` (GNOME Terminal/Konsole) or `Option` (macOS). If a key like `F2` doesn't reach the app,
use the `ctrl+` shortcuts above (ctrl+r/ctrl+d/ctrl+s also open the panel).

`atlas chat` (the plain streaming CLI) still works exactly as before.

## What's in phase 1

| Feature | How |
|---|---|
| Knows who you are | `configs/profile.yaml` → system prompt, plus the current date/time (America/New_York) |
| Long-term memory | After each turn, the fast model extracts durable facts in the background. They are embedded with `qwen3-embedding` and stored in SQLite; the top-k relevant facts go into the context. `/remember`, `/forget`, `/memory`, `atlas memory list/add/forget` |
| Real conversation context | The last N turns are included. Follow-ups like "I want more" / "go on" / "why?" are resolved to the previous topic |
| Deep research | `/research <topic>`, or start a message with "research …" / "look into …" / "find sources on …". Atlas plans 5 searches, reads up to 8 pages (HTML and PDF), takes notes with the fast model, and writes a cited report with gpt-oss. The report is saved to `data/reports/*.md` (optionally .docx/.pdf). "I want more" after a report runs a deeper second pass |
| Smarter routing | fast = greetings and one-line facts only. Everything ambiguous, any follow-up, math, code or analysis goes to reasoning |
| Effort control | gpt-oss runs with `think: low` (fast), research uses `medium`, and `/deep` uses `qwen3.8:27b` with thinking on |
| Streaming | Tokens stream as they are generated. Thinking shows as a compact `· thinking....` line; `/thinking` or `--thinking` shows the full reasoning |
| GPU pinning (optional) | `scripts/setup_gpu_pinning.sh`: the 3060 serves fast + embed on :11435, the 5070 Ti (+3060 for deep) serves reasoning on :11434 |
| Voice hook | `src/atlas/voice.py` (phase 2) |

## Upgrade an existing install (home PC)

```bash
# 1) unzip the new version somewhere else (NOT over your repo)
rm -rf ~/Downloads/atlas_shell && mkdir -p ~/Downloads/atlas_shell
unzip -o ~/Downloads/atlas_shell.zip -d ~/Downloads/atlas_shell

# 2) run the upgrader against your repo
bash ~/Downloads/atlas_shell/atlas/scripts/upgrade.sh ~/Desktop/Notes/Notes/atlas
```

The upgrader backs up the repo to `~/Desktop/Notes/Notes/atlas-backup-<time>.tar.gz`, then copies
the new code. It never touches `data/`, `.venv/`, `.git/`, your `README.md`, or
`configs/*.local.yaml`. If you already have `configs/profile.yaml`, it is kept. Changed
`configs/*.yaml` files are saved as `.bak-<time>`. Finally it runs `uv sync`, the tests and
`atlas doctor`.

## Fresh install (Fedora 44)

```bash
cd ~/Desktop/Notes/Notes/atlas
nvidia-smi                                   # driver must work first (see "NVIDIA driver" below)
bash scripts/setup_fedora.sh homepc          # or: laptop
sudo dnf install -y pandoc                   # optional: .docx export (add typst for .pdf)
```

## Daily use

```bash
cd ~/Desktop/Notes/Notes/atlas
uv run atlas --profile homepc                 # agent shell (see above)
uv run atlas tui --profile homepc             # chat dashboard
uv run atlas chat --profile homepc -v        # plain CLI; -v shows routing; /help inside
uv run atlas ask "derive the escape velocity from Earth" --profile homepc
uv run atlas research "Voyager 1 spacecraft design and mission" --profile homepc --docx
uv run atlas memory list --profile homepc
uv run atlas deadlines add "PHY 251 lab report" --due friday --course "PHY 251"
uv run atlas doctor --profile homepc
```

Tip: put these in `~/.bashrc` (or `~/.zshrc`) so `atlas` works in any folder:
```bash
export ATLAS_PROFILE=homepc          # laptop: ATLAS_PROFILE=laptop
alias atlas='uv run --project ~/Desktop/Notes/Notes/atlas atlas'
```

### Chat commands

| Command | Effect |
|---|---|
| `/fast` `/reason` `/deep` `/auto` | Switch the mode for the session |
| `/fast <msg>` `/reason <msg>` `/deep <msg>` | Use that brain for one message |
| `/research <topic>` | Research report. `/research` alone researches the current topic |
| `/remember <fact>` · `/forget <id or text>` · `/memory` | Long-term memory |
| `/thinking` | Toggle showing the reasoning stream |
| `/new` · `/help` · `/exit` | Fresh conversation · help · quit (memories are saved on exit) |

## Make it yours

- `configs/profile.yaml`: who you are. Atlas reads it at every start. Keep IDs, immigration,
  medical and finance details out of it; keys like `passport` or `immigration` are ignored anyway.
- `configs/homepc.local.yaml`: your overrides, merged on top of `homepc.yaml`. Upgrades never
  touch it. Example:

```yaml
model_options:
  reasoning: {think: medium}     # smarter but slower everyday answers
research:
  max_sources: 12
  formats: [md, docx]
```

## GPU pinning (home PC, optional but recommended)

Without pinning, one Ollama instance on `:11434` holds every model and swaps them on demand.
With pinning, two instances run side by side:

| Port | Service | GPUs | Models |
|---|---|---|---|
| 11435 | `ollama-fast.service` | RTX 3060 only | `qwen3.5:9b` (fast, research notes, memory extraction), `qwen3-embedding:0.6b` |
| 11434 | `ollama.service` (+ drop-in) | 5070 Ti first, then 3060 | `gpt-oss:20b` (reasoning, research synthesis), `qwen3.8:27b` (/deep) |

```bash
nvidia-smi -L                                 # check names + UUIDs
bash scripts/setup_gpu_pinning.sh             # dry run: prints the unit files
bash scripts/setup_gpu_pinning.sh --apply     # installs, restarts, writes configs/homepc.local.yaml
uv run atlas doctor --profile homepc          # fast/embed should show @ :11435
watch -n1 nvidia-smi                          # confirm placement while chatting
bash scripts/setup_gpu_pinning.sh --undo      # back to one instance
```

- GPUs are selected by **UUID** with `CUDA_DEVICE_ORDER=PCI_BUS_ID`. GPU *indexes* can differ
  between `nvidia-smi` and CUDA, so the script never uses them. If your names differ, set
  `ATLAS_MAIN_GPU=5070 ATLAS_FAST_GPU=3060`.
- Both instances share one model store (`/usr/share/ollama/.ollama/models`), so nothing is
  downloaded twice.
- `/deep` asks the 3060 instance to unload its model first (`deep.unload_fast: true`), so
  qwen3.8:27b (18 GB) can spread over the 5070 Ti and the 3060. Use `--strict` to keep the main
  instance on the 5070 Ti only; deep mode then offloads to the CPU instead (slower).

## NVIDIA driver (Fedora 44, RPM Fusion)

```bash
sudo dnf install -y \
  https://mirrors.rpmfusion.org/free/fedora/rpmfusion-free-release-$(rpm -E %fedora).noarch.rpm \
  https://mirrors.rpmfusion.org/nonfree/fedora/rpmfusion-nonfree-release-$(rpm -E %fedora).noarch.rpm
sudo dnf install -y akmod-nvidia xorg-x11-drv-nvidia-cuda
mokutil --sb-state      # if Secure Boot is enabled:
sudo kmodgenca -a && sudo mokutil --import /etc/pki/akmods/certs/public_key.der
modinfo -F version nvidia && sudo reboot
```

## Tests

```bash
uv run pytest -q        # 133 tests: agent shell (loop, tool calling + JSON fallback, compaction, permissions,
                        # file ingestion, resume, RE tools, UI), TUI, chat; fake Ollama + fake web; no GPU or network
uv run python scripts/shell_demo.py /tmp/shell.svg /tmp/shell.png   # record a sample shell session (mock model)
uv run python scripts/shell_demo.py --serve 11999                   # fake Ollama server for trying the UI without a GPU
uv run python scripts/tui_screenshot.py /tmp/atlas.svg   # render the TUI with mock data to an SVG
```

## Layout

```
configs/    homepc.yaml, laptop.yaml, profile.yaml, *.local.yaml (yours)
data/       atlas.db, reports/, workspace/, sandbox/<session>/, sessions/<session>/notes.md   (gitignored)
scripts/    setup_fedora.sh, setup_gpu_pinning.sh, upgrade.sh, tui_screenshot.py, shell_demo.py
docs/       atlas_shell.png, atlas_tui.png
src/atlas/
  cli.py          shell (default)/do/sessions/bench/tui/chat/ask/research/memory/deadlines/doctor/serve
  shell/agent.py      the loop: plan/act/observe, tool calling + JSON fallback, nudges, escalation, budget, Ctrl+C
  shell/tools.py      file, search, reverse-engineering, plan/notes, edit/shell/python/test tools
  shell/permissions.py  y/n/a approvals, --auto, blocked commands (rm, sudo, network sends, ...)
  shell/context.py    token estimates, output trimming, compaction
  shell/workspace.py  dropped-path parsing, type sniffing, sandbox copies, safe archive extraction
  shell/index.py      semantic search (qwen3-embedding) + BM25 fallback
  shell/store.py      SQLite sessions / messages / chunks
  shell/runner.py     streaming subprocesses with timeout + optional bubblewrap jail
  shell/ui.py         the REPL (prompt_toolkit input, rich output)
  tui/app.py      Textual app: layout, workers, side panel, system polling, tool modal
  tui/widgets.py  message widgets, history/autocomplete input, confirm + report screens
  system.py       nvidia-smi GPU stats + Ollama /api/ps status
  agent.py        commands -> route -> research | chat+tools -> memory
  router.py       fast vs reasoning vs deep vs research, follow-up detection
  prompts.py      system prompt (identity, profile, time, memories, topic)
  profile.py      configs/profile.yaml loader (drops sensitive keys)
  facts.py        fact extraction, embeddings, retrieval, /remember /forget
  research.py     plan -> search -> fetch -> notes -> cited report (+pandoc)
  web.py          DuckDuckGo search (several backends), HTML/PDF text extraction
  memory.py       SQLite: conversations, messages, facts, deadlines, tool_log
  ollama_client.py  chat / streaming / embed / unload, one client per host
  gateway.py      FastAPI (/health /chat /deadlines /memory) on 127.0.0.1:8765
  voice.py        phase-2 hook
  tools/          permission-tiered tools (read auto, change asks y/N, forbidden blocked)
```

## Known limits

- **Agent shell, not yet run on the real GPUs.** All the loop logic is tested against a mock Ollama
  and in a real terminal over a pty, but no real model has driven it yet. How well it works depends on
  the model. Expect the 30B coder to need a nudge now and then on long jobs. The escalation, nudges
  and the `[auto-check]` messages exist for exactly that.
- The `num_gpu` values for `heavy`, `heavy_coder` and the laptop `worker` are estimates from layer
  counts and file sizes. Measure with `atlas bench` and adjust them in `*.local.yaml`.
- Token counts for compaction are estimated at about 3.5 characters per token, cross-checked against
  Ollama's `prompt_eval_count`. A very large single tool output is cut down to its head and tail, and the agent pages through the rest.
- The blocked-command list is a pattern filter, not a security boundary. The real protection is that
  you approve each command (unless you use `--auto`), plus the bubblewrap jail if it's installed. Only
  use `--auto` in folders you trust.
- `ghidra_decompile` is written but untested (Ghidra isn't on the build machine).
- Interrupting mid-reply drops that partial reply from the history (the next turn regenerates it).

- TUI: one question at a time per window (a second message waits until the answer finishes). Run
  a second `atlas` in another terminal/tmux pane for parallel chats; both share the same SQLite.

- Local models are still weaker than frontier cloud models. gpt-oss-20b with low effort is quick
  but shallow on hard problems; use `/deep` or set `think: medium` when you need more.
- DuckDuckGo search (`ddgs`) is unofficial and occasionally rate-limits. Atlas tries several
  backends. A self-hosted SearXNG backend is planned.
- Some sites block scrapers or render with JavaScript only; those pages are skipped.
- Memory extraction is only as good as the fast model. Check `atlas memory list` now and then, and
  `/forget` anything wrong.
