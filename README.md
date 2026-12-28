<p align="center">
  <img src="docs/assets/web-search-neo-cover.png" alt="Web Search Neo — free MCP web search and visible browser automation" width="100%">
</p>

<h1 align="center">Web Search Neo</h1>

<p align="center">
  Free, API-keyless web search and visible Chrome automation for AI agents through MCP.
</p>

<p align="center">
  <a href="https://github.com/modelcontextprotocol/python-sdk"><img alt="MCP" src="https://img.shields.io/badge/MCP-stdio-10b981"></a>
  <img alt="Python 3.10–3.13" src="https://img.shields.io/badge/Python-3.10%E2%80%933.13-3776AB?logo=python&logoColor=white">
  <img alt="No API key required" src="https://img.shields.io/badge/Search_API_key-not_required-14b8a6">
  <img alt="Chrome automation" src="https://img.shields.io/badge/Chrome-visible_automation-06b6d4?logo=googlechrome&logoColor=white">
</p>

Web Search Neo is an MCP server that gives a model two tools — `web_info` to
look, `web_action` to act — and behind them nine capabilities:

| Capability | What it is |
| --- | --- |
| **Search** | Google results in Chrome — the user's signed-in Chrome when the companion is connected, otherwise an isolated Chrome. No paid API, no provider key. |
| **Your own Chrome** | The already-open, signed-in browser you are looking at, driven through a local companion extension: tabs, forms, uploads, games, screenshots. |
| **Perception** | An accessibility outline, readable text, semantic element lookup, the page console, and its HTTP traffic. |
| **Isolation** | Separate Selenium profiles — isolated (the default for a new session), temporary, persistent, or attached. |
| **Site checks** | For your own site: a passive security report graded A–F, load metrics, HAR export, and step-by-step regression tests. |
| **Macro scripts** | Saved or inline flows with variables, conditions, loops, waits on the page or the network, sub-macros, parallel branches, questions to you, background jobs you can watch and stop from the popup, and schedules — validated before they run. |
| **Games for any model** | Frame-exact game input for agents, and an RL environment (`env`) for models that output action probabilities, with a Gymnasium-style Python client. |
| **Other computers** | The Chrome of another PC on your network, with `node="<name>"` on any call. Pair once with a button and a six-digit code; no key to copy. |
| **You stay in charge** | Driven tabs are marked (animated favicon, ghost cursor, captions, coloured tab groups), and **Take over** in the popup pauses every agent at once. |

`chrome` is the only built-in search route: it searches Google in Chrome, reads
the rendered results, and closes its tab afterwards. Plugins can still register
additional providers; an engine that keeps answering "nothing" where another
finds hits is tried last and named in `unreliable_engines`.

## Contents

- [Quick start](#quick-start) · [CLI agent guide](docs/AGENTS.md) · [Connect to LM Studio](#connect-to-lm-studio)
- [**Examples**](#examples) — copy-paste calls for the eight things people do most
- [**Check your own site**](#check-your-own-site) — `security_report`, `perf_report`, `har_export`, `test_run` · [the long version](docs/site-checks.md)
- [Deep dives: playing games](docs/playing-games.md) · [complex forms](docs/complex-forms.md)
- [Extending Web Search Neo](docs/extending.md) — plugin actions, observation topics, and search providers
- [Why Web Search Neo](#why-web-search-neo) — the capability table
- [Connect your already-open Chrome](#connect-your-already-open-chrome) · [The bridge daemon](#the-bridge-daemon) · [A busy machine](#a-busy-machine) · [Bridge authentication](#bridge-authentication)
- [**Other computers on your network**](#other-computers-on-your-network) — `node=` runs a call in another PC's Chrome; IP and location of each · [the long version](docs/remote-nodes.md)
- [Search behavior](#search-behavior) · [HTTP requests without a browser](#http-requests-without-a-browser) · [CAPTCHA and challenge modes](#captcha-and-challenge-modes)
- [Current Chrome automation](#current-chrome-automation) · [Chrome profile modes](#chrome-profile-modes)
- [Reading a page](#reading-a-page) · [Locators](#locators)
- [Console and network diagnostics](#console-and-network-diagnostics)
- [Forms and multi-step flows](#forms-and-multi-step-flows) · [Reviewable macros](#reviewable-macros) · [Macro scripts](#macro-scripts-logic-loops-background-jobs)
- [Where macros live](#where-macros-live) · [Macro files](#macro-files) · [There is no write API](#there-is-no-write-api)
- [Architecture invariants](ARCHITECTURE.md) · [Project-local and guarded macros](#project-local-and-guarded-macros)
- [Dialogs, downloads, navigation](#dialogs-downloads-navigation)
- [Canvas and WebGL games](#canvas-and-webgl-games) · [Render modes](#render-modes) · [Input latency](#input-latency)
- [Two-tool MCP contract](#two-tool-mcp-contract) · [Optional agent skill](#optional-agent-skill) · [Command-line client](#command-line-client)
- [Optional configuration](#optional-configuration) · [Transport policy](#transport-policy)
- [Tests](#tests) · [Safety notes](#safety-notes) · [Contributing](#contributing)

## Quick start

Requirements: Python 3.10–3.13 on `PATH` and Google Chrome 116+ for rendered browser tools.

```powershell
git clone https://github.com/NeoXider/web-search-neo.git
cd web-search-neo
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python main.py
```

The server uses MCP over stdio. Keep stdout reserved for MCP messages; rotating diagnostic logs are written to `%LOCALAPPDATA%\web-search-neo\logs\msp_server.log` on Windows, or `$XDG_STATE_HOME/web-search-neo/logs/msp_server.log` — by default under `~/.local/state` — elsewhere; `WEB_SEARCH_NEO_LOG_FILE` overrides the path. The companion bridge runs as [its own process](#the-bridge-daemon) and keeps a separate rotating log at `%LOCALAPPDATA%\WebSearchNeo\bridge-daemon.log`, or `$XDG_DATA_HOME/WebSearchNeo/bridge-daemon.log` — by default `~/.local/share/WebSearchNeo/bridge-daemon.log` — because two processes rotating one file collide on Windows.

For Linux/macOS activation and detailed setup/troubleshooting, see [INSTALL.md](INSTALL.md).

Then, in this order:

1. **Point your MCP client at it** — [LM Studio](#connect-to-lm-studio) below, or any
   client that runs `python main.py` over stdio.
2. **Optional: your own Chrome.** Load `chrome-extension/` once as an unpacked extension
   ([three steps](#connect-your-already-open-chrome)) so agents can work in your
   signed-in browser, visibly, in the `🟢 AI` tab group.
3. **Optional: other computers.** Do the same on another PC and press **Pair** in the
   popup's **Computers** tab ([how](#other-computers-on-your-network)).

Later, `python main.py --update` pulls the checkout and moves the bridge, the LAN node and
the Chrome companion onto the new code in one step.

## Connect to LM Studio

Open LM Studio's MCP configuration and add:

```json
{
  "mcpServers": {
    "web-search-neo": {
      "command": "python",
      "args": ["main.py"],
      "cwd": "C:/path/to/web-search-neo"
    }
  }
}
```

The Python executable is intentionally resolved through `PATH`, not pinned to a machine-specific absolute interpreter path. Restart or toggle the MCP server after changing the configuration. A ready-to-edit example is included in [mcp_servers.json](mcp_servers.json).

## Examples

Every example below is the argument object of one of the two tools:
`web_action` takes `{"actions": [...]}` and performs 1–32 ordered actions;
`web_info` takes `{"topic": ..., "params": {...}}` and reads state without
changing anything. One `session_id` is one page — reuse it across calls.

### 1. Search and read a result

```json
{
  "actions": [
    {"action": "search", "query": "model context protocol servers", "num": 5},
    {"action": "fetch_text", "url": "https://modelcontextprotocol.io/", "max_chars": 4000}
  ]
}
```

Search first, then read the page you picked. `fetch_text` needs no browser at
all; `fetch_many` reads up to 16 URLs concurrently.

### 2. Open a page and read it the way the agent does

```json
{"actions":[{"action":"open","url":"https://example.com","session_id":"demo"}]}
```

Opens the page in a fresh isolated, headless browser — the default for a new
session since 1.20. Add `"profile_mode": "current"` to open it as a tab of your
own Chrome instead, in the visible `🟢 AI` tab group, with your logins.

```json
{"topic":"page_outline","params":{"session_id":"demo","limit":60}}
```

Returns an indented tree of roles, accessible names, states, `ref:<epoch>:N`
handles, and on-screen boxes — the page as a screen reader sees it, not as HTML.

```json
{"topic":"find","params":{"session_id":"demo","query":"more information link","role":"link"}}
```

Ranked matches for a plain-language query when a CSS selector would be a guess.

```json
{"actions":[{"action":"click","selector":"a[href*='iana.org']","session_id":"demo"}]}
```

Clicks it. `click` and `wait` also accept a `ref:` handle or a piercing path
(see [Locators](#locators) for what each profile mode resolves).

### 3. Fill in a form and submit it

```json
{
  "actions": [
    {"action": "fill", "session_id": "intake",
     "fields": {"#full-name": "Ada Lovelace", "#topic": "demo", "#subscribe": true},
     "files": {"#attachment": "C:/docs/report.pdf"}},
    {"action": "submit", "session_id": "intake",
     "form_selector": "#intake-form", "submit_selector": "#submit-button"}
  ]
}
```

Text fields, `<select>` options, checkboxes, and file inputs in one call, then a
submit that runs native browser validation. `fill` reports `filled` and a
per-selector `errors` map, so a partial failure is visible rather than silent.
→ [Complex forms: the long version](docs/complex-forms.md)

### 4. Find out why a page broke

```json
{"topic":"console","params":{"session_id":"demo","levels":["error"],"limit":20}}
```

```json
{"topic":"network","params":{"session_id":"demo","only_errors":true,"limit":20}}
```

The page's own console — including uncaught exceptions with stack frames — and
every failed or 4xx/5xx request as `method status type ms size url`, back to and
including the navigation that opened the session: capture is armed before the
first request, so nothing has to be reloaded to be seen. Use `output="json"` on
`network` to get the request `id`, then read one body with the `network_body`
topic.

### 5. Play a game frame by frame

With the game already open in session `game`:

```json
{
  "actions": [
    {"action": "render", "mode": "step", "session_id": "game"},
    {"action": "input", "session_id": "game", "target_selector": "#game",
     "key_actions": [{"key": "ARROW_RIGHT", "action": "hold"}]},
    {"action": "step", "frames": 3, "session_id": "game"},
    {"action": "input", "session_id": "game",
     "key_actions": [{"key": "SPACE", "action": "tap"}]},
    {"action": "release_inputs", "session_id": "game"},
    {"action": "render", "mode": "normal", "session_id": "game"}
  ]
}
```

In `step` mode the page is frozen: page time only advances when a frame is
released, so the game measures a fixed delta instead of the model's thinking
time, and a tapped key stays down for the whole frame an engine polls.
→ [Playing games: the long version](docs/playing-games.md)

### 6. Work in a tab you already have open

```json
{"topic":"browser_tabs"}
```

```json
{"actions":[{"action":"attach_tab","tab_id":123,"session_id":"existing"}]}
```

Lists the tabs in your Chrome with their ids and group names, then claims one
without navigating or moving it. `close` later releases the session and leaves
that tab exactly where it was.

### 7. Check your own site before a release

```json
{"actions":[{"action":"security_report","url":"https://staging.example.com/","summary":"min"}]}
```

Returns the grade computed with Mozilla HTTP Observatory's tests and modifiers, and the
things to fix first. Without `summary` the answer carries every finding with its fix, the
arithmetic behind the score, the cookies' flags and the third parties the page
loads. `scope: "site"` crawls the site, `scope: "hosts"` checks several origins (a front end and
an API on `localhost`, graded in development mode). → [Check your own site](#check-your-own-site)

### 8. Drive the Chrome of another computer

```json
{"actions":[{"action":"nodes","op":"pair","address":"192.168.1.115"}]}
```

Returns a six-digit code; the other computer shows the same code in a Chrome
notification with **Allow**. Once it is allowed, call `op="pair"` again to save it, and
from then on add `node` to any call:

```json
{"node":"office-pc","actions":[{"action":"open","url":"https://example.com","session_id":"office-1","profile_mode":"current"}]}
```

The whole call runs on that computer, in its Chrome, and the answer comes back with
`via_node`. → [Other computers on your network](#other-computers-on-your-network)

### Where to go next

```json
{"topic":"capabilities"}
```

`web_info()` with no arguments returns the whole agent-facing contract: every
action with its required parameters, the observation topics, recipes, pitfalls,
limits, and worked examples. `web_info(topic="action_schema", params={"action":
"input"})` returns one full JSON Schema on demand.

## Why Web Search Neo

| Strength | What it means |
| --- | --- |
| Free search | Searches Google in Chrome; no paid search plan or API key. |
| Resilient fallback | Provider health, cooldowns, bounded retries, caching, and an overall deadline prevent one challenged engine from stalling the agent. Plugins can register extra providers. |
| Your current Chrome on request | With `profile_mode="current"` tabs open in the `🟢 AI` tab group of the Chrome you already use, so existing logins remain available while automation stays in the background unless `show` is explicitly requested. A new session without a mode opens isolated. |
| Reusable authorization | List and claim existing tabs, use the current signed-in Chrome, a persistent MCP-owned profile, or a DevTools attach window. |
| Authenticated companion | Server and extension prove knowledge of a machine-local secret to each other before a single command crosses the loopback bridge. |
| One bridge, many clients | The companion port belongs to a standalone bridge process, not to whichever agent happens to be running, so Claude Code and LM Studio can drive the same Chrome at the same time and the badge stays `ON` between calls. Each client is answered through an outbox of its own, so one that hangs delays nobody else. |
| Two-tool MCP surface | Models see only `web_info` and `web_action`; detailed action schemas are discovered only when needed. |
| Self-describing contract | `web_info()` with no arguments returns the actions, recipes, pitfalls, limits, and examples, so an external skill file is optional. |
| Semantic page reading | `page_outline`, `page_text`, `element_text`, and `find` return roles, accessible names, states, boxes, and `ref:<epoch>:N` handles across open Shadow DOM and same-origin iframes — and `element_text` hands over the whole content of one element, overflow-clipped tails included. |
| Visible failures | The `console` and `network` topics surface console output, uncaught exceptions with stack frames, and every HTTP request with status, type, duration, and size — recorded from the session's first navigation, not from the first time someone asks. |
| Deterministic frames | Gated render modes freeze `performance.now()`/`Date.now()` and queue page timers, so a released frame is a fixed delta instead of the agent's thinking time. |
| Concurrent work | Search, HTTP fetches, and independent browser sessions run outside the MCP event loop; 30 browser sessions work in parallel by default (the companion popup and `WEB_SEARCH_NEO_MAX_SESSIONS` both move it, `0` removes the cap). Agents running side by side must each take their own `session_id`, because that is the only thing separating them inside one server, and may pass `agent_label` on `open` so `browser_status` can say who is where. |

## Connect your already-open Chrome

`profile_mode="current"` drives this Chrome. Since 1.20 it is chosen explicitly
(or implied by `current_tab_id`); a new session opened without a mode gets an
isolated headless browser instead — see [the migration note](INSTALL.md#migrating-to-120-new-sessions-open-isolated).
`current` fails with a clear setup error when the companion isn't connected; it
does not silently open a different browser.

An agent prepares the bundled companion through the compact MCP contract:

```json
{"actions":[{"action":"setup_current_chrome"}]}
```

That call opens no page and touches no browsing data. It writes the shared secret
into `chrome-extension/bridge-token.js`, checks the bundled build against
whatever is connected, and returns `manual_steps` — the clicks that are left,
with the absolute path of the folder to pick — plus `token_ready` and
`token_file`. The one thing it can change is the companion itself: a connected
build older than the bundled one is asked to reload itself, reported as
`self_update` (`done`, `unsupported`, or `timeout`) with `replaced_version`.

Chrome does not let a program add an unpacked extension to a browser that is
already open: the installed set is signed inside `Secure Preferences`, policy
installs need a packed CRX behind an update URL, and a Chrome started without a
DevTools port cannot be given one later. So three steps stay with the user:

1. Open `chrome://extensions`.
2. Switch on **Developer mode**, then choose **Load unpacked**.
3. Select this repository's `chrome-extension` folder.

Keep **Web Search Neo Companion** enabled. Click its toolbar icon to open the
companion panel: it shows the bridge state and controlled-tab count, and offers
**Reconnect**, **Update**, **Release tabs**, a GitHub release/version check, a repository link,
and a persistent on/off switch. **Update** asks the bridge daemon to run `--update` on its own:
pull this checkout, start a fresh daemon and reload the companion onto the new files (the popup
closes on that reload; what it did is in `~/.web-search-neo/update.log`). An extension has no git
of its own, so the daemon does the pull; it refuses while an agent drives a tab here, and with no
daemon the button only reloads the companion onto the files on disk. Turning the switch
off closes the bridge and detaches every controlled tab. Its toolbar badge reads
`ON` while the companion is connected and authenticated to the [bridge daemon](#the-bridge-daemon),
which is between agent calls too, not only while one is running. Nobody has to
create or copy a token: it is written whenever the bridge comes up and on every
`setup_current_chrome` call.

Earlier revisions tried to perform those clicks through Windows UI Automation.
That code is gone: it depended on the interface language, on which window had
focus, and on a folder picker the automation backend does not enumerate. There
is no automatic substitute. If you would rather not install an extension at all,
`profile_mode="temporary"` and `profile_mode="persistent"` drive a Selenium
browser that needs no companion.

After the server is updated, the running companion keeps the code it loaded.
The server now reloads a connected companion whose manifest version differs from
its folder by itself (on `browser_tabs` and before `open`; both answers report it
as `companion_refresh`), but only while no agent holds a tab - a reload
detaches every debugger session at once, and a tab is held from `open` to
`close`, idle hours included (`python main.py --update --force` is the owner's
way past a session that never closes) - at most once per five minutes across
all server processes, and never again for a build whose reload did not take (the
answer then carries the manual steps). A companion that differs only in its code
hash (same version, an edited checkout) is reported, not reloaded. When the bridge has just (re)started,
the companion reconnects on its own retry schedule, which backs off to about a
minute: `browser_tabs` then answers `connected: false` with a `companion_note`,
and `wait_seconds` (up to 90) waits it out. If it still does not connect, the
companion popup's Reconnect (Restart companion when its service worker has
stopped) is the one action; Reload on its card at chrome://extensions is the
fallback.

**Automatic updates.** In an editable git checkout the MCP worker and the bridge daemon check upstream in the background (every 5 minutes by default, first check 15 seconds after start) and run the same detached `--update` as the Update button, only while nothing is being driven: no active tool call, no held tabs, no open current-Chrome sessions and no bridge claims. The update pulls fast-forward-only, reinstalls when an install spec changed, starts a fresh bridge daemon and reloads the companion. The MCP stdio server also runs a supervisor around its Python worker: after an update that changed Python files the worker is replaced in place, the MCP handshake is replayed and clients get `notifications/tools/list_changed`, so the session survives without restarting Claude Code or the harness. Installed wheels are left alone. Set `WEB_SEARCH_NEO_AUTO_UPDATE=0` (or `false`/`off`/`no`) to disable periodic updates, the daemon watcher and the supervisor; `WEB_SEARCH_NEO_AUTO_UPDATE_INTERVAL`, `WEB_SEARCH_NEO_AUTO_UPDATE_INITIAL` and `WEB_SEARCH_NEO_AUTO_UPDATE_WAIT` tune the timing in seconds, and watcher actions are recorded in `~/.web-search-neo/auto-update.log` (applied updates still land in `~/.web-search-neo/update.log`).

The bundled companion is version 1.36.1 (`tabs.quietUnload` is described in
"Dialogs, downloads, navigation"): reload it once for that to be live, with Reload
on its card at `chrome://extensions` or by restarting Chrome. Chrome does not refresh an unpacked
extension by itself, but from 1.3.1 the server does it instead: the worker
understands a `runtime.reload` command, and `setup_current_chrome` sends it
whenever the connected build is older than the bundled one. That only works for
a companion that can still authenticate, though: 1.15.0 changed the bridge
handshake (protocol 2), so an older build is refused before the command can reach
it. Upgrading *onto* 1.15.0 therefore costs one click, just as upgrading onto
1.3.1 did; the very first install still needs the three steps above, which no
program can perform.

So press **Reload** on the companion card at `chrome://extensions` once, after the
pull that crosses 1.15.0 (or 1.3.1). Skipping it leaves a build that cannot
authenticate:

- a service worker from 1.2.0 or older sends no token, and one older than 1.15.0 still speaks bridge protocol 1, so the bridge closes it with code 1008 and a reason that says to update and reload the extension on `chrome://extensions`;
- the badge then stays `OFF` and the worker retries on a slow ladder, from about ten seconds up to two minutes;
- the bridge daemon records the rejection in `%LOCALAPPDATA%\WebSearchNeo\bridge-daemon.log`, not in `msp_server.log`;
- a 1.3.0 worker also prints the close code and reason in its own service-worker console; an older one does not, so on a stale install the badge and that daemon log are the signal.

The bridge accepts only the fixed bundled extension ID, binds only to loopback, and never reads Chrome profile files, cookies, or saved passwords directly. The extension uses Chrome's standard [tabs](https://developer.chrome.com/docs/extensions/reference/api/tabs), [tab groups](https://developer.chrome.com/docs/extensions/reference/api/tabGroups), and [debugger](https://developer.chrome.com/docs/extensions/reference/api/debugger) APIs, plus `storage` for its own session state, [alarms](https://developer.chrome.com/docs/extensions/reference/api/alarms) for the long waits in its reconnect backoff, and `notifications` for pairing requests and macro jobs, with the permissions shown by Chrome.

A badge reading `OFF` means this companion is not connected and authenticated, which is usually — but not only — because nothing is listening on the bridge port: no daemon has been started since the machine booted, the last one exited after its idle window, or it was stopped with `--bridge --stop`. That is the normal state of a machine on which no MCP server has run yet, not a fault — but it is no longer the state between two agent calls, which is what it was when the port lived inside the MCP server. The badge also reads `OFF` in two cases where the port is very much held: when the daemon refused this companion's token, and when a companion in a second Chrome profile authenticated later and displaced it. So `OFF` is not by itself a reason to start a daemon — read `web_info(topic="browser_status")` and `bridge-daemon.log` before concluding the port is free. While nothing listens, the worker retries with an exponential backoff — about 1.5 seconds after the first failure, doubling to a ceiling of one minute, and dropping back to the floor the moment a handshake verifies. Chrome suspends an idle service worker after roughly thirty seconds, which is why the longer waits are `chrome.alarms` rather than timers: a timer that long would die with the worker. Chrome also logs every refused attempt as an extension error of ours and an extension cannot suppress that, so a red **Errors** button on the card of an idle machine is expected; before 1.3.1 the worker retried every two seconds and could fill that page with hundreds of identical `ERR_CONNECTION_REFUSED` lines. Starting the browser or reloading the extension resets the schedule, and the popup's **Reconnect** button retries immediately.

Keep the companion enabled in one Chrome profile at a time. The bridge holds exactly one companion connection and the most recent authenticated one wins, so a second profile with the companion enabled quietly takes the agent's tabs with it.

### Diagnose or start current Chrome

Read `web_info(topic="browser_status")` (alias `status`) and check
`current_chrome.health.state`. If Chrome is closed, run `{"action":"launch_chrome"}`.
If Chrome is running but the companion is disconnected, run
`{"action":"setup_current_chrome"}` for the extension setup on port 8765.
If the connected companion stays unresponsive, reload it at `chrome://extensions`.

Pass `auto_launch:true` explicitly on a current Chrome `open`.

```json
{"actions":[{"action":"open","url":"https://example.com","profile_mode":"current","auto_launch":true,"attach_timeout_seconds":240}]}
```

Chrome starts with its usual profile in hidden mode by default. `launch_chrome`
waits up to 30 seconds for the companion (`wait_seconds` accepts 1–180) and
reuses a running Chrome without opening a window. With `normal_windows:0`, the
user needs to open a normal window before a current-Chrome session can open a tab.
Windows also supports `window_mode:"minimized"`. Request `window_mode:"normal"`
only when the user asks for a visible launch.

### Dynamic companion widget

The toolbar popup (also on **Alt+Shift+N**, its suggested shortcut) is where the
companion is switched on, watched, and configured. It is a compact, icon-first
widget: one live status line with a pulse marker — `Connected`, `Connecting`,
`Waiting` plus the retry countdown, `Disabled`, `Paused`, or an error state — and a
**Take over** button beside it. Take over (or **Alt+Shift+P** anywhere in Chrome)
pauses every agent in this browser at once: commands that would change a page or a
tab are refused with a message telling the agent to wait, the toolbar badge reads
`II`, and **Resume** hands control back. Below it three tabs: **Overview** — three
figures (controlled tabs, tabs held against the parallel-session limit - or ∞ - with a
small capacity meter, the bridge endpoint), this computer's IP and place in one
strip (with a chip saying whether this computer is shared and reachable), and the agent
tabs; **Computers** — [other computers on your network](#other-computers-on-your-network):
the **Share this computer** and **Start with Windows** switches with what each means right
now, a pairing request from another computer with its code and **Allow** / **Deny**,
**Scan** and **Pair**, and **Send this tab**; **Settings**, including **Idle AI tabs**: tabs an
agent opened and left alone for an hour (by default) are closed, never a pinned, audible or
watched one. The **Macros** card lists running and recent macro jobs with their progress, a
**Stop** button, and the buttons of a job that asks you something; a background job that ends
or asks shows a notification. While agents work, the toolbar icon animates (its badge shows
a robot, or a padlock while a background macro job drives tabs), the logo in the panel
turns, each agent tab row shows a bar draining over its afterglow, and every
tab group holding a driven tab is coloured by state: green while an agent acted in the
last minute, yellow for the next five minutes, grey until an hour has passed, orange while
you have taken over — then it gets its own colour back. Icon buttons carry accessible
names (`aria-label`/`title`): release check, repository link, apply/reset port,
apply/reset session limit. A version chip and a GitHub release check round off
the top; **Settings** holds the port and session limit. Everything renders from the
status the service worker reports each second — connected, connecting,
waiting, disabled, or error — and nothing else: no fabricated connection state,
no secrets in the UI. Opening the panel never touches a page or a tab: it never
navigates, submits, closes, or releases anything on its own. (It does keep this
computer's sharing node and logon start as their switches say.)

![Companion widget connected](docs/assets/companion-widget-connected.png)

While the bridge is merely unreachable, the widget says so and shows when the
next attempt lands, which is what tells a stalled bridge apart from a
deliberate backoff:

![Companion widget waiting for the bridge](docs/assets/companion-widget-waiting.png)

Opening the panel — by click or by shortcut — performs no navigation and drives
no tab; it reads status.

Under **Settings**:

| Setting | What it does |
| --- | --- |
| **Bridge port** | The loopback port the companion dials, 1024–65535. It must match `WEB_SEARCH_NEO_BRIDGE_PORT` on the server. Applying it stores the value, drops the old socket, and reconnects at once; the port survives a browser restart. A privileged port is refused with the range rather than failing inside a connect nobody is watching. |
| **Active tab control** | Lets an agent interact with a tab it has claimed while you are viewing it. This preference is off by default and can only be changed from the companion popup. **Take over** still pauses every agent. |
| **Protocol access** | States what the companion will forward. It is a list, not a passthrough: only the DevTools methods this MCP issues reach the tab. |

On an unpacked installation you control, you can provision **Active tab
control** by putting `{"active_tab_control": true}` in
`chrome-extension/control.local.json` and reloading the companion. This local
file sets the default for the installation. Choosing a value in the popup
takes priority.

That allowlist is the answer to the obvious question about a companion holding
`debugger` on your signed-in tabs. Authentication proves a peer knows a
machine-local secret; it does not make that peer trusted with all of Chrome's
protocol. Any method outside the list is refused inside the extension, and a test
compares the list against the server's own call sites, so the two cannot drift
apart without the suite failing.

### The bridge daemon

The listener the companion dials is not inside the MCP server any more. It is a
standalone process — `bridge_daemon.py` — that owns `127.0.0.1:8765`, holds the
single connection to the extension, and relays commands for any number of local
MCP clients. `ChromeBridge` is now a client of it. Its public surface did not
change and neither did the frames the extension exchanges, so nothing an agent
calls looks any different.

Three things follow, and they are why the listener moved out:

- **The badge stays `ON` between calls.** The port used to exist only while an
  agent was running, so the companion spent most of the day disconnected and
  reconnected on its own backoff schedule whenever a server appeared.
- **Two MCP clients can share one Chrome.** Claude Code and LM Studio can now run
  at the same time; the second server to start used to fail to bind the port with
  `OSError: [Errno 10048]` and silently lose `profile_mode: "current"`. Since 1.30
  each of them is also answered through an outbox of its own, so a client that
  hangs cannot hold back the answers of the others - see
  [Working in the same Chrome as the user](#working-in-the-same-chrome-as-the-user).
- **The first call after a quiet stretch is not spent waiting.** A freshly started
  server no longer has to sit out whatever reconnect delay the extension had
  climbed to.

An MCP server starts the daemon as it comes up, if nothing is listening yet, so
the companion is connected before the first action rather than during it. It is
started detached — with no console window on Windows, in its own session
elsewhere, and never inheriting the stdio that carries MCP — and it outlives the
server that started it. On Windows the popup's **Start with Windows** switch (on
by default) also has it start at logon — one value under
`HKCU\Software\Microsoft\Windows\CurrentVersion\Run`, no service, no scheduled
task, no admin rights — so after a reboot the companion and this computer's sharing
are up before any agent runs. With the switch off it exists once an MCP server has
run, or once you have run one yourself, and it goes away again on its own.

On Windows the launcher deliberately bypasses a uv virtual-environment
`python.exe`/`pythonw.exe` redirector and starts the base `pythonw.exe` with
`CREATE_NO_WINDOW`, while preserving the venv through `__PYVENV_LAUNCHER__`.
This matters because a redirector can start the real console interpreter after
the original creation flags are gone; combining `DETACHED_PROCESS` with
`CREATE_NO_WINDOW` does not fix it, because Windows ignores the latter flag in
that combination.

Two entry points are yours:

```powershell
python main.py --bridge         # run the daemon in the foreground
python main.py --bridge --stop  # ask a running daemon to exit
```

For a companion configured to a non-default port, set the same port in the
daemon's environment before starting it (or in the MCP server's `env` block):

```powershell
$env:WEB_SEARCH_NEO_BRIDGE_PORT = "18765"; .\.venv\Scripts\python.exe -m web_search_neo.main --bridge
```

**Start with Windows** is the hands-off setup: the entry runs this checkout's
`main.py --bridge --at-logon` with `pythonw` (no console window), the daemon then
never idle-exits, and a few seconds in it starts this computer's LAN node while
sharing is on. The daemon writes the entry whenever the companion connects — so
installing or updating the extension switches it on — and rewrites it when the
checkout moved; switching it off removes it and is remembered
(`WEB_SEARCH_NEO_LOGON_START=0` makes off the default). The older
`scripts/install_bridge_autostart.bat [port]`, which drops a launcher into the
Startup folder for a checkout with a `.venv`, still works; running both is harmless,
because the second daemon finds the port taken and exits.

Quiet on Windows: nothing the agent runs may pop a console onto your screen. The
generated MCP configuration points at `pythonw` (no console, same stdio pipes) -
and past any venv launcher shim straight at the base interpreter, since a shim
starts the real one as a visible child - the daemon starts with
`CREATE_NO_WINDOW`, chromedriver is launched hidden, console MCP servers can
run behind `scripts/quiet_stdio.py`, and the test suite spawns
node and python windowless too. If a console window still
appears, its title names the owner: `node.exe` is a dev/test harness, `python.exe`
is an MCP server started with a console interpreter (regenerate the config with
`python scripts/make_mcp_config.py`), and anything else belongs to whoever
started it — not to this project.

After a reboot nothing needs clicking: the bridge is already listening (logon
launcher), and opening Chrome reconnects the companion by itself — its badge
turns `ON` within seconds on the same backoff it uses after any outage. If it
reads `OFF`, the daemon is not up yet or the token the loaded copy reads is
stale; run the MCP once (it starts a daemon on demand) and press **Reconnect**
in the popup, or **Reload** the card first when the copy Chrome loads is not
the folder `setup_current_chrome` reports.

`--bridge` exits quietly if another daemon already owns the port, because that one
serves just as well. It prints nothing while it runs either: the daemon logs to
`%LOCALAPPDATA%\WebSearchNeo\bridge-daemon.log`, foreground or not, and never to
`msp_server.log`, because two processes rotating one file collide on Windows.
`--bridge --stop` is the one that talks back — it says whether it stopped a daemon
or found none — and it never starts one.

Left with neither a companion nor a client attached, the daemon exits after
fifteen minutes. A connected companion on its own keeps it alive indefinitely —
that is the case where the badge stays on all day. Set
`WEB_SEARCH_NEO_BRIDGE_IDLE_SECONDS` to change the window, or to `0` to disable it;
a daemon inherits the environment of the server that spawned it, so setting it in
the MCP client configuration is enough.

The daemon reports its version during the client handshake, and versions are
ranked by component rather than compared as text — `1.3.10` is newer than
`1.3.9`, which the string order gets backwards. Only a **strictly older** daemon
is asked to exit and replaced with one of this server's own, so a daemon started
before a `git pull` cannot keep serving the old code.

A daemon that is **newer** than the server talking to it is used, not replaced.
That is the ordinary state of an updated machine, not a fault: an MCP server
keeps running the revision it imported at startup, so after a `git pull` every
daemon started from `main.py` is ahead of the server that started it. Refusing
that was unfixable from the user's side — the server evicted the newer daemon,
started a replacement from the same updated file, was handed the same newer
version again, and after two rounds gave up with an error blaming a second
checkout that did not exist. What matters for sharing a companion is the bridge
protocol, not the release number, and that is now the only skew that stops the
server: the message names the protocol each side speaks instead of guessing at a
cause.

Replacing an older daemon still gives up after two attempts, and the error names
both versions — and, when this process is running code the checkout no longer
has, says so and tells you to restart the MCP server rather than hunt for another
clone. The error is latched so that later calls do not restart the tug-of-war,
but the latch expires after ten seconds
(`WEB_SEARCH_NEO_BRIDGE_RECHECK_SECONDS`) and the look that follows is passive —
it starts no daemon and evicts none — so the state clears itself once the other
side is stopped, instead of surviving until someone restarts the server by hand.

`web_info(topic="browser_status")` reports the link under `current_chrome.daemon`:
`linked` says whether this server currently holds one, `version` and `pid` come
from the last handshake this server completed on that port — whether or not it
went on to link — and `server_version` is this server's own, so a skew is visible
as two numbers side by side. `version` and `pid` are cleared when the link ends;
they used to survive it, so a `startup_error` about the daemon now on the port
could sit next to the version of a daemon that had already exited.
`current_chrome.connected` still means what it always did — the companion itself
is attached — and a `daemon.linked: true` with `connected: false` is exactly the
case of a running bridge with Chrome closed.

### A busy machine

A Chrome that shares the CPU with a build, a render or a local model answers late,
and a late answer used to read as a broken bridge: `open` in `current` mode failed
with `cdp.send timed out` although nothing was wrong. Measured with the CPU at
100 %, Chrome took 10 s to call a new blank tab "complete" and 12.7 s to attach
its debugger, a tenth of that on an idle machine. Since 1.30 the server allows for
it on its own:

- **Debugger attach has its own budget.** The default starts at 60 seconds
  and extends in 60-second steps up to 240 seconds while a read-only tab probe
  still answers. The server waits on the original attach and logs progress.
  MCP clients that supply a progress token also receive progress notifications.
  Pass `attach_timeout_seconds` (5–600 seconds) on `open`, `attach_tab`, or
  `reattach` to set a fixed budget for that call. `WSN_ATTACH_TIMEOUT` sets a fixed
  default. A timed-out attach cleans up the new tab it created and preserves
  a tab the user lent to the session.
- **Built-in timeouts wait for a busy machine.** Two measurements decide how long
  a limit the server chose for itself lasts. The bridge times its cheapest
  commands (`debugger.attach`, `tabs.get`, `tabs.list`,
  `events.subscribe` - none runs page code or waits for a load) and keeps the
  answers for three minutes: while the slowest of them is 3 s or more, every
  built-in limit of the driver starts at four times that, up to 120 s. And when
  a built-in limit runs out, the CPU time the whole machine used during that
  very wait is read: above 80 % the answer is late rather than lost, so the wait
  goes on one more limit at a time, up to four in all, and a timeout after that
  names the CPU load. On an idle machine nothing changes - a page stuck in an
  endless loop uses one core and still fails at its usual limit.
- **A limit the caller chose is never extended.** `timeout_seconds` of
  `run_script`, an explicit CDP timeout and `WSN_ATTACH_TIMEOUT` itself are kept
  to the second.
- **`open` waits out a page that is still loading, and no longer than you said.**
  It polls `document.readyState` until `timeout_seconds` (default 20) with short
  polls - five seconds at most, never longer than the time that is left. A poll
  the busy page left unanswered means "not ready yet" instead of ending the whole
  `open`, and the wait ends at the caller's `timeout_seconds` however slow each
  poll is.
- **Timeouts say what happened.** A bridge command that got no answer reports how
  long it waited and the CPU load when that extended the wait.
  `browser_status` checks whether the companion still responds. A page that did not finish loading says
  so, names `timeout_seconds`, and says which of two things it saw:
  `document.readyState was still 'interactive'` (or `'loading'`) is a page still
  fetching something, `the page left the question unanswered` is a page starved
  of CPU.

What is left for the caller: retry once (when the message names the CPU load,
after the other work has finished), raise `timeout_seconds` on `open` for a heavy
page, and pass `attach_timeout_seconds` when the attach itself runs out.
To tell a broken bridge from a slow Chrome, time the bridge
directly:

```powershell
python scripts/bridge_probe.py
```

It opens one blank background tab in the agent group, attaches, runs two trivial
scripts, subscribes to the console and closes the tab, printing how long each step
took. Every line well under a second is a healthy bridge; a step that took five
seconds or more, or failed, is named at the end with the reminder that the machine
is busy. It needs the companion connected and touches no other tab. The
troubleshooting entry is in
[INSTALL.md](INSTALL.md#open-fails-with-cdpsend-timed-out-on-a-busy-machine).

### Bridge authentication

Loopback is not a trust boundary: every process running as the same user can open
`127.0.0.1:8765`, an `Origin` header stops web pages but not local programs, and the
extension ID is derived from the public `key` in the manifest, so it is not a secret
either. Before this release, a local process that reached the port first received the
full companion protocol, including `cdp.send` on any signed-in tab. Both sides now prove
knowledge of a machine-local secret before a single command is executed:

- a 32-byte random token — 64 hex characters — is minted on first use, by the daemon as it
  starts or by a server as it connects, and kept in
  `%LOCALAPPDATA%\WebSearchNeo\bridge-token` on Windows, or in
  `$XDG_DATA_HOME/WebSearchNeo/bridge-token` — by default
  `~/.local/share/WebSearchNeo/bridge-token`;
- the same secret is copied into `chrome-extension/bridge-token.js` before Chrome is
  asked to load the folder, so setup stays hands-free. That file is listed in
  `.gitignore` and is never committed or shared between machines;
- the token itself never crosses the socket (bridge protocol 2). The peer's `hello`
  carries a `role` and a fresh nonce; the daemon answers with its own nonce and an
  `HMAC-SHA256` proof over both, and only once the peer has verified that proof — with
  WebCrypto in the companion — does it send its own HMAC back. The proofs carry
  direction labels, so neither can be replayed as the other. A squatter on the port
  learns nothing from the companion, and a peer that sends anything else first is closed;
- an MCP server authenticates the same way with `role: "client"`; the `extension` role
  additionally requires the companion's `Origin`. Being a relay is not a way around the
  token: a local process without it is closed on both roles alike;
- the token file is written atomically and restricted to the current user — `0600` on
  POSIX, an `icacls` ACL on Windows — and a new secret is minted only when the file is
  missing. The daemon caps connections (64 open, 16 mid-handshake) and refuses a command
  for a tab another connected client has claimed.

A newly authenticated connection replaces the previous one, so a companion whose service
worker Chrome had suspended reclaims the bridge on reconnect instead of finding it held by
a stale socket.

The honest limit: the secret is a file owned by the user account, so any process running
as that same user can read it and impersonate either side. This closes the "whoever binds
the port first owns the browser" hole; it is not protection against malware already
running as you. The real fix is Chrome Native Messaging, where Chrome launches the server
itself and no port is listened on at all — it is tracked in [TODO.md](TODO.md). The
companion forwards only the DevTools methods on its `cdp.send` allowlist.

The daemon did not move that boundary, but it did change how long the door stands open.
The listener used to exist only while an agent was running — minutes a day on a normal
machine, which is the assumption the paragraph above was written under. Now it is held
by a process that outlives every agent call and stays up for as long as Chrome keeps the
companion attached, which in practice means the whole working day. Nothing about the
authentication moved: the bind is still loopback-only, both roles still have to present
the token, and a process running as you could always read the token file — same-user
processes were never excluded by any of it. What is larger is simply the share of the day
during which such a process finds something listening. Close it deliberately with
`python main.py --bridge --stop`, or quit Chrome and let it close itself: a daemon with
neither a companion nor a client attached exits after fifteen minutes
(`WEB_SEARCH_NEO_BRIDGE_IDLE_SECONDS`, `0` disables the timer).

## Other computers on your network

One MCP server can drive the Chrome of every computer on your network that runs Web
Search Neo with the companion. Three steps, once:

1. **On each computer:** install Web Search Neo and load the companion, as above. Its
   popup's **Share this computer** and **Start with Windows** switches are on by default:
   the computer answers on the LAN, and still does after a reboot. If Windows Firewall
   keeps the network out, the switch says so in amber and **Allow in firewall** fixes it
   behind Windows' own permission prompt.
2. **Pair:** on the computer that drives, open **Computers**, press **Scan**, then
   **Pair** on the computer found. It shows a Chrome notification with a six-digit code
   and **Allow** / **Deny**; press **Allow** if the codes match. No key is copied - the
   two computers agree on a secret and the key is handed over once, sealed. An agent can
   start the same with `web_action nodes op='pair'`.
3. **Use it:** add `node` to any call.

```json
{"tool": "web_action", "arguments": {"node": "office-pc", "actions": [
  {"action": "open", "url": "https://example.com", "session_id": "office-1", "profile_mode": "current"}
]}}
```

`web_info(topic="nodes")` shows this computer — LAN addresses, public IP, and the city,
region, country and network operator registries attach to that IP, plus whether the
firewall lets the LAN in — and every other computer: online, unpaired or offline, with
its IPs, location, latency and whether its Chrome is linked. `params.discover=true` scans
the LAN. Pairing is kept on disk on both sides; it ends only when the other computer
makes a **New key**, and a computer whose IP changed is paired again with **Pair**.
The **Computers** tab also sends the tab you are looking at to another computer.
Requests are HMAC-signed and replay-proof, but the traffic is not encrypted, so share on
a trusted LAN or a VPN. [docs/remote-nodes.md](docs/remote-nodes.md) has the protocol,
the security model and every setting.

## Search behavior

Search runs in Chrome via Google: the `chrome` provider opens a search tab (your
current Chrome when the companion is connected, otherwise an isolated Chrome),
reads the rendered results, and closes the tab. The normal agent call is:

```json
{
  "actions": [{
    "action": "search",
    "query": "best local-first MCP tools",
    "num": 5,
    "engine": "chrome",
    "fallback": true,
    "challenge_mode": "fallback"
  }]
}
```

Send that object to `web_action`. Search state is readable separately:

```json
{"topic":"search_status","params":{"check_live":true}}
```

It reports configured engines, current live availability, latency, cooldown
state, and detected challenges. A live probe is a diagnostic: a provider that
fails during the probe is not pushed into the cooldown used by real searches, so
checking status can no longer degrade the next search. Status checks are cached
for five minutes; search results are cached for two minutes.

`result_status` says how good an answer is: `ok`, `partial` (fewer hits than
asked), `empty`, or `off_topic` — no returned row mentions any word of the
query. An off-topic answer is treated like an empty one: the next engine is
asked, the skipped engine is listed in `engines_off_topic`, and such rows are
returned only when nothing better exists, with a `note`.

### HTTP requests without a browser

`http_request` sends any method with `headers`, `query`, `body` or `body_json` and
never opens a browser; a 4xx/5xx comes back with its status and the server's error
body, and every `Set-Cookie` is listed apart in `set_cookies`. By default no cookie
rides from one call to the next. Since 1.20 `http_session` names a cookie jar that
does:

```json
{"actions":[
  {"action":"http_request","method":"POST","url":"http://127.0.0.1:8000/login",
   "body_json":{"user":"demo","password":"demo"},"http_session":"api","agent_label":"qa"},
  {"action":"http_request","url":"http://127.0.0.1:8000/me","http_session":"api","agent_label":"qa"}
]}
```

- The jar belongs to `(agent_label, http_session)`: another agent using the same name
  never sees it. Jars live in the server process only, expire after an idle
  `WEB_SEARCH_NEO_HTTP_SESSION_TTL` (default 1800 s, at least 60) and are capped at 32,
  the least recently used dropped first.
- Cookies are matched by domain, path, `Secure` and expiry; cookies set on redirect hops
  are kept, a cross-origin hop still strips credentials, and a cookie the server deletes
  leaves the jar. `http_session_clear: true` empties the jar before the request.
- The answer's `http_session` block lists `sent_cookies` and `received_cookies` per hop
  with their flags. Values are redacted there and in `set_cookies`/`headers` unless
  `show_values: true`. A `Cookie` header and `http_session` in one call are refused.

### CAPTCHA and challenge modes

- `challenge_mode="fallback"` is the default. A challenged provider is skipped immediately and the search continues through another route.
- `challenge_mode="manual"` opens visible Chrome and waits up to `manual_timeout_seconds=180`. If you complete the challenge, the agent receives the open browser session; otherwise the window closes and fallback continues.

Detection answers "is a challenge in the way", not "does this page contain a captcha". It looks for a rendered provider widget — reCAPTCHA, hCaptcha, Cloudflare Turnstile, Yandex SmartCaptcha, PerimeterX, DataDome or AWS WAF — at least 20x20 pixels, walking open shadow roots and same-origin frames rather than only the top document, which is where the last three and anything one frame down were being missed. A bare `data-sitekey` counts only when the element or a nested frame says captcha, so a chat widget carrying one is not a challenge. Wording counts only in a page heading or in a short interstitial. Every page summary carries `challenge_detected`, `challenge_type`, `challenge_evidence` and `captcha_widgets` — the last lists every captcha seen, blocking or not, so an article with an hCaptcha in its comment form is reported without being called challenged.

A challenge with no box is the other half of this. An invisible Turnstile renders no picture and no checkbox — the whole widget is a container in the DOM and a hidden field its token would go into — so a visibility test walked straight past it while the site's own submit handler waited for a token that was never coming: the button sits on "Submitting…", no request leaves the page, and the console stays empty. Every page summary therefore also carries `invisible_challenge_pending`, and with it `invisible_challenge` naming the vendor, the state (`token_empty` when the hidden `cf-turnstile-response`, `g-recaptcha-response`, `h-captcha-response` or `smart-token` field is empty; `widget_hidden` when the widget rendered before its field existed), the evidence and what to do about it. It gates the form rather than the page, so `challenge_detected` stays false — but `captcha` with `op=detect` reports it, `mode='wait'` no longer calls it resolved, and a `click` that made no network request at all while it is pending comes back with `submit_blocked_by_challenge` and a reason.

The `captcha` web action can also hand a widget's sitekey to a third-party solving service (2captcha-compatible, `WEB_SEARCH_NEO_CAPTCHA_HOST`), but only on request: `mode='solve'`, or `mode='auto'` with `WEB_SEARCH_NEO_CAPTCHA_AUTO_SOLVE=1`, and always with `WEB_SEARCH_NEO_CAPTCHA_KEY` set, because every solve costs money. By default `auto` waits for a human. The returned token is applied only if the page URL has not changed, and the result reports success only when it was. Search `challenge_mode` never calls a service.

Slider captchas are solved on this machine instead of bought. Tencent TCaptcha (`#tcaptcha_transform_dy` and its `tencent-captcha-dy__*` parts, or the older `turing.captcha.qcloud.com` frame) and Geetest publish no sitekey, so there is nothing to send a service and no hidden field for a token to be written into: the answer is a drag, and the vendor grades the movement. `mode='solve'` and `mode='auto'` capture the widget's own picture, find the hole in it — the pair of vertical edges one piece-width apart, which is what the open-source slider solvers read — and move the handle along an accelerating path that overshoots slightly and eases back onto the target, because a linear 300 px move in six identical steps is exactly the signature these vendors score as a bot. Nothing leaves the machine and nothing is charged; `WEB_SEARCH_NEO_CAPTCHA_LOCAL_SOLVE=0` leaves every slider to a person. When the measurement is not sure of itself the drag is refused and the reason comes back in `slider_solve`, because an unsure guess spends the attempt and hands back a refreshed puzzle. The measuring code lives in `web_search_neo/captcha_solvers/` and needs numpy (Pillow decodes the capture, OpenCV is used only when the page really does serve the cut-out piece as its own image); `pip install "web-search-neo[slider]"` installs all three. Without them the solve reports that it cannot measure rather than guessing.

The same drag is used without being asked, where a captcha is what stands between the agent and its own work. A submit that produced no request at all while an unsolved widget sat on the page used to come back as `submit_blocked_by_challenge` and wait for the caller to run the captcha action; now the slider is measured and dragged first — nothing was sent, so a cleared widget means clicking once more submits once — and only a captcha that cannot be dragged here reports the block, with `captcha_auto_solve` naming the measurement that was unsure. `wait_for_challenge_resolution` solves before it waits for a person. A page with no challenge on it is not probed, plain reads never drag anything, and `WEB_SEARCH_NEO_CAPTCHA_AUTO_ON_TAB=0` puts every such captcha back on a human.

### A challenge you cannot see yet — name it first

A slider is the easy half. The other shape these vendors serve is a grid of pictures — "click the tiles that show X" — and until now this tool had no way to even say it was looking at one. `captcha_challenge {page_url}` reads the challenge through Tencent's own protocol: `cap_union_prehandle` answers only as JSONP GET carrying the page's Referer/Origin (the same address refuses a POST with 403, which is why third-party solvers stall on it), and its answer carries the challenge kind (`slider`, `word_click`, `icon_click`, `image_select`, `checkbox`), the instruction text, the grid size, the subcapclass and the hash-of-the-attempt config. It then measures the served picture against a shape built from that instruction and reports which colour bands were tried, the best score it reached, and whether anything is sure — with no answer sent when it is not. `site_aid=true` reads the id document the site publishes for itself (`GET /web/v1/captcha/aid-encrypted` on the origin its widget bundle calls; a console host is followed to its `api.` twin, because an SPA answers every unknown path with its own index.html) and returns the encrypted blob, its encoding, and the plaintext id when one is published. `captcha_answer {page_url, aid?, boxes?}` answers the challenge that was just read, not a freshly drawn one: `boxes` are `[x, y, w, h]` regions in the picture's own pixels, clicked in the order given, and without them it answers only when its own measurement was sure. Either way one attempt is spent only for a challenge whose hash was solved; otherwise it refuses, and no request is wasted (the same rule as the library call `web_search_neo.captcha_actions.captcha_verify`, which is not an action). `captcha`'s unsolved report now carries `challenge_classification`: vendor, challenge, the evidence it came from, whether this machine can measure that pair today, and — when it cannot — the sentence naming what is missing instead of pretending.

The reading of that grid puzzle is a library call, not a click: `web_search_neo.captcha_solvers.match_glyph_shapes(picture_png, strip_box, picture_box)` takes the widget's own target row and its picture, extracts every glyph and shape as a dark-ink component, and scores pairs by **two-sided chamfer distance swept over small rotations** - filled-mask overlap was measured useless on real pictographs (every building scored ~0.42), while the stroke itself separates them. Each row comes back ranked with `sure` true only when the best score is inside `SCORE_CEILING` and leads the runner-up by `MIN_LEAD`; a confusable pair says unsure rather than guessing, because one wrong click spends the vendor's attempt. Nothing here clicks or chooses an order: act on `all_sure` rows only.

A pictograph challenge says what it wants without using words, and it says it twice. `ins_elem_cfg.ins_list` in the same prehandle names each target glyph, the box it sits in inside the widget's own instruction strip, the order to click them in, and often the signed URL that strip is drawn from; `target_plan` reads that record out (`targets`, `boxes`, `sprite_urls`) instead of trying to recognise painted icons. When the colour-band measurement has no target text to look for, `captcha_challenge` now follows its own strip and answers with `sprite_match`: each declared glyph is cut out of the strip (its alpha channel is the glyph when the ground is transparent, the ink darkness when it is not), scored against every tile of the served picture by the same chamfer sweep, and reported per row with `tile_box`, `score`, `lead` and `sure`. `boxes` are the tiles in the order the challenge asked for — and they appear only when every row is sure. A strip drawn at a device-pixel scale is rescaled by the factor that fits and says which one (`strip_scale`); a strip whose declared glyphs fit nothing is refused rather than squashed to fit. The library call behind it is `web_search_neo.captcha_solvers.match_sprite_tiles(picture_png, sprite_png, glyph_boxes, cells=...)`.

### The other obstacles get the same treatment

A captcha is not the only thing standing between an agent and its work, and most of the rest the page itself says out loud. `auto_fix {session_id}` reads one snapshot of the page and applies exactly what that snapshot named — a live region asking to wait gets the wait (with `waited_seconds`, and `still_waiting` when it did not end), an unchecked checkbox with its own label gets a click on that label, a field whose hint states a format (`aria-describedby`, `data-format`, `.field-error`) gets that value. Every control address comes from the DOM, never from a guessed selector, and every thing it touched is reported by address. Where the page leaves a choice, `auto_fix` refuses instead of guessing: two different things to agree to is `several_consent_labels`, two candidate formats for one field is `several_formats_named`, a hint with no control named by it is `no_field_named`, and each refusal comes back with the candidates the page offered. A fix the page rejected (its control was gone) is listed in `skipped` with its reason rather than hidden. `consent=false`, `format_hint=false`, `wait=false` switch a family of fixes off; `selector` narrows the whole action to one control. It does not submit, click a button or solve a captcha — those stay the agent's decisions.

A page that states its demand in prose rather than on a control is read too: "please wait a moment", "by continuing you agree to our cookies and terms", "enter the date as DD.MM.YYYY", "select these in order" become the intents `wait`, `consent`, `field_format` and `ordered_selection`. `dry_run=true` reports what would be touched without touching anything — the right first call on a page you do not own. `undo=true` ticks a consent box back off when the fix was wrong, and refuses with `nothing_to_undo` when there is nothing of its own to take back. A sentence that names no intent is `no_intent_recognised`; one that could mean two things is `ambiguous_prose` with both candidates; an ordering demand is `ordered_selection_needs_agent`, because the order is a decision, not a click.

The same rule decides whether a step is tried again. An observing step (`wait`, `screenshot`, the `fetch_*` topics and the other reads) that fails while the page itself asked to wait is retried once, after the pause the page implied; a step that changes the page (`submit`, `click`, `fill`, `press_keys`) is never repeated, because its first attempt may already have gone through. A failure the page never asked to wait for is not retried either, and when repeats end the answer says why in `retry_stopped` with the attempts used. The rule lives in the one loop that runs every batch (`dispatch`), so `web_action`, a replayed macro and `test_run` behave identically. `WEB_SEARCH_NEO_RETRY=0` switches the repeat off; a number 1–5 allows that many repeats (it counts repeats, not attempts), and the ceiling holds whatever the environment says. Every step now also reports what it cost in `duration_ms`.

## Current Chrome automation

Yes — the agent can work in your normal already-open Chrome while you watch it. Ask for it with `profile_mode: "current"` (a new session without a mode opens isolated since 1.20). New pages go into a visible tab group named `🟢 AI` by default — the mascot is there so agent tabs are obvious in a crowded window, and the companion colours the group purple when it is the one creating it:

```json
{
  "actions": [{
    "action": "open",
    "url": "https://example.com",
    "session_id": "demo",
    "profile_mode": "current"
  }]
}
```

From there, inspect with `page_outline`, `page_text`, `find`, or `page_elements`,
then send ordered `fill`, `upload`, `click`, `scroll`, and `submit` actions through
`web_action` using the same `session_id`. `scroll` defaults to the viewport centre,
uses positive `delta_y` for down and negative for up, and returns before/after page
scroll metrics. Screenshots are returned by the `screenshot` info topic: its default
is the actual current viewport, `mode="full_page"` captures the document, and
`mode="region"` captures an exact `x`/`y`/`width`/`height` CSS-pixel rectangle
without resizing Chrome. The `screenshot` action takes the same modes inside a
`web_action` batch and writes the PNG under the download directory
(`WEB_SEARCH_NEO_DOWNLOAD_DIR`, default `./downloads`), answering with
`saved_to`, `size_bytes` and the image size; a `path` must end in `.png`, stay
inside that directory, and replaces an existing file only with `overwrite: true`
(all checked before the capture). `wait` with `seconds` is a plain delay that
needs no selector and no open session.

`type_text` has two modes. The default `mode="insert"` sends one CDP
`Input.insertText`, which React-controlled inputs see as a real edit. The focused
element is found through open shadow roots and same-origin frames (web-component
editors, TinyMCE, a game inside an iframe); a cross-origin frame counts as
unknown and the text is sent, while nothing focused or a read-only control is
refused instead of dropping the text. `mode="keys"` presses one key per
character (any script, Cyrillic included, at most 500) for canvas apps such as
Unity WebGL, which build text from key events and never receive an insertText.
Without a selector the keys go only to an editable control, a canvas, an element
with an explicit `tabindex`, or a frame; a focused button or link (Enter or Space
would activate it) or the bare page is refused, and a custom element that hides
its focus in a closed shadow root counts as unknown and is allowed. Keys into a
`tabindex` element are meant for canvas and game surfaces and come with a
`keys_warning`: on an ordinary site with keyboard shortcuts each character may
trigger one, so pass a selector for a text field there. A focused `<canvas>`
switches to keys by itself. `fill` writes text through the browser's input channel and,
when a React-style controlled input's value tracker still missed the edit,
raises one input/change event so `onChange` runs (`framework_resynced`);
`typing=true` stays for masked and per-keystroke inputs.

Every selector click reports what it did. `verified` is true when the URL or
title changed, the clicked element's own subtree or its ancestors mutated (a
ticking clock elsewhere on the page does not count, nor do the agent's own
overlays), focus moved somewhere other than the clicked element, or the element
left the document; false only for a top-document target that showed none of
that; null when it cannot be measured - a `frame_selector`, ref or `>>>`
(shadow) target. `post_state` carries the raw counts. Neither false nor null is
a reason to click again: the first click may already have sent a form or a
payment, so read the page first. `page_elements` marks a fragile selector (an
`nth-of-type` chain or a generated React id) with `stable_selector: false` and a
`suggested_locator` of role and accessible name for `click`, and surfaces
`data-testid` hooks.

Chrome sometimes replaces the tab under a page itself - a prerendered or
instant navigation, a restored discarded tab - and hands it a new id
(`chrome.tabs.onReplaced`). Companion 1.18.4 records exactly those replacements,
and lets the server look up the successor. The server claims the new tab ID
before sending a command to it. If another session or agent already drives
the new tab, the session is dropped instead. Nothing looser is ever followed: a
tab the lost one opened (a popup, a payment window) or a tab on the same URL is
not the agent's. Read-only
topics and `wait`/`screenshot` are repeated once on the new tab; every other
step fails with a `SessionTabFollowed` error that says so, and a tab that is
really gone still drops the session.

Named `isolated` and `temporary` sessions now persist by default: omit `persist` to keep
the browser available after an MCP server restart, or pass `persist: false` for disposable work.
An existing live session keeps its persistence choice. The anonymous `default` session and
`current`/`attach`/`persistent` modes keep their previous defaults. For the user's already-open
Chrome, request `profile_mode: "current"` and reuse existing tabs; if the user wants to watch,
choose a visible surface explicitly instead of silently using a hidden isolated browser.

After reconnecting, read `web_info(topic="browser_status")` for the full
`session_directory`. It includes names, last titles and redacted URLs, profile mode,
visibility and an exact `resume_action`. The eager contract shows the rows that fit in its
response budget and reports how many it omitted. Use `resume_action` to continue the same
page without navigation. A named `open` also continues parked owned work in its existing mode.
Another live server's session is listed but is not available for takeover. Explicit `navigate`
on a claimed current-Chrome tab keeps that tab and borrowed ownership; `open` retains its
separate rule of creating an owned tab rather than repurposing a borrowed one.

`open` also accepts explicit `persist: true` (with an explicit `session_id` - never `default`).
A new session must name its mode with it: `profile_mode: "current"` parks one tab of
the user's Chrome, `"isolated"` or `"temporary"` the server's own browser (below);
without a mode the call is refused, and a session already open or parked keeps its
own mode. In current Chrome it parks one tab. Only tabs the server opens can be parked: a tab
claimed with `attach_tab` is the user's, and `attach_tab` has no `persist`. Such a
session survives the MCP client process: at exit its tab is detached and left
open, and a record in the per-user state directory keeps its tab id, Chrome run,
agent group and redacted URL; while the session is in use the record is kept
fresh, and expiry never touches a live session. A later client continues it only
explicitly, with `{"action": "reattach", "session_id": ...}` (or `open` with
`persist: true`, or `attach_tab` on that same tab); a plain call never picks it
up. Re-attaching is refused with `success: false` - the record dropped, the tab
left alone - unless the tab is provably the same one: the same Chrome run, still
in the agent tab group, still on the recorded origin, and not driven by another
client. A server tab whose only change is the site it shows comes back as
`left_open_tab`, so it can be closed rather than forgotten. An explicit `close`
of a parked session closes its tab and reports it under `retired_parked`;
records expire after `WEB_SEARCH_NEO_PARKED_SESSION_TTL` (default 24 hours, at
least 60 seconds) and their tabs are closed the same way. `browser_status` lists
`parked_sessions`. `attach` is accepted as an alias of `attach_tab`.

Named owned `temporary`/`isolated` work uses a marked durable profile under
`WEB_SEARCH_NEO_PROFILE_ROOT/owned/<session-hash>/` (default root:
`%LOCALAPPDATA%/WebSearchNeo/profiles`). The existing parking registry is its authority;
at most 64 owned profile records are retained. An explicit close or expired parked TTL removes
only a matching marker/profile whose processes are proven stopped. A fresh dead browser does
not cause its persistent storage to be deleted.

The whole browser the server launched is parked instead of one tab. Chrome and
chromedriver are started so they can outlive the server; at exit the session is
recorded (chromedriver's URL and session, the pids with their start stamps, the
profile, the window it drove) instead of quit, and a later server continues it
with `reattach` or `open` + `persist: true`, on the same page and cookies. A record
is never taken over while another server holds that session live, and nothing is
killed on a pid whose start stamp no longer matches. All records in the same registry share one background watchdog. If its server dies without parking, the watchdog parks the record
and starts the parked TTL. A fresh marked profile remains recoverable even when its
browser process is dead. Cleanup happens only after the parked
`WEB_SEARCH_NEO_PARKED_SESSION_TTL` expires or an explicit `close`, with ownership,
marker and process-death proof. When the
MCP client runs the server inside a Windows job object that ends every child with
the client, `persist_warning` says its browser process may end with the client. A later MCP
process relaunches the same marked profile after verified process death, retaining cookies,
IndexedDB and localStorage; in-memory JavaScript and sessionStorage are not promised.
A launch interrupted before driver identity was published is retained as an unknown state:
it is neither blindly relaunched nor deleted. Inspect ownership/process evidence read-only
before explicit recovery; keep the registry and marker intact. Persistent and
attach browsers are never parked.

New tabs and popups of a Selenium session (temporary, isolated, persistent,
attach) are visible since 1.20. When a click, `click_text`, `submit`, `pointer`,
`run_script`, `input`, `press_keys`, `type_text`, `fill`, `scroll` or `wait` makes
the page open a window (`target="_blank"`, `window.open`), the answer carries
`new_tabs` with each window's handle, URL, title and opener; the session keeps
driving the tab it was on. `follow_new_tab: true` on `click` or `click_text` moves it
to the new window, and the `tabs` action lists (`op: "list"`), switches to (`"switch"`,
`handle` or `index`) or closes (`"close"`) the session's windows. A popup that
closes itself hands the session back to the window that opened it
(`tab_closed_by_page`). The last window is never closed by `tabs` - close the
session - and in an attached browser only windows its pages opened during this
session can be closed; closing the session closes them too. In the user's own
Chrome (`current`) new tabs stay the user's: `browser_tabs`, `attach_tab`,
`close_tabs`.

A `domain` filter on `cookies` means that domain and its subdomains, never a
substring, for `get` and `clear` alike. `op: "clear"` needs a domain - a cookie
name alone exists on every site - and deletes exactly the matching cookies
(partitioned CHIPS cookies with their partition), reporting what a fresh read
shows as gone and anything left as `not_deleted`. A domain without a dot or a
public suffix (`com`, `co.uk`, `github.io`) would match every site under it and
needs `confirm_clear_all: true` too. Chrome's own clear has no
filter at all and wipes every cookie of the profile - in current Chrome, every
login of the user - so clearing without a domain is refused unless
`confirm_clear_all: true` says that is really meant.

A session tracks whether it owns its tab, and never navigates one it borrowed.
An `open` on a session that claimed a tab through `attach_tab` opens the agent's
own tab in the `🟢 AI` group and hands the borrowed one back — the debugger
detaches, and the page the user was reading is neither closed nor navigated. The
freed tab id comes back as `left_claimed_tab`. `close` removes a tab that the
agent opened itself, and leaves a claimed tab open and detached, so the group no
longer accumulates abandoned pages; pass `close_tab: true` to close a claimed one
anyway.

Tabs the agent never opened are closed with `close_tabs`, naming the ids from
`web_info(topic="browser_tabs")`. There is no close-everything switch: closing a
tab cannot be undone, so each one is named. Two kinds are skipped rather than
closed — pinned tabs, which are the set a person keeps on purpose, and tabs
another agent is driving, where closing one would pull the page out from under a
running session. `include_pinned` overrides the pinned-tab rule, and every
skip says which rule it hit. Whether a tab actually went is decided against a
fresh tab list rather than against Chrome's acknowledgement, because
`chrome.tabs.remove` reports failure for a tab the user had already closed by
hand; a tab that was already gone is reported as `already_gone`, not as an error.
A session sitting on a closed tab is forgotten and its claim released, so a later
action cannot dispatch at a tab id Chrome has since reused. Both `close` and `close_all` report what they
could not release — a tab that would not close, a debugger that would not detach
— instead of answering `closed: true` over the top of it; closing a session that
was never open stays a no-op and says so in `note`. A tab the user closed by hand
frees its session slot the next time the session cap is reached, so the
server does not refuse to open a page because of tabs that no longer exist. `close_all` — and the
shutdown hook that runs it — applies the same rule instead of leaving every
self-opened tab behind. `close_all` closes only the sessions carrying your own
`agent_label` unless you pass `scope="all"`, and always reports `kept_sessions`
so a skipped session is never silent. The MCP doesn't read cookies or passwords; the page
simply continues using the authorization already present in Chrome.

Teardown is not unconditional, and the exception is the point of it. Tab ids
restart with Chrome, so a session that outlived a restart holds a number that now
names somebody else's tab. Every teardown path — `close`, `close_all`, the
shutdown hook, the cap sweep — asks first whether the session's browser run is
still the one it was opened in, and if it is not, sends nothing at all and forgets
the session. `close` reports that as `browser_gone: true` with a note;
`close_all` lists the affected ids under `browser_gone` and still answers
`closed_all: true`, because nothing of ours was left to leak. Both keys are absent
on the ordinary path. The claim is not released either: the daemon dropped its
whole registry when the run changed, so a release aimed at the old id could only
hit a claim made since. Before this, closing such a session sent `tabs.remove` for
the stale id to the new browser, closed a tab of the user's, and reported success.

`browser_status` answers the same way rather than describing a stranger's tab: a
session whose Chrome is gone is dropped and reported as `session_open: false`,
`browser_gone: true`, with a `next` saying to open the page again. It used to read
a page summary off whatever tab had inherited the id and answer `session_open:
true` — the same identity bug, in the topic an agent uses to check for it.

If the companion isn't ready, read `web_info(topic="browser_status")` and follow
`current_chrome.next`. `profile_mode="auto"` falls
back to a separate headless Selenium session, so it does not raise another window.

### Chrome profile modes

| Mode | Authorization and lifetime | Best for |
| --- | --- | --- |
| `isolated` (default for a new session) | Separate Selenium profile and storage, headless by default; named sessions persist unless `persist:false`; per-session `user_agent`, `timezone`, `locale`, `geolocation`. | Tests, audits, anything that should not see the user's logins. |
| `current` | Companion extension controls the user's open Chrome; chosen explicitly (or by `current_tab_id`). New tabs enter the `🟢 AI` group in the background; claimed tabs stay where they are. | Authorized sites, work alongside the user, existing tabs. |
| `auto` | Prefer `current`; fall back to a headless temporary Selenium profile if the companion is unavailable. | Portable background clients. |
| `temporary` | Clean separate profile, headless by default; named sessions persist unless `persist:false`; explicit close ends the profile. | Search, scraping, isolated tests. |
| `persistent` | MCP owns a durable profile under `%LOCALAPPDATA%\WebSearchNeo\profiles\<profile_id>`, headless by default. | Repeated automation with a separate signed-in profile. |
| `attach` | MCP connects to a Chrome process that you started with a DevTools port and does not close it on detach. | Watching the agent work in an already authorized managed Chrome window. |

#### Who opens and closes Chrome

`open` with `temporary`, `isolated`, or `persistent` starts an MCP-owned Chrome
through Selenium Manager, and `close` / `close_all` quits that process again —
the MCP genuinely opens and closes its own browser. `attach` connects to a
Chrome you started yourself (for example with
`scripts\start_managed_chrome.ps1`) and only detaches from it. `current` drives
the Chrome you already have open: the MCP never launches it and never quits it,
it only opens tabs the agent asked for and closes those same tabs back, while a
tab claimed with `attach_tab` is always handed back open.

#### Working in the same Chrome as the user

In `current` mode agent tabs open inactive in an existing window. The companion
prefers the agent group's window or another non-minimized window. If Chrome has no normal window,
the user needs to open a normal window. Navigation, input, attachment and capture
leave tab selection and OS focus alone. A discarded tab needs manual selection
by the user before attachment.

Selecting an agent tab pauses automated input and page scripts for that tab by
default. Switch tabs to continue, or turn on **Settings → Active tab control**
in the companion popup to watch the agent work in the tab you are viewing.
**Take over** (Alt+Shift+P) pauses all agents in either mode.

Foreground requests are disabled by default. To allow a one-shot handoff,
the computer owner must set `WEB_SEARCH_NEO_ALLOW_FOREGROUND=1` for the
server and bridge daemon before starting them. Only on the user's explicit
request, send `{"action":"show","session_id":"...","foreground":true}`.
The companion uses `Page.bringToFront` once. Input still waits until the
tab is in the background.

Chrome starves a tab nobody is looking at, which would make that useless: a
hidden tab gets no `requestAnimationFrame` callbacks at all, timers are clamped
to a second and then to a minute, and — measured on Chrome 151 — input dispatched
into a tab that has never been shown is *silently dropped*. So the companion
turns on focus emulation for every tab it drives, which restores all three
(49 fps, 4.5 ms timers, input delivered). The page believes it is focused and
visible while it is not, and stops believing it the moment the debugger detaches.

Two consequences worth knowing. A targeted keyboard action can change DOM focus
inside the controlled background page, but it does not take OS focus or change the
active user tab. Since Companion 1.19.0, viewport screenshots capture one fresh PNG
video frame with an 8-second frame deadline, then stop the owned recording. This
does not activate tabs, restore windows, resize the viewport, or alter emulation.
An existing recording or overlapping capture is refused. Full-page and region
screenshots still use Chrome's surface path (up to 45 seconds), which can stall
in an obscured window; use viewport capture or DOM/text instead. A timeout never
authorizes `show` or an automatic foreground retry. Reload the Companion and
reconnect the MCP server after updating to pick up both halves of this change.

Several agents can drive one Chrome at once, so tab ownership lives in the bridge
daemon rather than in any one server process: every tab an agent opens or claims
is registered there, an `attach_tab` for a tab another agent already drives is
refused with who holds it and for how long, and a claim is dropped the moment its
client's socket does — including an abrupt one, so a crashed agent cannot strand
a tab. A client that reconnects re-asserts its claims, and gives up any it lost.
New tabs are claimed before the daemon returns their IDs. Without a confirmed
claim the daemon refuses tab input and scripting. Give each agent its own MCP
client and each session its own `session_id`.

CDP keys, clicks, touch and scripts address the tab's renderer only. For
throttled workloads use `game_probe`, `unthrottle` or step mode where supported.
Managed headless Chrome starts with `--disable-background-timer-throttling`,
`--disable-backgrounding-occluded-windows` and `--disable-renderer-backgrounding`.
Use an isolated headless session for workflows that open browser-managed popups.

So the shape is one bridge daemon, one companion, and any number of MCP servers
behind it, each holding any number of sessions - a tab each, kept apart by those
claims. Since 1.30 nobody in that picture waits on anybody else. The daemon used
to answer every server from the one thread that reads the companion's socket, and
a websocket write blocks when the peer does not read: a single client that hung -
a stopped debugger, a suspended process - held that thread, and the commands of
every other agent sharing the browser timed out for a reason that had nothing to
do with them. Each client now has an outbox written by a thread of its own, in
order, so a slow client delays only itself, and one more than 256 MB behind is
disconnected instead of being buffered without bound. The first connection of a
freshly started server no longer fails under load either: both sides wait twenty
seconds for the other's handshake frame, where five was too short for a client
still importing. A Chrome that is merely slow is a separate case, handled in
[A busy machine](#a-busy-machine).

That register is also readable, which it had to become: a refusal arrives after an
agent has already chosen a tab, and the list it chose from said nothing. Every
client is told who else is on the bridge — `browser_status` reports
`current_chrome.daemon.clients` and a `claims` list naming each held tab, its
holder and whether it is ours — and `browser_tabs` marks a tab another agent is
driving with `driven_by`, so the choice is informed rather than corrected.

Agents inside **one** MCP server are not separated by any of that. Subagents of a
single run share one server process, so `session_id` is the only thing between
them, and two that both leave it at its default `"default"` are handed the same
session and the same tab: each one's navigation and typing lands in the other's
page. Nothing here can arbitrate — an MCP call carries no caller identity — so
the server does the one useful thing instead of pretending otherwise and says so:
`sessions_in_use` lists the sessions another caller is inside right now, and
`shared_session` with a warning appears on `browser_status` and on `open` when
this session is one of them. Give each agent its own `session_id` and they get a
tab each. The session cap is per process, so parallel agents share it too; it
defaults to 30 (`0` or `unlimited` removes it), the companion popup carries a user's own number to the server,
and `WEB_SEARCH_NEO_MAX_SESSIONS` in the server's environment overrides both. The
refusal at the cap names the setting and lists every holder - session, agent, tab,
age, idle time, busy flag and last URL. Sessions idle past
`WEB_SEARCH_NEO_SESSION_IDLE_TTL` (default 30 minutes, zero disables it) are checked
every minute and at capacity. Busy sessions and active macro jobs are protected.
Periodic cleanup detaches from personal Chrome. The companion handles closing
agent-created tabs according to the popup setting, retrying temporarily protected tabs.
`close_all` with `scope="all"` and `idle_for_seconds` releases orphaned
slots explicitly without touching anything in use.

Pass `agent_label` on `open` or `attach_tab` and the session records who opened
it. Nothing is refused without one — it is a courtesy, not a credential — but two
things become possible with it. `browser_status` lists every session in the
server with its owner, tab id and group, the page it was last seen on, when it
was created and last used, whether another thread is inside it, and `N of M`
occupancy; `capabilities` carries the same occupancy under `limits`. And
`close_all` defaults to `scope="mine"`: it closes the sessions with your label
(or, with no label, the unlabelled ones), lists what it left standing under
`kept_sessions`, and only ends everyone's work when asked with `scope="all"`.
Process exit still closes everything, because at that point nobody is left to own
a session.

In `profile_mode="current"` the label is also visible in the tab strip: `open`
and `attach_tab` prefix the tab's title with `[agent_label] ` (or
`[session_id] ` without a label), kept across navigations and reloads, while
page scripts and every read topic keep seeing the unlabelled title. Headless,
persistent, and attach sessions are never labelled. Pass `label_tab=false`, or
set `WEB_SEARCH_NEO_LABEL_TABS=0` in the server's environment, to turn it off.

The label says whose tab it is; three further signals say whether anything is
happening in it. Every action marks the page it ran in: the tab's favicon gets
a state dot in its top-left corner — green while an agent or a macro works and
for a minute after, yellow for the next five minutes, grey until an hour has
passed — and a padlock in the bottom-left corner while a background macro job
drives it, on top of the site's own icon, which stays whole and comes back clean
afterwards (an icon the page cannot read, on another origin without CORS, is
fetched by the server and handed back; the mark survives reloads and navigation,
and a page that rewrites its favicon does not wipe it) — so a glance at the
tab strip separates the tab being driven right now from the one abandoned an
hour ago. In the page itself, the element the action touched flashes for a
quarter of a second, in red when the action was refused, which turns a burst of
thirty clicks into thirty visible taps instead of a page that mutates on its
own. A small panel in the page's bottom-left corner names the agent and its
state; a click opens it - the last action and how long ago, how many actions, a
background job, and for an `env` game the step, reward and keys - and another
closes it (kept per tab). It lets clicks through while the agent is acting. And
a ghost cursor follows the agent's virtual pointer from action to
action, gliding between points with the agent's name riding next to it, landing
a fading ring on every press — red when the press was refused. All pointer
input here is synthetic CDP events, so the operating system's mouse never moves
and agents in different tabs cannot disturb each other or the user; the cursor
is one drawing per tab, purely for the watcher. All three are shown in every
session with a window, headless excepted, and all are drawn `aria-hidden` and
hidden before every screenshot, so nothing an agent reads back can see them. They
are on by default; the popup's **Agent presence** switch turns them off for this
Chrome without touching the bridge connection — the companion answers the
server's paint requests with success-shaped stand-ins, so actions are unaffected,
and flipping the switch mid-session takes already-painted tabs down at once. Set
`WEB_SEARCH_NEO_AGENT_PRESENCE=0` to turn them off everywhere instead: the server
environment wins over the popup.

Sessions are pinned to the browser run they were opened in. Tab ids restart with
Chrome, so a session that outlived a restart would address whatever tab inherited
its number — quite possibly one of the user's. Such a session is dropped, with an
error that says to open the page again, and nothing is sent to the new browser on
the way out. The companion updating itself counts as a new run, since its reload
drops every debugger attachment anyway.

For isolated work, opt into Selenium explicitly. `profile_mode="temporary"` and
`profile_mode="persistent"` are headless when `headless` is omitted; pass
`headless=false` only when a visible MCP-owned Chrome is intentional. Persistent
mode keeps a durable MCP-owned profile. Direct `attach` requires a dedicated
headless instance and reserves its DevTools endpoint to one session at a time.

`headless=true` cannot be combined with `current`: that mode drives a Chrome the
user is looking at, so the request is refused outright rather than quietly
answered by some other browser. `auto` with `headless=true` resolves straight to
`temporary` without even probing for the companion — worth knowing, because it is
the one way `auto` reaches a Selenium profile on a machine where `current` works
perfectly.

Start a dedicated headless Chrome for direct attach:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\start_managed_chrome.ps1 -ProfileId authorized -Port 9222
```

Let the agent attach to that running browser:

```json
{
  "actions": [{
    "action": "open",
    "url": "https://example.com/",
    "session_id": "authorized",
    "profile_mode": "attach",
    "debugger_address": "127.0.0.1:9222"
  }]
}
```

Chrome 136+ restricts remote debugging on the default data directory. The launcher uses a separate durable profile that stays available after MCP disconnects. [Chrome remote debugging security change](https://developer.chrome.com/blog/remote-debugging-port)

An ordinary Chrome window cannot accept a DevTools-port attach retroactively, which is why Web Search Neo includes its own companion extension. Codex's private extension/runtime isn't copied or required.

## Reading a page

Five observation topics describe an open session, from semantic structure down to raw selectors:

| Topic | Returns |
| --- | --- |
| `page_outline` | An indented tree of roles, accessible names, states, `ref:<epoch>:N` handles, and boxes. `limit=200` nodes, `output="text"` by default; `output="json"` returns one object per node with `rect`, `page_rect`, `center`, `visible`, `in_viewport`, and `occluded`. |
| `page_text` | The rendered text, with headings, list items, and table cells preserved. `mode="full"` is the whole `<body>`, same-origin frames and open dialogs included; `mode="main"` narrows to the main-content sub-tree and drops navigation, header, footer, aside, and form chrome. `max_chars=20000`, `include_links=false`. |
| `element_text` | The whole content of one element — not a clipped slice of the page. `selector` takes CSS, a fresh `ref:<epoch>:N`, or an `a >>> b` piercing path. `full_text=true` reads `textContent`, which no rendering filter may drop, so the tail of a scrolled-out code block or a collapsed panel is returned whole. `mode="text"|"html"|"outer"|"both"` returns the rendered text, `innerHTML`, `outerHTML`, or all three; `max_chars` clips at a paragraph boundary and says so with `truncated`. |
| `find` | Ranked matches for a plain-language `query` such as `"submit request"`, each with a `ref`, role, name, box, a `match_score` (query against the element alone) and the ranking `score` that adds context. `limit=5`, capped at 25; `visible_only=true` by default, so a control the page has not revealed yet is not a candidate; `role` filters rather than nudges. `low_confidence` means nothing on the page answers the query — the closest few still come back, as the guesses they are — and `ambiguous` means the top two matched *and* ranked equally, so document order picked the winner. `candidates`/`scored`/`matched`/`returned`, `truncated` and `aria_hidden_skipped` account for what was examined, cut, and skipped as hidden from assistive technology. |
| `page_elements` | The flat lists of links, forms, fields with `<select>` options, and buttons, addressed by CSS selector — or by a piercing path when they live in an open shadow root or a same-origin frame, or by an empty string when nothing addresses them uniquely, which is the honest answer and not a bug to work around. It covers the whole existing DOM, not only the viewport, so a rendered button below the fold is returned before any scroll. Each entry carries `visible` and, when it is not, a `hidden_reason`; visible entries come first. `limit` is capped at 1,000 per category; continue with `offset` and `range.<category>.next_offset` until it is `null`. `found`, `returned`, `truncated`, and `collector_truncated` account for the result and the 20,000-element safety cap. `limit` counts controls; `max_chars` (default 18,000) bounds the answer itself, because 200 controls of a large directory page came to 83,616 characters — more than a small model could receive. When the budget bites, `budget_truncated` is `true`, `budget_note` says how much was dropped, and `range.<category>.next_offset` is restated to point at the first entry that was not sent. `page_outline` and `find` take the same `max_chars`; `page_text` and `element_text` already had one. Lazy, infinite, and virtualized controls do not exist until the page creates them: `scroll`, wait, then reread from `offset=0`. Alone among the five it takes no `frame_selector`: it always walks the whole page, open shadow roots, and same-origin frames. |

```json
{"topic":"page_outline","params":{"session_id":"demo","output":"json","limit":80}}
```

The outline and `find` walk open shadow roots and same-origin iframes, including nested ones, and map every box into top-document coordinates so a reported `center` can be clicked or pointed at directly. A frame is mapped through the full transform of itself and its ancestors — `transform`, the individual `rotate`/`scale`/`translate` properties, and CSS `zoom` — because a frame scaled to fit its container is ordinary on a checkout page, and translating by its origin alone put the reported centre tens of pixels from the control. `center` is the point to aim at; `page_rect` is the smallest rectangle containing the mapped corners, which for a rotated frame is larger than the element itself and is not something to click. A chain that is not affine — a 3D `perspective` — can only be approximated flat, and those nodes say so with `page_rect_approximate` rather than presenting the guess as an ordinary number. A cross-origin frame appears as one node with `same_origin: false`; read it by passing its selector as `frame_selector`. A closed shadow root is walked like an open one when the session saw it being attached - every `attachShadow` call is recorded from the moment the session takes the page - and those roots are counted in `closed_shadow_roots`; one that already existed when a tab was claimed with `attach_tab` cannot be entered and is not counted. A node inside a frame reports the `frame` path that reaches it, verified to match exactly one element and written as a `#host >>> #inner` piercing path when the frame is itself nested or inside a shadow root; a frame with no such path is marked `frame_addressable: false` instead of being given a selector that would land in the wrong one.

`page_text` never answers with a blank page, and never hands a fragment over as if it were the page:

- `mode="main"` on a document that is one large form — a sign-up, login, or checkout page — used to drop everything as chrome. An empty result is now retried without the noise filter and reported as `fallback_used: true` with `mode_used: "full"`.
- A landmark is only trusted when it holds at least half of what the body renders, so an app shell whose real content is mounted outside its `<main>` no longer reads as `Loading...`.
- `excluded_chars` counts how many of the `body_chars` the body renders are missing from the answer, and `excluded` says why: chrome dropped by `mode="main"`, cross-origin frames, frames nested deeper than the shared frame-depth limit, a frame whose document has not parsed yet, or a clip at `max_chars`.
- Same-origin frames are read in place, `<dialog open>` and `role="dialog"` overlays that sit outside the chosen root are appended and counted in `dialogs_appended`, and `frames` reports what was entered, skipped as cross-origin, or too deeply nested.
- With `include_links=true` the link index is paid for out of the same budget, so the response stays inside the requested `max_chars` instead of overshooting it by the size of the listing.

### What `find` returns

Each match carries two numbers, because one number cannot say both things:

| Field | Meaning |
| --- | --- |
| `match_score` | 0–100. How well the query matched *that element alone*, before any ranking bonus: 100 the whole field, 62 a prefix, 45 a substring, 34 every query token present — times the field's weight. `matched_field` names the field it came from. |
| `score` | The ranking score: `match_score` plus context — in the viewport +18, an action-shaped query on an interactive element +12, the requested role +8, enabled +6, a child of `<main>` or `<form>` +4, disabled −15, a generic non-interactive node on a page that has interactive ones −12, a role other than the one asked for −20, occluded −25. It orders the results and says nothing about whether the page holds an answer. |

Field weights, and the values `matched_field` can take: `name` 1.0, `text` — the
element's own visible words, scored separately when an accessible name overrode
them — 0.9, `placeholder` 0.8, `title` 0.65, `testid` 0.6, `name_id` (the `name`
attribute and the `id`) 0.5, `role` and `value` 0.4, `href` 0.3.

The query is read the way an agent writes it: filler words (`the`, `to`, `click`) are
dropped from the words that must match while the whole query is still scored, a role word
(`link`, `button`, `field`) becomes a role hint that lifts elements of that role, and `terms`
says how the query was read. Table row headers and definition terms are searched too, and
such a match carries `answer`, the value it labels: `"release date"` finds the infobox row
**Release** and answers with the cell beside it (`1.0 / June 8, 2005; ...`). When a `title` or `aria-label` took an element's
name, `text` shows the words on screen.

Two flags sit on top of them, and they mean different things:

- `low_confidence` — nothing cleared `match_threshold` (25) on `match_score`, so
  the matches are the closest things on the page, offered as guesses. It is
  derived from `match_score` and never from `score`, which is the fix for a real
  failure: context alone is worth 36 points, so on any action-shaped query every
  visible enabled control cleared a bar of 25 and unrelated elements came back
  with `low_confidence: false`. A `role` filter is a filter too — if nothing of
  that role clears the bar, the result is `low_confidence` rather than a
  confidently wrong element of another role.
- `ambiguous` — the top two matched the query equally well *and* ranked equally
  (within five points on both), so document order alone decided which came first.
  Both are good matches; the choice between them is not, which is why it is a
  separate flag. It is computed before `limit` is applied, so asking for one
  answer still tells you the second was just as good.

The counts account for everything the page offered: `candidates` were examined,
`scored` resembled the query at all — weak role-word brushes included — `matched`
cleared `match_threshold`, `returned` fit inside `limit` (capped at 25), and
`truncated` says `matched` did not. `aria_hidden_skipped` counts elements skipped
because an ancestor is `aria-hidden` or `[hidden]`, by the same rule `page_outline`
uses, and `frames_too_deep` counts frames no topic enters. Under `low_confidence`
nothing cleared the bar, so `matched` is `0` while `returned` counts the guesses —
the one case where `returned` exceeds `matched`.

`low_confidence: true` is an instruction, not a footnote: re-query with different
words or a `role` filter. Clicking `matches[0]` because it is the only thing on
offer is how an agent ends up pressing *Cancel* when it meant *Submit order*.

### Locators

| Form | Example | Notes |
| --- | --- | --- |
| CSS selector | `input[name='q']` | Unchanged, and still the only form accepted everywhere. |
| Ref handle | `ref:3f9a1c04b7e25d18:12` | Issued by `page_outline` and `find`. The first field is the document epoch — 16 hex characters, also reported separately as `dom_epoch`; the second is the element number. |
| Piercing path | `#host >>> .inner` | The separator is a space-padded ` >>> `. Each step enters the element's shadow root - an open one, or a closed one the session saw being attached - or its document when the element is a same-origin iframe. Any number of segments may be chained. |

Ref handles carry the document they were read from — which, for a node inside an iframe, is that frame and not the top page:

- element numbers restart at 1 in every document, so the earlier `ref:N` form silently resolved to an unrelated element after a navigation — a `ref:1` saved from a search page addressed whatever happened to be the first node of the next page;
- a node inside a frame is numbered in that frame's own registry, so its epoch differs from the page's `dom_epoch`, and resolving it enters the frame that issued it. Until 1.3.2 every ref was minted in the top document, which made the natural `page_outline` → `click` sequence fail on a payment or consent frame — after a ten-second poll, blaming staleness for what was really the wrong browsing context;
- a handle whose epoch no longer matches now resolves to nothing, and the action fails with an explicit "read the page again with `page_outline`" message. So does a handle whose element has been detached from the DOM. Both fail immediately rather than polling: a replaced document does not come back, and the two cases are reported apart, since a frame that is still open but no longer holds the element can still be reached by the `center` coordinates the outline reported;
- a bare `ref:N` without an epoch is refused outright, with an error that says to read `page_outline` again: it carries no document identity, and answering it from whatever document happens to be loaded is the very mistake the epoch exists to prevent.

Ref handles and piercing paths are accepted by `fill` (both its field and its file keys),
`upload`, `click`, `wait`, `scroll`, the `form_selector` of `submit`, and the `element_text`
topic. `click` and `wait` took
plain CSS only until 1.3.0, which made the natural `find` → `click` sequence fail with
`InvalidSelectorException`; they now poll the resolved handle for the requested
`present`/`visible`/`clickable` state. The `submit_selector` still expects a plain CSS
selector. In the Selenium-backed modes (`isolated`, `temporary`, `persistent`, `attach`)
a ref or a piercing path is followed into whichever frame holds its element. Companion
`current` mode has no element handles: there the locator is resolved by script on every
call, from the top document, so a ref minted inside a frame is refused with an explicit
message - address an element in a frame with CSS and `frame_selector` instead. Plain CSS
is the form that works the same in every mode.

A CSS selector that contains ` >>> ` inside quotes or brackets — `div[data-op='a >>> b']`
— is no longer mistaken for a piercing path; the separator is only recognised outside
quoted strings and attribute brackets.

### `frame_selector` accepts less than the locators do

A `frame_selector` always names exactly one frame. A CSS selector matching more than one is
refused with the count, everywhere, rather than answered with whichever came first.

What differs is which *forms* are accepted. `render` and the reading topics —
`page_outline`, `page_text`, `find` — take all three, so a nested frame can be named by the
`#host >>> #frame` path the outline reports for it, as can `fill`, `click`, `wait`, `submit`
and `upload`.

The input actions take plain CSS and nothing else: `press_keys`, `pointer`, `touch`,
`input` (its key entries as well as its pointer entries), `pointer_lock`, and `game_probe`. They aim by
coordinate, which needs the frame's own box measured in the top-level page, and neither a
`ref:` handle nor a piercing path yields one. Both are refused before a single event is sent
— not half-way through a batch, which is what an `input` mixing keys and pointer entries
used to do — with an error that says to pass a CSS selector matching this frame and nothing
else. `pointer_lock` refuses them on `release` and `status` too, though only `acquire`
dispatches a click: one call cannot read the same string two ways.

`game_probe` sits on that side too, though it dispatches nothing. It reports canvas
rectangles that are then aimed at with the same string, so a probe that read one of four
matching frames while the input went to another was the same defect wearing a different hat.

So the sequence the games section leads to has one step in it: the outline names a nested
game frame `#host >>> #frame`, and that path cannot be handed to `game_probe` or `input`.
Give the input actions a CSS selector that is unique by itself, and keep the piercing path
for reading.

## Console and network diagnostics

The page's own console and HTTP traffic are readable without leaving the MCP contract:

| Topic | Returns |
| --- | --- |
| `console` | `console.log/info/warn/error`, uncaught exceptions and rejections with stack frames, and browser log entries. Filter with `levels`, `kinds`, `contains`; page through with `since_seq` and `limit=50`. |
| `network` | One compact line per request in the documented `method status type ms size url` order. Filter with `url_pattern` (a case-insensitive regex), `types`, `status_min`/`status_max`, `only_errors=true`, or `third_party_only=true` (other registrable domains than the page's). |
| `network_body` | One response body, by `request_id`, capped at `max_chars=20000`. |

```json
{"topic":"network","params":{"session_id":"demo","only_errors":true}}
```

One line per request, for example a form post the server rejected:

```text
POST 422 Document       4ms 0.5KB https://example.com/submit
```

`only_errors=true` keeps exactly these — failed requests and everything from 400 up — so a
post the server accepted is filtered out and an empty list is itself an answer.

Use `output="json"` on the `network` topic when you need the per-request `id` that `network_body` expects; the default text lines omit it.

`har_export {session_id}` writes the same journal as a HAR 1.2 file into the download folder,
for DevTools, a proxy or a bug report. It carries method, URL, status, type, timing, transfer
size, the security-relevant response headers and post data; request headers and bodies are
not recorded, and the file's `comment` says so.

Capture is armed when the session takes its tab, not when a topic is first read. In `current` mode the subscription is the last step of opening the tab, while it is still `about:blank`, so the requests and logs of the very first navigation are in the buffer — a single `open` reports the document, its subresources, and a 404 favicon without anyone reloading anything. This is a fix, not a nicety: network capture used to be armed by the first `network` read, so an agent that opened a page, saw it fail, and then asked which requests failed was told there were none.

`attach_tab` is necessarily different. Capture starts at the claim, and whatever the tab did before it was claimed was recorded by nobody and cannot be recovered — reload the claimed page if you need its load traffic.

The network journal keeps the newest 500 finished requests and reports how many older records were `dropped`; the console history keeps the newest 2,000 entries (`history_dropped`). Further ceilings belong to companion `current` mode alone, because there the buffers live inside the extension: each stream holds 500 entries between reads, a 512 KB budget is shared between console and network, and in-flight requests are capped at 1000. Those limits bite on a chatty page: one that fires 700 requests keeps the newest 500 and reports a little over 200 `dropped` — a few more than the arithmetic, because the shared byte budget evicts as well — and eviction is oldest-first, so the very first navigation is the first thing to go. Read `network` before the page has had time to bury it. An empty list next to a non-zero `dropped` means "evicted", not "quiet".

Both topics work in companion `current` mode and in the Selenium-backed modes; the Selenium path reads Chrome's browser and performance logs instead of the extension's buffer, so field coverage is close but not identical. It caps in-flight requests at 500 and keeps no byte budget. Its performance log is switched on when the session starts, and its page console hook is registered with `Page.addScriptToEvaluateOnNewDocument` before the session navigates anywhere, so it runs ahead of each document's own first script and the first page's boot output is covered too. That hook used to be installed the first time the `console` topic was read, which lost exactly those lines and made a reload the price of seeing them.

## Forms and multi-step flows

The short version: open the page, read it, `fill` everything in one call, attach
files through `files` or the `upload` action, reread every consequential live
choice, submit exactly once, then prove the outcome with fresh DOM/text.

```json
{
  "actions": [
    {"action": "fill", "session_id": "intake",
     "fields": {"#full-name": "Ada Lovelace", "#topic": "demo", "#subscribe": true}},
    {"action": "submit", "session_id": "intake", "form_selector": "#intake-form"}
  ]
}
```

- `fill` applies what it can and returns `filled`, `field_values`, `files_uploaded` and a per-selector `errors` map; `success` is `false` whenever `errors` is non-empty. Every write is read back off the control, so a `maxlength` truncation and an `oninput` handler that rewrote the value are errors naming both values instead of successes. `field_values` answers for every selector you sent, failures included — a refused control shows what it still holds, and `null` means nothing could be read back, because the selector matched nothing or the control has left the page.
- Sanitisation is not refusal. Whitespace trimmed off a `type=email` value, `\r\n` normalised to `\n`, a handler that lower-cases the input — the control kept what you gave it, in its own terms, and all three read back as filled. A byte-for-byte comparison used to call them failures.
- A `<select multiple>` is the one control that takes a list of values and reads back as one. A scalar sent to it *replaces* the whole selection rather than extending it, and a list sent to anything else is refused.
- Date, time, datetime-local, month, week, range and colour inputs are set rather than typed, since typing into them depends on the browser's locale. The value is rehearsed on a throwaway input first, so an unparseable one is refused **without touching the control** — no more valid-looking wrong date, no more slider dropped to its midpoint — and the error names the format the control wants.
- A `contenteditable` editor — TipTap, ProseMirror, Slate, Quill, a webmail message body — is written as a real edit and keeps its paragraphs: the text goes in a line at a time with a soft break between the lines (Shift+Enter, never Enter, which in a chat composer would send what is written so far), because inserting it in one go puts `\n` inside a single text node where it renders as a space. The read-back is `innerText`, not `textContent`, which ran every paragraph together and reported a fill that had worked as a refusal. If an editor folds the breaks away regardless, the error says exactly that and names the way through: put the text on the clipboard with `run_script` (`user_gesture=true`, `navigator.clipboard.writeText`) and paste it with a real `Ctrl+V` through `input`. Some chat composers never pick up a DOM write at all — their send control stays inert — so paste there always.
- `upload` no longer treats an empty file input as proof of failure. Any Dropzone-style widget takes the file off the input and uploads it itself, so reading the input back finds nothing a millisecond later while the file is already stored and its chip with the name is on the screen. `upload_state` says how far the evidence goes: `attached` (the input holds the files, which is exact), `taken_by_widget` (the input was emptied, and either the page now names the file or a POST/PUT/PATCH followed the attach) or `unconfirmed` (nothing vouches for it either way — which is *not* a refusal; `note` says to look for the name with `page_text`/`elements` and for the request in the `network` topic before attaching again). `success` is false only when the attach itself failed. `fill` with `files` reports the same thing in `upload_states` and `upload_notes`.
- `upload` says how the file got in: `attach_method: "set_file_input_files"` (Chrome read the path itself) or `"streamed"` with `stream_reason`. In your own Chrome, if Chrome refuses access to the file (a bare "Not allowed"), the server reads the file and hands its bytes to the page and reports `attach_method: streamed`; the page then sees synthetic `input`/`change` events (`isTrusted=false`). Chrome gives the same "Not allowed" when the companion's "Allow access to file URLs" is off and, apparently, when an administrator forbids file access - the two cannot be told apart. A refusal whose text names a policy is returned as an error.
- `fetch_links` returns a list of URLs; when the `limit` or the byte budget cut it, the last line starts with `# ` (`# truncated=true: …`, `# body_cut=true: …`) and is never a URL.
- `submit` runs native validation first and reports `validation_passed` with the offending field ids, then `submit_triggered` from the fired `submit` event or from the document being replaced — including a reload of the same URL, which a check on url and title alone reported as a failed submit. `submit_default_prevented` marks the SPA case where a handler cancelled the navigation on purpose. `submit_evidence` states in a sentence what the verdict rests on, and `new_tab_opened` warns that a `target="_blank"` result landed in a tab this session does not own — so the `url` and `title` beside it are still this page's, not the answer you are looking for.
- A checkbox takes `true`/`1`/`yes`/`y`/`on`/`check`/`checked` or `false`/`0`/`no`/`n`/`off`/`uncheck`/`unchecked`/`""` and refuses any other string, a `<select>` takes an option `value` or its visible text, and a file input must go through `files`/`upload`.
- Every control `fill` writes is blurred afterwards by default (`blur_after=false` leaves focus in the last one), because that is the only way the last field of a fill ever fires its `change` event. Three consequences follow and the third bites: focus ends on `document.body`, an autocomplete list the fill opened is dismissed, and a following `press_keys(["ENTER"])` goes to the body rather than the field — pass `target_selector`, with `focus_mode="click"` when the field needs a real click to take focus, when you mean to submit by keyboard. The `files` entries are the exception: nothing is typed into them, so nothing is blurred.
- `fill`, `click`, `submit`, `upload` and `wait` take `frame_selector`, so a form inside an iframe is addressable by name and not only through a ref.
- File inputs honor that frame context too: same-origin uploads are resolved inside the selected frame in the tab target, while cross-origin uploads use the child debugger target. A top-level matching input is never chosen as a decoy, and valid same-origin uploads no longer surface Chrome's opaque `Uncaught` evaluation error.
- `wait` takes `present`, `visible`, or `clickable`, and honours its `timeout_seconds` as passed up to 300 s - a larger value is cut to that and `timeout_note` says so (it defaults to 10). A timeout names the seconds actually waited in its message, so you can ask for as long as the target needs within that ceiling and read back what really happened.
- After any navigation or step change, read `page_outline` again: old ref handles are stale by definition. `dom_epoch` only tests one direction of that. A different epoch proves your refs are dead; the same epoch proves nothing, because the epoch belongs to the document and a wizard step that swaps its own markup in place keeps it while every ref it issued goes with the old nodes. A ref read inside a frame carries that frame's epoch rather than the page's, so a mismatch there is normal and not staleness at all.

For an application, payment, message, deletion, or other consequential terminal
action, keep `submit_attempted=false`. From a fresh `page_elements` read match the
exact target (`href` where available) and verify each critical selected value in
the live control; remembered defaults are not evidence. Set the flag as the
terminal button is clicked once. After any response or timeout, never retry that
button before inspecting URL, text, elements, console, and network — the first
click may already have succeeded. Stop immediately on terminal success text.

**[→ Complex forms](docs/complex-forms.md)** covers the rest with worked calls:
choosing between the three locator forms, finding a field by meaning when
selectors are generated, partial-failure recovery, multi-step wizards and SPAs,
fields inside Shadow DOM and same-origin iframes, what to do when
`challenge_detected` turns true, and how to trace a submit that silently failed
through `network` and `network_body`.

## Reviewable macros

A macro is a JSON file of `web_action` steps that lives in the calling project. Write it
with an editor, check it with `op=validate`, and replay it by name. Before a consequential
replay, preview the exact resolved steps with the same variables that will be passed to
`run`:

```json
{"actions":[{"action":"macro","op":"preview","name":"document-submit","variables":{"target_url":"https://forms.example/requests/42","resource_path":"C:/docs/request-42.pdf"},"project_root":"C:/work/my-project"}]}
```

`preview` loads the saved macro, validates that every placeholder was supplied,
and returns the resolved `steps` with `executed: false`. It never dispatches an
action or changes browser state. Review the canonical URL, form values, upload
path, and whether a terminal consequential action is present before sending the corresponding
`op: "run"` call.

It also checks every resolved step against the schema its action publishes, and reports
`steps_valid` with a `problems` list naming the offending step index and error. Because macro
files are written and edited by hand, the defect in one is usually a mistyped parameter rather
than a wrong click path — and without this check it surfaces mid-replay, after the steps
before it have already dispatched.

Preview is a review boundary, not proof that replay will succeed. After `run`,
check the batch result and freshly inspect the page. For applications, payments,
messages, or other consequential actions, use the guarded two-phase path below so the exact
terminal Submit or safe Click is attempted only once after live-state validation.

### Macro scripts: logic, loops, background jobs

A macro can decide and wait, not only replay. Any step takes `when` (run only if),
`save_as` (keep its result), `assert` / `expect` (check it), `retry` and
`on_error: "continue"`; control steps add `if`, `repeat`, `for_each`, `wait_until`, `try`,
`set`, `sleep`, `log`, `fail`, `return`, `break`, `continue`, `call` (another macro) and
`read` (any `web_info` topic — the network log, page text, the console). Parameters take
`{{expression}}` templates in a small, safe Python-like language with `find`, `count`,
`matches`, `json` and friends:

```json
{"actions":[{"action":"macro","op":"run_steps","steps":[
  {"action":"open","url":"https://example.com/upload","session_id":"job"},
  {"action":"wait_until","timeout_seconds":120,"steps":[
    {"action":"read","topic":"network","params":{"session_id":"job"},"save_as":"net"}],
   "test":"find(net, method='POST', url='~/api/upload').status == 200"},
  {"action":"return","value":"{{find(net, method='POST').url}}"}]}]}
```

`op=run_steps` runs inline steps without a file. Every script run is a job; `background:
true` on `run` or `run_steps` answers at once with a `job_id` (`op=job` with `wait_seconds`,
`op=jobs`, `op=cancel`), so a long wait no longer holds the call — or a single-call daemon —
open. Jobs are saved to disk, so another agent's server lists and stops them, and you see
them in the companion popup. `ask` pauses a job for your answer (popup or notification
buttons, or `op=answer`), `parallel` runs branches at once, and `op=schedule` runs a macro
every N seconds or at set times of day. `op=validate` checks scripts too. The full language, the answer's fields and recipes are in
[docs/macro-scripts.md](docs/macro-scripts.md). A macro with none of this still replays as
one batch, exactly as before.

### Checking a macro before it runs

`op=validate` reads a macro file and dispatches nothing at all. It is the check that
belongs before the first live run of a hand-written or generated macro, and it reports
every finding with the step index, what is wrong, and how to fix it.

```json
{"actions":[{"action":"macro","op":"validate","name":"document-submit","project_root":"auto"}]}
```

Errors are things that cannot work: an action name the server does not have, a required
parameter missing, a parameter that is not part of that action and would be refused at
dispatch, a placeholder used but not declared in `variables` — and, above all, a
`{{placeholder}}` inside a `run_script` script. That last one is the expensive mistake: the
value is pasted into the JavaScript as raw text, so anything containing a newline, a quote
or a backslash produces a syntactically broken program and the step fails with an opaque
`Uncaught` from inside the page. Pass the value through `args` and read it from
`arguments[0]` instead.

Warnings never make a macro invalid, because each of them can be deliberate: a variable
declared and never used, steps that drift between two different `session_id` values, and a
macro whose last meaningful step neither waits nor reads anything back — one that sends
something and then reports whatever the dispatcher happened to return.

A replay can be pointed somewhere else: `session_id` on `run` or `preview` rewrites the
session of every step, so a macro written for one tab runs in another without editing the
file. A macro that already drives two sessions is refused rather than collapsed into one,
because two tabs were the point; give those steps a `{{placeholder}}` session instead.

### Where macros live

There are two stores, and every macro answer reports which one it used, as `scope`,
`project_root`, and `storage`. A macro that appears to have vanished is almost always a
macro saved into the other one.

| `project_root` | Store |
| --- | --- |
| omitted | The per-user store, unless `WEB_SEARCH_NEO_PROJECT_ROOT` names a project. |
| `"auto"` | The project found by walking up from the working directory: `WEB_SEARCH_NEO_PROJECT_ROOT` first, then the nearest `.web-search-neo` directory, then the nearest repository root. |
| an absolute path | Exactly that project. |

`op=list` additionally reports `other_store`, so the question "is it in the other one?" is
answered by the call that raised it. The nearest marker wins, so a package that keeps its
own `.web-search-neo` directory inside a larger repository is its own project. Macro names
are traversal-safe, and the resolved store is additionally required to remain beneath
`project_root`; a symlink or junction that escapes is refused.

### Macro files

A project's macros are one `.json` file each under
`<project_root>/.web-search-neo/macros/`, intended to be committed with the project and
edited by hand. The shortest valid file is the step list itself:

```json
[{"action": "open", "url": "{{url}}", "session_id": "docs"}]
```

The full form adds the description and the placeholder defaults:

```json
{
  "name": "open-docs",
  "description": "Open one documentation page",
  "steps": [{"action": "open", "url": "{{url}}", "session_id": "docs"}],
  "variables": {"url": "https://example.com"}
}
```

Every step is exactly one `web_action` action object, so
`web_info(topic="action_schema", params={"action": "<name>"})` is the reference for what a
step may contain. The `variables` map is optional: placeholders are declared from the steps
themselves, so a hand-written file reports what it wants through `op=list` and `op=show`
without one. Name a variable only to give it a default. Each store gets a `README.md` stating this next to the files, because the
next reader of a committed macro directory is often a model that has never seen the schema.
A file that cannot be read as a macro is reported by `op=list` as `broken` rather than
skipped, so one bad hand edit never hides the macros beside it. The guarded-operation
ledger lives in the same directory and is never listed as a macro.

### There is no write API

A macro is a file, and that is the whole of it. Creating, editing, renaming, copying,
committing and deleting macros are ordinary file operations, done with the tools that
already do them well; the `macro` action only reads (`list`, `show`, `validate`), resolves
(`preview`) and replays (`run`, `guarded_stage`, `guarded_commit`). Moving a set between
machines is copying a directory.

This used to include a recorder, and the recorder is gone. It was never self-sufficient:
its own contract told the caller to save the recording and then hand-edit the JSON to turn
the changing parts into `{{placeholders}}`, so the path ended in an editor either way. Over
a full day of live use, every macro that actually worked was written directly as JSON and
the recorder was not used once, while it carried a class of defects of its own — races
between concurrent batches, steps attributed to the wrong open recording, a name quietly
borrowed by an explicit save. `op=validate` replaces it with the part that was actually
missing: a check that runs before the page does.

### Project-local and guarded macros

The engine is universal and domain-neutral. Domain rules belong in a saved macro or its
calling project, never in Web Search Neo core. Pass `project_root` — an absolute path, or
`"auto"` — to any macro operation to use that project's independent macro set and its own
guarded-operation ledger.

Consequential flows use a generic two-phase path. A guarded macro must end in exactly one
consequential action: explicit `submit`, or a safe `click`. A terminal click must be either
a plain CSS selector (required to match exactly one live element immediately before commit)
or exact rendered `text` plus an explicit `role` (the semantic dispatcher refuses zero or
multiple matches). Coordinates, `trusted=true`, substring text, ref handles, piercing paths,
and non-terminal submits fail closed. `guarded_stage` resolves the macro, then fails closed unless
`guard` provides:

- equal `target_url` and `canonical_url`, plus an optional domain-defined `identity_key`; query parameters are preserved because they may carry the target/requisition identity, while fragments are ignored;
- an explicit `allowed_hosts` policy and optional `denied_hosts` policy;
- an existing absolute `resource_path` that the resolved macro uploads exactly;
- the exact 64-hex `resource_sha256` for the current file bytes (case-insensitive input,
  normalized to lowercase after verification);
- a stable 16-128 character `idempotency_token` unique to this target;
- one or more live `assertions` over staged action results.

Host policy is data. Core contains no built-in site categories or denylist. A project can
deny platforms, production hosts, vendors, or any other domain-specific routes in its own
macro/configuration. The resolved macro must open the exact canonical target URL.

This neutral document-request example assumes result 2 is a fresh `page_text` checkpoint:

```json
{
  "actions": [{
    "action": "macro",
    "op": "guarded_stage",
    "name": "document-request",
    "project_root": "C:/work/my-project",
    "variables": {
      "target_url": "https://forms.example.com/requests/42",
      "resource_path": "C:/work/my-project/artifacts/request-42.pdf"
    },
    "guard": {
      "target_url": "https://forms.example.com/requests/42",
      "canonical_url": "https://forms.example.com/requests/42",
      "identity_key": "request-42",
      "allowed_hosts": ["example.com"],
      "denied_hosts": ["staging.example.com"],
      "resource_path": "C:/work/my-project/artifacts/request-42.pdf",
      "resource_sha256": "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
      "idempotency_token": "request-42-20260820",
      "assertions": [
        {"result_index": 2, "path": "data.text", "contains": "Request 42"}
      ]
    }
  }]
}
```

`guarded_stage` dispatches every step except the terminal consequential action. Only after all staged actions
succeed, the supplied SHA-256 matches the current resource bytes, and every semantic assertion
passes does it reserve a `checkpoint`. The normalized digest is returned by staging and stored
with the checkpoint. Review the
result and commit once from the same project store:

```json
{"actions":[{"action":"macro","op":"guarded_commit","checkpoint":"guard-request-42-20260820","project_root":"C:/work/my-project"}]}
```

The project-local ledger is marked `<action>_attempted` *before* terminal dispatch. A timeout,
lost response, second call, new token for the same target identity, or resource reused for
another target refuses replay. Every one of those refusals is final by design, so each names
the ledger file it is refusing from — otherwise a stage whose commit never ran leaves a target
that can never be staged again and nothing to look at. The guard proves one guarded attempt, not server acceptance;
inspect durable confirmation separately. Concrete domain macros should live with their
projects and are not bundled in this repository.

`guarded_commit` never retries the terminal action and does not infer remote acceptance. After
the single attempt, use ordinary read-only inspection actions (for example fresh page text or a
screenshot) to collect destination-specific proof.

## Check your own site

Seven actions for a developer reviewing a site they own before a release. The full
reference, the scoring table and a worked example are in
[docs/site-checks.md](docs/site-checks.md).

| Action | What it answers |
| --- | --- |
| `security_report {url}` | What is configured unsafely and how to fix it: CSP directives, HSTS, framing, `X-Content-Type-Options`, `Referrer-Policy`, `Permissions-Policy`, COOP/COEP/CORP, version disclosure, cookie flags and prefixes, https and the http→https redirect, the certificate, CORS on the page response, third-party scripts with or without SRI, mixed content, forms and password fields, `security.txt` and `robots.txt`. Graded A+–F like Mozilla HTTP Observatory v1.7.1 (its tests and modifiers reimplemented, pinned case by case; `score_explanation`); the report's extra checks never move that letter and feed a stricter `extended` score instead; `priority` lists the fixes in order. `scope`: `page` (plus your `paths`), `site` (a crawl of links and the sitemap, at most 50 pages, `robots.txt` honoured) or `hosts` (up to 10 origins); localhost and private addresses get a development mode with a production forecast. |
| `api_report {url}` | The map of the page's calls to its backend (method, path template, frequency, origins, XHR/fetch/WebSocket/SSE/beacon) and what every own-site API response says: CORS against credentials (wildcard+credentials and `null` refused), caching (a JSON or cookie-setting response cached as `public` is a finding, `no-store`/`private` pass), `Content-Type` and `nosniff` on JSON, error bodies (stack traces, server paths, framework versions - snippets and URLs masked, values never re-requested), transport (`ws://` vs `wss://`, `http://` from an https page, third-party origins), where tokens live (cookies by flags, localStorage/sessionStorage by name and format, JWT `alg`/`exp`/`signature` without any value), CSRF (`SameSite`, a visible token in state-changing requests) and secrets in query strings (values masked). It also reads **what the backend says about itself**: `errors[]` groups 4xx/5xx by method, path template and status with the body's shape (`object(2)`, never its values), header names and the error code/message, and `error_meanings[]` names what those responses publish - a role that guards routes (`access_scope` + the words it used), a billing or plan wall (`balance_or_plan`), a rate limit and the headers carrying it, a validation rejection and the parameter it named, and every one of them says **who refused** — `rejected_by: "edge"` for a CDN's own body (an empty 403 with edge headers says the edge stopped the call, not the service) or `"application"` for a JSON answer from the service itself, even alongside a `cf-ray`, so a staging wall and a production wall stop looking like the same wall. `probe_journal` is seeded from traffic already captured: per host, the `{id}` path templates this host answered and what each status meant there, capped per host with repeats merged into counts and no bodies or secrets - `route_verdicts` also names per-host prefixes where unauthenticated answers cannot read route existence (a gate runs before route matching) versus prefixes where they can — it costs zero requests because it reads nothing new. `contract_drift` compares the traffic with the site's own published specification (OpenAPI JSON or YAML, MCP/`llms.txt`, an announced link): paths in use that are not published, published paths nothing calls, and query names accepted but not documented. When no specification answers, it still reads `/sitemap.xml` as a **weaker published-paths source** (`published_paths_from_sitemap`: the paths it lists plus `observed_not_published` compared by path name only, since a sitemap publishes no methods or parameters) - one budgeted GET, counted in `requests_made`; when the page links to a sibling subdomain of the same site (`docs.<site>` is where sites publish their documents), that host's `/sitemap.xml` is read too - at most two such hosts, each a budgeted GET, and a foreign host is never read. No path is guessed or probed; its only GETs read documents the site publishes and appear in `requests_made`. Sends no requests of its own otherwise; `summary: "min"` gives the verdict alone. |
 | `secret_scan {url}` | Secrets and endpoints in the page's own scripts (cloud keys, tokens, JWT, private keys, high-entropy literals - values masked), routes from fetch/axios literals, a referenced openapi.json, sourcemaps and agent files (llms.txt, skills, MCP cards); sign-in forms; third-party scripts named, never fetched. `scope` widens to `site`/`hosts` without a browser. `sarif_to` writes SARIF 2.1.0 for CI, `baseline` compares with a saved report. |
 | `active_probe {url}` | Opt-in active checks: CORS preflight with a foreign Origin, OPTIONS/TRACE methods, open redirects on own links, one inert reflected token. Only own scope, budget and requests_made; never POST/PUT/DELETE, payloads, auth or fuzzing. |
 | `perf_report {url}` | TTFB, FCP, LCP and CLS with Web Vitals ratings, resources by initiator, the largest files, render-blocking files and what to change, from the page's own Performance API after a cold isolated load. |
| `har_export {session_id}` | The session's network journal as a HAR 1.2 file; `network {third_party_only: true}` shows only other sites' requests. |
| `test_run {url, steps}` | A regression scenario: every step is an ordinary action plus `expect` (`selector`, `text`, `url_contains`, `script`, `no_console_errors`, `no_failed_requests`, `action_fails`, ...), answered pass/fail per step with the failing check named. |
| `auto_fix {session_id}` | Applies what the page already asked for and reports each thing it touched: a consent checkbox by its own label, a field format taken from the hint attached to that field, and a wait when a live region says "please wait" (`waited_seconds`, plus `still_waiting` if the page is still waiting). Addresses come from the DOM (`#id`, `input[name=…]`, else a short path) — no guessed selector. It refuses rather than pick: `several_consent_labels`, `several_formats_named`, `no_field_named`, `no_intent_recognised`, `ambiguous_prose`, `ordered_selection_needs_agent`, each with the candidates it saw; a fix the page rejected is listed in `skipped` with its reason, not hidden. `consent`/`format_hint`/`wait` switch a family off, `selector` narrows it to one control, `dry_run` reports the change without making it, `undo` ticks its own consent click back off. It never submits, clicks a button or solves a captcha. |
| `captcha_challenge {page_url, aid?, site_aid?}` | Names the captcha challenge before anything is spent: vendor and kind (`slider`, `word_click`, `icon_click`, `image_select`, `checkbox`), the instruction, grid size and subcapclass read from the vendor's own prehandle answer (JSONP GET with the page's Referer/Origin), plus the measurement of its picture — bands tried, best score, and whether it is sure. `site_aid=true` reads the id document the site publishes for itself and reports the encrypted blob, its encoding and any plaintext id. No answer is sent, nothing is guessed. |

`security_report` is passive and stays inside the scope you give it: exact hosts (with
optional scheme and port) only — wildcards and public suffixes are refused, and a redirect,
link or sitemap entry leaving the scope is named, never followed. It sends ordinary GETs of
the pages, of `http://host/` (no path or query), of `security.txt`, `robots.txt` and the
sitemap, and one ordinary TLS handshake per https host — at most 200 requests, all listed,
redacted, in `requests_made`. With `scope: "page"` the page also loads once in a fresh
isolated browser, as any visit does; `browser_requests` summarises that traffic. It guesses
no paths, scans no ports, tries no origins, fuzzes nothing and never gets past a login or a
CAPTCHA; point it only at sites you own or may test. Cookie values never appear in the
answer.

`api_report` carries one more section: `probe_journal`, the dead ends this host already
showed - method, path, status - kept in `downloads/probe_journal/<host>.json` so a later
round can see which routes were already tried here. It is seeded only from traffic the run
itself captured (`web_search_neo.audit.probe_journal.seed_from_traffic(rows, bodies)`);
reading it sends nothing.

```json
{"actions":[{"action":"test_run","url":"http://127.0.0.1:8000/signup","session_id":"reg","steps":[
  {"action":"fill","fields":{"#email":"qa@example.com"}},
  {"step_name":"submit","action":"click","selector":"#send",
   "expect":{"text":"Check your inbox","no_console_errors":true}}]}]}
```

## Dialogs, downloads, navigation

| Action | What it does |
| --- | --- |
| `dialogs` | Reads the `alert`/`confirm`/`prompt` texts the page raised and sets how the next ones are answered: `policy: "accept"` (confirm -> true, prompt -> `prompt_text`) or `"dismiss"` (the default). Automatic in browsers the server launches; in your own Chrome only after the first `dialogs` call. A `click` reports the dialogs it raised. |
| `downloads` | Lists the files the session downloaded. Browsers the server launches download into their own folder under the download directory, never into `~/Downloads`; a `click` reports the files it downloaded. |
| `navigate` | Goes to a URL in an open session, keeping its browser, profile and viewport. `open` without `profile_mode` also keeps an existing session's mode. |

Chrome's own "Close site? Changes you made may not be saved" confirmation (the page's `beforeunload` handler: a Gmail tab with a message open, any editor) never stops a tab a session drives. The tool's clicks and keystrokes are trusted input, which is what makes Chrome honour that prompt, and the prompt would otherwise freeze `open`, `navigate`, `reload`, back/forward and `close` until a human pressed Leave. A small page guard is installed for every later document and in the loaded one, in current Chrome and in the Selenium-backed modes alike; only `beforeunload` is touched, `alert`/`confirm`/`prompt` stay with `dialogs`. Pass `keep_beforeunload=true` to `open` or `attach_tab` to keep the page's own prompts for a task that wants them; the answer reports `keep_beforeunload`. An attached tab gets its own behaviour back when the session lets go of it, and a tab you opened yourself is never touched. Needs companion 1.31.1 for the in-browser layer (a dialog fallback and a re-arm after the debugger is detached); an older companion still gets the page guard. Background and proof: `docs/beforeunload-prompt.md`.

## Canvas and WebGL games

Browser automation is not limited to DOM forms. The compact contract covers common HTML5 game controls:

| Call | What it does |
| --- | --- |
| `web_info(topic="game_probe")` | Reports canvases, 2D/WebGL context, iframe surfaces, document focus, sampled FPS under `animation`, loading time, the console warnings and errors new since the previous probe, and held input. |
| `input` | Mixes per-key `tap`/`hold`/`release` with pointer `click`, `double_click`, `hover`, `move`, `drag`, `press`, `release`, and `wheel`, using absolute coordinates, deltas, or unbounded relative motion, up to 16 entries of each kind. |
| `press_keys` | Keyboard-only shortcut: 1-8 `keys` plus `key_action` (`tap`, `hold`, `release`), `repeat` (1-50), `hold_seconds`, `focus_mode` (`focus`, `click`, `none`), and `hold_frames` (1-30), which keeps a tap down across N released frames in `step` mode. |
| `touch`, `touch_emulation` | `tap`, `press`, `move`, `release`, `swipe`, or `cancel` with up to ten simultaneous points; the emulation makes the page report `navigator.maxTouchPoints` and `ontouchstart` so a game's mobile code path actually runs. |
| `pointer_lock` | Acquires, releases, or reports pointer lock for first-person controls; while locked, `coordinate_mode="relative"` moves without clamping to the viewport, which is what feeds `movementX`/`movementY`. |
| `render`, `step`, `release_inputs` | Control the animation gate and safely reset held input. |
| `look` | Turns a pointer-locked camera by exactly `dx`/`dy`, split into `steps` relative moves over `duration_ms` (engines that clamp one big jump per frame still turn fully). |
| `wait_frames` | Lets N animation frames render - between the click that focuses a canvas and the first keys, which would otherwise be lost. |
| `unthrottle` | When `game_probe.frame_health.throttled` is true, applies renderer emulation and measures `raf_fps` again. |
| `screenshot` `wait_frames`, `pointer` `coordinate_space="image"` | Every capture reports image size, CSS box, `device_pixel_ratio`, `scale`, `frame_id` and `changed_since_last`; `pointer` can aim directly in the last capture's pixels. |
| `frame_selector` | Targets a cross-origin game iframe such as the one used by Yandex Games. |
| `env` | The page as an RL environment for a model that outputs action probabilities: `define` named actions (keys to hold or tap, a click) or just `keys`, the observation (a small pixel grid, a state script), `reward` and `done`; `reset`; `step` with an action name, an index or `probs` (sampled or argmax), or in per-key mode `key_probs` / `pressed` plus `frames` (how long); [`scripts/wsn_env.py`](scripts/wsn_env.py) is a Gymnasium-style client. See [docs/playing-games.md](docs/playing-games.md#a-model-that-outputs-probabilities-env). |

The verb of each action is namespaced because the dispatcher already owns
`action`: `key_action`, `pointer_action`, `touch_action`, and `pointer_lock`'s
`operation`.

Key names also accept the DOM spellings (`ArrowLeft`, `KeyW`, `Digit1`, `ShiftLeft`) and
`"Control+Shift+K"` chords; several keys in one `press_keys` are pressed together as a
chord. `ENTER` is the main Enter key (`NUMPAD_ENTER` the keypad one) and produces the
same `keydown`/`keypress`/`insertLineBreak` sequence as a real keyboard in both input paths.

Keyboard coverage includes `F1`-`F12`, `NUMPAD0`-`NUMPAD9` with the numeric keypad location, `MULTIPLY`/`ADD`/`SUBTRACT`/`DECIMAL`/`DIVIDE`, `META` (also `WIN`, `CMD`, `COMMAND`), the arrow, navigation, and editing keys, and any single printable character. A key held as `W` is released by `w` as well, and the release dispatches exactly the character that was pressed. A modifier held with `hold` is carried into subsequent mouse and touch events, so `Shift`-click and `Ctrl`-click behave as a user's would. Giving a canvas keyboard focus no longer costs a synthetic click, which used to reach the game as a shot or a jump.

Example for a game hosted inside an iframe:

```json
{
  "actions": [
    {"action": "open", "url": "https://yandex.ru/games/app/geometry-dash-ufo-2d-371298", "session_id": "ufo", "headless": false},
    {"action": "render", "mode": "step", "session_id": "ufo", "frame_selector": "#game-frame"},
    {
      "action": "input",
      "session_id": "ufo",
      "frame_selector": "#game-frame",
      "key_actions": [
        {"key": "W", "action": "hold"},
        {"key": "S", "action": "release"},
        {"key": "SPACE", "action": "tap"},
        {"key": "E", "action": "tap"}
      ],
      "pointer_actions": [
        {"action": "hover", "x": 640, "y": 360},
        {"action": "wheel", "x": 640, "y": 360, "delta_y": -240},
        {"action": "move", "x": 15, "y": -5, "coordinate_mode": "delta"}
      ]
    },
    {"action": "step", "frames": 5, "session_id": "ufo"},
    {"action": "release_inputs", "session_id": "ufo"},
    {"action": "render", "mode": "normal", "session_id": "ufo"}
  ]
}
```

Send the batch to `web_action`; use `web_info(topic="game_probe", params={"session_id": "ufo", "frame_selector": "#game-frame"})` or the `screenshot` topic to observe it.

A batch like that one ends with `release_inputs` and `render mode=normal` for a reason, and `web_action` stops at the first action that fails unless `continue_on_error=true`. So the failure of a single `input` in the middle is the case where the cleanup at the end never runs and the page is left frozen with keys held. Either send the cleanup as its own call, or pass `continue_on_error=true` on any batch whose tail is cleanup.

For a top-level canvas application such as `https://redoschool.ru/demo/?auto=true`, omit `frame_selector`. Pointer coordinates are relative to the selected top-level viewport or iframe.

**[→ Playing games](docs/playing-games.md)** is the full walkthrough: a complete
run from `open` to the win condition, why a tapped key is held across the frame,
the auto-repeat that keeps a held key alive after a respawn, iframe coordinate
handling, pointer lock, touch games, and the cleanup that must happen at the end.

### Render modes

| Mode | Behavior |
| --- | --- |
| `normal` | Removes the render gate and returns to the page's normal `requestAnimationFrame` loop and real clocks. |
| `throttled` | Continuously releases animation callbacks at no more than `target_fps`, for example 10 FPS. `target_fps` defaults to 10 and is clamped to 1-60. |
| `step` | Holds queued animation callbacks. The `step` action releases 1-120 frames explicitly; every `input` action also releases exactly one frame. |

While the gate is engaged — in `throttled` as well as in `step` — page time is frozen:

- `performance.now()` and `Date.now()` advance by exactly one frame delta of 16.667 ms per released frame;
- `setTimeout`, `setInterval`, and `requestIdleCallback` are queued against that same virtual clock and run immediately before the frame's animation callbacks. Without this a game reads the agent's thinking time as its `deltaTime`, and a batch of frames released back to back arrives with a delta near zero;
- promises and `queueMicrotask` are not gated, and `new Date()` still reports wall-clock time;
- queued timers are handed back to the real scheduler, with their remaining delay intact, when the mode returns to `normal`;
- page time never runs backwards. Stepping carries the clock *ahead* of wall time — sixty frames released back to back advance it by a second in barely a moment — and returning to `normal` keeps that gap instead of dropping it. Handing the native clock back used to lose the whole gain at once, measured at −5.9 s, which a game reads as a negative frame delta. A session that has stepped keeps the clock wrapper for the rest of its life, since only the wrapper can go on applying the offset; one that never stepped gets the untouched native clock back.

`render` also accepts `frame_delta_ms`, `freeze_time`, and `gate_timers` when an
engine needs something other than those defaults. Two knobs stay Python-only, on
`browser_tools.set_render_control(...)`: `key_repeat=False` disables the auto-repeat
that keeps a held key alive for games which latch input on `keydown`, and
`deterministic=True` (step mode only) also pauses Chrome's own clock between
released frames.

One `input` action can hold one key, release another, tap two more, turn the wheel, and move the pointer by a delta before releasing exactly one frame. A tapped key is pressed together with the rest of the batch, stays down for the whole released frame, and is lifted afterwards, so an engine that polls key state once per frame — Phaser, Godot, a hand-written canvas loop — actually observes the press. In `step` mode the game never observes a partially applied intermediate input state. Outside step mode the actions are still serialized, but the page continues rendering normally.

The gate is installed into every new document of a session, so it survives a page reload or a game iframe that reloads itself; a `step` that lands on a fresh document re-applies step mode once and reports `gate_reinstalled`. `render` reports `frame_delta_ms`, `time_frozen`, `timers_gated`, `pending_callbacks`, and `input_advances_frame`; `step` reports `frames`, `callbacks`, `pending_timers`, and `virtual_now`.

The render controller gates JavaScript `requestAnimationFrame`, which covers typical canvas/WebGL and Unity WebGL loops. It does not change video decoding, CSS compositor animations, the monitor refresh rate, or guarantee an exact GPU hardware frame rate on every engine.

While a gate is engaged, `game_probe` does not try to sample FPS. Frames are released by
hand, so the measurement could only expire against its own script timeout and then report
a fabricated zero; the probe returns immediately with an `animation` object holding
`fps: null`, `animation_suspended: true`, and a `reason` naming the active render mode and
the gated frame. Every frame-rate field lives in that nested object — `animation.fps`,
`animation.frames`, `animation.elapsed_ms`, `animation.available` — never at the top level
of the result.

`console_messages` holds the warnings and errors that appeared **since the previous
`game_probe` call**, which is what the probe's `console_scope` field says in the result. A
polling loop therefore reports a problem when it happens instead of re-reading everything
the session has ever logged, and its output does not grow with the length of the run. The
flip side is that each entry is delivered exactly once: a probe result that is thrown away
takes its console entries with it. Read `console_messages` on every probe you make, or use
the `console` topic, which keeps its own place in the same buffers — polling the probe never
hides entries from `console`, and reading `console` never hides them from the probe.

The probe reads the in-page hook as well as Chrome's browser log, so `console.warn`,
`console.error`, and uncaught exceptions are covered on both backends. In companion
`current` mode that browser log is not available at all, and earlier builds, which read only
it, reported nothing there.

### Input latency

Game control is only useful if a round trip is cheap, so each action reads the page once
and never sleeps by default. Measured through `web_action` against the bundled platformer
fixture in step mode on a headless Chrome session, 30 iterations each, median and p95:

| Action | Median | p95 | Same call at the former `wait_seconds=0.2` |
| --- | --- | --- | --- |
| `input` with two keys and a pointer entry | 34 ms | 47 ms | 233 ms |
| `press_keys` single key tap | 25 ms | 26 ms | 230 ms |
| `pointer` hover | 27 ms | 27 ms | 220 ms |
| `step` of one frame | 11 ms | 12 ms | — |

The published `wait_seconds` default of every input action dropped from 0.2 to 0.0, which
is the whole of the last column: the action itself was never the cost. `include_summary`
is now part of the MCP contract as well as the Python API, and setting it to `false` skips
the post-action page read: `input` 34 ms → 29 ms, `press_keys` 25 ms → 21 ms, `step`
11 ms → 8 ms. It saves nothing measurable on `pointer`, whose summary is already the
cheapest of the four. Absolute numbers depend on the machine; the ratios do not.

These are **step-mode** numbers: the page does no work between actions. In `normal`
render mode the same call waits on the page's own main thread, so on a heavy page (a
144 FPS canvas, a busy SPA) or a throttled window it takes 0.3-2 s. `game_probe`
reports `frame_health` (measured `raf_fps`, `throttled`, `throttle_reason`) so a slow
round trip can be told apart from a slow page.

## Two-tool MCP contract

| Tool | Responsibility |
| --- | --- |
| `web_info` | Return the whole contract, the built-in automation skill, or one action schema on demand; read search, current Chrome tabs, browser, page outline/text/find, console, network, game, screenshot, or time state. |
| `web_action` | Execute one or up to 32 ordered setup, search, fetch, tab attach/open, form, input, render, audit, and close actions. Supports fail-fast or `continue_on_error=true`, and `summary="min"` (or `"summary": "min"` in one action) for short results that name everything they left out in `summary_omitted`. |

Start with `web_info()`. With no arguments it returns `actions` with each action's summary and its required parameter names, `action_groups`, `info_topics`, `recipes`, `pitfalls`, `limits`, and worked `examples`. Optional names, types, and defaults are deliberately left out of it. Request only the needed, generated JSON Schema with `web_info(topic="action_schema", params={"action": "input"})`, then invoke it through `web_action`. Two narrower entry points exist for a model that does not want the whole contract at once: `web_info(topic="actions")` is the action index alone, with `params={"group": "macro"}` to narrow it, and `web_info(topic="skill")` is the runtime playbook. The same call describes an observation topic — `params={"action": "find"}` returns `find`'s parameters — which matters because a topic refuses any argument it does not list, and that list appears nowhere else. This follows the on-demand Tool Search principle used by [official Unreal MCP](https://dev.epicgames.com/documentation/unreal-engine/unreal-mcp-in-unreal-editor): keep the eager tool list small, disclose schemas only when needed, and dispatch actions through a meta-tool. Web Search Neo combines Unreal's list/describe discovery tools into one `web_info`, so only two tools are advertised.

`web_action` takes a JSON array of objects. Each object requires the canonical `action` key, naming an entry from `web_info(topic="actions")`; its other keys are that action's parameters:

```json
{"actions": [{"action": "fetch_text", "url": "https://example.com"}]}
```

`type`, `name`, `tool`, `command`, `op`, `operation`, and `method` also select an action when used as aliases; prefer `action`. Conflicting action selectors are refused. A selected action's genuine parameters, such as `method` for `http_request` or `op`/`name` for `macro`, remain parameters.

If `Every action object needs an "action" key` appears despite sending that key, a client may have pruned undeclared object keys. Inspect the server's `tools/list`: `web_action` must declare `actions.items.properties.action` and require `action`. Refresh the client's cached tools or reconnect after updating the server. Obtain the action's actual parameters with `web_info(topic="action_schema", params={"action": "fetch_text"})`; that per-action schema and the transport envelope are separate layers.

The compact surface advertises two tools; action parameters are generated from their registered schemas so clients can preserve them during schema pruning. The contract behind `web_info()` is fetched only when requested, and tests enforce its documented character budget. Each action lists its required parameter names; optional names, types, and defaults are available through `action_schema`, which also describes observation topics.

Every action is declared once in a single registry that also generates its published schema, and arguments are validated against that same model before the handler runs. An unknown or malformed field returns the offending names and the list of allowed parameters instead of an internal `TypeError`:

```text
ValueError: action 'input': unknown parameter(s) ['frames']. Allowed: ['key_actions', 'pointer_actions',
'session_id', 'target_selector', 'frame_selector', 'wait_seconds', 'include_summary']. Call
web_info(topic='action_schema', params={'action': '<name>'}) for the full schema.
```

Existing direct Python imports remain available. For temporary MCP-client migration only, set `WEB_SEARCH_NEO_LEGACY_TOOLS=1` before starting the server to advertise the former narrow tool list instead of the compact default.

Browser state is keyed by `session_id`, and that key is also the boundary between agents working at the same time: one `session_id` is one tab, so parallel agents must not share one. The `open_many` action can create as many independent sessions concurrently as the session cap allows (30 by default, `0` for no cap), and the companion popup or `WEB_SEARCH_NEO_MAX_SESSIONS` moves that ceiling. A viewport screenshot with no dimensions preserves the current viewport in every mode. An explicit viewport `width`/`height` pair is exact in isolated Selenium modes and is refused in `current` mode, where the MCP never resizes the user's Chrome; use `mode="region"` there for an exact-size image. Full-page captures above `3840x10000` fail explicitly instead of returning an unlabelled partial image.

Image-guided clicking is available through `pointer` with
`pointer_action="click"` and viewport CSS `x`/`y`. Take a fresh viewport screenshot;
if its PNG dimensions differ from the reported viewport dimensions, scale both
axes proportionally. Full-page and region pixels do not map directly to the
viewport: scroll the target into view and recapture. Any scroll, zoom, resize,
navigation, animation, or rerender invalidates the old image coordinates.

## Optional agent skill

`web_info(topic="skill")` returns a compact built-in playbook intended even for
small local models: inspect → act → verify, schema discovery before guessing
optional parameters, element pagination and lazy-page scrolling, the three
screenshot modes, safe visual-coordinate clicks, current-Chrome CSS-only action
locators, exact href/value matching, and a one-shot final-submit guard. It is
about 6 KB and can be fetched once at the start of an automation task.

It also names its detailed sections, which are the part a small model needs when
a specific operation starts rather than at the beginning of the session. Each is opened
on demand with `web_info(topic="skill", params={"section": "<name>"})` and carries
what a JSON Schema cannot: when the section applies, the calls in order, the rules
that are not guessable, and the mistakes to avoid.

| Section | Covers |
| --- | --- |
| `start` | Choosing the surface, the first three calls, session naming. |
| `loop` | Inspect, act once, verify — and what counts as proof. |
| `locators` | CSS, refs, piercing paths, and which action accepts which. |
| `forms` | Filling, choice widgets, uploads, the one-shot terminal submit. |
| `macros` | Project files, placeholders, validate, preview, replay. |
| `macro_scripts` | Logic in a macro: conditions, loops, waits, background jobs. |
| `guarded` | The two-phase path for an action that cannot be taken twice. |
| `parallel` | Session discipline for subagents sharing one server. |
| `search` | Search in Chrome and fetch pages without a browser. |
| `diagnostics` | Console, network, response bodies, page scripts. |
| `games` | The render gate, per-frame input, probes. |
| `audit` | Checking your own site: security, performance, HAR. |
| `testing` | Step-by-step regression tests with `test_run`. |
| `computers` | Another computer's Chrome: `nodes`, pairing by button, `node=`. |
| `troubleshooting` | Symptom, cause, and the call that fixes it. |

The `troubleshooting` section maps the server's own error text — an unknown
parameter, a stale `ref:`, a macro that "does not exist" because it was saved into
the other store — onto the call that resolves it, which is what turns a repeated
failure into one corrected retry.

`web_info()` called with no arguments still returns the entire agent-facing contract: every action with its summary and required parameter names, the observation topics, ready-made recipes, the common mistakes, the hard limits, and runnable examples. Optional parameters — for an action or for a topic — come from `action_schema`, one at a time. An agent that reads either contract needs no external instructions, so the bundled filesystem skill is a convenience, not a requirement.

The repository still includes a short [Web Search Neo skill](skills/web-search-neo/SKILL.md) for clients that prefer a resident description of when to reach for the server at all.

Install it locally by copying `skills/web-search-neo` into your Codex skills directory, then restart Codex:

```powershell
Copy-Item -Recurse -Force skills\web-search-neo "$env:USERPROFILE\.codex\skills\web-search-neo"
```

Invoke it explicitly as `$web-search-neo`, or let its task description trigger it for web search, visible Chrome automation, authorized attach sessions, form work, and browser-game testing.

## Command-line client

`scripts/mcp_cli.py` drives the server over stdio for scripts and agents without an MCP
connector. `call` and `run` start a server per invocation (a cold start is about 12 s and
sessions end with it). For iterative work keep one server alive:

```
python scripts/mcp_cli.py serve --in-process --port 47811 --idle-timeout 1800
python scripts/mcp_cli.py send web_action '{"actions":[{"action":"open","url":"https://example.com","session_id":"s","profile_mode":"isolated"}]}'
python scripts/mcp_cli.py send web_info '{"topic":"screenshot","params":{"session_id":"s"}}'
python scripts/mcp_cli.py repl                         # one "tool json" per line
python scripts/mcp_cli.py stop
```

Use the WSN virtual environment for `--in-process`. It runs the CLI listener and
tools in one process by default in this checkout's virtual environment. Select
`--no-in-process` for the supervised stdio worker with live updates.
`serve --idle-timeout` uses seconds and defaults to 1800. Use 0 to keep the CLI
daemon running until it is stopped. Active requests and background macro jobs
keep it alive. If `send` finds no daemon, it prints the startup command for
the requested port. Setting `WSN_ATTACH_TIMEOUT` in the shell that runs `send`
applies that value to its attach actions. An explicit `attach_timeout_seconds`
takes precedence.

Macros have their own command, so nobody escapes JSON in a shell: `--var name=value` takes
JSON when it parses (numbers, lists, null) and the text otherwise, `@file` reads a value
from a file (a long description, say), and the answer printed is the macro's own.

```
python scripts/mcp_cli.py macro run youtube-upload --var title="My video" --var description=@desc.txt
python scripts/mcp_cli.py macro run gpt-image --vars image-job.json --background --session gpt
python scripts/mcp_cli.py macro job job-153012-a1b2c3 --wait 600
python scripts/mcp_cli.py macro steps flow.json --var url=https://example.com
python scripts/mcp_cli.py macro validate youtube-upload
```

While a background macro job runs, the daemon does not stop on its idle timeout.

The daemon listens on 127.0.0.1 only (a busy port is an error, and on Windows the port is
bound exclusively) and answers only callers holding the random token it writes to
`~/.web-search-neo/cli-<port>.token`, made readable by your user only (`chmod 600`; on
Windows an `icacls` ACL for the current user alone - the daemon refuses to start if that fails). Images are
written to `--out-dir` (default `downloads/cli`) and named in the answer; JSON text parts are
decoded.

## Optional configuration

```powershell
$env:WEB_SEARCH_NEO_PROXY = "socks5://127.0.0.1:9050"
$env:WEB_SEARCH_NEO_BROWSER_USER_AGENT = "..."
$env:WEB_SEARCH_NEO_PROFILE_ROOT = "D:\BrowserProfiles"
$env:WEB_SEARCH_NEO_DEBUGGER_ADDRESS = "127.0.0.1:9222"
$env:WEB_SEARCH_NEO_ALLOW_PLAIN_HTTP = "1"
$env:WEB_SEARCH_NEO_PROJECT_ROOT = "C:\work\my-project"
python main.py
```

`WEB_SEARCH_NEO_PROJECT_ROOT` names the project whose `.web-search-neo/macros/` set every
macro call uses when it passes no `project_root` of its own. Setting it per project in the
MCP client's configuration is the way to give a model a project's macros without it having
to spell a path on every call. `WEB_SEARCH_NEO_MACRO_ROOT` still points the per-user store
somewhere specific, and a named project wins over it.

The [bridge daemon](#the-bridge-daemon) has six switches of its own. Set them for the MCP
server process: a daemon inherits the environment of whichever server spawns it.

| Variable | Effect |
| --- | --- |
| `WEB_SEARCH_NEO_BRIDGE_PORT` | Loopback port shared by the daemon and the servers, default `8765`. Set the companion to the same number under Settings → Bridge port in its popup; it is stored and survives a browser restart. |
| `WEB_SEARCH_NEO_BRIDGE_IDLE_SECONDS` | How long a daemon with neither a companion nor a client stays up, default `900`. `0` disables the timer and keeps the port held. |
| `WEB_SEARCH_NEO_BRIDGE_AUTOSPAWN` | `0`, `false`, or `no` stops a server from starting a daemon; it then uses one only if something else already runs it. |
| `WEB_SEARCH_NEO_BRIDGE_CONNECT_TIMEOUT` | How long a server keeps trying to reach a daemon, including one it started itself, default `12` seconds. |
| `WEB_SEARCH_NEO_BRIDGE_START_TIMEOUT` | How long server startup waits for that first attempt before continuing in the background, default `2` seconds. |
| `WEB_SEARCH_NEO_LOGON_START` | `0` makes **Start with Windows** off by default; the popup's switch still wins. |

A few more are read by the server itself, not by the daemon:

| Variable | Effect |
| --- | --- |
| `WSN_ATTACH_TIMEOUT` | Fixed debugger attach budget in seconds, clamped to 5–600. An explicit `attach_timeout_seconds` takes precedence. Unset, the default adapts from 60 up to 240 seconds. |
| `WSN_TAB_CREATE_TIMEOUT` | Seconds a `current`-mode session waits for the companion to create its tab, default `60`. |
| `WSN_FORBID_CURRENT_PROFILE` | `1`, `true`, `yes` or `on`: no session may drive the user's own Chrome. `profile_mode="current"` is downgraded to `temporary` (the answer's `profile_mode` says so) and `auto` resolves to `temporary`. For benchmarks and batch jobs. |
| `WEB_SEARCH_NEO_JOBS_DIR` | Where macro jobs write their state, default `~/.web-search-neo/macro-jobs`. Servers that should see and stop each other's jobs need the same folder. |
| `WEB_SEARCH_NEO_SCHEDULES_FILE` | The macro schedules file, default `~/.web-search-neo/macro-schedules.json`. |
| `WEB_SEARCH_NEO_MAX_SESSIONS` | Browser sessions one server holds at once, default `30`; any number is accepted, and `0` (or `unlimited`) removes the cap. Per process, so agents running in parallel share the allowance; the refusal at the cap names this variable. Set here it wins over the companion popup's **Parallel sessions** setting, which is where a user without access to the server's environment changes the same number. |

Only use a proxy you are authorized to use. HTTP sessions use desktop browser headers, connection pooling, bounded response sizes, and conservative retry/backoff. Rendered pages use the installed Chrome's native matching User-Agent unless explicitly overridden.

### Transport policy

Unencrypted `http://` to a public host is refused, for plain fetches and for browser `open` alike, with an error that names the host and the override. Loopback, private, link-local, and unspecified addresses stay reachable over plain HTTP, as do `localhost` and any host ending in `.local`, `.localhost`, `.internal`, `.home.arpa`, `.lan`, `.home`, `.intranet`, `.private`, or `.corp` — a local ComfyUI, Ollama, or dev server keeps working unchanged. So does any single-label host, `http://nas/` or `http://raspberrypi:8080/`: a name with no dot cannot be published on the public DNS, and deciding it by resolution would cost a lookup on every URL and every redirect hop. Set `WEB_SEARCH_NEO_ALLOW_PLAIN_HTTP=1` to accept plain HTTP everywhere.

Redirects are followed one hop at a time, at most five, and every hop is validated again, so a public HTTPS URL cannot quietly land on plain HTTP.

## Tests

[![Tests](https://github.com/NeoXider/web-search-neo/actions/workflows/tests.yml/badge.svg)](https://github.com/NeoXider/web-search-neo/actions/workflows/tests.yml)

```powershell
python -m pip install -r requirements-dev.txt
python -m pytest
python -m pytest --cov=. --cov-report=term-missing
```

The deterministic suite is 2682 tests, grouped by what they protect:

| Area | Covered |
| --- | --- |
| MCP contract | Exactly two advertised tools, on-demand action discovery, ordered multi-action calls. |
| Search | Routing, fallback, cooldown and cache, live status probes that leave the real cooldown untouched, accurate Bing challenge detection, manual challenges. |
| HTTP | Fetches, the plain-HTTP policy, and per-hop redirect checks. |
| Perception | The accessibility outline including open shadow roots and same-origin frames, refs minted in the document that owns them and resolved back into it, selectors verified unique before they are handed over, page text extraction with its non-empty `main` fallback, its link budget and its account of what it left out, and `find` separating how well a query matched from how a result ranks. |
| Locators | The three forms and their escaping, refs that refuse to resolve in another document or after their element was removed, valid CSS that merely contains ` >>> `. |
| Diagnostics | The companion's console and network buffers with their ring-buffer eviction, capture armed at open so the very first navigation is reported, a claimed tab recorded only from the claim, and a subscription that failed at open repaired on the next read. |
| Companion bridge | The handshake — a client without the token, a hello without a nonce, a newer companion evicting an older one, and WebCrypto HMAC agreeing with the Python signature — origin checks, tab grouping, and confirmation-gated Chrome setup that publishes the token before touching Chrome. Under load: commands arriving together sharing one debugger attach, an attach that waits as long as a busy machine needs and closes the tab it was opened for when it never answers, an older companion warmed up with a trivial script instead, built-in timeouts that stretch only while Chrome answers slowly, a built-in limit that goes on waiting while the machine's CPU is busy and names the load when the answer still does not come, a caller's limit kept as given, a readiness poll left unanswered that is not a failed `open`, and a wait for the page that ends when the caller said however slow each poll is. |
| Bridge daemon | Two MCP servers with commands in flight at once, two servers starting together converging on one daemon, a client never mistaken for the browser, an in-flight command failing instead of hanging when the daemon dies, a daemon of the same version left alone while an outdated one is replaced, a *newer* daemon used rather than evicted by the server it outranks, versions ranked component by component so `1.3.10` outranks `1.3.9`, two checkouts on one port settling on the newer daemon, a second outdated replacement reported instead of looped over — with the reported `daemon.version` being the one the error names — a conflict that clears itself once the other side stops, a daemon of another bridge protocol refused by name, the idle exit once neither browser nor client is left, `--bridge --stop` against a running daemon and against none, each client seeing how many agents share the bridge and which tabs they hold, a departure taken off that list, a tab list that marks what another agent is already driving, a handshake that still gets its acknowledgement while the bridge is broadcasting, and a stop request that waits for its own answer rather than the next frame, a client that stopped reading not blocking the sender, frames reaching a client in the order they were queued, and a client too far behind disconnected rather than buffered forever. |
| Forms | Multipart upload, form filling, native validation, values read back off the control so a refused write is not a success, exact PNG viewport size, a guarded terminal click that counts its matches in the page and so works in the user's own Chrome as well as a Selenium one, and guarded refusals that name the ledger they refuse from. |
| Challenges | A captcha that blocks told apart from one merely present on the page, and the providers a top-level query walked past — DataDome, AWS WAF, a challenge one frame down, and one in a shadow root. |
| Games and input | Canvas probing, normal/throttled/step rendering, atomic mixed input, held modifiers across a batch, gate and held-input reset on navigation, coordinates that follow a frame's CSS transforms, key spellings that release each other, and a virtual clock whose intervals keep their period. |
| Site checks | CSP parsing and the browser's nonce/hash/`strict-dynamic` rules, every Observatory v1.7.1 result and modifier (CSP, cookies, COOP, COEP, redirection, HSTS, framing, Referrer-Policy, SRI, CORP) pinned case by case with whole-report scores, the extended score, scope validation, the crawl, `paths`, `hosts` and the development mode (a self-signed localhost certificate included) against local route servers that prove what was and was not requested, and `security_report`, `perf_report`, `har_export` and `test_run` end to end against a local `http.server` serving a weak and a strong configuration - no internet. |
| Backend read by itself | The endpoint map and its path templates, error bodies reported as shapes rather than values, the four meanings a response publishes (billing wall, guarding role, rate window, named parameter) in their precedence, the published specification read as JSON or YAML from the addresses the page declared and that origin's standard document addresses only, its comparison with traffic actually used (undocumented paths in use, published paths never called, query names accepted but not documented), and the audit's request budget accounting for every one of those GETs. |
| Obstacles the page names | The retry rule alone: which steps may be tried again and which never are, what stops a repeat (`server_answered`, `same_failure_without_a_wait`, `action_changes_page_state`, `retry_limit_reached`), the environment ceiling and its clamp, the shared loop owning the rule for `web_action`, macro replay and `test_run` alike; `auto_fix` taking the wait the page asked for and reporting a wait that did not end, applying one consent box and one field format, refusing an ambiguous page with the candidates it saw, and the page scripts that read a blocked state and tick one checkbox by its own label. |
| Sessions | Sessions that close the tabs they own, concurrent sessions, persistent storage, a session dropped when the browser it was opened in is gone, a borrowed tab handed back instead of navigated, a real managed-Chrome attach/detach that leaves Chrome running, a second caller inside one session reported rather than swallowed (and a reentrant one not mistaken for it), and a full session cap that names the setting which lifts it. |

Public search engines may rate-limit an IP or region, so live internet smoke checks are kept separate from deterministic tests. `scripts/live_smoke.py` runs a search, opens two pages concurrently, fills and submits a public Selenium test form, uploads a file, and verifies exact screenshot dimensions; it does not cover games. `scripts/companion_live_smoke.py` reaches the network too, though its subject is the extension: it starts a disposable Chromium with the companion loaded and drives whatever `--url` names, which defaults to `https://example.com`. Public game sites change without notice, so the frame gate, input atomicity, and held-input recovery are verified by the deterministic local suite instead.

### End-to-end check with a local model

`scripts/live_agent_game.py` exercises the whole stack the way a real client does: it starts `main.py` as an MCP stdio subprocess, hands the two advertised tools to a model served by [LM Studio](https://lmstudio.ai/) on `127.0.0.1:1234`, and lets that model play the bundled platformer fixture while every tool call is timed.

```powershell
lms load qwen3.5-4b-mtp --context-length 16384 --parallel 1
python scripts/live_agent_game.py --model qwen3.5-4b-mtp
```

It reports the eager tool-schema size and the median and p95 latency of both MCP tool calls and model turns, so a regression in either is visible immediately. Thinking is disabled through `reasoning_effort: "none"`, because a mechanical control loop pays for it without gaining anything. The script needs Chrome and a running LM Studio server and is not part of `pytest`. Whether the model finishes the level is a property of the model, not of the server: a 4B does it, but not on every attempt.

## Safety notes

- Visible or attached sessions may contain authenticated accounts. The MCP client can act with the permissions of those accounts.
- The companion declares six permissions: `alarms`, `debugger`, `notifications`, `storage`, `tabs`, and `tabGroups`. It ships no content scripts and asks for no `host_permissions`, but `debugger` is the broad one: it lets the extension attach the Chrome DevTools Protocol to a tab and from there read and modify that page, its console, and its network traffic. Chrome shows a "started debugging this browser" banner whenever it is attached. `alarms` is the narrow one — it only wakes a suspended service worker to retry the bridge, and Chrome shows no extra warning for it. `notifications` shows a pairing request from another computer and a background macro job that ended or asks a question. Install the companion only from this repository.
- The loopback bridge is authenticated in both directions with an HMAC challenge-response over fresh nonces: the daemon proves it holds the machine-local token first, and the extension or MCP server answers only after checking that proof, so the token itself never crosses the socket (since 1.15.0). Until 1.3.0 the port accepted any local client that spoke the protocol, and the extension trusted whatever answered on it.
- That secret is a file readable by the user account that owns it, so it does not defend against a malicious process already running as you: such a process can read the token and impersonate either side. It removes the race in which any local program that binds `127.0.0.1:8765` before the server inherits DevTools access to every signed-in tab. Chrome Native Messaging, which needs no listening port at all, is the actual fix and is tracked in [TODO.md](TODO.md).
- The port is now held by a [daemon](#the-bridge-daemon) that outlives each agent call, so it is reachable for as long as Chrome keeps the companion attached rather than only while an agent runs. The authentication is unchanged and same-user processes were never excluded by it, but the window in which one could use the token is wider. Stop the daemon with `python main.py --bridge --stop`, or let its idle exit close the port fifteen minutes after the last companion and client are gone.
- Authentication is not authorization. An authenticated peer may call `cdp.send` on any tab it holds, limited only to the companion's DevTools method allowlist; the daemon refuses commands for a tab another connected client has claimed.
- `setup_current_chrome` publishes the shared secret, checks whether the companion responds, and returns the steps. It opens no page. It can reload an older worker that is already installed. Installing the companion is a deliberate user action in Chrome's own UI.
- Plain `http://` to public hosts is refused unless `WEB_SEARCH_NEO_ALLOW_PLAIN_HTTP=1` is set; loopback and private-network addresses are reachable when addressed directly, but a public host redirecting to one is refused, and link-local/cloud-metadata addresses are always blocked. Cross-origin redirects drop credential headers, and `save_to` writes only under `WEB_SEARCH_NEO_DOWNLOAD_DIR` (default `./downloads`), never over an existing file without `overwrite=true`.
- File upload tools can upload local paths supplied to the tool. Review agent actions and scope filesystem access appropriately.
- Browser automation may be restricted by a site's terms of service. Use it only where you are authorized.
- Manual challenge mode hands control to you. A paid CAPTCHA solving service is contacted only on `captcha` `mode='solve'` (or `mode='auto'` with `WEB_SEARCH_NEO_CAPTCHA_AUTO_SOLVE=1`) and only when `WEB_SEARCH_NEO_CAPTCHA_KEY` is set. A slider captcha (TCaptcha, Geetest) is measured and dragged locally instead: no key, no request leaves the machine, and its picture is never sent anywhere. Where that drag happens unasked - a submit that sent nothing, a wait for a human - it is still only a pointer moving in a tab you already opened, on a page that was already waiting for one; `WEB_SEARCH_NEO_CAPTCHA_AUTO_ON_TAB=0` asks every such captcha of you instead.

## Contributing

Issues and focused pull requests are welcome. A new search engine only needs a `SearchProvider` implementation plus `register_search_provider(provider)`; status, cooldown, cache, and fallback routing update automatically.

See [TODO.md](TODO.md) for the current roadmap.

### Focused interactive controls

On a noisy page, ask for one deduplicated list of controls instead of all categories:

```json
{"topic":"page_elements","params":{"session_id":"my-task","category":"interactive","visible_only":true,"enabled_only":true,"limit":30,"max_chars":8000}}
```

Narrow further with `role: "button"`, `text_pattern: "Save"` (case-insensitive
accessible name, rendered text, label or placeholder), or `href_pattern`. Other
categories are `links`, `buttons`, `fields`, `forms`, `iframes`; `all` preserves
the legacy default output. Interactive includes native controls, editable areas,
ARIA widgets and focusable elements, without duplicate rows for the same element.
Filters run before pagination and the response budget. Continue with
`range.interactive.next_offset`; `found.interactive` counts matching controls
within the collector limit. Visible means rendered, not necessarily in the viewport;
scroll and verify before acting on a control outside the viewport.
