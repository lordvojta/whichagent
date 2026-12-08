"""Test fixtures: a throwaway Claude session list and state directory.

Liveness is the one system boundary faked here. Real pids would make every test
depend on which processes happen to be running, so a test declares which
Claude processes are alive and the core is handed that set.
"""

import json
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "hooks"))

import whichagent_core as core  # noqa: E402


class World:
    """A fake machine: Claude sessions, a clock, and the processes that live."""

    def __init__(self):
        self.root = tempfile.mkdtemp(prefix="whichagent-test-")
        self.claude = os.path.join(self.root, "claude-sessions")
        self.state = os.path.join(self.root, "agent-state")
        self.vscode = os.path.join(self.root, "vscode")
        os.makedirs(self.claude)
        self.t = 1_800_000_000.0
        self.alive = set()
        self.conf = {}
        self.ttys = {}
        self.apps = {}
        self.starts = {}
        self._pid = 40000

    def close(self):
        shutil.rmtree(self.root, ignore_errors=True)

    # ------------------------------------------------------------ the clock

    def advance(self, seconds):
        self.t += seconds

    # ------------------------------------------------------------- sessions

    def start(self, sid, cwd="/work/acme-web", name="acme-web-task", name_source="auto",
              status="idle"):
        """A Claude Code process that is running and has registered itself."""
        self._pid += 1
        pid = self._pid
        self.alive.add(pid)
        self.starts[pid] = f"started {pid}"
        self.ttys[pid] = f"/dev/ttys{pid % 1000:03d}"
        self._write_claude(pid, sid, cwd, name, name_source, status)
        return pid

    def reuse(self, sid):
        """After a crash, an unrelated process is handed the dead session's pid."""
        for f in os.listdir(self.claude):
            with open(os.path.join(self.claude, f)) as fh:
                d = json.load(fh)
            if d["sessionId"] == sid:
                self.alive.add(d["pid"])
                self.starts[d["pid"]] = "started later, by something else"
                self.ttys[d["pid"]] = "/dev/ttys777"

    def vscode_window(self, ext_pid, folders, ttys, workspace=None):
        self.starts[ext_pid] = None
        """What the VS Code extension publishes for one window."""
        os.makedirs(self.vscode, exist_ok=True)
        self.alive.add(ext_pid)
        with open(os.path.join(self.vscode, f"{ext_pid}.json"), "w") as fh:
            json.dump({"pid": ext_pid, "folders": folders, "workspace": workspace,
                       "ttys": {t: "zsh" for t in ttys}}, fh)

    def tty(self, sid):
        for f in os.listdir(self.claude):
            with open(os.path.join(self.claude, f)) as fh:
                d = json.load(fh)
            if d["sessionId"] == sid:
                return self.ttys[d["pid"]]
        raise KeyError(sid)

    def claude_status(self, sid, status):
        """Claude Code flips its own status, as it does on every turn edge."""
        for f in os.listdir(self.claude):
            p = os.path.join(self.claude, f)
            with open(p) as fh:
                d = json.load(fh)
            if d["sessionId"] == sid:
                d["status"] = status
                d["statusUpdatedAt"] = int(self.t * 1000)
                d["updatedAt"] = int(self.t * 1000)
                with open(p, "w") as fh:
                    json.dump(d, fh)
                return
        raise KeyError(sid)

    def kill(self, sid):
        """The process dies but its file stays behind, as after a crash."""
        for f in os.listdir(self.claude):
            with open(os.path.join(self.claude, f)) as fh:
                d = json.load(fh)
            if d["sessionId"] == sid:
                self.alive.discard(d["pid"])

    def _write_claude(self, pid, sid, cwd, name, name_source, status):
        d = {
            "pid": pid, "sessionId": sid, "cwd": cwd,
            "startedAt": int(self.t * 1000), "procStart": self.starts[pid],
            "kind": "interactive", "entrypoint": "cli",
            "name": name, "nameSource": name_source,
            "status": status,
            "statusUpdatedAt": int(self.t * 1000), "updatedAt": int(self.t * 1000),
        }
        with open(os.path.join(self.claude, f"{pid}.json"), "w") as fh:
            json.dump(d, fh)

    # --------------------------------------------------------------- the core

    def ctx(self):
        return core.Context(
            claude_dir=self.claude,
            state_dir=self.state,
            vscode_dir=self.vscode,
            now=lambda: self.t,
            # {pid: start time or None}: alive, and the same process if the
            # start time is known.
            live_pids=lambda starts: {p for p, st in starts.items() if p in self.alive
                                      and (st is None or self.starts.get(p) == st)},
            tty_of=lambda pid: self.ttys.get(pid) if pid in self.alive else None,
            app_of=lambda pid: self.apps.get(pid, ""),
            conf=dict(self.conf),
        )

    def focus(self, **kw):
        return core.resolve(self.ctx(), **kw)

    def tidy(self):
        return core.tidy_candidates(self.ctx())

    def mark_closed(self, rows):
        core.mark_closed(self.ctx(), rows)

    def hook(self, payload, env=None, at=None):
        """at: when Claude fired the event, if the hook ran later than that."""
        return core.handle_hook(self.ctx(), payload, env or {}, at=at)

    def board(self):
        return core.snapshot(self.ctx())

    def row(self, sid):
        for r in self.board():
            if r["sid"] == sid:
                return r
        return None


def stop(sid, background=None, text="Done.", crons=None):
    return {
        "hook_event_name": "Stop", "session_id": sid, "cwd": "/work/acme-web",
        "last_assistant_message": text,
        "background_tasks": background or [],
        "session_crons": crons or [],
        "stop_hook_active": False,
    }


def prompt(sid, text="carry on"):
    return {"hook_event_name": "UserPromptSubmit", "session_id": sid,
            "cwd": "/work/acme-web", "prompt": text}


def start(sid, source="startup"):
    return {"hook_event_name": "SessionStart", "session_id": sid,
            "cwd": "/work/acme-web", "source": source}


def notification(sid, kind, message=""):
    return {"hook_event_name": "Notification", "session_id": sid,
            "cwd": "/work/acme-web", "notification_type": kind, "message": message}


def pre_tool(sid, tool, tool_input):
    return {"hook_event_name": "PreToolUse", "session_id": sid, "cwd": "/work/acme-web",
            "tool_name": tool, "tool_input": tool_input}


def post_tool(sid, tool, tool_input=None):
    return {"hook_event_name": "PostToolUse", "session_id": sid, "cwd": "/work/acme-web",
            "tool_name": tool, "tool_input": tool_input or {}, "tool_response": {}}


def kinds(actions):
    """The alert actions only, as (op, detail) pairs, for readable assertions."""
    out = []
    for a in actions:
        if a["op"] == "sound":
            out.append(("sound", a["cue"]))
        elif a["op"] == "banner":
            out.append(("banner", a["reason"]))
        elif a["op"] == "dismiss":
            out.append(("dismiss", a["sid"]))
    return out
