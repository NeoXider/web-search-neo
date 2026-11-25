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

export async function waitForTab(tabId, timeoutMs = 20000) {
  const started = Date.now();
  while (Date.now() - started < timeoutMs) {
    const tab = await chrome.tabs.get(tabId);
    if (tab.status === "complete") return tab;
    await new Promise(resolve => setTimeout(resolve, 100));
  }
  return chrome.tabs.get(tabId);
}

// Which window a new tab should open in. A tab meant to be seen goes where the
// user is looking; a background tab does not, because the focused window is the
// one they are working in and every tab we add there moves their tab strip under
// their hands. In order of preference it joins the window that already holds our
// own group - agent tabs then cluster in one place the user can ignore or close
// as a unit - then any other window, and only then the focused one.
//
// Prefer a non-minimized window for new tabs without restoring any window.
// Viewport capture uses the background video path; legacy surface captures may
// still stall when the window is not presented on screen.
//
// Returning null means "let Chrome choose", which happens only when the browser
// has no normal window at all - it can outlive its last one - and Chrome then
// makes a window that raises itself. That is the one case where a background tab
// cannot help being seen, and there is no alternative: a tab needs a window.
export async function windowForNewTab(group, active) {
  const windows = await chrome.windows.getAll({windowTypes: ["normal"]});
  if (!windows.length) return null;
  const focused = windows.find(window => window.focused) || windows[0];
  if (active) return focused.id;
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
  let group = groups.find(item => item.title === title);
  let groupId;
  if (group) {
    groupId = await chrome.tabs.group({groupId: group.id, tabIds: [tabId]});
  } else {
    groupId = await chrome.tabs.group({tabIds: [tabId]});
    group = await chrome.tabGroups.update(groupId, {
      title,
      color: "purple",
      collapsed: false,
    });
  }
  if (group?.collapsed) await chrome.tabGroups.update(groupId, {collapsed: false});
  return groupId;
}

export async function ensureGroup(tabId, title) {
  const operation = groupQueue.catch(() => {}).then(() => ensureGroupUnlocked(tabId, title));
  groupQueue = operation;
  return operation;
}
