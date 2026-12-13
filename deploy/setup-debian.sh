#!/usr/bin/env bash
# Einrichtung des Trading-Bots in einem Debian-12-LXC (Proxmox). Als root ausführen.
#
# Voraussetzung: Der Code liegt bereits unter /opt/trading-bot (git clone, siehe deploy/DEPLOY.md).
# Das Skript ist idempotent: Es kann nach jedem Update erneut ausgeführt werden.
#
#   bash /opt/trading-bot/deploy/setup-debian.sh
#
# Ergebnis:
#   /opt/trading-bot            Code, .venv, .python   root:root  (für den Dienst read-only)
#   /opt/trading-bot/.env       Alpaca-Keys, NTFY_URL  bot:bot    600
#   /opt/trading-bot/data       DB + backups/          bot:bot    750   <- dieses Verzeichnis sichern
#   /opt/trading-bot/logs       Logdateien             bot:bot    750
#   /usr/local/bin/trading-bot  Wrapper: führt `bot ...` als Benutzer bot aus
set -euo pipefail

APP_DIR=/opt/trading-bot
BOT_USER=bot
UV_VERSION=0.13.10
TIMERS=(bot-fetch.timer bot-daily.timer bot-backup.timer bot-check.timer)

export UV_PYTHON_INSTALL_DIR="$APP_DIR/.python"   # Python unter /opt statt im Home-Verzeichnis
export UV_PYTHON_PREFERENCE=only-managed           # Debian 12 hat nur Python 3.11
export UV_CACHE_DIR=/var/cache/uv
export UV_NO_PROGRESS=1

step() { printf '\n\033[1;34m==> %s\033[0m\n' "$*"; }
warn() { printf '\033[1;33mWARNUNG: %s\033[0m\n' "$*" >&2; }
die() { printf '\033[1;31mFEHLER: %s\033[0m\n' "$*" >&2; exit 1; }
# umask 027 wie UMask= in den Units: neue DB-/Log-Dateien nur für bot lesbar
as_bot() { (umask 027 && runuser -u "$BOT_USER" -- env BOT_CONFIG="$APP_DIR/config.yaml" "$APP_DIR/.venv/bin/bot" "$@"); }

[[ $EUID -eq 0 ]] || die "Bitte als root ausführen."
[[ -f $APP_DIR/pyproject.toml ]] || die "Kein Code unter $APP_DIR – erst klonen (siehe deploy/DEPLOY.md)."
# shellcheck source=/dev/null
. /etc/os-release
[[ ${ID:-} == debian ]] || warn "Getestet für Debian, gefunden: ${PRETTY_NAME:-unbekannt}"
[[ ${VERSION_ID:-} == 12 ]] || warn "Geschrieben für Debian 12, gefunden: ${PRETTY_NAME:-unbekannt}"
cd "$APP_DIR"

step "Pakete installieren"
apt-get update -qq
DEBIAN_FRONTEND=noninteractive apt-get install -y -qq ca-certificates curl git tzdata sqlite3 >/dev/null
[[ -f /usr/share/zoneinfo/America/New_York ]] || die "tzdata fehlt (America/New_York nicht gefunden)."

step "Systembenutzer '$BOT_USER' (ohne Login, ohne Home)"
if id "$BOT_USER" &>/dev/null; then
    echo "existiert bereits"
else
    useradd --system --user-group --no-create-home --home-dir /nonexistent \
        --shell /usr/sbin/nologin "$BOT_USER"
fi

step "uv $UV_VERSION nach /usr/local/bin"
if /usr/local/bin/uv --version 2>/dev/null | grep -q " $UV_VERSION\b"; then
    echo "bereits installiert"
else
    curl -LsSf "https://astral.sh/uv/$UV_VERSION/install.sh" \
        | env UV_INSTALL_DIR=/usr/local/bin UV_NO_MODIFY_PATH=1 sh
fi

step "Python + Abhängigkeiten (uv sync --frozen)"
/usr/local/bin/uv sync --frozen --no-dev --compile-bytecode
"$APP_DIR/.venv/bin/python" --version

step "Rechte setzen"
# Code root-eigen; der Dienst darf nur data/ und logs/ schreiben.
chown -R root:root "$APP_DIR"
chmod -R go-w "$APP_DIR"
install -d -o "$BOT_USER" -g "$BOT_USER" -m 750 "$APP_DIR/data" "$APP_DIR/data/backups" "$APP_DIR/logs"
# Vorhandene Daten (z. B. nach Wiederherstellung) wieder dem Dienstbenutzer geben
chown -R "$BOT_USER:$BOT_USER" "$APP_DIR/data" "$APP_DIR/logs"
chmod -R o-rwx "$APP_DIR/data" "$APP_DIR/logs"

step ".env (chmod 600)"
if [[ ! -f $APP_DIR/.env ]]; then
    install -o "$BOT_USER" -g "$BOT_USER" -m 600 "$APP_DIR/.env.example" "$APP_DIR/.env"
    echo "angelegt aus .env.example"
fi
chown "$BOT_USER:$BOT_USER" "$APP_DIR/.env"
chmod 600 "$APP_DIR/.env"
keys_ok=false
if grep -Eq '^ALPACA_API_KEY=.+' "$APP_DIR/.env" && grep -Eq '^ALPACA_SECRET_KEY=.+' "$APP_DIR/.env" \
    && ! grep -q 'your-paper' "$APP_DIR/.env"; then
    keys_ok=true
fi
if grep -Eq '^NTFY_URL=.+' "$APP_DIR/.env"; then
    echo "NTFY_URL gesetzt (Test: systemctl start bot-notify@test.service)"
else
    warn "NTFY_URL fehlt in $APP_DIR/.env – Fehlschläge werden nicht gemeldet (siehe deploy/DEPLOY.md)."
fi

step "Wrapper /usr/local/bin/trading-bot"
cat >/usr/local/bin/trading-bot <<EOF
#!/bin/sh
# Führt die Bot-CLI als Benutzer $BOT_USER aus, z. B.: trading-bot status
umask 027
cd "$APP_DIR" && exec runuser -u "$BOT_USER" -- env BOT_CONFIG="$APP_DIR/config.yaml" "$APP_DIR/.venv/bin/bot" "\$@"
EOF
chmod 755 /usr/local/bin/trading-bot

step "Datenbank migrieren"
as_bot migrate

step "systemd-Units installieren"
systemctl --version | head -1
# Zeitzonen in OnCalendar prüfen, bevor die Timer aktiviert werden
systemd-analyze calendar 'Mon..Fri *-*-* 09:30:00 America/New_York' >/dev/null \
    || die "systemd versteht 'America/New_York' in OnCalendar nicht (systemd zu alt oder tzdata fehlt)."
install -m 644 "$APP_DIR"/deploy/systemd/bot-*.service "$APP_DIR"/deploy/systemd/bot-*.timer \
    /etc/systemd/system/
systemctl daemon-reload

if ! $keys_ok; then
    step "Fast fertig – Alpaca-Keys fehlen"
    cat <<EOF
Bitte die Paper-Keys eintragen und das Skript erneut ausführen:

    nano $APP_DIR/.env
    bash $APP_DIR/deploy/setup-debian.sh

Die Timer werden erst aktiviert, wenn die Keys gesetzt sind.
EOF
    exit 0
fi

step "Erster Lauf über systemd (testet auch die Sandbox-Einstellungen)"
# bot daily auf einer leeren DB = kompletter Backfill (Kalender, 2 J. Tageskerzen, 30 T. Stunden,
# 30 T. News). Auf einer bestehenden DB ist es das normale Tages-Update.
if ! systemctl start bot-daily.service; then
    systemctl status bot-daily.service --no-pager -l || true
    # Ausgabe erst einsammeln: "journalctl | grep -q" kann mit pipefail an SIGPIPE scheitern
    recent_log=$(journalctl -u bot-daily.service -n 30 --no-pager 2>&1 || true)
    if [[ $recent_log == *226/NAMESPACE* ]]; then
        die "systemd-Sandboxing im Container nicht möglich. Proxmox: Container -> Options -> Features -> 'nesting' aktivieren (pct set <ID> -features nesting=1), Container neu starten, Skript erneut ausführen."
    fi
    die "bot-daily.service fehlgeschlagen – Details: journalctl -u bot-daily.service -n 100"
fi
journalctl -u bot-daily.service -n 5 --no-pager -o cat

step "Timer aktivieren"
systemctl enable --now "${TIMERS[@]}"
systemctl list-timers 'bot-*' --no-pager

step "Fertig"
cat <<EOF
Prüfen:
    trading-bot status                                  # Datenbestand + letzte Abrufe
    systemctl list-timers 'bot-*'                       # nächste Läufe
    trading-bot check                                   # Datenbestand + Sicherungen prüfen
    journalctl -u bot-fetch -u bot-daily -u bot-backup -u bot-check --since today
    journalctl -u 'bot-*' -p warning --since -24h       # nur Warnungen/Fehler

Sichern: $APP_DIR/data  (DB + tägliche Snapshots in data/backups)
EOF
