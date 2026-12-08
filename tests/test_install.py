"""Wiring settings.json: ours replaced, everyone else's left exactly alone."""

import copy
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools"))
import wire_settings as wire  # noqa: E402

THEIRS = {"type": "command", "command": "~/bin/lint-on-save.sh"}

BEFORE = {
    "model": "opus",
    "hooks": {
        "Stop": [
            {"hooks": [{"type": "command", "async": True,
                        "command": '"$HOME/.claude/hooks/agent-sound.sh" done claude >/dev/null 2>&1 || true'}]},
            {"hooks": [{"type": "command", "async": True,
                        "command": '"$HOME/.claude/hooks/agent-state.sh" >/dev/null 2>&1 || true'}]},
            {"hooks": [THEIRS]},
        ],
        "Notification": [
            {"matcher": "permission_prompt|idle_prompt",
             "hooks": [{"type": "command", "async": True,
                        "command": '"$HOME/.claude/hooks/agent-sound-notification.sh" >/dev/null 2>&1 || true'}]},
        ],
        "PreToolUse": [
            {"matcher": "Bash", "hooks": [THEIRS]},
            {"matcher": "ExitPlanMode", "hooks": [
                {"type": "command", "async": True,
                 "command": '"$HOME/.claude/hooks/agent-sound.sh" plan claude >/dev/null 2>&1 || true'},
                THEIRS]},
        ],
    },
}


class Wiring(unittest.TestCase):
    def test_install_replaces_the_old_entries_and_keeps_everyone_elses(self):
        cfg = copy.deepcopy(BEFORE)
        wire.install(cfg)
        text = json.dumps(cfg)
        for old in ("agent-state.sh", "agent-sound-notification.sh", "agent-sound.sh"):
            self.assertNotIn(old, text)
        self.assertEqual(cfg["model"], "opus")
        self.assertIn({"hooks": [THEIRS]}, cfg["hooks"]["Stop"])
        self.assertIn({"matcher": "Bash", "hooks": [THEIRS]}, cfg["hooks"]["PreToolUse"])
        self.assertIn({"matcher": "ExitPlanMode", "hooks": [THEIRS]}, cfg["hooks"]["PreToolUse"])

    def test_every_event_whichagent_needs_is_wired_in_the_background(self):
        cfg = copy.deepcopy(BEFORE)
        wire.install(cfg)
        for event in ("SessionStart", "UserPromptSubmit", "Stop", "StopFailure", "Notification",
                      "PreToolUse", "PostToolUse", "PostToolUseFailure", "SessionEnd"):
            ours = [h for g in cfg["hooks"][event] for h in g["hooks"] if wire.is_ours(h)]
            self.assertEqual(len(ours), 1, event)
            self.assertIs(ours[0]["async"], True, event)
        tools = [g.get("matcher") for g in cfg["hooks"]["PreToolUse"]
                 if any(wire.is_ours(h) for h in g["hooks"])]
        self.assertEqual(tools, ["AskUserQuestion|ExitPlanMode"])

    def test_installing_twice_changes_nothing(self):
        once = copy.deepcopy(BEFORE)
        wire.install(once)
        twice = copy.deepcopy(once)
        wire.install(twice)
        self.assertEqual(once, twice)

    def test_uninstall_leaves_only_what_was_not_ours(self):
        cfg = copy.deepcopy(BEFORE)
        wire.install(cfg)
        wire.uninstall(cfg)
        self.assertEqual(cfg["hooks"], {
            "Stop": [{"hooks": [THEIRS]}],
            "PreToolUse": [{"matcher": "Bash", "hooks": [THEIRS]},
                           {"matcher": "ExitPlanMode", "hooks": [THEIRS]}],
        })

    def test_other_providers_sound_hooks_are_not_claimed(self):
        codex = {"type": "command", "command": '"$HOME/.claude/hooks/agent-sound.sh" done codex'}
        self.assertFalse(wire.is_ours(codex))


if __name__ == "__main__":
    unittest.main()
