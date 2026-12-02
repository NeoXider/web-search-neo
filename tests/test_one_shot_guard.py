"""One-shot guard tests: all effects are local temporary SQLite operations."""
from __future__ import annotations

import hashlib
import json
import multiprocessing
import threading
from concurrent.futures import ThreadPoolExecutor
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from queue import Empty

from web_search_neo.one_shot_guard import (
    ConflictError,
    OneShotGuard,
    StorageError,
    ValidationError,
    canonical_intent,
    intent_digest,
)


NOW = datetime(2030, 1, 1, tzinfo=timezone.utc)


def sample(**changes):
    value = {
        "version": 1,
        "lesson_id": "lesson-471",
        "recipient_id": "recipient-239",
        "platform": "example",
        "account": "account-1",
        "peer": "peer-1",
        "text": "Привет, ё!\r\nSecond line\n" + "e\u0301",
        "mode": "immediate",
        "due_utc": "2029-12-31T23:59:59Z",
        "zone": "Europe/Moscow",
        "revision": "r1",
        "adapter_version": "v1",
    }
    value.update(changes)
    return value


def _plan_claim(conn, intent, digest):
    cursor = conn.execute(
        "UPDATE plans SET status='dispatching' WHERE lesson=? AND recipient=? "
        "AND payload_digest=? AND status='planned'",
        (intent["lesson_id"], intent["recipient_id"], digest),
    )
    return cursor.rowcount


def _race_worker(path, intent, operation, token, start, results, with_plan):
    try:
        guard = OneShotGuard(path, plan_claim=_plan_claim if with_plan else None,
                             busy_timeout_ms=15000)
        start.wait(timeout=20)
        if operation == "prepare":
            guard.prepare(intent, ttl_seconds=3600)
        else:
            guard.commit(intent, token)
        results.put("ok")
    except ConflictError:
        results.put("conflict")
    except BaseException as exc:
        results.put("error:" + type(exc).__name__ + ":" + str(exc))


def _crash_after_commit(path, intent, token):
    guard = OneShotGuard(path, plan_claim=_plan_claim)
    guard.commit(intent, token)
    # A hard process exit intentionally discards the permit before finish.
    os._exit(0)


class OneShotGuardTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = str(Path(self.temp.name) / "guard.sqlite")
        self.now = NOW

    def clock(self):
        return self.now

    def guard(self, *, hook=None):
        return OneShotGuard(self.path, plan_claim=hook, clock=self.clock)

    def add_plan(self, intent):
        with closing(sqlite3.connect(self.path)) as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS plans "
                         "(lesson TEXT, recipient TEXT, payload_digest TEXT, status TEXT)")
            conn.execute("INSERT INTO plans VALUES (?, ?, ?, 'planned')",
                         (intent["lesson_id"], intent["recipient_id"], intent_digest(intent)))
            conn.commit()

    def plan_status(self):
        with closing(sqlite3.connect(self.path)) as conn:
            return conn.execute("SELECT status FROM plans").fetchone()[0]

    def test_canonical_exact_unicode_newlines_and_hash(self):
        intent = sample()
        expected = (
            '{"account":"account-1","adapter_version":"v1",'
            '"due_utc":"2029-12-31T23:59:59Z","lesson_id":"lesson-471",'
            '"mode":"immediate","peer":"peer-1","platform":"example",'
            '"recipient_id":"recipient-239","revision":"r1",'
            '"text":"Привет, ё!\\r\\nSecond line\\ne\u0301",'
            '"version":1,"zone":"Europe/Moscow"}'
        ).encode("utf-8")
        self.assertEqual(canonical_intent(intent), expected)
        self.assertEqual(intent_digest(intent), hashlib.sha256(expected).hexdigest())
        self.assertEqual(json.loads(expected)["text"].encode("utf-8"),
                         intent["text"].encode("utf-8"))
        self.assertNotEqual(intent_digest(sample(text="é")), intent_digest(sample(text="e\u0301")))
        self.assertNotEqual(intent_digest(sample(text="a\nb")), intent_digest(sample(text="a\r\nb")))
        self.assertNotEqual(intent_digest(sample(text=" a ")), intent_digest(sample(text="a")))

    def test_invalid_schema_is_validation_not_conflict(self):
        cases = [
            None, [], {}, sample(version=True), sample(version=2),
            sample(text=7), sample(text="bad\ud800"), sample(lesson_id=""),
            sample(mode="IMMEDIATE"), sample(due_utc="2030-01-01T00:00:00+00:00"),
            sample(due_utc="2030-02-30T00:00:00Z"), sample(zone="../secret"),
            {**sample(), "extra": "unexpected"},
        ]
        for value in cases:
            with self.subTest(value=repr(value)):
                with self.assertRaises(ValidationError):
                    canonical_intent(value)
        guard = self.guard()
        for ttl in (0, -1, 86401, True, 1.0):
            with self.subTest(ttl=ttl), self.assertRaises(ValidationError):
                guard.prepare(sample(), ttl_seconds=ttl)
        with self.assertRaises(ValidationError):
            OneShotGuard(":memory:")
        with self.assertRaises(ValidationError):
            OneShotGuard("relative.db")
        with self.assertRaises(ConflictError):
            guard.status(sample())
        with self.assertRaises(ConflictError):
            guard.commit(sample(), "x" * 43)
        with self.assertRaises(ValidationError):
            guard.commit(sample(), "malformed")

    def test_every_field_is_bound_including_identity_account_and_version(self):
        intent = sample(due_utc="2031-01-01T00:00:00Z")
        guard = self.guard()
        prepared = guard.prepare(intent, ttl_seconds=60)
        alternatives = {
            "lesson_id": "other-lesson", "recipient_id": "other-recipient",
            "platform": "different", "account": "different", "peer": "different",
            "text": intent["text"] + "!", "mode": "scheduled",
            "due_utc": "2031-01-01T00:00:00.000000Z", "zone": "Asia/Tokyo",
            "revision": "r2", "adapter_version": "v2",
        }
        for key, replacement in alternatives.items():
            changed = {**intent, key: replacement}
            with self.subTest(field=key), self.assertRaises(ConflictError):
                guard.commit(changed, prepared.token)
            self.assertEqual(guard.status(intent).status, "prepared")
        with self.assertRaises(ValidationError):
            guard.commit({**intent, "version": 2}, prepared.token)
        permit = guard.commit(intent, prepared.token)
        self.assertEqual(permit.intent, intent)

    def test_token_digest_only_and_immutable_dispatch_snapshot(self):
        intent = sample()
        guard = self.guard()
        prepared = guard.prepare(intent, ttl_seconds=60)
        self.assertNotIn(prepared.token, repr(prepared))
        permit = guard.commit(intent, prepared.token)
        self.assertNotIn(permit.completion_token, repr(permit))
        self.assertNotIn(intent["text"], repr(permit))
        original = intent["text"]
        intent["text"] = "modified after commit"
        self.assertEqual(permit.intent["text"], original)
        with self.assertRaises(TypeError):
            permit.intent["text"] = "modified"
        with closing(sqlite3.connect(self.path)) as conn:
            row = conn.execute("SELECT token_hash, completion_hash FROM one_shot_guard_intents").fetchone()
        self.assertIsNone(row[0])
        self.assertEqual(row[1], hashlib.sha256(permit.completion_token.encode("ascii")).hexdigest())
        raw = Path(self.path).read_bytes()
        self.assertNotIn(original.encode("utf-8"), raw)
        self.assertNotIn(prepared.token.encode("ascii"), raw)
        self.assertNotIn(permit.completion_token.encode("ascii"), raw)

    def test_duplicates_changed_data_cancel_and_replay_are_not_rearmed(self):
        intent = sample()
        guard = self.guard()
        prepared = guard.prepare(intent, ttl_seconds=60)
        for other in (intent, {**intent, "text": "changed"}, {**intent, "account": "other"}):
            with self.assertRaises(ConflictError):
                guard.prepare(other, ttl_seconds=60)
        with self.assertRaises(ConflictError):
            guard.commit(intent, "x" * 43)
        guard.reconcile(intent, resolution="cancelled", confirmed=True)
        self.assertEqual(guard.status(intent).status, "cancelled")
        with self.assertRaises(ConflictError):
            guard.commit(intent, prepared.token)
        with self.assertRaises(ConflictError):
            guard.prepare(intent, ttl_seconds=60)

    def test_immediate_past_due_accepts_until_approval_expiry(self):
        intent = sample(due_utc="2001-01-01T00:00:00Z")
        guard = self.guard()
        prepared = guard.prepare(intent, ttl_seconds=10)
        self.now += timedelta(seconds=9, microseconds=999999)
        self.assertEqual(guard.status(intent).status, "prepared")
        permit = guard.commit(intent, prepared.token)
        guard.finish(permit, outcome="sent", confirmed=True)
        self.assertEqual(guard.status(intent).status, "sent")

        other = sample(lesson_id="other", due_utc="2001-01-01T00:00:00Z")
        prepared = guard.prepare(other, ttl_seconds=10)
        self.now += timedelta(seconds=10)
        self.assertEqual(guard.status(other).status, "expired")
        with self.assertRaises(ConflictError):
            guard.commit(other, prepared.token)
        with self.assertRaises(ConflictError):
            guard.prepare(other, ttl_seconds=10)

    def test_scheduled_due_and_ttl_are_independent_strict_deadlines(self):
        intent = sample(mode="scheduled", due_utc="2030-01-01T00:00:10Z")
        guard = self.guard()
        prepared = guard.prepare(intent, ttl_seconds=60)
        self.now += timedelta(seconds=10)
        self.assertEqual(guard.status(intent).status, "expired")
        with self.assertRaises(ConflictError):
            guard.commit(intent, prepared.token)
        with self.assertRaises(ConflictError):
            guard.prepare(sample(mode="scheduled"), ttl_seconds=60)
        other = sample(lesson_id="ttl", mode="scheduled", due_utc="2031-01-01T00:00:00Z")
        prepared = guard.prepare(other, ttl_seconds=1)
        self.now += timedelta(seconds=1)
        with self.assertRaises(ConflictError):
            guard.commit(other, prepared.token)

    def test_finish_requires_confirmation_and_reconcile_is_manual(self):
        intent = sample()
        guard = self.guard()
        prepared = guard.prepare(intent, ttl_seconds=60)
        permit = guard.commit(intent, prepared.token)
        with self.assertRaises(ValidationError):
            guard.finish(permit, outcome="sent")
        with self.assertRaises(ValidationError):
            guard.finish(permit, outcome="sent", confirmed=1)
        with self.assertRaises(ConflictError):
            guard.finish(permit, outcome="scheduled", confirmed=True)
        guard.finish(permit, outcome="uncertain")
        self.assertEqual(guard.status(intent).status, "uncertain")
        with self.assertRaises(ConflictError):
            guard.commit(intent, prepared.token)
        with self.assertRaises(ConflictError):
            guard.finish(permit, outcome="sent", confirmed=True)
        with self.assertRaises(ValidationError):
            guard.reconcile(intent, resolution="sent", confirmed=False)
        guard.reconcile(intent, resolution="sent", confirmed=True)
        self.assertEqual(guard.status(intent).status, "sent")
        with self.assertRaises(ConflictError):
            guard.reconcile(intent, resolution="not_sent", confirmed=True)

    def test_scheduled_finish_and_direct_reconcile_not_sent(self):
        guard = self.guard()
        scheduled = sample(mode="scheduled", due_utc="2031-01-01T00:00:00Z")
        p = guard.prepare(scheduled, ttl_seconds=60)
        permit = guard.commit(scheduled, p.token)
        with self.assertRaises(ConflictError):
            guard.finish(permit, outcome="sent", confirmed=True)
        guard.finish(permit, outcome="scheduled", confirmed=True)
        self.assertEqual(guard.status(scheduled).status, "scheduled")
        other = sample(lesson_id="next")
        p = guard.prepare(other, ttl_seconds=60)
        guard.commit(other, p.token)
        guard.reconcile(other, resolution="not_sent", confirmed=True)
        self.assertEqual(guard.status(other).status, "not_sent")
        with self.assertRaises(ConflictError):
            guard.prepare(other, ttl_seconds=60)

    def test_hook_errors_and_bad_rowcounts_roll_back_both_tables(self):
        intent = sample()
        self.add_plan(intent)
        def no_op(conn, payload, digest):
            return None
        guard = self.guard(hook=no_op)
        prepared = guard.prepare(intent, ttl_seconds=60)
        with self.assertRaises(ConflictError):
            guard.commit(intent, prepared.token)
        self.assertEqual(guard.status(intent).status, "prepared")
        self.assertEqual(self.plan_status(), "planned")

        for value in (None, True, 0, 2):
            def bad(conn, payload, digest, result=value):
                conn.execute("UPDATE plans SET status='dispatching' WHERE lesson=?",
                             (payload["lesson_id"],))
                return result
            with self.subTest(rowcount=value):
                bad_guard = self.guard(hook=bad)
                with self.assertRaises(ConflictError):
                    bad_guard.commit(intent, prepared.token)
                self.assertEqual(bad_guard.status(intent).status, "prepared")
                self.assertEqual(self.plan_status(), "planned")

        def raises(conn, payload, digest):
            conn.execute("UPDATE plans SET status='dispatching'")
            raise RuntimeError("failed during plan update")
        with self.assertRaises(RuntimeError):
            self.guard(hook=raises).commit(intent, prepared.token)
        self.assertEqual(self.plan_status(), "planned")
        guard = self.guard(hook=_plan_claim)
        guard.commit(intent, prepared.token)
        self.assertEqual(self.plan_status(), "dispatching")
        self.assertEqual(guard.status(intent).status, "dispatching")

    def test_plan_callback_transaction_control_is_denied_and_required(self):
        intent = sample()
        self.add_plan(intent)
        def bad(conn, payload, digest):
            conn.execute("UPDATE plans SET status='dispatching'")
            conn.execute("COMMIT")
            return 1
        guard = self.guard(hook=bad)
        prepared = guard.prepare(intent, ttl_seconds=60)
        with self.assertRaises(StorageError):
            guard.commit(intent, prepared.token)
        self.assertEqual(self.plan_status(), "planned")
        self.assertEqual(guard.status(intent).status, "prepared")
        with self.assertRaises(StorageError):
            self.guard()  # cannot accidentally bypass configured plan CAS

    def test_expiry_inside_hook_rolls_back_plan_guard_and_audit(self):
        intent = sample()
        self.add_plan(intent)
        with closing(sqlite3.connect(self.path)) as conn:
            conn.execute("CREATE TABLE audit (plan_key TEXT, event TEXT, at_utc TEXT, details TEXT)")
            conn.commit()
        def slow(conn, payload, digest):
            count = _plan_claim(conn, payload, digest)
            conn.execute("INSERT INTO main.audit VALUES (?, ?, ?, ?)",
                         (payload["lesson_id"], "guard_claim", "2030-01-01T00:00:00Z", digest))
            self.now += timedelta(seconds=10)
            return count
        guard = self.guard(hook=slow)
        prepared = guard.prepare(intent, ttl_seconds=10)
        with self.assertRaises(ConflictError):
            guard.commit(intent, prepared.token)
        self.assertEqual(self.plan_status(), "planned")
        self.assertEqual(guard.status(intent).status, "expired")
        with closing(sqlite3.connect(self.path)) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM audit").fetchone()[0], 0)

    def test_audit_insert_is_atomic_and_other_insert_targets_denied(self):
        intent = sample()
        self.add_plan(intent)
        with closing(sqlite3.connect(self.path)) as conn:
            conn.execute("CREATE TABLE audit (plan_key TEXT, event TEXT, at_utc TEXT, details TEXT)")
            conn.execute("CREATE TABLE unrelated (item TEXT)")
            conn.commit()

        def audit_claim(conn, payload, digest):
            count = _plan_claim(conn, payload, digest)
            conn.execute("INSERT INTO main.audit VALUES (?, ?, ?, ?)",
                         (payload["lesson_id"], "guard_claim", "2030-01-01T00:00:00Z",
                          json.dumps({"payload_sha256": digest})))
            return count

        guard = self.guard(hook=audit_claim)
        prepared = guard.prepare(intent, ttl_seconds=60)
        for target in ("unrelated", "plans", "one_shot_guard_meta"):
            def bad(conn, payload, digest, table=target):
                audit_claim(conn, payload, digest)
                statements = {
                    "unrelated": "INSERT INTO main.unrelated VALUES ('x')",
                    "plans": "INSERT INTO main.plans VALUES ('x', 'x', 'x', 'planned')",
                    "one_shot_guard_meta": "INSERT INTO main.one_shot_guard_meta VALUES (2, 1, 1)",
                }
                conn.execute(statements[table])
                return 1
            with self.subTest(target=target), self.assertRaises(StorageError):
                self.guard(hook=bad).commit(intent, prepared.token)
            self.assertEqual(self.plan_status(), "planned")
            self.assertEqual(guard.status(intent).status, "prepared")
            with closing(sqlite3.connect(self.path)) as conn:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM audit").fetchone()[0], 0)

        def wrong_count(conn, payload, digest):
            audit_claim(conn, payload, digest)
            return 0
        with self.assertRaises(ConflictError):
            self.guard(hook=wrong_count).commit(intent, prepared.token)
        self.assertEqual(self.plan_status(), "planned")
        self.assertEqual(guard.status(intent).status, "prepared")
        with closing(sqlite3.connect(self.path)) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM audit").fetchone()[0], 0)

        guard.commit(intent, prepared.token)
        self.assertEqual(self.plan_status(), "dispatching")
        self.assertEqual(guard.status(intent).status, "dispatching")
        with closing(sqlite3.connect(self.path)) as conn:
            rows = conn.execute("SELECT plan_key, event, details FROM audit").fetchall()
        self.assertEqual(rows, [(intent["lesson_id"], "guard_claim",
                                 json.dumps({"payload_sha256": intent_digest(intent)}))])

    def test_expiry_during_commit_does_not_release_permit(self):
        intent = sample()
        ticks = [NOW]
        def clock():
            return ticks[0]
        guard = OneShotGuard(self.path, clock=clock)
        prepared = guard.prepare(intent, ttl_seconds=10)
        calls = [0]
        def ticks_during_commit():
            calls[0] += 1
            return NOW + timedelta(seconds=10 if calls[0] >= 3 else 0)
        guard._clock = ticks_during_commit
        with self.assertRaises(ConflictError):
            guard.commit(intent, prepared.token)
        self.assertEqual(guard.status(intent).status, "dispatching")
        guard.reconcile(intent, resolution="not_sent", confirmed=True)
        self.assertEqual(guard.status(intent).status, "not_sent")

    def _race(self, operation, intent, token=None, with_plan=False):
        context = multiprocessing.get_context("spawn")
        participants = 4
        barrier = context.Barrier(participants)
        queue = context.Queue()
        processes = [context.Process(target=_race_worker,
                                     args=(self.path, intent, operation, token, barrier, queue, with_plan))
                     for _ in range(participants)]
        for process in processes:
            process.start()
        try:
            for process in processes:
                process.join(30)
                self.assertFalse(process.is_alive(), "race process hung")
                self.assertEqual(process.exitcode, 0)
            results = []
            for _ in processes:
                try:
                    results.append(queue.get(timeout=5))
                except Empty:
                    self.fail("race worker returned no result")
            self.assertEqual(results.count("ok"), 1, results)
            self.assertEqual(results.count("conflict"), participants - 1, results)
        finally:
            for process in processes:
                if process.is_alive():
                    process.terminate()
                    process.join(5)
            queue.close()
            queue.join_thread()

    def test_multiple_threads_race_prepare_and_commit(self):
        intent = sample()
        guard = self.guard()
        barrier = threading.Barrier(4)

        def prepare():
            barrier.wait(timeout=10)
            try:
                return guard.prepare(intent, ttl_seconds=60).token
            except ConflictError:
                return None

        with ThreadPoolExecutor(max_workers=4) as executor:
            tokens = list(executor.map(lambda _: prepare(), range(4)))
        winners = [token for token in tokens if token is not None]
        self.assertEqual(len(winners), 1)
        barrier = threading.Barrier(4)

        def commit():
            barrier.wait(timeout=10)
            try:
                guard.commit(intent, winners[0])
                return True
            except ConflictError:
                return False

        with ThreadPoolExecutor(max_workers=4) as executor:
            outcomes = list(executor.map(lambda _: commit(), range(4)))
        self.assertEqual(outcomes.count(True), 1)
        self.assertEqual(outcomes.count(False), 3)
        self.assertEqual(guard.status(intent).status, "dispatching")

    def test_multiple_processes_race_prepare(self):
        # Immediate mode deliberately accepts its already-past due timestamp.
        intent = sample()
        OneShotGuard(self.path)
        self._race("prepare", intent)
        self.assertEqual(OneShotGuard(self.path).status(intent).status, "prepared")

    def test_multiple_processes_race_commit_and_plan_cas(self):
        intent = sample()
        self.add_plan(intent)
        guard = OneShotGuard(self.path, plan_claim=_plan_claim)
        prepared = guard.prepare(intent, ttl_seconds=3600)
        self._race("commit", intent, prepared.token, with_plan=True)
        self.assertEqual(guard.status(intent).status, "dispatching")
        self.assertEqual(self.plan_status(), "dispatching")
        with self.assertRaises(ConflictError):
            guard.commit(intent, prepared.token)

    def test_process_loss_after_commit_requires_reconcile(self):
        intent = sample()
        self.add_plan(intent)
        guard = OneShotGuard(self.path, plan_claim=_plan_claim)
        prepared = guard.prepare(intent, ttl_seconds=3600)
        process = multiprocessing.get_context("spawn").Process(
            target=_crash_after_commit, args=(self.path, intent, prepared.token))
        process.start()
        process.join(30)
        try:
            self.assertFalse(process.is_alive(), "crash worker hung")
            self.assertEqual(process.exitcode, 0)
            restarted = OneShotGuard(self.path, plan_claim=_plan_claim)
            self.assertEqual(restarted.status(intent).status, "dispatching")
            self.assertEqual(self.plan_status(), "dispatching")
            with self.assertRaises(ConflictError):
                restarted.commit(intent, prepared.token)
            restarted.reconcile(intent, resolution="not_sent", confirmed=True)
            self.assertEqual(restarted.status(intent).status, "not_sent")
        finally:
            if process.is_alive():
                process.terminate()
                process.join(5)


if __name__ == "__main__":
    unittest.main()
