"""Das ausgelieferte Plugin ist vollständig, und alle Platzhalter sind ersetzt."""
import io
import re
import zipfile

from dispatchd import plugin_pack
from dispatchd.config import Config


def test_plugin_is_complete_and_has_no_placeholders(tmp_path):
    cfg = Config.from_env({"DISPATCHD_BASE_URL": "https://example.org", "DISPATCHD_DATA": str(tmp_path)})
    data, _ = plugin_pack.build(cfg)
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        files = {n: z.read(n).decode("utf-8") for n in z.namelist()}
    skill = "skills/leitstand-einrichten/"
    for n in ("SKILL.md", "inventur.py", "finder_relay.py", "finder_eintragen.py", "leitstand-vorlage.html"):
        assert skill + n in files, n
    assert [n for n, t in files.items() if "{{" in t] == []


def _files(tmp_path, lang):
    cfg = Config.from_env({"DISPATCHD_BASE_URL": "https://example.org", "DISPATCHD_DATA": str(tmp_path),
                           "DISPATCHD_LANG": lang})
    data, _ = plugin_pack.build(cfg)
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        return {n: z.read(n).decode("utf-8") for n in z.namelist()}


def test_german_package_ships_the_original_skills_only(tmp_path):
    files = _files(tmp_path, "de")
    assert [n for n in files if n.endswith(".en.md")] == []
    assert "skills/leitstand-einrichten/SKILL.md" in files
    assert "neues Projekt mit Anni" in files["skills/projekt-konzept/SKILL.md"]


def test_english_package_has_english_skills_and_no_german(tmp_path):
    from dispatchd import i18n
    try:
        i18n.use("en")
        files = _files(tmp_path, "en")
    finally:
        i18n.use("de")
    assert "skills/projekt-konzept/SKILL.md" in files and "skills/team-report/SKILL.md" in files
    assert [n for n in files if n.endswith(".en.md")] == []
    assert [n for n in files if "leitstand-einrichten" in n] == []
    assert [n for n, t in files.items() if "{{" in t] == []
    assert [n for n, t in files.items() if re.search(r"[äöüßÄÖÜ„]", t)] == []
    assert "new project with Anni" in files["skills/projekt-konzept/SKILL.md"]
    assert files[".mcp.json"] and files["hooks/hooks.json"]  # shared files stay


def test_confidential_terms_reach_the_skills(tmp_path):
    env = {"DISPATCHD_BASE_URL": "https://example.org", "DISPATCHD_DATA": str(tmp_path)}
    read = lambda cfg: zipfile.ZipFile(io.BytesIO(plugin_pack.build(cfg)[0])).read("skills/team-report/SKILL.md").decode()
    assert "Trade secrets, Rezepte, passwords" in read(Config.from_env({**env, "DISPATCHD_CONFIDENTIAL": "Rezepte"}))
    assert "Trade secrets, passwords" in read(Config.from_env(env))
