"""Kurator: wendet Ereignisse als Commits auf das Roadmap-Repo an (ohne KI)."""
import os
import re
import subprocess
import threading
from pathlib import Path

from . import roadmap
from .i18n import tr

NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]*$")
EVENT = re.compile(r"^[A-Za-z0-9_.:-]{1,80}$")
PATH_RE = re.compile(r"^projekte/([^/_][^/]*)/([^/]+)/roadmap\.md$")
TASK_DONE = re.compile(r"^\s*- \[[xX]\] (.+)$")
TASK_OPEN = re.compile(r"^\s*- \[ \] (.+)$")
DECISION = re.compile(r"^\s*- (\d{4}-\d{2}-\d{2}):\s*(.+)$")
MAX_TRIES = 3
MAX_HISTORY = 64_000_000  # Byte: mehr Roadmap-Historie liest origins() nicht
# Hint lines of the project template, German and English; the clean-up removes them from a new project.
TEMPLATE_HINTS = re.compile(r"^(Ein bis drei Sätze\.|Datum, was gilt jetzt\.|- \[ \] Nächster Schritt|"  # i18n: ok
                            r"- \d{4}-\d{2}-\d{2}: Entscheidung, Grund\.|"
                            r"One to three sentences\.|Date, what applies now\.|- \[ \] Next step|"
                            r"- \d{4}-\d{2}-\d{2}: Decision, reason\.)\n", re.M)


class GitError(Exception):
    """Git-Fehler ohne Rohausgabe (nur Befehl und Rückgabecode)."""


def _short(t: str, n: int = 200) -> str:
    t = re.sub(r"[\s\x00-\x1f\x7f]+", " ", t).strip()
    return t if len(t) <= n else t[: n - 1].rstrip() + "…"


class Repo:
    def __init__(self, path: str, remote: str | None = None, branch: str = "main"):
        self.path = Path(path)
        self.remote = remote
        self.branch = branch
        self.before_push = None  # Test-Haken: callable(attempt), läuft vor jedem Push
        self._links_gone = False  # Links aus einem älteren Klon einmal je Start entfernen
        self._orig = None  # (HEAD, Herkunft) – einmal je Stand gerechnet
        self._orig_lock = threading.Lock()
        self._head = None  # HEAD, gemerkt bis zum nächsten sync: sonst ein git-Prozess je Aufgabe

    @property
    def ref(self) -> str:
        return f"origin/{self.branch}"

    def git(self, *args: str, cwd: Path | None = None, timeout: int = 30, check: bool = True) -> str:
        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"}
        try:
            # core.symlinks=false: Links aus dem Repo werden einfache Dateien, der Server folgt ihnen nie
            r = subprocess.run(["git", "-c", "core.symlinks=false", *args], cwd=cwd or self.path, env=env, capture_output=True,
                               text=True, encoding="utf-8", errors="replace", timeout=timeout)
        except subprocess.TimeoutExpired:
            if cwd is None:
                self._unlock()
            raise GitError(f"git {args[0]}: timeout") from None
        if check and r.returncode != 0:
            raise GitError(f"git {args[0]}: exit {r.returncode}")
        return r.stdout if r.returncode == 0 else ""

    def _unlock(self) -> None:
        """Sperrdateien eines abgebrochenen git entfernen, sonst scheitert jeder weitere Abgleich.
        Nur nach einem Abbruch und beim Start: alle schreibenden Aufrufe laufen unter der Sperre des Dienstes."""
        for f in (self.path / ".git").rglob("*.lock"):
            f.unlink(missing_ok=True)

    # --- Klon ---
    def ensure(self) -> None:
        if not (self.path / ".git").exists():
            if not self.remote:
                raise GitError("clone: no remote configured")
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.git("clone", "--quiet", "--branch", self.branch, self.remote, str(self.path),
                     cwd=self.path.parent, timeout=120)
        self.git("config", "user.name", "dispatchd")
        self.git("config", "user.email", "dispatchd@localhost")

    def sync(self) -> None:
        self._head = None
        if not self._links_gone:
            self._unlock()
        self.git("fetch", "--quiet", "origin", self.branch, timeout=60)
        if not self._links_gone:
            for d, dirs, files in os.walk(self.path):
                if ".git" in dirs:
                    dirs.remove(".git")
                for n in dirs + files:
                    if os.path.islink(os.path.join(d, n)):
                        os.unlink(os.path.join(d, n))
            self._links_gone = True
        self.git("checkout", "--quiet", "-B", self.branch, self.ref)
        self.git("reset", "--quiet", "--hard", self.ref)
        self.git("clean", "-fdq")
        self._head = None

    # --- Lesen ---
    def projects(self) -> list[dict]:
        changed = {}
        when = None
        for z in self.git("log", "--format=@%cI", "--name-only", "HEAD", "--", "projekte/*/*/roadmap.md",
                          timeout=60, check=False).splitlines():
            if z.startswith("@"):
                when = z[1:]
            elif z and z not in changed:
                changed[z] = when
        out = []
        for f in sorted(self.path.glob("projekte/*/*/roadmap.md")):
            rel = f.relative_to(self.path).as_posix()
            m = PATH_RE.match(rel)
            if not m:
                continue
            folder, slug = m.groups()
            text = f.read_text(encoding="utf-8", errors="replace")  # ein falsches Byte darf nicht alle Projekte sperren
            d = roadmap.parse(text)
            d.update(key=f"{folder}/{slug}", folder=folder, slug=slug, path=rel, changed=changed.get(rel),
                     hints=sorted(roadmap.path_hints(text)))
            out.append(d)
        out.sort(key=lambda d: d["changed"] or "", reverse=True)
        return out

    def timeline(self, days: int = 14) -> list[dict]:
        days = max(1, min(int(days), 90))
        events, st = [], {"time": None, "dispatchd": False, "commit": None, "file": None, "plus": [], "minus": [],
                          "new": False}

        def reset_file():
            st.update(file=None, plus=[], minus=[], new=False)

        def add(kind, text):
            if kind in ("done", "new"):  # nur der Aufgabentext, ohne Kennung und Klammer-Angaben
                m = roadmap.TASK.match("- [ ] " + text)
                text = roadmap._split_meta(m.group(3))[0] if m else text
            f, s = PATH_RE.match(st["file"]).groups()
            events.append({"time": st["time"], "folder": f, "slug": s, "kind": kind,
                           "text": _short(text), "by_server": st["dispatchd"], "commit": st["commit"]})

        def flush():
            if not st["file"] or not PATH_RE.match(st["file"]):
                return
            n = len(events)
            gone = {re.sub(r"\s+", " ", l).strip() for l in st["minus"]}
            heads = {o.group(1)[:30] for x in st["minus"] if (o := TASK_OPEN.match(x))}
            for l in st["plus"]:
                if re.sub(r"\s+", " ", l).strip() in gone:
                    continue
                if (m := TASK_DONE.match(l)):
                    add("done", m.group(1))
                elif (m := TASK_OPEN.match(l)):
                    # reine Textänderung eines bestehenden Punkts ist nicht neu
                    if m.group(1)[:30] in heads:
                        continue
                    add("new", m.group(1))
                elif (m := DECISION.match(l)):
                    add("decision", m.group(2))
            if len(events) == n and not st["new"]:  # nur Fließtext geändert (meist eine Stand-Zeile)
                for l in st["plus"]:  # ponytail: die erste neue Zeile steht für den Commit
                    s = re.sub(r"^\**\d{4}-\d\d-\d\d(?:\s+\d{1,2}:\d\d)?[^:]{0,20}:\**\s*", "", l.strip().lstrip("-* ").strip())
                    if (s and not s.startswith(("#", "|", "---")) and not roadmap.TASK.match(l)
                            and not re.match(r"[a-z][a-z0-9_-]*:\s", s)  # Kopfangabe wie „status: aktiv“
                            and re.sub(r"\s+", " ", l).strip() not in gone):
                        add("stand", s)
                        break

        out = self.git("log", f"--since={days}.days", "--reverse", "--format=@%cI%x09%an%x09%ae%x09%s", "-p",
                       "--unified=0", "--no-color", "HEAD", "--", "projekte/*/*/roadmap.md", timeout=60, check=False)
        for z in out.splitlines():
            if re.match(r"^@\d{4}-", z):
                flush(); reset_file()
                t, an, ae, subj = (z[1:].split("\t", 3) + [""] * 4)[:4]
                st["time"], st["dispatchd"] = t, subj.startswith("dispatchd:")
                st["commit"] = {"author": an, "email": ae, "at": t, "subject": subj}
            elif z.startswith("diff --git"):
                flush(); reset_file()
            elif z.startswith("new file mode"):
                st["new"] = True
            elif z.startswith("+++ "):
                st["file"] = z[6:] if z.startswith("+++ b/") else None
                if st["file"] and PATH_RE.match(st["file"]) and st["new"]:
                    add("project_new", tr("Projekt angelegt"))
            elif z.startswith("+") and not z.startswith("+++"):
                st["plus"].append(z[1:])
            elif z.startswith("-") and not z.startswith("---"):
                st["minus"].append(z[1:])
        flush()
        seen, res = set(), []
        for e in reversed(events):  # neueste zuerst, je (Projekt, Art, Text) nur das letzte
            k = (e["folder"], e["slug"], e["kind"], e["text"])
            if k not in seen:
                seen.add(k)
                res.append(e)
        return res[:400]

    def origins(self) -> dict:
        """Herkunft jeder Aufgabe aus der git-Historie, Schlüssel (Pfad, Aufgabentext).
        made: der Commit, der die Zeile zuerst brachte. took: der Commit, der die heutige Zuständigkeit setzte."""
        with self._orig_lock:
            if self._head is None:
                self._head = self.git("rev-parse", "HEAD", check=False).strip()
            if not self._orig or self._orig[0] != self._head:
                self._orig = (self._head, self._read_origins(self._head))
            return self._orig[1]

    def _lines(self, *args: str, timeout: int = 60):
        """Ausgabe zeilenweise lesen, höchstens MAX_HISTORY Byte: die ganze Historie passt nicht in den Speicher."""
        p = subprocess.Popen(["git", *args], cwd=self.path, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"})
        stop = threading.Timer(timeout, p.kill)
        stop.start()
        try:
            left = MAX_HISTORY
            while left > 0 and (z := p.stdout.readline(left)):
                left -= len(z)
                yield z.decode("utf-8", "replace").rstrip("\r\n")
        finally:
            stop.cancel()
            p.kill()
            p.stdout.close()
            p.wait()

    def _read_origins(self, head: str) -> dict:
        made, took, commit, path = {}, {}, None, None
        for z in self._lines("log", "--reverse", "--format=@%x09%an%x09%ae%x09%aI%x09%s", "-p", "--unified=0",
                             "--no-color", head or "HEAD", "--", "projekte/*/*/roadmap.md"):
            if z.startswith("@\t"):
                _, an, ae, at, subj = (z.split("\t", 4) + [""] * 5)[:5]
                commit = {"author": an, "email": ae, "at": at, "subject": subj}
            elif z.startswith("+++ "):
                path = z[6:] if z.startswith("+++ b/") else None
            elif z.startswith("+") and path and commit and (m := roadmap.TASK.match(z[1:])):
                text, meta = roadmap._split_meta(m.group(3))
                k = (path, re.sub(r"\s+", " ", text).strip())
                made.setdefault(k, commit)  # ponytail: geänderter Aufgabentext gilt als neue Zeile
                if (a := meta["assignee"]) and (k not in took or took[k]["assignee"] != a):
                    took[k] = {**commit, "assignee": a}
        return {k: {"made": v, "took": took.get(k)} for k, v in made.items()}

    # --- Schreiben ---
    def _seen(self, event_id: str) -> bool:
        out = self.git("log", self.ref, "--fixed-strings", f"--grep=Dispatchd-Event: {event_id}",
                       "--format=%B%x01", check=False, timeout=60)
        return any(l.strip() == f"Dispatchd-Event: {event_id}" for l in out.splitlines())

    def _commit_push(self, message: str, build) -> dict:
        """build(): schreibt Dateien und gibt ein Ergebnis-dict zurück, oder ein dict mit 'ok': False."""
        for attempt in range(MAX_TRIES):
            try:
                self.sync()
            except GitError:
                return {"ok": False, "error": "sync_failed"}
            r = build()
            if r.get("_skip"):
                r.pop("_skip")
                return r
            try:
                self.git("add", "-A")
                self.git("-c", "commit.gpgsign=false", "commit", "--quiet", "--no-verify", "-m", message)
                sha = self.git("rev-parse", "HEAD").strip()
                if self.before_push:
                    self.before_push(attempt)
                self.git("push", "--quiet", "origin", f"HEAD:refs/heads/{self.branch}", timeout=60)
                r["commit"] = sha
                return r
            except GitError:
                continue  # abgelehnt: sync setzt zurück, dann neu anwenden
        try:
            self.sync()
        except GitError:
            pass
        return {"ok": False, "error": "push_failed"}

    def apply_event(self, event_id: str, kz: str, project: str, ops: list[dict], today: str,
                    summary: str = "") -> dict:
        if not EVENT.match(event_id or ""):
            return {"ok": False, "error": "bad_event_id"}
        try:
            self.sync()
            if self._seen(event_id):
                return {"ok": True, "duplicate": True}
        except GitError:
            return {"ok": False, "error": "sync_failed"}
        known = [p["key"] for p in self.projects()]
        if project not in known:
            return {"ok": False, "error": "unknown_project", "known": known}
        rel = f"projekte/{project}/roadmap.md"
        msg = f"dispatchd: {_short(kz, 8)} {_short(summary, 60)}".rstrip() + f"\n\nDispatchd-Event: {event_id}\n"

        def build():
            if self._seen(event_id):
                return {"ok": True, "duplicate": True, "_skip": True}
            f = self.path / rel
            try:
                old = f.read_bytes().decode("utf-8")
            except UnicodeDecodeError:  # nie ersetzen und zurückschreiben: das würde fremden Text verändern
                return {"ok": False, "error": "bad_encoding", "_skip": True}
            new, results = roadmap.apply(old, ops, today)
            if not any(r["ok"] for r in results):
                return {"ok": False, "error": "ops_failed", "results": results, "_skip": True}
            if new == old:
                return {"ok": True, "commit": None, "results": results, "_skip": True}
            f.write_bytes(new.encode("utf-8"))
            return {"ok": True, "results": results}

        return self._commit_push(msg, build)

    def create_project(self, folder: str, slug: str, title: str, kz: str, today: str, event_id: str,
                       ai_act: str = "") -> dict:
        if not (NAME.match(folder or "") and NAME.match(slug or "")):
            return {"ok": False, "error": "bad_name"}
        if not EVENT.match(event_id or ""):
            return {"ok": False, "error": "bad_event_id"}
        title = _short(re.sub(r"[\r\n]", " ", title or ""), 80).replace(":", " -") or slug
        rel = Path("projekte") / folder / slug / "roadmap.md"
        msg = f"dispatchd: {_short(kz, 8)} " + tr("neues Projekt {slug}", slug=slug) + f"\n\nDispatchd-Event: {event_id}\n"

        def build():
            if self._seen(event_id):
                return {"ok": True, "duplicate": True, "_skip": True}
            target = self.path / rel
            if target.exists():
                return {"ok": False, "error": "exists", "_skip": True}
            tpl = self.path / "projekte" / "_vorlage" / "roadmap.md"
            if tpl.is_file():
                text = tpl.read_text(encoding="utf-8", errors="replace")
                text = text.replace("<Name>", title).replace("JJJJ-MM-TT", today).replace("YYYY-MM-DD", today)
                text = re.sub(r"^(mitglieder|members):.*$", rf"\1: [{kz}]", text, count=1, flags=re.M)
                if ai_act:  # aus den Startfragen; Werte prüft service._ai_act
                    text = re.sub(r"^ai-act:.*$", f"ai-act: {ai_act}", text, count=1, flags=re.M)
                text = TEMPLATE_HINTS.sub("", text)
                text = re.sub(r"^- " + re.escape(today) + r": (?:Entscheidung|Decision), (?:Grund|reason)\.\n?", "", text, flags=re.M)
            else:
                text = (f"---\n{roadmap.field('projekt')}: {title}\n{roadmap.field('mitglieder')}: [{kz}]\n"
                        f"status: {tr('aktiv')}\n{roadmap.field('angelegt')}: {today}\n"
                        + (f"ai-act: {ai_act}\n" if ai_act else "") + "---\n\n"
                        f"# {title}\n\n" + "\n".join(f"## {tr(s)}\n" for s in ("Ziel", "Stand", "Offen", "Entscheidungen")))
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(text.encode("utf-8"))
            return {"ok": True, "key": f"{folder}/{slug}"}

        return self._commit_push(msg, build)

    def write_plan(self, folder: str, slug: str, render, kz: str, event_id: str) -> dict:
        """Freigegebenes Konzept als Roadmap, ein Commit. render(alter Text) -> (Text, Schritte).
        Ersetzt nur eine leere Roadmap (frisch aus der Vorlage). Gleiche event_id: kein zweiter Commit."""
        if not (NAME.match(folder or "") and NAME.match(slug or "") and EVENT.match(event_id or "")):
            return {"ok": False, "error": "bad_name"}
        rel = Path("projekte") / folder / slug / "roadmap.md"
        msg = f"dispatchd: {_short(kz, 8)} plan {slug}\n\nDispatchd-Event: {event_id}\n"
        out: dict = {}

        def build():
            if self._seen(event_id):
                return {"ok": True, "duplicate": True, "_skip": True}
            target = self.path / rel
            old = target.read_text(encoding="utf-8", errors="replace") if target.exists() else ""
            if old and not roadmap.is_blank(old):
                return {"ok": False, "error": "not_blank", "_skip": True}
            text, steps = render(old)
            out["steps"] = steps
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(text.encode("utf-8"))
            return {"ok": True, "key": f"{folder}/{slug}"}

        r = self._commit_push(msg, build)
        return {**r, "steps": out.get("steps", [])}
