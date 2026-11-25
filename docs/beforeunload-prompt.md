# The "Close site?" prompt on agent tabs

Chrome's native dialog "Close site? Changes you made may not be saved" (Russian UI:
"Закрыть сайт? Изменения могут не сохраниться") is the browser's confirmation for a page whose
`beforeunload` handler asked to stay open. It used to appear on tabs that Web Search Neo drives
in the user's own Chrome, and it blocks the agent: the tab stops answering until a human presses
Leave or Cancel.

## Root cause

Two facts combine.

1. A page can ask for the prompt (`preventDefault()` or a non-empty `returnValue` in a
   `beforeunload` listener, or a value returned from `window.onbeforeunload`). Gmail with a
   message open, editors and form builders do. Chrome ignores the request until the page has had
   *sticky user activation*.
2. Every click, key and text insertion the tool sends goes through the DevTools `Input.*` domain,
   which Chrome counts as trusted user input. After the first `click` or `type_text`, the tab is a
   page that may prompt.

After that, any unload of the document asks the page first. Measured on Chrome 158 with
`fixtures/beforeunload` (`scripts/prove_beforeunload.py cdp`): after a trusted click and some typed text,
`Page.navigate` away never completes and `Page.javascriptDialogOpening` (type `beforeunload`) fires, for a
listener registered while loading, through `window.onbeforeunload`, through `<body onbeforeunload>`, from a
timer 400 ms after load, on the first keystroke, in the capture phase and inside a same-origin iframe.
A page without a handler is unaffected (the control).

### Every path that unloads a page in an agent tab

| Mode | Path | Where |
| --- | --- | --- |
| current Chrome (companion) | `open` / `navigate` | `ChromeBridgeDriver.get` -> `tabs.navigate` -> `chrome.tabs.update({url})` (`service-worker.js`) |
| current Chrome | `reload` | `Page.reload` through `cdp.send` (`browser_tools.reload_page`) |
| current Chrome | history back/forward, a click or script that sets `location` | the page itself, observed through the same debugger |
| current Chrome | `close`, `close_all`, `close_tabs`, the idle sweep, an abandoned open | `tabs.remove` -> `chrome.tabs.remove` (`ChromeBridgeDriver.close_tab`, `bridge_attach`, `tab_close`) |
| current Chrome | `open` on a claimed tab (takes a new tab, releases the old one) | `_leave_claimed_tab` |
| Selenium (temporary, isolated, persistent, attach) | `driver.get`, `driver.refresh`, `driver.back`, `driver.close`, `driver.quit`, windows a page opens | `browser_tools.open_page`, `reload_page`, `sessions/windows.py`, `close_session` |

In the companion path the debugger is attached (`Page.enable`), the dialog is delivered as
`Page.javascriptDialogOpening` and nobody answers it. `tabs.navigate` then waits for the tab to become
`complete` (20 s) and returns with the tab still on the old page, and the session reports timeouts for a page that is
merely waiting for a click. `tabs.remove` was measured not to hang: the companion detaches the debugger first and
Chrome then closes the tab without waiting for the dialog; it is still covered by the guard, and a tab that a
session hands back (debugger detached) asks the page again, as it should.

chromedriver is different: on 158 it already accepts a `beforeunload` prompt for `get`, `refresh`, `close`,
`quit` and for a click that navigates (measured with the same fixture), so no hang was found in the Selenium
modes. The fix there is explicit rather than curative.

## What was chosen and why

The page is the one place every path above passes through, so the guard lives in the page
(`web_search_neo/quiet_unload.py`, `QUIET_SCRIPT`), registered with `Page.addScriptToEvaluateOnNewDocument`
(an allowed method already) and evaluated in the loaded document:

* a capture-phase `beforeunload` listener on the window that calls `stopImmediatePropagation()`. Listeners run
  in registration order on a window (measured: a capture listener does **not** run first at the window), so this
  wins in every document that loads after the registration, and the page's own handlers never run;
* for handlers that were registered *before* the script (the Gmail tab that was already open when it was
  attached), the means a handler has to ask for the prompt are neutralised: `Event.prototype.preventDefault` for
  `beforeunload` events, the `BeforeUnloadEvent.returnValue` setter and the `onbeforeunload` slot (cleared; the
  page's own handler is kept so it can be put back). A later `window.onbeforeunload = ...` or
  `body.onbeforeunload = ...` is held, never installed;
* same-origin frames are reached through `window.frames`; later frames get the registered copy.

`alert`, `confirm` and `prompt` are not touched. `RESTORE_SCRIPT` undoes every patch and puts the page's handler
back; it runs when a borrowed tab is handed back, so the user's tab gets its own behaviour again.

In current Chrome the companion adds two things (`chrome-extension/quiet-unload.js`, command `tabs.quietUnload`).
The new-document registration belongs to the debugger session and dies with it (a tab crash, Cancel on the
"is debugging this browser" banner), so the mark is kept and the guard is armed again after every fresh attach.
And a `beforeunload` dialog that still appears (a handler that beat the script, a frame it cannot reach) is
answered with "leave" by `Page.handleJavaScriptDialog`. That method is used only inside the extension, so the
set `cdp.send` forwards does not grow. Only tabs the server marked are touched. Selenium browsers get
`unhandledPromptBehavior = {default: "dismiss and notify", beforeUnload: "accept"}` and the same page script.

Alternatives considered: answering the dialog from the server (needs `Page.handleJavaScriptDialog` and the
dialog events in the forwarded set, and the dialog is only seen after the call that caused it timed out), and
skipping beforeunload on close (`Target.closeTarget` with `fastClose`; not reachable through
`chrome.tabs.remove`, and it would not help navigation).

## Option and defaults

`keep_beforeunload` on `open` and `attach_tab` (default: not set, which means quiet). `true` installs nothing and
leaves the prompt to the page; a session keeps its choice across later `open` calls and parked sessions carry it.
The answer of `open` and `attach_tab` reports it.

## Reloading the extension

The companion is an unpacked extension: Chrome keeps running the worker it loaded. 1.31.1 adds a command and two
modules, so Chrome must reload the extension (`chrome://extensions` -> Reload on its card, or restart Chrome, or
`python main.py --update` when no agent holds a tab). Until then `browser_status` reports `stale_code` and the
server falls back to the page script over `cdp.send`, which already removes the prompt for tabs opened or
attached afterwards; what is missing is the dialog fallback and the re-arm after a debugger detach.

## Proving it

* `python scripts/prove_beforeunload.py cdp` - plain DevTools against a throwaway Chrome on port 9477.
* `python scripts/prove_beforeunload.py companion` - the real extension in a separate Chrome with a throwaway
  profile, driven through `open`, `click`, `type_text`, `navigate`, `reload` and `close`; it works on a sandbox
  copy so the secret and the bridge port of a real installation are never touched.
* Unit tests: `tests/test_quiet_unload.py`.

Measured on Chrome 158 / Windows (2026-11-25, throwaway profile, separate Chrome instance):

| Path | Old behaviour (no guard) | With the guard |
| --- | --- | --- |
| plain DevTools, 7 fixture pages x navigate away | 7 of 7 `Page.javascriptDialogOpening`, page never arrives | 0 of 7 dialogs, arrives, both for the guard registered up front and for the guard injected into the already loaded page (the script waits 3 s for an event) |
| companion, `navigate` | eager / timeout / lazy-input pages: `beforeunload` dialog, `TimeoutException` after 32 s, tab still on the old page | 8 of 8 pages (incl. `property`, `attribute`, `capture`, iframe) navigate in 0.1-0.2 s, no dialog |
| companion, `reload` | blocks | 0.5 s |
| companion, dialog answer alone (inert guard) | - | dialog opens, the companion answers it, navigation completes in 0.1 s |
| attach a loaded tab, then hand it back | - | guard present while attached, gone after; closing the handed-back tab asks again |
| Selenium (chromedriver 158) | `get`, `refresh`, `close`, `quit` and a navigating click already complete (chromedriver accepts the prompt itself) | unchanged, with the capability and guard in place |

`tabs.remove` did not hang in the old behaviour: the companion detaches the debugger before closing the tab and Chrome
then closes it without waiting. What hung was the navigation, which is what stalled every following command.
