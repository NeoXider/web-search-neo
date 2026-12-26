"""A burst of persistent sessions should share one console-free watcher."""
from concurrent.futures import ThreadPoolExecutor
import os
import time

from web_search_neo import owned_parking as p
from web_search_neo.sessions import parking


def test_concurrent_sessions_share_a_worker_and_replace_it_on_death(tmp_path, monkeypatch):
    monkeypatch.setenv("WEB_SEARCH_NEO_PARKED_SESSIONS_FILE", str(tmp_path / "test.json"))
    started = []

    def spawn():
        pid = len(started) + 1
        started.append(pid)
        return dict(watchdog_pid=pid, watchdog_started=str(pid), watchdog_group=str(pid))

    monkeypatch.setattr(p, "_spawn_watchdog", spawn)
    monkeypatch.setattr(p.process_probe, "same_process", lambda pid, stamp: stamp == str(pid))
    names = [f"session-{n}" for n in range(20)]
    for name in names:
        p.write(name, dict(token=name, state="parked"))
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(p.ensure_watchdog, names, names))
    assert started == [1]
    assert {row["watchdog_pid"] for row in p.records()} == {1}
    monkeypatch.setattr(p.process_probe, "same_process", lambda pid, stamp: False)
    p.ensure_watchdog(names[0], "stale")
    assert started == [1]
    p.ensure_watchdog(names[0], names[0])
    assert started == [1, 2]
    assert {row["watchdog_pid"] for row in p.records()} == {2}
    assert p.watch_all("1") == 0


def test_real_watchdog_quits_only_after_last_session(tmp_path, monkeypatch):
    monkeypatch.setenv("WEB_SEARCH_NEO_PARKED_SESSIONS_FILE", str(tmp_path / "test.json"))
    for name, ttl in (("short", 60), ("long", 3600)):
        monkeypatch.setenv("WEB_SEARCH_NEO_PARKED_SESSION_TTL", str(ttl))
        p.write(name, dict(token=name, state="live", owner_pid=os.getpid()))
        p.ensure_watchdog(name, name)
    short, long = p.read("short"), p.read("long")
    pid = short["watchdog_pid"]
    assert long["watchdog_pid"] == pid
    assert parking.record_ttl(short) == 60 and parking.record_ttl(long) == 3600
    p.forget("short")
    time.sleep(p.POLL_SECONDS + 1)
    assert p.process_probe.same_process(pid, long["watchdog_started"])
    p.forget("long")
    deadline = time.monotonic() + 15
    while p.process_probe.process_alive(pid) and time.monotonic() < deadline:
        time.sleep(0.2)
    assert not p.process_probe.process_alive(pid)
