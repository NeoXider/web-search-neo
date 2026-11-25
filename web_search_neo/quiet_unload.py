"""Keep Chrome's "Close site? Changes you made may not be saved" prompt off agent tabs.

The prompt is the browser's confirmation for a page whose ``beforeunload``
handler asked to stay open (Gmail, editors, form builders). Chrome honours the
request only after the page has had trusted input - and every click or key an
agent sends through CDP is trusted - so the next navigation, reload, tab close
or browser quit raises a modal that nothing but a human can answer. The tab
stops responding (``Page.navigate`` never returns, ``Page.javascriptDialogOpening``
fires) and the session waits for a click that is not coming.

Every path that unloads a page in an agent tab goes through the same browser
step, so the fix sits in the page rather than at each caller:

* current Chrome (companion): ``tabs.update(url)`` behind ``get``/``goto``,
  ``Page.reload`` behind ``reload``, history back/forward, ``tabs.remove`` behind
  ``close``/``close_tabs``, and a page's own ``location`` change after a click;
* owned Selenium browsers (temporary, isolated, persistent, attach):
  ``driver.get``, ``driver.close`` and ``driver.quit``, plus the same
  in-page navigations.

Mechanism. A small main-world script puts a capture-phase ``beforeunload``
listener on the window that calls ``stopImmediatePropagation``, so none of the
page's own ``beforeunload`` handlers run - not the ones added by ``onbeforeunload``,
``addEventListener``, ``<body onbeforeunload>`` or inside same-origin frames - and
Chrome sees no request to stay. It is registered with
``Page.addScriptToEvaluateOnNewDocument`` (ahead of every later document's own
scripts, so a handler added lazily by a timer or on the first keystroke is covered
too) and evaluated in the document that is already loaded. In current Chrome the
companion also answers a ``beforeunload`` dialog that still appears (a handler that
beat the script, a frame it could not reach) with "leave" and re-arms the script on
every fresh debugger attach; for Selenium the ``beforeUnload`` unhandled-prompt
behaviour does the same. Only ``beforeunload`` is ever touched: ``alert``,
``confirm`` and ``prompt`` stay with the page and with the dialog handling in
``page_guards``.

Scope. Only tabs a session opened or attached to. A tab the user opened and never
handed over is never marked. ``keep_beforeunload=true`` on ``open``/``attach_tab``
keeps the page's prompts for a task that wants them; a borrowed tab handed back
gets its own ``beforeunload`` behaviour restored (:func:`restore`).
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)

# The unhandled-prompt behaviour for owned Selenium browsers: accept a
# beforeunload confirmation (leave the page) and keep the W3C default for the
# rest, which the dialog answerer in page_guards already replaces in-page.
UNHANDLED_PROMPT_BEHAVIOR = {"default": "dismiss and notify", "beforeUnload": "accept"}

# Registered for every later document and evaluated in the loaded one. Idempotent:
# a window that already carries the marker is left alone. Same-origin frames are
# reached through ``win.frames``; a cross-origin frame throws and is skipped (its
# own document gets the registered copy instead).
#
# Two layers, because the order handlers run in decides what works:
#   * a capture-phase listener that calls stopImmediatePropagation. Listeners run in
#     registration order on a window, so this wins in every document that loads after
#     the script (the registered copy runs before the page's own scripts) and stops the
#     page's handlers from running at all;
#   * for handlers that were registered BEFORE the script ran (the tab was already open
#     when it was attached: a Gmail tab), the things a handler uses to ask for the
#     prompt are neutralised: Event.preventDefault on a beforeunload event, the
#     BeforeUnloadEvent.returnValue setter, and the onbeforeunload slot (cleared, with
#     the page's own handler kept so restore() can put it back).
QUIET_SCRIPT = r"""
(() => {
  const KEY = '__wsnQuietUnload';
  const install = win => {
    try {
      if (!win || win[KEY]) return;
      const state = {suppressed: 0, undo: []};
      const guard = step => { try { step(); } catch (error) { /* this layer is optional */ } };
      Object.defineProperty(win, KEY, {value: state, enumerable: false, configurable: true});
      const targetProto = win.EventTarget.prototype;
      const addListener = targetProto.addEventListener;
      const removeListener = targetProto.removeEventListener;
      state.swallow = event => { state.suppressed += 1; event.stopImmediatePropagation(); };
      addListener.call(win, 'beforeunload', state.swallow, true);
      state.undo.push(() => removeListener.call(win, 'beforeunload', state.swallow, true));
      guard(() => {
        const eventProto = win.Event.prototype;
        const original = eventProto.preventDefault;
        eventProto.preventDefault = new win.Proxy(original, {
          apply(target, self, args) {
            try {
              if (self && self.type === 'beforeunload') { state.suppressed += 1; return undefined; }
            } catch (error) { /* not an event: fall through */ }
            return win.Reflect.apply(target, self, args);
          },
        });
        state.undo.push(() => { eventProto.preventDefault = original; });
      });
      guard(() => {
        const proto = win.BeforeUnloadEvent.prototype;
        const original = Object.getOwnPropertyDescriptor(proto, 'returnValue');
        if (!original || !original.set) return;
        Object.defineProperty(proto, 'returnValue', {
          configurable: true, enumerable: original.enumerable, get: original.get,
          set(value) { state.suppressed += 1; },
        });
        state.undo.push(() => Object.defineProperty(proto, 'returnValue', original));
      });
      guard(() => {
        const original = Object.getOwnPropertyDescriptor(win, 'onbeforeunload');
        if (!original || !original.set || !original.get) return;
        let held = original.get.call(win);
        original.set.call(win, null);
        Object.defineProperty(win, 'onbeforeunload', {
          configurable: true, enumerable: original.enumerable,
          get() { return held; }, set(value) { held = value; },
        });
        state.undo.push(() => {
          Object.defineProperty(win, 'onbeforeunload', original);
          original.set.call(win, held);
        });
      });
      for (const name of ['HTMLBodyElement', 'HTMLFrameSetElement']) {
        guard(() => {
          const proto = win[name].prototype;
          const original = Object.getOwnPropertyDescriptor(proto, 'onbeforeunload');
          if (!original || !original.set) return;
          Object.defineProperty(proto, 'onbeforeunload', {
            configurable: true, enumerable: original.enumerable,
            get() { return win.onbeforeunload; }, set(value) { win.onbeforeunload = value; },
          });
          state.undo.push(() => Object.defineProperty(proto, 'onbeforeunload', original));
        });
      }
    } catch (error) { /* a window this script may not touch */ }
    try {
      for (let index = 0; index < win.frames.length; index += 1) install(win.frames[index]);
    } catch (error) { /* cross-origin frames */ }
  };
  install(window);
  return true;
})();
"""

# Hands the page its own beforeunload behaviour back: every patch is undone and the
# page's own onbeforeunload handler goes back into its slot. Listeners the page
# registered with addEventListener were never removed, so they are live again as soon
# as the patches are.
RESTORE_SCRIPT = r"""
(() => {
  const KEY = '__wsnQuietUnload';
  let restored = 0;
  const undo = win => {
    try {
      const state = win[KEY];
      if (state) {
        for (const step of state.undo.reverse()) {
          try { step(); } catch (error) { /* keep undoing the rest */ }
        }
        delete win[KEY];
        restored += 1;
      }
    } catch (error) { /* a window this script may not touch */ }
    try {
      for (let index = 0; index < win.frames.length; index += 1) undo(win.frames[index]);
    } catch (error) { /* cross-origin frames */ }
  };
  undo(window);
  return restored;
})();
"""

_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}
_UNKNOWN_METHOD = "Unknown bridge method"
_COMPANION_TIMEOUT = 20.0


def parse_keep_beforeunload(value: Any) -> bool | None:
    """Read the ``keep_beforeunload`` option: ``None`` means "not given".

    A bool or the usual spellings of one (``"true"``, ``"0"``, ``"off"``); anything
    else is refused rather than guessed, because the wrong guess either leaves the
    prompt hanging the tab or silently drops a protection the caller asked for.
    """
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    text = str(value).strip().lower()
    if text in _TRUE:
        return True
    if text in _FALSE:
        return False
    raise ValueError("keep_beforeunload must be true or false")


def _is_companion(driver: Any) -> bool:
    return bool(getattr(driver, "is_extension_bridge", False))


def _mark_companion(session: Any, *, enabled: bool) -> bool:
    """Ask the companion to (un)mark the tab; false when it cannot (older build, no answer)."""
    driver = session.driver
    params: dict[str, Any] = {"tabId": int(driver.tab_id), "enabled": enabled}
    params.update({"source": QUIET_SCRIPT} if enabled else {"restore_source": RESTORE_SCRIPT})
    try:
        driver.bridge.request("tabs.quietUnload", params, timeout=_COMPANION_TIMEOUT)
        return True
    except Exception as exc:
        if _UNKNOWN_METHOD not in str(exc):
            logger.warning("tabs.quietUnload failed on tab %s: %s: %s",
                           getattr(driver, "tab_id", None), type(exc).__name__, exc)
        return False


def _install_cdp(session: Any) -> None:
    """Registration plus the live document, through the driver's own CDP channel."""
    driver = session.driver
    if session.quiet_unload_script_id is None:
        try:
            answer = driver.execute_cdp_cmd("Page.addScriptToEvaluateOnNewDocument",
                                            {"source": QUIET_SCRIPT})
            session.quiet_unload_script_id = str((answer or {}).get("identifier") or "") or None
        except Exception as exc:
            logger.warning("The beforeunload guard could not be registered: %s: %s",
                           type(exc).__name__, exc)
    try:
        driver.execute_script(QUIET_SCRIPT)
    except Exception as exc:
        logger.debug("The beforeunload guard could not run in the live document: %s", exc)


def setup(session: Any, *, fresh_tab: bool = False) -> None:
    """Make this session's tab quiet unless the session asked to keep its prompts.

    Best effort and never raises: a tab without the guard is still usable, it just
    keeps the old risk. ``fresh_tab`` says the driver now points at a tab that has
    none of the registrations the session remembers (a followed or re-adopted tab).
    """
    try:
        if fresh_tab:
            session.quiet_unload_script_id = None
            session.quiet_unload_via = None
        if session.keep_beforeunload:
            restore(session)
            return
        driver = session.driver
        if _is_companion(driver) and _mark_companion(session, enabled=True):
            session.quiet_unload_via = "companion"
            return
        session.quiet_unload_via = "cdp"
        _install_cdp(session)
    except Exception as exc:  # pragma: no cover - the guard must never fail a session
        logger.warning("The beforeunload guard was skipped: %s: %s", type(exc).__name__, exc)


def restore(session: Any) -> None:
    """Give the tab its own ``beforeunload`` behaviour back; never raises."""
    try:
        driver = session.driver
        via = session.quiet_unload_via
        identifier = session.quiet_unload_script_id
        if via == "companion" and _is_companion(driver):
            _mark_companion(session, enabled=False)
        elif identifier or via == "cdp":
            if identifier:
                try:
                    driver.execute_cdp_cmd("Page.removeScriptToEvaluateOnNewDocument",
                                           {"identifier": identifier})
                except Exception:
                    pass
            try:
                driver.execute_script(RESTORE_SCRIPT)
            except Exception:
                pass
        session.quiet_unload_script_id = None
        session.quiet_unload_via = None
    except Exception as exc:  # pragma: no cover
        logger.debug("Restoring the page's beforeunload behaviour failed: %s", exc)
