# Architecture invariants

## Browser focus and tab ownership

The companion creates inactive tabs in existing normal windows. Its navigation
and attach paths leave tab selection alone. Renderer focus emulation supports
CDP input and scripts on the claimed tab. The daemon and worker require
`foreground: true` for `Page.bringToFront`. The user can also select a tab from
the companion popup.

The daemon registers a newly created tab before returning its ID, confirms a
claim before a debugger attaches to an existing tab, and checks each tab command
against the claim register. A replacement reported by Chrome needs its own claim
before it can receive commands. Out-of-process iframes use the frame ID read
from the owning tab's DOM, with the debugger session bound to that tab. Owned
Selenium browsers use private DevTools pipes. Direct attach leases a dedicated
headless DevTools endpoint for the lifetime of the ChromeDriver service.

## Module boundaries and size gates

The first extraction stage keeps `browser_tools.py` and `main.py` as compatibility
facades. Existing callers and session locks remain there; leaf modules accept a driver
and explicit callbacks instead of importing either facade or accessing its globals.

- `sessions/`: session models, activity badge lifecycle, owned-profile context overrides, the tab-label page source, and the parked (`persist=true`) session registry.

Named owned isolated/temporary sessions opt into the existing durable parking registry by
default; `persist:false` is the explicit disposable choice. Current/borrowed tabs retain
their ownership rules and are never implicitly adopted. `persist_actions` combines the
in-memory roster and durable parked rows for driverless discovery, with the actual profile,
visibility, last title/redacted URL and a safe explicit resume action. Discovery never
claims another session or acquires a busy session's driver lock. The headless default is
unchanged; callers must honor a user's requested visible/current browser surface.
Owned storage uses a deterministic hash directory and bounded regular marker, checked against
the current registry token under the cross-process lock. A launching reservation precedes
filesystem creation; descriptor publication precedes page-side setup. Recovery claims the
token before attaching/relaunching, and failed launches retain parked storage. Fresh dead
processes do not imply expiry. Cleanup requires the matching retiring token, contained marker
and verified dead processes; unknown interrupted constructors are retained for inspection.
- `actions/`: script execution, condition polling, render bootstrap source, click/typing verification and text-as-keys input.
- `perception/`: element collection, the challenge probe and action page-script sources, and response budgets.
- `cdp/`: request mock installation, navigation persistence, teardown, and reading the replacement Chrome recorded for a session's lost tab.
- `contract/`: domain-neutral action notes, examples, and built-in playbook.
- `fetch/`: bounded HTTP source/text/link extraction.
- `audit/`: passive site checks - CSP/header/cookie/transport/page analysis, Mozilla HTTP
  Observatory's grade plus the extended score, the scope (`scope.py`: validated hosts, the
  request budget) and the page/site/hosts runner (`site.py`), HAR building, Performance API
  shaping and the test_run plan. Pure analysis over dicts plus plain GETs through `web_client`; the
  session-handling MCP wrappers live in the top-level `audit_actions.py`, which main hands its
  own module to (`extra_actions.register`).

- `nodes/`: other computers on the LAN - the node list and pairing key files, the signed
  HTTP transport and its UDP discovery answer, this machine's LAN/public IP and location,
  and the combined overview. It touches no browser; `node_actions.py` connects it to the
  facade (`node=` forwarding, the `nodes` topic and action, `wsn --node`) and
  `node_link.py` answers the companion popup inside the bridge daemon. Pairing by button
  (`nodes/pairing.py`) and the Windows Firewall verdict (`nodes/firewall.py`) live in the
  package; `logon_start.py` is the "Start with Windows" entry and `run_modes.py` the
  `--bridge`, `--node` and `--update` command lines.

Top-level helpers extracted from the facades: `dispatch.py` is the ordered-action loop behind
`web_action`, macro replays and test_run (main keeps a thin `_execute_actions` that passes
itself as the facade, so the loop reads main's registry and validator at call time), and
`actions/injected_scripts.py` holds the `inject_script` operations.

The companion bridge is a set of top-level modules on two sides of one loopback port.
`bridge_daemon.py` is the standalone process that owns the port, holds the single
connection to the Chrome companion, relays commands for any number of MCP servers and
keeps the tab-claim register (`bridge_claims.py` holds its pure rules);
`bridge_handshake.py` and `bridge_auth.py` are the challenge-response both roles speak.
`bridge_outbox.py` is how the daemon writes to a client: one ordered outbox per client,
sent by a thread of its own, so a client that stopped reading stalls nobody but itself and
one that falls 256 MB behind is disconnected. `chrome_bridge.py` is the client of that
daemon and the WebDriver-shaped driver above it. `bridge_attach.py` is the explicit
debugger attach a session makes as soon as its tab exists. Its default budget extends
from 60 to 240 seconds while a read-only probe answers. `attach_timeout_seconds`
or `WSN_ATTACH_TIMEOUT` sets a fixed budget. `chrome_availability.py` handles local
process detection, the companion health probe, and explicit default-profile startup.
`bridge_patience.py` decides how long other built-in limits wait for a busy machine: it times
the cheapest commands, reads the machine's CPU load when a limit runs out, and never
extends a limit the caller chose. `page_ready.py` is the wait `open` makes for
`document.readyState`: short polls inside the caller's `timeout_seconds`, an unanswered
poll read as "not ready yet". In the extension, `chrome-extension/debugger-attach.js`
attaches once per tab however many commands ask at the same moment and reports the
timing through the `debugger.attach` command. `scripts/bridge_probe.py` times each bridge
step on one blank background tab, which tells a broken bridge from a slow Chrome.

`quiet_unload.py` keeps Chrome's "Close site?" (`beforeunload`) confirmation off the tabs a session
drives: a page guard registered for every new document and run in the loaded one, plus - in
current Chrome - the companion's `tabs.quietUnload` command (`chrome-extension/quiet-unload.js`),
which marks the tab, re-arms the guard after every fresh debugger attach and answers a
`beforeunload` dialog that still appears. The default is quiet; `keep_beforeunload=true` on `open`
and `attach_tab` keeps the page's prompts. `Page.handleJavaScriptDialog` is used only inside the
extension and is deliberately not in `ALLOWED_CDP_METHODS`. `chromedriver_cache.py` and
`chrome-extension/tab-groups.js` were split out of `browser_tools.py` and `service-worker.js` to pay
for it; both extension files are part of the code hash (`code-hash.js`, `chrome_bootstrap.CODE_FILES`).
See `docs/beforeunload-prompt.md`.

`scripts/architecture_policy.py` is the executable dependency allowlist. The AST checker
resolves absolute and relative imports; a leaf may not import `main` or `browser_tools`.
Third-party dependencies are named explicitly. Do not bypass boundaries with dynamic
imports, injected module globals, or wildcard re-exports.

Production Python and JavaScript files have a 600-line soft limit and 800-line hard limit,
counting physical lines including comments. Existing oversized files have exact, reviewed
maxima in the same policy. Those are ratchets: lower them after extraction; do not raise
them to accommodate unrelated features. New modules never inherit legacy exemptions.

CI runs `python scripts/check_module_size.py` before tests; `tests/test_architecture.py`
also exercises prohibited imports, new oversized files, and legacy growth. The remaining
legacy files are deliberately not claimed to be fully decomposed. Continue extracting
coherent implementations while preserving the public contract and regression coverage.

Web Search Neo is a universal browser/search MCP. Its core stays domain-neutral: public APIs,
storage, validation, guards, and documentation primitives must not encode any business-domain
workflow, vocabulary, or host policy.

Domain behavior belongs in saved macros, templates, and configuration owned by the calling
project. Only neutral, broadly useful examples may be bundled in this repository. Concrete
project macros belong under that project's `.web-search-neo/macros/` directory and must not
be copied into the MCP repository.

## Macro storage

- With no `project_root`, macro operations use the backward-compatible per-user store,
  unless `WEB_SEARCH_NEO_PROJECT_ROOT` names a project for the whole server process.
- With an explicit existing absolute `project_root`, every operation uses
  `<project_root>/.web-search-neo/macros/`.
- `project_root: "auto"` resolves `WEB_SEARCH_NEO_PROJECT_ROOT`, then the nearest ancestor of
  the working directory holding `.web-search-neo`, then the nearest holding `.git`. Nearest
  wins, so a package with its own store inside a repository is its own project. Discovery that
  finds nothing falls back to the per-user store rather than inventing a location.
- Macro names cannot contain path separators or traversal tokens.
- The resolved storage directory must remain beneath the resolved project root; symlink or
  junction escape is refused.
- Each project has an independent macro set and guarded-operation ledger.
- Every macro operation reports the store it used as `scope`, `project_root`, and `storage`,
  because the failure mode of two stores is a macro saved into one and read from the other.
- A macro file is either a full record or the bare step list; the file name is the macro's
  identity, and a file that does not parse as a macro is reported as broken rather than hidden.
- Packs are transport, not storage: `export` serialises the active store into one file and
  `import` validates every entry before writing any of it.

## Session ownership and answer size

- One `session_id` is one tab and the only boundary between agents sharing a server process.
  An MCP call carries no caller identity, so an optional `agent_label` on `open` and
  `attach_tab` is how a session records who opened it. A missing label is never an error.
- Destructive session operations are owner-scoped by default. `close_all` closes the sessions
  matching the caller's `agent_label` (with no label, the unlabelled ones) and reports what it
  left standing; ending every agent's work requires the explicit `scope="all"`. Process exit
  is the one place that closes everything unasked, because no owner outlives it. The one
  exception is a session opened with `persist=true`: its tab is detached and parked, and
  only an explicit `reattach` that re-proves the tab's identity continues it.
- Several MCP servers share one Chrome through one bridge daemon, and tab ownership lives
  there: every tab a server opens or claims is registered with the daemon, a command for a
  tab another connected client holds is refused, and a claim ends with its client's
  connection. No client may make another wait: the daemon queues each client's frames in
  that client's own outbox instead of writing them from the thread that reads the
  companion, and a slow Chrome is waited for rather than reported as a broken bridge.
- The session cap is per process and shared by every agent in it. It is a setting in three
  places, in this order: the server's own environment, then the companion popup's value
  relayed through the bridge hello, then the built-in default. The refusal at the cap names
  the setting and the labels holding the slots.
- Perception answers are bounded by size as well as by count. A `limit` counts things and
  cannot bound an answer, so every perception topic also takes `max_chars`, reports
  `budget_truncated`, and restates its own paging so the continuation offset points at the
  first entry that was not sent.

## Guarded consequential actions

The generic `guarded_stage` / `guarded_commit` protocol provides canonical target identity,
optional domain identity, caller-supplied host allow/deny policy, exact uploaded-resource
binding by absolute path and required SHA-256, assertions against live staged results, and a
persistent one-time token. The guard computes the current file hash during staging, refuses a
missing, malformed, or mismatched digest, normalizes it to lowercase, and records it in the
one-time checkpoint ledger. Exactly one
terminal consequential action is held back during staging: either an explicit Submit or a safe
Click. Guarded Click accepts only a plain CSS selector with a live unique-match check at
dispatch, or exact rendered text plus an explicit role through the ambiguity-refusing semantic
dispatcher. Coordinates, trusted centre clicks, substring text, ref handles, piercing paths,
and embedded Submit steps are refused. The checkpoint is consumed before dispatch, so retry
after an ambiguous result fails closed.

Canonical target identity preserves the complete query string because a query parameter can
be the only distinction between two records on one shared path. URL
fragments are excluded because they are client-side navigation state. Core never guesses
which query parameters are tracking noise; the calling project supplies an already-canonical URL.

These are mechanisms, not policies. A concrete project decides which hosts, identities,
resources, assertions, and tokens are appropriate and stores those decisions with the project.
