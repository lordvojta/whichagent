"""The hook, run as Claude Code runs it: a process fed a payload on stdin.

Claude never waits for it (every entry is installed with "async": true, which
test_install checks), so this budget is about the machine, not the session:
how much work each event costs in total.
"""

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
CLI = os.path.join(HERE, "..", "whichagent")

SID = "aaaaaaaa-0000-4000-8000-000000000001"
BUDGET_MS = 150


class HookSpeed(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="whichagent-speed-")
        self.claude = os.path.join(self.tmp, "sessions")
        os.makedirs(self.claude)
        with open(os.path.join(self.claude, f"{os.getpid()}.json"), "w") as f:
            json.dump({"pid": os.getpid(), "sessionId": SID, "cwd": HERE,
                       "name": "speed-test", "status": "busy",
                       "statusUpdatedAt": int(time.time() * 1000)}, f)
        self.env = {**os.environ,
                    "WHICHAGENT_CLAUDE_SESSIONS": self.claude,
                    "WHICHAGENT_STATE_DIR": os.path.join(self.tmp, "state"),
                    "WHICHAGENT_VSCODE_DIR": os.path.join(self.tmp, "vscode"),
                    "WHICHAGENT_RUN_DIR": os.path.join(self.tmp, "run"),
                    "AGENT_SOUND_CONF": os.path.join(self.tmp, "none.conf"),
                    "AGENT_SOUND_MUTE": "1", "AGENT_NOTIFY_DISABLE": "1"}

    def run_hook(self, payload):
        t = time.perf_counter()
        r = subprocess.run([sys.executable, CLI, "hook"], input=json.dumps(payload),
                           env=self.env, capture_output=True, text=True, timeout=10)
        ms = (time.perf_counter() - t) * 1000
        self.assertEqual(r.returncode, 0, r.stderr)
        return ms

    def test_every_event_finishes_inside_the_budget(self):
        events = [
            {"hook_event_name": "SessionStart", "session_id": SID, "cwd": HERE, "source": "startup"},
            {"hook_event_name": "UserPromptSubmit", "session_id": SID, "cwd": HERE, "prompt": "go"},
            {"hook_event_name": "Stop", "session_id": SID, "cwd": HERE,
             "last_assistant_message": "Done.", "background_tasks": []},
        ]
        worst = 0
        for _ in range(3):                      # warm the disk cache first
            for e in events:
                worst = max(worst, self.run_hook(e))
        worst = 0
        for e in events:
            worst = max(worst, self.run_hook(e))
        print(f"\n  slowest hook event: {worst:.0f} ms (budget {BUDGET_MS} ms)")
        self.assertLess(worst, BUDGET_MS)
        with open(os.path.join(self.tmp, "state", f"{SID}.json")) as f:
            self.assertEqual(json.load(f)["reason"], "finished")

    def test_a_malformed_payload_is_ignored_quietly(self):
        r = subprocess.run([sys.executable, CLI, "hook"], input="not json",
                           env=self.env, capture_output=True, text=True, timeout=10)
        self.assertEqual((r.returncode, r.stderr), (0, ""))


if __name__ == "__main__":
    unittest.main()
