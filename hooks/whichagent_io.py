"""whichagent's hands: play the cue, show the banner, move the focus.

Everything here acts on the desktop, so none of it is unit tested; the
decisions it carries out are made in whichagent_core and tested there. Each
function reports honestly whether it did what was asked.
"""

import json
import os
import shlex
import subprocess
import sys
import time

HOME = os.path.expanduser("~")
HOOKS = os.path.dirname(os.path.abspath(__file__))
SOUNDS = os.path.join(os.path.dirname(HOOKS), "sounds") if os.path.isdir(
    os.path.join(os.path.dirname(HOOKS), "sounds")) else f"{HOME}/.claude/sounds"

# One fixed place for the banner daemon's pipe. TMPDIR differs between a hook
# and a login item started by launchd, so a TMPDIR path is two different
# places and the menu bar could never reach the banners.
RUN = os.environ.get("WHICHAGENT_RUN_DIR") or f"{HOME}/.claude/cache/whichagent"
HUD_FIFO = os.path.join(RUN, "hud.fifo")
HUD_PID = os.path.join(RUN, "hud.pid")

# hitplay keeps its own TMPDIR location; only hooks ever talk to it.
HIT_DIR = os.path.join(os.environ.get("TMPDIR") or "/tmp", "agent-sound")


def _pid_alive(pidfile):
    try:
        with open(pidfile) as f:
            pid = int(f.read().strip() or 0)
        if pid <= 0:
            return False
        os.kill(pid, 0)
        return True
    except (OSError, ValueError):
        return False


def _write_fifo(path, line):
    """Write without ever blocking: a FIFO with no reader would hang open()."""
    try:
        fd = os.open(path, os.O_WRONLY | os.O_NONBLOCK)
    except OSError:
        return False
    try:
        os.write(fd, line.encode())
        return True
    except OSError:
        return False
    finally:
        os.close(fd)


# --------------------------------------------------------------------- sound

def _sound_file(cue, conf):
    override = conf.get(f"AGENT_SOUND_CLAUDE_{cue.upper()}")
    for p in (override, f"{SOUNDS}/claude-{cue}.wav", f"{SOUNDS}/default-{cue}.wav",
              f"{SOUNDS}/claude-done.wav", f"{SOUNDS}/default-done.wav"):
        if p and os.path.isfile(p):
            return p
    return None


def warm(conf):
    """Start the audio daemon so the first cue of a session lands on time."""
    if conf.get("AGENT_SOUND_MUTE"):
        return
    exe = os.path.join(SOUNDS, "hitplay")
    if os.access(exe, os.X_OK) and not _pid_alive(os.path.join(HIT_DIR, "hitplay.pid")):
        subprocess.Popen([exe, "--daemon", SOUNDS], stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)


def play(cue, conf):
    if conf.get("AGENT_SOUND_MUTE"):
        return False
    path = _sound_file(cue, conf)
    if not path:
        return False
    vol = conf.get("AGENT_SOUND_VOLUME") or "1"
    if _pid_alive(os.path.join(HIT_DIR, "hitplay.pid")) and \
            _write_fifo(os.path.join(HIT_DIR, "hit.fifo"), f"{path}\t{vol}\n"):
        return True
    warm(conf)
    subprocess.Popen(["afplay", "-v", str(vol), "-q", "1", path],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)
    return True


# -------------------------------------------------------------------- banner

def _hud_exe():
    return os.path.join(SOUNDS, "agenthud")


def hud_send(msg, start=True):
    """Hand one message to the banner daemon, starting it when asked to."""
    line = json.dumps(msg, ensure_ascii=False) + "\n"
    if _pid_alive(HUD_PID) and _write_fifo(HUD_FIFO, line):
        return True
    if not start:
        return False
    exe = _hud_exe()
    if not os.access(exe, os.X_OK):
        return False
    os.makedirs(RUN, exist_ok=True)
    subprocess.Popen([exe, "--daemon"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)
    for _ in range(120):                 # a cold AppKit start can take seconds
        time.sleep(0.05)
        if _pid_alive(HUD_PID) and _write_fifo(HUD_FIFO, line):
            return True
    return False


def _icon_for(root):
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location("agent_icon", os.path.join(HOOKS, "agent-icon.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod.icon_path(root)
    except Exception:
        return ""


REASON_TEXT = {
    "finished": "Finished",
    "question": "Asks you",
    "plan": "Plan ready",
    "permission": "Needs permission",
}
EVENT_OF = {"finished": "done", "question": "input", "permission": "input", "plan": "plan"}


def self_argv(*args):
    """How the banner and the menu bar call back into whichagent, with no PATH
    or login shell involved: an absolute interpreter and an absolute script."""
    script = os.path.join(HOOKS, "whichagent")
    if not os.path.isfile(script):
        script = os.path.join(os.path.dirname(HOOKS), "whichagent")
    return [sys.executable or "/usr/bin/python3", script, *args]


def banner(row, reason, conf):
    if conf.get("AGENT_NOTIFY_DISABLE"):
        return False
    if reason == "finished" and conf.get("AGENT_NOTIFY_ONLY_BLOCKING") == "1":
        return False
    what = REASON_TEXT.get(reason, reason)
    text = row.get("detail") or row.get("said") or ""
    subtitle = f"{what}: {text}" if text else what
    where = row.get("project") or ""
    if row.get("branch"):
        where = f"{where} · {row['branch']}"
    sticky = reason != "finished" and conf.get("AGENT_NOTIFY_STICKY", "1") != "0"
    ring_key = "AGENT_HUD_RING_" + "".join(
        c if c.isalnum() else "_" for c in (row.get("project") or "").upper())
    msg = {
        "op": "show",
        "sid": row["sid"],
        "slot": row.get("slot"),
        "title": row.get("name") or row.get("project") or "Claude Code",
        "subtitle": subtitle,
        "body": where,
        "event": EVENT_OF.get(reason, "done"),
        "icon": _icon_for(row.get("root") or row.get("cwd") or ""),
        "seed": row.get("root") or "",
        "ring": conf.get(ring_key, ""),
        "secs": -1 if sticky else 6,
        "click": self_argv("focus", "--sid", row["sid"]),
        "test": conf.get("AGENT_NOTIFY_TEST", "") not in ("", "0"),
    }
    return hud_send(msg)


def dismiss(sid):
    return hud_send({"op": "dismiss", "sid": sid}, start=False)


def notice(title, subtitle, click=None, secs=8, event="ended"):
    return hud_send({"op": "show", "sid": f"notice-{time.time()}", "slot": None,
                     "title": title, "subtitle": subtitle, "body": "", "event": event,
                     "icon": "", "seed": title, "ring": "", "secs": secs,
                     "click": click or [], "test": False})


def run_actions(actions, conf):
    for a in actions:
        try:
            if a["op"] == "warm":
                warm(conf)
            elif a["op"] == "sound":
                play(a["cue"], conf)
            elif a["op"] == "banner":
                banner(a["row"], a["reason"], conf)
            elif a["op"] == "dismiss":
                dismiss(a["sid"])
        except Exception:
            pass   # a notification failing must never surface in the session


# --------------------------------------------------------------------- focus

def _osa(script, timeout=5):
    try:
        r = subprocess.run(["osascript", "-"], input=script, capture_output=True,
                           text=True, timeout=timeout)
        return r.stdout.strip()
    except Exception:
        return ""


def _as_str(s):
    return '"' + (s or "").replace("\\", "\\\\").replace('"', '\\"') + '"'


def focus_terminal_tab(tty):
    if not tty:
        return False
    return _osa(f'''
tell application "Terminal"
  repeat with w in windows
    try
      repeat with t in tabs of w
        if (tty of t) is {_as_str(tty)} then
          set selected tab of w to t
          set index of w to 1
          activate
          return "true"
        end if
      end repeat
    end try
  end repeat
  return "false"
end tell''') == "true"


def terminal_has_tty(tty):
    if not tty:
        return False
    out = _osa('''
tell application "Terminal"
  set out to ""
  repeat with w in windows
    try
      repeat with t in tabs of w
        set out to out & (tty of t) & linefeed
      end repeat
    end try
  end repeat
  return out
end tell''')
    return tty in out.split()


def _code_cli(app):
    for p in (os.path.join(app or "", "Contents/Resources/app/bin/code"),
              "/Applications/Visual Studio Code.app/Contents/Resources/app/bin/code",
              "/usr/local/bin/code", "/opt/homebrew/bin/code"):
        if p and os.access(p, os.X_OK):
            return p
    return None


def _code_open(app, path):
    """Raise the VS Code window that has `path` open (its root folder or its
    workspace file). VS Code focuses an existing window for an exact match and
    only opens a new one when none has it."""
    cli = _code_cli(app)
    if not cli or not path:
        return False
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("VSCODE_", "ELECTRON_"))}
    try:
        subprocess.run([cli, path], env=env, timeout=10,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    except Exception:
        return False


def _vscode_request(vscode_dir, ext_pid, payload):
    """Ask one specific window's extension to act. The extension watches its
    own request file, so this reaches exactly that window and no other."""
    os.makedirs(vscode_dir, exist_ok=True)
    p = os.path.join(vscode_dir, f"{ext_pid}.request")
    tmp = f"{p}.{os.getpid()}.tmp"
    with open(tmp, "w") as f:
        json.dump({**payload, "ts": time.time()}, f)
    os.replace(tmp, p)


def _activate(bundle):
    if bundle:
        subprocess.run(["open", "-b", bundle], stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL)


def focus(target, ctx):
    """Carry out a resolved jump. Returns (ok, message)."""
    kind = target.get("kind")
    name = target.get("name") or "session"

    if kind == "none":
        return False, "nothing is waiting under that number"

    if kind == "ended":
        notice(f"{name} has ended",
               "Click to resume it in a new terminal",
               click=self_argv("resume", target["sid"]), secs=10)
        return False, f"{name} has ended; `whichagent resume {target['sid']}` reopens it"

    if kind == "terminal":
        if focus_terminal_tab(target.get("tty")):
            return True, f"{name}: Terminal tab {target['tty']}"
        return False, f"{name}: no Terminal tab shows {target.get('tty')}"

    if kind == "vscode":
        win = target.get("window")
        if win:
            _code_open(target.get("app"), win.get("open"))
            _vscode_request(ctx.vscode_dir, win["pid"], {"action": "focus", "tty": target.get("tty")})
            return True, f"{name}: VS Code window {win.get('open')}, terminal {target.get('tty')}"
        # The extension is not running in any window that owns this terminal
        # (not installed yet, or a window opened before it was). Best effort,
        # and said to be.
        _activate(target.get("bundle") or "com.microsoft.VSCode")
        from whichagent_core import _git_head
        root = _git_head(target.get("cwd") or "")[0]
        if root and os.path.isdir(root):
            _code_open(target.get("app"), root)
        subprocess.run(["open", f"vscode://local.claude-terminal-focus/focus?tty={target.get('tty') or ''}"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return False, f"{name}: raised VS Code, but no window has reported owning {target.get('tty')}"

    if kind == "unknown":
        if focus_terminal_tab(target.get("tty")):
            return True, f"{name}: Terminal tab {target['tty']}"
        return False, f"{name}: could not tell which app its terminal is in"

    # iTerm, Warp and anything else: the app, not the tab.
    _activate(target.get("bundle"))
    return False, f"{name}: brought {target.get('host')} forward (tab not addressable)"


def resume(ctx, sid, cwd, host):
    """Reopen an ended session in a new terminal, in its own folder."""
    cmd = f"cd {shlex.quote(cwd)} && claude --resume {shlex.quote(sid)}" if cwd and os.path.isdir(cwd) \
        else f"claude --resume {shlex.quote(sid)}"
    if host in ("vscode", "vscode-fork"):
        from whichagent_core import vscode_windows
        wins = vscode_windows(ctx)
        best = None
        for w in wins:
            for f in w.get("folders") or []:
                if cwd and (cwd + "/").startswith(f.rstrip("/") + "/"):
                    best = w
        best = best or (wins[0] if wins else None)
        if best:
            _code_open(None, best.get("workspace") or (best.get("folders") or [""])[0])
            _vscode_request(ctx.vscode_dir, best["pid"],
                            {"action": "resume", "sid": sid, "cwd": cwd})
            return True, "resuming in a new VS Code terminal"
    _osa(f'tell application "Terminal"\n  do script {_as_str(cmd)}\n  activate\nend tell')
    return True, "resuming in a new Terminal window"
