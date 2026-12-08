# whichagent design

How whichagent decides that a Claude Code session needs you, and how a jump finds
it. The tests in `tests/` are the executable version of this page.

## Parts

| part | language | job |
|---|---|---|
| `hooks/whichagent_core.py` | Python | every decision: state, alerts, numbers, where a jump goes |
| `hooks/whichagent_io.py` | Python | carries decisions out: sound, banner, focus, resume |
| `whichagent` | Python | the command: hook entry point, board, watch, dash, focus, doctor |
| `src/agenthud.m` | Objective-C | owns every banner window |
| `src/agentbar.m` | Objective-C | menu bar count, menu, global hotkeys |
| `src/hitplay.m` | Objective-C | holds the audio device open so a cue plays in ~1 ms |
| `integrations/vscode/extension.js` | JavaScript | per window: which terminals it owns; focus and resume requests |
| `tools/wire_settings.py` | Python | adds and removes whichagent's hook entries in settings.json |

## Sources of truth

**Claude Code's session list**, `~/.claude/sessions/<pid>.json`, one file per
running Claude process: `pid`, `procStart`, `sessionId`, `cwd`, `name`, `nameSource`,
`status` (`busy`, `idle`, `shell`, `waiting`), `statusUpdatedAt`. It decides whether
a session is alive: its pid is running and that process started when `procStart`
says. A pid alone is not enough, because a crash leaves the file behind and the
pid is later handed to some other process. It is the only witness of status
changes that fire no hook: an Esc interrupt and a permission granted in the
terminal. Claude rewrites a file only when its status changes, so watching the
folder costs nothing. The format is undocumented; reads check the fields relied
on and fall back to the documented `claude agents --json --all` (about 0.2 s).

**whichagent's record**, `~/.claude/cache/whichagent/state/<sid>.json`, written
by the hook. It holds what Claude's list does not:

| field | meaning |
|---|---|
| `turn` | `new`, `running`, `waiting` (question, plan, permission), `stopped`, `background`, `ended` |
| `reason` | `finished`, `question`, `plan`, `permission` |
| `detail`, `said` | the question, plan title or permission text; the first line of the last reply |
| `background` | tasks still in flight when the turn ended |
| `wait_since` | when it started waiting on you; survives turns the session takes by itself |
| `slot` | its number |
| `where` | the terminal app, from what the terminal exported |
| `updated` | when the hook last wrote |

**Whichever changed more recently wins.** If Claude's status changed after the
record was written, Claude's status describes the present: `busy` means
working; `idle` after a `running` or `waiting` record means the turn was
interrupted; `idle` after `background` means the background work is over and the
session is finished. Otherwise the record describes the present. The async hook
usually lands a few milliseconds after Claude's own status flip for the same
edge, and both then say the same thing.

**Answered in the terminal.** Granting a permission inline, or pressing Esc on a
question, fires no hook. When Claude's status moves on from a record that is
waiting on you, the wait is over: the number is freed and the banner is taken
down at the next look (the menu bar looks on every status change).

**Hooks in order.** Hooks run in the background and can be processed out of
order. Each one carries the moment Claude started it, read from the kernel, and
a Stop that is processed after the next turn has already begun is dropped.

## Events

| hook | effect |
|---|---|
| `SessionStart` | new record; warms the audio daemon |
| `UserPromptSubmit` | running; banner down. A human prompt also clears the wait and frees the number. Task notifications, messages from other sessions and loop wakeups do not. |
| `PreToolUse` AskUserQuestion / ExitPlanMode | waiting on a question or plan; alert |
| `PostToolUse(Failure)` AskUserQuestion / ExitPlanMode | you answered: running, number freed, banner down |
| `Notification` permission or elicitation | waiting on permission; alert |
| `Notification` idle_prompt | promotes a `background` pause to finished and alerts; ignored otherwise |
| `Stop` | with agent-type background tasks or shells in flight: `background`, silent. With none: finished, alert. Around an unanswered question or plan: no change. |
| `StopFailure` | finished with the error as detail; alert |
| `SessionEnd` | `ended`; the record stays a week so a click can explain and resume |

Subagent events (`agent_id` set) are ignored: they would make one session
report itself several times.

## Numbers

A number is handed out when a session starts needing you: the lowest free one.
It is kept while the session waits, and through turns it takes on its own
(a subagent reporting back) because you still have not answered it. It is freed
when you answer, when the session ends, or when a finished turn is parked. The
parking clock starts at the latest finish: a session that keeps finishing again
by itself (a loop, background results) has not been left alone.
Numbers are assigned inside `snapshot()` under the state lock and written back,
so the hook, the board and the menu bar all see the same assignment.

## Jumps

`resolve()` returns where a jump should land and never a different session
than the one asked for.

1. Find the session among Claude's running sessions (by number, id, or most
   recent ask).
2. Read its tty from its live pid now. A tty recorded earlier is not used: when
   a session dies its tty is reused by the next tab.
3. Work out the app from the record's `where` (bundle id, `TERM_PROGRAM`), or
   from the process tree for a session no hook has seen yet.
4. VS Code: find the window whose extension lists that tty, raise the window by
   its own folder or workspace file, and write a request to that window's file
   only. Terminal.app: select the tab by tty over AppleScript.
5. If the session is gone: report it ended. If the same Claude process is still
   running under a new id (`/clear`), go to its terminal; otherwise offer
   `claude --resume`.

## Cost

- Claude Code never waits: every entry is `async`.
- A hook is one Python process of about 60 ms total, one small JSON write, one
  `ps` call on alerting events, and a FIFO write each for sound and banner.
- The menu bar item sleeps until FSEvents reports a change, then runs
  `whichagent json` once per burst. Timers: the badge age once a minute while
  something waits, and one wake-up at the next parking deadline.
- `watch` and `dash` sleep in kqueue and read only bytes appended to the
  transcripts of running sessions.
