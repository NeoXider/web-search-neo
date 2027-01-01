// One fresh compositor video frame; no activation, window mutation or emulation.
// Unlike surface snapshots this path does not wait for an on-screen presentation.
export function createBackgroundCapture(debuggerApi, timeoutMs = 8000, cleanupTimeoutMs = 1000) {
  const pending = new Map();
  async function capture(tabId) {
    if (pending.has(tabId)) throw new Error('A background capture is already pending for this tab');
    const target = {tabId};
    let timer, resolveFrame, rejectFrame, earlyFrame;
    let startSucceeded = false, finished = false;
    const frame = new Promise((resolve, reject) => { resolveFrame = resolve; rejectFrame = reject; });
    const onEvent = (source, method, params) => {
      if (source.tabId !== tabId || source.sessionId || method !== 'Page.screencastFrame') return;
      if (!params?.data || !Number.isInteger(params.sessionId)) return;
      if (!startSucceeded) { earlyFrame = params; return; }
      if (finished) return;
      debuggerApi.sendCommand(target, 'Page.screencastFrameAck', {sessionId: params.sessionId})
        .then(() => resolveFrame({data: params.data}), rejectFrame);
    };
    const onDetach = source => { if (source.tabId === tabId) rejectFrame(new Error('Tab debugger detached during background capture')); };
    pending.set(tabId, true);
    debuggerApi.onEvent.addListener(onEvent);
    debuggerApi.onDetach.addListener(onDetach);
    timer = setTimeout(() => rejectFrame(new Error('Background capture produced no frame. Use page_elements/page_text; do not call show or activate a window without the user asking.')), timeoutMs);
    // A rejected start (including an existing recording) does not belong to us
    // and must never be followed by stopScreencast.
    const started = Promise.resolve().then(() => debuggerApi.sendCommand(target, 'Page.startScreencast', {format: 'png', everyNthFrame: 1}))
      .then(() => { startSucceeded = true; if (earlyFrame && !finished) onEvent(target, 'Page.screencastFrame', earlyFrame); });
    try {
      const [, result] = await Promise.all([started, frame]);
      return result;
    } finally {
      clearTimeout(timer);
      finished = true;
      debuggerApi.onEvent.removeListener(onEvent);
      debuggerApi.onDetach.removeListener(onDetach);
      // Also cleans up a start that completes after timeout. Keep the tab locked
      // until that cleanup ends so a late stop cannot terminate a newer capture.
      const cleanup = started.then(() => debuggerApi.sendCommand(target, 'Page.stopScreencast'))
        .catch(() => {}).finally(() => pending.delete(tabId));
      if (startSucceeded) {
        let cleanupTimer;
        try { await Promise.race([cleanup, new Promise(resolve => { cleanupTimer = setTimeout(resolve, cleanupTimeoutMs); })]); }
        finally { clearTimeout(cleanupTimer); }
      }
    }
  }
  capture.pending = tabId => pending.has(tabId);
  return capture;
}

// A rendering lease owns a tiny compositor stream. No frame leaves the worker.
// A normal full-size screenshot borrows the stream and then restores the lease's
// original deadline. A failed start must never ack or stop somebody else's cast.
export function createBackgroundRenderLease(debuggerApi, capture, ttlMs = 120000, commandTimeoutMs = 8000) {
  const leases = new Map();
  const capturing = new Set();
  const inactive = () => ({active: false});
  function status(tabId) {
    const entry = leases.get(tabId);
    return entry?.wanted && entry.ready && entry.expiresAt > Date.now()
      ? {active: true, expires_at: entry.expiresAt} : inactive();
  }
  async function bounded(promise) {
    let timer;
    try {
      return await Promise.race([promise, new Promise((_, reject) => {
        timer = setTimeout(() => reject(new Error('Background render lease command timed out')), commandTimeoutMs);
      })]);
    } finally { clearTimeout(timer); }
  }
  function dispose(entry) {
    clearTimeout(entry.timer);
    if (leases.get(entry.tabId) === entry) leases.delete(entry.tabId);
  }
  function arm(entry) {
    clearTimeout(entry.timer);
    entry.timer = setTimeout(() => { void stopEntry(entry).catch(() => {}); }, Math.max(0, entry.expiresAt - Date.now()));
  }
  function startCast(entry) {
    const target = {tabId: entry.tabId};
    const cast = {started: false, stopping: false, detached: false, early: new Set()};
    entry.cast = cast;
    const ack = sessionId => {
      if (cast.stopping || cast.detached || !entry.wanted) return;
      Promise.resolve().then(() => {
        if (!cast.stopping && !cast.detached && entry.wanted) return debuggerApi.sendCommand(target, 'Page.screencastFrameAck', {sessionId});
      })
        .catch(() => { if (entry.cast === cast && !cast.stopping) void stopEntry(entry).catch(() => {}); });
    };
    cast.onEvent = (source, method, params) => {
      if (source.tabId !== entry.tabId || source.sessionId || method !== 'Page.screencastFrame') return;
      if (!Number.isInteger(params?.sessionId) || cast.stopping || cast.detached) return;
      if (cast.started) ack(params.sessionId);
      else cast.early.add(params.sessionId);
    };
    debuggerApi.onEvent.addListener(cast.onEvent);
    cast.start = Promise.resolve().then(() => {
      if (cast.detached || cast.stopping) throw new Error('Background render lease stopped before start');
      return debuggerApi.sendCommand(target, 'Page.startScreencast', {
        format: 'jpeg', quality: 1, maxWidth: 16, maxHeight: 16, everyNthFrame: 1,
      });
    }).then(() => {
      cast.started = true;
      entry.ready = true;
      for (const id of cast.early) ack(id);
    }).finally(() => cast.early.clear());
    cast.start.catch(() => {
      debuggerApi.onEvent.removeListener(cast.onEvent);
      if (entry.cast === cast) {
        entry.cast = null;
        dispose(entry);
      }
    });
    return cast.start;
  }
  function stopCast(entry) {
    const cast = entry.cast;
    if (!cast) return Promise.resolve();
    if (cast.cleanup) return cast.cleanup;
    cast.stopping = true;
    debuggerApi.onEvent.removeListener(cast.onEvent);
    cast.cleanup = cast.start.then(async () => {
      if (cast.detached) return;
      try {
        await debuggerApi.sendCommand({tabId: entry.tabId}, 'Page.stopScreencast');
      } catch (error) {
        if (!cast.detached) await debuggerApi.sendCommand({tabId: entry.tabId}, 'Page.stopScreencast');
      }
    }, () => {}).then(() => {
      if (entry.cast === cast) entry.cast = null;
    }).catch(error => {
      // Keep the reservation until a retry or detach proves this cast is gone.
      cast.cleanup = null;
      throw error;
    });
    return cast.cleanup;
  }
  async function start(tabId) {
    if (capturing.has(tabId) || capture.pending(tabId)) throw new Error('A background capture is already pending for this tab');
    let entry = leases.get(tabId);
    if (entry && !entry.wanted) throw new Error('The previous background render lease is still stopping');
    if (!entry) {
      entry = {tabId, wanted: true, expiresAt: Date.now() + ttlMs};
      leases.set(tabId, entry);
      startCast(entry);
    }
    entry.expiresAt = Date.now() + ttlMs;
    arm(entry);
    try { await bounded(entry.cast.start); }
    catch (error) { void stopEntry(entry).catch(() => {}); throw error; }
    if (!entry.wanted || leases.get(tabId) !== entry) throw new Error('Background render lease stopped during start');
    return status(tabId);
  }
  async function stop(tabId) {
    return stopEntry(leases.get(tabId));
  }
  async function stopEntry(entry) {
    if (!entry || leases.get(entry.tabId) !== entry) return inactive();
    entry.wanted = false;
    clearTimeout(entry.timer);
    const cleanup = stopCast(entry).then(() => dispose(entry));
    await bounded(cleanup);
    return inactive();
  }
  function detached(tabId) {
    const entry = leases.get(tabId);
    if (!entry) return;
    entry.wanted = false;
    if (entry.cast) {
      entry.cast.detached = true;
      debuggerApi.onEvent.removeListener(entry.cast.onEvent);
    }
    dispose(entry);
  }
  async function takeScreenshot(tabId) {
    if (capturing.has(tabId) || capture.pending(tabId)) throw new Error('A background capture is already pending for this tab');
    capturing.add(tabId);
    const entry = leases.get(tabId);
    try {
      if (entry) await bounded(stopCast(entry));
      return await capture(tabId);
    } finally {
      capturing.delete(tabId);
      if (entry?.wanted && leases.get(tabId) === entry && entry.expiresAt > Date.now()) {
        // If a screenshot's late cleanup still owns CDP, end this lease safely.
        if (capture.pending(tabId) || entry.cast) void stopEntry(entry).catch(() => {});
        else void bounded(startCast(entry)).catch(() => stopEntry(entry).catch(() => {}));
      }
    }
  }
  return {start, stop, status, detached, takeScreenshot,
    stopAll: () => Promise.allSettled([...leases.keys()].map(stop))};
}

// Companion command and lifecycle integration for the bounded render lease.
// The worker supplies its own authenticated connection and tracked-tab state.
export function createBackgroundRenderControls({
  debuggerApi, tabsApi, onPause, ensureDebugger, requireBackgroundTab,
  refuseWhilePaused, connectionReady, attachedTabs, restoreState, forgetTab,
}) {
  const capture = createBackgroundCapture(debuggerApi);
  const lease = createBackgroundRenderLease(debuggerApi, capture);
  onPause(() => { void lease.stopAll(); });
  tabsApi.onActivated?.addListener(({tabId}) => { void lease.stop(tabId).catch(() => {}); });

  const commands = {
    async "capture.viewport"({tabId}) {
      await ensureDebugger(Number(tabId));
      return lease.takeScreenshot(Number(tabId));
    },
    async "renderLease.start"({tabId}, connection) {
      const numericId = Number(tabId);
      await requireBackgroundTab(numericId);
      await refuseWhilePaused("renderLease.start");
      if (!connectionReady(connection)) throw new Error("The bridge connection closed before render lease start.");
      if (!attachedTabs.has(numericId)) throw new Error("Attach the tab debugger before starting a background render lease.");
      return lease.start(numericId);
    },
    async "renderLease.stop"({tabId}) { return lease.stop(Number(tabId)); },
    async "renderLease.status"({tabId}) { return lease.status(Number(tabId)); },
    async "debugger.detach"({tabId}) {
      const numericId = Number(tabId);
      await restoreState();
      void lease.stop(numericId).catch(() => {});
      if (!attachedTabs.has(numericId)) return {detached: false};
      await debuggerApi.detach({tabId: numericId}).catch(() => {});
      forgetTab(numericId);
      return {detached: true};
    },
  };

  function requireClaim(method, agent) {
    if (method.startsWith("renderLease.") &&
        (typeof agent?.label !== "string" || !agent.label.trim() || agent.claim_holder !== agent.label)) {
      throw new Error("A background render lease requires the requesting agent to own the tab claim.");
    }
  }

  function registerLifecycle() {
    debuggerApi.onDetach.addListener(source => {
      // Keep the buffer: whatever the page logged before the detach is still useful.
      if (source.tabId) {
        lease.detached(source.tabId);
        forgetTab(source.tabId, false);
      }
    });
    tabsApi.onRemoved.addListener(tabId => {
      lease.detached(tabId);
      forgetTab(tabId);
    });
  }

  return {lease, commands, requireClaim, registerLifecycle};
}
