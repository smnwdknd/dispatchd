#!/bin/sh
# Dispatchd: Installer für eine Instanz. Wiederholbar: ein zweiter Lauf aktualisiert die Instanz.
#
#   sh deploy/install.sh --domain dispatchd.example.com --demo --caddy
#
# Optionen:
#   --domain HOST     öffentliche Adresse der Instanz (Pflicht beim ersten Lauf)
#   --dir DIR         Zielordner (Standard /srv/dispatchd)
#   --port N          lokaler Port auf 127.0.0.1 (Standard 8801)
#   --brand NAME      Markenname in Oberfläche und Texten (Standard Dispatchd)
#   --repo URL        Git-Adresse der Projektablage (Schreibrecht nötig)
#   --demo            statt --repo: lokale Demo-Ablage mit Beispielprojekten
#   --caddy           Site in einem vorhandenen Caddy (systemd) eintragen und neu laden
#   --admin KZ:NAME   erste Person mit Admin-Recht anlegen und Einmal-Link ausgeben
#   --files-hint TEXT wo das Team Dateien ablegt (erscheint in Hinweisen an Claude)
set -eu

DIR=/srv/dispatchd; PORT=8801; BRAND=""; DOMAIN=""; REPO=""; DEMO=0; CADDY=0; ADMIN=""; FILES=""
while [ $# -gt 0 ]; do
  case "$1" in
    --domain) DOMAIN=$2; shift 2 ;;
    --dir) DIR=$2; shift 2 ;;
    --port) PORT=$2; shift 2 ;;
    --brand) BRAND=$2; shift 2 ;;
    --repo) REPO=$2; shift 2 ;;
    --demo) DEMO=1; shift ;;
    --caddy) CADDY=1; shift ;;
    --admin) ADMIN=$2; shift 2 ;;
    --files-hint) FILES=$2; shift 2 ;;
    *) echo "Unbekannte Option: $1" >&2; exit 2 ;;
  esac
done

say() { printf '%s\n' "$*"; }
die() { printf 'FEHLER: %s\n' "$*" >&2; exit 1; }
SRC=$(cd "$(dirname "$0")/.." && pwd)
TODAY=$(date +%Y%m%d)

# 1. Voraussetzungen
[ "$(id -u)" = 0 ] || die "Bitte als root ausführen."
command -v docker >/dev/null 2>&1 || die "Docker fehlt."
docker compose version >/dev/null 2>&1 || die "Docker Compose (Plugin) fehlt."
[ -f "$SRC/server/requirements.txt" ] && [ -d "$SRC/server/dispatchd" ] || die "Quellordner unvollständig: $SRC"
case "$PORT" in ''|*[!0-9]*) die "--port muss eine Zahl sein." ;; esac

# 2. Ordner und Quelle
mkdir -p "$DIR/data"
chown 10001:10001 "$DIR/data"; chmod 700 "$DIR/data"
if [ "$SRC" != "$DIR/src" ]; then
  rm -rf "$DIR/src.new"; mkdir -p "$DIR/src.new/server"
  cp -R "$SRC/deploy" "$DIR/src.new/deploy"
  cp -R "$SRC/server/dispatchd" "$DIR/src.new/server/dispatchd"
  cp "$SRC/server/requirements.txt" "$DIR/src.new/server/requirements.txt"
  rm -rf "$DIR/src"; mv "$DIR/src.new" "$DIR/src"
fi
cp "$DIR/src/deploy/compose.yaml" "$DIR/compose.yaml"

# 3. Konfiguration (.env, 0600). Vorhandene Werte bleiben, Optionen überschreiben.
ENV="$DIR/.env"
[ -f "$ENV" ] || (umask 077; : > "$ENV")  # Subshell: die strenge Maske gilt nur für diese Datei
chmod 600 "$ENV"
setenv() {  # setenv KEY VALUE: ersetzt oder ergänzt eine Zeile
  grep -v "^$1=" "$ENV" > "$ENV.tmp" || true
  printf '%s=%s\n' "$1" "$2" >> "$ENV.tmp"
  mv "$ENV.tmp" "$ENV"; chmod 600 "$ENV"
}
getenv() { sed -n "s/^$1=//p" "$ENV" | tail -1; }
[ -n "$DOMAIN" ] && setenv DISPATCHD_BASE_URL "https://$DOMAIN"
[ -n "$(getenv DISPATCHD_BASE_URL)" ] || die "--domain fehlt (erster Lauf)."
DOMAIN=$(getenv DISPATCHD_BASE_URL | sed 's#^https://##')
[ -n "$BRAND" ] && setenv DISPATCHD_BRAND_NAME "$BRAND"
[ -n "$FILES" ] && setenv DISPATCHD_FILES_HINT "$FILES"
setenv DISPATCHD_PORT "$PORT"
setenv DISPATCHD_TRUST_PROXY 1
[ "$DEMO" = 1 ] && setenv DISPATCHD_REPO_REMOTE /data/demo-origin.git
[ -n "$REPO" ] && setenv DISPATCHD_REPO_REMOTE "$REPO"

# 3b. Git über SSH: eigener Schlüssel nur für die Projektablage. Der private Teil bleibt in data/ssh.
case "$(getenv DISPATCHD_REPO_REMOTE)" in
  git@*|ssh://*)
    SSHDIR="$DIR/data/ssh"; KEY="$SSHDIR/id_ed25519"
    HOSTNAME_GIT=$(getenv DISPATCHD_REPO_REMOTE | sed -E 's#^(ssh://)?git@([^:/]+).*#\2#')
    command -v ssh-keygen >/dev/null 2>&1 && command -v ssh-keyscan >/dev/null 2>&1 || die "ssh-keygen und ssh-keyscan fehlen (Paket openssh-client)."
    mkdir -p "$SSHDIR"
    [ -f "$KEY" ] || ssh-keygen -q -t ed25519 -N "" -C "dispatchd@$DOMAIN" -f "$KEY"
    if [ ! -s "$SSHDIR/known_hosts" ]; then
      ssh-keyscan -t ed25519 "$HOSTNAME_GIT" 2>/dev/null > "$SSHDIR/known_hosts" || true
      [ -s "$SSHDIR/known_hosts" ] || die "Der Git-Server $HOSTNAME_GIT antwortet nicht."
      if [ "$HOSTNAME_GIT" = github.com ]; then  # veröffentlichter Fingerabdruck von GitHub (Ed25519)
        ssh-keygen -lf "$SSHDIR/known_hosts" | grep -q 'SHA256:+DiY3wvvV6TuJJhbpZisF/zLDA0zPMSvHdkr4UvCOqU' \
          || { rm -f "$SSHDIR/known_hosts"; die "Der Fingerabdruck von github.com stimmt nicht. Abbruch."; }
      fi
    fi
    chown -R 10001:10001 "$SSHDIR"; chmod 700 "$SSHDIR"; chmod 600 "$KEY"; chmod 644 "$KEY.pub" "$SSHDIR/known_hosts"
    setenv GIT_SSH_COMMAND "ssh -i /data/ssh/id_ed25519 -o IdentitiesOnly=yes -o UserKnownHostsFile=/data/ssh/known_hosts -o StrictHostKeyChecking=yes -o BatchMode=yes"
    ;;
esac

# 4. Port frei? (nur wenn unser Container noch nicht läuft)
cd "$DIR"
if [ -z "$(docker compose ps -q dispatchd 2>/dev/null)" ]; then
  if command -v ss >/dev/null 2>&1 && ss -ltn | grep -q "127.0.0.1:$PORT "; then
    die "Port $PORT ist belegt. Anderen Port mit --port wählen."
  fi
fi

# 5. Bauen und starten
say "Baue das Image ..."
docker compose build --quiet
if [ "$DEMO" = 1 ]; then
  docker compose run --rm --no-deps -T dispatchd python -m dispatchd demo-repo >/dev/null
fi
docker compose up -d --remove-orphans
say "Warte auf den Dienst ..."
i=0
until docker compose exec -T dispatchd python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8790/health', timeout=2)" >/dev/null 2>&1; do
  i=$((i + 1)); [ "$i" -le 30 ] || { docker compose logs --tail 30 dispatchd >&2; die "Der Dienst antwortet nicht."; }
  sleep 2
done

# 6. Reverse Proxy (vorhandener Caddy unter systemd)
if [ "$CADDY" = 1 ]; then
  command -v caddy >/dev/null 2>&1 || die "Caddy fehlt. Ohne --caddy erneut starten und den Proxy selbst einrichten."
  NAME=$(basename "$DIR"); SITE="/etc/caddy/$NAME.caddy"; MAIN=/etc/caddy/Caddyfile
  [ -f "$MAIN" ] || die "$MAIN fehlt."
  cp "$MAIN" "$MAIN.bak-$TODAY"
  [ -f "$SITE" ] && cp "$SITE" "$SITE.bak-$TODAY"
  cat > "$SITE" <<EOF
# $NAME: Dispatchd-Instanz, angelegt vom Installer am $TODAY
$DOMAIN {
	encode zstd gzip
	reverse_proxy 127.0.0.1:$PORT {
		flush_interval -1
	}
	header {
		Strict-Transport-Security "max-age=31536000"
		-Server
	}
}
EOF
  chmod 644 "$SITE"  # der Dienst läuft als Nutzer caddy und muss die Datei lesen
  grep -q "^import $SITE\$" "$MAIN" || printf 'import %s\n' "$SITE" >> "$MAIN"
  # Als der Nutzer prüfen, unter dem der Dienst läuft: so fallen auch falsche Dateirechte auf.
  AS=""; id caddy >/dev/null 2>&1 && command -v runuser >/dev/null 2>&1 && AS="runuser -u caddy --"
  if $AS caddy validate --config "$MAIN" --adapter caddyfile >/dev/null 2>&1 && systemctl reload caddy; then
    :
  else
    cp "$MAIN.bak-$TODAY" "$MAIN"; rm -f "$SITE"
    [ -f "$SITE.bak-$TODAY" ] && cp "$SITE.bak-$TODAY" "$SITE"
    systemctl reload caddy >/dev/null 2>&1 || true
    die "Die Caddy-Konfiguration ließ sich nicht laden. Alle Änderungen sind zurückgenommen, der alte Stand läuft."
  fi
fi

# 7. Erste Admin-Person
if [ -n "$ADMIN" ]; then
  KZ=${ADMIN%%:*}; NAME_P=${ADMIN#*:}
  docker compose exec -T dispatchd python -m dispatchd add-person --kz "$KZ" --name "$NAME_P" --admin >/dev/null 2>&1 || true
  say "Einmal-Link für $NAME_P (7 Tage gültig, nur einmal nutzbar):"
  docker compose exec -T dispatchd python -m dispatchd invite --kz "$KZ"
fi

# 7b. Tägliche Sicherung (Cron auf dem Host) und einmal sofort, mit Restore-Probe
if [ -d /etc/cron.d ]; then
  CRON="/etc/cron.d/$(basename "$DIR")-backup"
  printf '# Dispatchd: taegliche Sicherung und Restore-Probe (angelegt vom Installer)\n17 3 * * * root cd %s && docker compose exec -T dispatchd python -m dispatchd backup >/dev/null && docker compose exec -T dispatchd python -m dispatchd restore-test >/dev/null || logger -t dispatchd "Sicherung oder Restore-Probe fehlgeschlagen"\n' "$DIR" > "$CRON"
  chmod 644 "$CRON"
fi
docker compose exec -T dispatchd python -m dispatchd backup >/dev/null

# 8. Selbstprüfung
say "--- Prüfung ---"
docker compose exec -T dispatchd python -m dispatchd check || say "Hinweis: Die Projektablage ist noch nicht eingerichtet (--repo oder --demo)."
docker compose exec -T dispatchd python -m dispatchd restore-test >/dev/null && say "Sicherung: ok, Restore-Probe bestanden" || say "Sicherung: Restore-Probe NICHT bestanden"
if [ "$CADDY" = 1 ] && command -v curl >/dev/null 2>&1; then
  code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 20 "https://$DOMAIN/health" || true)
  say "https://$DOMAIN/health -> $code"
fi
if [ -f "$DIR/data/ssh/id_ed25519.pub" ]; then
  say "--- Schlüssel für die Projektablage (als Deploy Key mit Schreibrecht eintragen) ---"
  cat "$DIR/data/ssh/id_ed25519.pub"
fi
say "--- Für den Owner der Claude-Organisation ---"
docker compose exec -T dispatchd python -m dispatchd connect-info
say "Fertig."
