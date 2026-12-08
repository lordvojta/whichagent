// Claude Terminal Focus (whichagent's VS Code side)
//
// Each VS Code window runs its own copy of this extension. The copy publishes
// which integrated terminals the window owns, keyed by tty, to
//
//   ~/.claude/cache/whichagent/vscode/<pid>.json
//       { pid, folders, workspace, ttys: { "/dev/ttys013": "zsh" } }
//
// and watches <pid>.request in the same folder for work addressed to this
// window alone:
//
//   { "action": "focus",  "tty": "/dev/ttys013" }   show that terminal
//   { "action": "resume", "sid": "<uuid>", "cwd": "/path" }
//                                                    new terminal: claude --resume
//
// Why a file per window rather than the vscode:// URI it used to rely on: a
// URI is delivered to ONE window, whichever macOS picks, so a session whose
// terminal lived in any other window could never be focused. whichagent now
// finds the owning window from these files, raises it by its own folder, and
// writes the request to that window only.
//
// The join key is the tty. VS Code exposes Terminal.processId (the shell's
// pid), a pid resolves to a tty via ps, and Claude Code's live pid resolves to
// the same tty on whichagent's side. Nothing is polled: the file is rewritten
// when a terminal opens or closes, or the window's folders change.

const vscode = require('vscode');
const cp = require('child_process');
const fs = require('fs');
const os = require('os');
const path = require('path');

const DIR = path.join(os.homedir(), '.claude', 'cache', 'whichagent', 'vscode');
const SELF = path.join(DIR, `${process.pid}.json`);
const REQUEST = path.join(DIR, `${process.pid}.request`);
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

let log;
const ttyCache = new Map();   // shell pid -> tty; a pid's tty never changes
let lastRequest = 0;

function normaliseTty(t) {
  const s = String(t || '').trim();
  if (!s || s === '??' || s === '?') return null;
  return s.startsWith('/dev/') ? s : `/dev/${s}`;
}

function ttyOfPid(pid) {
  if (ttyCache.has(pid)) return Promise.resolve(ttyCache.get(pid));
  return new Promise((resolve) => {
    cp.execFile('ps', ['-o', 'tty=', '-p', String(pid)], { timeout: 2000 }, (err, out) => {
      const tty = err ? null : normaliseTty(out);
      if (tty) ttyCache.set(pid, tty);
      resolve(tty);
    });
  });
}

async function terminalsByTty() {
  const map = new Map();
  for (const term of vscode.window.terminals) {
    let pid;
    try { pid = await term.processId; } catch { continue; }
    if (!pid) continue;
    const tty = await ttyOfPid(pid);
    if (tty && !map.has(tty)) map.set(tty, term);
  }
  return map;
}

let publishing = Promise.resolve();
function publish() {
  // Serialised: several terminals opening together must not interleave writes.
  publishing = publishing.then(async () => {
    const map = await terminalsByTty();
    const ttys = {};
    for (const [tty, term] of map) ttys[tty] = term.name;
    const ws = vscode.workspace.workspaceFile;
    const body = {
      pid: process.pid,
      folders: (vscode.workspace.workspaceFolders || []).map((f) => f.uri.fsPath),
      workspace: ws && ws.scheme === 'file' ? ws.fsPath : null,
      ttys,
      updated: Date.now() / 1000,
    };
    try {
      fs.mkdirSync(DIR, { recursive: true });
      const tmp = `${SELF}.${Date.now()}.tmp`;
      fs.writeFileSync(tmp, JSON.stringify(body));
      fs.renameSync(tmp, SELF);
    } catch (e) {
      log.appendLine(`could not publish: ${e.message}`);
    }
  }).catch(() => {});
  return publishing;
}

async function handleRequest() {
  let req;
  try {
    req = JSON.parse(fs.readFileSync(REQUEST, 'utf8'));
  } catch {
    return;
  }
  if (!req || !req.ts || req.ts <= lastRequest) return;
  lastRequest = req.ts;
  // A request older than a few seconds was meant for a moment that has
  // passed, for example one written while this window was reloading.
  if (Date.now() / 1000 - req.ts > 15) return;

  if (req.action === 'focus') {
    const tty = normaliseTty(req.tty);
    const term = tty && (await terminalsByTty()).get(tty);
    if (term) {
      term.show(false);           // cursor in the terminal, ready to type
      log.appendLine(`focused ${tty}`);
    } else {
      log.appendLine(`no terminal here for ${tty}`);
      vscode.window.showWarningMessage(`whichagent: this window has no terminal on ${tty}.`);
    }
  } else if (req.action === 'resume' && UUID.test(req.sid || '')) {
    const cwd = req.cwd && fs.existsSync(req.cwd) ? req.cwd : undefined;
    const term = vscode.window.createTerminal({ name: 'claude (resumed)', cwd });
    term.show(false);
    term.sendText(`claude --resume ${req.sid}`);
    log.appendLine(`resumed ${req.sid} in ${cwd || '(default folder)'}`);
  }
}

function watchRequests(context) {
  fs.mkdirSync(DIR, { recursive: true });
  let watcher;
  try {
    watcher = fs.watch(DIR, (event, file) => {
      if (file === path.basename(REQUEST)) handleRequest();
    });
  } catch (e) {
    log.appendLine(`cannot watch ${DIR}: ${e.message}`);
    return;
  }
  context.subscriptions.push({ dispose: () => watcher.close() });
}

/** Legacy URI entry point: vscode://local.claude-terminal-focus/focus?tty=... */
async function handleUri(uri) {
  if (uri.path !== '/focus') return;
  const tty = normaliseTty(new URLSearchParams(uri.query || '').get('tty'));
  if (!tty) return;
  const term = (await terminalsByTty()).get(tty);
  if (term) term.show(false);
  else log.appendLine(`uri: no terminal here for ${tty}`);
}

function unpublish() {
  for (const f of [SELF, REQUEST]) {
    try { fs.unlinkSync(f); } catch { /* already gone */ }
  }
}

function activate(context) {
  log = vscode.window.createOutputChannel('Claude Terminal Focus');
  context.subscriptions.push(log);

  publish();
  watchRequests(context);
  context.subscriptions.push(
    vscode.window.onDidOpenTerminal(() => setTimeout(publish, 300)),
    vscode.window.onDidCloseTerminal(() => publish()),
    vscode.workspace.onDidChangeWorkspaceFolders(() => publish()),
    vscode.window.registerUriHandler({ handleUri }),
    vscode.commands.registerCommand('claudeTerminalFocus.list', async () => {
      const map = await terminalsByTty();
      log.appendLine('--- terminals in this window ---');
      for (const [tty, t] of map) log.appendLine(`  ${tty}  ${t.name}`);
      log.show(true);
    }),
    { dispose: unpublish },
  );
  process.on('exit', unpublish);
  log.appendLine(`publishing window ${process.pid} to ${SELF}`);
}

function deactivate() {
  unpublish();
}

module.exports = { activate, deactivate };
