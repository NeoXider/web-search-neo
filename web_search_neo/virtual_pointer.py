"""Prevent dedicated Chrome games from confining the Windows desktop cursor.

Even --headless=new calls ClipCursor on a native lock. Keep the lock inside
the document, including requests made by game code during an ordinary click.
Never change the interactive user's Chrome or undo another app's native lock.
"""

from __future__ import annotations

import json
import sys
from typing import Any


def enabled(session: Any) -> bool:
    return sys.platform == "win32" and session.profile_mode != "current"


def configure(options: Any) -> None:
    if sys.platform == "win32":
        options.set_capability("webSocketUrl", True)


def install(driver: Any, *, attached: bool = False) -> None:
    """Install before navigation, including popups and cross-process game frames."""
    if sys.platform != "win32" or not hasattr(driver, "caps"):
        return
    try:
        _preload(driver)
        if attached:
            # A dedicated headless browser can already have a document.
            driver.execute_script(BOOTSTRAP)
    except Exception:
        if attached:
            driver.service.stop()
        else:
            driver.quit()
        raise


def protect_legacy_tab(session: Any) -> None:
    """A browser parked before BiDi was enabled must keep its game and profile."""
    driver = session.driver
    caps = getattr(driver, "caps", None)
    if not enabled(session) or not caps or caps.get("webSocketUrl"):
        return
    if not driver.execute_script("return !!document[Symbol.for('web-search-neo.pointer-lock')]"):
        driver.execute_cdp_cmd("Page.addScriptToEvaluateOnNewDocument",
                               {"source": BOOTSTRAP, "runImmediately": True})


def _preload(driver: Any) -> None:
    from websockets.sync.client import connect

    # A parked driver can outlive this MCP process. Leave the BiDi preload in
    # ChromeDriver without keeping a WebSocket or a listener thread alive.
    if not driver.caps.get("webSocketUrl"):
        raise RuntimeError("Game cursor isolation requires ChromeDriver WebDriver BiDi")
    endpoint = f"ws://127.0.0.1:{driver.service.port}/session/{driver.session_id}"
    with connect(endpoint, proxy=None, open_timeout=5, close_timeout=2) as channel:
        channel.send(json.dumps({
            "id": 1, "method": "script.addPreloadScript",
            "params": {"functionDeclaration": "() => {" + BOOTSTRAP + "}"},
        }))
        result = json.loads(channel.recv(timeout=5))
        if result.get("id") != 1 or not result.get("result", {}).get("script"):
            raise RuntimeError("ChromeDriver could not isolate game pointer lock")


BOOTSTRAP = r"""
(() => {
  const key = Symbol.for('web-search-neo.pointer-lock');
  if (document[key]) return;
  let target = document.pointerLockElement;
  if (target) document.exitPointerLock();
  const changed = () => document.dispatchEvent(new Event('pointerlockchange'));
  function release() {
    if (!target) return;
    target = null;
    queueMicrotask(changed);
  }
  function current() {
    return target && target.isConnected ? target : null;
  }
  Object.defineProperty(Document.prototype, 'pointerLockElement', {
    configurable: true, enumerable: true, get: current
  });
  Document.prototype.exitPointerLock = release;
  Element.prototype.requestPointerLock = async function () {
    if (!this.isConnected || this.ownerDocument !== document) {
      document.dispatchEvent(new Event('pointerlockerror'));
      throw new DOMException('Detached pointer lock target', 'InvalidStateError');
    }
    if (target !== this) {
      target = this;
      queueMicrotask(changed);
    }
  };
  window.addEventListener('keydown', e => { if (e.key === 'Escape') release(); }, true);
  window.addEventListener('pagehide', release);
  Object.defineProperty(document, key, {value(dx, dy, buttons, modifiers) {
    const el = current();
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    const init = {
      view: window, bubbles: true, cancelable: true, composed: true,
      clientX: rect.x + rect.width / 2, clientY: rect.y + rect.height / 2,
      movementX: dx, movementY: dy, buttons,
      altKey: !!(modifiers & 1), ctrlKey: !!(modifiers & 2),
      metaKey: !!(modifiers & 4), shiftKey: !!(modifiers & 8)
    };
    el.dispatchEvent(new PointerEvent('pointermove', {
      ...init, button: -1, pointerId: 1, pointerType: 'mouse', isPrimary: true
    }));
    el.dispatchEvent(new MouseEvent('mousemove', init));
    return true;
  }});
})();
"""

_MOVE = """
const move = document[Symbol.for('web-search-neo.pointer-lock')];
return !!move && move(...arguments);
"""


def move(session: Any, frame: Any, dx: float, dy: float, buttons: int, modifiers: int) -> bool:
    """Deliver even off-viewport deltas directly to the locked game element."""
    if not enabled(session):
        return False
    driver = session.driver
    if frame is not None:
        driver.switch_to.frame(frame)
    try:
        session.pointer_locked = driver.execute_script(_MOVE, dx, dy, buttons, modifiers) is True
        return session.pointer_locked
    finally:
        if frame is not None:
            driver.switch_to.default_content()
