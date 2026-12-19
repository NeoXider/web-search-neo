"""Optional, local one-shot dispatch guard; this module performs no external action.

Trust boundary and integration contract
---------------------------------------
Construct :class:`OneShotGuard` on the server with an administrator-selected,
absolute SQLite file path. Never expose the constructor, path, ``plan_claim``,
clock, finish, or reconcile as arbitrary untrusted client parameters. The
administrator must protect the database, its directory, backups and clock.
All cooperating processes must use the *same* SQLite database on a filesystem
that correctly implements SQLite locks and durable sync. Copying/restoring an
old database, tampering, bypassing this module, other clients, and raw browser
or network actions are outside its protection. ``prepare`` does not obtain or
verify human approval; trusted integration must review and approve the exact
intent before calling it, and must not expose token issuance to untrusted clients.

If an application has a ``plans`` table it MUST install a trusted server-side
``plan_claim`` callback at construction. It is called with the very same SQLite
connection inside the guard's BEGIN IMMEDIATE transaction, after validation and
before the guard transitions to dispatching. It must validate the plan and CAS
its status from planned to dispatching, returning the UPDATE's integer rowcount
(exactly 1); any other return or exception rolls back both tables. This check
does not prove the SQL semantics: the server must trust and review the callback.
It must do only local SQL, no network or other side effects, and may not control
the transaction. INSERT is allowed only into main.audit; its entries, the plan
CAS and the guard update are part of the same transaction. The trusted callback
must never persist or log message text; its audit data should contain hashes
and non-sensitive metadata only. The SQL authorizer cannot inspect bound values.
Callback failure rolls back all of them;
without a callback the guard does not claim or protect any external table.
The store binds the presence/absence of the callback on first initialization;
opening it with the other configuration fails closed. It cannot verify the
semantics or identity of the callback: the callback is trusted code, not a
security sandbox. All processes need the same trusted configuration.

The canonical format is version 1: an object with exactly the keys in
``INTENT_FIELDS``, version as integer 1 and every other value a UTF-8 string.
JSON uses Python's sorted ASCII schema keys, no whitespace, ensure_ascii=False,
standard JSON escaping, and UTF-8; SHA-256 is over precisely those bytes.
No case, newline, whitespace, Unicode, timezone, or message normalization is
performed. The adapter is responsible for stable, globally appropriate lesson
and recipient identities: changing either creates a different identity. The
zone is an exact, syntactically checked IANA-style name, not verified against a
tz database; callers must validate the actual zone and UTC instant. For scheduled
mode, due UTC is also the strict latest commit deadline; for immediate mode it
may be in the past and only the approval TTL is a deadline. A trusted
synchronized wall clock is required. A trusted adapter MUST call commit itself,
then use the immutable intent in the returned permit for exactly one action,
never the original mutable input dict. A permit is not a standalone one-shot
dispatch API: do not accept one from a client or use it again for another action.
This module neither authenticates an arbitrary permit for dispatch nor prevents
adapter code from reusing one. The completion token only authorizes finish.

Identity is permanently reserved on first prepare, even for expired, cancelled,
sent or manually reconciled entries. Duplicate/changed prepares always conflict;
this conservative core deliberately has no re-arm/retry API. A fresh reviewed
workflow is an integration responsibility, not a guarantee by this module.
Once dispatching is durably committed, its token is irreversibly consumed even
on exception or restart. Errors *before* transaction commit roll back both the
plan and guard; those do not constitute a dispatched attempt and leave the
prepared token available until its deadline. Callers must not act unless commit
returned successfully. An ambiguous SQLite commit error must be reconciled, not
retried blindly. A crash after commit leaves dispatching, which must be manually
reconciled. There is no exactly-once delivery guarantee.

Only hashes and operational metadata are stored, never message text or the
intent JSON. Unsalted hashes are not encryption: low-entropy inputs can be
guessed offline. Tokens are bearer capabilities and must never be logged.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import sys
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import MappingProxyType
from typing import Callable, Iterator, Mapping


class ValidationError(ValueError):
    """Input is malformed and does not satisfy the versioned schema."""


class ConflictError(RuntimeError):
    """The requested transition is incompatible with durable state."""


class StorageError(RuntimeError):
    """SQLite could not reliably perform the operation; do not dispatch."""


INTENT_FIELDS = frozenset({
    "version", "lesson_id", "recipient_id", "platform", "account", "peer",
    "text", "mode", "due_utc", "zone", "revision", "adapter_version",
})
_TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{43}\Z", re.ASCII)
_DATE_RE = re.compile(
    r"([0-9]{4})-([0-9]{2})-([0-9]{2})T([0-9]{2}):([0-9]{2}):"
    r"([0-9]{2})(?:\.([0-9]{1,6}))?Z\Z", re.ASCII,
)
_ZONE_RE = re.compile(r"[A-Za-z0-9_+.-]+(?:/[A-Za-z0-9_+.-]+)*\Z", re.ASCII)
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_MAX_TTL_SECONDS = 86400
_SCHEMA_VERSION = 1


@dataclass(frozen=True)
class Prepared:
    """A newly issued bearer token; its repr intentionally hides the token."""
    token: str = field(repr=False)
    identity_digest: str
    payload_digest: str
    expires_at_utc: datetime


@dataclass(frozen=True)
class DispatchPermit:
    """Issued only after the transaction commits; no dispatch has occurred yet."""
    identity_digest: str
    payload_digest: str
    completion_token: str = field(repr=False)
    intent: Mapping[str, object] = field(repr=False, compare=False)


@dataclass(frozen=True)
class GuardStatus:
    status: str
    identity_digest: str
    payload_digest: str
    expires_at_utc: datetime


PlanClaim = Callable[[sqlite3.Connection, Mapping[str, object], str], int]


def _utc_us(value: datetime) -> int:
    delta = value - _EPOCH
    return (delta.days * 86400 + delta.seconds) * 1_000_000 + delta.microseconds


def _from_us(value: int) -> datetime:
    return _EPOCH + timedelta(microseconds=value)


def _parse_due(value: str) -> int:
    match = _DATE_RE.fullmatch(value)
    if match is None:
        raise ValidationError("due_utc must be YYYY-MM-DDTHH:MM:SS[.ffffff]Z")
    pieces = [int(part) for part in match.groups()[:6]]
    fraction = (match.group(7) or "").ljust(6, "0")
    try:
        due = datetime(*pieces, microsecond=int(fraction or "0"), tzinfo=timezone.utc)
    except ValueError as exc:
        raise ValidationError("due_utc is not a valid UTC timestamp") from exc
    return _utc_us(due)


def _snapshot(intent: Mapping[str, object]) -> tuple[dict[str, object], int]:
    if type(intent) is not dict or any(type(key) is not str for key in intent):
        raise ValidationError("intent must be a JSON object with string keys")
    # Copy once: the callback receives a read-only view of the same snapshot
    # whose digest was validated, not the caller's potentially mutable object.
    data = dict(intent)
    if set(data) != INTENT_FIELDS:
        raise ValidationError("intent must have exactly the version 1 fields")
    if type(data["version"]) is not int or data["version"] != 1:
        raise ValidationError("unsupported intent version")
    for key in INTENT_FIELDS - {"version"}:
        value = data[key]
        if type(value) is not str:
            raise ValidationError(f"{key} must be a string")
        if key != "text" and not value.strip():
            raise ValidationError(f"{key} must be nonempty")
        try:
            value.encode("utf-8", "strict")
        except UnicodeEncodeError as exc:
            raise ValidationError(f"{key} must be valid UTF-8") from exc
    if data["mode"] not in {"immediate", "scheduled"}:
        raise ValidationError("mode must be immediate or scheduled")
    zone = data["zone"]
    assert isinstance(zone, str)
    if not _ZONE_RE.fullmatch(zone) or any(p in {".", ".."} for p in zone.split("/")):
        raise ValidationError("zone must be an IANA-style name")
    due = data["due_utc"]
    assert isinstance(due, str)
    return data, _parse_due(due)


def _json_bytes(data: Mapping[str, object]) -> bytes:
    return json.dumps(dict(data), ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


def canonical_intent(intent: Mapping[str, object]) -> bytes:
    """Validate and return the exact version-1 canonical UTF-8 JSON bytes."""
    data, _ = _snapshot(intent)
    return _json_bytes(data)


def intent_digest(intent: Mapping[str, object]) -> str:
    """Return the SHA-256 hex digest of the complete canonical intent."""
    return hashlib.sha256(canonical_intent(intent)).hexdigest()


def _identity_digest(data: Mapping[str, object]) -> str:
    identity = {"version": 1, "lesson_id": data["lesson_id"],
                "recipient_id": data["recipient_id"]}
    return hashlib.sha256(b"web-search-neo/one-shot/identity/v1\0" +
                          _json_bytes(identity)).hexdigest()


def _hash_token(token: str) -> str:
    if not isinstance(token, str) or _TOKEN_RE.fullmatch(token) is None:
        raise ValidationError("invalid token format")
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def _new_token() -> str:
    return secrets.token_urlsafe(32)


def _authorizer(action: int, arg1: str | None, arg2: str | None,
                database: str | None, trigger: str | None) -> int:
    # A trusted callback may SELECT and UPDATE in main, and INSERT only into
    # main.audit. It cannot control transactions, attach or change guard tables.
    allowed = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_UPDATE,
               sqlite3.SQLITE_INSERT, sqlite3.SQLITE_FUNCTION}
    if action not in allowed or database not in {None, "main"}:
        return sqlite3.SQLITE_DENY
    if action == sqlite3.SQLITE_UPDATE and (arg1 or "").startswith("one_shot_guard_"):
        return sqlite3.SQLITE_DENY
    if action == sqlite3.SQLITE_INSERT and (database != "main" or arg1 != "audit"):
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


class OneShotGuard:
    """Administrator-configured SQLite guard, safe across threads/processes.

    Connections are per-operation. ``plan_claim`` and ``clock`` are trusted
    server configuration and are never accepted from a client per call.
    ``clock`` is injectable for tests and must return an aware datetime.
    """

    def __init__(self, db_path: str | os.PathLike[str], *,
                 plan_claim: PlanClaim | None = None,
                 clock: Callable[[], datetime] | None = None,
                 busy_timeout_ms: int = 5000) -> None:
        try:
            raw_path = os.fspath(db_path)
        except TypeError as exc:
            raise ValidationError("an administrator-selected absolute path is required") from exc
        if not isinstance(raw_path, str) or not raw_path or "\0" in raw_path:
            raise ValidationError("invalid database path")
        path = Path(raw_path)
        if not path.is_absolute() or raw_path.startswith("file:") or raw_path == ":memory:":
            raise ValidationError("an absolute persistent database path is required")
        if not path.parent.is_dir() or path.is_dir():
            raise ValidationError("database parent must exist and path must be a file")
        if plan_claim is not None and not callable(plan_claim):
            raise ValidationError("plan_claim must be trusted callable configuration")
        if clock is not None and not callable(clock):
            raise ValidationError("clock must be trusted callable configuration")
        if type(busy_timeout_ms) is not int or not 1 <= busy_timeout_ms <= 60000:
            raise ValidationError("busy_timeout_ms must be between 1 and 60000")
        self._path = str(path.resolve())
        self._plan_claim = plan_claim
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._busy_timeout_ms = busy_timeout_ms
        self._initialize()

    def _now(self) -> int:
        value = self._clock()
        if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
            raise ValidationError("clock must return a timezone-aware datetime")
        return _utc_us(value.astimezone(timezone.utc))

    def _connect(self) -> sqlite3.Connection:
        try:
            conn = sqlite3.connect(self._path, timeout=self._busy_timeout_ms / 1000,
                                   isolation_level=None)
            try:
                conn.execute(f"PRAGMA busy_timeout={self._busy_timeout_ms}")
                conn.execute("PRAGMA synchronous=FULL")
                mode = conn.execute("PRAGMA journal_mode").fetchone()[0].lower()
                if mode in {"off", "memory"}:
                    raise StorageError("SQLite durable journaling is required")
                return conn
            except BaseException:
                conn.close()
                raise
        except sqlite3.Error as exc:
            raise StorageError("cannot open durable SQLite store") from exc

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
        except sqlite3.Error as exc:
            raise StorageError("SQLite transaction failed; do not dispatch") from exc
        finally:
            conn.close()

    def _initialize(self) -> None:
        with self._transaction() as conn:
            objects = dict(conn.execute(
                "SELECT name, type FROM sqlite_master WHERE name IN "
                "('one_shot_guard_meta', 'one_shot_guard_intents')"
            ).fetchall())
            if not objects:
                conn.execute("CREATE TABLE one_shot_guard_meta "
                             "(id INTEGER PRIMARY KEY CHECK (id=1), version INTEGER NOT NULL, "
                             "claim_required INTEGER NOT NULL CHECK (claim_required IN (0,1)))")
                conn.execute("INSERT INTO one_shot_guard_meta VALUES (1, ?, ?)",
                             (_SCHEMA_VERSION, int(self._plan_claim is not None)))
                conn.execute("""CREATE TABLE one_shot_guard_intents (
                    identity_digest TEXT PRIMARY KEY NOT NULL,
                    payload_digest TEXT NOT NULL,
                    status TEXT NOT NULL CHECK (status IN
                        ('prepared','dispatching','sent','scheduled','uncertain','not_sent','cancelled')),
                    token_hash TEXT,
                    completion_hash TEXT,
                    expires_us INTEGER NOT NULL,
                    due_us INTEGER NOT NULL,
                    mode TEXT NOT NULL CHECK (mode IN ('immediate','scheduled')),
                    CHECK ((status='prepared' AND token_hash IS NOT NULL AND completion_hash IS NULL)
                        OR (status='dispatching' AND token_hash IS NULL AND completion_hash IS NOT NULL)
                        OR (status NOT IN ('prepared','dispatching') AND token_hash IS NULL AND completion_hash IS NULL))
                )""")
            else:
                if objects != {"one_shot_guard_meta": "table", "one_shot_guard_intents": "table"}:
                    raise StorageError("incomplete or incompatible guard schema")
                rows = conn.execute("SELECT id, version, claim_required FROM one_shot_guard_meta").fetchall()
                if rows != [(1, _SCHEMA_VERSION, int(self._plan_claim is not None))]:
                    raise StorageError("unsupported schema or inconsistent plan_claim configuration")
                columns = [row[1] for row in conn.execute("PRAGMA table_info(one_shot_guard_intents)")]
                if columns != ["identity_digest", "payload_digest", "status", "token_hash",
                               "completion_hash", "expires_us", "due_us", "mode"]:
                    raise StorageError("incompatible guard schema")

    def prepare(self, intent: Mapping[str, object], *, ttl_seconds: int) -> Prepared:
        data, due_us = _snapshot(intent)
        if type(ttl_seconds) is not int or not 1 <= ttl_seconds <= _MAX_TTL_SECONDS:
            raise ValidationError("ttl_seconds must be an integer between 1 and 86400")
        identity = _identity_digest(data)
        digest = hashlib.sha256(_json_bytes(data)).hexdigest()
        token = _new_token()
        token_hash = _hash_token(token)
        with self._transaction() as conn:
            now = self._now()
            if data["mode"] == "scheduled" and now >= due_us:
                raise ConflictError("scheduled intent deadline has passed")
            if conn.execute("SELECT 1 FROM one_shot_guard_intents WHERE identity_digest=?",
                            (identity,)).fetchone() is not None:
                raise ConflictError("identity already exists; explicit review required")
            expires = now + ttl_seconds * 1_000_000
            conn.execute("INSERT INTO one_shot_guard_intents "
                         "(identity_digest,payload_digest,status,token_hash,completion_hash,expires_us,due_us,mode) "
                         "VALUES (?,?,'prepared',?,NULL,?,?,?)",
                         (identity, digest, token_hash, expires, due_us, data["mode"]))
        return Prepared(token, identity, digest, _from_us(expires))

    def commit(self, intent: Mapping[str, object], token: str) -> DispatchPermit:
        """Atomically claim the plan and consume a token BEFORE any side effect."""
        data, due_us = _snapshot(intent)
        identity = _identity_digest(data)
        digest = hashlib.sha256(_json_bytes(data)).hexdigest()
        token_hash = _hash_token(token)
        completion = _new_token()
        completion_hash = _hash_token(completion)
        with self._transaction() as conn:
            row = conn.execute("SELECT payload_digest,status,token_hash,expires_us,due_us,mode "
                               "FROM one_shot_guard_intents WHERE identity_digest=?", (identity,)).fetchone()
            if row is None:
                raise ConflictError("unknown identity")
            stored_digest, status, stored_token, expires, stored_due, mode = row
            if status != "prepared":
                raise ConflictError("identity is not prepared")
            if not hmac.compare_digest(digest, stored_digest):
                raise ConflictError("intent differs from the prepared intent; review required")
            if stored_token is None or not hmac.compare_digest(token_hash, stored_token):
                raise ConflictError("token does not match")
            if due_us != stored_due or data["mode"] != mode:
                raise StorageError("guard metadata is inconsistent")
            now = self._now()
            if now >= expires or (mode == "scheduled" and now >= due_us):
                raise ConflictError("token expired or scheduled deadline passed")
            if self._plan_claim is not None:
                conn.set_authorizer(_authorizer)
                try:
                    claimed_rows = self._plan_claim(conn, MappingProxyType(data), digest)
                finally:
                    # Python 3.10 treats None as a callback that fails every
                    # subsequent statement, including COMMIT and ROLLBACK.
                    # Restore normal access only after the plan hook has exited.
                    if sys.version_info >= (3, 11):
                        conn.set_authorizer(None)
                    else:
                        conn.set_authorizer(lambda *_: sqlite3.SQLITE_OK)
                if not conn.in_transaction:
                    raise StorageError("trusted plan hook ended its transaction")
                if type(claimed_rows) is not int or claimed_rows != 1:
                    raise ConflictError("plan claim must update exactly one row")
            # A slow hook must not extend the authorization or the deadline.
            now = self._now()
            if now >= expires or (mode == "scheduled" and now >= due_us):
                raise ConflictError("token expired or scheduled deadline passed")
            cursor = conn.execute("UPDATE one_shot_guard_intents SET status='dispatching', "
                                  "token_hash=NULL, completion_hash=? "
                                  "WHERE identity_digest=? AND status='prepared'",
                                  (completion_hash, identity))
            if cursor.rowcount != 1:
                raise ConflictError("guard claim lost")
        # A slow disk sync may itself cross the deadline. The transition is
        # already durable: do not hand out a permit, and require reconciliation.
        now = self._now()
        if now >= expires or (mode == "scheduled" and now >= due_us):
            raise ConflictError("deadline passed during commit; manual reconciliation required")
        return DispatchPermit(identity, digest, completion, MappingProxyType(data))

    def finish(self, permit: DispatchPermit, *, outcome: str,
               confirmed: bool = False) -> None:
        """Record an outcome; sent/scheduled require an independent confirmation.

        ``confirmed=True`` is an assertion by trusted caller code, not something
        this module verifies. On unknown result choose ``uncertain``; a later
        change then requires manual reconciliation.
        """
        if not isinstance(permit, DispatchPermit):
            raise ValidationError("a dispatch permit is required")
        if outcome not in {"sent", "scheduled", "uncertain"} or type(confirmed) is not bool:
            raise ValidationError("invalid outcome or confirmation")
        if outcome in {"sent", "scheduled"} and not confirmed:
            raise ValidationError("a separate confirmation is required")
        if outcome == "uncertain" and confirmed:
            raise ValidationError("uncertain cannot be a confirmed success")
        completion_hash = _hash_token(permit.completion_token)
        with self._transaction() as conn:
            row = conn.execute("SELECT payload_digest,status,completion_hash,mode "
                               "FROM one_shot_guard_intents WHERE identity_digest=?",
                               (permit.identity_digest,)).fetchone()
            if row is None:
                raise ConflictError("unknown identity")
            digest, status, stored_completion, mode = row
            if (status != "dispatching" or digest != permit.payload_digest or
                    stored_completion is None or not hmac.compare_digest(completion_hash, stored_completion)):
                raise ConflictError("dispatch permit is not active")
            if outcome == "sent" and mode != "immediate" or outcome == "scheduled" and mode != "scheduled":
                raise ConflictError("outcome does not match intent mode")
            conn.execute("UPDATE one_shot_guard_intents SET status=?, completion_hash=NULL "
                         "WHERE identity_digest=?", (outcome, permit.identity_digest))

    def reconcile(self, intent: Mapping[str, object], *, resolution: str,
                  confirmed: bool) -> None:
        """Trusted, explicit manual review; never re-arms or retries an intent.

        ``not_sent`` asserts that an external effect is known not to have
        occurred; it does not authorize another attempt. ``cancelled`` applies
        only to a never-committed prepared intent. Sent/scheduled are assertions
        based on separately obtained confirmation, not verified by this module.
        """
        if resolution not in {"sent", "scheduled", "not_sent", "cancelled"} or confirmed is not True:
            raise ValidationError("explicit confirmation and a valid resolution are required")
        data, _ = _snapshot(intent)
        identity = _identity_digest(data)
        digest = hashlib.sha256(_json_bytes(data)).hexdigest()
        with self._transaction() as conn:
            row = conn.execute("SELECT payload_digest,status,mode FROM one_shot_guard_intents "
                               "WHERE identity_digest=?", (identity,)).fetchone()
            if row is None:
                raise ConflictError("unknown identity")
            stored_digest, status, mode = row
            if not hmac.compare_digest(digest, stored_digest):
                raise ConflictError("intent differs; review required")
            if resolution == "cancelled":
                if status != "prepared":
                    raise ConflictError("only a prepared intent can be cancelled")
            elif status not in {"dispatching", "uncertain"}:
                raise ConflictError("intent is not awaiting reconciliation")
            if resolution == "sent" and mode != "immediate" or resolution == "scheduled" and mode != "scheduled":
                raise ConflictError("resolution does not match intent mode")
            conn.execute("UPDATE one_shot_guard_intents SET status=?, token_hash=NULL, completion_hash=NULL "
                         "WHERE identity_digest=?", (resolution, identity))

    def status(self, intent: Mapping[str, object]) -> GuardStatus:
        """Inspect a matching intent; report expired prepared entries as expired."""
        data, due = _snapshot(intent)
        identity = _identity_digest(data)
        digest = hashlib.sha256(_json_bytes(data)).hexdigest()
        with self._transaction() as conn:
            row = conn.execute("SELECT payload_digest,status,expires_us FROM one_shot_guard_intents "
                               "WHERE identity_digest=?", (identity,)).fetchone()
            if row is None:
                raise ConflictError("unknown identity")
            stored_digest, status, expires = row
            if not hmac.compare_digest(digest, stored_digest):
                raise ConflictError("intent differs; review required")
            now = self._now()
            if status == "prepared" and (now >= expires or (data["mode"] == "scheduled" and now >= due)):
                status = "expired"
        return GuardStatus(status, identity, digest, _from_us(expires))
