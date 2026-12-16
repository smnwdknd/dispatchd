"""Projekt einer Sitzung aus dem Arbeitsordner (Punkt 4)."""
from dispatchd.roadmap import path_hints
from dispatchd.service import Service


def P(key, hints=()):
    return {"key": key, "slug": key.split("/")[1], "hints": sorted(hints)}


def test_tiers():
    sw = [P("CD/alpha"), P("CD/etiketten", path_hints("> Code: `~/Code/acme-workspace/label-tool`")),
          P("CD/wallbox", path_hints("Auswertung: `~/Code/acme-workspace/analyse-hub/a.py`"))]
    oc = [P("AB/webshop-relaunch"), P("AB/messe-stand"), P("AB-CD/messe-stand")]
    r = Service.resolve_project
    assert r("/Users/x/Code/acme-projekte/projekte/CD/alpha/doku", sw)[:2] == ("CD/alpha", "pfad")
    assert r(r"D:\Projekte\230_Webshop-Relaunch\src", oc)[0] == "AB/webshop-relaunch"   # Windows, Nummer davor
    assert r("/Users/x/Code/acme-workspace/label-tool/relay", sw)[0] == "CD/etiketten"  # Ordner aus „Code:“
    assert r("/Users/x/Code/acme-workspace/analyse-hub", sw)[0] is None                    # nur erwähnt, kein Arbeitsort
    assert r(r"D:\Projekte\160_Messe-Stand", oc) == (None, "ordnername", ["AB-CD/messe-stand", "AB/messe-stand"])
    assert r("/Users/x/Code/acme-workspace", sw)[0] is None and r("", sw)[0] is None
    # ein Ordner, den mehrere Roadmaps nennen, zählt für keine; fremde Roadmaps zählen mit
    other = P("AB/fremd", ["~/code/acme-workspace/label-tool"])
    assert r("/Users/x/Code/acme-workspace/label-tool", sw, sw + [other])[0] is None
    assert r("/Users/x/Code/acme-workspace/label-tool", [other], sw + [other])[0] is None
