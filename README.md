# whichagent

![macOS only](https://img.shields.io/badge/platform-macOS%20only-000000?logo=apple&logoColor=white)
![License MIT](https://img.shields.io/badge/license-MIT-blue)
![Claude Code](https://img.shields.io/badge/for-Claude%20Code-6c47ff)

**Which session wants me, what does it want, and take me back to it.**

For people who run many Claude Code sessions at once. whichagent tells you when
a session is actually waiting on you, shows what it wants before you switch to
it, and takes you to its exact terminal with one keystroke, including the right
integrated terminal in the right VS Code window.

> **macOS only, and not portable in principle.** The audio engine is AVAudioEngine, the
> banner is an AppKit window, the menu bar item is AppKit, and focus goes through
> AppleScript and a VS Code extension. There is no Linux or Windows path.

## Install

Needs the Xcode Command Line Tools (`xcode-select --install`). Nothing else.

```sh
git clone https://github.com/lordvojta/whichagent
cd whichagent
make
./install.sh
```

Then reload each open VS Code window once (⌘⇧P, *Developer: Reload Window*), so
it starts reporting which terminals it owns. Terminals survive a reload.

`install.sh` merges into your existing `~/.claude/settings.json` and backs it up
first. It never touches hooks it did not add. `./install.sh --dry-run` shows what
it would do; `--uninstall` removes only its own entries. At the end it runs
`whichagent doctor`, which you can run any time to check every part is wired.

You compile the helpers yourself, so macOS never asks you to trust an unsigned
binary from the internet.

## When it tells you something

Only when a session is really waiting on you:

| what happened | sound | banner | counts on the badge |
|---|---|---|---|
| a turn finished and nothing is still running | done | ✓ | ✓ |
| Claude asked you a question | input | ✓ (the question) | ✓ |
| a plan is ready for review | plan | ✓ (its title) | ✓ |
| a permission prompt is waiting | input | ✓ | ✓ |
| a turn ended but subagents, workflows or shells are still running | none | none | no, shown as *background* |
| a finished turn you have left for 4 hours | none | none | no, moved to *parked* |

A turn that ends while subagents are still running will wake up by itself when
they report back, so it is not waiting on you and stays quiet. A shell left
running (a dev server) never reports back, so Claude's own idle signal, about a
minute later, turns that pause into "finished".

Answering a session anywhere (typing in it, answering its question, approving
its plan) takes its banner down.

## What you get

**A number per waiting session.** The first session to need you is 1, the next
is 2, and a session keeps its number until you answer it. The same number is on
its banner, in the menu bar, on the board, and on the key that jumps to it.

**A banner that says what it wants.** Bottom right, one per session: the
session's name, what it said or asked, the project and branch, and the
project's own icon in a ring coloured per repo. A newer event for the same
session replaces its banner instead of stacking another.

**A menu bar count.** How many sessions are waiting on you, and once the oldest
has waited five minutes, how long (`2 · 14m`). The menu lists each one with
what it said or asked, so you can choose which to answer first without visiting
them all.

**A board in the terminal.**

```
  2 need you   4 working   9 idle   1 parked

   1 ● checkout-retry-fix   acme-web   main          asks you      4m  Which payment provider should the retry use?
   2 ● billing-split        acme-api   feat/billing  plan ready    1m  Split the billing module

     ◐ search-ranking       acme-site  main          background        3 tasks running: Review ranking, Write tests, …
     ▸ docs-refresh         acme-docs  main          working
```

`whichagent watch` keeps it open in a split, `whichagent dash` shows what every
working session is doing in its own words. Both redraw when something changes,
not on a timer.

**Keys that take you back**, bound by physical key position so they work on any
keyboard layout:

| | |
|---|---|
| `⌘⌃1` … `⌘⌃9` | jump to the session with that number |
| `⌘⌃↩` | jump to the session that asked most recently |
| `⌘⌃⌫` | dismiss every banner |
| `⌘⌃W` | open the menu |

**Housekeeping, when you ask for it.** Sessions you have left alone for longer
than `AGENT_PARK_HOURS` (finished and parked, or idle and never used) are
offered under *Close N sessions left alone…* in the menu, and by
`whichagent tidy`. Nothing is closed without your confirmation, a session with a
background shell (a dev server) is never offered, and every closed session can
be reopened with `claude --resume`.

If the session you jump to has ended, whichagent says so and offers to resume
it in a new terminal in its own folder (`claude --resume`), instead of taking
you to some other session.

## Commands

```sh
whichagent                 # the board
whichagent watch           # the board, live
whichagent dash            # what every session is doing
whichagent focus 2         # same as ⌘⌃2
whichagent resume <id>     # reopen an ended session
whichagent tidy            # close sessions left alone, after asking
whichagent doctor          # check the wiring
```

The command lives at `~/.claude/hooks/whichagent`; add that folder to your PATH
or alias it.

## Configure

Optional. Defaults are the intended experience. Edit `~/.claude/agent-sound.conf`.

| | default | |
|---|---|---|
| `AGENT_PARK_HOURS` | `4` | a finished turn left this long stops counting |
| `AGENT_HUD_WIDTH` / `_HEIGHT` | `320` / `80` | banner size (`68` high without hints) |
| `AGENT_HUD_SCALE` | `1.0` | scales box **and text** together |
| `AGENT_HUD_ANCHOR_BOTTOM` | `1` | `0` puts the stack top right |
| `AGENT_HUD_HINTS` | `1` | key hint line |
| `AGENT_NOTIFY_DISABLE` | `0` | sound only, no banner |
| `AGENT_NOTIFY_ONLY_BLOCKING` | `0` | `1` skips "finished" banners, keeps questions, plans, permissions |
| `AGENT_NOTIFY_STICKY` | `1` | question, plan and permission banners stay until answered |
| `AGENT_SOUND_MUTE` | `0` | no sound |
| `AGENT_HUD_RING_<REPO>` | unset | pin a repo's ring colour, e.g. `AGENT_HUD_RING_ACME_WEB="#6df2af"` |

Banner settings take effect on the next banner; nothing needs restarting. To
make banners smaller, reduce `AGENT_HUD_HEIGHT`, not `AGENT_HUD_SCALE`, which
shrinks the text too.

## How it works

**One core, two sources.** `hooks/whichagent_core.py` is the only place that
decides what a session is doing. It joins Claude Code's own list of running
sessions (`~/.claude/sessions`: alive or not, busy or idle, the session's name)
with a small record per session written by the hook (why it is waiting, what is
still running in the background, since when, its number). Whichever changed
more recently wins. That is how an Esc interrupt, which fires no hook, still
stops a session from showing as "working" forever. The hook, the board, the
menu bar and the banners all ask the same core, so they cannot disagree.

**Nothing waits on whichagent.** Every hook entry is `async`, so Claude Code
never waits for it; the whole hook takes about 60 ms of background work. The
menu bar item is woken by the operating system when a session's status
changes, not by a polling timer.

**Focus by the live process.** A jump reads the session's terminal from Claude
Code's live process at that moment. Nothing recorded earlier is trusted, because
a terminal's tty is reused by the next tab once a session ends. In VS Code, the
bundled extension tells whichagent which window owns which terminal. whichagent
raises that window and asks that window's extension, and no other, to show the
terminal. A `vscode://` link cannot do this: it is delivered to whichever window
macOS picks.

`docs/design.md` has the details, and `docs/checklist.md` is the manual check
for the parts that need a real desktop.

## Limits

- **macOS only.** See the note at the top.
- **Claude Code's session list is not a documented interface.** Its shape is
  checked on every read, and the documented `claude agents --json` is the
  fallback when it changes.
- **VS Code windows with no folder open** cannot be raised by folder, so a jump
  shows the terminal but may leave another window in front.
- **Per-tab focus is Terminal.app and VS Code only.** Warp and iTerm get
  window-level focus.
- **Codex, opencode and Warp** still get the sound and a banner through the
  earlier scripts (`agent-sound.sh`), without the session tracking above.

## License

MIT.
