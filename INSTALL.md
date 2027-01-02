# Installing Web Search Neo

This guide installs the MCP server from source and connects it to LM Studio or another stdio-compatible MCP client.

It describes version 1.38.1. The Python package, the server, and the bundled Chrome
companion carry that same version, and the bridge only accepts a companion that speaks the
current handshake (bridge protocol 2, since 1.15.0) — see [Updating](#updating) if an older one is already
installed.

## 1. Requirements

- Python 3.13 recommended. Python 3.10, 3.11 and 3.12 remain compatible.
- Git.
- Google Chrome 116+ for browser automation and the built-in Google search provider. Plain HTTP fetches work without Chrome.
- Windows, Linux, or macOS supported by Selenium Manager. The companion is installed by
  three clicks in your own Chrome, which works anywhere Chrome supports extensions.

Check the selected interpreter before continuing.

Windows PowerShell:

```powershell
py -3.13 --version
git --version
```

Linux or macOS:

```bash
python3.13 --version
git --version
```

Selenium Manager resolves the matching Chrome driver automatically on the first rendered-browser run.

## 2. Clone and install

```text
git clone https://github.com/NeoXider/web-search-neo.git
cd web-search-neo
```

Create the environment in the checkout and install dependencies with its interpreter.
On Windows PowerShell, run

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

On Linux or macOS, run

```bash
python3.13 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

For a compatible older Python version, use its explicit interpreter in the
virtual-environment command and the matching version in the configuration
generator. For LM Studio, continue to [section 4](#4-lm-studio-configuration).
For later shell commands that use `python`, activate the environment first
(`.\.venv\Scripts\Activate.ps1` on PowerShell or `. .venv/bin/activate` on Linux/macOS)
or substitute the interpreter path from the install command above.

`python -m pip install .` also works and adds a `wsn` command equivalent to
`python main.py`. An installed wheel carries the companion as
`web_search_neo/chrome_extension` and mirrors it to
`%LOCALAPPDATA%\WebSearchNeo\extension` (or `~/.local/share/web-search-neo/extension`),
which is the folder to load in Chrome; `setup_current_chrome` reports the exact path.

## 3. Start the MCP server directly

```text
python main.py
```

The process waits for MCP messages on stdin and writes responses to stdout, so an apparently idle terminal is expected. Stop it with `Ctrl+C`.

Diagnostic logs are written to `%LOCALAPPDATA%\web-search-neo\logs\msp_server.log` on
Windows, or `$XDG_STATE_HOME/web-search-neo/logs/msp_server.log` — by default
`~/.local/state/web-search-neo/logs/msp_server.log` — elsewhere; set
`WEB_SEARCH_NEO_LOG_FILE` to choose another file. The
companion bridge is a separate process and logs separately, to
`%LOCALAPPDATA%\WebSearchNeo\bridge-daemon.log` on Windows or
`$XDG_DATA_HOME/WebSearchNeo/bridge-daemon.log` — by default
`~/.local/share/WebSearchNeo/bridge-daemon.log` — because two processes rotating one file
collide on Windows. See [The bridge daemon](#the-bridge-daemon).

Macros need no installation inside this clone. With no `project_root`, they use the existing
per-user store, unless `WEB_SEARCH_NEO_PROJECT_ROOT` names a project for this client — setting
that variable per project in the MCP configuration is the least error-prone way to give a model
a project's macros. `project_root: "auto"` finds the project by walking up from the working
directory. Passing an existing absolute project directory to any macro operation selects
`<project_root>/.web-search-neo/macros/`, so each project can version or manage its own macro
set without modifying the MCP repository. Guard checkpoints and the one-time ledger use the
same selected project store. The resolved macro directory must remain beneath the project
root; traversal and symlink/junction escape are refused. See `ARCHITECTURE.md` and the
project-local macro example in the [reference](docs/reference.md#reviewable-macros). Each store writes a `README.md` beside its macro
files stating the file format. There is no operation that writes a macro: the files are
written and moved with ordinary file tools, and `macro op=validate` checks one before it runs.

## 4. LM Studio configuration

From the checkout, generate the entry for this machine. On Windows PowerShell, run

```powershell
.\.venv\Scripts\python.exe scripts/make_mcp_config.py --print --require-python 3.13
```

On Linux or macOS, run

```bash
.venv/bin/python scripts/make_mcp_config.py --print --require-python 3.13
```

`--print` leaves the repository's portable `mcp_servers.json` unchanged.
`--require-python 3.13` checks the actual checkout `.venv` console interpreter
and confirms its Python version before emitting or writing configuration.
For an older compatible environment, specify its matching major/minor
version. Without `--require-python`, the generator retains its automatic
interpreter selection.
In LM Studio's MCP configuration, merge only the generated `web-search-neo`
entry into `mcpServers`. Preserve the other servers and custom Web Search Neo
environment values. If the configuration is empty, paste the complete JSON object.

Use the generated `command`, `cwd`, and `args`. On Windows the generator
prefers a windowless `pythonw.exe` and may select the base interpreter with
`env.__PYVENV_LAUNCHER__` pointing into `.venv`. Replace that launcher variable
with the generated value, or remove the old one if the generated entry has
none. Retain your other custom `env` fields.
If the command is just `python` or `pythonw`, check that the environment was
created in the checkout and rerun the generator. Regenerate after moving the clone.

Toggle the MCP integration off and on, or restart LM Studio. The server should expose exactly two tools under `web-search-neo`: `web_info` and `web_action`.

If an older prompt or client still requires the previous individual tool names, set `WEB_SEARCH_NEO_LEGACY_TOOLS=1` for that server process. Compact mode remains the recommended default.

### Migrating to Python 3.13

Check the environment in the checkout. If `.venv` already uses Python 3.13,
keep it and install the requirements with its interpreter. For an older
`.venv`, finish running agents and stop the MCP clients that use it before
renaming the environment as a backup and creating the new one.

Windows PowerShell:

```powershell
# Run the rename only if this checkout has an older .venv.
Rename-Item -LiteralPath .venv -NewName .venv-python-backup
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe scripts/make_mcp_config.py --print --require-python 3.13
```

Linux or macOS:

```bash
# Run the rename only if this checkout has an older .venv.
mv .venv .venv-python-backup
python3.13 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python scripts/make_mcp_config.py --print --require-python 3.13
```

Choose an unused backup name if one already exists. Merge the generated
entry into each MCP client that launches this checkout, including clients
which use a launcher or an older Python path outside `.venv`. Apply the
interpreter environment changes described above and preserve the client's
other settings.

Finish or park active browser sessions before stopping the old MCP servers.
A nonpersistent agent-opened tab can close when its MCP server exits; an
attached user tab is handed back. The existing Chrome profile can remain
open during this change.

With the old MCP servers stopped, use the new interpreter to stop an old
LAN node (`main.py --node --stop`) and then an old bridge daemon
(`main.py --bridge --stop`), if they are running. Restart or toggle the MCP
servers in their clients using the generated configuration. A fresh MCP
server process starts with the new interpreter and the next bridge
connection starts the daemon from that environment. LAN sharing reconnects
through the new bridge. The bridge updates its Start with Windows
registration on a companion connection when enabled.
### Optional Codex-compatible skill

The server describes itself: `web_info()` with no arguments returns every action with its
summary and its required parameter names, the observation topics, recipes, pitfalls, limits,
and examples. Optional parameters are not in that document — `web_info(topic="action_schema",
params={"action": "<action or topic>"})` generates the full schema for one of them on demand.
Installing the skill is therefore optional.

Copy the bundled skill to the local Codex skill directory and restart Codex:

```powershell
Copy-Item -Recurse -Force skills\web-search-neo "$env:USERPROFILE\.codex\skills\web-search-neo"
```

The skill can then be invoked as `$web-search-neo`. It keeps agent context small by discovering one action schema at a time through `web_info` and dispatching work through `web_action`.

## 5. Other MCP clients

Use the [generated entry](#4-lm-studio-configuration) with stdio transport.
If your client lacks a working-directory field, replace `main.py` in `args`
with its absolute path under the generated `cwd`, then omit `cwd`.
Keep the generated interpreter path and environment variables.

## 6. Connect the current signed-in Chrome (`profile_mode="current"`)

`profile_mode="current"` controls tabs in the Chrome you already use. Since 1.20 it is
chosen explicitly: a new session opened without `profile_mode` gets a fresh isolated
headless browser (section 7), and `current` is what an agent asks for when it needs your
logins or your open tabs (`current_tab_id` implies it). In `current` mode it controls tabs
in the Chrome you already
use, preserves the page's existing login, and opens new tabs into a visible group named
`🟢 AI` — purple, when the companion is the one creating it. It cleans up after itself: a
tab the agent opened is closed when its session closes, and so is any still open when the
server exits, because otherwise every run would leave another tab behind in your browser. A
tab you had open and handed over with `attach_tab` is the one that survives — it was never
the agent's to close, and `close` only detaches from it.

With one deliberate exception, and it is the one that protects your tabs. Tab ids restart
with Chrome, so a session that outlived a Chrome restart names a tab number that now belongs
to somebody else — quite possibly a tab of yours. Nothing at all is sent to the browser for
such a session: not by `close`, not by `close_all`, not by the shutdown hook, not by the
sweep that reclaims session slots. The session is dropped in silence and `close` says so
with `browser_gone: true` and a note, instead of reporting a clean close. Until this landed,
closing one of those sessions sent `tabs.remove` for the old id to the *new* browser, closed
whichever of your tabs had inherited the number, and reported success.

From 1.3.2 it stays out of your way while it does so: agent tabs open in the background, in
a window that is already there, and navigation no longer brings a tab to the front, so you
can keep working in the same Chrome. Chrome throttles a tab nobody is watching almost to a
standstill — and silently drops input into one that has never been shown — so the companion
turns on DevTools focus emulation for the tabs it drives, which restores normal speed and
delivery for as long as it is attached to them.

Ordinary `open`, `attach_tab`, navigation, keyboard input, and screenshots never request
OS/browser foreground focus and never minimize, maximize, restore, or resize a window.
The companion refuses input and scripts on the selected tab. To inspect an agent tab,
open it from the companion panel. Switch away to resume background actions.
Foreground handoff requires `WEB_SEARCH_NEO_ALLOW_FOREGROUND=1` on both the
MCP server and daemon, plus `foreground:true` on the explicitly requested show action.

Start/restart the MCP first, then ask it for setup state:

```json
{
  "actions": [{"action": "setup_current_chrome"}]
}
```

That call opens no page and touches no browsing data. It writes the shared bridge secret
into `chrome-extension/bridge-token.js`, compares the bundled build with whatever is
connected, and returns `manual_steps`: the clicks that are left, with the absolute path of
the folder to pick. The result also carries `token_ready` and the `token_file` it wrote.
The one thing it can change is the companion itself: when the connected build is older than
the bundled one it asks that companion to reload itself, and reports the outcome as
`self_update` (`done`, `unsupported`, or `timeout`) with the `replaced_version` it evicted.

Chrome does not let any program add an unpacked extension to a browser you already have
open. The installed set is signed inside `Secure Preferences`, policy installs need a packed
CRX behind an update URL, and a Chrome that started without a DevTools port cannot be given
one afterwards. So these three steps are yours:

1. Open `chrome://extensions`.
2. Switch on **Developer mode** (top-right of that page).
3. Choose **Load unpacked** and select the repository's `chrome-extension` folder.

Leave **Web Search Neo Companion** enabled. Its toolbar popup (also on
**Alt+Shift+N**) is a compact icon-first widget showing live status — connected,
connecting, waiting with the retry countdown, disabled, or error — the
controlled-tab count against the parallel-session limit, the bridge endpoint,
a GitHub release/version check and repository link, a persistent on/off switch,
**Reconnect**, **Update**, and **Release tabs**. **Update** asks the bridge daemon to run
`python main.py --update` detached: it pulls this checkout, starts a fresh daemon and reloads the
companion onto the new files (the popup closes on that reload; the output goes to
`~/.web-search-neo/update.log`). It is refused while an agent drives a tab here. With no daemon
to ask, the button falls back to re-checking GitHub, printing the pull-and-reinstall step and
reloading the companion onto the files on disk.
An agent can do the same: the `update_companion` action fast-forwards this checkout,
reinstalls when the pull changed an install spec, replaces the bridge daemon and reloads the
companion onto the new files — and refuses rather than forcing, so a tree with uncommitted work,
a diverged branch or a tab an agent is driving is left exactly as it was.
In an editable git checkout WSN also updates itself in the background. The MCP worker and the
bridge daemon check upstream every 300 seconds by default (first check 15 seconds after start)
and, when the tree is clean and fast-forwardable and nothing is being driven (no active tool
call, no local current-Chrome session, no held tab or bridge claim), run the same detached
`--update`: pull, reinstall when an install spec changed, start a fresh bridge daemon and reload
the companion. The MCP stdio server runs a supervisor around its Python worker: when an update
changes Python files the worker is replaced inside the same stdio session (the client handshake
is replayed and `notifications/tools/list_changed` is sent), so the MCP server picks up new code
without restarting the client. Installed wheels are left alone. Set
`WEB_SEARCH_NEO_AUTO_UPDATE=0` to disable the periodic checks, the daemon watcher and the
supervisor; the table below lists the interval, initial delay, wait, state and log variables.
Watcher actions go to `~/.web-search-neo/auto-update.log`, and each applied update also writes
`~/.web-search-neo/update.log`.
Switching it off also detaches every controlled tab. Its toolbar badge reads `ON` once it has
connected and authenticated to the [bridge daemon](#the-bridge-daemon). The daemon, not the
MCP server — it outlives every server process, so the badge says nothing about whether an
agent is running, and stays `ON` when none is. You never create or copy a token by hand —
the server writes it on every start.

Earlier revisions tried to perform those clicks for you through Windows UI Automation. That
code is gone. It depended on the interface language, on which window happened to have focus,
and on a folder picker that the automation backend does not even enumerate.

The bundled companion is version 1.38.1 and declares six permissions: `alarms`, `debugger`,
`notifications`, `storage`, `tabs`, and `tabGroups`. There are no content scripts and no `host_permissions`;
page access comes from `debugger`, which attaches the Chrome DevTools Protocol to the tabs
the agent drives. `alarms` exists because Chrome suspends an idle MV3 service worker after
about thirty seconds: the longer waits in the reconnect backoff have to be handed to
`chrome.alarms` or they would die with the worker and leave the bridge offline until
someone clicked the toolbar icon. Chrome shows no additional user-facing warning for it.
`notifications` is how a pairing request from another computer, and a background macro job
that ended or asks a question, reach you while the popup is closed.

If the companion was already installed from an earlier revision, Chrome keeps running the
old service worker until it is reloaded. From 1.3.1 the server does that for you: a
`setup_current_chrome` call that finds an older connected build asks it to re-read its own
folder from disk. The one upgrade that still costs a click is the one *onto* 1.3.1, because
the build being replaced is the build that has to understand the command — see
[Updating](#updating).

There is no automatic alternative to those three steps, on any platform. If you do not want
an extension at all, use the Selenium modes in section 7 — `profile_mode="temporary"` and
`profile_mode="persistent"` drive their own browser and need no companion.

Verify it with `web_info(topic="browser_status")`; `current_chrome.connected`
should be `true`. List tabs with `web_info(topic="browser_tabs")`. This call
can automatically reload an outdated companion. Check `companion_refresh`
for the outcome. Use an ID from the returned list with `attach_tab`. A normal `open` creates a new
tab in group `🟢 AI` unless another `tab_group` is supplied — including an `open`
on a session that claimed one of your tabs, which takes a tab of its own rather
than navigating yours away, and hands the claimed one back untouched.

The bridge listens only on `127.0.0.1:8765` and accepts the fixed bundled extension
ID. If that port conflicts, set `WEB_SEARCH_NEO_BRIDGE_PORT` for the MCP and enter the
same number under **Settings → Bridge port** in the companion's popup. The companion
stores it, reconnects immediately, and dials the same port after a browser restart —
no source edit and no extension reload.

The companion forwards only the DevTools methods this MCP actually issues; any other
protocol method is refused inside the extension, so an authenticated local peer holds
the contract's capabilities rather than the whole protocol.

Enable the companion in one Chrome profile at a time. The bridge keeps one companion
connection, and the newest authenticated one replaces the previous one, so a second profile
running the companion takes the agent's tabs over from the first.

### Diagnose or launch current Chrome

`web_info(topic="browser_status")` reports `current_chrome.health`. A closed
browser points to `launch_chrome`. A running browser with a disconnected
companion points to `setup_current_chrome` and lists the configured bridge port
(default 8765). A connected worker that fails the health probe shows
`companion_unresponsive` and provides reload guidance.

```json
{"actions":[{"action":"launch_chrome","wait_seconds":30}]}
```

Chrome uses its usual profile and starts hidden by default. An existing process
is reused without opening another window. With `normal_windows:0`, the user
needs to open a normal window before a current-Chrome session can open a tab.
Windows also supports `window_mode:"minimized"` with `launch_chrome` or
`open` with `profile_mode:"current", auto_launch:true`. Use normal startup
only when the user requests a visible launch.

On Windows, the MCP host may place its processes in a job that ends when the
client closes. Before starting your usual profile, the launcher verifies that
it is outside all Windows jobs. If you see `chrome_launch_failed` because
Windows denied or could not verify isolation, open Chrome yourself from the
Start menu, then run `setup_current_chrome`. You can leave an existing Chrome
session running.

For the separate CLI daemon, run
`python scripts/mcp_cli.py serve --port 47811 --idle-timeout 0` to disable idle
shutdown. Omit the flag for the 1800-second default.

### The bridge daemon

That listener is not part of the MCP server process. It is a standalone daemon —
`web_search_neo/bridge_daemon.py` — which owns the port, holds the one connection to the companion, and
relays commands for any number of local MCP clients. You do not install or configure it: an
MCP server starts it detached as it comes up, if nothing is listening yet, and it then
outlives that server. On Windows the companion popup's **Start with Windows** switch (on by
default) also registers it to start at logon: one `HKCU\...\CurrentVersion\Run` value, no
service, no scheduled task, no admin rights. Switch it off to leave starting it to the MCP
servers.

Two consequences are worth knowing before you troubleshoot anything:

- The badge stays `ON` between agent calls, and while no agent runs at all. It goes `OFF`
  only when no daemon is listening.
- Two MCP clients can use the same Chrome at once — Claude Code and LM Studio together, for
  instance. Both relay through the one daemon, which also keeps them off each other's tabs:
  it registers every tab an agent opens or claims, refuses an `attach_tab` for a tab another
  agent is already driving, and frees a tab the moment that agent's connection ends, however
  it ends. Any number of servers, each with any number of sessions, share the browser this
  way, and since 1.30 none of them waits on another: the daemon writes to each client from
  an outbox thread of that client's own, so one that hangs (a stopped debugger, a suspended
  process) delays only itself, and one more than 256 MB behind is disconnected.

You can drive it directly from the clone:

```text
python main.py --bridge
python main.py --bridge --stop
```

The first runs the daemon in the foreground, tied to that terminal and stopped with
`Ctrl+C`; it exits quietly if another daemon already owns the port, because that one serves
just as well. It prints nothing — its output goes to `bridge-daemon.log` either way, so read
that file to follow it. The second asks a running daemon to exit and says whether it found
one; it never starts one.

Left alone with neither a companion nor a client attached, the daemon exits after fifteen
minutes. A connected companion by itself keeps it up indefinitely, which is the ordinary
state of a machine with Chrome open. Set `WEB_SEARCH_NEO_BRIDGE_IDLE_SECONDS` to change
that window, or to `0` to keep the port held; the daemon inherits the environment of the
server that spawned it, so setting it in your MCP client configuration is enough.

After `git pull`, a daemon started by the previous revision does not keep serving the old
code: it reports its version during the client handshake, and a server that is newer stops it
and starts a current one. Versions are ranked component by component, so `1.3.10` is newer
than `1.3.9` — as text it is not, and that comparison decides an eviction.

A daemon that is *newer* than the server is used as it is. That is the normal state after a
pull, not a fault: your MCP client keeps running the revision it loaded at startup, while any
daemon started from `main.py` on disk reports the new one. It used to be reported as
`Another checkout of Web Search Neo is running against the same port`, which could not be
acted on because there was no second checkout — restarting the MCP client was the actual fix,
and nothing said so. Only a daemon speaking a different **bridge protocol** stops this server
now, and that message names both protocol numbers.

Replacing an older daemon is still attempted at most twice; if a third daemon still reports
an older version, the server gives up with an error naming both versions — and, when the
`main.py` on disk carries a different version than the running process, saying to restart the
MCP client. That error is latched so the fight is not restarted on every call, but the latch
expires after ten seconds (`WEB_SEARCH_NEO_BRIDGE_RECHECK_SECONDS`) and the next look is
passive, so stopping the other daemon is enough — the server recovers on its own, with no
restart and no process killing.

`web_info(topic="browser_status")` shows the link under `current_chrome.daemon`: `linked`
says whether this server currently holds one, `version` and `pid` identify the daemon seen in
the last completed handshake on that port, and `server_version` is this server's own, so the
two numbers a skew is about are both in the answer. `current_chrome.connected` is about the
companion itself, so `linked: true` with `connected: false` means the bridge is up and Chrome
is not.

The same answer says who else is here. `current_chrome.daemon.clients` counts the MCP servers
sharing this browser, this one included, and `current_chrome.daemon.claims` lists every tab any
of them is driving — `tab_id`, the `holder` that has it, how long for, and `mine` telling this
server's tabs from a stranger's. `web_info(topic="browser_tabs")` carries the same fact where
it is acted on: a tab already being driven comes back marked `driven_by`, so an agent picks a
free one instead of learning about the collision from a refusal after the fact.

Agents inside **one** MCP server are a different matter, and the fields for them are
`sessions_in_use` and `shared_session`. Subagents of one run share one server process, so the
only thing separating them is `session_id` — and two that both leave it at its default
`"default"` get the same session and the same Chrome tab, where each one's navigation and
typing lands in the other's page. Nothing can arbitrate that: an MCP call carries no caller
identity, so the server cannot tell two agents apart. It can say it is happening, and does:
`sessions_in_use` names the sessions another caller is inside right now, and `shared_session`
with `shared_session_warning` appears on `browser_status` and on `open` when this very session
is one of them. Give each agent its own `session_id` and they get a tab each. The session cap
is per process too, so parallel agents share it — raise it with `WEB_SEARCH_NEO_MAX_SESSIONS`
if the default of 30 is not enough for the number of agents you run.

### The shared bridge secret

Loopback is reachable by every process running under your account, so the server and the
companion authenticate each other before any command is executed. Nothing here needs manual
work; it is documented because the file exists on your disk.

- A random 32-byte token is minted on first use — by the daemon as it starts, or by an MCP
  server as it connects — and stored at
  `%LOCALAPPDATA%\WebSearchNeo\bridge-token` on Windows, or at
  `$XDG_DATA_HOME/WebSearchNeo/bridge-token` — by default
  `~/.local/share/WebSearchNeo/bridge-token`. It is written atomically and readable only by
  your account: `0600` on POSIX, an ACL granting only the current user on Windows. A new
  secret is minted only when the file is missing.
- The token is machine-local and per-user. Never copy it to another machine or into a
  repository. If it leaks: delete the file, restart the MCP server, and reload the companion.
  Stopping the daemon used to be a required step, because it kept the token it had read at
  startup and would refuse a secret it had never seen; it now re-reads the file before
  calling any token a mismatch, so rotation survives a running daemon.
- A copy is written into `chrome-extension/bridge-token.js` whenever the bridge comes up and
  on every `setup_current_chrome` call. That file is in `.gitignore`; a fresh clone does not
  contain it, and the companion simply retries until it has been written.
- The token never crosses the socket. Both sides exchange fresh nonces and prove the
  secret with `HMAC-SHA256`; the daemon proves itself first, and the companion sends nothing
  derived from the secret until that proof checks out. An MCP server proves itself to the
  daemon the same way before it may relay anything, so the relay is not a way around the
  token, and the daemon refuses commands for a tab another connected client has claimed.
- A file-based secret does not protect against a malicious process running as the same user,
  which can read it. It closes the case where any local process that grabs the bridge port
  before the server gains DevTools access to your signed-in tabs.
- Since the daemon holds the port between agent calls, the bridge is reachable for as long
  as Chrome keeps the companion attached, rather than only while an agent runs. The
  authentication and the loopback-only bind are unchanged, and a process running as you
  could always read the token file, but the reachable window is longer than it was.
  `python main.py --bridge --stop` closes it at once, and the idle exit closes it fifteen
  minutes after the last companion and client are gone.

## 7. Choose an isolated or managed browser mode

### Isolated browser (the default for a new session)

`profile_mode="isolated"` is what `open` uses when a new session names no mode (1.20). It
is a disposable, headless Chrome with its own profile and storage: no logins of yours, no
extensions, no cache from earlier runs, and it closes with its session. It needs no
companion. Per-session `user_agent`, `timezone`, `locale` and `geolocation` apply here.

When cleaning up a managed browser, Web Search Neo checks process ownership
before stopping it. If ownership cannot be established, leave your personal
Chrome running and inspect the managed session's profile and process details
before closing anything manually.

### Disposable browser

Use `profile_mode="temporary"`, which is headless by default. Cookies are discarded when the session closes. Set `headless=false` only when you intentionally want a visible Chrome window.

### Persistent browser

Use `profile_mode="persistent"` and a stable `profile_id`. It is headless by default; set `headless=false` for the one-time visible login. Later sessions with the same profile ID reuse its cookies and local storage.

```json
{
  "actions": [{
    "action": "open",
    "url": "https://example.com",
    "session_id": "authorized-work",
    "headless": false,
    "profile_mode": "persistent",
    "profile_id": "authorized-work"
  }]
}
```

### Attach to a dedicated headless Chrome

On Windows, start the included managed Chrome launcher:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\start_managed_chrome.ps1 -ProfileId authorized -Port 9222
```

Attach to that running browser:

```json
{
  "actions": [{
    "action": "open",
    "url": "https://example.com",
    "session_id": "attached-work",
    "profile_mode": "attach",
    "debugger_address": "127.0.0.1:9222"
  }]
}
```

MCP detaches without closing the managed Chrome. The next attach reuses the same browser state.

Each DevTools endpoint is reserved to one MCP session at a time. Use the companion to drive visible Chrome.

Use `profile_mode="auto"` to prefer the current Chrome but fall back to a separate
headless temporary session. `current` itself does not fall back silently.

Chrome 136+ requires remote debugging to use a non-default data directory. You cannot safely retrofit attach mode onto an arbitrary normal Chrome window that was started without a DevTools port. The launcher handles both requirements with a separate durable profile.

## 8. Verify the installation

Install development requirements and run the deterministic suite:

```text
python -m pip install -r requirements-dev.txt
python -m pytest
```

The tests use a local web server and do not rely on search-engine availability.

Maintainers can smoke-test the real unpacked extension in a disposable Chromium
profile without touching their normal Chrome:

```powershell
python scripts\companion_live_smoke.py --chromium-binary C:\path\to\chromium.exe
```

Check providers from an MCP client with:

```json
{
  "topic": "search_status",
  "params": {"check_live": true}
}
```

A provider may report a regional challenge while the overall service remains healthy through fallback.

## Updating

```text
python main.py --update
```

pulls the checkout (fast-forward only), stops this computer's LAN node and the bridge daemon,
starts a fresh daemon and reloads the Chrome companion onto the new files; the daemon brings
the node back by itself. It does not cut off agents that hold tabs unless given `--force`
(a tab is held from an agent's `open` to its `close`, idle hours included, and the refusal
lists who holds what). With `--force` the companion reload is forced as well, and the sessions
holding tabs end: the next call of each is told that the companion updated itself and to open
the page again. No tool an agent can call forces a reload; this command line is the owner's.
By hand the same is:

```text
git pull --ff-only
python -m pip install -r requirements.txt
```

Restart or toggle the MCP server after updating. The [bridge daemon](#the-bridge-daemon)
started by the previous revision needs nothing from you: it announces its version to the
restarted server, which stops it and starts a current one, so pulled code cannot be shadowed
by a process that predates it. `python main.py --bridge --stop` is the manual equivalent, and
is worth remembering when a change refuses to take effect.

Chrome never refreshes an unpacked extension by itself, but from 1.3.1 the server no longer
needs you to: a
`setup_current_chrome` call that finds a connected companion older than the bundled one
sends it a `runtime.reload` command, waits for the worker to come back, and reports
`self_update: "done"` with the `replaced_version`. Reloading is also what makes the worker
re-read `chrome-extension/bridge-token.js`, which is how a rotated secret reaches it.

Two cases still need the human:

- **Upgrading from 1.14.x or older to 1.15.0.** The bridge handshake changed, so an older
  companion is refused with a close reason that says to update and reload, and never gets
  far enough to receive `runtime.reload`. Press **Reload** once, as below. A 1.14 bridge
  daemon that is still running refuses the new handshake too, and a 1.15 `--bridge --stop`
  cannot talk to it: end its `python ... --bridge` process (Task Manager, or
  `Stop-Process -Id <pid>` for the process listening on 8765) before starting 1.15 servers.
- **Upgrading from 1.3.0 or older.** The build being replaced is the one that has to
  understand the command, and it does not. From 1.3.0 the server sees the stale companion,
  answers `self_update: "unsupported"`, and returns the Reload steps as `manual_steps`. From
  1.2.0 or older it sees nothing at all — that worker never completes the handshake, so the
  badge stays `OFF`, every `current`-mode action fails with a setup error, and the setup
  call reports the companion as simply not connected. Either way it is the same single fix:
  open `chrome://extensions` and press **Reload** on **Web Search Neo Companion** once.
  Every update after that one applies by itself.
- **A first install.** Nothing has changed there: no program can add an unpacked extension
  to a Chrome that is already open, so the three **Load unpacked** steps in section 6 remain
  yours.

Confirm with `web_info(topic="browser_status")` that `current_chrome.connected` is `true`
before continuing.

### Migrating to 1.30: a slow Chrome is waited for, and agents do not wait on each other

Nothing to change in your calls. One new environment variable, `WSN_ATTACH_TIMEOUT`
(default 60 s), bounds the debugger attach of a `current`-mode session; the other waits
adjust themselves, as described under
[`open` fails with `cdp.send timed out` on a busy machine](#open-fails-with-cdpsend-timed-out-on-a-busy-machine).
A companion older than 1.30 keeps working - the server sends it a warm-up script in place
of the new `debugger.attach` command - but only a reloaded one attaches once per tab and
hands a blank tab back at once. The bridge daemon of an older revision is replaced by the
first 1.30 server that meets it, as after any update, and with the new daemon one client
that hangs no longer holds back the others sharing the browser.

### Migrating to 1.27: a captcha is named before anything is spent

Nothing to change in your existing calls, and no new environment variable. Two habits are worth changing:

- Before calling anything that answers a captcha, call `captcha_challenge {page_url}` (with `aid=` when the site does not publish its own id, or `site_aid=true` to read the id document the site publishes). It says which vendor and which kind of challenge this is, and whether this machine can measure it. An image-select grid - "click the tiles showing X" - is not a slider, and dragging one was the fastest way to burn its single attempt. The action that spends an answer, `captcha_answer` (since 1.28; `captcha_verify` is the library call behind the same rule, not an action), refuses an unsure measurement of its own or an unsolved hash, so nothing is wasted even if you forget.
- Run `auto_fix {dry_run: true}` before `auto_fix`. It reports what the page asked for without touching it, and `undo: true` takes a consent click back when the guess was wrong.

`api_report` answers gained two fields that change what a 403 means: every entry in `error_meanings[]` now carries `rejected_by` (`edge` or `application`), and `probe_journal` lists, per host, the `{id}` path templates this host already answered and what each status meant there. Both come from traffic already captured - the audit still sends no probe requests.

### Migrating to 1.26: a repeated step is now reported, and only an observing one repeats

Nothing to change in your calls. What changed is what an agent may do on its own: an observing step (`wait`, `screenshot`, the `fetch_*` topics) that failed while the page itself said "please wait" is tried once more after the pause the page implied, and the answer names every attempt (`attempts`) and, when repeats stop, why they stopped (`retry_stopped`). A step that changes the page - `submit`, `click`, `fill`, `press_keys` - is still never repeated, so no form submits twice because a timeout looked like a failure. Set `WEB_SEARCH_NEO_RETRY=0` if you want every step attempted exactly once, as before. Every step now also reports `duration_ms`.

If your agent used to click a consent box or type a date format "just in case", prefer `auto_fix {session_id}`: it applies only what the page named itself and refuses an ambiguous page with the candidates it saw, so a wrong checkbox is no longer something an agent can silently tick.

### Migrating to 1.20: new sessions open isolated

Breaking change. Up to 1.19 an `open` without `profile_mode` drove the user's own Chrome
(`current`). From 1.20 it opens a fresh isolated headless browser, and `open_many` defaults
to `isolated` too. Agents and macros that relied on the old default - to reach a signed-in
site or to open a tab the user can watch - add `"profile_mode": "current"` to their first
`open` of a session. An `open` of an existing session keeps that session's mode as before,
and an option only one mode has names that mode: `current_tab_id` means `current`,
`debugger_address` means `attach`, `profile_id` means `persistent`. `persist=true` on a new
session needs `profile_mode` (`current` to keep a tab of the user's Chrome, `isolated` or
`temporary` to keep the server's browser); an open or parked session keeps its own. The
reason is the one behind every other safety rule here: driving the user's real browser,
with their logins, should be something an agent asks for, not something it gets by leaving
a parameter out.

### Plugins

Set `WEB_SEARCH_NEO_PLUGINS` to an `os.pathsep`-separated list of plugin `.py`
files or directories (`;` on Windows, `:` on Linux and macOS). A directory loads
each top-level `.py` file whose name does not start with `_`. A plugin may
register during import or expose an optional `register()` hook, which is called
after import. Use `web_search_neo.plugins.register_action`, `register_topic`,
and `register_search_provider` to add actions, observation topics, and search
providers.

## Optional environment variables

Set these for the MCP server process before it starts.

| Variable | Effect |
| --- | --- |
| `WEB_SEARCH_NEO_PROXY` | Proxy for HTTP fetches, search, and browser sessions. |
| `WEB_SEARCH_NEO_BROWSER_USER_AGENT` | Override the User-Agent of rendered sessions. |
| `WEB_SEARCH_NEO_PROFILE_ROOT` | Root directory for `persistent` Chrome profiles. |
| `WEB_SEARCH_NEO_MAX_SESSIONS` | How many browser sessions one server holds at once, default `30`; any number is accepted, and `0` (or `unlimited`) removes the cap. The cap is per process and parallel agents share it, so raise it when several agents each need a page of their own. |
| `WEB_SEARCH_NEO_SESSION_IDLE_TTL` | Idle timeout for session cleanup and for suspending implicitly saved headless browsers after parking. Default `1800` seconds. Set `0` to disable idle cleanup. The separate parked profile expiry still applies. |
| `WEB_SEARCH_NEO_PARKED_SESSION_TTL` | Seconds a `persist=true` session stays re-attachable while parked, default `86400` (24 hours), at least `60`. |
| `WEB_SEARCH_NEO_HTTP_SESSION_TTL` | Idle lifetime of an `http_session` cookie jar, default `1800` seconds, at least `60`. |
| `WEB_SEARCH_NEO_FETCH_COOKIE_JAR` | `0` stops plain page fetches from keeping a per-host cookie jar between calls. |
| `WEB_SEARCH_NEO_FETCH_MIN_INTERVAL` | Seconds kept between two plain fetches to the same public host, default `1.2`; `0` turns the pause off. |
| `WEB_SEARCH_NEO_AGENT_PRESENCE` | `0` turns off the marks on a driven tab (favicon dot, flash, panel, ghost cursor) everywhere; it wins over the popup's **Agent presence** switch. |
| `WEB_SEARCH_NEO_LABEL_TABS` | `0` stops `current`-mode tabs from getting the `[agent_label] ` title prefix. |
| `WEB_SEARCH_NEO_POINTER_GLIDE` | `0` makes clicks and hovers jump to their target instead of gliding to it. |
| `WEB_SEARCH_NEO_PROJECT_ROOT` | The project whose `.web-search-neo/macros/` every macro call uses when it passes no `project_root`. |
| `WEB_SEARCH_NEO_MACRO_ROOT` | Where the per-user macro store lives; a named project wins over it. |
| `WEB_SEARCH_NEO_JOBS_DIR` | Where macro jobs write their state, default `~/.web-search-neo/macro-jobs`. |
| `WEB_SEARCH_NEO_SCHEDULES_FILE` | The macro schedules file, default `~/.web-search-neo/macro-schedules.json`. |
| `WEB_SEARCH_NEO_DEBUGGER_ADDRESS` | Default DevTools address for `attach` mode. |
| `WEB_SEARCH_NEO_BRIDGE_PORT` | Loopback port of the companion bridge, default `8765`. Shared by the daemon and every MCP server; set the companion's own port in its popup under Settings. |
| `WEB_SEARCH_NEO_BRIDGE_IDLE_SECONDS` | How long the bridge daemon stays up with neither a companion nor a client attached, default `900`. `0` disables the timer. |
| `WEB_SEARCH_NEO_BRIDGE_AUTOSPAWN` | `0`, `false`, or `no` stops a server from starting a daemon; it then works only if one is already running. |
| `WEB_SEARCH_NEO_BRIDGE_CONNECT_TIMEOUT` | How long a server keeps trying to reach a daemon, including one it just started, default `12` seconds. |
| `WEB_SEARCH_NEO_BRIDGE_START_TIMEOUT` | How long startup waits for that first attempt before it continues in the background, default `2` seconds. |
| `WSN_ATTACH_TIMEOUT` | Fixed debugger attach budget in seconds, clamped to 5–600. Read by the MCP server and by `mcp_cli.py send`. Overridden by `attach_timeout_seconds`. Unset, the default adapts from 60 up to 240 seconds. |
| `WSN_TAB_CREATE_TIMEOUT` | Seconds a `current`-mode session waits for the companion to create its tab, default `60`. |
| `WSN_FORBID_CURRENT_PROFILE` | `1`, `true`, `yes` or `on`: no session may drive your own Chrome. `profile_mode="current"` is downgraded to `temporary` (the answer's `profile_mode` says so) and `auto` resolves to `temporary`. Meant for benchmarks and batch jobs. |
| `WEB_SEARCH_NEO_LOGON_START` | `0` makes the popup's **Start with Windows** off by default; a choice made in the popup still wins. |
| `WEB_SEARCH_NEO_NODE_SHARE` | `0` makes **Share this computer** off by default. The other `WEB_SEARCH_NEO_NODE_*` settings are in [docs/remote-nodes.md](docs/remote-nodes.md). |
| `WEB_SEARCH_NEO_ALLOW_PLAIN_HTTP` | Accept unencrypted `http://` to public hosts. |
| `WEB_SEARCH_NEO_DOWNLOAD_DIR` | The only directory fetch `save_to` may write into, default `downloads/` under the server's working directory. |
| `WEB_SEARCH_NEO_LOG_FILE` | Path of the server's `msp_server.log`, instead of the per-user state directory. |
| `WEB_SEARCH_NEO_AGENT_NAME` | Friendly agent name the companion shows on its toolbar badge and in the popup's **Agent tabs** card. |
| `WEB_SEARCH_NEO_CAPTCHA_KEY` | Key for a paid CAPTCHA solving service (`WEB_SEARCH_NEO_CAPTCHA_HOST`, 2captcha by default). Used only by `captcha` `mode='solve'`, or `mode='auto'` with `WEB_SEARCH_NEO_CAPTCHA_AUTO_SOLVE=1`. |
| `WEB_SEARCH_NEO_CAPTCHA_LOCAL_SOLVE` | Set to `0` to stop the free local solving of slider captchas (TCaptcha, Geetest). On by default: it spends no money and sends nothing off the machine. Their measurement needs numpy (`pip install "web-search-neo[slider]"`); without it the solve reports that it cannot measure. |
| `WEB_SEARCH_NEO_CAPTCHA_AUTO_ON_TAB` | Set to `0` to stop the slider drag that a stalled submit or a challenge wait tries by itself on the tab the agent is driving. On by default; `WEB_SEARCH_NEO_CAPTCHA_LOCAL_SOLVE=0` covers it too. |
| `WEB_SEARCH_NEO_RETRY` | How many times an observing step (`wait`, `screenshot`, the `fetch_*` topics and the other reads) may be tried again when it failed while the page itself asked to wait. Default `2`; `1`–`5` are accepted, and `0`, `off` or `no` switch the repeat off entirely. A step that changes the page (`submit`, `click`, `fill`) is never repeated whatever this says, because its first attempt may already have gone through. |
| `WEB_SEARCH_NEO_UPDATE_REINSTALL` | Set to `0` so `update_companion` pulls the checkout without running the reinstall, even when the pull changed `pyproject.toml`, a setup file or a requirements file. The pull is reported either way; the note says the installed package may be stale. |
| `WEB_SEARCH_NEO_AUTO_UPDATE` | Automatic background updates in an editable checkout: on by default. Set to `0`, `false`, `off` or `no` to disable the worker and daemon watchers and the MCP supervisor (the server then runs without transparent worker restart). |
| `WEB_SEARCH_NEO_AUTO_UPDATE_INTERVAL` | Seconds between background update checks. Default `300`. |
| `WEB_SEARCH_NEO_AUTO_UPDATE_INITIAL` | Seconds before the first background update check after a worker or daemon starts. Default `15`. |
| `WEB_SEARCH_NEO_AUTO_UPDATE_WAIT` | Seconds the worker watcher waits for a detached `--update` process before checking again. Default `120`. |
| `WEB_SEARCH_NEO_AUTO_UPDATE_STATE` | Path to the shared auto-update state file (default under `%LOCALAPPDATA%/WebSearchNeo` on Windows or `$XDG_STATE_HOME/web-search-neo` elsewhere). |
| `WEB_SEARCH_NEO_AUTO_UPDATE_LOG` | Path to the auto-update watcher log (default `~/.web-search-neo/auto-update.log`). |
| `WEB_SEARCH_NEO_LEGACY_TOOLS` | Advertise the former wide tool list instead of the two compact tools. |
| `WEB_SEARCH_NEO_PLUGINS` | `os.pathsep`-separated plugin `.py` files or directories; plugins may add actions, observation topics, and search providers. |

The `WEB_SEARCH_NEO_BRIDGE_*` variables reach the daemon as well: a spawned one inherits the
environment of the server that started it, and one you run yourself with
`python main.py --bridge` reads them from that shell. A daemon that is already running keeps
the values it started with, so stop it with `--bridge --stop` after changing them. The two
`WSN_*_TIMEOUT` variables are read by the MCP server, not by the daemon: restarting the
server (or toggling it in the client) is what applies them.

`WEB_SEARCH_NEO_ALLOW_PLAIN_HTTP` accepts `1`, `true`, `yes`, or `on`. Without it, plain
`http://` to a public host is refused for both page fetches and browser `open`, and each
redirect hop is validated the same way. Link-local and cloud-metadata addresses
(`169.254.0.0/16`, `fe80::/10`, `metadata.google.internal`) are refused whatever the scheme,
and a public host may not redirect to a private one. Loopback and private addresses, plus
`localhost` and hosts ending in `.local`, `.localhost`, `.internal`, `.home.arpa`, `.lan`,
`.home`, `.intranet`, `.private`, or `.corp`, are always allowed over plain HTTP — and so is
any single-label host such as `http://nas/`, because a name with no dot cannot exist on the
public DNS and testing it by resolution would cost a lookup per URL and per redirect hop. So
local services such as ComfyUI or a dev server need no configuration change.

## Troubleshooting

### `python` is not found

If `python3 --version` works, use `python3` to create the virtual environment.
Otherwise install a supported Python version and reopen the terminal.
For later commands, use the [virtual environment's interpreter](#2-clone-and-install).

### MCP starts and immediately disconnects

Run `python main.py` with the checkout's `.venv` active and inspect `msp_server.log` (its location is
under [Start the MCP server directly](#3-start-the-mcp-server-directly)). Confirm that dependencies are installed in the checkout's `.venv` and compare the client's settings with the [generated entry](#4-lm-studio-configuration).

### Chrome does not start

Confirm Google Chrome is installed and can launch normally. The first Selenium Manager run may need network access to resolve a compatible driver.

### Attach mode cannot connect

Open `http://127.0.0.1:9222/json/version` locally. If it is unavailable, restart the managed Chrome launcher and make sure another process is not using the port.

### Current Chrome companion cannot connect

Call `web_info(topic="browser_status")`. Confirm that **Web Search Neo Companion** is
enabled at `chrome://extensions`, that the toolbar badge shows `ON`, and that
`current_chrome.daemon.linked` is `true` — that last one separates "the server cannot reach
the bridge" from "the bridge cannot reach Chrome". If port 8765 is occupied by something
that is not our daemon, stop that process, or set the same free `WEB_SEARCH_NEO_BRIDGE_PORT`
for the MCP and under **Settings → Bridge port** in the companion's popup. To take the bridge under your own
control while you reproduce the problem, stop the running one and start it yourself, then
follow `%LOCALAPPDATA%\WebSearchNeo\bridge-daemon.log` — that is where it writes, foreground
or not:

```text
python main.py --bridge --stop
python main.py --bridge
```

A badge that reads `OFF` means this companion is not connected and authenticated. Usually
that is because no daemon is listening — none has been started since the machine booted, the
last one exited after its idle window, or it was stopped. That is not a fault, but it is no
longer what you see between two agent calls.

Two other cases read `OFF` while the port is held by a perfectly healthy daemon, which is
why "start a daemon" is not the automatic answer: the daemon refused this companion's token
(the case above, and the daemon log names it), or a companion running in a *second* Chrome
profile authenticated later and displaced this one — the bridge holds exactly one companion
connection and the newest wins. Keep the companion enabled in one profile at a time.

While it is `OFF`, the worker retries with an
exponential backoff — about 1.5 seconds after the first
failure, doubling to a ceiling of one minute, and resetting to the floor as soon as a
handshake verifies. Starting the browser and reloading the extension reset that schedule;
the popup's **Reconnect** button retries at once, which is how you say "the bridge is up now"
without waiting out the current delay.

### The companion card shows a red “Errors” button

Expected on an idle machine, and harmless. Chrome records every refused connection attempt
to `127.0.0.1:8765` as an extension runtime error, so with no daemon listening the card
collects identical `ERR_CONNECTION_REFUSED` lines. Before 1.3.1 the worker retried every two
seconds and could bury the page under hundreds of them; the backoff above turns that into
roughly one line a minute. An extension cannot suppress the entries — Chrome writes them
itself — so clear them with **Clear all** if they are in your way, and judge the connection
by the badge and by `web_info(topic="browser_status")` instead.

### The companion stopped connecting after an update

This is the expected symptom of an unreloaded extension. From 1.3.1 the server reloads a
stale companion itself, so the check matters for a `git pull` that crosses 1.3.0 or 1.3.1,
or when `setup_current_chrome` answered `self_update: "unsupported"` or `"timeout"`.

1. Open `chrome://extensions` and press **Reload** on **Web Search Neo Companion**. The
   badge should turn `ON` within a few seconds.
2. If it stays `OFF`, open the card's **service worker** link and read its console. `no
   companion token yet, run setup_current_chrome` means `chrome-extension/bridge-token.js`
   is missing: start the MCP server from the clone, which writes it, or send a
   `setup_current_chrome` action. `the server did not prove it knows the companion token`
   (or a daemon-side `Companion token mismatch` close) means
   `chrome-extension/bridge-token.js` holds a different secret than the daemon does, and
   there is essentially one cause: that file belongs to a *clone*, while the secret it is
   compared against is per-user and singular. Chrome is loading one checkout and a server is
   refreshing another, so the copy Chrome reads never catches up. Start the server from the
   very directory **Load unpacked** points at, then reload the extension. Restarting the
   daemon does not help and never did after the daemon learned to re-read the token file:
   it already fetches the current secret from disk before calling anything a mismatch.
3. Check the card's version. It must read 1.38.1 once the reload has taken. A build older
   than 1.15.0 speaks bridge protocol 1 and is refused with `Expected Web Search Neo bridge
   protocol 2; update and reload the companion`; a newer one that is merely behind still
   connects, but Chrome only picks up the new manifest on reload.
4. `%LOCALAPPDATA%\WebSearchNeo\bridge-daemon.log` records the bridge's side: `Rejected a
   bridge extension that did not prove it knows the companion token` or `A bridge peer left
   during the challenge (token mismatch?)` confirms that something did reach the port but
   could not prove the secret.

The companion keeps retrying a refused handshake on its own — starting at about ten seconds
and slowing to at most two minutes — so once the cause is fixed it reconnects without help.
The popup's **Reconnect** button resets that schedule and retries immediately.

### `open` fails with `cdp.send timed out` on a busy machine

The symptom: in `profile_mode="current"` an `open`, or the first command after it, fails
with `Chrome bridge command 'cdp.send' timed out` while something else has the CPU - a
build, a render, a game engine, a local model. The cause is Chrome answering slowly, not a
broken bridge and not another session holding it up: with the CPU at 100 % Chrome was
measured taking 10 s to call a new blank tab "complete" and 12.7 s to attach its debugger,
ten times what an idle machine needs.

What the server does about it on its own since 1.30:

- It attaches the debugger as a step of its own. The default starts at 60 seconds
  and grows up to 240 seconds while a read-only probe answers. Progress appears
  in the server log and in MCP clients that supply a progress token. If attach
  times out, the server cleans up the tab it opened for the session.
- It lets its built-in timeouts wait for a busy machine. The bridge times its cheapest
  commands, and while the slowest of the last three minutes is 3 s or more, every built-in
  limit starts at four times that, up to 120 s. When a built-in limit still runs out, the
  CPU time the whole machine used during that wait is read: above 80 % the wait goes on one
  more limit at a time, up to four in all, and a timeout after that names the CPU load. A
  limit you chose yourself (`timeout_seconds` of `run_script`, an explicit CDP timeout) is
  never extended.
- `open` waits for the page until its own `timeout_seconds` and no longer. It polls
  `document.readyState` with short polls (five seconds at most, never longer than the time
  left); a poll the busy page left unanswered counts as "not ready yet", not as a failed
  `open`, and the error at the end says whether the page was still `'interactive'` or
  `'loading'`, or left the question unanswered.

To see whether the bridge is broken or Chrome is merely slow, run the probe from the clone
(it needs the companion connected and touches no other tab):

```text
python scripts/bridge_probe.py
```

It opens one blank background tab in the agent group and prints one line per step with the
seconds it took: `tabs.list`, `tabs.create`, `debugger.attach` (with the attach and setup
times the companion measured), `first script`, `second script`, `events.subscribe`,
`tabs.remove`. On an idle machine every line is well under a second and the last line is
`Every step answered quickly: the bridge is healthy.` A step of five seconds or more, or a
failed one, is listed after `Slow or failed:` and the exit code is 1: the bridge works and
Chrome is slow. `The companion is not connected` (exit code 2) is the other problem - see
[Current Chrome companion cannot connect](#current-chrome-companion-cannot-connect). A
line saying the companion is older than 1.30 means it still works, through a warm-up
script, but only a reloaded one attaches once per tab.

What is left for you:

- Retry once. When the message says the wait was extended because the CPU was busy, retry
  after the other work has finished.
- `the page did not finish loading within N s`: pass a larger `timeout_seconds` to `open`
  (the default is 20). `document.readyState was still 'interactive'` means the page was
  still fetching something and more time is the whole answer; `the page left the question
  unanswered` means the page itself got no CPU, so retry when the machine is less busy.
- A script of your own that needs longer: pass `timeout_seconds` to `run_script`.
- For `Chrome did not attach its debugger` on a busy machine, pass
  `"attach_timeout_seconds":240` on `open`, `attach_tab`, or `reattach`. With
  the CLI, set `WSN_ATTACH_TIMEOUT=240` in the `send` process environment for
  the same per-call effect. If the companion fails the probe, read
  `browser_status` for recovery guidance.

### Starting fresh after a reboot

Nothing needs clicking. With **Start with Windows** on (the default) the bridge is
already listening when you log in, and this computer's LAN node with it; otherwise the
first MCP run starts a daemon on demand. Opening Chrome then reconnects the companion by itself and
its badge turns `ON` within seconds. If it reads `OFF`, press **Reconnect** in the popup —
and **Reload** the card first when the folder Chrome loads is not the one
`setup_current_chrome` reports in `extension_directory`.

### A canvas/WebGL game loads but cannot be controlled

Call `web_info(topic="game_probe")` first. If it reports a game iframe, reuse its selector as `frame_selector` in the `input` and `render` actions. Call `web_info(topic="screenshot")` after input to verify the visible state change.

If `game_probe.frame_health.throttled` is true in current Chrome, call `web_action` with `{"action":"unthrottle","operation":"start","session_id":"game"}`. The bounded background compositor activation lasts at most 120 seconds. Use `operation="status"` to inspect the lease, `operation="stop"` to release it early, and `game_probe` to measure the actual animation rate.

To slow a typical canvas/WebGL loop continuously, send `{"action":"render","mode":"throttled","target_fps":10}` through `web_action`. For exact input states use `mode="step"`; each `input` action advances one frame, while the `step` action advances explicitly. Always restore `mode="normal"` when finished. Closing the MCP session also releases held input and restores normal rendering.

Both gated modes also freeze page time: `performance.now()` and `Date.now()` move by one
fixed frame delta per released frame, and `setTimeout`, `setInterval`, and
`requestIdleCallback` are queued against the same virtual clock. A game therefore sees a
constant `deltaTime` instead of the time the agent spent thinking. The gate is reinstalled
automatically when the page or the game iframe reloads.

Use one `input` action when different inputs must land in the same step-mode frame: each key entry has its own `tap`, `hold`, or `release`, while pointer entries support `hover`, `move`, `wheel`, button actions, absolute coordinates, `coordinate_mode="delta"`, or `coordinate_mode="relative"` under pointer lock. A tapped key stays down for the whole released frame, so engines that poll key state once per frame observe it. Send `release_inputs` as an emergency release for every held key and mouse button. If the contract is not in context, call `web_info(topic="action_schema", params={"action":"input"})` first.

### A page or a local service cannot be opened over http

Plain `http://` to a public host is refused; the error names the host and the override. Use
`https://`, or set `WEB_SEARCH_NEO_ALLOW_PLAIN_HTTP=1` for the server process. Loopback and
private addresses are unaffected and never need the override.

### The console or network topic returns nothing

Capture is armed when the session takes its tab, before the first navigation, so an empty
result is usually a genuinely quiet page rather than a missed one. Two cases are not: a tab
claimed with `attach_tab` is recorded only from the claim onwards, and a busy page evicts its
own history — each stream keeps the newest 500 entries within a 512 KB budget shared with the
other, and `dropped` says how many went that way. Re-open or reload the page and read again.
If the companion was updated in place, reload it at `chrome://extensions` first.

### A session stops working after Chrome was restarted

Expected, and deliberate. Chrome hands out tab ids from a counter that starts again with the
browser, so a session opened before the restart would address whatever tab inherited its
number — possibly one of yours. Such a session is dropped instead, with an error that says
to open the page again; nothing is sent to the new browser on the way out. A companion that
updates itself counts as a new run for the same reason: its reload drops every debugger
attachment those sessions stood on. Open the page again under the same `session_id`.

### Search provider is challenged

The only built-in search provider uses Google in Chrome. The default `challenge_mode="fallback"` cannot switch to another built-in search engine. Use `challenge_mode="manual"` only when you want a visible three-minute opportunity to complete the challenge yourself.

### PowerShell blocks virtual-environment activation

You can install and run without activation:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe main.py
```

The [configuration generator](#4-lm-studio-configuration) also works without activation.
