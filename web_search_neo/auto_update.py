"""Background auto-update for the MCP server and the Chrome companion.

A long-lived MCP worker or bridge daemon checks its own editable checkout for
upstream commits. When the checkout is clean, fast-forwardable and nobody is
driving a tab, it launches the existing detached ``--update`` flow, which pulls
the checkout, replaces the bridge daemon and reloads the Chrome companion. The
MCP worker then notices that ``HEAD`` moved and exits with ``WORKER_RESTART_CODE``
so its supervisor can start a fresh worker without dropping the client session.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
import json
import os
import subprocess
import sys
import threading
import time
from typing import Any

from web_search_neo import companion_update
from web_search_neo.sessions.file_lock import atomic_write_text, exclusive


ENABLED_ENV = "WEB_SEARCH_NEO_AUTO_UPDATE"
INTERVAL_ENV = "WEB_SEARCH_NEO_AUTO_UPDATE_INTERVAL"
INITIAL_ENV = "WEB_SEARCH_NEO_AUTO_UPDATE_INITIAL"
STATE_ENV = "WEB_SEARCH_NEO_AUTO_UPDATE_STATE"
LOG_ENV = "WEB_SEARCH_NEO_AUTO_UPDATE_LOG"
WAIT_ENV = "WEB_SEARCH_NEO_AUTO_UPDATE_WAIT"
WORKER_ENV = "WEB_SEARCH_NEO_MCP_WORKER"

DEFAULT_INTERVAL_SECONDS = 300.0
DEFAULT_INITIAL_DELAY_SECONDS = 15.0
DEFAULT_UPDATE_WAIT_SECONDS = 120.0
MIN_LAUNCH_GAP_SECONDS = 120.0
WORKER_RESTART_CODE = 75

_DISABLED_VALUES = frozenset({"0", "false", "off", "no", "disabled"})

_worker_thread: threading.Thread | None = None
_worker_thread_lock = threading.Lock()


def _flag(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip().lower()


def _env_seconds(name: str, default: float, minimum: float = 0.0) -> float:
    try:
        value = float(os.environ.get(name, "").strip())
    except ValueError:
        return default
    return max(minimum, value)


def auto_update_enabled() -> bool:
    """Auto-update runs only in an explicitly enabled, non-test environment."""
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return False
    return _flag(ENABLED_ENV, "1") not in _DISABLED_VALUES


def worker_watcher_enabled() -> bool:
    if not auto_update_enabled():
        return False
    return _flag(WORKER_ENV) not in _DISABLED_VALUES | {""}


def state_path() -> Path:
    override = os.environ.get(STATE_ENV, "").strip()
    if override:
        return Path(override).expanduser()
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home())
        return base / "WebSearchNeo" / "auto_update.json"
    base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
    return base / "web-search-neo" / "auto_update.json"


def log_path() -> Path:
    override = os.environ.get(LOG_ENV, "").strip()
    if override:
        return Path(override).expanduser()
    return Path.home() / ".web-search-neo" / "auto-update.log"


def _log(message: str) -> None:
    try:
        path = log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size > 2_000_000:
            path.write_text("", encoding="utf-8")
        with path.open("a", encoding="utf-8") as handle:
            handle.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}\n")
    except OSError:
        return


def _brief(output: str, limit: int = 400) -> str:
    text = " ".join(str(output or "").split())
    return text if len(text) <= limit else text[: max(0, limit - 3)] + "..."


def _read_state(path: Path) -> dict[str, Any]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def checkout_root(package_file: str | Path | None = None) -> Path | None:
    own = str(package_file or Path(__file__).resolve().with_name("__init__.py"))
    return companion_update.package_checkout(own)


def head_commit(root: Path, runner: Callable[..., tuple[int, str]] = companion_update.run_command) -> str:
    code, output = runner(["git", "rev-parse", "HEAD"], root)
    return output.strip() if code == 0 else ""


def check_behind(
    root: Path, runner: Callable[..., tuple[int, str]] = companion_update.run_command
) -> dict[str, Any]:
    """Return whether *root* is clean and behind its upstream, without pulling."""
    code, output = runner(["git", "status", "--porcelain"], root)
    if code != 0:
        return {"available": False, "reason": "git_status_failed", "detail": _brief(output)}
    dirty = [
        line[3:] if len(line) > 3 else line
        for line in output.splitlines()
        if line.strip() and not line.startswith("??")
    ]
    if dirty:
        return {
            "available": False,
            "reason": "uncommitted_work",
            "paths": dirty[:12],
            "count": len(dirty),
            "detail": _brief(output),
        }
    code, output = runner(["git", "rev-parse", "HEAD"], root)
    if code != 0 or not output.strip():
        return {"available": False, "reason": "no_head", "detail": _brief(output)}
    head = output.strip()
    code, output = runner(["git", "rev-parse", "--abbrev-ref", "@{u}"], root)
    if code != 0 or not output.strip():
        return {"available": False, "reason": "no_upstream", "head": head, "detail": _brief(output)}
    branch = output.strip()
    code, output = runner(["git", "fetch", "--prune"], root)
    if code != 0:
        return {
            "available": False,
            "reason": "fetch_failed",
            "head": head,
            "branch": branch,
            "detail": _brief(output),
        }
    code, output = runner(["git", "rev-list", "--count", "HEAD..@{u}"], root)
    if code != 0 or not output.strip().isdigit():
        return {
            "available": False,
            "reason": "rev_list_failed",
            "head": head,
            "branch": branch,
            "detail": _brief(output),
        }
    behind = int(output.strip())
    if behind <= 0:
        return {"available": False, "reason": "already_current", "behind": 0, "head": head, "branch": branch}
    return {"available": True, "behind": behind, "head": head, "branch": branch}


def _capturing_spawn(holder: list[Any]) -> Callable[..., Any]:
    def spawn(command: list[str], **kwargs: Any) -> Any:
        from web_search_neo.process_probe import popen_detached

        proc = popen_detached(command, **kwargs)
        holder.append(proc)
        return proc

    return spawn


def maybe_launch_update(
    *,
    package_file: str | Path | None = None,
    source: str = "auto-update",
    claimed_tabs: int = 0,
    runner: Callable[..., tuple[int, str]] = companion_update.run_command,
    spawn: Callable[..., Any] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Check the upstream once and launch the detached update flow if behind."""
    root = checkout_root(package_file)
    if root is None:
        return {"launched": False, "reason": "not_a_checkout"}
    state = state_path()
    try:
        with exclusive(state, 0.25):
            saved = _read_state(state)
            current = float(now if now is not None else time.time())
            last_launch = saved.get("last_launch_at")
            try:
                last_launch_value = float(last_launch) if last_launch is not None else 0.0
            except (TypeError, ValueError):
                last_launch_value = 0.0
            if last_launch_value and current - last_launch_value < MIN_LAUNCH_GAP_SECONDS:
                return {"launched": False, "reason": "throttled", "last_launch_at": last_launch_value}
            check = check_behind(root, runner)
            saved["last_check_at"] = current
            saved["last_result"] = check.get("reason", "")
            if check.get("head"):
                saved["last_head"] = check["head"]
            if not check.get("available"):
                atomic_write_text(state, json.dumps(saved, indent=2, sort_keys=True))
                return {"launched": False, **check}
            result = companion_update.start_detached_update(
                claimed_tabs=claimed_tabs,
                package_file=package_file,
                spawn=spawn,
                source=source,
            )
            started = bool(result.get("started"))
            if started:
                saved["last_launch_at"] = current
                saved["last_result"] = f"launched behind={check.get('behind')}"
            atomic_write_text(state, json.dumps(saved, indent=2, sort_keys=True))
            return {"launched": started, "check": check, **result}
    except (TimeoutError, OSError) as exc:
        return {"launched": False, "reason": "state_busy", "detail": str(exc)}


def worker_tick(
    *,
    known_head: str,
    runner: Callable[..., tuple[int, str]] = companion_update.run_command,
    root: Path | None = None,
    idle: bool = True,
    sessions: int = 0,
) -> dict[str, Any]:
    """One cheap HEAD check for the MCP worker; never touches the network."""
    root = root or checkout_root()
    if root is None:
        return {"action": "none", "head": known_head, "reason": "not_a_checkout"}
    head = head_commit(root, runner)
    if not known_head:
        return {"action": "none", "head": head or known_head}
    if head and head != known_head:
        if idle and sessions == 0:
            return {"action": "restart", "head": head, "previous": known_head}
        return {"action": "wait", "head": head, "previous": known_head}
    return {"action": "none", "head": head or known_head}


def daemon_tick(
    daemon: Any,
    *,
    package_file: str | Path | None = None,
    runner: Callable[..., tuple[int, str]] = companion_update.run_command,
    spawn: Callable[..., Any] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """One auto-update check inside the bridge daemon."""
    stopped = getattr(daemon, "_stopped", None)
    if stopped is not None and stopped.is_set():
        return {"launched": False, "reason": "stopped"}
    lock = getattr(daemon, "_lock", None)
    if lock is not None:
        with lock:
            claims = len(getattr(daemon, "_claims", {}) or {})
    else:
        claims = len(getattr(daemon, "_claims", {}) or {})
    if claims:
        return {"launched": False, "reason": "agent_driving_tab", "claimed_tabs": claims}
    return maybe_launch_update(
        package_file=package_file,
        source="auto-update",
        runner=runner,
        spawn=spawn,
        now=now,
    )


def _worker_idle() -> bool:
    try:
        from web_search_neo import browser_tools, macro_jobs, mcp_compat

        with browser_tools._sessions_lock:
            return (not browser_tools._sessions and not browser_tools._pending_sessions
                    and not macro_jobs.active_sessions() and not mcp_compat.active_tool_calls())
    except Exception:
        return False


def _exit_for_restart() -> None:
    try:
        sys.stdout.flush()
        sys.stderr.flush()
    except Exception:
        pass
    os._exit(WORKER_RESTART_CODE)


def _worker_loop(root: Path) -> None:
    interval = _env_seconds(INTERVAL_ENV, DEFAULT_INTERVAL_SECONDS, 0.5)
    initial = _env_seconds(INITIAL_ENV, DEFAULT_INITIAL_DELAY_SECONDS, 0.0)
    if initial:
        time.sleep(initial)
    known_head = head_commit(root)
    while True:
        try:
            if not _worker_idle():
                time.sleep(min(5.0, interval))
                continue
            tick = worker_tick(known_head=known_head, root=root)
            if not known_head and tick.get("head"):
                known_head = str(tick["head"])
            if tick["action"] == "restart":
                if _worker_idle():
                    _exit_for_restart()
                time.sleep(min(2.0, interval))
                continue
            holder: list[Any] = []
            result = maybe_launch_update(spawn=_capturing_spawn(holder))
            if holder:
                proc = holder[0]
                wait_seconds = _env_seconds(WAIT_ENV, DEFAULT_UPDATE_WAIT_SECONDS, 1.0)
                try:
                    code = proc.wait(timeout=wait_seconds)
                    _log(f"worker: detached update finished with exit code {code}")
                except subprocess.TimeoutExpired:
                    _log("worker: detached update still running after wait timeout")
                after = head_commit(root)
                if after and known_head and after != known_head:
                    tick = worker_tick(known_head=known_head, root=root, idle=_worker_idle(), sessions=0)
                    if tick["action"] == "restart":
                        _exit_for_restart()
                    continue
            else:
                _log(f"worker: auto-update check result {result.get('reason') or result.get('launched')}")
        except Exception as exc:
            _log(f"worker: auto-update error {exc!r}")
        time.sleep(interval)


def start_worker_watcher(version: str = "") -> threading.Thread | None:
    """Start the worker auto-update watcher once; no-op outside a supervised worker."""
    global _worker_thread
    if not worker_watcher_enabled():
        return None
    root = checkout_root()
    if root is None:
        return None
    with _worker_thread_lock:
        if _worker_thread is not None and _worker_thread.is_alive():
            return _worker_thread
        _log(f"worker: auto-update watcher started for {version or 'unknown'}")
        _worker_thread = threading.Thread(
            target=_worker_loop,
            args=(root,),
            name="web-search-neo-auto-update",
            daemon=True,
        )
        _worker_thread.start()
        return _worker_thread


def _daemon_loop(daemon: Any, root: Path) -> None:
    interval = _env_seconds(INTERVAL_ENV, DEFAULT_INTERVAL_SECONDS, 0.5)
    initial = _env_seconds(INITIAL_ENV, DEFAULT_INITIAL_DELAY_SECONDS, 0.0)
    stopped = getattr(daemon, "_stopped", None)
    if initial:
        if stopped is not None and stopped.wait(initial):
            return
        elif stopped is None:
            time.sleep(initial)
    while True:
        if stopped is not None and stopped.is_set():
            return
        try:
            result = daemon_tick(daemon)
            if result.get("launched"):
                _log(f"daemon: launched detached update behind={result.get('check', {}).get('behind')}")
        except Exception as exc:
            _log(f"daemon: auto-update error {exc!r}")
        if stopped is not None:
            if stopped.wait(interval):
                return
        else:
            time.sleep(interval)


def start_daemon_watcher(daemon: Any) -> threading.Thread | None:
    """Start the bridge daemon's auto-update watcher; disabled in tests or by env."""
    if not auto_update_enabled():
        return None
    root = checkout_root()
    if root is None:
        return None
    thread = threading.Thread(
        target=_daemon_loop,
        args=(daemon, root),
        name="web-search-neo-daemon-auto-update",
        daemon=True,
    )
    thread.start()
    return thread
