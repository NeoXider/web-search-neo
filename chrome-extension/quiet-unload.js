// Keeps Chrome's "Close site? Changes you made may not be saved" prompt off the
// tabs an agent drives.
//
// That prompt is the browser's confirmation for a page whose beforeunload
// handler asked to stay open. Chrome only honours the request once the page
// has had trusted input, and an agent's clicks and keystrokes are trusted, so
// the first navigation, reload or tab close after the agent typed into Gmail
// (or any editor) raises a modal that nothing can answer but a human: the tab
// stops responding and the agent waits for a click that is not coming.
//
// Two layers, both applied only to a tab the server explicitly marked through
// tabs.quietUnload - a tab the user opened and never handed to an agent is
// never touched:
//
//   1. The server's page script (web_search_neo/quiet_unload.py) stops the
//      page's own beforeunload listeners from running. It is registered for
//      every later document and evaluated in the live one, so a handler added
//      lazily (a timer, the first keystroke) is covered too. The script text
//      comes from the server so there is exactly one copy of it.
//   2. If a prompt appears anyway (a handler that was registered ahead of the
//      script, a frame the script could not reach), the Page.javascriptDialog
//      event is answered with "leave". Only the beforeunload type is answered;
//      alert, confirm and prompt belong to the page and to the tool's own
//      dialog handling.
//
// Registrations belong to a debugger session, so a re-attach (a tab crash, the
// user pressing Cancel on the debugging banner) starts without them. `armed`
// is therefore called after every fresh attach, and the marks outlive a
// detach: only closing the tab or an explicit disable forgets them.

export function createQuietUnload({send, ensure, persist = () => {}}) {
  const marks = new Map(); // tabId -> {source, scriptId}

  async function arm(tabId) {
    const mark = marks.get(tabId);
    if (!mark) return null;
    const added = await send(tabId, "Page.addScriptToEvaluateOnNewDocument", {source: mark.source});
    mark.scriptId = added?.identifier ? String(added.identifier) : null;
    await send(tabId, "Runtime.evaluate", {expression: mark.source, returnByValue: true});
    persist();
    return mark.scriptId;
  }

  return {
    has: tabId => marks.has(Number(tabId)),

    // Mark a tab, make sure a debugger is on it, and arm it unless the fresh
    // attach already did (afterAttach below).
    async enable(rawTabId, source) {
      const tabId = Number(rawTabId);
      if (!Number.isInteger(tabId) || tabId < 0) throw new Error("tabs.quietUnload needs a tabId");
      const text = String(source || "");
      if (!text) throw new Error("tabs.quietUnload needs the page script as `source`");
      const previous = marks.get(tabId);
      if (previous?.scriptId) {
        await send(tabId, "Page.removeScriptToEvaluateOnNewDocument", {identifier: previous.scriptId});
      }
      marks.set(tabId, {source: text, scriptId: null});
      await ensure(tabId);
      const mark = marks.get(tabId);
      if (mark && !mark.scriptId) await arm(tabId);
      persist();
      return {enabled: true, id: tabId, script_id: marks.get(tabId)?.scriptId ?? null};
    },

    // Take the mark off. `restoreSource` is run in the live document so the
    // page gets its own beforeunload behaviour back.
    async disable(rawTabId, restoreSource) {
      const tabId = Number(rawTabId);
      const mark = marks.get(tabId);
      marks.delete(tabId);
      if (mark?.scriptId) {
        await send(tabId, "Page.removeScriptToEvaluateOnNewDocument", {identifier: mark.scriptId});
      }
      if (mark && restoreSource) {
        await send(tabId, "Runtime.evaluate", {expression: String(restoreSource), returnByValue: true});
      }
      persist();
      return {enabled: false, id: tabId, was_enabled: Boolean(mark)};
    },

    // A fresh debugger attachment starts with no registrations.
    async afterAttach(rawTabId) {
      const tabId = Number(rawTabId);
      const mark = marks.get(tabId);
      if (!mark) return;
      mark.scriptId = null;
      await arm(tabId);
    },

    // The debugger came off (detach, crash, Cancel on the banner): the
    // registration died with it, the mark did not.
    detached(rawTabId) {
      const mark = marks.get(Number(rawTabId));
      if (mark) mark.scriptId = null;
    },

    // The tab is gone or the session let go of it.
    forget(rawTabId) {
      if (marks.delete(Number(rawTabId))) persist();
    },

    // Answers the one dialog this module exists for.
    async onDialog(rawTabId, params) {
      const tabId = Number(rawTabId);
      if (params?.type !== "beforeunload" || !marks.has(tabId)) return false;
      await send(tabId, "Page.handleJavaScriptDialog", {accept: true});
      return true;
    },

    serialize: () => [...marks.entries()].map(([tabId, mark]) => [tabId, {...mark}]),

    restore(entries) {
      for (const [tabId, mark] of entries || []) {
        if (mark && typeof mark.source === "string") {
          marks.set(Number(tabId), {source: mark.source, scriptId: mark.scriptId || null});
        }
      }
    },
  };
}
