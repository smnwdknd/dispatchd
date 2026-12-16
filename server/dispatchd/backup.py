"""Sicherung und Restore-Probe. Eine Sicherung ist ein tar.gz mit einer konsistenten Kopie der
Datenbank (SQLite-Backup-API), dem Server-Schlüssel und der Sperrliste. Rechte 0600."""

from __future__ import annotations

import io
import os
import sqlite3
import tarfile
import tempfile
from datetime import datetime
from pathlib import Path

from dispatchd.config import Config

KEEP = 14


def backup(config: Config, keep: int = KEEP) -> Path:
    target_dir = config.data / "backups"
    target_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(target_dir, 0o700)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")  # Mikrosekunden: zwei Läufe in einer Sekunde
    out = target_dir / f"dispatchd-{stamp}.tar.gz"
    with tempfile.TemporaryDirectory(dir=target_dir) as tmp:
        copy = Path(tmp) / "dispatchd.db"
        src = sqlite3.connect(config.db_path)
        dst = sqlite3.connect(copy)
        try:
            src.backup(dst)  # konsistent, auch während der Server schreibt
        finally:
            dst.close()
            src.close()
        fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as raw, tarfile.open(fileobj=raw, mode="w:gz") as tar:
            tar.add(copy, arcname="dispatchd.db")
            for name in ("secret.key", "blocklist.txt"):
                f = config.data / name
                if f.exists():
                    tar.add(f, arcname=name)
    for old in sorted(target_dir.glob("dispatchd-*.tar.gz"))[:-keep]:
        old.unlink()
    return out


def restore_test(config: Config) -> dict:
    """Spielt die neueste Sicherung in einen leeren Ordner ein und prüft sie gegen den laufenden Stand."""
    files = sorted((config.data / "backups").glob("dispatchd-*.tar.gz"))
    if not files:
        return {"ok": False, "error": "no_backup"}
    latest = files[-1]
    with tempfile.TemporaryDirectory() as tmp:
        with tarfile.open(latest, "r:gz") as tar:
            tar.extractall(tmp, filter="data")
        db = sqlite3.connect(Path(tmp) / "dispatchd.db")
        try:
            integrity = db.execute("PRAGMA integrity_check").fetchone()[0]
            counts = {t: db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                      for t in ("persons", "devices", "events", "proposals", "audit")}
            version = db.execute("PRAGMA user_version").fetchone()[0]
        finally:
            db.close()
        has_key = (Path(tmp) / "secret.key").exists()
    live = sqlite3.connect(config.db_path)
    try:
        live_persons = live.execute("SELECT COUNT(*) FROM persons").fetchone()[0]
        live_version = live.execute("PRAGMA user_version").fetchone()[0]
    finally:
        live.close()
    ok = integrity == "ok" and has_key and (counts["persons"] > 0 or live_persons == 0) \
        and counts["persons"] <= live_persons \
        and version == live_version
    return {"ok": ok, "file": latest.name, "integrity": integrity, "secret_key": has_key, "counts": counts,
            "schema": version, "live_persons": live_persons, "live_schema": live_version,
            "age_hours": round((datetime.now().timestamp() - latest.stat().st_mtime) / 3600, 1)}
