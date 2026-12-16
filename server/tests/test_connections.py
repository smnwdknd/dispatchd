"""Verbindungsstatus je Person: Anmeldung je Programm (OAuth) und Meldungen der Hooks."""
import json
from datetime import timedelta

from dispatchd.config import Config
from dispatchd.service import Service
from dispatchd.store import Store, iso, utcnow


def test_levels(tmp_path):
    store = Store(tmp_path / "d.db")
    svc = Service(store, Config.from_env({"DISPATCHD_BASE_URL": "https://d.example.org",
                                          "DISPATCHD_DATA": str(tmp_path), "DISPATCHD_DEV": "1"}))
    store.save_client("code", json.dumps({"client_name": "Claude Code (plugin:dispatchd:dispatchd)"}))
    store.save_client("app", json.dumps({"client_name": "Claude"}))
    ids = {kz: store.add_person(kz, kz) for kz in ("OK", "ST", "AP", "EX", "NO")}

    def connect(kz, client):
        with store.tx() as db:
            dev, _ = store._create_device(db, ids[kz], "x")
        store.issue_tokens(f"f-{kz}-{client}", client, ids[kz], dev, ["dispatchd"], None)

    connect("OK", "code")
    store.touch_session("s1", ids["OK"])                      # Hook hat sich gemeldet
    connect("ST", "code")
    store.touch_session("s2", ids["ST"])
    store.db.execute("UPDATE sessions SET last_seen = ? WHERE session_id = 's2'", (iso(utcnow() - timedelta(days=9)),))
    connect("AP", "app")                                      # nur Claude-App, kein Plugin
    connect("EX", "code")
    store.db.execute("UPDATE oauth_tokens SET revoked_at = ? WHERE person_id = ?", (iso(utcnow()), ids["EX"]))

    c = svc.connections()
    assert {k: c.get(k, {}).get("level", "none") for k in ids} == \
        {"OK": "ok", "ST": "silent", "AP": "app", "EX": "expired", "NO": "none"}
    assert c["AP"]["app_at"] and not c["AP"]["code_at"]
