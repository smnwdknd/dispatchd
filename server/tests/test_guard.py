import pytest

from dispatchd import guard

SECRETS = ["key ghp_abc123", "github_pat_11AAA", "sk-proj1234", "AKIAIOSFODNN7EXAMPLE", "acss_xyz", "acs_x",
           "-----BEGIN RSA PRIVATE KEY-----", "Passwort: hunter2", "token=abc", "SECRET = zzz"]


@pytest.mark.parametrize("t", SECRETS)
def test_secret_hit(t):
    assert guard.check([t]) == [{"rule": "secret", "index": 0}]


@pytest.mark.parametrize("t", ["Das task-Board ist fertig", "Token-Verwaltung besprochen", "Passwort wurde geändert",
                               "Mask-Layout"])
def test_secret_miss(t):
    assert guard.check([t]) == []


def test_blocklist():
    bl = ["Müller GmbH", "Äther"]
    assert guard.check(["Treffen mit müller   gmbh heute"], bl) == [{"rule": "blocklist", "index": 0}]
    assert guard.check(["x", "der ÄTHER"], bl) == [{"rule": "blocklist", "index": 1}]
    assert guard.check(["Bäther und Ätherisch"], bl) == []
    assert guard.check(["alles ok"], bl) == []
    assert guard.check(["Müller"], ["Müller GmbH", ""]) == []


def test_params():
    for t in ["bei 120 °C", "50µm Abstand", "5 mm/s", "2,5 bar", "95%"]:
        assert guard.check([t], params=True) == [{"rule": "param", "index": 0}], t
        assert guard.check([t], params=False) == []
    assert guard.check(["Version 2 von 3, Gate G1"], params=True) == []


def test_limits():
    assert guard.check(["a" * 301]) == [{"rule": "too_long", "index": 0}]
    assert guard.check(["a" * 300]) == []
    assert guard.check(["a"] * 13) == [{"rule": "too_many", "index": 12}]
    assert guard.check(["a"] * 12) == []
    assert guard.check(["abcd"], max_len=3) == [{"rule": "too_long", "index": 0}]


def test_message_has_no_match():
    texts = ["Müller GmbH meldet sk-secret99 und 120 °C"]
    v = guard.check(texts, ["Müller GmbH"], params=True)
    assert {x["rule"] for x in v} == {"secret", "blocklist", "param"}
    for lang in ("de", "en"):
        m = guard.message(v, lang)
        assert m and "Müller" not in m and "sk-secret99" not in m and "120" not in m
    assert guard.message([]) == ""
