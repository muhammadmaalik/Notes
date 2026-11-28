#!/usr/bin/env bash
set -euo pipefail

# Atlas laptop installer (Fedora 44, Wayland, NVIDIA)
# - Installs Qt/EGL runtime deps and uv
# - Runs uv sync
# - Installs a desktop entry that launches: uv run atlas gui from this repo
# - Optionally builds an AppImage if appimage-builder is available (or installs it)
# - Idempotent; never deletes user data (data/ and ~/.local/share/atlas are preserved)
#
# Usage: run from the repo root:  bash scripts/install_laptop.sh

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_DIR"
APP_NAME="Atlas"
DESKTOP_FILE="$HOME/.local/share/applications/atlas.desktop"
ICON_SRC_PNG="$REPO_DIR/share/icons/atlas.png"
ICON_DST_PNG="$HOME/.local/share/icons/hicolor/128x128/apps/atlas.png"
WRAP_BIN="$HOME/.local/bin/atlas-uv-gui"

echo "==> Installing Fedora packages (requires sudo)..."
sudo dnf install -y \
  qt6-qtbase-gui mesa-libEGL libxkbcommon xcb-util xcb-util-wm xcb-util-keysyms xcb-util-image \
  curl git || true

echo "==> Installing uv if missing..."
if ! command -v uv >/dev/null 2>&1; then
  curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH="$HOME/.local/bin:$PATH"
fi
uv --version

echo "==> Syncing Python dependencies with uv..."
export PATH="$HOME/.local/bin:$PATH"
uv sync

echo "==> Creating wrapper launcher: $WRAP_BIN"
mkdir -p "$(dirname "$WRAP_BIN")"
cat > "$WRAP_BIN" <<EOF
#!/usr/bin/env bash
set -euo pipefail
export PATH="\$HOME/.local/bin:\$PATH"
cd "$REPO_DIR"
exec uv run atlas gui "\$@"
EOF
chmod +x "$WRAP_BIN"

echo "==> Installing desktop entry: $DESKTOP_FILE"
mkdir -p "$(dirname "$DESKTOP_FILE")"
cat > "$DESKTOP_FILE" <<'DESK'
[Desktop Entry]
Type=Application
Name=Atlas
Comment=Fully local AI assistant (Ollama)
Exec=atlas-uv-gui
Icon=atlas
Categories=Utility;Development;AI;
Terminal=false
StartupWMClass=Atlas
DESK

echo "==> Installing icon: $ICON_DST_PNG"
if [ -f "$ICON_SRC_PNG" ]; then
  install -Dm644 "$ICON_SRC_PNG" "$ICON_DST_PNG"
else
  echo "WARN: icon not found at $ICON_SRC_PNG (skipping icon install)"
fi
update-desktop-database "$HOME/.local/share/applications" >/dev/null 2>&1 || true

echo "==> Optional: build AppImage locally (set ATLAS_BUILD_APPIMAGE=1 to enable)..."
cd "$REPO_DIR"
if [ "${ATLAS_BUILD_APPIMAGE:-0}" = "1" ]; then
  if [ -f "appimage-builder.yml" ]; then
    if ! command -v appimage-builder >/dev/null 2>&1; then
      python3 -m pip install --user appimage-builder || true
      export PATH="$HOME/.local/bin:$PATH"
    fi
    if command -v appimage-builder >/dev/null 2>&1; then
      echo "Building AppImage via appimage-builder..."
      appimage-builder --recipe appimage-builder.yml --skip-tests || echo "AppImage build skipped/failed (you can rerun later)."
    else
      echo "appimage-builder not available; skipping AppImage build."
    fi
  else
    echo "No appimage-builder.yml found; skipping AppImage build."
  fi
else
  echo "ATLAS_BUILD_APPIMAGE not set; skipping AppImage build."
fi

echo
echo "==> Done."
echo "- Launch from your app menu: 'Atlas', or run: $WRAP_BIN"
echo "- First run will offer to install/start Ollama and download models locally."
echo "- Data is stored in $REPO_DIR/data/ (dev) and ~/.local/share/atlas (XDG) — preserved."
echo "- To update later: git pull; then run: uv sync"

