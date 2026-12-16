import tarfile

from dispatchd.backup import backup, restore_test
from dispatchd.config import Config
from dispatchd.store import Store


def test_backup_and_restore_test(tmp_path):
    config = Config.from_env({"DISPATCHD_BASE_URL": "http://localhost:8790", "DISPATCHD_DATA": str(tmp_path),
                              "DISPATCHD_DEV": "1"})
    assert restore_test(config) == {"ok": False, "error": "no_backup"}
    store = Store(config.db_path)
    store.add_person("AB", "Anna Berg", "admin")
    config.secret_key()
    out = backup(config)
    assert oct(out.stat().st_mode & 0o777) == "0o600"
    assert set(tarfile.open(out).getnames()) == {"dispatchd.db", "secret.key"}
    r = restore_test(config)
    assert r["ok"] and r["integrity"] == "ok" and r["counts"]["persons"] == 1 and r["secret_key"]
    # eine Sicherung mit mehr Personen als der laufende Stand ist verdächtig
    store.db.execute("DELETE FROM persons")
    assert restore_test(config)["ok"] is False
    # Aufbewahrung
    for i in range(3):
        (tmp_path / "backups" / f"dispatchd-2000010{i}-000000.tar.gz").write_bytes(b"x")
    backup(config, keep=2)
    assert len(list((tmp_path / "backups").glob("*.tar.gz"))) == 2
    # Neue Instanz ohne Personen: eine leere Sicherung ist in Ordnung
    assert restore_test(config)["ok"]
