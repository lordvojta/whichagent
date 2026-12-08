#!/usr/bin/env bash
# whichagent installer.
#
# Merges into an existing setup rather than replacing it. Claude Code users
# routinely already have hooks in settings.json, and clobbering those would be
# the single most destructive thing an installer of this kind could do.
#
#   ./install.sh              install, or upgrade in place
#   ./install.sh --dry-run    print what would change, touch nothing
#   ./install.sh --uninstall  remove only what this installed

set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CLAUDE="$HOME/.claude"
HOOKS="$CLAUDE/hooks"
SOUNDS="$CLAUDE/sounds"
SETTINGS="$CLAUDE/settings.json"
CONF="$CLAUDE/agent-sound.conf"
CACHE="$CLAUDE/cache"
AGENT_LABEL="dev.whichagent.agentbar"
AGENT_PLIST="$HOME/Library/LaunchAgents/$AGENT_LABEL.plist"
VSCODE_APP="/Applications/Visual Studio Code.app"

DRY=0; UNINSTALL=0
for a in "$@"; do
  case "$a" in
    --dry-run) DRY=1 ;;
    --uninstall) UNINSTALL=1 ;;
    -h|--help) sed -n '2,12p' "$0"; exit 0 ;;
    *) echo "unknown option: $a" >&2; exit 2 ;;
  esac
done

say()  { printf '  %s\n' "$*"; }
head_() { printf '\n\033[1m%s\033[0m\n' "$*"; }
run()  { if [ "$DRY" = 1 ]; then say "would: $*"; else "$@"; fi; }

PY="$(command -v python3 || true)"
[ -n "$PY" ] || { echo "python3 is required" >&2; exit 1; }

# Files earlier versions installed that this one no longer uses.
OBSOLETE="agent-state.sh agent-sound-notification.sh"

stop_agentbar() {
  launchctl bootout "gui/$(id -u)/$AGENT_LABEL" >/dev/null 2>&1 || true
  pkill -x agentbar >/dev/null 2>&1 || true
}

reload_hammerspoon() {
  command -v hs >/dev/null 2>&1 || return 1
  # hs blocks if Hammerspoon is not listening; never let it hang the install.
  ( hs -c 'hs.reload()' >/dev/null 2>&1 & ); sleep 2; return 0
}

# ---------------------------------------------------------------- preflight
head_ "preflight"
for b in agenthud hitplay agentbar; do
  if [ ! -x "$REPO/bin/$b" ]; then
    echo "  bin/$b missing. run 'make' first." >&2
    exit 1
  fi
done
say "binaries built"
[ "$DRY" = 1 ] && say "DRY RUN: nothing will be written"

# ---------------------------------------------------------------- uninstall
if [ "$UNINSTALL" = 1 ]; then
  head_ "uninstall"
  if [ -f "$SETTINGS" ]; then
    run cp "$SETTINGS" "$SETTINGS.bak-$(date +%Y%m%d-%H%M%S)"
    if [ "$DRY" = 1 ]; then say "would remove whichagent's hook entries"
    else "$PY" "$REPO/tools/wire_settings.py" uninstall "$SETTINGS" | sed 's/^/  /'; fi
  fi
  [ "$DRY" = 1 ] && say "would stop the menu bar item" || stop_agentbar
  run rm -f "$AGENT_PLIST"
  run pkill -x agenthud || true
  # Files only, by name: a folder such as __pycache__ may hold other hooks' caches.
  for f in "$REPO"/hooks/* $OBSOLETE whichagent; do
    n="$(basename "$f")"
    [ -f "$HOOKS/$n" ] && run rm -f "$HOOKS/$n"
  done
  run rm -f "$SOUNDS/agenthud" "$SOUNDS/hitplay" "$SOUNDS/agentbar"
  run rm -rf "$CACHE/whichagent" "$CACHE/agent-state" "$CACHE/agent-sessions" "$CACHE/agent-icons"
  if [ "$DRY" = 1 ]; then say "dry run: nothing was removed"
  else say "removed. settings.json was backed up; agent-sound.conf was left alone."; fi
  say "the VS Code extension stays until you remove it: code --uninstall-extension local.claude-terminal-focus"
  exit 0
fi

# ---------------------------------------------------------------- files
head_ "hooks and binaries"
run mkdir -p "$HOOKS" "$SOUNDS/assets"
n=0
for f in "$REPO"/hooks/*; do
  # Files only: a stray __pycache__ would otherwise be copied as a directory.
  [ -f "$f" ] || continue
  run cp "$f" "$HOOKS/"
  # chmod only what we just installed. Globbing $HOOKS would change the mode
  # of the user's own unrelated hooks sitting in the same directory.
  case "$f" in *.sh|*.py) run chmod +x "$HOOKS/$(basename "$f")" ;; esac
  n=$((n+1))
done
run cp "$REPO/whichagent" "$HOOKS/whichagent"
run chmod +x "$HOOKS/whichagent"
say "installed $n hook files and the whichagent command"
for f in $OBSOLETE; do
  [ -e "$HOOKS/$f" ] && { run rm -f "$HOOKS/$f"; say "removed obsolete $f"; }
done

run cp "$REPO/bin/agenthud" "$REPO/bin/hitplay" "$REPO/bin/agentbar" "$SOUNDS/"
[ -d "$REPO/bin/AgentNotify.app" ] && run cp -R "$REPO/bin/AgentNotify.app" "$SOUNDS/"
for w in "$REPO"/sounds/*.wav; do run cp "$w" "$SOUNDS/"; done
[ -f "$REPO/sounds/assets/test-icon.png" ] && run cp "$REPO/sounds/assets/test-icon.png" "$SOUNDS/assets/"
say "installed binaries and $(ls -1 "$REPO"/sounds/*.wav 2>/dev/null | wc -l | tr -d ' ') cues"

# ---------------------------------------------------------------- config
head_ "config"
if [ -f "$CONF" ]; then
  say "$CONF exists, left untouched"
else
  run cp "$REPO/agent-sound.conf.example" "$CONF"
  say "wrote $CONF from the example"
fi

# ---------------------------------------------------------------- settings
head_ "settings.json"
if [ "$DRY" = 1 ]; then
  "$PY" "$REPO/tools/wire_settings.py" plan "$SETTINGS" | sed 's/^/  /'
else
  [ -f "$SETTINGS" ] && cp "$SETTINGS" "$SETTINGS.bak-$(date +%Y%m%d-%H%M%S)" && say "backed up settings.json"
  "$PY" "$REPO/tools/wire_settings.py" install "$SETTINGS" | sed 's/^/  /'
fi

# ---------------------------------------------------------------- state
head_ "state"
# Records from earlier versions are in another format and another place.
# Running sessions are picked up again from Claude Code's own session list.
for d in agent-state agent-sessions; do
  [ -d "$CACHE/$d" ] && { run rm -rf "$CACHE/$d"; say "removed old $d records"; }
done
run mkdir -p "$CACHE/whichagent/state" "$CACHE/whichagent/vscode"
# The banner daemon of an earlier version listens somewhere else; the next
# banner starts the new one.
if pgrep -x agenthud >/dev/null 2>&1; then run pkill -x agenthud; say "stopped the old banner daemon"; fi

# ---------------------------------------------------------------- menu bar
head_ "menu bar and hotkeys"
if [ "$DRY" = 1 ]; then
  say "would write $AGENT_PLIST and (re)start the menu bar item"
else
  stop_agentbar
  mkdir -p "$(dirname "$AGENT_PLIST")"
  cat > "$AGENT_PLIST" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<!--
  whichagent menu bar item and global hotkeys. Starts at login, restarts after
  a crash, stays closed after "Quit whichagent".
  Remove: ./install.sh --uninstall
-->
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>$AGENT_LABEL</string>
    <key>ProgramArguments</key>
    <array>
        <string>$SOUNDS/agentbar</string>
    </array>
    <key>EnvironmentVariables</key>
    <dict>
        <key>WHICHAGENT_PYTHON</key>
        <string>$PY</string>
    </dict>
    <key>RunAtLoad</key>
    <true/>
    <key>KeepAlive</key>
    <dict>
        <key>SuccessfulExit</key>
        <false/>
    </dict>
    <key>ProcessType</key>
    <string>Interactive</string>
    <key>StandardErrorPath</key>
    <string>$HOME/Library/Logs/whichagent-agentbar.log</string>
</dict>
</plist>
PLIST
  # The menu bar item owns ⌘⌃↩, ⌘⌃1-9 and ⌘⌃⌫ now. Two programs cannot hold
  # one shortcut, so the old Hammerspoon bindings are retired first.
  if [ -d "$HOME/.hammerspoon" ] && [ -f "$HOME/.hammerspoon/agenthud.lua" ]; then
    cp "$REPO/integrations/hammerspoon/agenthud.lua" "$HOME/.hammerspoon/agenthud.lua"
    if reload_hammerspoon; then say "retired the Hammerspoon bindings and reloaded Hammerspoon"
    else say "ACTION NEEDED: reload Hammerspoon so it releases ⌘⌃↩ and ⌘⌃1-5"; fi
  fi
  launchctl bootstrap "gui/$(id -u)" "$AGENT_PLIST"
  say "menu bar item started (hotkeys: ⌘⌃1-9, ⌘⌃↩, ⌘⌃⌫, ⌘⌃W)"
fi

# ---------------------------------------------------------------- vs code
head_ "VS Code"
CODE_CLI="$VSCODE_APP/Contents/Resources/app/bin/code"
if [ -x "$CODE_CLI" ]; then
  VSIX="$("$PY" "$REPO/integrations/vscode/build-vsix.py" "${TMPDIR:-/tmp}/claude-terminal-focus.vsix")"
  if [ "$DRY" = 1 ]; then
    say "would install the terminal-focus extension from $VSIX"
  elif "$CODE_CLI" --install-extension "$VSIX" --force >/dev/null 2>&1; then
    say "installed the terminal-focus extension"
    say "ACTION NEEDED once: reload each open VS Code window (⌘⇧P, Developer: Reload Window)"
    say "  so it starts reporting which terminals it owns. Your terminals survive a reload."
  else
    say "could not install the extension; try: \"$CODE_CLI\" --install-extension $VSIX"
  fi
else
  say "VS Code not found in /Applications, skipping the terminal-focus extension"
fi

head_ "done"
if [ "$DRY" = 0 ]; then
  "$PY" "$HOOKS/whichagent" doctor || true
fi
say "the board:  $HOOKS/whichagent      (or add ~/.claude/hooks to PATH)"
