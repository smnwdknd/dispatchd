---
name: leitstand-einrichten
description: Richtet die lokale Übersicht von {{BRAND_NAME}} in der Claude-App ein (früher „Leitstand“) (eigene Kopie der Seite, eigene Datenbank). Nur nutzen, wenn die Begrüßung von {{BRAND_NAME}} den Leitstand als freigeschaltet nennt und der Nutzer die Einrichtung will ("Leitstand einrichten", "richte mir den Leitstand ein"). Nie ungefragt starten. Auch bei „Team-Projekte im Leitstand anmelden“ oder „neu anmelden“: dann nur Abschnitt 7, Punkt 4.
---

# {{BRAND_NAME}}-Übersicht einrichten

Der Leitstand ist eine eigene Seite des Nutzers in der Claude-App. Er zeigt seine Produkte (je Sektion der Seitenleiste eine Kachel), den Live-Status seiner Sessions, die Lage seiner Projekte und die gemeinsamen Team-Projekte mit Kollegen (Ziel, Stand, Aufgaben, Chat; Daten vom {{BRAND_NAME}}-Server über den Helfer). Die Seite gehört dem Nutzer, ist privat und hat eine eigene Datenbank.

Grundregeln:
- Der Agent räumt nichts auf. Er schreibt erst nach dem Ja des Nutzers, und nur in die Datenbank der neuen Kopie.
- Nichts aus der Inventur geht an den {{BRAND_NAME}}-Server, in eine Nachricht oder an andere Personen.
- Nie Sessions verschieben, archivieren oder umbenennen.
- macOS und Windows. Auf Windows heißt der Python-Befehl `python` statt `python3`. Geht `python` nicht, aber `py -3`: überall `py -3` nehmen.
- Schlägt ein Schritt fehl: den Nutzer fragen, ob ein Fehlerbericht an die Admins darf. Bei Ja das Tool `diagnose` von {{BRAND_NAME}} aufrufen (Betriebssystem, App-Version, Schritt, Fehlermeldung, Inhalt von `~/.dispatchd/finder-diagnose.jsonl`). Nie Zugangsdaten oder Gesprächsinhalte mitschicken.

## Dateien (im Ordner dieses Skills)

Pfad: `${CLAUDE_PLUGIN_ROOT}/skills/leitstand-einrichten/`. Ist die Variable leer: `ls -dt ~/.claude/plugins/cache/*/{{PLUGIN_NAME}}/*/skills/leitstand-einrichten | head -1`.

| Datei | Zweck |
|---|---|
| `leitstand-vorlage.html` | die Seite, ohne Daten. Wird unverändert veröffentlicht. |
| `inventur.py` | liest Metadaten des Rechners, schreibt JSON auf stdout oder mit `--aus` in eine Datei. Nur lesend. Lässt das Firmen-Repo aus. |
| `finder_relay.py` | lokaler Helfer `finder`: Live-Status der Sessions, Session öffnen. Nur lesend. |
| `finder_eintragen.py` | trägt `finder` in die Config der Claude-App ein (Sicherung vorher, nur bei beendeter App) |

## 1 Annahmen prüfen

**Zuerst den Ort der Session prüfen, vor allem anderen.** Die Einrichtung geht nur in einer lokalen Session im Code-Tab der Claude-App. Im Terminal (auch mit Remote Control) und in der Cloud fehlen die Werkzeuge. Prüfe, ob `list_sections` und `list_sessions` vorhanden sind. Sind sie nur als nachladbar gelistet, lade sie mit `ToolSearch`. Fehlt eines: sofort abbrechen, nichts anlegen, keinen Ersatzweg suchen, keine Diagnose anbieten. Gib dem Nutzer nur diesen Text:

> Die Einrichtung geht nur in der Claude-App, nicht im Terminal und nicht in der Cloud. Öffne die Claude-App, geh auf den Tab „Code“, starte dort eine neue Session auf diesem Rechner und schreib: „Leitstand einrichten“.

Eine Zeile an den Nutzer: `hostname`, Betriebssystem mit Version, Claude-App läuft, Code-Tab offen. Ohne App-Fenster geht `list_sections` nicht.

Windows: `python --version` prüfen, sonst `py -3 --version`. Gehen beide nicht oder öffnet sich der Microsoft Store: dem Nutzer `winget install -e --id Python.Python.3.12` geben, danach ein neues Terminal öffnen.

Dann `status` mit `scope: "leitstand"` aufrufen. Lehnt {{BRAND_NAME}} ab: abbrechen, die Einrichtung ist nicht freigeschaltet.

## 2 Inventur (lesend)

1. `list_sections` aufrufen, Ergebnis als `sektionen.json` in den Scratchpad.
2. `python3 <Skill-Ordner>/inventur.py --tage 60 --sektionen <scratchpad>/sektionen.json --aus <scratchpad>/inventur.json` (Windows: `python`)
3. Feld `hinweise` lesen. Sieht ein Treffer nach Zugangsdaten aus: den Treffer nicht weitergeben, dem Nutzer nur den Pfad nennen. Bei `FEHLER: … Schlüsselmuster` abbrechen.
4. Die Datei bleibt im Scratchpad.

Firmenprojekte kommen nur aus {{BRAND_NAME}} (`status` mit `scope: "leitstand"`: `key`, `slug`, `title`, `roadmap`). Die Inventur liefert nur Sektionen, Sessions und die privaten oder lokalen Projekte des Nutzers.

## 3 Kandidaten bilden

- Grundeinheit ist die **Sektion**. Produkt = Sektion.
- Jede bestehende Sektion wird ein Kandidat. Projekt dazu: ein {{BRAND_NAME}}-Projekt oder eine Roadmap aus der Inventur, deren Name ein Wort mit dem Sektionsnamen **oder** mit den Titeln der Sessions dieser Sektion teilt (`list_sessions`, `group.name`). Der Treffer ist nur ein Vorschlag, der Nutzer bestätigt. Kein Treffer → leer.
- Projekte ohne passende Sektion werden nur Kandidaten, wenn ihr Name in **≥ 2 Session-Titeln** der letzten 60 Tage vorkommt. Vermerk „Sektion fehlt“.
- `slug`: bei {{BRAND_NAME}}-Projekten der `slug` aus `status`, sonst leer.
- `roadmap`: bei {{BRAND_NAME}}-Projekten der lokale Pfad der Arbeitskopie, falls vorhanden, sonst leer. Bei lokalen Roadmaps der Pfad aus der Inventur (relativ zu `~`).
- `f` (Firma): {{BRAND_NAME}}-Projekte bekommen `firm` aus `status`. Lokale Roadmaps: Frontmatter `firma`, sonst „?“. Nicht raten.
- Repos und Cloud-Ordner dienen nur als Beleg für „aktuell“ und für Stichwörter `vor`. Sie werden keine eigenen Kandidaten.
- `hue`: gleichmäßig verteilen (`round(i*360/n)`), Rot bei 0–15 meiden.
- Höchstens 12 Produkte vorschlagen. Rest als Bereich.

## 4 Bestätigung (Nutzer, per Klick)

Eine Tabelle im Chat, dann `AskUserQuestion` (multiSelect) in Blöcken zu 4:

| Spalte | Vorgabe |
|---|---|
| aufnehmen | an; **aus bei `f:Privat`** |
| Produkt oder Bereich | Produkt, wenn Roadmap aktuell und ≥ 2 Sessions |
| Firma | aus Schritt 3, „?“ wählt der Nutzer |

Danach getrennt fragen, jede Frage einzeln. Der Nutzer darf alles selbst anschalten:
1. Fehlende Sektionen in der Seitenleiste anlegen? (`create_section`, nur Anlegen, kein Verschieben)
2. Helfer `finder` eintragen? (Live-Status, Session öffnen; braucht einen Neustart der App)
3. Täglicher Lauf: gibt es noch nicht. Nicht anbieten, keinen eigenen Lauf erfinden.

## 5 Kopie anlegen

1. `publish_files` ohne `slug`, Titel „Leitstand“, Icon `chart`, Datei `<Skill-Ordner>/leitstand-vorlage.html` als `index.html`. Aus dem Konto des Nutzers.
2. `declare_capabilities`: `db`, `desktop`, `user`, und `mcp` mit `host:finder` (`session_oeffnen`, `sessions_live`, `team`, `team_projekt`, `team_aktion`) nur bei Ja zu Frage 2.
3. Die Kopie ist privat. Teilen nur auf Wunsch des Nutzers, und nur er selbst teilt.

## 6 Datenbank füllen

`konfig/sektionen` mit `set`: `{list:[{p, slug, f, produkt, hue, roadmap, vor:[…]}], stand, quelle:"einrichtung"}`. Nur die angehakten Kandidaten, Reihenfolge = Reihenfolge der Kacheln, `stand` = jetzt.

| Feld | Bedeutung |
|---|---|
| `p` | Name der Sektion in der Seitenleiste |
| `slug` | wie in {{BRAND_NAME}}, sonst leer |
| `f` | Firma |
| `produkt` | `true` = farbige Kachel, `false` = grauer Bereich |
| `hue` | Farbton 0–359 |
| `roadmap` | Pfad relativ zu `~`, oder leer |
| `vor` | Stichwörter für Vorschläge im Eingang |

Der erste Lauf „Lage“ gehört noch nicht zu diesem Skill. Sag dem Nutzer, dass die Lage-Ansicht bis dahin leer bleibt.

## 7 Helfer (nur bei Ja zu Frage 2)

Ob die App Plugin-Server für Seiten als `host:` anbietet, ist ungeprüft. Deshalb kommt `finder` in die Config der App. Der Eintrag geht nur bei beendeter App, also macht ihn der Nutzer im Terminal:
1. Probe: `python3 <Skill-Ordner>/finder_eintragen.py --probe`. Meldet sie einen anderen Eintrag `finder`: abbrechen, nichts ändern, dem Nutzer den Befund nennen.
2. Dem Nutzer diese Schritte geben: App ganz beenden (macOS: ⌘Q oder Dock; Windows: Symbol im Infobereich → Beenden), im Terminal `python3 <Skill-Ordner>/finder_eintragen.py` ausführen (Windows: `python`), App neu starten.
3. Das Skript sichert die Config vorher (`*.bak-<Zeit>`), kopiert den Helfer nach `~/.dispatchd/` und führt den Selbsttest aus.
4. Team-Projekte anmelden, auch später auf Wunsch: Der Nutzer startet `python3 <Skill-Ordner>/team_anmelden.py {{BASE_URL}}` (Windows: `python`). Der Browser öffnet die Anmeldeseite, der Nutzer bestätigt dort selbst. Der Zugang hat nur die Rechte dieser Person. Meldet die Seite eine abgelaufene Anmeldung: derselbe Befehl mit `--neu`. Ohne diesen Schritt zeigt „Team-Projekte“ nur einen Hinweis.

## 8 Gate

- Seite der Kopie öffnen: Kacheln = angehakte Produkte in derselben Reihenfolge, keine Konsolenfehler.
- Navigation zeigt nur Products, Team-Projekte, Lage, Sessions.
- Bei Helfer: Fußzeile zeigt „Live“.

## Grenzen

- Kein Weg zu Projekten anderer: Firmenprojekte nur über `status` (eigene und Teamprojekte). Fremde Kürzel-Ordner im Firmen-Repo nie lesen oder schreiben.
- Nie Daten des Nutzers an andere Personen oder in fremde Artefakte.
- Windows ist nur simuliert getestet. Fehler dort immer per `diagnose` melden (nach Ja des Nutzers).
