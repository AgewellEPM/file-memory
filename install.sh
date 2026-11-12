#!/usr/bin/env bash
# file_memory one-line installer.
#   /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/AgewellEPM/file-memory/main/install.sh)"
# Idempotent: safe to re-run any time. Installs everything EXCEPT a Gemini
# key — cloud AI is opt-in and BYO-key by design (see docs/PRIVACY.md).
set -euo pipefail

REPO_URL="https://github.com/AgewellEPM/file-memory.git"
INSTALL_DIR="${FILE_MEMORY_HOME:-$HOME/file_memory}"
VISION_MODEL="qwen3-vl:4b-instruct"
# Notes semantic search embeds locally via ollama; must match
# file_memory_notes.py EMBED_MODEL or every embed request 404s and
# semantic "related notes"/search silently degrade to keyword-only.
EMBED_MODEL="nomic-embed-text"

say()  { printf '\033[1;36m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m !\033[0m %s\n' "$*"; }

[ "$(uname -s)" = "Darwin" ] || { warn "file_memory is macOS-only."; exit 1; }

# 1. Command Line Tools (provides git + python3 + swiftc)
if ! xcode-select -p >/dev/null 2>&1; then
  warn "Xcode Command Line Tools are required (git, python3)."
  say  "Opening the installer — click Install, then RE-RUN this command."
  xcode-select --install >/dev/null 2>&1 || true
  exit 1
fi

# 2. Get or update the code
if [ -d "$INSTALL_DIR/.git" ]; then
  say "Updating existing install at $INSTALL_DIR"
  git -C "$INSTALL_DIR" pull --ff-only
elif [ -e "$INSTALL_DIR" ]; then
  warn "$INSTALL_DIR exists but is not a file_memory checkout — refusing to touch it."
  warn "Set FILE_MEMORY_HOME to another location and re-run."
  exit 1
else
  say "Installing to $INSTALL_DIR"
  git clone --depth 1 "$REPO_URL" "$INSTALL_DIR"
fi
cd "$INSTALL_DIR"

# 3. Local AI (optional but recommended; fully on-device)
if ! command -v ollama >/dev/null 2>&1; then
  if command -v brew >/dev/null 2>&1; then
    say "Installing Ollama (local AI — file content never leaves this Mac)"
    brew install --quiet ollama
    brew services start ollama >/dev/null 2>&1 || true
    sleep 2
  else
    warn "Ollama not found and Homebrew unavailable — install from https://ollama.com"
    warn "Without it, metadata falls back to filename heuristics (still works)."
  fi
fi
if command -v ollama >/dev/null 2>&1; then
  if ! ollama list 2>/dev/null | grep -q "^${VISION_MODEL%%:*}"; then
    say "Pulling local vision model ($VISION_MODEL, ~3GB, one-time)"
    ollama pull "$VISION_MODEL" || warn "Model pull failed — re-run later with: ollama pull $VISION_MODEL"
  fi
  # Notes semantic search needs its own embedding model (small, ~275MB).
  # Without it, note embeddings return model-not-found and search degrades
  # to keyword-only. Same guard/style as the vision pull: don't hard-fail.
  if ! ollama list 2>/dev/null | grep -q "^${EMBED_MODEL%%:*}"; then
    say "Pulling local notes embedding model ($EMBED_MODEL, ~275MB, one-time)"
    ollama pull "$EMBED_MODEL" || warn "Model pull failed — re-run later with: ollama pull $EMBED_MODEL"
  fi
fi

# 4+5. Services (skippable for CI/testing: FILE_MEMORY_INSTALL_SKIP_SERVICES=1)
if [ "${FILE_MEMORY_INSTALL_SKIP_SERVICES:-0}" = "1" ]; then
  warn "Skipping agent + menu bar install (FILE_MEMORY_INSTALL_SKIP_SERVICES=1)"
else
  say "Installing the capture agent (watches ~/Desktop and ~/Downloads)"
  /usr/bin/python3 file_memory.py agent install --ai

  say "Arming the activity tracker (silent, local-only time per project/file)"
  /usr/bin/python3 file_memory.py track --install

  say "Building and launching the menu bar app"
  /usr/bin/python3 file_memory.py bar
fi

# 6. Health report
say "Health check"
/usr/bin/python3 file_memory.py doctor || true

say "Done. The doc+magnifier icon is in your menu bar."
echo
echo "  Ask things:      /usr/bin/python3 $INSTALL_DIR/file_memory.py ask \"what did i do today\""
echo "  Daily journal:   /usr/bin/python3 $INSTALL_DIR/file_memory.py journal"
echo "  Talk to it:      /usr/bin/python3 $INSTALL_DIR/file_memory.py chat"
echo
echo "  Optional cloud AI (Gemini) — YOUR key, never collected by us:"
echo "    echo 'export GEMINI_API_KEY=your-key-here' >> ~/.zshrc"
echo
echo "  If macOS blocked folder access, grant Full Disk Access to"
echo "  /usr/bin/python3 in System Settings, then re-run: agent install"
