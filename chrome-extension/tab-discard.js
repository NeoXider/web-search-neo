// tabs.discard - leave a tab whose page script never returns (an endless loop).
//
// Measured on Chrome 158 (2026-12-09): such a tab answers nothing.
// Runtime.terminateExecution through chrome.debugger is not delivered, a new
// attach waits on the busy thread, and chrome.tabs.remove waits for an unload the
// page can never run. Discarding drops the renderer without asking it, and a
// discarded tab then closes at once. `close: false` keeps it discarded.
// The server calls this while the session still holds the tab's claim, then moves
// the session to a fresh tab (web_search_neo/frozen_tabs.py).

export function createTabDiscard({chromeApi, restoreState, attachedTabs, forgetTab}) {
  return {
    async "tabs.discard"({tabId, close = true}) {
      const chrome = chromeApi();
      const numericId = Number(tabId);
      await restoreState();
      if (attachedTabs.has(numericId)) {
        await chrome.debugger.detach({tabId: numericId}).catch(() => {});
      }
      forgetTab(numericId);
      const discarded = await chrome.tabs.discard(numericId);
      const id = discarded?.id ?? numericId; // Chrome may give the discarded tab a new id
      if (close !== false) {
        try {
          await chrome.tabs.remove(id);
          return {discarded: true, removed: true, id};
        } catch (error) {
          console.warn(`bridge: removing discarded tab ${id} failed`, error);
        }
      }
      return {discarded: Boolean(discarded), removed: false, id};
    },
  };
}
