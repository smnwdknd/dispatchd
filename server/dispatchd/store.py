"""SQLite storage. Secrets (invites, device cookies, link codes, OAuth codes and tokens)
are stored only as SHA-256 hex digests and looked up by digest. Times are UTC ISO-8601."""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

INVITE_TTL = timedelta(days=7)
DEVICE_TTL = timedelta(days=180)
LINK_CODE_TTL = timedelta(minutes=10)
AUTH_TX_TTL = timedelta(minutes=10)
AUTH_CODE_TTL = timedelta(minutes=5)
ACCESS_TTL = timedelta(hours=1)
REFRESH_TTL = timedelta(days=60)
# Two Claude sessions on one machine share the stored refresh token and often renew it in the same second.
# Within this window a second use counts as that race and gets its own new pair; after it, reuse revokes the family.
REUSE_GRACE = timedelta(seconds=60)

KZ_RE = re.compile(r"^[A-Z]{2,4}$")

MIGRATIONS: list[str] = [
    # v1
    """
    CREATE TABLE persons (
        id INTEGER PRIMARY KEY,
        kz TEXT NOT NULL UNIQUE,
        name TEXT NOT NULL,
        role TEXT NOT NULL CHECK (role IN ('admin', 'member')),
        active INTEGER NOT NULL DEFAULT 1,
        scope TEXT,
        created TEXT NOT NULL
    );
    CREATE TABLE invites (
        id INTEGER PRIMARY KEY,
        token_hash TEXT NOT NULL UNIQUE,
        person_id INTEGER NOT NULL REFERENCES persons(id),
        created TEXT NOT NULL,
        expires TEXT NOT NULL,
        used_at TEXT
    );
    CREATE TABLE devices (
        id INTEGER PRIMARY KEY,
        person_id INTEGER NOT NULL REFERENCES persons(id),
        cookie_hash TEXT NOT NULL UNIQUE,
        label TEXT NOT NULL DEFAULT '',
        created TEXT NOT NULL,
        last_seen TEXT NOT NULL,
        expires TEXT NOT NULL,
        revoked_at TEXT
    );
    CREATE TABLE link_codes (
        code_hash TEXT PRIMARY KEY,
        person_id INTEGER NOT NULL REFERENCES persons(id),
        device_id INTEGER NOT NULL REFERENCES devices(id),
        created TEXT NOT NULL,
        expires TEXT NOT NULL,
        used_at TEXT
    );
    CREATE TABLE oauth_clients (
        client_id TEXT PRIMARY KEY,
        info TEXT NOT NULL,
        created TEXT NOT NULL
    );
    CREATE TABLE oauth_tx (
        tx_hash TEXT PRIMARY KEY,
        client_id TEXT NOT NULL REFERENCES oauth_clients(client_id),
        params TEXT NOT NULL,
        created TEXT NOT NULL,
        expires TEXT NOT NULL,
        used_at TEXT
    );
    CREATE TABLE oauth_codes (
        code_hash TEXT PRIMARY KEY,
        family TEXT NOT NULL,
        client_id TEXT NOT NULL REFERENCES oauth_clients(client_id),
        person_id INTEGER NOT NULL REFERENCES persons(id),
        device_id INTEGER NOT NULL REFERENCES devices(id),
        params TEXT NOT NULL,
        created TEXT NOT NULL,
        expires TEXT NOT NULL,
        used_at TEXT
    );
    CREATE TABLE oauth_tokens (
        id INTEGER PRIMARY KEY,
        kind TEXT NOT NULL CHECK (kind IN ('access', 'refresh')),
        token_hash TEXT NOT NULL UNIQUE,
        family TEXT NOT NULL,
        client_id TEXT NOT NULL REFERENCES oauth_clients(client_id),
        person_id INTEGER NOT NULL REFERENCES persons(id),
        device_id INTEGER NOT NULL REFERENCES devices(id),
        scopes TEXT NOT NULL,
        resource TEXT,
        created TEXT NOT NULL,
        expires TEXT NOT NULL,
        used_at TEXT,
        revoked_at TEXT
    );
    CREATE INDEX oauth_tokens_family ON oauth_tokens(family);
    CREATE INDEX oauth_tokens_device ON oauth_tokens(device_id);
    CREATE TABLE sessions (
        session_id TEXT PRIMARY KEY,
        person_id INTEGER NOT NULL REFERENCES persons(id),
        cwd TEXT,
        repo TEXT,
        first_seen TEXT NOT NULL,
        last_seen TEXT NOT NULL,
        last_report TEXT,
        in_scope INTEGER NOT NULL DEFAULT 1
    );
    CREATE TABLE events (
        id INTEGER PRIMARY KEY,
        ts TEXT NOT NULL,
        person_id INTEGER NOT NULL REFERENCES persons(id),
        session_id TEXT,
        kind TEXT NOT NULL,
        project TEXT,
        payload TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'new' CHECK (status IN ('new', 'applied', 'pending', 'rejected')),
        result TEXT
    );
    CREATE INDEX events_status ON events(status);
    CREATE TRIGGER events_no_delete BEFORE DELETE ON events
        BEGIN SELECT RAISE(ABORT, 'journal is append-only'); END;
    CREATE TRIGGER events_no_rewrite BEFORE UPDATE OF ts, person_id, session_id, kind, project, payload ON events
        BEGIN SELECT RAISE(ABORT, 'journal is append-only'); END;
    CREATE TABLE proposals (
        id INTEGER PRIMARY KEY,
        from_person INTEGER NOT NULL REFERENCES persons(id),
        to_person INTEGER NOT NULL REFERENCES persons(id),
        project TEXT NOT NULL,
        task TEXT NOT NULL,
        done_when TEXT,
        where_text TEXT,
        status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'accepted', 'declined')),
        reason TEXT,
        created TEXT NOT NULL,
        answered TEXT
    );
    CREATE TABLE messages (
        id INTEGER PRIMARY KEY,
        from_person INTEGER NOT NULL REFERENCES persons(id),
        to_person INTEGER NOT NULL REFERENCES persons(id),
        text TEXT NOT NULL,
        created TEXT NOT NULL
    );
    CREATE TABLE deliveries (
        person_id INTEGER NOT NULL REFERENCES persons(id),
        item_kind TEXT NOT NULL,
        item_id INTEGER NOT NULL,
        session_id TEXT,
        ts TEXT NOT NULL,
        PRIMARY KEY (person_id, item_kind, item_id)
    );
    CREATE TABLE audit (
        id INTEGER PRIMARY KEY,
        ts TEXT NOT NULL,
        actor TEXT NOT NULL,
        action TEXT NOT NULL,
        target TEXT,
        result TEXT NOT NULL
    );
    CREATE TRIGGER audit_no_delete BEFORE DELETE ON audit
        BEGIN SELECT RAISE(ABORT, 'audit is append-only'); END;
    CREATE TRIGGER audit_no_update BEFORE UPDATE ON audit
        BEGIN SELECT RAISE(ABORT, 'audit is append-only'); END;
    CREATE TABLE rate (
        key TEXT NOT NULL,
        window INTEGER NOT NULL,
        count INTEGER NOT NULL,
        PRIMARY KEY (key, window)
    );
    """,
    # v2: Sichtbarkeit. Eigene Projekte (ein Mitglied) zeigt das Team erst nach Freigabe durch den Eigentümer.
    # Ausblenden gilt nur für die Person, die ausblendet. Beides ist Anzeige, kein Zugriffsschutz.
    """
    CREATE TABLE project_share (
        key TEXT PRIMARY KEY,
        person_id INTEGER NOT NULL REFERENCES persons(id),
        changed TEXT NOT NULL
    );
    CREATE TABLE project_hide (
        person_id INTEGER NOT NULL REFERENCES persons(id),
        key TEXT NOT NULL,
        changed TEXT NOT NULL,
        PRIMARY KEY (person_id, key)
    );
    """,
    # v3: Weg eines Vorschlags. 'hand' = auf der Website eingegeben, 'claude' = aus einem Bericht. Alt: NULL.
    """
    ALTER TABLE proposals ADD COLUMN via TEXT;
    """,
    # v4: Projekt der Sitzung. Aus dem Arbeitsordner abgeleitet oder aus dem letzten report mit project.
    """
    ALTER TABLE sessions ADD COLUMN project TEXT;
    """,
    # v5: Konzept-Entwürfe neuer Teamprojekte mit Durchsicht; Vorschlag kann auf eine geschriebene Zeile zeigen.
    """
    ALTER TABLE proposals ADD COLUMN ref TEXT;
    CREATE TABLE drafts (
        id INTEGER PRIMARY KEY,
        author INTEGER NOT NULL REFERENCES persons(id),
        owner INTEGER NOT NULL REFERENCES persons(id),
        project TEXT NOT NULL,
        title TEXT NOT NULL,
        members TEXT NOT NULL,
        payload TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'released', 'discarded')),
        created TEXT NOT NULL,
        updated TEXT NOT NULL,
        version INTEGER NOT NULL DEFAULT 1
    );
    CREATE TABLE draft_reviews (
        id INTEGER PRIMARY KEY,
        draft_id INTEGER NOT NULL REFERENCES drafts(id),
        person_id INTEGER NOT NULL REFERENCES persons(id),
        version INTEGER NOT NULL,
        kind TEXT NOT NULL CHECK (kind IN ('ok', 'comment')),
        text TEXT,
        created TEXT NOT NULL
    );
    """,
    # v6: Startfragen je Person (neue Personen an, bestehende aus) und private Sitzungen, die nichts festhalten.
    """
    ALTER TABLE persons ADD COLUMN intake INTEGER NOT NULL DEFAULT 1;
    UPDATE persons SET intake = 0;
    ALTER TABLE sessions ADD COLUMN private INTEGER NOT NULL DEFAULT 0;
    """,
    # v7: Leitstand-Einrichtung je Person. Vorgabe aus, für neue und bestehende Personen.
    """
    ALTER TABLE persons ADD COLUMN leitstand INTEGER NOT NULL DEFAULT 0;
    """,
    # v8: Fehlerberichte aus den Rechnern der Kollegen (Werkzeug diagnose), für Admins lesbar.
    """
    CREATE TABLE diagnostics (
        id INTEGER PRIMARY KEY,
        person_id INTEGER NOT NULL REFERENCES persons(id),
        created TEXT NOT NULL,
        text TEXT NOT NULL
    );
    """,
    # v9: Projekt-Chat. Bleibt stehen; die Zustellung an die anderen läuft zusätzlich über messages.
    """
    CREATE TABLE project_chat (
        id INTEGER PRIMARY KEY,
        project TEXT NOT NULL,
        from_person INTEGER NOT NULL REFERENCES persons(id),
        text TEXT NOT NULL,
        created TEXT NOT NULL
    );
    CREATE INDEX project_chat_project ON project_chat (project, id);
    """,
]


def utcnow() -> datetime:
    return datetime.now(UTC).replace(microsecond=0)


def iso(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat()


def epoch(iso_ts: str) -> int:
    return int(datetime.fromisoformat(iso_ts).timestamp())


def digest(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def new_secret() -> str:
    return secrets.token_urlsafe(32)  # 32 random bytes


class Store:
    def __init__(self, path: str | Path):
        self.path = str(path)
        self._lock = threading.RLock()
        self._purged = 0  # Sekunde, in der hit() zuletzt alte Zähler gelöscht hat
        self.db = sqlite3.connect(self.path, isolation_level=None, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("PRAGMA busy_timeout=5000")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self._migrate()

    def close(self) -> None:
        self.db.close()

    # -- plumbing ---------------------------------------------------------

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                yield self.db
            except BaseException:
                self.db.execute("ROLLBACK")
                raise
            self.db.execute("COMMIT")

    def _one(self, sql: str, args: tuple[Any, ...] = ()) -> sqlite3.Row | None:
        with self._lock:
            return self.db.execute(sql, args).fetchone()

    def _all(self, sql: str, args: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self.db.execute(sql, args).fetchall()

    def schema_version(self) -> int:
        return self._one("PRAGMA user_version")[0]

    def _migrate(self) -> None:
        with self.tx() as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            for number, script in enumerate(MIGRATIONS[version:], start=version + 1):
                for statement in _split_sql(script):
                    db.execute(statement)
                db.execute(f"PRAGMA user_version = {number}")

    # -- persons ----------------------------------------------------------

    def add_person(self, kz: str, name: str, role: str = "member") -> int:
        kz = kz.strip().upper()
        if not KZ_RE.match(kz):
            raise ValueError("kz must be 2-4 letters A-Z")
        if role not in ("admin", "member"):
            raise ValueError("role must be admin or member")
        if not name.strip():
            raise ValueError("name is required")
        with self.tx() as db:
            cur = db.execute(
                "INSERT INTO persons (kz, name, role, created) VALUES (?, ?, ?, ?)",
                (kz, name.strip(), role, iso(utcnow())),
            )
            return cur.lastrowid

    def set_person_intake(self, person_id: int, on: bool) -> None:
        with self.tx() as db:
            db.execute("UPDATE persons SET intake = ? WHERE id = ?", (1 if on else 0, person_id))

    def set_person_leitstand(self, person_id: int, on: bool) -> None:
        with self.tx() as db:
            db.execute("UPDATE persons SET leitstand = ? WHERE id = ?", (1 if on else 0, person_id))

    def person(self, person_id: int) -> sqlite3.Row | None:
        return self._one("SELECT * FROM persons WHERE id = ?", (person_id,))

    def person_by_kz(self, kz: str) -> sqlite3.Row | None:
        return self._one("SELECT * FROM persons WHERE kz = ?", (kz.strip().upper(),))

    def set_person_scope(self, person_id: int, scope: str | None) -> None:
        """Scope: None (instance default), 'all', or comma-separated path fragments."""
        with self.tx() as db:
            db.execute("UPDATE persons SET scope = ? WHERE id = ?", (scope or None, person_id))

    def set_person_active(self, person_id: int, active: bool) -> None:
        with self.tx() as db:
            db.execute("UPDATE persons SET active = ? WHERE id = ?", (int(active), person_id))
            if not active:
                db.execute(
                    "UPDATE oauth_tokens SET revoked_at = ? WHERE person_id = ? AND revoked_at IS NULL",
                    (iso(utcnow()), person_id),
                )

    # -- invites ----------------------------------------------------------

    def create_invite(self, person_id: int) -> str:
        token, now = new_secret(), utcnow()
        with self.tx() as db:
            db.execute(
                "INSERT INTO invites (token_hash, person_id, created, expires) VALUES (?, ?, ?, ?)",
                (digest(token), person_id, iso(now), iso(now + INVITE_TTL)),
            )
        return token

    def invite_person(self, token: str) -> sqlite3.Row | None:
        """Person of a still redeemable invite, without consuming it."""
        return self._one(
            "SELECT p.* FROM invites i JOIN persons p ON p.id = i.person_id "
            "WHERE i.token_hash = ? AND i.used_at IS NULL AND i.expires > ? AND p.active = 1",
            (digest(token), iso(utcnow())),
        )

    def redeem_invite(self, token: str, label: str = "") -> tuple[sqlite3.Row, int, str] | None:
        """Consume an invite once and bind a new device. Returns (person, device_id, cookie)."""
        now = iso(utcnow())
        with self.tx() as db:
            row = db.execute(
                "UPDATE invites SET used_at = ? WHERE token_hash = ? AND used_at IS NULL AND expires > ? "
                "AND person_id IN (SELECT id FROM persons WHERE active = 1) RETURNING person_id",
                (now, digest(token), now),
            ).fetchone()
            if row is None:
                return None
            device_id, cookie = self._create_device(db, row["person_id"], label)
            person = db.execute("SELECT * FROM persons WHERE id = ?", (row["person_id"],)).fetchone()
        return person, device_id, cookie

    # -- devices ----------------------------------------------------------

    def _create_device(self, db: sqlite3.Connection, person_id: int, label: str) -> tuple[int, str]:
        cookie, now = new_secret(), utcnow()
        cur = db.execute(
            "INSERT INTO devices (person_id, cookie_hash, label, created, last_seen, expires) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (person_id, digest(cookie), label[:120], iso(now), iso(now), iso(now + DEVICE_TTL)),
        )
        return cur.lastrowid, cookie

    def device_by_cookie(self, cookie: str | None, slide: bool = True) -> sqlite3.Row | None:
        """Active device with its active person; extends the device lifetime (sliding)."""
        if not cookie:
            return None
        now = utcnow()
        row = self._one(
            "SELECT d.id AS device_id, d.person_id, p.kz, p.name, p.role FROM devices d "
            "JOIN persons p ON p.id = d.person_id "
            "WHERE d.cookie_hash = ? AND d.revoked_at IS NULL AND d.expires > ? AND p.active = 1",
            (digest(cookie), iso(now)),
        )
        if row is not None and slide:
            with self.tx() as db:
                db.execute(
                    "UPDATE devices SET last_seen = ?, expires = ? WHERE id = ?",
                    (iso(now), iso(now + DEVICE_TTL), row["device_id"]),
                )
        return row

    def devices(self, person_id: int) -> list[sqlite3.Row]:
        return self._all("SELECT * FROM devices WHERE person_id = ? ORDER BY id", (person_id,))

    def revoke_device(self, device_id: int) -> bool:
        now = iso(utcnow())
        with self.tx() as db:
            cur = db.execute(
                "UPDATE devices SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL", (now, device_id)
            )
            db.execute(
                "UPDATE oauth_tokens SET revoked_at = ? WHERE device_id = ? AND revoked_at IS NULL",
                (now, device_id),
            )
            return cur.rowcount > 0

    # -- link codes -------------------------------------------------------

    def create_link_code(self, person_id: int, device_id: int) -> str:
        code, now = f"{secrets.randbelow(10**8):08d}", utcnow()
        with self.tx() as db:
            db.execute(
                "INSERT INTO link_codes (code_hash, person_id, device_id, created, expires) VALUES (?, ?, ?, ?, ?)",
                (digest(code), person_id, device_id, iso(now), iso(now + LINK_CODE_TTL)),
            )
        return code

    def redeem_link_code(self, code: str, label: str = "") -> tuple[sqlite3.Row, int, str] | None:
        """Consume a link code once and bind a new device. Returns (person, device_id, cookie)."""
        code = code.strip().replace(" ", "").replace("-", "")
        if not re.fullmatch(r"\d{8}", code):
            return None
        now = iso(utcnow())
        with self.tx() as db:
            row = db.execute(
                "UPDATE link_codes SET used_at = ? WHERE code_hash = ? AND used_at IS NULL AND expires > ? "
                "AND person_id IN (SELECT id FROM persons WHERE active = 1) "
                "AND device_id IN (SELECT id FROM devices WHERE revoked_at IS NULL) RETURNING person_id",
                (now, digest(code), now),
            ).fetchone()
            if row is None:
                return None
            device_id, cookie = self._create_device(db, row["person_id"], label)
            person = db.execute("SELECT * FROM persons WHERE id = ?", (row["person_id"],)).fetchone()
        return person, device_id, cookie

    # -- OAuth clients and authorization transactions ---------------------

    def save_client(self, client_id: str, info: str) -> None:
        with self.tx() as db:
            # nie benutzte Anwendungen nach 30 Tagen entfernen, sonst wächst die Tabelle ohne Grenze
            db.execute(
                "DELETE FROM oauth_clients WHERE created < ? "
                "AND client_id NOT IN (SELECT client_id FROM oauth_tx) "
                "AND client_id NOT IN (SELECT client_id FROM oauth_codes) "
                "AND client_id NOT IN (SELECT client_id FROM oauth_tokens)",
                (iso(utcnow() - timedelta(days=30)),),
            )
            db.execute(
                "INSERT INTO oauth_clients (client_id, info, created) VALUES (?, ?, ?)",
                (client_id, info, iso(utcnow())),
            )

    def client_info(self, client_id: str) -> str | None:
        row = self._one("SELECT info FROM oauth_clients WHERE client_id = ?", (client_id,))
        return row["info"] if row else None

    def create_auth_tx(self, client_id: str, params: dict[str, Any]) -> str:
        tx, now = new_secret(), utcnow()
        with self.tx() as db:
            db.execute("DELETE FROM oauth_tx WHERE expires < ?", (iso(now - timedelta(days=1)),))
            db.execute(
                "INSERT INTO oauth_tx (tx_hash, client_id, params, created, expires) VALUES (?, ?, ?, ?, ?)",
                (digest(tx), client_id, json.dumps(params), iso(now), iso(now + AUTH_TX_TTL)),
            )
        return tx

    def auth_tx(self, tx: str | None) -> sqlite3.Row | None:
        if not tx:
            return None
        return self._one(
            "SELECT * FROM oauth_tx WHERE tx_hash = ? AND used_at IS NULL AND expires > ?",
            (digest(tx), iso(utcnow())),
        )

    def consume_auth_tx(self, tx: str) -> sqlite3.Row | None:
        now = iso(utcnow())
        with self.tx() as db:
            return db.execute(
                "UPDATE oauth_tx SET used_at = ? WHERE tx_hash = ? AND used_at IS NULL AND expires > ? RETURNING *",
                (now, digest(tx), now),
            ).fetchone()

    # -- authorization codes ----------------------------------------------

    def create_code(self, client_id: str, person_id: int, device_id: int, params: dict[str, Any]) -> str:
        code, now = new_secret(), utcnow()
        with self.tx() as db:
            db.execute("DELETE FROM oauth_codes WHERE expires < ?", (iso(now - timedelta(days=1)),))
            db.execute(
                "INSERT INTO oauth_codes (code_hash, family, client_id, person_id, device_id, params, created, expires) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (digest(code), new_secret(), client_id, person_id, device_id, json.dumps(params),
                 iso(now), iso(now + AUTH_CODE_TTL)),
            )
        return code

    def code(self, code: str) -> sqlite3.Row | None:
        """Unused code. A code presented again revokes everything issued from it (RFC 6749 4.1.2)."""
        row = self._one("SELECT * FROM oauth_codes WHERE code_hash = ?", (digest(code),))
        if row is None:
            return None
        if row["used_at"] is not None:
            self.revoke_family(row["family"])
            return None
        return row

    def consume_code(self, code: str) -> sqlite3.Row | None:
        now = iso(utcnow())
        with self.tx() as db:
            return db.execute(
                "UPDATE oauth_codes SET used_at = ? WHERE code_hash = ? AND used_at IS NULL AND expires > ? RETURNING *",
                (now, digest(code), now),
            ).fetchone()

    # -- tokens -----------------------------------------------------------

    def issue_tokens(
        self, family: str, client_id: str, person_id: int, device_id: int, scopes: list[str], resource: str | None
    ) -> tuple[str, str]:
        """Issue an access and a refresh token in one family, unless person or device is gone."""
        access, refresh, now = new_secret(), new_secret(), utcnow()
        with self.tx() as db:
            ok = db.execute(
                "SELECT 1 FROM devices d JOIN persons p ON p.id = d.person_id WHERE d.id = ? AND p.id = ? "
                "AND d.revoked_at IS NULL AND d.expires > ? AND p.active = 1",
                (device_id, person_id, iso(now)),
            ).fetchone()
            if ok is None:
                raise PermissionError("device or person inactive")
            for kind, token, ttl in (("access", access, ACCESS_TTL), ("refresh", refresh, REFRESH_TTL)):
                db.execute(
                    "INSERT INTO oauth_tokens (kind, token_hash, family, client_id, person_id, device_id, scopes, "
                    "resource, created, expires) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (kind, digest(token), family, client_id, person_id, device_id, " ".join(scopes),
                     resource, iso(now), iso(now + ttl)),
                )
        return access, refresh

    _VALID_TOKEN = (
        "SELECT t.*, p.kz, p.name, p.role FROM oauth_tokens t "
        "JOIN persons p ON p.id = t.person_id JOIN devices d ON d.id = t.device_id "
        "WHERE t.token_hash = ? AND t.kind = ? AND t.revoked_at IS NULL AND t.expires > ? "
        "AND p.active = 1 AND d.revoked_at IS NULL AND d.expires > ?"
    )

    def access_token(self, token: str) -> sqlite3.Row | None:
        now = iso(utcnow())
        return self._one(self._VALID_TOKEN, (digest(token), "access", now, now))

    def refresh_token(self, token: str) -> sqlite3.Row | None:
        """Valid refresh token. Rotated within REUSE_GRACE: still valid (parallel sessions).
        Rotated earlier and presented again: revokes its family."""
        now = utcnow()
        row = self._one(self._VALID_TOKEN, (digest(token), "refresh", iso(now), iso(now)))
        if row is not None and row["used_at"] is not None:
            if now - datetime.fromisoformat(row["used_at"]) <= REUSE_GRACE:
                return row
            self._reuse(row["family"])
            return None
        return row

    def rotate_refresh(self, token: str) -> sqlite3.Row | None:
        """Mark a refresh token used. A second use within REUSE_GRACE of the first passes (the window
        does not move); a later one, or one on a revoked or expired token, revokes the family."""
        now = utcnow()
        with self.tx() as db:
            row = db.execute(
                "UPDATE oauth_tokens SET used_at = COALESCE(used_at, ?) WHERE token_hash = ? AND kind = 'refresh' "
                "AND revoked_at IS NULL AND expires > ? AND (used_at IS NULL OR used_at >= ?) RETURNING *",
                (iso(now), digest(token), iso(now), iso(now - REUSE_GRACE)),
            ).fetchone()
        if row is None:
            hit = self._one("SELECT family FROM oauth_tokens WHERE token_hash = ?", (digest(token),))
            if hit is not None:
                self._reuse(hit["family"])
        return row

    def _reuse(self, family: str) -> None:
        """Reuse outside the grace window: revoke the family and leave a trace in the audit log."""
        if self.revoke_family(family):
            self.audit("system", "token.reuse", "family", "revoked")

    def revoke_family(self, family: str) -> int:
        with self.tx() as db:
            return db.execute(
                "UPDATE oauth_tokens SET revoked_at = ? WHERE family = ? AND revoked_at IS NULL",
                (iso(utcnow()), family),
            ).rowcount

    def revoke_token(self, token: str) -> None:
        row = self._one("SELECT family FROM oauth_tokens WHERE token_hash = ?", (digest(token),))
        if row is not None:
            self.revoke_family(row["family"])

    # -- audit and rate limits --------------------------------------------

    # -- sessions, journal, proposals, messages, deliveries ------------------

    def shared_keys(self) -> set[str]:
        return {r["key"] for r in self._all("SELECT key FROM project_share")}

    def set_shared(self, key: str, person_id: int, on: bool) -> None:
        with self.tx() as db:
            if on:
                db.execute("INSERT OR REPLACE INTO project_share (key, person_id, changed) VALUES (?, ?, ?)",
                           (key, person_id, iso(utcnow())))
            else:
                db.execute("DELETE FROM project_share WHERE key = ?", (key,))

    def hidden_keys(self, person_id: int) -> set[str]:
        return {r["key"] for r in self._all("SELECT key FROM project_hide WHERE person_id = ?", (person_id,))}

    def set_hidden(self, person_id: int, key: str, on: bool) -> None:
        with self.tx() as db:
            if on:
                db.execute("INSERT OR REPLACE INTO project_hide (person_id, key, changed) VALUES (?, ?, ?)",
                           (person_id, key, iso(utcnow())))
            else:
                db.execute("DELETE FROM project_hide WHERE person_id = ? AND key = ?", (person_id, key))

    def persons(self) -> list[sqlite3.Row]:
        return self._all("SELECT * FROM persons WHERE active = 1 ORDER BY kz")

    def touch_session(self, session_id: str, person_id: int, cwd: str = "", repo: str = "") -> tuple[sqlite3.Row, bool]:
        """Record activity. Returns (row, is_new). A session id belongs to one person."""
        now = iso(utcnow())
        with self.tx() as db:
            row = db.execute("SELECT * FROM sessions WHERE session_id = ?", (session_id,)).fetchone()
            new = row is None
            if new:
                db.execute(
                    "INSERT INTO sessions (session_id, person_id, cwd, repo, first_seen, last_seen) VALUES (?, ?, ?, ?, ?, ?)",
                    (session_id, person_id, cwd, repo, now, now),
                )
            elif row["person_id"] != person_id:
                raise PermissionError("session belongs to another person")
            elif row["private"]:  # private Sitzung: keinen Ordner mehr speichern
                db.execute("UPDATE sessions SET last_seen = ? WHERE session_id = ?", (now, session_id))
            else:
                db.execute(
                    "UPDATE sessions SET last_seen = ?, cwd = COALESCE(NULLIF(?, ''), cwd), "
                    "repo = COALESCE(NULLIF(?, ''), repo) WHERE session_id = ?",
                    (now, cwd, repo, session_id),
                )
            return db.execute("SELECT * FROM sessions WHERE session_id = ?", (session_id,)).fetchone(), new

    def session(self, session_id: str) -> sqlite3.Row | None:
        return self._one("SELECT * FROM sessions WHERE session_id = ?", (session_id,))

    def set_session_project(self, session_id: str, project: str, overwrite: bool = False) -> None:
        """Abgeleitet füllt nur ein leeres Feld; ein ausdrücklicher report überschreibt."""
        with self.tx() as db:
            db.execute("UPDATE sessions SET project = ? WHERE session_id = ?"
                       + ("" if overwrite else " AND project IS NULL"), (project, session_id))

    def set_session_private(self, session_id: str) -> None:
        """Privat oder nur eine Frage: Ordner, Repo und Projekt vergessen, ab jetzt nichts festhalten."""
        with self.tx() as db:
            db.execute("UPDATE sessions SET private = 1, cwd = '', repo = '', project = NULL WHERE session_id = ?",
                       (session_id,))

    def mark_report(self, session_id: str) -> None:
        with self.tx() as db:
            db.execute("UPDATE sessions SET last_report = ? WHERE session_id = ?", (iso(utcnow()), session_id))

    def active_sessions(self, since: datetime) -> list[sqlite3.Row]:
        return self._all("SELECT * FROM sessions WHERE last_seen >= ? AND private = 0", (iso(since),))

    def add_event(self, person_id: int, session_id: str | None, kind: str, project: str | None,
                  payload: dict[str, Any]) -> int:
        with self.tx() as db:
            cur = db.execute(
                "INSERT INTO events (ts, person_id, session_id, kind, project, payload) VALUES (?, ?, ?, ?, ?, ?)",
                (iso(utcnow()), person_id, session_id, kind, project, json.dumps(payload, ensure_ascii=False)),
            )
            return cur.lastrowid

    def set_event(self, event_id: int, status: str, result: dict[str, Any]) -> None:
        with self.tx() as db:
            db.execute("UPDATE events SET status = ?, result = ? WHERE id = ?",
                       (status, json.dumps(result, ensure_ascii=False), event_id))

    def events(self, status: str | None = None, limit: int = 200) -> list[sqlite3.Row]:
        if status:
            return self._all("SELECT * FROM events WHERE status = ? ORDER BY id LIMIT ?", (status, limit))
        return self._all("SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,))

    def add_proposal(self, from_person: int, to_person: int, project: str, task: str,
                     done_when: str = "", where_text: str = "", via: str | None = None, ref: str | None = None) -> int:
        with self.tx() as db:
            cur = db.execute(
                "INSERT INTO proposals (from_person, to_person, project, task, done_when, where_text, created, via, ref) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (from_person, to_person, project, task, done_when, where_text, iso(utcnow()), via, ref),
            )
            return cur.lastrowid

    def proposal(self, proposal_id: int) -> sqlite3.Row | None:
        return self._one("SELECT * FROM proposals WHERE id = ?", (proposal_id,))

    def answer_proposal(self, proposal_id: int, to_person: int, status: str, reason: str = "") -> bool:
        """Atomic: only the addressee can answer, and only once."""
        with self.tx() as db:
            cur = db.execute(
                "UPDATE proposals SET status = ?, reason = ?, answered = ? "
                "WHERE id = ? AND to_person = ? AND status = 'open'",
                (status, reason, iso(utcnow()), proposal_id, to_person),
            )
            return cur.rowcount == 1

    def proposals_for(self, person_id: int, status: str = "open") -> list[sqlite3.Row]:
        return self._all("SELECT * FROM proposals WHERE to_person = ? AND status = ? ORDER BY id", (person_id, status))

    def proposals_from(self, person_id: int, limit: int = 20) -> list[sqlite3.Row]:
        return self._all("SELECT * FROM proposals WHERE from_person = ? ORDER BY id DESC LIMIT ?", (person_id, limit))

    def add_message(self, from_person: int, to_person: int, text: str) -> int:
        with self.tx() as db:
            cur = db.execute("INSERT INTO messages (from_person, to_person, text, created) VALUES (?, ?, ?, ?)",
                             (from_person, to_person, text, iso(utcnow())))
            return cur.lastrowid

    def add_chat(self, project: str, from_person: int, text: str, to: list[tuple[int, str]]) -> int:
        """Beitrag und Zustellung an die anderen in einem Schritt."""
        now = iso(utcnow())
        with self.tx() as db:
            cid = db.execute("INSERT INTO project_chat (project, from_person, text, created) VALUES (?, ?, ?, ?)",
                             (project, from_person, text, now)).lastrowid
            for person_id, message in to:
                db.execute("INSERT INTO messages (from_person, to_person, text, created) VALUES (?, ?, ?, ?)",
                           (from_person, person_id, message, now))
            return cid

    def chat(self, project: str, limit: int = 100) -> list[sqlite3.Row]:
        return self._all("SELECT * FROM project_chat WHERE project = ? ORDER BY id DESC LIMIT ?", (project, limit))[::-1]

    def chat_last(self) -> list[sqlite3.Row]:
        return self._all("SELECT * FROM project_chat WHERE id IN (SELECT MAX(id) FROM project_chat GROUP BY project)")

    # -- Konzept-Entwürfe ---------------------------------------------------

    def save_draft(self, draft_id: int | None, author: int, owner: int, project: str, title: str,
                   members: str, payload: str) -> int:
        """Neu oder überarbeitet. Eine Überarbeitung zählt hoch; alte „Passt“ gelten dann nicht mehr."""
        now = iso(utcnow())
        with self.tx() as db:
            if draft_id is None:
                return db.execute("INSERT INTO drafts (author, owner, project, title, members, payload, created, updated) "
                                  "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                                  (author, owner, project, title, members, payload, now, now)).lastrowid
            db.execute("UPDATE drafts SET owner = ?, project = ?, title = ?, members = ?, payload = ?, updated = ?, "
                       "version = version + 1 WHERE id = ? AND status = 'draft'",
                       (owner, project, title, members, payload, now, draft_id))
            return draft_id

    def draft(self, draft_id: int) -> sqlite3.Row | None:
        return self._one("SELECT * FROM drafts WHERE id = ?", (draft_id,))

    def drafts(self, status: str = "draft") -> list[sqlite3.Row]:
        return self._all("SELECT * FROM drafts WHERE status = ? ORDER BY id DESC LIMIT 50", (status,))

    def set_draft_status(self, draft_id: int, old: str, new: str) -> bool:
        with self.tx() as db:
            return db.execute("UPDATE drafts SET status = ?, updated = ? WHERE id = ? AND status = ?",
                              (new, iso(utcnow()), draft_id, old)).rowcount == 1

    def add_review(self, draft_id: int, person_id: int, version: int, kind: str, text: str = "") -> None:
        with self.tx() as db:
            db.execute("INSERT INTO draft_reviews (draft_id, person_id, version, kind, text, created) "
                       "VALUES (?, ?, ?, ?, ?, ?)", (draft_id, person_id, version, kind, text, iso(utcnow())))

    def reviews(self, draft_id: int) -> list[sqlite3.Row]:
        return self._all("SELECT * FROM draft_reviews WHERE draft_id = ? ORDER BY id", (draft_id,))

    def has_message(self, to_person: int, text: str) -> bool:
        return self._one("SELECT 1 FROM messages WHERE to_person = ? AND text = ?", (to_person, text)) is not None

    def undelivered(self, person_id: int) -> list[dict[str, Any]]:
        """Items this person has not been shown yet: proposals to them, answers to theirs, messages."""
        seen = "NOT EXISTS (SELECT 1 FROM deliveries d WHERE d.person_id = ? AND d.item_kind = ? AND d.item_id = x.id)"
        out: list[dict[str, Any]] = []
        for kind, where in (("proposal", "x.to_person = ? AND x.status = 'open'"),
                            ("answer", "x.from_person = ? AND x.status != 'open'")):
            for r in self._all(f"SELECT x.* FROM proposals x WHERE {where} AND {seen} ORDER BY x.id",
                               (person_id, person_id, kind)):
                out.append({"kind": kind, **dict(r)})
        for r in self._all(f"SELECT x.* FROM messages x WHERE x.to_person = ? AND {seen} ORDER BY x.id",
                           (person_id, person_id, "message")):
            out.append({"kind": "message", **dict(r)})
        return out

    def mark_delivered(self, person_id: int, kind: str, item_id: int, session_id: str | None) -> None:
        with self.tx() as db:
            db.execute("INSERT OR IGNORE INTO deliveries (person_id, item_kind, item_id, session_id, ts) "
                       "VALUES (?, ?, ?, ?, ?)", (person_id, kind, item_id, session_id, iso(utcnow())))

    def audit(self, actor: str, action: str, target: str | None, result: str) -> None:
        with self.tx() as db:
            db.execute(
                "INSERT INTO audit (ts, actor, action, target, result) VALUES (?, ?, ?, ?, ?)",
                (iso(utcnow()), actor, action, target, result),
            )

    def audit_rows(self, limit: int = 100) -> list[sqlite3.Row]:
        return self._all("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (limit,))

    def add_diagnostic(self, person_id: int, text: str) -> None:
        with self.tx() as db:
            db.execute("INSERT INTO diagnostics (person_id, created, text) VALUES (?, ?, ?)", (person_id, iso(utcnow()), text))

    def diagnostics(self, limit: int = 50) -> list[sqlite3.Row]:
        return self._all("SELECT d.id, p.kz, d.created, d.text FROM diagnostics d JOIN persons p ON p.id = d.person_id "
                         "ORDER BY d.id DESC LIMIT ?", (limit,))

    def hit(self, key: str, limit: int, window_s: int = 60) -> bool:
        """Count one hit for key in the current fixed window (at most one day). False once over the limit."""
        ts = int(utcnow().timestamp())
        window = ts - ts % window_s  # window start, epoch seconds
        with self.tx() as db:
            if ts - self._purged >= 60:  # die Suche liest die ganze Tabelle: höchstens einmal je Minute
                self._purged = ts
                db.execute("DELETE FROM rate WHERE window < ?", (ts - 86400,))
            count = db.execute(
                "INSERT INTO rate (key, window, count) VALUES (?, ?, 1) "
                "ON CONFLICT (key, window) DO UPDATE SET count = count + 1 RETURNING count",
                (key, window),
            ).fetchone()[0]
        return count <= limit


def _split_sql(script: str) -> list[str]:
    """Split a migration into statements; trigger bodies end with 'END;'."""
    statements, buf = [], []
    for line in script.strip().splitlines():
        buf.append(line)
        joined = "\n".join(buf).strip()
        if sqlite3.complete_statement(joined):
            statements.append(joined)
            buf = []
    if "\n".join(buf).strip():
        raise ValueError("incomplete SQL statement in migration")
    return statements
