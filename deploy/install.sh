#!/bin/sh
# Dispatchd: installer for one instance. Safe to repeat: a second run updates the instance.
#
#   sh deploy/install.sh --domain dispatchd.example.com --demo --caddy
#
# Options:
#   --domain HOST     public address of the instance (required on the first run)
#   --dir DIR         target folder (default /srv/dispatchd)
#   --port N          local port on 127.0.0.1 (default 8801)
#   --brand NAME      brand name in the interface and in texts (default Dispatchd)
#   --lang en|de      language of the instance (DISPATCHD_LANG). Default for a first install: en.
#                     An existing instance without DISPATCHD_LANG stays German unless you pass --lang.
#   --repo URL        Git address of the project repository (write access needed)
#   --demo            instead of --repo: local demo repository with sample projects
#   --caddy           add the site to an existing Caddy (systemd) and reload it
#   --admin KZ:NAME   create the first person with admin rights and print a one-time link
#   --confidential TEXT what must never appear in reports, besides secrets and names (hint to Claude)
#   --files-hint TEXT where the team stores files (appears in hints to Claude)
set -eu

DIR=/srv/dispatchd; PORT=8801; BRAND=""; DOMAIN=""; REPO=""; DEMO=0; CADDY=0; ADMIN=""; FILES=""; CONF=""; LANGOPT=""
while [ $# -gt 0 ]; do
  case "$1" in
    --domain) DOMAIN=$2; shift 2 ;;
    --dir) DIR=$2; shift 2 ;;
    --port) PORT=$2; shift 2 ;;
    --brand) BRAND=$2; shift 2 ;;
    --lang) LANGOPT=$2; shift 2 ;;
    --repo) REPO=$2; shift 2 ;;
    --demo) DEMO=1; shift ;;
    --caddy) CADDY=1; shift ;;
    --admin) ADMIN=$2; shift 2 ;;
    --confidential) CONF=$2; shift 2 ;;
    --files-hint) FILES=$2; shift 2 ;;
    *) echo "Unknown option: $1" >&2; exit 2 ;;
  esac
done
case "$LANGOPT" in ''|en|de) ;; *) echo "--lang must be en or de." >&2; exit 2 ;; esac

say() { printf '%s\n' "$*"; }
die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }
SRC=$(cd "$(dirname "$0")/.." && pwd)
TODAY=$(date +%Y%m%d)

# 1. Requirements
[ "$(id -u)" = 0 ] || die "Please run as root."
command -v docker >/dev/null 2>&1 || die "Docker is missing."
docker compose version >/dev/null 2>&1 || die "Docker Compose (plugin) is missing."
[ -f "$SRC/server/requirements.txt" ] && [ -d "$SRC/server/dispatchd" ] || die "Source folder is incomplete: $SRC"
case "$PORT" in ''|*[!0-9]*) die "--port must be a number." ;; esac
# Check the address before anything changes: a typo must not break a running instance.
case "$DOMAIN" in *[!A-Za-z0-9.:-]*|[.:-]*) die "--domain must be a host name such as dispatchd.example.com." ;; esac
[ -n "$DOMAIN" ] || [ -f "$DIR/.env" ] || die "--domain is missing (first run)."

# 2. Folders and source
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

# 3. Configuration (.env, 0600). Existing values stay, options override them.
ENV="$DIR/.env"
FRESH=0; [ -f "$ENV" ] || FRESH=1
[ -f "$ENV" ] || (umask 077; : > "$ENV")  # subshell: the strict mask applies to this file only
chmod 600 "$ENV"
setenv() {  # setenv KEY VALUE: replaces or adds a line
  grep -v "^$1=" "$ENV" > "$ENV.tmp" || true
  printf '%s=%s\n' "$1" "$2" >> "$ENV.tmp"
  mv "$ENV.tmp" "$ENV"; chmod 600 "$ENV"
}
getenv() { sed -n "s/^$1=//p" "$ENV" | tail -1; }
[ -n "$DOMAIN" ] && setenv DISPATCHD_BASE_URL "https://$DOMAIN"
[ -n "$(getenv DISPATCHD_BASE_URL)" ] || die "--domain is missing (first run)."
DOMAIN=$(getenv DISPATCHD_BASE_URL | sed 's#^https://##')
[ -n "$BRAND" ] && setenv DISPATCHD_BRAND_NAME "$BRAND"
[ -n "$CONF" ] && setenv DISPATCHD_CONFIDENTIAL "$CONF"
[ -n "$FILES" ] && setenv DISPATCHD_FILES_HINT "$FILES"
# Language: --lang always wins. A first install defaults to en. An existing .env without the line stays German.
if [ -n "$LANGOPT" ]; then
  setenv DISPATCHD_LANG "$LANGOPT"
elif [ "$FRESH" = 1 ]; then
  setenv DISPATCHD_LANG en
fi
setenv DISPATCHD_PORT "$PORT"
setenv DISPATCHD_TRUST_PROXY 1
[ "$DEMO" = 1 ] && setenv DISPATCHD_REPO_REMOTE /data/demo-origin.git
[ -n "$REPO" ] && setenv DISPATCHD_REPO_REMOTE "$REPO"

# 3b. Git over SSH: a separate key just for the project repository. The private part stays in data/ssh.
case "$(getenv DISPATCHD_REPO_REMOTE)" in
  git@*|ssh://*)
    SSHDIR="$DIR/data/ssh"; KEY="$SSHDIR/id_ed25519"
    HOSTNAME_GIT=$(getenv DISPATCHD_REPO_REMOTE | sed -E 's#^(ssh://)?git@([^:/]+).*#\2#')
    command -v ssh-keygen >/dev/null 2>&1 && command -v ssh-keyscan >/dev/null 2>&1 || die "ssh-keygen and ssh-keyscan are missing (package openssh-client)."
    mkdir -p "$SSHDIR"
    [ -f "$KEY" ] || ssh-keygen -q -t ed25519 -N "" -C "dispatchd@$DOMAIN" -f "$KEY"
    if [ ! -s "$SSHDIR/known_hosts" ]; then
      ssh-keyscan -t ed25519 "$HOSTNAME_GIT" 2>/dev/null > "$SSHDIR/known_hosts" || true
      [ -s "$SSHDIR/known_hosts" ] || die "The Git server $HOSTNAME_GIT does not answer."
      if [ "$HOSTNAME_GIT" = github.com ]; then  # published fingerprint of GitHub (Ed25519)
        ssh-keygen -lf "$SSHDIR/known_hosts" | grep -q 'SHA256:+DiY3wvvV6TuJJhbpZisF/zLDA0zPMSvHdkr4UvCOqU' \
          || { rm -f "$SSHDIR/known_hosts"; die "The fingerprint of github.com does not match. Aborting."; }
      fi
    fi
    chown -R 10001:10001 "$SSHDIR"; chmod 700 "$SSHDIR"; chmod 600 "$KEY"; chmod 644 "$KEY.pub" "$SSHDIR/known_hosts"
    setenv GIT_SSH_COMMAND "ssh -i /data/ssh/id_ed25519 -o IdentitiesOnly=yes -o UserKnownHostsFile=/data/ssh/known_hosts -o StrictHostKeyChecking=yes -o BatchMode=yes"
    ;;
esac

# 4. Is the port free? (only if our container is not running yet)
cd "$DIR"
if [ -z "$(docker compose ps -q dispatchd 2>/dev/null)" ]; then
  if command -v ss >/dev/null 2>&1 && ss -ltn | grep -q "127.0.0.1:$PORT "; then
    die "Port $PORT is in use. Choose another port with --port."
  fi
fi

# 5. Build and start
say "Building the image ..."
docker compose build --quiet
if [ "$DEMO" = 1 ]; then
  docker compose run --rm --no-deps -T dispatchd python -m dispatchd demo-repo >/dev/null
fi
docker compose up -d --remove-orphans
say "Waiting for the service ..."
i=0
until docker compose exec -T dispatchd python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8790/health', timeout=2)" >/dev/null 2>&1; do
  i=$((i + 1)); [ "$i" -le 30 ] || { docker compose logs --tail 30 dispatchd >&2; die "The service does not answer."; }
  sleep 2
done

# 6. Reverse proxy (existing Caddy under systemd)
if [ "$CADDY" = 1 ]; then
  command -v caddy >/dev/null 2>&1 || die "Caddy is missing. Run again without --caddy and set up the proxy yourself."
  NAME=$(basename "$DIR"); SITE="/etc/caddy/$NAME.caddy"; MAIN=/etc/caddy/Caddyfile
  [ -f "$MAIN" ] || die "$MAIN is missing."
  cp "$MAIN" "$MAIN.bak-$TODAY"
  [ -f "$SITE" ] && cp "$SITE" "$SITE.bak-$TODAY"
  cat > "$SITE" <<EOF
# $NAME: Dispatchd instance, created by the installer on $TODAY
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
  chmod 644 "$SITE"  # the service runs as user caddy and must read the file
  grep -q "^import $SITE\$" "$MAIN" || printf 'import %s\n' "$SITE" >> "$MAIN"
  # Check as the user the service runs as: this also catches wrong file permissions.
  AS=""; id caddy >/dev/null 2>&1 && command -v runuser >/dev/null 2>&1 && AS="runuser -u caddy --"
  if $AS caddy validate --config "$MAIN" --adapter caddyfile >/dev/null 2>&1 && systemctl reload caddy; then
    :
  else
    cp "$MAIN.bak-$TODAY" "$MAIN"; rm -f "$SITE"
    [ -f "$SITE.bak-$TODAY" ] && cp "$SITE.bak-$TODAY" "$SITE"
    systemctl reload caddy >/dev/null 2>&1 || true
    die "The Caddy configuration could not be loaded. All changes are rolled back, the old setup is running."
  fi
fi

# 7. First admin person
if [ -n "$ADMIN" ]; then
  KZ=${ADMIN%%:*}; NAME_P=${ADMIN#*:}
  docker compose exec -T dispatchd python -m dispatchd add-person --kz "$KZ" --name "$NAME_P" --admin >/dev/null 2>&1 || true
  say "One-time link for $NAME_P (valid for 7 days, works once):"
  docker compose exec -T dispatchd python -m dispatchd invite --kz "$KZ"
fi

# 7b. Daily backup (cron on the host) and one right now, with a restore test
if [ -d /etc/cron.d ]; then
  CRON="/etc/cron.d/$(basename "$DIR")-backup"
  printf '# Dispatchd: daily backup and restore test (created by the installer)\n17 3 * * * root cd %s && docker compose exec -T dispatchd python -m dispatchd backup >/dev/null && docker compose exec -T dispatchd python -m dispatchd restore-test >/dev/null || logger -t dispatchd "Backup or restore test failed"\n' "$DIR" > "$CRON"
  chmod 644 "$CRON"
fi
docker compose exec -T dispatchd python -m dispatchd backup >/dev/null

# 8. Self-check
say "--- Check ---"
docker compose exec -T dispatchd python -m dispatchd check || say "Note: the project repository is not set up yet (--repo or --demo)."
docker compose exec -T dispatchd python -m dispatchd restore-test >/dev/null && say "Backup: ok, restore test passed" || say "Backup: restore test FAILED"
if [ "$CADDY" = 1 ] && command -v curl >/dev/null 2>&1; then
  code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 20 "https://$DOMAIN/health" || true)
  say "https://$DOMAIN/health -> $code"
fi
if [ -f "$DIR/data/ssh/id_ed25519.pub" ]; then
  say "--- Key for the project repository (add it as a deploy key with write access) ---"
  cat "$DIR/data/ssh/id_ed25519.pub"
fi
say "--- For the owner of the Claude organization ---"
docker compose exec -T dispatchd python -m dispatchd connect-info
say "Done."
