#!/usr/bin/env bash
set -e -o pipefail

DATA_DIR="/data"
DB_PREFIX="$DATA_DIR/simplex"
# Upstream's `-d/--database` takes a FILE PREFIX, not a directory: the CLI
# appends "_chat.db"/"_agent.db" itself (simplex-chat Options/SQLite.hs).
# So `-d /data/simplex` yields /data/simplex_chat.db — there is no "_v1"
# unless we leave -d at its default, which resolves to
# $XDG_DATA_HOME/simplex/simplex_v1 and would not be under /data at all.
# DB_FILE must stay in step with the -d value used for the daemon below.
DB_FILE="${DB_PREFIX}_chat.db"

# ── Resolve PUID/PGID ──────────────────────────────────────────────
PUID="${PUID:-99}"
PGID="${PGID:-100}"

# FIX: défaut explicite — sans lui, un conteneur démarré sans cette variable
# passe `--create-bot-display-name ""` et crée un profil sans nom affichable.
SIMPLEX_DISPLAY_NAME="${SIMPLEX_DISPLAY_NAME:-SimpleX Bridge}"

echo "[entrypoint] Using PUID=$PUID PGID=$PGID"

# Validate numeric IDs.
case "$PUID:$PGID" in
    *[!0-9:]*|:*|*:)
        echo "[entrypoint] ERROR: PUID and PGID must be numeric"
        exit 1
        ;;
esac

if [ "$PUID" -eq 0 ]; then
    echo "[entrypoint] ERROR: PUID=0 is not supported. The daemon must run non-root."
    exit 1
fi

# ── Create or adapt simplex user/group ─────────────────────────────
# Ensure the 'simplex' user/group matches the runtime-requested IDs.
# Only recreate if the existing user has a different UID/GID.
if getent passwd simplex >/dev/null 2>&1; then
    EXISTING_UID=$(id -u simplex 2>/dev/null)
    EXISTING_GID=$(id -g simplex 2>/dev/null)

    if [ "$EXISTING_UID" = "$PUID" ] && [ "$EXISTING_GID" = "$PGID" ]; then
        echo "[entrypoint] simplex user already has PUID=$PUID PGID=$PGID"
    else
        echo "[entrypoint] Recreating simplex user (UID $EXISTING_UID -> $PUID, GID $EXISTING_GID -> $PGID)..."

        if getent group simplex >/dev/null 2>&1; then
            groupdel simplex 2>/dev/null || true
        fi

        if getent passwd simplex >/dev/null 2>&1; then
            userdel simplex 2>/dev/null || true
        fi

        groupadd --system --gid "$PGID" simplex 2>/dev/null || \
            groupadd --system simplex 2>/dev/null

        useradd --system --no-log-init -g simplex -u "$PUID" --create-home simplex
    fi
else
    groupadd --system --gid "$PGID" simplex 2>/dev/null || \
        groupadd --system simplex 2>/dev/null

    useradd --system --no-log-init -g simplex -u "$PUID" --create-home simplex
fi

# Verify that the requested numeric identity is actually usable.
if [ "$(id -u simplex)" != "$PUID" ]; then
    echo "[entrypoint] ERROR: simplex UID does not match PUID=$PUID"
    exit 1
fi

# ── Docker DNS permissions and preflight ───────────────────────────
#
# ROOT CAUSE:
# Docker-generated /etc/resolv.conf and /etc/hosts can have mode 0640
# and ownership root:root.
#
# This prevents the unprivileged daemon user (PUID=99 by default)
# from reading the resolver configuration.
#
# Experimentally confirmed:
#   Before chmod 0644:
#     gosu 99:100 getent smp5.simplex.im -> FAILURE
#
#   After chmod 0644:
#     gosu 99:100 getent smp5.simplex.im -> SUCCESS
#
# Apply this at runtime, because Docker creates these files when
# creating the container. No additional capabilities are required:
# the entrypoint runs as root and owns these files.
#
# Keep this section BEFORE starting simplex-chat through gosu.

echo "[entrypoint] Checking Docker DNS permissions..."

for resolver_file in /etc/resolv.conf /etc/hosts; do
    if [ ! -e "$resolver_file" ]; then
        echo "[entrypoint] ERROR: Missing resolver file: $resolver_file"
        exit 1
    fi

    if ! chmod 0644 "$resolver_file"; then
        echo "[entrypoint] ERROR: Cannot set permissions on $resolver_file"
        ls -la "$resolver_file" 2>&1 || true
        exit 1
    fi
done

# Verify actual read access using the daemon's numeric UID/GID.
for resolver_file in /etc/resolv.conf /etc/hosts /etc/nsswitch.conf; do
    if ! gosu "$PUID:$PGID" test -r "$resolver_file"; then
        echo "[entrypoint] ERROR: $resolver_file is not readable by $PUID:$PGID"
        ls -la "$resolver_file" 2>&1 || true
        exit 1
    fi
done

echo "[entrypoint] DNS resolver files are readable by UID $PUID"

# Verify that getent is available.
if ! command -v getent >/dev/null 2>&1; then
    echo "[entrypoint] ERROR: getent is unavailable (check libc-bin installation)"
    exit 1
fi

# Test actual DNS resolution under the exact daemon identity.
DNS_CHECK_HOST="${SIMPLEX_DNS_CHECK_HOST:-smp5.simplex.im}"
DNS_CHECK_ATTEMPTS=3
DNS_OK=false

echo "[entrypoint] Testing DNS resolution as $PUID:$PGID ($DNS_CHECK_HOST)..."

for attempt in $(seq 1 "$DNS_CHECK_ATTEMPTS"); do
    if DNS_RESULT=$(gosu "$PUID:$PGID" getent ahostsv4 "$DNS_CHECK_HOST" 2>&1); then
        DNS_OK=true
        break
    fi

    echo "[entrypoint] WARNING: DNS attempt $attempt/$DNS_CHECK_ATTEMPTS failed"
    echo "[entrypoint]          $DNS_RESULT"

    if [ "$attempt" -lt "$DNS_CHECK_ATTEMPTS" ]; then
        sleep 2
    fi
done

if [ "$DNS_OK" != true ]; then
    echo ""
    echo "[entrypoint] ================================================"
    echo "[entrypoint] FATAL: DNS RESOLUTION FAILED"
    echo "[entrypoint] ================================================"
    echo "[entrypoint] Host: $DNS_CHECK_HOST"
    echo "[entrypoint] UID:GID: $PUID:$PGID"
    echo "[entrypoint] Resolver files:"
    ls -la /etc/resolv.conf /etc/hosts /etc/nsswitch.conf 2>&1 || true
    echo ""
    echo "[entrypoint] /etc/resolv.conf:"
    cat /etc/resolv.conf 2>&1 || true
    echo ""
    echo "[entrypoint] /etc/nsswitch.conf:"
    cat /etc/nsswitch.conf 2>&1 || true
    echo ""
    echo "[entrypoint] Check Docker DNS, network connectivity and NSS."
    echo "[entrypoint] SimpleX daemon will NOT be started."
    exit 1
fi

echo "[entrypoint] DNS resolution successful:"
echo "$DNS_RESULT" | head -1

# ── Port-readiness helper ──────────────────────────────────────────
# Match a LISTEN socket on an EXACT port. Never use a bare `grep -q :5225`
# against `ss` output: that is an unanchored substring test, so it also
# matches 15225, 52250, 52251… Under `network_mode: host` — which this
# project REQUIRES, because the daemon binds 127.0.0.1 and the Home Assistant
# container must share that loopback — `ss` lists the entire host's listening
# sockets, not just this container's. An unrelated host service on a port
# containing "5225" would therefore satisfy the startup gate and declare the
# WebSocket API ready while simplex-chat is still starting or already dead.
#
# BOTH branches below anchor on the exact port, and that is deliberate on
# both paths:
#   * `sport = :PORT` is a server-side filter, but we still re-check the
#     port in awk rather than trusting `grep -q .`. An `ss` that does not
#     understand the filter prints the WHOLE socket table and exits 0, so
#     `grep -q .` would match any line and report the wrong port as ready —
#     the very bug this helper exists to prevent.
#   * the no-filter call is the same story with the filter removed.
# Field 4 is Local Address:Port, so requiring the port to end the field is
# an exact match that tolerates any address form (IPv4, IPv6, wildcard).
port_listening() {
    local port="$1"

    ss -tlnH "sport = :$port" 2>/dev/null |
        awk -v p=":$port" '$4 ~ p"$" { found=1 } END { exit !found }' &&
        return 0

    ss -tlnH 2>/dev/null |
        awk -v p=":$port" '$4 ~ p"$" { found=1 } END { exit !found }'
}

# ── Graceful shutdown handler ──────────────────────────────────────
shutdown() {
    local signal=$1

    echo "[entrypoint] Received $signal — forwarding to simplex-chat..."

    if [ -n "${DAEMON_PID:-}" ]; then
        kill "-$signal" "$DAEMON_PID" 2>/dev/null || true

        for i in $(seq 1 10); do
            if ! kill -0 "$DAEMON_PID" 2>/dev/null; then
                echo "[entrypoint] simplex-chat exited cleanly"
                break
            fi
            sleep 1
        done
    fi

    if [ -n "${SOCAT_PID:-}" ]; then
        kill "$SOCAT_PID" 2>/dev/null || true
    fi

    if [ -n "${LOG_ROTATOR_PID:-}" ]; then
        kill "$LOG_ROTATOR_PID" 2>/dev/null || true
    fi

    echo "[entrypoint] Goodbye"
    exit 0
}

trap 'shutdown SIGTERM' SIGTERM
trap 'shutdown SIGINT' SIGINT

# ── Timezone ───────────────────────────────────────────────────────
if [ -n "${TZ:-}" ] && [ -f "/usr/share/zoneinfo/$TZ" ]; then
    ln -sf "/usr/share/zoneinfo/$TZ" /etc/localtime
    echo "$TZ" > /etc/timezone
fi

# ── Incoming files directory ───────────────────────────────────────
# Create this BEFORE the chown below: cap_drop:ALL removes
# CAP_DAC_OVERRIDE, so once /data is chowned to PUID:PGID, root
# can no longer mkdir inside it.
SIMPLEX_FILES_DIR="${SIMPLEX_FILES_DIR:-$DATA_DIR/received_files}"
case "$SIMPLEX_FILES_DIR" in
    /*) ;;
    *) echo "[entrypoint] ERROR: SIMPLEX_FILES_DIR must be an absolute path"; exit 1 ;;
esac
if [ "$SIMPLEX_FILES_DIR" = "/" ]; then
    echo "[entrypoint] ERROR: SIMPLEX_FILES_DIR must not be /"
    exit 1
fi
mkdir -p "$SIMPLEX_FILES_DIR"
chmod 0755 "$SIMPLEX_FILES_DIR" 2>/dev/null || true
# Couvre le cas override hors de $DATA_DIR : le chown -R $DATA_DIR plus bas
# ne le toucherait pas, et le démon ne pourrait pas y écrire.
if [ "$(stat -c '%u:%g' "$SIMPLEX_FILES_DIR" 2>/dev/null)" != "$PUID:$PGID" ]; then
    chown -R "$PUID:$PGID" "$SIMPLEX_FILES_DIR"
fi

# FIX — Lisibilité des fichiers reçus par Home Assistant ─────────────
# HA monte ce volume dans un conteneur séparé qui ne partage ni UID ni GID
# avec le pont : chaque fichier créé par le démon PENDANT l'exécution doit
# naître lisible par tous, sinon l'intégration ne peut pas servir les pièces
# jointes (simplex/media/<name> → 404) et le symptôme est intermittent
# selon l'image. Trois étages de défense :
#   1. chmod 0755 du dossier ICI, par root, AVANT le chown : avec
#      cap_drop:ALL, root n'a ni CAP_DAC_OVERRIDE ni CAP_FOWNER — une fois
#      le dossier reowné à PUID:PGID, root ne pourrait plus le chmoder ;
#   2. (après le chown, voir plus bas) rattrapage récursif exécuté VIA GOSU :
#      le démon est propriétaire des fichiers des runs précédents, il peut
#      donc les chmoder sans capability — root, lui, ne le pourrait plus ;
#   3. umask 0022 : hérité par le démon lancé via gosu → tout nouveau
#      fichier naît en 0644 (et les dossiers en 0755), quel que soit
#      l'umask de l'image de base.
# Limite connue : si le volume est bind-mounté depuis l'hôte avec des
# permissions hôte restrictives, rien ne peut passer outre côté conteneur.
# ── Fix data directory ownership ───────────────────────────────────
# Fix data dir ownership so the runtime user can write to it.
# chown -R is a full recursive walk — on a large /data (chat DB plus
# attachments) that costs seconds on every start. Skip it when the top of
# the tree already has the requested owner; the daemon user is the only
# writer, so a correct root means the subtree is correct too. The files
# directory is tested as well because it can be a separate volume whose
# owner says nothing about /data.
if [ "$(stat -c '%u:%g' "$DATA_DIR" 2>/dev/null)" != "$PUID:$PGID" ] \
   || [ "$(stat -c '%u:%g' "$SIMPLEX_FILES_DIR" 2>/dev/null)" != "$PUID:$PGID" ]; then
    echo "[entrypoint] Fixing ownership of $DATA_DIR..."
    chown -R "$PUID:$PGID" "$DATA_DIR"
else
    echo "[entrypoint] $DATA_DIR already owned by $PUID:$PGID — skipping chown"
fi

# FIX (suite) — rattrapage des fichiers créés par un run antérieur avec un
# umask restrictif (volume persistant). Exécuté en tant que démon (owner),
# donc sans besoin de capability. X ne rend exécutable que ce qui l'était
# déjà : aucun risque sur les données.
gosu "$PUID:$PGID" chmod -R a+rX "$SIMPLEX_FILES_DIR" 2>/dev/null || true

# FIX (suite) — umask hérité par le démon au lancement gosu plus bas.
umask 0022

# ── Build extra flags ──────────────────────────────────────────────
# FIX — received files never completed ("renameFile ... Invalid cross-device link",
# seen on a real CLI 7.1.5 run): the CLI decrypts a download in the system temp
# directory (/tmp, container layer) then renames it into the files folder, which is a
# separate volume (simplex-inbox) — rename(2) cannot cross filesystems. Keep the temp
# folder INSIDE the files folder so both are on the same filesystem.
SIMPLEX_TEMP_DIR="$SIMPLEX_FILES_DIR/.tmp"
gosu "$PUID:$PGID" mkdir -p "$SIMPLEX_TEMP_DIR"

FLAGS=(-d "$DATA_DIR/simplex" -p 5225 --files-folder "$SIMPLEX_FILES_DIR" --temp-folder "$SIMPLEX_TEMP_DIR")

# v7.x auto-migrates older DB schemas non-interactively with this flag;
# without it a v6-era data dir triggers an interactive "Continue (y/N)" prompt
# that dies headless. Upstream spelling is --yes-migrate / -y.
FLAGS+=(-y)

if [ ! -f "$DB_FILE" ]; then
    echo "[entrypoint] First run: creating bot profile..."
    FLAGS+=(--create-bot-display-name "$SIMPLEX_DISPLAY_NAME")

    if [ "$SIMPLEX_FILES_ENABLED" = "true" ]; then
        FLAGS+=(--create-bot-allow-files)
    fi
fi

if [ "$SIMPLEX_MARK_READ" = "true" ]; then
    FLAGS+=(-r)
fi

if [ "$SIMPLEX_TOR" = "true" ]; then
    # -x is "use SOCKS5 proxy at :9050" with socks-mode=always (Options.hs), so
    # EVERY SMP connection goes through 127.0.0.1:9050. The container does not
    # ship a Tor client: without a proxy listening there it still starts, but it
    # can reach no server, which looks like a silent network failure.
    echo "[entrypoint] SIMPLEX_TOR=true: all traffic goes through the SOCKS5 proxy at 127.0.0.1:9050 (a Tor client must already be listening there)"
    FLAGS+=(-x)
fi

# ── Refuse to attach to an unrelated host listener ─────────────────
# With network_mode: host, a different process may already own 127.0.0.1:5225.
# Do not mistake that process for this bridge's daemon during readiness checks.
if port_listening 5225; then
    echo "[entrypoint] ERROR: TCP port 5225 is already listening in the host network namespace."
    echo "[entrypoint] Stop the other simplex-chat/bridge process before starting this container."
    exit 1
fi

# ── Start simplex-chat daemon as non-root ──────────────────────────
echo "[entrypoint] Starting simplex-chat daemon as UID $PUID..."
echo "[entrypoint]   simplex-chat ${FLAGS[*]}"

# Bound the daemon log so a long-running bot can't fill the appdata share.
# Unraid's LogMaxSize/LogMaxFile only govern the Docker log driver, not this
# file. Truncate at start, and cap the size on every boot.
DAEMON_LOG="/data/daemon.log"
MAX_LOG_BYTES=$((10 * 1024 * 1024))

if [ -f "$DAEMON_LOG" ]; then
    LOG_SIZE=$(stat -c '%s' "$DAEMON_LOG" 2>/dev/null || echo 0)

    if [ "${LOG_SIZE:-0}" -gt "$MAX_LOG_BYTES" ]; then
        echo "[entrypoint] daemon.log is ${LOG_SIZE} bytes — trimming to last 1MB"

        # mv is safe here: the daemon has not been started yet, so nothing
        # holds the old inode open.
        gosu "$PUID:$PGID" sh -c \
            'tail -c 1048576 /data/daemon.log > /data/daemon.log.tmp 2>/dev/null && mv -f /data/daemon.log.tmp /data/daemon.log' || :
    fi
fi

# The daemon's stdout is redirected inside the inner shell, i.e. as the
# daemon user, NOT by this root shell. After the chown above, root owns
# nothing under /data and — with caps limited to CHOWN/SETUID/SETGID — has
# no DAC_OVERRIDE to bypass that, so a root-side redirect fails EACCES.
# Passing the flags positionally through "$@" keeps the display name a single
# argv element (no shell re-parsing of its spaces), and `exec` makes $! the
# simplex-chat process itself so signals reach the daemon directly.
gosu "$PUID:$PGID" sh -c \
    'exec simplex-chat "$@" > /data/daemon.log 2>&1' \
    sh "${FLAGS[@]}" &

DAEMON_PID=$!

echo "[entrypoint] Daemon PID: $DAEMON_PID"

# ── Wait for WebSocket readiness ──────────────────────────────────
# Wait for the daemon to bind 5225. The default (15s) suits native amd64;
# emulated/slow ARM boards can need longer, so it is env-tunable.
STARTUP_TIMEOUT="${SIMPLEX_STARTUP_TIMEOUT:-15}"

case "$STARTUP_TIMEOUT" in
    ''|*[!0-9]*)
        echo "[entrypoint] ERROR: SIMPLEX_STARTUP_TIMEOUT must be a positive integer"
        exit 1
        ;;
esac

if [ "$STARTUP_TIMEOUT" -lt 1 ]; then
    echo "[entrypoint] ERROR: SIMPLEX_STARTUP_TIMEOUT must be >= 1"
    exit 1
fi

for i in $(seq 1 "$STARTUP_TIMEOUT"); do
    if port_listening 5225; then
        echo "[entrypoint] WebSocket API ready on port 5225"
        break
    fi

    # Gate on the port only. Do NOT test `kill -0 $DAEMON_PID` here: $! is the
    # PID of the `gosu` wrapper, and it is not a reliable proxy for the
    # daemon's liveness across the gosu -> sh -> simplex-chat exec chain. An
    # early-exit check on it fires within milliseconds of launch and kills
    # healthy startup — which is exactly what CI caught when this was added.
    if [ "$i" -eq "$STARTUP_TIMEOUT" ]; then
        echo "[entrypoint] ERROR: simplex-chat failed to start within ${STARTUP_TIMEOUT}s"
        tail -20 "$DATA_DIR/daemon.log" 2>/dev/null || true
        kill "$DAEMON_PID" 2>/dev/null || true
        exit 1
    fi

    sleep 1
done

# ── Bot setup and per-start reconciliation ─────────────────────────
# The first start creates the address and applies one-time settings (the bot
# command menu). EVERY start, the first included, then reconciles what the
# operator controls through environment variables. SIMPLEX_AUTO_ACCEPT used to
# be honoured only while .setup-complete was absent, so flipping it on an
# existing database silently did nothing. Upstream's own bot init re-applies
# its address settings on every start for the same reason (Bot.hs:55-71), and
# /_address_settings is idempotent: it answers userContactLinkUpdated even when
# nothing changes (Library/Commands.hs:2552-2553), so repeating it is safe.
SETUP_MARKER="$DATA_DIR/.setup-complete"

if [ -f "$SETUP_MARKER" ]; then
    SETUP_FIRST_RUN=0
else
    SETUP_FIRST_RUN=1
    sleep 2
fi
export SETUP_FIRST_RUN

if true; then
    if [ "$SETUP_FIRST_RUN" = "1" ]; then
        echo "[entrypoint] Setting up bot address..."
    else
        echo "[entrypoint] Reconciling bot address settings..."
    fi

    # /tmp, not /data: this redirect is performed by the root shell, which
    # has no write access to /data after the chown (see the daemon launch
    # above). The setup log is diagnostic output, not persistent state.
    SETUP_LOG="/tmp/setup.log"

    # Run as the daemon user; capture exit status explicitly — a `| sed` pipe
    # after the heredoc would otherwise mask python's exit code (sed always
    # exits 0), which is why the log is replayed afterwards instead.
    if gosu "$PUID:$PGID" python3 - <<'PYEOF' > "$SETUP_LOG" 2>&1
import asyncio
import json
import os
import sys
import websockets


def store_error_type(resp):
    """Pull the StoreError tag out of a chatCmdError envelope, if present.

    On failure the daemon replies (apps/simplex-chat/Server.hs, ObjChatCmdError):
      {"type": "chatCmdError",
       "chatError": {"type": "errorStore", "storeError": {"type": "<tag>"}}}
    A chatCmdError that wraps something other than a store error (agent,
    database, ...) returns None here, and callers treat that as an
    unexpected failure rather than guessing a storeError tag for it.
    """
    chat_error = resp.get('chatError', {})
    if chat_error.get('type') == 'errorStore':
        return chat_error.get('storeError', {}).get('type')
    return None


def extract_link(contact_link):
    """connLinkContact carries a full link, a short link, or both."""
    return contact_link.get('connFullLink') or contact_link.get('connShortLink')


async def send_and_await(ws, corr_id, cmd, attempts=10, per_attempt_timeout=1):
    """Send one command and wait for the reply carrying the same corrId.

    Matching on corrId (not on response type or substring) is what lets this
    survive unrelated traffic arriving on the same socket — a contact
    connecting, another event firing — between the send and the reply we
    actually asked for.
    """
    await ws.send(json.dumps({'corrId': corr_id, 'cmd': cmd}))

    for _ in range(attempts):
        try:
            evt = await asyncio.wait_for(ws.recv(), timeout=per_attempt_timeout)
        except asyncio.TimeoutError:
            break

        try:
            data = json.loads(evt)
        except json.JSONDecodeError:
            continue

        if data.get('corrId') == corr_id:
            return data.get('resp', {})

    return None


class BotCommandsError(Exception):
    pass


def validate_bot_commands(value):
    """Return None if `value` parses as upstream's botCommandsP, else a reason.

    The daemon parses `/set bot commands <value>` with botCommandsP followed by
    end-of-input (Library/Commands.hs:7169-7185, 7099), and a value that does not
    parse is not always reported back as a clear chatCmdError. Checking here,
    with the same grammar, turns a silently ignored menu into an explicit
    startup error before anything is sent. Mirrors attoparsec's backtracking:
    sepBy' gives up on a trailing separator and the leftover then fails
    end-of-input, so "a:/b," is invalid, while an empty menu "m:{}" is valid.
    """
    def quoted_or_till(text, i, stops):
        if i < len(text) and text[i] == "'":
            j = text.find("'", i + 1)
            if j != -1:
                return text[i + 1:j], j + 1
        j = i
        while j < len(text) and text[j] not in stops:
            j += 1
        return text[i:j], j

    def command(text, i):
        label, i = quoted_or_till(text, i, ':')
        if i >= len(text) or text[i] != ':':
            raise BotCommandsError(f"expected ':' after the label at position {i}")
        i += 1
        if not label:
            raise BotCommandsError('empty command label')
        if i >= len(text):
            raise BotCommandsError('missing command after the label')
        if text[i] == '{':
            j = commands(text, i + 1)
            if j >= len(text) or text[j] != '}':
                raise BotCommandsError(f"expected '}}' at position {j}")
            return j + 1
        if text[i] == '/':
            i += 1
        cmd, i = quoted_or_till(text, i, ':,}')
        if not cmd.split():
            raise BotCommandsError('empty command')
        return i

    def commands(text, i):
        try:
            j = command(text, i)
        except BotCommandsError:
            return i
        while j < len(text) and text[j] == ',':
            try:
                j = command(text, j + 1)
            except BotCommandsError:
                return j
        return j

    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        return 'contains a control character (newline, tab, ...)'
    text = value.rstrip()
    try:
        end = commands(text, 0)
    except BotCommandsError as e:
        return str(e)
    if end != len(text):
        # Re-run strictly from the failing item to report why it stopped.
        try:
            command(text, end + 1 if text[end:end + 1] == ',' else end)
        except BotCommandsError as e:
            return f'at position {end}: {e}'
        return f'unexpected text at position {end}'
    return None


async def setup():
    async with websockets.connect(
        'ws://127.0.0.1:5225',
        open_timeout=10
    ) as ws:

        # ── Resolve the active user ───────────────────────────────────
        # Needed below for /_address_settings, which takes a literal
        # userId (Library/Commands.hs:7027) rather than acting on
        # "the active user" implicitly.
        user_id = None

        user_resp = await send_and_await(ws, 's1', '/user')
        if user_resp:
            rtype = user_resp.get('type')
            # activeUser carries the profile; prefer the active profile's id,
            # and only fall back to the active entry of a multi-user list.
            if rtype == 'activeUser':
                user_id = user_resp.get('user', {}).get('userId')
            elif rtype == 'usersList':
                active = [u for u in user_resp.get('users', []) if u.get('activeUser')]
                if active:
                    user_id = active[0].get('userId')

        # ── Resolve the bot's contact address ─────────────────────────
        #
        # /ad (APICreateMyAddress) is NOT idempotent: it fails with
        # chatCmdError/duplicateContactLink when an address already exists
        # (Library/Commands.hs:2487-2491: getUserAddress Right _ ->
        # throwError SEDuplicateContactLink). Calling it unconditionally on
        # every first-run attempt means any crash between address creation
        # and writing the .setup-complete marker below — a WS timeout,
        # ConnectionClosed, PayloadTooBig, a plain `docker kill` — leaves the
        # container unable to ever start again: /ad fails forever on an
        # address that already exists, and restart: unless-stopped turns
        # that into an infinite crash loop around a perfectly valid identity.
        #
        # Upstream's own bot init (Bot.hs:55-63) never hits this because it
        # checks first. Mirror that: ask ShowMyAddress, and only create when
        # the store reports there is truly no address yet.
        address = None

        show_resp = await send_and_await(ws, 's2', '/show_address')

        if show_resp and show_resp.get('type') == 'userContactLink':
            contact_link = show_resp.get('contactLink', {})
            address = extract_link(contact_link.get('connLinkContact', {}))
            if user_id is None:
                user_id = (show_resp.get('user') or {}).get('userId')

        elif show_resp and store_error_type(show_resp) == 'userContactLinkNotFound':
            create_resp = await send_and_await(ws, 's2b', '/ad')

            if create_resp and create_resp.get('type') == 'userContactLinkCreated':
                address = extract_link(create_resp.get('connLinkContact', {}))
                if user_id is None:
                    user_id = (create_resp.get('user') or {}).get('userId')

            elif create_resp and store_error_type(create_resp) == 'duplicateContactLink':
                # Lost a race: something created the address between our
                # /show_address and this /ad. Don't fail the run over it —
                # ask again instead, same as a cold start would.
                retry_resp = await send_and_await(ws, 's2c', '/show_address')

                if retry_resp and retry_resp.get('type') == 'userContactLink':
                    contact_link = retry_resp.get('contactLink', {})
                    address = extract_link(contact_link.get('connLinkContact', {}))
                    if user_id is None:
                        user_id = (retry_resp.get('user') or {}).get('userId')
                else:
                    print(
                        '[setup] ERROR: /ad reported duplicateContactLink but the '
                        'address could not be re-read: '
                        + json.dumps(retry_resp, ensure_ascii=False)
                    )

            else:
                print(
                    '[setup] ERROR: /ad failed: '
                    + json.dumps(create_resp, ensure_ascii=False)
                )

        else:
            print(
                '[setup] ERROR: /show_address returned an unexpected response: '
                + json.dumps(show_resp, ensure_ascii=False)
            )

        # Reconcile address settings on every start (see the shell comment above
        # SETUP_MARKER). SIMPLEX_AUTO_ACCEPT=false must actively switch auto-accept
        # OFF: the daemon keeps the previous value, so merely skipping the command
        # would leave an address that still auto-accepts after the operator asked
        # for the opposite. Omitting `autoAccept` is how AddressSettings expresses
        # "disabled" (the field is optional upstream).
        auto_accept = os.environ.get('SIMPLEX_AUTO_ACCEPT', 'true') == 'true'

        if user_id is None:
            # Do NOT guess an id: applying settings to the wrong profile is
            # worse than leaving auto-accept as it was, and it fails silently.
            print(
                '[setup] WARNING: could not determine userId — '
                'address settings NOT reconciled'
            )
            print(
                '[setup] Accept contact requests manually '
                'in the SimpleX app'
            )

        else:
            if auto_accept:
                settings = json.dumps({
                    'businessAddress': False,
                    'autoAccept': {
                        'acceptIncognito': False
                    }
                })
            else:
                settings = json.dumps({'businessAddress': False})

            addr_settings_resp = await send_and_await(
                ws, 's3', f'/_address_settings {user_id} {settings}'
            )

            if addr_settings_resp and addr_settings_resp.get('type') == 'userContactLinkUpdated':
                if auto_accept:
                    print('[setup] Auto-accept enabled')
                else:
                    print('[setup] Auto-accept disabled')
            else:
                print(
                    '[setup] WARNING: /_address_settings was not '
                    f'confirmed for userId {user_id} — '
                    'auto-accept state may not match SIMPLEX_AUTO_ACCEPT: '
                    + json.dumps(addr_settings_resp, ensure_ascii=False)
                )

        # Configure bot commands if provided.
        # One-time: the menu is only applied on the first start (marker absent),
        # so it keeps its historical semantics; per-start reconcile is limited to
        # address settings.
        first_run = os.environ.get('SETUP_FIRST_RUN', '1') == '1'
        bot_commands = (
            os.environ.get('SIMPLEX_BOT_COMMANDS', '').strip() if first_run else ''
        )
        bot_commands_confirmed = True  # vacuously true: none were requested

        bad_commands = validate_bot_commands(bot_commands) if bot_commands else None

        if bad_commands is not None:
            # Never sent: see validate_bot_commands for why the daemon is not a
            # reliable judge of a malformed menu.
            bot_commands_confirmed = False
            print(
                '[setup] ERROR: invalid SIMPLEX_BOT_COMMANDS, not sent to the '
                f'daemon: {bad_commands}'
            )
            print(
                "[setup] Expected: 'Label':/keyword [params],... "
                "or 'Label':{...} for a sub-menu"
            )

        elif bot_commands and user_id is not None:
            cmd = f'/set bot commands {bot_commands}'
            bot_cmd_resp = await send_and_await(ws, 's4', cmd)
            rtype = bot_cmd_resp.get('type') if bot_cmd_resp else None

            if rtype in ('userProfileUpdated', 'cmdOk'):
                bot_commands_confirmed = True
                print(f'[setup] Bot commands configured: {bot_commands[:80]}...')

            elif rtype == 'chatCmdError':
                # A rejected menu (bad grammar — see botCommandsP,
                # Library/Commands.hs:7169-7185) must NOT be reported as
                # configured. The previous code set confirmed=True on
                # chatCmdError too, so the same run logged both
                # "WARNING: bot commands may have failed" and
                # "Bot commands configured" for an invalid menu.
                bot_commands_confirmed = False
                print(
                    '[setup] ERROR: bot commands rejected by daemon: '
                    + json.dumps(bot_cmd_resp, ensure_ascii=False)
                )

            else:
                bot_commands_confirmed = False
                print(
                    '[setup] WARNING: /set bot commands was not confirmed: '
                    + json.dumps(bot_cmd_resp, ensure_ascii=False)
                )

        elif bot_commands and user_id is None:
            bot_commands_confirmed = False
            print('[setup] WARNING: cannot set bot commands — userId unknown')

        # Save the contact address.
        if address:
            print(f'[setup] Bot address: {address[:80]}...')

            with open('/data/bot_address.txt', 'w') as f:
                f.write(address + '\n')

        else:
            print(
                '[setup] ERROR: no contact link received — '
                'setup will retry on next start'
            )
            sys.exit(1)

        if not bot_commands_confirmed:
            # No .setup-complete marker on this path either: SIMPLEX_BOT_COMMANDS
            # is operator-controlled, so surface the failure loudly and retry on
            # the next restart rather than silently run with a half-applied (or
            # falsely "confirmed") command menu. /show_address above is
            # idempotent, so retrying the whole block costs nothing once the
            # value is fixed.
            print(
                '[setup] ERROR: bot command configuration failed — '
                'setup will retry on next start'
            )
            sys.exit(1)


asyncio.run(setup())
PYEOF
    then
        sed 's/^/[setup] /' "$SETUP_LOG"

        if [ "$SETUP_FIRST_RUN" = "1" ]; then
            # Create marker as daemon user.
            gosu "$PUID:$PGID" touch "$SETUP_MARKER"
            echo "[entrypoint] First-run setup completed successfully"
        else
            echo "[entrypoint] Address settings reconciled"
        fi

    elif [ "$SETUP_FIRST_RUN" = "1" ]; then
        echo "[entrypoint] WARNING: first-run setup did not complete — will retry on next restart"
        tail -20 "$SETUP_LOG" | sed 's/^/[setup] /'
    else
        # The daemon is up and keeps the settings it already stored, so a failed
        # reconcile is not a reason to stop the container; it is retried next start.
        echo "[entrypoint] WARNING: address-settings reconcile did not complete — keeping stored settings, will retry on next restart"
        tail -20 "$SETUP_LOG" | sed 's/^/[setup] /'
    fi
fi

# ── Optional SOCAT bridge ──────────────────────────────────────────
# WARNING: when enabled, the WebSocket API becomes reachable from any IP that
# can reach the listen address (all interfaces unless SIMPLEX_SOCAT_BIND pins
# one; under network_mode: host that means the whole host). The simplex-chat
# WebSocket protocol has no built-in authentication. Only enable on trusted
# networks or behind a firewall (see "Securing the socat port" in the README).
if [ -n "${SIMPLEX_SOCAT_PORT:-}" ]; then

    case "$SIMPLEX_SOCAT_PORT" in
        ''|*[!0-9]*)
            echo "[entrypoint] ERROR: SIMPLEX_SOCAT_PORT must be numeric"
            exit 1
            ;;
    esac

    if [ "$SIMPLEX_SOCAT_PORT" -lt 1 ] || [ "$SIMPLEX_SOCAT_PORT" -gt 65535 ]; then
        echo "[entrypoint] ERROR: SIMPLEX_SOCAT_PORT must be between 1 and 65535"
        exit 1
    fi

    # 5225 is already bound by the daemon on 127.0.0.1. socat listens on
    # 0.0.0.0 by default, so binding the same port fails with EADDRINUSE — and
    # because the healthcheck probes 127.0.0.1:5225 (the daemon, not socat),
    # the container still reports healthy while the bridge is dead. Fail loudly
    # here instead of shipping a silently broken proxy.
    if [ "$SIMPLEX_SOCAT_PORT" -eq 5225 ]; then
        echo "[entrypoint] ERROR: SIMPLEX_SOCAT_PORT must NOT be 5225"
        exit 1
    fi

    # Without bind= socat listens on every interface, and Docker ignores `-p`
    # under network_mode: host, so "0.0.0.0" there means every interface of the
    # HOST, not of a container network. The default keeps that historical
    # behaviour (bridge-networking users need it); SIMPLEX_SOCAT_BIND lets a host
    # -network operator pin one address (e.g. a LAN IP or 127.0.0.1) instead of
    # relying on an external firewall. IPv4 literal only: a hostname would be
    # resolved at start and could silently widen the bind.
    SOCAT_BIND="${SIMPLEX_SOCAT_BIND:-0.0.0.0}"

    if ! printf '%s' "$SOCAT_BIND" | grep -Eq '^([0-9]{1,3}\.){3}[0-9]{1,3}$'; then
        echo "[entrypoint] ERROR: SIMPLEX_SOCAT_BIND must be an IPv4 address (got: $SOCAT_BIND)"
        exit 1
    fi

    echo "[entrypoint] *** WARNING: Exposing WebSocket API on $SOCAT_BIND:$SIMPLEX_SOCAT_PORT ***"
    if [ "$SOCAT_BIND" = "0.0.0.0" ]; then
        echo "[entrypoint] *** Listening on ALL interfaces (the whole host under network_mode: host); set SIMPLEX_SOCAT_BIND to narrow it ***"
    fi
    echo "[entrypoint] *** No authentication — only use on trusted networks ***"

    echo "[entrypoint] Starting socat bridge..."

    socat "TCP-LISTEN:$SIMPLEX_SOCAT_PORT,bind=$SOCAT_BIND,reuseaddr,fork" \
        TCP:127.0.0.1:5225 &

    SOCAT_PID=$!

    # Confirm the listener actually came up; otherwise the bridge is dead and
    # only a manual `ss -tln | grep $SIMPLEX_SOCAT_PORT` would reveal it.
    for i in $(seq 1 10); do
        if port_listening "$SIMPLEX_SOCAT_PORT"; then
            echo "[entrypoint] socat bridge listening on port $SIMPLEX_SOCAT_PORT"
            break
        fi

        if ! kill -0 "$SOCAT_PID" 2>/dev/null; then
            echo "[entrypoint] ERROR: socat exited immediately"
            exit 1
        fi

        if [ "$i" -eq 10 ]; then
            echo "[entrypoint] ERROR: socat did not start within 10s"
            exit 1
        fi

        sleep 1
    done
fi

# ── Periodic daemon.log rotation ────────────────────────────────────
# The boot-time trim only helps on restart. A container left up for months
# would still grow without bound, so trim hourly in the background.
#
# Truncate in place — never mv. The running daemon holds daemon.log open by
# inode, so replacing the file would send all further output to an unlinked
# inode where it is silently lost. Truncating keeps the same inode open and
# the daemon simply keeps writing into it.
#
# Runs as the daemon user: after the entrypoint's chown, root has no write
# access to /data without CAP_DAC_OVERRIDE, which cap_drop: ALL removes.
# Single quotes are intentional: the inner shell expands the size at runtime,
# and the one exception (MAX_LOG_BYTES) is spliced in from this shell.

# shellcheck disable=SC2016
gosu "$PUID:$PGID" sh -c '
    while true; do
        sleep 3600

        if [ -f /data/daemon.log ]; then
            SIZE=$(stat -c "%s" /data/daemon.log 2>/dev/null || echo 0)

            if [ "${SIZE:-0}" -gt '"$MAX_LOG_BYTES"' ]; then
                truncate -s 0 /data/daemon.log 2>/dev/null || : > /data/daemon.log
                echo "[entrypoint] daemon.log exceeded max size — truncated"
            fi
        fi
    done
' &

LOG_ROTATOR_PID=$!

# ── Ready ──────────────────────────────────────────────────────────
echo ""
echo "=== SimpleX Bridge ready ==="
echo "  Bot name: $SIMPLEX_DISPLAY_NAME"
echo "  Running as: PUID=$PUID PGID=$PGID"
echo "  DNS: OK ($DNS_CHECK_HOST)"

if [ -f "$DATA_DIR/bot_address.txt" ]; then
    echo "  Bot address: $(cat "$DATA_DIR/bot_address.txt")"
fi

echo ""

wait "$DAEMON_PID"
