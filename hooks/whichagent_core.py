"""whichagent core: what every Claude Code session is doing, whether it needs
you, and where it lives.

One module, used by the hook, the CLI, the menu bar and the banner, so none of
them can disagree. Two sources are joined:

  ~/.claude/sessions/<pid>.json   Claude Code's own list of running sessions:
                                  pid, session id, folder, name, busy or idle.
                                  Authoritative for "alive" and for any status
                                  change that fires no hook (an Esc interrupt,
                                  a permission granted inline).
  ~/.claude/cache/whichagent/     whichagent's record per session, written by
    state/<sid>.json              the hook: WHY it is waiting, what is still
                                  running in the background, since when, its
                                  number, and where its terminal is.

When the two disagree, whichever changed more recently wins.

Claude's per-process files are not a documented interface. Their shape is
checked on every read, and `claude agents --json --all` (documented) is the
fallback when it no longer matches.
"""

import fcntl
import json
import os
import re
import subprocess
import time

HOME = os.path.expanduser("~")

# Background work that reports back and wakes the session by itself. A turn
# that ends while any of this is in flight is not waiting on you.
WAKERS = {"subagent", "workflow", "teammate", "cloud session", "cloud_session",
          "mcp task", "mcp_task", "agent"}

# Long-lived shells (dev servers, watchers) may never report back, so they do
# not hold an alert on their own. Claude sends idle_prompt about a minute after
# a turn ends when no background AGENT is running, and that is what promotes a
# shell-only pause to "finished".
SHELLS = {"shell", "monitor", "bash"}

RUNNING = {"running", "pending", "in_progress", "starting", ""}

# Machine-started turns. UserPromptSubmit fires for these too, and none of them
# is you answering, so they must not reset how long a session has waited.
MACHINE_PROMPTS = ("<task-notification>", "Another Claude session sent",
                   "<<autonomous-loop", "Your claude.ai usage limit")

REASONS_BLOCKING = ("question", "plan", "permission")

CUE = {"finished": "done", "question": "input", "permission": "input", "plan": "plan"}

RECORD_TTL = 7 * 86400

VSCODE_BUNDLES = ("com.microsoft.VSCode", "com.microsoft.VSCodeInsiders")
DEFAULT_VSCODE_APP = "/Applications/Visual Studio Code.app"


# ------------------------------------------------------------------- context

class Context:
    """Everything the core touches outside itself, so tests can replace it."""

    def __init__(self, claude_dir=None, state_dir=None, vscode_dir=None,
                 now=None, live_pids=None, tty_of=None, app_of=None, conf=None):
        self.claude_dir = claude_dir or f"{HOME}/.claude/sessions"
        self.state_dir = state_dir or f"{HOME}/.claude/cache/whichagent/state"
        self.vscode_dir = vscode_dir or f"{HOME}/.claude/cache/whichagent/vscode"
        self.now = now or time.time
        self.live_pids = live_pids or live_pids_from_ps
        self.tty_of = tty_of or tty_of_pid
        self.app_of = app_of or app_of_pid
        self.conf = conf if conf is not None else {}

    @classmethod
    def from_environ(cls, environ=None):
        environ = os.environ if environ is None else environ
        conf = read_conf(environ.get("AGENT_SOUND_CONF") or f"{HOME}/.claude/agent-sound.conf")
        for k, v in environ.items():
            if k.startswith(("AGENT_", "WHICHAGENT_")):
                conf[k] = v
        return cls(
            claude_dir=environ.get("WHICHAGENT_CLAUDE_SESSIONS"),
            state_dir=environ.get("WHICHAGENT_STATE_DIR"),
            vscode_dir=environ.get("WHICHAGENT_VSCODE_DIR"),
            conf=conf,
        )

    def setting(self, key, default):
        v = self.conf.get(key)
        if v is None or v == "":
            return default
        try:
            return type(default)(v)
        except (TypeError, ValueError):
            return default

    @property
    def park_after(self):
        return self.setting("AGENT_PARK_HOURS", 4.0) * 3600


def read_conf(path):
    """KEY=VALUE lines of the shell-style config. Comments and quotes stripped."""
    out = {}
    try:
        with open(path) as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                k = k.replace("export ", "").strip()
                v = v.split(" #", 1)[0].strip().strip('"').strip("'")
                out[k] = v
    except OSError:
        pass
    return out


_LSTART = re.compile(r"^[A-Z][a-z]{2} [A-Z][a-z]{2} +\d{1,2} \d\d:\d\d:\d\d \d{4}$")


def live_pids_from_ps(starts):
    """Which of these processes are still running: {pid: start time or None}.

    A pid alone is not enough. After a crash, Claude's file for the session
    stays behind and its pid can be handed to any later process. Claude records
    its start time as `ps -o lstart` prints it in UTC, so a pid counts only
    while that start time still matches. One ps call for all of them.
    """
    if not isinstance(starts, dict):
        starts = {p: None for p in starts}
    starts = {int(p): s for p, s in starts.items() if p}
    if not starts:
        return set()
    try:
        out = subprocess.run(["ps", "-o", "pid=,lstart=", "-p", ",".join(map(str, starts))],
                             capture_output=True, text=True, timeout=3,
                             env={**os.environ, "LC_ALL": "C", "TZ": "UTC"}).stdout
    except Exception:
        alive = set()
        for p in starts:
            try:
                os.kill(p, 0)
                alive.add(p)
            except PermissionError:
                alive.add(p)
            except OSError:
                pass
        return alive
    norm = lambda v: " ".join(str(v or "").split())
    running, seen = set(), {}
    for line in out.splitlines():
        parts = line.split(None, 1)
        if parts and parts[0].isdigit():
            running.add(int(parts[0]))
            seen[int(parts[0])] = norm(parts[1] if len(parts) > 1 else "")
    known = {p for p in running if _LSTART.match(norm(starts.get(p)))}
    same = {p for p in known if seen[p] == norm(starts[p])}
    if known and not same:
        # Not one start time matches: the format drifted, the processes did
        # not all get replaced. Fall back to the pids.
        return running
    return (running - known) | same


def tty_of_pid(pid):
    """The controlling terminal of a live process, read at the moment it is
    needed. Never recorded: a tty is recycled by the next tab once a session
    dies, and a stored one then points at somebody else's terminal."""
    try:
        out = subprocess.run(["ps", "-o", "tty=", "-p", str(int(pid))],
                             capture_output=True, text=True, timeout=3).stdout.strip()
    except Exception:
        return None
    if not out or out in ("??", "?", "-"):
        return None
    return out if out.startswith("/dev/") else f"/dev/{out}"


def app_of_pid(pid):
    """The app bundle a process runs under, by walking its ancestry: the first
    ancestor whose executable lives inside an .app. One ps call."""
    try:
        out = subprocess.run(["ps", "-Ao", "pid=,ppid=,comm="], capture_output=True,
                             text=True, timeout=3).stdout
    except Exception:
        return ""
    parent, comm = {}, {}
    for line in out.splitlines():
        parts = line.strip().split(None, 2)
        if len(parts) == 3 and parts[0].isdigit() and parts[1].isdigit():
            parent[int(parts[0])], comm[int(parts[0])] = int(parts[1]), parts[2]
    p = int(pid)
    for _ in range(32):
        c = comm.get(p, "")
        if ".app/" in c:
            return c
        p = parent.get(p, 1)
        if p <= 1:
            break
    return ""


def host_from_app(path):
    if "Visual Studio Code" in path:
        return "vscode"
    if "Cursor.app" in path or "Windsurf.app" in path or "VSCodium.app" in path:
        return "vscode-fork"
    if "Terminal.app" in path:
        return "terminal"
    if "iTerm" in path:
        return "iterm"
    if "Warp.app" in path:
        return "warp"
    return "unknown"


# ------------------------------------------------------------ claude sessions

def _read_claude_files(ctx):
    """Claude's per-process session files, unfiltered. (rows, listing_ok)."""
    found = []
    try:
        names = os.listdir(ctx.claude_dir)
    except OSError:
        return [], False
    for n in names:
        if not n.endswith(".json"):
            continue
        try:
            with open(os.path.join(ctx.claude_dir, n)) as f:
                d = json.load(f)
        except (OSError, ValueError):
            continue
        if isinstance(d, dict) and isinstance(d.get("sessionId"), str) \
                and isinstance(d.get("pid"), int):
            found.append(d)
    return found, True


def claude_entry(ctx, sid):
    """What Claude has registered for this session id, alive or not."""
    for d in _read_claude_files(ctx)[0]:
        if d["sessionId"] == sid:
            return d
    return None


def claude_sessions(ctx):
    """Running Claude Code sessions, keyed by session id.

    Read from Claude's per-process files, checked for the fields relied on.
    A file whose process is gone is a crash leftover and is skipped.
    """
    return _claude_sessions(ctx)[0]


def _claude_sessions(ctx):
    found = []
    try:
        names = os.listdir(ctx.claude_dir)
    except OSError:
        return {}, False
    readable = 0
    for n in names:
        if not n.endswith(".json"):
            continue
        try:
            with open(os.path.join(ctx.claude_dir, n)) as f:
                d = json.load(f)
        except (OSError, ValueError):
            continue
        if not isinstance(d, dict) or not isinstance(d.get("sessionId"), str) \
                or not isinstance(d.get("pid"), int):
            continue
        readable += 1
        found.append(d)

    if names and not readable and ctx.claude_dir == f"{HOME}/.claude/sessions":
        found = claude_sessions_from_cli()

    alive = ctx.live_pids({d["pid"]: d.get("procStart") for d in found})
    out = {}
    for d in found:
        if d["pid"] not in alive:
            continue
        out[d["sessionId"]] = {
            "pid": d["pid"],
            "cwd": d.get("cwd") or "",
            "name": d.get("name") or "",
            "name_source": d.get("nameSource") or "",
            "status": d.get("status") or "",
            "status_at": (d.get("statusUpdatedAt") or d.get("updatedAt") or 0) / 1000.0,
            "started": (d.get("startedAt") or 0) / 1000.0,
            "kind": d.get("kind") or "interactive",
            "proc_start": d.get("procStart"),
        }
    return out, True


def claude_sessions_from_cli():
    """The documented listing. About 0.2 s, so only used when the files fail."""
    try:
        out = subprocess.run(["claude", "agents", "--json", "--all"],
                             capture_output=True, text=True, timeout=10).stdout
        rows = json.loads(out)
    except Exception:
        return []
    found = []
    for r in rows if isinstance(rows, list) else []:
        if isinstance(r, dict) and r.get("pid") and r.get("sessionId"):
            found.append({"pid": int(r["pid"]), "sessionId": r["sessionId"],
                          "cwd": r.get("cwd"), "name": r.get("name"),
                          "status": r.get("status"), "startedAt": r.get("startedAt"),
                          "kind": r.get("kind")})
    return found


# ------------------------------------------------------------------ records

def _record_path(ctx, sid):
    return os.path.join(ctx.state_dir, f"{sid}.json")


def load_record(ctx, sid):
    try:
        with open(_record_path(ctx, sid)) as f:
            d = json.load(f)
        return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None


def load_records(ctx):
    out = {}
    try:
        names = os.listdir(ctx.state_dir)
    except OSError:
        return out
    for n in names:
        if n.endswith(".json") and not n.startswith("."):
            d = load_record(ctx, n[:-5])
            if d and d.get("sid"):
                out[d["sid"]] = d
    return out


def save_record(ctx, rec):
    os.makedirs(ctx.state_dir, exist_ok=True)
    p = _record_path(ctx, rec["sid"])
    tmp = f"{p}.{os.getpid()}.tmp"
    with open(tmp, "w") as f:
        json.dump(rec, f)
    os.replace(tmp, p)  # a reader mid-write never sees half a record


def delete_record(ctx, sid):
    try:
        os.unlink(_record_path(ctx, sid))
    except OSError:
        pass


class Lock:
    """One writer at a time. Hooks for several sessions fire concurrently."""

    def __init__(self, ctx):
        os.makedirs(ctx.state_dir, exist_ok=True)
        self.fd = os.open(os.path.join(ctx.state_dir, ".lock"), os.O_CREAT | os.O_RDWR, 0o600)

    def __enter__(self):
        fcntl.flock(self.fd, fcntl.LOCK_EX)
        return self

    def __exit__(self, *a):
        fcntl.flock(self.fd, fcntl.LOCK_UN)
        os.close(self.fd)


def new_record(sid):
    return {"v": 3, "sid": sid, "turn": "new", "reason": "", "detail": "",
            "said": "", "background": [], "crons": 0,
            "wait_since": None, "asked_at": None, "human_at": None,
            "slot": None, "cwd": "", "where": {}, "title": "", "updated": 0}


# ------------------------------------------------------------------- hooks

def first_line(text, limit=160):
    for line in (text or "").splitlines():
        line = line.strip()
        if line:
            return line[:limit]
    return ""


def is_human(prompt_text):
    p = (prompt_text or "").lstrip()
    return not p.startswith(MACHINE_PROMPTS)


def where_from_env(env):
    """Where this session's terminal lives, from what the terminal exported.

    Captured on every event because it is free here: no process walk, no
    AppleScript. The terminal itself is resolved at focus time from Claude's
    live pid, so nothing recorded here can go stale when a tty is reused.
    """
    w = {}
    for key, env_key in (("bundle", "__CFBundleIdentifier"), ("term", "TERM_PROGRAM"),
                         ("vscode_ipc", "VSCODE_IPC_HOOK_CLI")):
        if env.get(env_key):
            w[key] = env[env_key]
    node = env.get("VSCODE_GIT_ASKPASS_NODE") or ""
    m = re.match(r"(.*?\.app)/", node)
    if m:
        w["app"] = m.group(1)
    return w


def _plan_title(plan):
    """The plan's first heading, or its first line."""
    for line in (plan or "").splitlines():
        s = line.strip()
        if s.startswith("#"):
            return s.lstrip("#").strip()[:120]
    return first_line(plan, 120)


def _start_wait(rec, now):
    if rec.get("wait_since") is None:
        rec["wait_since"] = now
    rec["asked_at"] = now


def _answered(rec, now):
    rec["human_at"] = now
    rec["wait_since"] = None
    rec["asked_at"] = None
    rec["slot"] = None


def _tasks(payload):
    out = []
    for t in payload.get("background_tasks") or []:
        if not isinstance(t, dict):
            continue
        status = str(t.get("status") or "").lower()
        if status not in RUNNING:
            continue
        out.append({"id": t.get("id"), "type": str(t.get("type") or "").lower(),
                    "what": first_line(t.get("description") or t.get("name")
                                       or t.get("command") or "", 80)})
    return out


def handle_hook(ctx, payload, env, at=None):
    """Record one hook event. Returns the actions to carry out: sounds,
    banners to show and banners to take down.

    at: when Claude fired the event. Hooks run in the background and can be
    processed out of order; `at` is how a late one is recognised."""
    sid = payload.get("session_id")
    if not sid or payload.get("agent_id"):
        # Subagents fire the main thread's events too. Counting them would make
        # a session running three agents report itself waiting three times.
        return []
    event = payload.get("hook_event_name") or ""
    now = ctx.now()
    at = now if at is None else at
    actions = []
    alert = None

    with Lock(ctx):
        rec = load_record(ctx, sid) or new_record(sid)
        rec["cwd"] = payload.get("cwd") or rec.get("cwd") or ""
        if payload.get("transcript_path"):
            rec["transcript"] = payload["transcript_path"]
        if payload.get("session_title"):
            rec["title"] = payload["session_title"]
        where = where_from_env(env)
        if where:
            rec["where"] = {**rec.get("where", {}), **where}
        entry = claude_entry(ctx, sid)
        if entry:
            rec["pid"] = entry["pid"]
            rec["proc_start"] = entry.get("procStart")
            if entry.get("name"):
                rec["name"] = entry["name"]

        if event == "SessionEnd":
            # Kept, not deleted: a banner click for this session must be able
            # to say it ended and offer to resume it, rather than land on
            # whichever session happens to be alive.
            rec.update(turn="ended", ended_at=now, end_reason=payload.get("reason") or "",
                       slot=None, updated=now)
            save_record(ctx, rec)
            return [{"op": "dismiss", "sid": sid}]

        if event == "SessionStart":
            if payload.get("source") != "compact" or rec["turn"] == "new":
                rec.update(turn="new", reason="", detail="", background=[])
                _answered(rec, now)
                rec["human_at"] = None
            actions.append({"op": "warm"})

        elif event == "UserPromptSubmit":
            rec.update(turn="running", reason="", detail="", background=[])
            if is_human(payload.get("prompt")):
                _answered(rec, now)
            actions.append({"op": "dismiss", "sid": sid})

        elif event in ("Stop", "StopFailure") and rec["turn"] == "running" \
                and (rec.get("event_at") or 0) > at:
            # The next turn began before this Stop was processed (a task
            # notification or a queued prompt started it at once).
            return []

        elif event in ("Stop", "StopFailure"):
            rec["said"] = first_line(payload.get("last_assistant_message")) or rec.get("said", "")
            rec["crons"] = len(payload.get("session_crons") or [])
            if rec["turn"] == "waiting" and rec["reason"] in ("question", "plan"):
                pass  # still unanswered: the turn ended around it
            else:
                tasks = _tasks(payload)
                rec["background"] = tasks
                if event == "StopFailure":
                    rec.update(turn="stopped", reason="finished",
                               detail=first_line(payload.get("error")) or "stopped on an error")
                    _start_wait(rec, now)
                    alert = "finished"
                elif tasks:
                    rec.update(turn="background", reason="", detail="")
                else:
                    rec.update(turn="stopped", reason="finished", detail="")
                    _start_wait(rec, now)
                    alert = "finished"

        elif event == "Notification":
            kind = payload.get("notification_type") or ""
            if kind in ("permission_prompt", "elicitation_dialog", "elicitation_url_dialog"):
                rec.update(turn="waiting", reason="permission",
                           detail=first_line(payload.get("message")))
                _start_wait(rec, now)
                alert = "permission"
            elif kind == "idle_prompt":
                # Claude's own "a minute since the turn ended, nothing typed, no
                # background agent running". It confirms a pause that was held
                # back for a shell; after an alert already sent it is a repeat.
                # After Esc (no Stop, turn still "running") you were at the
                # terminal, so it is no news.
                if rec["turn"] == "background":
                    rec.update(turn="stopped", reason="finished", detail="")
                    _start_wait(rec, now)
                    alert = "finished"
                else:
                    return []
            else:
                return []   # 14 types, most of them not this session being blocked

        elif event == "PreToolUse" and payload.get("tool_name") in ("AskUserQuestion", "ExitPlanMode"):
            tool = payload["tool_name"]
            ti = payload.get("tool_input") or {}
            if tool == "AskUserQuestion":
                qs = ti.get("questions") or []
                q = qs[0].get("question") if qs and isinstance(qs[0], dict) else ""
                rec.update(turn="waiting", reason="question", detail=first_line(q))
                alert = "question"
            else:
                rec.update(turn="waiting", reason="plan", detail=_plan_title(ti.get("plan")))
                alert = "plan"
            _start_wait(rec, now)

        elif event in ("PostToolUse", "PostToolUseFailure") and \
                payload.get("tool_name") in ("AskUserQuestion", "ExitPlanMode"):
            # You answered the question or the plan: the session runs again.
            rec.update(turn="running", reason="", detail="")
            _answered(rec, now)
            actions.append({"op": "dismiss", "sid": sid})

        else:
            return []

        rec["updated"] = now
        rec["event_at"] = max(rec.get("event_at") or 0, at)
        save_record(ctx, rec)

        if alert:
            actions += _alert_actions(ctx, sid, alert)
    return actions


def _alert_actions(ctx, sid, reason):
    cue = CUE.get(reason, "done")
    out = [{"op": "sound", "cue": cue}]
    settled = []
    rows = snapshot(ctx, locked=True, settled=settled)
    out += [{"op": "dismiss", "sid": s} for s in settled if s != sid]
    row = next((r for r in rows if r["sid"] == sid), None)
    if row is None:
        return out
    out.append({"op": "banner", "sid": sid, "reason": reason, "row": row})
    return out


# ---------------------------------------------------------------- snapshot

def _git_head(cwd):
    """Repo root and branch, read straight from .git: no git process."""
    d = cwd
    for _ in range(40):
        if not d or d == "/":
            break
        g = os.path.join(d, ".git")
        if os.path.isdir(g) or os.path.isfile(g):
            gitdir = g
            if os.path.isfile(g):
                try:
                    with open(g) as f:
                        m = re.match(r"gitdir:\s*(.+)", f.read().strip())
                    if m:
                        gitdir = os.path.join(d, m.group(1))
                except OSError:
                    pass
            branch = ""
            try:
                with open(os.path.join(gitdir, "HEAD")) as f:
                    head = f.read().strip()
                branch = head[16:] if head.startswith("ref: refs/heads/") else head[:7]
            except OSError:
                pass
            return d, branch
        d = os.path.dirname(d)
    return cwd, ""


def _derive(rec, cs, now, park_after):
    """(state, reason) for one session from its record and Claude's status."""
    status = (cs or {}).get("status", "")
    status_at = (cs or {}).get("status_at", 0)
    turn = rec.get("turn", "new") if rec else None
    reason = rec.get("reason", "") if rec else ""
    rec_at = rec.get("updated", 0) if rec else 0

    if status == "waiting":
        return "needs_you", (reason if turn == "waiting" else "permission")

    claude_newer = status in ("busy", "idle", "shell") and status_at > rec_at
    if rec is None:
        return ("working" if status == "busy" else "idle"), ""

    if claude_newer and status == "busy":
        return "working", ""
    if claude_newer and status in ("idle", "shell"):
        if turn in ("running", "waiting"):
            return "idle", ""          # interrupted: you pressed Esc, you are there
        if turn == "background" and status == "idle":
            turn, reason = "stopped", "finished"

    if turn == "running":
        return "working", ""
    if turn == "background":
        return "background", ""
    if turn == "waiting":
        return "needs_you", reason
    if turn == "stopped":
        # From the latest finish, not the first unanswered one: a session that
        # keeps finishing again by itself (loops, background results) is not
        # "left alone".
        since = rec.get("asked_at") or rec.get("wait_since") or rec_at
        if reason == "finished" and now - since > park_after:
            return "parked", reason
        return "needs_you", reason or "finished"
    return "idle", ""


def snapshot(ctx, locked=False, settled=None):
    """Every running session, most urgent first.

    settled: if a list, receives the ids of sessions found answered in the
    terminal since the last look, whose banners should come down."""
    if not locked:
        with Lock(ctx):
            return snapshot(ctx, locked=True, settled=settled)

    now = ctx.now()
    sessions, listed = _claude_sessions(ctx)
    records = load_records(ctx)

    # Records of sessions gone for a week are dropped. Only when the listing
    # itself worked: an unreadable directory must not look like "all dead".
    if listed:
        for sid, rec in list(records.items()):
            if sid not in sessions and now - (rec.get("updated") or 0) > RECORD_TTL:
                delete_record(ctx, sid)
                del records[sid]

    for sid, cs in sessions.items():
        rec = records.get(sid)
        if rec and rec.get("turn") == "waiting" and cs.get("status") in ("busy", "idle", "shell") \
                and (cs.get("status_at") or 0) > (rec.get("updated") or 0):
            # A permission granted inline, or Esc on a question, fires no hook.
            # Claude leaving its waiting state is the answer. `updated` is
            # left alone so Claude's newer status keeps describing the present.
            rec.update(turn="running", reason="", detail="", wait_since=None,
                       asked_at=None, slot=None, human_at=cs.get("status_at"))
            save_record(ctx, rec)
            if settled is not None:
                settled.append(sid)

    rows = []
    for sid, cs in sessions.items():
        rec = records.get(sid)
        state, reason = _derive(rec, cs, now, ctx.park_after)
        cwd = (rec or {}).get("cwd") or cs.get("cwd") or ""
        root, branch = _git_head(cwd)
        name = cs.get("name") or (rec or {}).get("title") or os.path.basename(root)
        wait_since = (rec or {}).get("wait_since") or ((rec or {}).get("updated") if state in ("needs_you", "parked") else None)
        if wait_since is None and state in ("needs_you", "parked"):
            wait_since = cs.get("status_at")
        rows.append({
            "sid": sid,
            "pid": cs["pid"],
            "name": name,
            "named_by_you": cs.get("name_source") == "user",
            "project": os.path.basename(root.rstrip("/")) or "?",
            "root": root,
            "branch": branch,
            "cwd": cwd,
            "state": state,
            "reason": reason,
            "detail": (rec or {}).get("detail", ""),
            "said": (rec or {}).get("said", ""),
            "background": (rec or {}).get("background", []) if state == "background" else [],
            "crons": (rec or {}).get("crons", 0),
            "wait_since": wait_since,
            "waited": (now - wait_since) if wait_since else 0,
            "asked_at": (rec or {}).get("asked_at"),
            "last_activity": max((rec or {}).get("updated") or 0, cs.get("status_at") or 0),
            "claude_status": cs.get("status", ""),
            "proc_start": cs.get("proc_start"),
            "slot": None,
            "where": (rec or {}).get("where", {}),
        })

    _assign_slots(ctx, rows, records)

    band = {"needs_you": 0, "background": 1, "working": 2, "idle": 3, "parked": 4}
    rows.sort(key=lambda r: (band.get(r["state"], 5),
                             r["slot"] if r["slot"] is not None else 99,
                             -(r["waited"] or 0)))
    return rows


def _assign_slots(ctx, rows, records):
    """A number per waiting session, kept until you answer it.

    The lowest free number is handed out first, so 1 stays the reflex. A
    session keeps its number while it works through background results
    without you, because you have still not answered it.
    """
    held = {}
    for r in rows:
        rec = records.get(r["sid"])
        if not rec:
            continue
        keeps = rec.get("wait_since") is not None and r["state"] != "parked"
        if keeps and rec.get("slot") and rec["slot"] not in held.values():
            held[r["sid"]] = rec["slot"]

    waiting = sorted((r for r in rows if r["state"] == "needs_you"),
                     key=lambda r: r["wait_since"] or 0)
    for r in waiting:
        if r["sid"] not in held:
            n = 1
            while n in held.values():
                n += 1
            held[r["sid"]] = n

    for r in rows:
        r["slot"] = held.get(r["sid"]) if r["state"] == "needs_you" else None
        rec = records.get(r["sid"])
        want = held.get(r["sid"])
        if rec is not None and rec.get("slot") != want:
            rec["slot"] = want
            save_record(ctx, rec)


# -------------------------------------------------------------------- focus

def host_of(where):
    """Which app owns a session's terminal, from what its terminal exported."""
    b = (where or {}).get("bundle", "")
    t = (where or {}).get("term", "")
    if b in VSCODE_BUNDLES or (t == "vscode" and not b):
        return "vscode"
    if t == "vscode":
        return "vscode-fork"      # Cursor and friends set TERM_PROGRAM=vscode too
    if b == "com.apple.Terminal" or t == "Apple_Terminal":
        return "terminal"
    if b == "com.googlecode.iterm2" or t == "iTerm.app":
        return "iterm"
    if b.startswith("dev.warp") or t == "WarpTerminal":
        return "warp"
    return "unknown"


def vscode_windows(ctx):
    """Every open VS Code window, as its extension last published it."""
    out = []
    try:
        names = os.listdir(ctx.vscode_dir)
    except OSError:
        return out
    for n in names:
        if not n.endswith(".json"):
            continue
        try:
            with open(os.path.join(ctx.vscode_dir, n)) as f:
                d = json.load(f)
        except (OSError, ValueError):
            continue
        if isinstance(d, dict) and isinstance(d.get("pid"), int):
            out.append(d)
    alive = ctx.live_pids({d["pid"]: None for d in out})
    return [d for d in out if d["pid"] in alive]


def _window_for(ctx, tty, cwd):
    for w in vscode_windows(ctx):
        if tty and tty in (w.get("ttys") or {}):
            folders = [f for f in (w.get("folders") or []) if f]
            best = next((f for f in folders if cwd and (cwd + "/").startswith(f.rstrip("/") + "/")),
                        folders[0] if folders else "")
            return {"pid": w["pid"], "folders": folders, "workspace": w.get("workspace"),
                    "open": w.get("workspace") or best}
    return None


def _target(ctx, sid, pid, rec, row=None):
    where = (rec or {}).get("where") or (row or {}).get("where") or {}
    host = host_of(where)
    if host == "unknown" and pid:
        # No hook has recorded this session yet (it predates the install, say).
        # Its process tree still says which app it runs in.
        app = ctx.app_of(pid)
        host = host_from_app(app)
        m = re.match(r"(.*?\.app)/", app)
        if m and host in ("vscode", "vscode-fork"):
            where = {**where, "app": m.group(1)}
    tty = ctx.tty_of(pid) if pid else None
    cwd = (row or {}).get("cwd") or (rec or {}).get("cwd") or ""
    t = {"kind": host if host in ("vscode", "terminal", "iterm") else "app",
         "sid": sid, "pid": pid, "tty": tty, "host": host, "cwd": cwd,
         "bundle": where.get("bundle", ""),
         "name": (row or {}).get("name") or (rec or {}).get("title") or os.path.basename(cwd)}
    if host == "unknown":
        t["kind"] = "unknown"
    if host in ("vscode", "vscode-fork"):
        t["kind"] = "vscode"
        t["window"] = _window_for(ctx, tty, cwd)
        t["app"] = where.get("app") or DEFAULT_VSCODE_APP
        t["ipc"] = where.get("vscode_ipc", "")
    return t


def resolve(ctx, sid=None, slot=None, latest=False):
    """Where a jump should land. Never a different session than the one asked
    for: a session that has ended is reported as ended, with what is needed to
    resume it, instead of being swapped for whichever one is still alive."""
    rows = snapshot(ctx)
    row = None
    if slot is not None:
        row = next((r for r in rows if r["slot"] == slot), None)
    elif latest:
        waiting = [r for r in rows if r["state"] == "needs_you"]
        row = max(waiting, key=lambda r: r["asked_at"] or r["wait_since"] or 0, default=None)
    elif sid:
        row = next((r for r in rows if r["sid"] == sid), None)

    if row:
        return _target(ctx, row["sid"], row["pid"], load_record(ctx, row["sid"]), row)

    if sid:
        rec = load_record(ctx, sid)
        pid = (rec or {}).get("pid")
        # /clear and /resume end a session id inside the same process: the
        # terminal is still there, running its successor.
        if pid and pid in ctx.live_pids({pid: (rec or {}).get("proc_start")}):
            return _target(ctx, sid, pid, rec)
        where = (rec or {}).get("where") or {}
        return {"kind": "ended", "sid": sid, "cwd": (rec or {}).get("cwd", ""),
                "name": (rec or {}).get("name") or (rec or {}).get("title")
                        or os.path.basename((rec or {}).get("cwd", "")) or sid[:8],
                "host": host_of(where), "where": where}
    return {"kind": "none"}


# ------------------------------------------------------------- housekeeping

def tidy_candidates(ctx):
    """Sessions set aside: a finish you parked, or a session idle for as long.
    Never one that is working, has background work, or is waiting on you now."""
    return [r for r in snapshot(ctx) if is_set_aside(ctx, r)]


def is_set_aside(ctx, r):
    # A background shell (a dev server, a watcher) dies with its session, so a
    # session that still has one is never offered, however long it sat idle.
    if r.get("claude_status") == "shell":
        return False
    now = ctx.now()
    return r["state"] == "parked" or (
        r["state"] == "idle" and now - (r["last_activity"] or now) > ctx.park_after)


def mark_closed(ctx, rows):
    """Record what resuming will need, before the processes are told to quit.
    A session no hook has seen has no record yet, so one is written now."""
    now = ctx.now()
    with Lock(ctx):
        for r in rows:
            rec = load_record(ctx, r["sid"]) or new_record(r["sid"])
            where = rec.get("where") or {}
            if host_of(where) == "unknown" and r.get("pid"):
                app = ctx.app_of(r["pid"])
                bundle = {"vscode": "com.microsoft.VSCode", "terminal": "com.apple.Terminal",
                          "iterm": "com.googlecode.iterm2"}.get(host_from_app(app))
                if bundle:
                    where = {**where, "bundle": bundle}
            rec.update(turn="ended", ended_at=now, end_reason="tidy", slot=None,
                       cwd=r.get("cwd") or rec.get("cwd", ""), name=r.get("name") or rec.get("name", ""),
                       pid=r.get("pid"), proc_start=r.get("proc_start") or rec.get("proc_start"),
                       where=where, updated=now)
            save_record(ctx, rec)
