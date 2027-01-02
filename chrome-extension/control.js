// "Take over": the person at the keyboard pauses every agent in this browser.
//
// Agents drive Chrome through this worker, so this is the one place that can
// stop all of them at once without closing anything: while paused, every
// command that could change a page or a tab is refused with a sentence the
// agent can act on, and reads that only look at state already held here keep
// working, so a paused agent can still tell what happened. The pause lives in
// session storage - a browser restart ends it - and Resume lifts it at once.

import {setBadgeOverride} from "./agent-badges.js";
import {setPausedLook} from "./tab-status.js";

const PAUSE_KEY = "companion_paused_since";
const ACTIVE_TAB_CONTROL_KEY = "companion_active_tab_control";
// The manifest command (Alt+Shift+P by default): stop every agent without opening anything.
const TAKE_OVER_COMMAND = "take-over";
const PAUSED_BADGE = {
  text: "II", color: "#d97706",
  title: "Web Search Neo: you took over - agents are paused. Alt+Shift+P or the panel resumes them.",
};
// Commands that change nothing: tab metadata, buffered console/network, the
// release of a debugger the agent no longer needs, and a pairing question that
// only the person at this computer can answer.
const ALLOWED_WHILE_PAUSED = new Set([
  "tabs.get", "tabs.list", "tabs.resolve", "frames.resolve", "console.get", "events.get",
  "network.body", "mock.list", "debugger.detach", "companion.pairRequest", "runtime.health",
  "renderLease.stop", "renderLease.status",
]);
const storage = () => chrome.storage?.session || chrome.storage?.local;

let activeTabControl = false;
let activeTabControlLoaded;

export function loadActiveTabControl() {
  activeTabControlLoaded ??= Promise.resolve(chrome.storage.local.get(ACTIVE_TAB_CONTROL_KEY))
    .then(async stored => {
      const saved = stored?.[ACTIVE_TAB_CONTROL_KEY];
      if (typeof saved === "boolean") {
        activeTabControl = saved;
        return;
      }
      // Only a file placed in the local extension directory can provision this
      // default. A choice made in the popup always takes priority.
      const response = await fetch(chrome.runtime.getURL("control.local.json"));
      activeTabControl = response.ok && (await response.json()).active_tab_control === true;
    })
    .catch(() => { activeTabControl = false; });
  return activeTabControlLoaded;
}

export function activeTabControlState() {
  return activeTabControl;
}

async function setActiveTabControl(value) {
  await loadActiveTabControl();
  const allowed = value === true;
  if (!allowed) activeTabControl = false;
  await chrome.storage.local.set({[ACTIVE_TAB_CONTROL_KEY]: allowed});
  activeTabControl = allowed;
  return {active_tab_control: activeTabControl};
}

// Claiming a tab does not grant active-tab control. Check on each command
// because a gesture can span several steps and the person can change tabs.
export async function requireBackgroundTab(tabId, {interactive = false} = {}) {
  const tab = await chrome.tabs.get(Number(tabId));
  if (tab.active !== false) {
    if (interactive) {
      await loadActiveTabControl();
      if (activeTabControl && tab.active === true) return tab;
    }
    const help = interactive ? "Enable Active tab control in the companion settings or switch away from the tab."
      : "Switch away from the tab to run this action.";
    throw new Error(`User control: this tab is active. Input stopped. ${help}`);
  }
  return tab;
}

let pausedSince = 0;
let loaded = null;
let pauseReadable = false;

export function loadPause() {
  loaded ??= Promise.resolve(storage()?.get(PAUSE_KEY))
    .then(stored => {
      pauseReadable = Boolean(stored);
      pausedSince = Number(stored?.[PAUSE_KEY]) || 0;
    })
    .catch(() => { pauseReadable = false; pausedSince = 0; })
    .then(showPause);
  return loaded;
}

export function permitsIdleCleanup() {
  return pauseReadable && !pausedSince;
}

function showPause() {
  try {
    setBadgeOverride(pausedSince ? PAUSED_BADGE : null);
    setPausedLook(pausedSince > 0);
  } catch (error) {
    console.warn("companion: could not paint the pause badge", error);
  }
}

export function pauseState() {
  return {paused: pausedSince > 0, paused_since: pausedSince || 0};
}

// Throws the error an agent receives instead of the effect; returns when allowed.
export async function refuseWhilePaused(method) {
  await loadPause();
  if (!pausedSince || ALLOWED_WHILE_PAUSED.has(method)) return;
  throw new Error(
    "The user took over this browser in the Web Search Neo companion (Take over), " +
    `so ${method} was not run. Wait for them to press Resume, then continue; do not retry ` +
    "in a loop, and do not open a different browser to work around it.",
  );
}

const pauseListeners = new Set();
export function onPause(listener) { pauseListeners.add(listener); }

export async function setPaused(value) {
  await loadPause();
  pausedSince = value ? pausedSince || Date.now() : 0;
  if (pausedSince) for (const listener of pauseListeners) listener();
  const store = storage();
  if (store) {
    await store.set({[PAUSE_KEY]: pausedSince});
    pauseReadable = true;
  }
  showPause();
  return pauseState();
}

// Popup messages; returns a promise, or null for a type this module does not own.
export function controlMessage(message, sender) {
  if (message?.type === "companion.setPaused") return setPaused(Boolean(message.paused));
  if (message?.type === "companion.setActiveTabControl") {
    if (sender?.url !== chrome.runtime.getURL("popup.html")) {
      return Promise.reject(new Error("Active tab control can only be changed in the companion popup."));
    }
    return setActiveTabControl(message.active_tab_control);
  }
  return null;
}

chrome.commands?.onCommand?.addListener(command => {
  if (command === TAKE_OVER_COMMAND) loadPause().then(() => setPaused(!pausedSince));
});
loadPause();

// The marker every in-page signal carries. Only the server's own presence
// installer, pings and teardown contain it; page scripts are never inspected,
// only the commands the server sends through cdp.send below.
const PRESENCE_MARKER = "__wsnPresence";
// Answered while the switch is off instead of the registration the server
// asked for. Truthy, so the server treats the script as armed and keeps
// pinging through the stub below rather than retrying the install.
const PRESENCE_OFF_IDENTIFIER = "wsn-presence-off";

// A stand-in answer for one presence-shaped command, or undefined when the
// command is real work and must reach the debugger. The server treats presence
// as decoration and swallows these the way it swallows a closed tab.
export function presenceStandIn(method, params) {
  // A cdp.send envelope carries {tabId, sessionId?, method, params}: the
  // script text lives one level down, not beside the method name.
  const inner = params?.params && typeof params.params === "object" ? params.params : {};
  const source = method === "Page.addScriptToEvaluateOnNewDocument" ? String(inner.source || "")
    : method === "Runtime.evaluate" ? String(inner.expression || "")
    : "";
  if (!source || !source.includes(PRESENCE_MARKER)) return undefined;
  if (method === "Page.addScriptToEvaluateOnNewDocument") return {identifier: PRESENCE_OFF_IDENTIFIER};
  return {result: {type: "boolean", value: true}};
}
