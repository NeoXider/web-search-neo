// Tab and tab-group helpers of the worker: how a tab is described to the server, how a new
// background tab picks its window, and how agent tabs are collected into one named group.
// They only use chrome.tabs / chrome.tabGroups / chrome.windows and keep no worker state,
// so they live apart from the command table that calls them (service-worker.js).

let groupQueue = Promise.resolve();

export function serializeTab(tab, groupsById = new Map()) {
  const group = groupsById.get(tab.groupId);
  return {
    id: tab.id,
    window_id: tab.windowId,
    index: tab.index,
    active: Boolean(tab.active),
    discarded: Boolean(tab.discarded),
    pinned: Boolean(tab.pinned),
    audible: Boolean(tab.audible),
    status: tab.status || null,
    title: tab.title || "",
    url: tab.url || tab.pendingUrl || "",
    group_id: tab.groupId,
    group: group?.title || null,
  };
}

export async function groupMap() {
  const groups = await chrome.tabGroups.query({});
  return new Map(groups.map(group => [group.id, group]));
}

export async function waitForTab(
  tabId, timeoutMs = 20000, ready = tab => tab.status === "complete",
) {
  const deadline = Date.now() + timeoutMs;
  for (;;) {
    const tab = await chrome.tabs.get(tabId);
    if (ready(tab) || Date.now() >= deadline) return tab;
    await new Promise(resolve => setTimeout(resolve, Math.min(100, deadline - Date.now())));
  }
}

export async function navigateTab(tabId, url, timeoutMs, waitUntil) {
  if (!Number.isFinite(timeoutMs)) {
    await chrome.tabs.update(tabId, {url});
    return serializeTab(await waitForTab(tabId), await groupMap());
  }
  const deadline = Date.now() + Math.max(0, Math.min(timeoutMs, 600000));
  const previous = await chrome.tabs.get(tabId);
  let loading = false;
  let reloaded = false;
  const onUpdated = (id, change) => {
    if (id !== tabId) return;
    if (change.status === "loading") loading = true;
    if (loading && change.status === "complete") reloaded = true;
  };
  chrome.tabs.onUpdated.addListener(onUpdated);
  try {
    await chrome.tabs.update(tabId, {url});
    // A reload may keep the same URL. The old document's "complete" is not a new commit.
    const committed = tab => !tab.pendingUrl && !tab.discarded && Boolean(tab.url)
      && (tab.url !== previous.url || reloaded);
    const ready = tab => committed(tab) && (waitUntil === "interactive" || tab.status === "complete");
    const tab = await waitForTab(tabId, Math.max(0, deadline - Date.now()), ready);
    return {...serializeTab(tab, await groupMap()), navigation_committed: committed(tab)};
  } finally {
    chrome.tabs.onUpdated.removeListener(onUpdated);
  }
}

// A new background tab joins the window that already holds our
// own group - agent tabs then cluster in one place the user can ignore or close
// as a unit - then any other window, and only then the focused one.
//
// Prefer a non-minimized window for new tabs without restoring any window.
// Viewport capture uses the background video path; legacy surface captures may
// still stall when the window is not presented on screen.
//
// A missing window is reported to the caller. Creating a tab without a
// windowId in that case can cause Chrome to open and raise a new window.
export async function windowForNewTab(group) {
  const windows = await chrome.windows.getAll({windowTypes: ["normal"]});
  if (!windows.length) return null;
  const focused = windows.find(window => window.focused) || windows[0];
  const painted = window => window.state !== "minimized";
  if (group) {
    const groups = await chrome.tabGroups.query({});
    const ours = groups.find(item =>
      item.title === group
        && windows.some(window => window.id === item.windowId && painted(window)),
    );
    if (ours) return ours.windowId;
  }
  // The focused window is the last resort, never "no window": a browser whose
  // windows are all minimized still gets its tab somewhere that already exists,
  // because the alternative is a brand new window putting itself in front.
  const spare = windows.filter(window => !window.focused && painted(window));
  return (spare[0] || focused).id;
}

export async function ensureGroupUnlocked(tabId, title) {
  if (!title) return null;
  const tab = await chrome.tabs.get(tabId);
  const groups = await chrome.tabGroups.query({windowId: tab.windowId});
  const group = groups.find(item => item.title === title);
  let groupId;
  if (group) {
    groupId = await chrome.tabs.group({groupId: group.id, tabIds: [tabId]});
  } else {
    groupId = await chrome.tabs.group({tabIds: [tabId]});
    await chrome.tabGroups.update(groupId, {
      title,
      color: "purple",
      collapsed: false,
    });
  }
  return groupId;
}

export async function ensureGroup(tabId, title) {
  const operation = groupQueue.catch(() => {}).then(() => ensureGroupUnlocked(tabId, title));
  groupQueue = operation;
  return operation;
}

export function groupedTabCommands({browserRun, beginBlankLaunch}) {
  return {
    async "tabs.list"() {
      const [tabs, groups] = await Promise.all([chrome.tabs.query({}), groupMap()]);
      return tabs
        .filter(tab => /^https?:|^file:|^about:blank/.test(tab.url || tab.pendingUrl || ""))
        .map(tab => serializeTab(tab, groups));
    },
    async "tabs.get"({tabId}) {
      return serializeTab(await chrome.tabs.get(Number(tabId)), await groupMap());
    },
    async "tabs.create"({url = "about:blank", group = "AI"}, _connection, launch) {
      const windowId = await windowForNewTab(group);
      if (windowId === null) throw new Error("Open a normal Chrome window before creating a background agent tab.");
      if (url === "about:blank") launch.run = browserRun();
      const tab = await chrome.tabs.create({url, active: false, windowId});
      if (url === "about:blank") {
        launch.blank = tab.id;
        beginBlankLaunch(tab.id);
      }
      await ensureGroup(tab.id, group);
      // The server navigates a blank tab next; no full page-load wait is needed.
      const patience = url === "about:blank" ? 1500 : 10000;
      return serializeTab(await waitForTab(tab.id, patience), await groupMap());
    },
  };
}
