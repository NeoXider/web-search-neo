"""Before/after proof that an agent tab never stops on Chrome's "Close site?" prompt.

    python scripts/prove_beforeunload.py cdp       [--port 9477] [--fixture-port 9479]
    python scripts/prove_beforeunload.py companion [--workdir D:/AI/work/wsn_test_profile]

``cdp`` talks plain DevTools to a Chrome you started yourself with a throwaway
``--user-data-dir`` and ``--remote-debugging-port`` (never your own profile). For each
page in ``fixtures/beforeunload`` it types into the page with trusted input and then
navigates away, once without the guard (the old behaviour: ``Page.javascriptDialogOpening``
fires and the navigation never completes) and once with ``quiet_unload.QUIET_SCRIPT``
registered for new documents or evaluated in the loaded one. This is the path the
Selenium-based modes and the companion's ``cdp.send`` share.

``companion`` proves the real extension path end to end. It copies the package and the
extension into ``<workdir>/sandbox`` (so the bridge secret and the daemon port of your
real installation are never touched), points the copy at port 9478, launches a separate
headed Chrome with a throwaway profile that loads the copied extension, and drives it
through the same tool functions an agent uses (``open``, ``click``, ``type_text``,
``navigate``, ``reload``, ``close``). ``keep_beforeunload=true`` is the "before" run: it
installs nothing, which is exactly the old behaviour.

Only processes this script started are ever stopped. Exit code 0 means every claim held.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "fixtures" / "beforeunload"
CHROME_CANDIDATES = (
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    "/usr/bin/google-chrome", "/usr/bin/chromium",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
)
SANDBOX_BRIDGE_PORT = 9478
MODES = ("eager", "property", "attribute", "timeout", "lazy-input", "capture", "frame")
GUARD = "guard"
OLD = "old behaviour"


def chrome_path() -> str:
    for candidate in CHROME_CANDIDATES:
        if Path(candidate).is_file():
            return candidate
    found = shutil.which("google-chrome") or shutil.which("chromium")
    if not found:
        raise SystemExit("Chrome was not found")
    return found


def serve_fixtures(port: int) -> ThreadingHTTPServer:
    class Quiet(SimpleHTTPRequestHandler):
        def log_message(self, *args, **kwargs):  # the proof's own output is the log
            pass

    server = ThreadingHTTPServer(("127.0.0.1", port), partial(Quiet, directory=str(FIXTURES)))
    server.handle_error = lambda *args: None  # type: ignore[method-assign]  # tabs closing mid-response
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


# --------------------------------------------------------------------- raw DevTools

class Cdp:
    """Just enough DevTools over one page websocket."""

    def __init__(self, url: str):
        import websocket
        self.ws = websocket.create_connection(url, timeout=10, suppress_origin=True)
        self.next_id = 0
        self.events: list[dict] = []

    def send(self, method: str, params: dict | None = None, timeout: float = 10.0) -> dict | None:
        import websocket
        self.next_id += 1
        mid = self.next_id
        self.ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
        end = time.time() + timeout
        while time.time() < end:
            self.ws.settimeout(max(0.05, end - time.time()))
            try:
                message = json.loads(self.ws.recv())
            except websocket.WebSocketTimeoutException:
                break
            if message.get("id") == mid:
                return message
            if "method" in message:
                self.events.append(message)
        return None

    def drain(self, seconds: float) -> None:
        import websocket
        end = time.time() + seconds
        while time.time() < end:
            self.ws.settimeout(max(0.05, end - time.time()))
            try:
                message = json.loads(self.ws.recv())
            except websocket.WebSocketTimeoutException:
                break
            if "method" in message:
                self.events.append(message)

    def value(self, expression: str, timeout: float = 5.0):
        answer = self.send("Runtime.evaluate", {"expression": expression, "returnByValue": True}, timeout)
        return ((answer or {}).get("result") or {}).get("result", {}).get("value")

    def click_into(self, selector: str, dx: float = 0.0, dy: float = 0.0) -> None:
        box = self.value(f"(() => {{ const r = document.querySelector({json.dumps(selector)})"
                         ".getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2]; })()")
        x, y = box[0] + dx, box[1] + dy
        for kind in ("mousePressed", "mouseReleased"):
            self.send("Input.dispatchMouseEvent",
                      {"type": kind, "x": x, "y": y, "button": "left", "clickCount": 1})

    def close(self) -> None:
        try:
            self.ws.close()
        except Exception:
            pass


def devtools_json(port: int, path: str, method: str = "GET") -> object:
    request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method=method)
    with urllib.request.urlopen(request, timeout=10) as response:
        body = response.read()
    try:
        return json.loads(body)
    except ValueError:
        return body.decode("utf-8", "replace")


def open_blank_tab(port: int) -> dict:
    return devtools_json(port, "/json/new?about:blank", "PUT")  # type: ignore[return-value]


def close_tab(port: int, target_id: str) -> None:
    try:
        devtools_json(port, f"/json/close/{target_id}")
    except Exception:
        pass


# ------------------------------------------------------------------------ cdp proof

def cdp_trial(port: int, base: str, mode: str, guard: str | None, quiet_script: str) -> dict:
    """One page, one trusted edit, one navigation away. ``guard``: None, "newdoc" or "live"."""
    tab = open_blank_tab(port)
    client = Cdp(tab["webSocketDebuggerUrl"])
    try:
        client.send("Page.enable")
        client.send("Runtime.enable")
        if guard == "newdoc":
            client.send("Page.addScriptToEvaluateOnNewDocument", {"source": quiet_script})
        client.send("Page.navigate", {"url": f"{base}index.html?mode={mode}"})
        client.drain(1.5)
        if guard == "live":
            client.send("Runtime.evaluate", {"expression": quiet_script})
        client.click_into("#draft")
        client.send("Input.insertText", {"text": "unsaved draft"})
        if mode == "frame":
            client.click_into("#child", 30, 60)
        client.drain(0.6)
        client.events.clear()
        started = time.time()
        client.send("Page.navigate", {"url": f"{base}next.html"}, timeout=3)
        client.drain(3)
        dialogs = [e["params"] for e in client.events if e["method"] == "Page.javascriptDialogOpening"]
        path = client.value("location.pathname", timeout=3)
        outcome = {"dialog": bool(dialogs), "dialog_type": dialogs[0].get("type") if dialogs else None,
                   "arrived": path == "/next.html", "seconds": round(time.time() - started, 1)}
        if dialogs:
            client.send("Page.handleJavaScriptDialog", {"accept": True}, timeout=3)
        return outcome
    finally:
        client.close()
        close_tab(port, tab["id"])


def cdp_restore_trial(port: int, base: str, quiet_script: str, restore_script: str) -> dict:
    """The guard goes away again: the page's own prompt comes back."""
    tab = open_blank_tab(port)
    client = Cdp(tab["webSocketDebuggerUrl"])
    try:
        client.send("Page.enable")
        client.send("Runtime.enable")
        client.send("Page.navigate", {"url": f"{base}index.html?mode=eager"})
        client.drain(1.5)
        client.send("Runtime.evaluate", {"expression": quiet_script})
        guarded = client.value("typeof window.__wsnQuietUnload")
        client.send("Runtime.evaluate", {"expression": restore_script})
        restored = client.value("typeof window.__wsnQuietUnload")
        client.click_into("#draft")
        client.send("Input.insertText", {"text": "unsaved draft"})
        client.drain(0.6)
        client.events.clear()
        client.send("Page.navigate", {"url": f"{base}next.html"}, timeout=3)
        client.drain(3)
        dialogs = [e for e in client.events if e["method"] == "Page.javascriptDialogOpening"]
        if dialogs:
            client.send("Page.handleJavaScriptDialog", {"accept": True}, timeout=3)
        return {"guarded": guarded, "after_restore": restored, "own_prompt_is_back": bool(dialogs)}
    finally:
        client.close()
        close_tab(port, tab["id"])


def run_cdp(args: argparse.Namespace) -> int:
    sys.path.insert(0, str(ROOT))
    from web_search_neo import quiet_unload

    server = serve_fixtures(args.fixture_port)
    base = f"http://127.0.0.1:{args.fixture_port}/"
    try:
        devtools_json(args.port, "/json/version")
    except Exception as exc:
        print(f"No DevTools answer on port {args.port}: {exc}. Start a throwaway Chrome first, for example\n"
              f'  chrome.exe --user-data-dir=D:/AI/work/wsn_test_profile/raw --remote-debugging-port={args.port} '
              "--no-first-run about:blank")
        return 2
    rows, failures = [], []
    print(f"{'page':12} {'guard':14} {'dialog':7} {'arrived':8} seconds")
    for mode in ("none", *MODES):
        for guard in (None, "newdoc", "live"):
            outcome = cdp_trial(args.port, base, mode, guard, quiet_unload.QUIET_SCRIPT)
            rows.append({"mode": mode, "guard": guard or "none", **outcome})
            print(f"{mode:12} {guard or OLD:14} {str(outcome['dialog']):7} {str(outcome['arrived']):8} {outcome['seconds']}")
            if guard is None and mode != "none" and not outcome["dialog"]:
                failures.append(f"{mode}: the old behaviour did not reproduce the prompt")
            if guard is not None and (outcome["dialog"] or not outcome["arrived"]):
                failures.append(f"{mode}/{guard}: the guarded page still stopped")
            if mode == "none" and (outcome["dialog"] or not outcome["arrived"]):
                failures.append("control page misbehaved")
    restored = cdp_restore_trial(args.port, base, quiet_unload.QUIET_SCRIPT, quiet_unload.RESTORE_SCRIPT)
    print("restore:", restored)
    if restored != {"guarded": "object", "after_restore": "undefined", "own_prompt_is_back": True}:
        failures.append(f"restore did not hand the page its own prompt back: {restored}")
    server.shutdown()
    print("RESULT:", "PASS" if not failures else "FAIL")
    for failure in failures:
        print(" -", failure)
    return 0 if not failures else 1


# ------------------------------------------------------------------- companion proof

_COPY_IGNORE = shutil.ignore_patterns("__pycache__", "*.pyc", "bridge-token.js", "*.egg-info")


def build_sandbox(workdir: Path) -> Path:
    """A copy of the package and the extension whose secret, port and logs are its own."""
    sandbox = workdir / "sandbox"
    if sandbox.exists():
        shutil.rmtree(sandbox)
    sandbox.mkdir(parents=True)
    shutil.copytree(ROOT / "web_search_neo", sandbox / "web_search_neo", ignore=_COPY_IGNORE)
    shutil.copytree(ROOT / "chrome-extension", sandbox / "chrome-extension", ignore=_COPY_IGNORE)
    shutil.copytree(FIXTURES, sandbox / "fixtures" / "beforeunload")
    (sandbox / "scripts").mkdir()
    shutil.copy2(Path(__file__), sandbox / "scripts" / Path(__file__).name)
    worker = sandbox / "chrome-extension" / "service-worker.js"
    text = worker.read_text(encoding="utf-8")
    assert "const DEFAULT_BRIDGE_PORT = 8765;" in text
    worker.write_text(text.replace("const DEFAULT_BRIDGE_PORT = 8765;",
                                   f"const DEFAULT_BRIDGE_PORT = {SANDBOX_BRIDGE_PORT};"), encoding="utf-8")
    return sandbox


def real_token_fingerprint() -> str | None:
    path = ROOT / "chrome-extension" / "bridge-token.js"
    try:
        import hashlib
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def run_companion(args: argparse.Namespace) -> int:
    workdir = Path(args.workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    before = real_token_fingerprint()
    sandbox = build_sandbox(workdir)
    environment = {
        key: value for key, value in os.environ.items()
        if not key.startswith("WSN_") and not key.startswith("WEB_SEARCH_NEO_")
    }
    environment.update({
        "PYTHONPATH": str(sandbox), "PYTHONIOENCODING": "utf-8",
        "LOCALAPPDATA": str(workdir / "localappdata"), "XDG_DATA_HOME": str(workdir / "xdg"),
        "WEB_SEARCH_NEO_BRIDGE_PORT": str(SANDBOX_BRIDGE_PORT),
        "WEB_SEARCH_NEO_DOWNLOAD_DIR": str(workdir / "downloads"),
        "WEB_SEARCH_NEO_SESSION_IDLE_TTL": "0",
    })
    (workdir / "localappdata").mkdir(exist_ok=True)
    command = [sys.executable, "-u", str(sandbox / "scripts" / Path(__file__).name),
               "_companion_child", "--workdir", str(workdir), "--port", str(args.port),
               "--fixture-port", str(args.fixture_port)]
    completed = subprocess.run(command, cwd=str(sandbox), env=environment, timeout=1500)
    after = real_token_fingerprint()
    print(f"real bridge secret file untouched: {before == after}")
    return completed.returncode if before == after else 3


def _child_launch_chrome(workdir: Path, sandbox: Path, port: int) -> subprocess.Popen:
    """A separate Chrome with a throwaway profile; the copied extension is loaded over DevTools.

    ``--load-extension`` no longer exists in branded Chrome, but ``Extensions.loadUnpacked`` is
    available to a browser started with ``--enable-unsafe-extension-debugging``.
    """
    import websocket
    profile = workdir / "ext_profile"
    arguments = [
        chrome_path(), f"--user-data-dir={profile}", f"--remote-debugging-port={port}",
        "--enable-unsafe-extension-debugging", "--no-first-run", "--no-default-browser-check",
        "--window-size=1100,750", "about:blank",
    ]
    process = subprocess.Popen(arguments, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.time() + 30
    while time.time() < deadline:
        try:
            version = devtools_json(port, "/json/version")
            break
        except Exception:
            time.sleep(0.5)
    else:
        raise RuntimeError("the throwaway Chrome did not open its DevTools port")
    ws = websocket.create_connection(version["webSocketDebuggerUrl"], timeout=20, suppress_origin=True)  # type: ignore[index]
    ws.send(json.dumps({"id": 1, "method": "Extensions.loadUnpacked",
                        "params": {"path": str(sandbox / "chrome-extension")}}))
    answer = json.loads(ws.recv())
    ws.close()
    print("extension loaded:", answer.get("result") or answer)
    return process


def _stop(process: subprocess.Popen) -> None:
    """Stop the Chrome this script started, with its children, and nothing else."""
    if process.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True)
    else:
        process.terminate()
    try:
        process.wait(timeout=15)
    except subprocess.TimeoutExpired:
        process.kill()


def _tab_target(port: int, tab_id: int | None, fragment: str) -> dict | None:
    for target in devtools_json(port, "/json"):  # type: ignore[union-attr]
        if target.get("type") == "page" and fragment in target.get("url", ""):
            return target
    return None


def _probe_dialog(port: int, fragment: str) -> bool:
    """Whether a beforeunload dialog is pending on the page whose URL holds ``fragment``."""
    target = _tab_target(port, None, fragment)
    if not target:
        return False
    client = Cdp(target["webSocketDebuggerUrl"])
    try:
        client.send("Page.enable")
        client.drain(1.0)
        pending = [e for e in client.events if e["method"] == "Page.javascriptDialogOpening"]
        if pending:
            client.send("Page.handleJavaScriptDialog", {"accept": True}, timeout=3)
        return bool(pending)
    finally:
        client.close()


def _timed(call, limit: float):
    """Run ``call`` on a thread; (seconds, result, error, finished)."""
    box: dict = {}

    def target():
        try:
            box["result"] = call()
        except Exception as exc:  # the proof reports it
            box["error"] = f"{type(exc).__name__}: {str(exc)[:120]}"

    started = time.time()
    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    thread.join(limit)
    return round(time.time() - started, 1), box.get("result"), box.get("error"), not thread.is_alive()


def run_companion_child(args: argparse.Namespace) -> int:
    import asyncio
    sandbox = Path.cwd()
    from web_search_neo import browser_tools as bt, extra_actions
    from web_search_neo.chrome_bridge import get_chrome_bridge
    assert Path(bt.__file__).resolve().is_relative_to(sandbox.resolve()), "not running from the sandbox copy"

    workdir, port = Path(args.workdir), args.port
    server = serve_fixtures(args.fixture_port)
    base = f"http://127.0.0.1:{args.fixture_port}/"
    bridge = get_chrome_bridge()
    bridge.start()
    chrome = _child_launch_chrome(workdir, sandbox, port)
    failures: list[str] = []
    try:
        if not bridge.wait_connected(120.0):
            print("The sandbox companion never connected:", bridge.startup_error)
            return 4
        info = bridge.status(wait_seconds=1.0)
        print("companion connected:", json.dumps({k: v for k, v in info.items()
                                                   if "version" in k or "stale" in k or k == "connected"}))
        rows: list[dict] = []

        def trial(label: str, mode: str, keep: bool, reload_instead: bool = False, fallback_only: bool = False) -> dict:
            session_id = f"proof-{label.split()[0]}-{mode}"[:48]
            fragment = f"mode={mode}"
            bt.open_page(f"{base}index.html?mode={mode}", session_id=session_id, profile_mode="current",
                         keep_beforeunload=keep, label_tab=False, timeout_seconds=15)
            if fallback_only:  # mark the tab with an inert script: only the companion's dialog answer is left
                bridge.request("tabs.quietUnload", {"tabId": bt._sessions[session_id].current_tab_id,
                                                    "enabled": True, "source": "void 0;"}, timeout=20.0)
            bt.click(selector="#draft", session_id=session_id, trusted=True)
            bt.type_text("unsaved draft", session_id=session_id)
            if mode == "frame":
                time.sleep(0.2)
            leave = ((lambda: bt.reload_page(session_id=session_id)) if reload_instead else
                     (lambda: asyncio.run(extra_actions.browser_navigate(f"{base}next.html", session_id, 12.0))))
            # A second DevTools client sees the prompt the companion's debugger sees.
            target = _tab_target(port, None, fragment)
            watcher = Cdp(target["webSocketDebuggerUrl"]) if target else None
            if watcher:
                watcher.send("Page.enable")
            seconds, _answer, error, finished = _timed(leave, 45.0)
            tab_id = bt._sessions[session_id].current_tab_id
            tab = bridge.request("tabs.get", {"tabId": tab_id}, timeout=5.0)
            arrived = "next.html" in str(tab.get("url")) if not reload_instead else bool(finished and not error)
            dialogs: list[str] = []
            if watcher:
                watcher.drain(0.8)
                dialogs = [str(e["params"].get("type")) for e in watcher.events
                           if e["method"] == "Page.javascriptDialogOpening"]
                if dialogs:
                    watcher.send("Page.handleJavaScriptDialog", {"accept": True}, timeout=3)
                watcher.close()
            dialog = bool(dialogs)
            seconds_close, closed, close_error, close_done = _timed(lambda: bt.close_session(session_id), 45.0)
            _probe_dialog(port, fragment)  # a close that hangs on a prompt leaves it pending: answer it
            gone = False
            try:
                bridge.request("tabs.get", {"tabId": tab_id}, timeout=3.0)
            except Exception:
                gone = True
            row = {"page": mode, "run": label, "action": "reload" if reload_instead else "navigate",
                   "seconds": seconds, "arrived": arrived, "dialog": dialogs or False, "error": error,
                   "close_seconds": seconds_close, "tab_closed": gone}
            rows.append(row)
            print(json.dumps(row))
            if gone is False:
                bridge.request("tabs.remove", {"tabId": tab_id}, timeout=5.0)
            return row

        # BEFORE: keep_beforeunload=true installs nothing, which is the old behaviour.
        for mode in ("none", "eager", "timeout", "lazy-input"):
            row = trial(OLD, mode, True)
            if mode == "none" and not (row["arrived"] and row["tab_closed"]):
                failures.append("control page did not navigate/close")
            if mode != "none" and not (row["dialog"] and not row["arrived"]):
                failures.append(f"old behaviour on '{mode}' did not reproduce the prompt")
        # AFTER: the default.
        for mode in ("none", *MODES):
            row = trial(GUARD, mode, False)
            if row["dialog"] or not row["arrived"] or not row["tab_closed"] or row["error"]:
                failures.append(f"guarded '{mode}' still stopped: {row}")
        row = trial(GUARD, "eager", False, reload_instead=True)
        if row["dialog"] or not row["arrived"] or not row["tab_closed"]:
            failures.append(f"guarded reload still stopped: {row}")

        # Layer two alone: the page guard is inert, the prompt does open, the companion answers it.
        row = trial("fallback only", "eager", True, fallback_only=True)
        if not (row["arrived"] and row["tab_closed"] and "beforeunload" in (row["dialog"] or [])):
            failures.append(f"the companion did not answer a beforeunload dialog by itself: {row}")

        # A tab that was already open and loaded before the session attached to it (the Gmail case).
        tab = bridge.request("tabs.create", {"url": f"{base}index.html?mode=timeout", "group": "AI",
                                             "active": False}, timeout=60.0)
        tab_id = int(tab["id"])
        time.sleep(1.2)
        bt.attach_current_tab(tab_id, "proof-attach", label_tab=False)
        bt.click(selector="#draft", session_id="proof-attach", trusted=True)
        bt.type_text("unsaved draft", session_id="proof-attach")
        guard_state = bridge.request("cdp.send", {"tabId": tab_id, "method": "Runtime.evaluate",
                                                  "params": {"expression": "typeof window.__wsnQuietUnload",
                                                             "returnByValue": True}}, timeout=10.0)
        bt.close_session("proof-attach")  # hands the tab back: the page gets its own prompt back
        time.sleep(0.5)
        back_state = bridge.request("cdp.send", {"tabId": tab_id, "method": "Runtime.evaluate",
                                                 "params": {"expression": "typeof window.__wsnQuietUnload",
                                                            "returnByValue": True}}, timeout=10.0)
        attach = {"guard_while_attached": guard_state["result"]["value"],
                  "after_hand_back": back_state["result"]["value"]}
        print("attach/hand-back:", attach)
        if attach != {"guard_while_attached": "object", "after_hand_back": "undefined"}:
            failures.append(f"attached tab was not guarded and restored: {attach}")
        # The tab is the user's again, so closing it asks the page - which still has its handler.
        target = _tab_target(port, None, "mode=timeout")
        watcher = Cdp(target["webSocketDebuggerUrl"]) if target else None
        if watcher:
            watcher.send("Page.enable")
        _timed(lambda: bridge.request("tabs.remove", {"tabId": tab_id}, timeout=6.0), 8.0)
        prompts = []
        if watcher:
            watcher.drain(0.8)
            prompts = [e["params"].get("type") for e in watcher.events if e["method"] == "Page.javascriptDialogOpening"]
            if prompts:
                watcher.send("Page.handleJavaScriptDialog", {"accept": True}, timeout=3)
            watcher.close()
        print("handed-back tab asks again when closed:", bool(prompts))
        if not prompts:
            failures.append("a tab handed back did not get the page's own prompt back")
    finally:
        try:
            bridge.stop_daemon("proof finished")
        except Exception:
            pass
        _stop(chrome)
        server.shutdown()
    print("RESULT:", "PASS" if not failures else "FAIL")
    for failure in failures:
        print(" -", failure)
    return 0 if not failures else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("cdp", "companion", "_companion_child"))
    parser.add_argument("--port", type=int, default=9477, help="DevTools port of the throwaway Chrome")
    parser.add_argument("--fixture-port", type=int, default=9479)
    parser.add_argument("--workdir", default="D:/AI/work/wsn_test_profile")
    args = parser.parse_args()
    return {"cdp": run_cdp, "companion": run_companion, "_companion_child": run_companion_child}[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
