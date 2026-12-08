# Manual checklist

The unit tests cover every decision. These are the parts that need a real
desktop: windows, keys and sound. Run through them after `./install.sh`, once
per terminal app you use. Five minutes.

Start with `~/.claude/hooks/whichagent doctor`: every line should be a tick.

## VS Code (two windows open, a Claude Code session in each)

- [ ] Reloaded both windows after installing (⌘⇧P, Developer: Reload Window).
      `whichagent doctor` reports 2 windows.
- [ ] Ask the session in window B for something short. When it finishes you hear
      the cue and a banner shows its name, its last line, and number 1.
- [ ] Bring window A to the front. Press ⌘⌃1. Window B comes forward and the
      cursor is in that session's terminal, not just the window.
- [ ] Split window B's terminal so the session is not the active tab. ⌘⌃1 still
      lands on the session's terminal.
- [ ] In window A, have the session ask a question (ask it to "use
      AskUserQuestion to ask me which colour"). An orange question banner shows
      the question. Answer it in the terminal: the banner goes away by itself.

## Terminal.app (two tabs, a session in each)

- [ ] Let a session in the background tab finish. ⌘⌃↩ selects that tab.
- [ ] Click a banner: same result.

## Background work

- [ ] Ask a session to run two subagents in the background and stop. No cue,
      no banner; the board shows it as background with its task names.
- [ ] When the subagents report back and the session finishes: one cue, one banner.
- [ ] Ask a session to start a dev server in the background. No cue at first;
      about a minute later, one "finished" cue.

## Ended sessions

- [ ] Let a session finish, then quit it (`/exit`). Click its banner if it is
      still up, or run `whichagent focus --sid <id>`: a banner says it has ended
      and offers to resume. Clicking it opens a new terminal running
      `claude --resume` in the session's folder.

## Menu bar

- [ ] The badge shows the number of sessions waiting, and `n · 6m` once the
      oldest has waited five minutes.
- [ ] ⌘⌃W opens the menu; each waiting session shows what it said or asked,
      and pressing its digit jumps to it.
- [ ] ⌘⌃⌫ clears every banner.
- [ ] With a session idle for longer than `AGENT_PARK_HOURS`, the menu offers
      "Close 1 session left alone…". Cancel closes nothing; Close ends it, and
      `whichagent resume <id>` brings it back.
- [ ] `ps -o pcpu= -p $(pgrep -x agentbar)` reads 0.0 while nothing changes.
