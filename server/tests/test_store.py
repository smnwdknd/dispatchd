"""Store: schema, hashing of secrets, single use, rotation, append-only journal."""

from __future__ import annotations

import sqlite3

import pytest

from datetime import UTC, datetime, timedelta

from dispatchd.store import REUSE_GRACE, Store, digest


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "dispatchd.db")
    yield s
    s.close()


def test_schema_version_and_reopen(tmp_path):
    s = Store(tmp_path / "x.db")
    assert s.schema_version() == 9
    assert s.db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert s.db.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    s.add_person("CD", "Clara")
    s.close()
    s2 = Store(tmp_path / "x.db")  # migration is not re-applied
    assert s2.schema_version() == 9 and s2.person_by_kz("cd")["name"] == "Clara" and s2.person_by_kz("cd")["leitstand"] == 0
    s2.close()


def test_person_validation(store):
    with pytest.raises(ValueError):
        store.add_person("S1", "x")
    with pytest.raises(ValueError):
        store.add_person("CD", "x", role="root")
    store.add_person("cd", "Clara", "admin")
    with pytest.raises(sqlite3.IntegrityError):
        store.add_person("CD", "Other")


def test_secrets_are_stored_only_as_hashes(store, tmp_path):
    pid = store.add_person("CD", "Clara")
    invite = store.create_invite(pid)
    _, device_id, cookie = store.redeem_invite(invite)
    code = store.create_link_code(pid, device_id)
    store.save_client("c1", "{}")
    access, refresh = store.issue_tokens("fam", "c1", pid, device_id, ["dispatchd"], None)
    store.db.execute("PRAGMA wal_checkpoint(FULL)")
    raw = (tmp_path / "dispatchd.db").read_bytes()
    for secret in (invite, cookie, code, access, refresh):
        assert secret.encode() not in raw
    assert store.db.execute("SELECT COUNT(*) FROM invites WHERE token_hash = ?", (digest(invite),)).fetchone()[0] == 1


def test_invite_single_use_and_inactive_person(store):
    pid = store.add_person("CD", "Clara")
    token = store.create_invite(pid)
    assert store.redeem_invite(token) is not None
    assert store.redeem_invite(token) is None
    other = store.create_invite(pid)
    store.set_person_active(pid, False)
    assert store.invite_person(other) is None and store.redeem_invite(other) is None


def test_device_cookie_and_revocation(store):
    pid = store.add_person("CD", "Clara")
    _, device_id, cookie = store.redeem_invite(store.create_invite(pid))
    assert store.device_by_cookie(cookie)["kz"] == "CD"
    assert store.device_by_cookie("wrong") is None
    store.save_client("c1", "{}")
    access, _ = store.issue_tokens("fam", "c1", pid, device_id, ["dispatchd"], None)
    assert store.revoke_device(device_id)
    assert store.device_by_cookie(cookie) is None
    assert store.access_token(access) is None
    with pytest.raises(PermissionError):
        store.issue_tokens("fam2", "c1", pid, device_id, ["dispatchd"], None)


def test_refresh_rotation_detects_reuse(store):
    pid = store.add_person("CD", "Clara")
    _, device_id, _ = store.redeem_invite(store.create_invite(pid))
    store.save_client("c1", "{}")
    access, refresh = store.issue_tokens("fam", "c1", pid, device_id, ["dispatchd"], None)
    assert store.rotate_refresh(refresh) is not None
    access2, refresh2 = store.issue_tokens("fam", "c1", pid, device_id, ["dispatchd"], None)
    # a second session renews with the same token in the same moment: allowed, nothing revoked
    assert store.refresh_token(refresh) is not None and store.rotate_refresh(refresh) is not None
    assert store.access_token(access2) is not None
    # the same token again after the grace window: reuse, the family dies, the audit log says so
    old = (datetime.now(UTC) - REUSE_GRACE - timedelta(seconds=5)).replace(microsecond=0).isoformat()
    store.db.execute("UPDATE oauth_tokens SET used_at = ? WHERE token_hash = ?", (old, digest(refresh)))
    assert store.rotate_refresh(refresh) is None
    assert store.access_token(access2) is None and store.refresh_token(refresh2) is None
    assert store.access_token(access) is None
    assert [r["action"] for r in store.audit_rows()].count("token.reuse") == 1


def test_refresh_grace_window_does_not_move(store):
    pid = store.add_person("CD", "Clara")
    _, device_id, _ = store.redeem_invite(store.create_invite(pid))
    store.save_client("c1", "{}")
    _, refresh = store.issue_tokens("fam", "c1", pid, device_id, ["dispatchd"], None)
    old = (datetime.now(UTC) - REUSE_GRACE - timedelta(seconds=5)).replace(microsecond=0).isoformat()
    store.db.execute("UPDATE oauth_tokens SET used_at = ? WHERE token_hash = ?", (old, digest(refresh)))
    assert store.refresh_token(refresh) is None  # presenting it alone already revokes
    assert store.db.execute("SELECT used_at FROM oauth_tokens WHERE token_hash = ?",
                            (digest(refresh),)).fetchone()[0] == old


def test_link_code_single_use(store):
    pid = store.add_person("CD", "Clara")
    _, device_id, _ = store.redeem_invite(store.create_invite(pid))
    code = store.create_link_code(pid, device_id)
    assert len(code) == 8 and code.isdigit()
    assert store.redeem_link_code("1234") is None
    assert store.redeem_link_code(f"{code[:4]} {code[4:]}") is not None
    assert store.redeem_link_code(code) is None


def test_events_are_append_only(store):
    pid = store.add_person("CD", "Clara")
    store.db.execute(
        "INSERT INTO events (ts, person_id, kind, payload) VALUES ('2026-11-12T10:00:00+00:00', ?, 'report', '{}')",
        (pid,),
    )
    store.db.execute("UPDATE events SET status = 'applied', result = '{}'")  # status may change
    with pytest.raises(sqlite3.IntegrityError):
        store.db.execute("UPDATE events SET payload = '{\"x\":1}'")
    with pytest.raises(sqlite3.IntegrityError):
        store.db.execute("DELETE FROM events")


def test_audit_is_append_only(store):
    store.audit("cli", "person.add", "person:1", "ok")
    assert store.audit_rows()[0]["action"] == "person.add"
    with pytest.raises(sqlite3.IntegrityError):
        store.db.execute("DELETE FROM audit")


def test_rate_limit_window(store):
    assert all(store.hit("k", 3) for _ in range(3))
    assert not store.hit("k", 3)
    assert store.hit("other", 3)
