# Deployment: Debian-12-LXC auf Proxmox

Die Anleitung geht von einem **frischen, unprivilegierten Debian-12-Container** aus. Fast alles erledigt `deploy/setup-debian.sh`. Die Schritte unten erklären, was passiert und wie du prüfst, ob alles läuft.

## Ergebnis

| Pfad | Inhalt | Besitzer / Rechte |
|---|---|---|
| `/opt/trading-bot` | Git-Checkout, `.venv`, `.python` (von uv verwaltetes Python 3.12) | `root:root`, für den Dienst read-only |
| `/opt/trading-bot/.env` | Alpaca-Paper-Keys, `NTFY_URL` | `bot:bot`, `600` |
| `/opt/trading-bot/data` | `bot.db` + `backups/` (tägliche Snapshots) | `bot:bot`, `750` |
| `/opt/trading-bot/logs` | `bot.log` (rotierend, 5 × 5 MB) | `bot:bot`, `750` |
| `/usr/local/bin/uv` | uv, Version fest gepinnt | |
| `/usr/local/bin/trading-bot` | Wrapper: führt die CLI als Benutzer `bot` aus | |
| `/etc/systemd/system/bot-*.{service,timer}` | Units für fetch, daily, backup, check, dazu `bot-notify@.service` | |

Der Dienst läuft als Systembenutzer `bot` **ohne Login-Shell und ohne Home-Verzeichnis**. Code und Python kann er nicht verändern, schreiben darf er nur in `data/` und `logs/` (`ProtectSystem=strict`).

## 1. Container anlegen (auf dem Proxmox-Host)

```bash
pveam update
TEMPLATE=$(pveam available --section system | awk '/debian-12-standard/ {print $2}' | sort -V | tail -1)
echo "$TEMPLATE"
pveam download local "$TEMPLATE"

# 120 = freie Container-ID; Storage-Namen (local, local-lvm) und Bridge ggf. anpassen
pct create 120 "local:vztmpl/$TEMPLATE" \
  --hostname trading-bot --unprivileged 1 --features nesting=1 \
  --cores 1 --memory 512 --swap 512 --rootfs local-lvm:8 \
  --net0 name=eth0,bridge=vmbr0,ip=dhcp --onboot 1
```

- `nesting=1` brauchen die systemd-Sandbox-Optionen der Units (`ProtectSystem`, `PrivateTmp`). Ohne Nesting scheitern die Dienste mit `status=226/NAMESPACE`.
- **Optional, empfohlen: eigener Mount Point für die Daten.** Dann lässt sich die DB unabhängig vom Container sichern, verschieben oder vergrößern. Den Mount Point **vor** dem Setup anlegen, sonst landen die Daten im Root-Dateisystem und werden später vom Mount verdeckt. `backup=1` nicht vergessen (siehe „Backup“):
  ```bash
  pct set 120 -mp0 local-lvm:4,mp=/opt/trading-bot/data,backup=1
  ```
- Container starten: `pct start 120`, Konsole: `pct enter 120`.

## 2. Code in den Container bringen

### Variante A (empfohlen): privates GitHub-Repo mit Deploy-Key

Der Container bekommt einen eigenen SSH-Schlüssel, der **nur dieses eine Repo lesen** darf. Das ist ein Deploy-Key ohne Schreibrecht. Wird der Container kompromittiert, kann der Schlüssel weder pushen noch andere Repos lesen.

**Auf GitHub anlegen:**

1. **Privates Repository**, z. B. `trading-bot`. Leer anlegen, also ohne README, .gitignore oder Lizenz, sonst kollidiert der erste Push.
2. Lokalen Stand hochladen (auf dem Mac):
   ```bash
   cd ~/Coding/trading-bot
   git remote add origin git@github.com:<github-user>/trading-bot.git
   git push -u origin main
   ```
3. **Deploy-Key** (nachdem er unten im Container erzeugt wurde): Repo → *Settings* → *Deploy keys* → *Add deploy key*
   - Title: z. B. `proxmox-ct120-readonly`
   - Key: Inhalt von `/root/.ssh/trading-bot-deploy.pub` aus dem Container
   - **„Allow write access“ NICHT anhaken**

**Im Container (als root):**

```bash
apt-get update && apt-get install -y git openssh-client

# Schlüssel erzeugen (ohne Passphrase, damit Updates unbeaufsichtigt funktionieren)
install -d -m 700 /root/.ssh
ssh-keygen -t ed25519 -N "" -C "trading-bot-deploy@$(hostname)" -f /root/.ssh/trading-bot-deploy
cat /root/.ssh/trading-bot-deploy.pub      # -> auf GitHub als Deploy-Key eintragen (s. o.)

# Eigener Host-Alias, damit genau dieser Schlüssel für das Repo verwendet wird
printf '%s\n' \
  'Host github-trading-bot' \
  '    HostName github.com' \
  '    User git' \
  '    IdentityFile /root/.ssh/trading-bot-deploy' \
  '    IdentitiesOnly yes' >>/root/.ssh/config
chmod 600 /root/.ssh/config

# GitHub-Hostschlüssel aufnehmen und Fingerprint prüfen
ssh-keyscan -t ed25519 github.com >>/root/.ssh/known_hosts
ssh-keygen -lf /root/.ssh/known_hosts
#   Wert vergleichen mit:
#   https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/githubs-ssh-key-fingerprints

ssh -T github-trading-bot                  # "Hi <user>/trading-bot! You've successfully authenticated…"
git clone git@github-trading-bot:<github-user>/trading-bot.git /opt/trading-bot
```

Der Schlüssel gehört root, und Updates macht root (`git pull`). Der Dienstbenutzer `bot` hat keinen Zugriff darauf.

### Variante B: Git-Bundle (ohne GitHub)

Ein Bundle ist eine einzelne Datei mit der kompletten Historie:

```bash
# auf dem Mac
cd ~/Coding/trading-bot
git bundle create /tmp/trading-bot.bundle --all
scp /tmp/trading-bot.bundle root@<container-ip>:/root/

# im Container (als root)
apt-get update && apt-get install -y git
git clone -b main /root/trading-bot.bundle /opt/trading-bot
```

## 3. Proxmox-Snapshot vor dem ersten Lauf

Bevor das Setup-Skript zum ersten Mal läuft, einen Snapshot anlegen. So kommst du mit einem Befehl auf den sauberen Ausgangszustand zurück, falls etwas schiefgeht (auf dem Proxmox-Host):

```bash
pct snapshot 120 vor-setup --description "frisch, Code geklont, vor setup-debian.sh"
pct listsnapshot 120
# zurück:   pct rollback 120 vor-setup
# löschen:  pct delsnapshot 120 vor-setup
```

Snapshots brauchen Storage mit Snapshot-Unterstützung, z. B. LVM-thin (`local-lvm`), ZFS oder Ceph, nicht aber ein Verzeichnis-Storage mit raw-Images. Ein Snapshot ist **kein Backup**: Er liegt auf demselben Storage wie der Container. Vor Updates empfiehlt sich ebenfalls ein Snapshot (siehe „Updates“).

## 4. Setup-Skript ausführen

```bash
bash /opt/trading-bot/deploy/setup-debian.sh
```

Beim ersten Durchlauf sind noch keine Keys hinterlegt. Das Skript richtet alles ein, aktiviert die Timer aber **nicht** und sagt, was zu tun ist:

```bash
nano /opt/trading-bot/.env          # ALPACA_API_KEY / ALPACA_SECRET_KEY (Paper!), NTFY_URL eintragen
ls -l /opt/trading-bot/.env         # -rw------- 1 bot bot ...
bash /opt/trading-bot/deploy/setup-debian.sh
```

Beim zweiten Durchlauf startet das Skript `bot-daily.service` einmal über systemd. Auf der leeren DB ist das der komplette Backfill (ca. 10 s), und er testet gleichzeitig die Sandbox-Einstellungen. Danach aktiviert es die Timer.

Was das Skript im Einzelnen tut:

1. `apt install ca-certificates curl git tzdata sqlite3` und Prüfung, ob `America/New_York` vorhanden ist
2. `useradd --system --user-group --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin bot`
3. uv in einer festen Version nach `/usr/local/bin` installieren
4. `uv sync --frozen --no-dev --compile-bytecode`. Python 3.12 landet dabei unter `/opt/trading-bot/.python`, weil Debian 12 nur 3.11 mitbringt.
5. Rechte setzen: Code `root:root`; `data/`, `data/backups/`, `logs/` → `bot:bot 750`; `.env` → `bot:bot 600`
6. Wrapper `/usr/local/bin/trading-bot`, `bot migrate`
7. `systemd-analyze calendar '… America/New_York'` prüfen, Units nach `/etc/systemd/system`, `daemon-reload`
8. nur mit Keys: erster Lauf, dann `systemctl enable --now bot-fetch.timer bot-daily.timer bot-backup.timer bot-check.timer`

Das Skript ist idempotent und kann jederzeit erneut laufen.

## 5. Fehlermeldungen per ntfy

Jeder Dienst (`bot-fetch`, `bot-daily`, `bot-backup`, `bot-check`) hat `OnFailure=bot-notify@%n.service`. Endet ein Lauf mit Exit ≠ 0, Timeout oder Absturz, startet systemd `bot-notify@<unit>.service`. Das ruft `bot notify <unit>` auf und schickt eine Push-Nachricht mit Ergebnis, Exit-Status und den letzten 20 Journal-Zeilen **genau dieses Laufs** (über `MONITOR_INVOCATION_ID`, ab systemd 251).

**Einrichten:**

1. ntfy-App auf dem Handy installieren (Android/iOS) und ein Topic abonnieren. Bei `ntfy.sh` kann jeder mitlesen, der den Topic-Namen kennt. Deshalb einen langen Zufallsnamen nehmen:
   ```bash
   echo "trading-bot-$(openssl rand -hex 12)"
   ```
   Alternativ einen eigenen ntfy-Server mit Zugriffsschutz betreiben; dann zusätzlich `NTFY_TOKEN` setzen.
2. In `/opt/trading-bot/.env` eintragen:
   ```
   NTFY_URL=https://ntfy.sh/trading-bot-<zufall>
   NTFY_TOKEN=                      # nur bei Server mit Zugriffsschutz
   ```
3. Testen:
   ```bash
   trading-bot notify --test                  # Probenachricht
   systemctl start bot-notify@test.service    # kompletter Weg über systemd (Rechte, Journal)
   journalctl -u bot-notify@test.service -n 20
   ```

Gut zu wissen:

- `bot notify` braucht keine gültige `config.yaml`. Auch ein Konfigurationsfehler wird also gemeldet.
- Den Journal-Zugriff bekommt der Dienst über `SupplementaryGroups=systemd-journal`. Fehlt er, kommt die Meldung trotzdem an, nur ohne Journal-Zeilen.
- Ist ntfy nicht erreichbar, versucht `bot notify` es dreimal und schlägt dann selbst fehl. Das steht im Journal von `bot-notify@….service`, eine zweite Meldung gibt es bewusst nicht.
- Fällt `bot fetch` dauerhaft aus (z. B. ungültige Keys), kommt alle 30 Minuten eine Meldung.
- Ist der Container aus oder ohne Netz, kommt **keine** Meldung (kein Totmannschalter).

## 6. Prüfen, ob alles läuft

Automatisch: `bot-check.timer` ruft täglich um 18:30 New York `bot check` auf. Bei einem Problem gibt es eine ntfy-Meldung mit den FEHLER-Zeilen. Von Hand:

```bash
trading-bot check                           # eine Zeile pro Prüfung: OK / FEHLER / ÜBERSPRUNGEN
```

| Prüfung | FEHLER, wenn … |
|---|---|
| `fetch_log` | in den letzten 24 h ein Eintrag mit `error` steht oder ein Lauf seit über 1 h `running` ist |
| `tageskerzen` | ein Symbol keine Tageskerze für den letzten abgeschlossenen Handelstag hat (heute erst ab 17:30 New York) |
| `stundenkerzen` | an einem Handelstag ab 2 h nach Eröffnung ein Symbol keine Kerze seit Eröffnung hat |
| `daily-lauf` | der letzte erfolgreiche `daily` vor dem Schluss des letzten Handelstags lag |
| `sicherung` | die neueste Datei in `data/backups/` älter als 26 h ist |
| `kalender` | `market_calendar` nicht mindestens 30 Tage in die Zukunft reicht |

Ein einzelner Fehler eines `fetch`-Laufs wird also zweimal gemeldet: sofort per `OnFailure` und abends noch einmal von `bot check`.

Weitere Befehle:

```bash
trading-bot status                          # Datenbestand, Kalender, letzte 10 Abrufe (fetch_log)
systemctl list-timers 'bot-*'               # nächste/letzte Läufe aller Timer
systemctl status bot-fetch.service          # letzter Intraday-Lauf (Exit-Code!)
journalctl -u bot-fetch -u bot-daily -u bot-backup --since today
journalctl -u bot-fetch -f                  # live mitlesen
journalctl -u 'bot-*' -p warning --since -24h    # nur Warnungen und Fehler
tail -f /opt/trading-bot/logs/bot.log       # gleiche Meldungen als Datei
```

Woran du erkennst, dass alles in Ordnung ist:

- `systemctl list-timers` zeigt für `bot-fetch.timer` den nächsten Lauf zur vollen oder halben Stunde New-York-Zeit. Wenn der Container in UTC läuft, ist das im Winter 14:30, 15:00 … UTC.
- In `trading-bot status` steht unter `last_fetches` überall `"status": "ok"`. Außerhalb der Handelszeit oder an Feiertagen steht dort ein `skipped` mit „Markt geschlossen“, das ist korrekt.
- `systemctl status bot-daily.service` endet mit `status=0/SUCCESS`. Ein Exit-Code 1 bedeutet, dass mindestens ein Abruf fehlgeschlagen ist. Details stehen im Journal und in `fetch_log.error`.

Direkte SQL-Abfragen (read-only):

```bash
sqlite3 -readonly /opt/trading-bot/data/bot.db \
  "SELECT started_at, job, kind, mode, status, rows, error FROM fetch_log ORDER BY id DESC LIMIT 20;"
```

## 7. Backup

### Was gesichert werden muss

Alles Wichtige liegt in **`/opt/trading-bot/data`**:

| Datei | Bedeutung |
|---|---|
| `bot.db` (+ `-wal`, `-shm`) | Live-Datenbank im WAL-Modus. **Nicht einfach kopieren, während ein Job läuft**, sonst kann die Kopie inkonsistent sein. |
| `backups/bot-<UTC-Zeit>.db` | Konsistente Snapshots über die SQLite-Backup-API, täglich 18:00 New York (`bot-backup.timer`), die letzten 14 bleiben erhalten. Diese Dateien kann man jederzeit gefahrlos kopieren. Manuell: `trading-bot backup`. |

Außerdem: `/opt/trading-bot/.env` (Keys) und, falls auf dem Server geändert, `config.yaml`. Der Code selbst kommt aus Git.

**Wichtig:** `data/backups` liegt **im Container**, auf demselben Volume wie die DB. Das schützt vor kaputten Daten und Bedienfehlern, aber **nicht** vor dem Verlust des Containers, des Storage oder des Hosts. Mindestens eine der beiden folgenden Varianten ist deshalb nötig.

### Variante 1: Container in vzdump aufnehmen (empfohlen)

In Proxmox unter *Datacenter → Backup → Add*:

- Container `120` auswählen
- Schedule nach dem täglichen `bot-backup`: 18:00 New York ist 00:00 MEZ bzw. MESZ. Die Uhrzeit im Backup-Job ist die Host-Zeit, also z. B. täglich `01:00`.
- Mode: **Snapshot** (kein Stillstand)
- Storage: ein Ziel **außerhalb** des Container-Storage (PBS, NFS, USB …), Retention nach Bedarf

Per CLI auf dem Host: `vzdump 120 --mode snapshot --storage <backup-storage> --compress zstd`

- **Mount Point:** Liegt `data` auf einem eigenen Mount Point (`mp0`), muss dort `backup=1` gesetzt sein. Proxmox nimmt Mount Points sonst **nicht** ins Backup auf. Prüfen mit `pct config 120 | grep mp0`.
- Der Snapshot-Modus kann die Live-DB mitten in einem Schreibvorgang erwischen. Für die Wiederherstellung deshalb den letzten Snapshot aus `data/backups/` nehmen (siehe unten), nicht `bot.db`.

### Variante 2: Snapshots extern kopieren

Die Dateien in `data/backups/` regelmäßig auf ein anderes System ziehen. Am besten holt das Zielsystem sie ab, dann braucht der Container keine Zugangsdaten zum Backup-Ziel:

```bash
# vom NAS / Backup-Host aus, z. B. per Cronjob täglich nach 18:30 New York
rsync -a --ignore-existing root@<container-ip>:/opt/trading-bot/data/backups/ /pfad/zum/ziel/trading-bot/
```

Ohne SSH im Container geht es vom Proxmox-Host aus mit `pct pull` (einzelne Dateien):

```bash
latest=$(pct exec 120 -- sh -c 'ls -1 /opt/trading-bot/data/backups/bot-*.db | tail -1')
pct pull 120 "$latest" "/pfad/zum/ziel/$(basename "$latest")"
```

### Wiederherstellen

```bash
systemctl stop bot-fetch.timer bot-daily.timer bot-backup.timer
cp /opt/trading-bot/data/backups/bot-<zeit>.db /opt/trading-bot/data/bot.db
rm -f /opt/trading-bot/data/bot.db-wal /opt/trading-bot/data/bot.db-shm
chown bot:bot /opt/trading-bot/data/bot.db && chmod 640 /opt/trading-bot/data/bot.db
trading-bot migrate && trading-bot status
systemctl start bot-fetch.timer bot-daily.timer bot-backup.timer
```

Fehlende Tage lädt der nächste `bot daily` von selbst nach. Stundenkerzen und News laden inkrementell, Tageskerzen per Full Refresh.

## 8. Updates

```bash
# optional vorher auf dem Proxmox-Host:  pct snapshot 120 vor-update-$(date +%Y%m%d)
cd /opt/trading-bot
git pull --ff-only                                   # Variante A (GitHub)
# git pull --ff-only /root/trading-bot.bundle main   # Variante B (neues Bundle vorher kopieren)
bash deploy/setup-debian.sh                          # Abhängigkeiten, Rechte, Units, Migrationen
```

Das Setup-Skript lässt beim Update `.env` und `data/` unangetastet.

Hast du `config.yaml` auf dem Server geändert (z. B. die Watchlist), bricht `git pull --ff-only` bei einem Konflikt ab, statt etwas zu überschreiben. Solche Änderungen besser im Repo machen und per Update ausrollen.

## Fehlersuche

| Symptom | Ursache / Lösung |
|---|---|
| `status=226/NAMESPACE` | Nesting fehlt: `pct set <ID> -features nesting=1`, Container neu starten |
| `systemd versteht 'America/New_York' … nicht` | `apt install tzdata`. Debian 12 bringt systemd 252 mit, das unterstützt Zeitzonen in `OnCalendar`. |
| `Permission denied (publickey)` bei `git pull` | Deploy-Key nicht oder im falschen Repo eingetragen, oder der Remote nutzt `github.com` statt des Alias `github-trading-bot`: `git -C /opt/trading-bot remote -v` |
| `Konfigurationsfehler: ALPACA_API_KEY … fehlen` | `.env` leer, oder Rechte falsch (`chown bot:bot`, `chmod 600`) |
| `APIError … 401/403` | Keys falsch, oder Live- statt Paper-Keys |
| `LiveTradingNotAllowedError` | `alpaca.trading_base_url` zeigt auf den Live-Endpoint. Gewollt gesperrt. |
| Timer laufen „zur falschen Zeit“ | `systemctl list-timers` zeigt Lokalzeit. Mit `systemd-analyze calendar 'Mon..Fri *-*-* 09:30:00 America/New_York'` vergleichen. |
| `bot check`: `tageskerzen` FEHLER nach Feiertag/Neustart | `trading-bot daily` von Hand, danach `trading-bot check`. Steht der Tag nicht im Kalender (`nicht im gespeicherten Marktkalender`), lädt `daily` ihn nach. |
| Keine ntfy-Meldung trotz Fehler | `journalctl -u 'bot-notify@*' -n 50`. `NTFY_URL fehlt` → in `.env` eintragen; `HTTP 403` → Topic geschützt, `NTFY_TOKEN` prüfen |
| `database is locked` | Ein manueller Lauf parallel zu einem Timer. Die Jobs warten bis zu 30 s, danach den Lauf einfach wiederholen. |
