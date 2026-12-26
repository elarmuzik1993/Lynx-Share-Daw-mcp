#!/usr/bin/env bash
# Installs lynx-mcp into an environment of its own and registers it with the AI apps on this computer.
# Run it again to update. See --help.
set -euo pipefail

REPO="git+https://github.com/elarmuzik1993/Lynx-Share-Daw-mcp.git"
HOME_DIR="${LYNX_MCP_HOME:-$HOME/.local/share/lynx-mcp}"
NAME="lynx"

usage() {
    cat <<'EOF'
Usage: ./install.sh [options]

Installs lynx-mcp and registers it, as "lynx", with every supported AI app it finds:
Claude Code, Claude Desktop, Codex, Gemini CLI and Cursor.

  --claude --claude-desktop --codex --gemini --cursor
                     register only with the apps named
  --no-register      install without registering anywhere
  --python PATH      the Python to use (3.10 or later)
  -h, --help         show this

An app that already has a "lynx" server keeps its entry. LYNX_MCP_HOME sets another install folder.
EOF
}

say() { printf '%s\n' "$*"; }
fail() { printf 'install.sh: %s\n' "$*" >&2; exit 1; }

apps=""
register=yes
python=""
while [ $# -gt 0 ]; do
    case "$1" in
        --claude|--claude-desktop|--codex|--gemini|--cursor) apps="$apps ${1#--}" ;;
        --no-register) register=no ;;
        --python) [ $# -ge 2 ] || fail "--python needs a path"; python="$2"; shift ;;
        -h|--help) usage; exit 0 ;;
        *) usage >&2; fail "unknown option $1" ;;
    esac
    shift
done

# --- install ---

new_enough() { "$1" -c 'import sys; sys.exit(sys.version_info < (3, 10))' >/dev/null 2>&1; }

if [ -n "$python" ]; then
    new_enough "$python" || fail "$python is not Python 3.10 or later"
else
    for candidate in python3 python3.14 python3.13 python3.12 python3.11 python3.10 /opt/homebrew/bin/python3 /usr/local/bin/python3; do
        if new_enough "$candidate"; then python="$candidate"; break; fi
    done
    [ -n "$python" ] || fail "Python 3.10 or later is needed (https://www.python.org/downloads/)"
fi

if [ -e "$HOME_DIR" ] && [ ! -f "$HOME_DIR/pyvenv.cfg" ] && [ -n "$(ls -A "$HOME_DIR")" ]; then
    fail "$HOME_DIR holds something else; set LYNX_MCP_HOME to another folder"
fi

# From a clone, install the clone; from a copy of this file alone, install from GitHub.
here="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" && pwd)"
source="$REPO"
if [ -f "$here/pyproject.toml" ] && [ -d "$here/src/lynx_mcp" ]; then source="$here"; fi

say "Installing into $HOME_DIR"
[ -x "$HOME_DIR/bin/python" ] || "$python" -m venv "$HOME_DIR"
pip() { "$HOME_DIR/bin/python" -m pip --disable-pip-version-check -q "$@"; }
pip install "$source"
pip install --force-reinstall --no-deps "$source"  # also when the version number did not change
SERVER="$HOME_DIR/bin/lynx-mcp"
"$HOME_DIR/bin/python" -c 'import lynx_mcp.server' || fail "the installed server does not start"
say "Installed $("$HOME_DIR/bin/python" -c 'from importlib.metadata import version; print("lynx-mcp", version("lynx-mcp"))')"

# --- register ---

desktop_config() {
    if [ "$(uname)" = Darwin ]; then echo "$HOME/Library/Application Support/Claude/claude_desktop_config.json"
    else echo "${XDG_CONFIG_HOME:-$HOME/.config}/Claude/claude_desktop_config.json"; fi
}

found() {
    case "$1" in
        claude-desktop) [ -d "$(dirname "$(desktop_config)")" ] ;;
        cursor) [ -d "$HOME/.cursor" ] ;;
        *) command -v "$1" >/dev/null 2>&1 ;;
    esac
}

# For apps without a command of their own: adds the entry to their settings file and keeps a copy of the old file.
add_to_json() {
    "$HOME_DIR/bin/python" - "$1" "$NAME" "$SERVER" <<'PY'
import json, os, shutil, sys, tempfile
path, name, server = sys.argv[1:]
path = os.path.realpath(path)
settings = {}
if os.path.exists(path):
    with open(path, encoding="utf-8") as file:
        text = file.read()
    try:
        settings = json.loads(text) if text.strip() else {}
        servers = settings.setdefault("mcpServers", {})
        if not isinstance(servers, dict):
            raise ValueError
    except (ValueError, AttributeError):
        sys.exit(f"{path} is not in the expected form; it was left alone")
    if name in servers:
        print("already registered; its entry was kept")
        sys.exit()
    shutil.copy2(path, path + ".before-lynx-mcp")
settings.setdefault("mcpServers", {})[name] = {"command": server, "args": []}
os.makedirs(os.path.dirname(path), exist_ok=True)
handle, temporary = tempfile.mkstemp(dir=os.path.dirname(path))
with os.fdopen(handle, "w", encoding="utf-8") as file:
    json.dump(settings, file, indent=2, ensure_ascii=False)
    file.write("\n")
if os.path.exists(path):
    shutil.copymode(path, temporary)
os.replace(temporary, path)
print("registered")
PY
}

# The command-line apps edit their own settings. An app that knows "lynx" already is left as it is.
add_with() {
    app="$1"; shift
    case "$app" in
        gemini) if gemini mcp list 2>&1 | grep -qE "(^|[^[:alnum:]_-])$NAME:"; then say "already registered; its entry was kept"; return; fi ;;
        *) if "$app" mcp get "$NAME" >/dev/null 2>&1; then say "already registered; its entry was kept"; return; fi ;;
    esac
    "$app" mcp add "$@" >/dev/null && say "registered"
}

connect() {
    case "$1" in
        claude) add_with claude -s user "$NAME" -- "$SERVER" ;;
        codex) add_with codex "$NAME" -- "$SERVER" ;;
        gemini) add_with gemini -s user "$NAME" "$SERVER" ;;
        claude-desktop) add_to_json "$(desktop_config)" ;;
        cursor) add_to_json "$HOME/.cursor/mcp.json" ;;
    esac
}

problems=0
if [ "$register" = yes ]; then
    chosen="$apps"
    [ -n "$chosen" ] || for app in claude claude-desktop codex gemini cursor; do if found "$app"; then chosen="$chosen $app"; fi; done
    [ -n "$chosen" ] || say "No supported AI app was found. Any MCP client can run: $SERVER"
    for app in $chosen; do
        if ! found "$app"; then say "$app: not found on this computer"; problems=1; continue; fi
        if result="$(connect "$app" 2>&1)"; then say "$app: $result"; else say "$app: could not register: $result"; problems=1; fi
    done
fi

say ""
say "Next: in LYNX, turn on Settings > General > Let other apps on this PC control LYNX (Remote API),"
say "then restart your AI app or start a new session."
exit "$problems"
