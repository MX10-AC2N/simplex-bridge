# SimpleX Bridge — MX10-AC2N

**English** | [Français](README.fr.md)

A Dockerized SimpleX Chat bot daemon exposing the SimpleX CLI WebSocket API.

This repository is a maintained fork of
[libre-7/simplex-bridge](https://github.com/libre-7/simplex-bridge), extended with
a Home Assistant-oriented validation suite and hardened startup.

Docker images are published to GitHub Container Registry:

`ghcr.io/mx10-ac2n/simplex-bridge`

[![WebSocket Validation](https://github.com/MX10-AC2N/simplex-bridge/actions/workflows/ws-validation.yml/badge.svg)](https://github.com/MX10-AC2N/simplex-bridge/actions/workflows/ws-validation.yml)

## Features

- SimpleX Chat daemon running in WebSocket mode.
- Automatic bot profile and contact address creation (idempotent — safe across restarts).
- Persistent database and bot identity.
- Unprivileged daemon execution using configurable PUID and PGID.
- Docker DNS permission correction at startup, verified under the daemon identity.
- Received attachments stored in a dedicated volume, made world-readable so Home
  Assistant can mount it read-only.
- Docker security hardening (dropped capabilities, no-new-privileges), applied by
  the Compose file at run time rather than by the image (see below).
- Multi-architecture images (AMD64 and ARM64).
- Automated WebSocket validation suite (T01–T19) certifying everything the
  Home Assistant integration relies on.

## Quick Start

Clone the repository:

```bash
git clone https://github.com/MX10-AC2N/simplex-bridge.git
cd simplex-bridge
```

Build and start:

```bash
docker compose -f docker-compose.yml -f docker-compose.build.yml up -d --build
```

View logs:

```bash
docker compose logs -f simplex-bridge
```

Retrieve the bot contact address:

```bash
docker compose exec simplex-bridge cat /data/bot_address.txt
```

The named Docker volume `simplex-data` stores the SimpleX database and bot
identity. Incoming attachments are stored separately in `simplex-inbox`; the
optional shared outbox is `simplex-outbox`. Back up `simplex-data` regularly.

## Using the Published Image

`docker-compose.yml` runs the image published by this fork, pinned by digest
(v1.7.0), so no build is involved:

```bash
docker compose pull
docker compose up -d
```

To upgrade, read the new release's digest and replace the one in
`docker-compose.yml`:

```bash
docker buildx imagetools inspect ghcr.io/mx10-ac2n/simplex-bridge:<tag>
```

Use the top-level `Digest:` line, not a per-platform one. Avoid `latest`: it
moves with `main`.

## Configuration

| Variable | Default | Description |
|---|---|---|
| `SIMPLEX_DISPLAY_NAME` | SimpleX Bridge | Bot display name |
| `SIMPLEX_AUTO_ACCEPT` | true | Automatic contact acceptance; re-applied on every start (`false` switches it off on an existing address) |
| `SIMPLEX_FILES_ENABLED` | true | Enable file transfers |
| `SIMPLEX_MARK_READ` | true | Automatically mark messages as read. Set `false` if Home Assistant should show unread counters |
| `SIMPLEX_TOR` | false | Pass `-x`: route **all** traffic through a SOCKS5 proxy at `127.0.0.1:9050`. The image ships no Tor client; without one listening there the container starts but cannot reach any server |
| `SIMPLEX_STARTUP_TIMEOUT` | 15 | WebSocket startup timeout (seconds) |
| `SIMPLEX_FILES_DIR` | `/data/received_files` | Directory used by the CLI for received attachments (`--files-folder`); its `.tmp/` subfolder is the CLI temp folder (`--temp-folder`), kept on the same volume so downloads can be renamed into place |
| `SIMPLEX_DNS_CHECK_HOST` | smp5.simplex.im | DNS preflight hostname |
| `SIMPLEX_SOCAT_PORT` | unset | Optional socat listener port |
| `SIMPLEX_SOCAT_BIND` | `0.0.0.0` | IPv4 address the socat listener binds to (only used with `SIMPLEX_SOCAT_PORT`) |
| `SIMPLEX_BOT_COMMANDS` | unset | Bot command menu in SimpleX syntax |
| `PUID` | 99 | Daemon user ID |
| `PGID` | 100 | Daemon group ID |
| `TZ` | UTC | Container timezone |

PUID must be non-zero. The daemon is intentionally not run as root.

### Shared attachment volumes with Home Assistant

The Compose file gives the attachment volumes stable Docker names:
`simplex-inbox` and `simplex-outbox`. A separate Home Assistant Compose project
can mount those exact volumes as `external: true`. Files landing in the inbox
are created group/world-readable by design (`umask 0022`), so the integration
can serve them without permission issues. Keep `simplex-data` private to this
bridge container; it contains the SimpleX database and identity keys.

## DNS Permission Fix

### Problem

Docker generates `/etc/resolv.conf` and `/etc/hosts` when a container starts.

On some systems, these files can have restrictive permissions such as:

```text
-rw-r----- root root /etc/resolv.conf
-rw-r----- root root /etc/hosts
```

The SimpleX daemon runs as an unprivileged user.

If this user cannot read these files, DNS resolution fails even when the
Docker host itself can resolve the same domains.

### Solution

The entrypoint corrects these permissions at container startup:

```bash
chmod 0644 /etc/resolv.conf
chmod 0644 /etc/hosts
```

It then verifies that the daemon user can read:

- `/etc/resolv.conf`
- `/etc/hosts`
- `/etc/nsswitch.conf`

Finally, it checks DNS resolution using the same UID/GID as the daemon:

```bash
gosu "$PUID:$PGID" getent ahostsv4 smp5.simplex.im
```

The DNS check is retried three times.

If resolution still fails, startup stops with diagnostic information.

This correction is performed at runtime because Docker creates or mounts
these files when the container starts. Changing their permissions in the
Dockerfile would not solve the problem.

### DNS Configuration

The hostname used by the DNS preflight can be changed:

```yaml
environment:
  SIMPLEX_DNS_CHECK_HOST: "smp5.simplex.im"
```

The default is `smp5.simplex.im`.

### DNS Troubleshooting

Check container logs:

```bash
docker compose logs --tail=150 simplex-bridge
```

Check resolver permissions:

```bash
docker compose exec simplex-bridge ls -l \
  /etc/resolv.conf \
  /etc/hosts \
  /etc/nsswitch.conf
```

Test DNS as the daemon user:

```bash
docker compose exec simplex-bridge \
  gosu 99:100 getent ahostsv4 smp5.simplex.im
```

If this fails, inspect Docker networking, DNS forwarding and host firewall
rules.

## Network and Security

The WebSocket API listens on:

```text
127.0.0.1:5225
```

The API does not provide authentication by default.

Host networking is recommended when clients (Home Assistant, Hermes Agent)
run on the same machine.

For the [MX10-AC2N Home Assistant integration](https://github.com/MX10-AC2N/SimpleX-Chat_HA)
on the same Linux host, configure **both** `homeassistant` and
`simplex-bridge` with `network_mode: host`. In the integration, use
`ws://127.0.0.1:5225` (this is also its default URL). No Docker port mapping
and no SOCAT proxy are needed for this topology.

The host's TCP port 5225 must be free before the bridge starts. The entrypoint
fails closed if another process already listens on that port, instead of
mistaking an unrelated listener for the SimpleX daemon.

The container drops all Linux capabilities except:

- CHOWN
- SETUID
- SETGID

These are required by the root entrypoint to prepare data ownership and drop
privileges.

The following protection remains enabled:

```yaml
security_opt:
  - no-new-privileges:true
```

### Hardening comes from how you run the image

The image itself is **not** hardened: it declares no `USER`, so PID 1 starts as
root with Docker's default capabilities. The entrypoint uses root only to
prepare ownership, then drops the SimpleX daemon to `PUID:PGID` through
`gosu` (`PUID=0` is rejected). The capability restrictions, `no-new-privileges`
and the `tmpfs` are applied by `docker-compose.yml`, so **they only exist when
you run the image with those options**. A bare `docker run ghcr.io/...` gets
none of them. The equivalent of the Compose file is:

```bash
docker run -d --name simplex-bridge --network host \
  --cap-drop ALL --cap-add CHOWN --cap-add SETUID --cap-add SETGID \
  --security-opt no-new-privileges:true \
  --tmpfs /tmp \
  -v simplex-data:/data \
  -v simplex-inbox:/data/received_files \
  -v simplex-outbox:/config/simplex_outbox \
  -e PUID=99 -e PGID=100 \
  ghcr.io/mx10-ac2n/simplex-bridge@sha256:<digest>
```

Do not drop the three `--cap-add` entries: the entrypoint needs them to chown
`/data` and to switch user, and without them the container fails at startup.
The Unraid template does not set these options either (its `ExtraParams` is
empty), so add them there if you want the same protection.

### What ends up in `daemon.log`

The daemon's WebSocket server logs every command it receives
(`received command <corrId> : <cmd>`, upstream `apps/simplex-chat/Server.hs`),
and the entrypoint redirects the daemon's output to `/data/daemon.log`. That
file therefore contains the text of the commands your client sends, including
message bodies, and it sits in the `/data` volume that you back up. Treat the
volume as sensitive, exclude `daemon.log` from backups you share, and note that
past 10 MB it is trimmed to its last 1 MB at startup, and an hourly job truncates it once it exceeds 10 MB.

### SOCAT Warning

If `SIMPLEX_SOCAT_PORT` is enabled, socat can expose an unauthenticated
listener on the network.

Only enable this feature on trusted networks.

Do not expose the WebSocket API directly to the Internet.

### Securing the socat port

The default setup needs none of this: leave `SIMPLEX_SOCAT_PORT` unset and
clients on the same host reach `ws://127.0.0.1:5225` directly.

If you do enable socat, know what it binds. By default the bridge listens on
`0.0.0.0`, i.e. **every interface**; set `SIMPLEX_SOCAT_BIND` to a single IPv4
address (for example the host's LAN IP) to narrow it. The firewall options
below remain advisable either way.

Historically the bridge ran `socat TCP-LISTEN:<port>` with no bind address. Under `network_mode: host` (the `docker-compose.yml` default) that
means every interface of the host, and Docker ignores `ports:` / `-p` in host
mode, so `-p 127.0.0.1:...` cannot narrow it. Restrict it with one of the
options below. These recipes are adapted from the upstream project, which
verified them against a v1.0.1 image on bridge networking; they have **not**
been re-run against this image, so check each one with the `curl` probe shown.

**Option A: host firewall allowlist (host networking).** Filter on the
`INPUT` chain. Docker's `DOCKER-USER` chain only sees forwarded traffic, which a
host-network container never produces.

```bash
# Drop the socat port (here 5226) for everything except the LAN and loopback
sudo iptables -I INPUT -p tcp --dport 5226 ! -i lo ! -s 192.168.1.0/24 -j DROP

# From an address outside the allowlist this must now fail or time out:
curl -i -m 5 -H "Upgrade: websocket" -H "Connection: Upgrade" \
  -H "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==" -H "Sec-WebSocket-Version: 13" \
  http://<host-ip>:5226/
```

**Option B: loopback-only publish (bridge networking, no host mode).** Without
`network_mode: host`, publishing to `127.0.0.1` keeps the port unreachable from
other machines. Keep the `cap_drop`, `cap_add` and `no-new-privileges` options
from `docker-compose.yml`.

```bash
docker run -d --name simplex-bridge \
  -p 127.0.0.1:5226:5226 -e SIMPLEX_SOCAT_PORT=5226 \
  ghcr.io/mx10-ac2n/simplex-bridge:<tag>
```

**Option C: authenticating reverse proxy.** Put nginx with HTTP Basic auth in
front, listening on a different port, and still block the socat port from the
network with Option A (otherwise clients can skip the proxy and hit socat
directly). Basic auth over plain HTTP is base64, not encryption: terminate TLS
in front of it.

```bash
printf 'botuser:%s\n' "$(openssl passwd -apr1 'CHANGE-ME')" > .htpasswd
```

```nginx
map $http_upgrade $connection_upgrade { default upgrade; "" close; }
server {
  listen 8080;
  location / {
    auth_basic "SimpleX Bot";
    auth_basic_user_file /etc/nginx/.htpasswd;
    proxy_pass http://127.0.0.1:5226;   # the socat port; adjust if not host networking
    proxy_http_version 1.1;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection $connection_upgrade;
    proxy_read_timeout 3600s;           # long-lived bot socket
  }
}
```

Without credentials the proxy must answer `401`:
`curl -s -o /dev/null -w '%{http_code}\n' http://localhost:8080/`.

### Bot Commands

You can expose a command menu to users:

```yaml
SIMPLEX_BOT_COMMANDS: "'Help':/help,'Status':/status,'Info':/info"
```

Full syntax (nested menus supported):

```text
'Label':/keyword,'Menu':{'Sub':/sub <param>}
```

See the official documentation:
https://github.com/simplex-chat/simplex-chat/blob/stable/bots/README.md

## WebSocket Validation Suite

`tests/ws-validate.py` (run by
[`.github/workflows/ws-validation.yml`](.github/workflows/ws-validation.yml))
validates the complete gateway contract for the Home Assistant integration:

| Interaction HA | Test(s) |
|---|---|
| `binary_sensor.simplex_chat_connection` + reconnect backoff | T01, T07 |
| RPC protocol `{"corrId","cmd"}` (string mode), correlation | T02, T03, T04 |
| Resilience to malformed frames, concurrent connections | T05, T06 |
| `list_contacts` / `create_invite` / `accept_invite` / `send_message` | T10, T11, T12 |
| Long-run stability under real traffic | T08 |
| Incoming event flux: alias, direction, item_id, text (incl. image/video/file) | T09 |
| HA chat-item mapping replay (regression guard on CLI serialization) | T13 |

Run locally:

```bash
python3 tests/ws-validate.py --url ws://127.0.0.1:5225
```

### Interactive pairing (single run)

The workflow is a `workflow_dispatch` with adjustable parameters (contact wait,
reply window). During the run:

1. T12 publishes a fresh invitation link in the logs and in the run Summary
   (line `INVITE LINK: …`);
2. open that link in the SimpleX app on your phone while the run waits;
3. the bot sends a validation ping to the new contact;
4. reply from your phone within the reply window (default 90 s, countdown
   displayed). Detection keeps running during T08, and T09 evaluates the
   whole run — a slightly late reply is still counted.

Each CI run creates a brand-new bot identity (the volume is destroyed by
`down -v`), so always reply in the thread that just received the ping — not
in an older "SimpleX Bridge" thread from a previous run.

### Certified baseline

**Baseline: [12 PASS / 1 WARN / 0 FAIL](docs/validation-baseline.md)** — run
dated 2026-11-23, SimpleX CLI 7.1.4.0 / simplexmq 7.1.0.18, `websockets` 17.4.

CLI 7.1.5 (T01–T19): **[19 PASS / 0 WARN / 0 FAIL](docs/validation-baseline-7.1.5.md)** (latest run 2026-12-12, autonomous peers); T01–T17 certified on 3 green runs, T18 and T19 on one run each.

Reference run: https://github.com/MX10-AC2N/simplex-bridge/actions/runs/48508188135

Immutable reference run:
https://github.com/MX10-AC2N/simplex-bridge/actions/runs/45246557568

The badge reflects the **latest** run (it turns red if a future change breaks
the contract); the frozen baseline lives in
[`docs/validation-baseline.md`](docs/validation-baseline.md).

## Other Integrations (fork heritage)

The upstream fork ships a Hermes Agent integration helper:

```bash
bash install-websockets.sh
```

This helper installs the WebSocket dependency and checks the Hermes Agent
environment (`SIMPLEX_WS_URL`, `SIMPLEX_ALLOW_ALL_USERS`,
`SIMPLEX_HOME_CHANNEL`). Both containers must share the host network
namespace.

## Local Build

Build directly:

```bash
docker build -t simplex-bridge:local .
```

Or use Docker Compose with the build override:

```bash
docker compose -f docker-compose.yml -f docker-compose.build.yml up -d --build
```

## Tests

Run the regression tests:

```bash
bash tests/run-all.sh
```

The test suite checks:

- Shell syntax.
- Python compilation.
- Docker Compose and workflow YAML.
- XML templates.
- DNS preflight.
- Port readiness.
- Installer behavior.
- First-run setup.
- Documentation consistency.

The WebSocket contract itself is validated by the dedicated suite — see
[WebSocket Validation Suite](#websocket-validation-suite).

## Image Publishing

Images are published automatically to:

```text
ghcr.io/mx10-ac2n/simplex-bridge
```

## License

The project source is licensed under GPL-3.0.
See the LICENSE file.

Third-party components retain their respective licenses.
