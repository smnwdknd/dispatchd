"""Das ausgelieferte Plugin ist vollständig, und alle Platzhalter sind ersetzt."""
import io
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
