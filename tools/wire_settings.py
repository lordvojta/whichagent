#!/usr/bin/env python3
"""Wire whichagent into Claude Code's settings.json, or unwire it.

    wire_settings.py install   <settings.json>
    wire_settings.py uninstall <settings.json>
    wire_settings.py plan      <settings.json>    print what install would change

Only whichagent's own entries are ever touched, recognised by the script they
run. Every other hook, including other hooks sharing a group with ours, is left
exactly as it was. Every entry runs with "async": true, so Claude Code never
waits for whichagent.
"""

import json
import sys

COMMAND = '"$HOME/.claude/hooks/whichagent" hook >/dev/null 2>&1 || true'

# (event, matcher). Notification is filtered again from the payload, in case a
# matcher is not honoured for it; the matcher just saves process spawns.
ENTRIES = [
    ("SessionStart", None),
    ("UserPromptSubmit", None),
    ("Stop", None),
    ("StopFailure", None),
    ("SessionEnd", None),
    ("Notification", "permission_prompt|idle_prompt|elicitation_dialog|elicitation_url_dialog"),
    ("PreToolUse", "AskUserQuestion|ExitPlanMode"),
    ("PostToolUse", "AskUserQuestion|ExitPlanMode"),
    ("PostToolUseFailure", "AskUserQuestion|ExitPlanMode"),
]


def is_ours(hook):
    cmd = hook.get("command", "") if isinstance(hook, dict) else ""
    if "/.claude/hooks/whichagent\" hook" in cmd or "/.claude/hooks/whichagent hook" in cmd:
        return True
    # Earlier versions: a state writer, a notification filter, and the sound
    # script called for Claude. The sound script stays for Codex, opencode and
    # Warp, so only its Claude entries are claimed.
    if "agent-state.sh" in cmd or "agent-sound-notification.sh" in cmd:
        return True
    return "agent-sound.sh" in cmd and " claude" in cmd


def _strip(cfg):
    hooks = cfg.get("hooks") or {}
    removed = 0
    for event in list(hooks):
        kept = []
        for group in hooks[event]:
            subs = [h for h in group.get("hooks", []) if not is_ours(h)]
            removed += len(group.get("hooks", [])) - len(subs)
            if subs:
                group["hooks"] = subs
                kept.append(group)
        if kept:
            hooks[event] = kept
        else:
            del hooks[event]
    if hooks:
        cfg["hooks"] = hooks
    else:
        cfg.pop("hooks", None)
    return removed


def install(cfg):
    removed = _strip(cfg)
    hooks = cfg.setdefault("hooks", {})
    for event, matcher in ENTRIES:
        entry = {"hooks": [{"type": "command", "command": COMMAND, "async": True}]}
        if matcher:
            entry = {"matcher": matcher, **entry}
        hooks.setdefault(event, []).append(entry)
    return len(ENTRIES), removed


def uninstall(cfg):
    return _strip(cfg)


def main(argv):
    if len(argv) != 3 or argv[1] not in ("install", "uninstall", "plan"):
        print(__doc__.strip(), file=sys.stderr)
        return 2
    path = argv[2]
    try:
        with open(path) as f:
            cfg = json.load(f)
    except FileNotFoundError:
        cfg = {}
    if argv[1] == "plan":
        added, removed = install(cfg)
        print(f"would add {added} whichagent hook entries and remove {removed} old ones")
        return 0
    if argv[1] == "install":
        added, removed = install(cfg)
        msg = f"wired {added} hook entries (async), removed {removed} old ones, other hooks untouched"
    else:
        removed = uninstall(cfg)
        msg = f"removed {removed} whichagent hook entries, other hooks untouched"
    with open(path, "w") as f:
        json.dump(cfg, f, indent=2)
        f.write("\n")
    print(msg)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
