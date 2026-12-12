
# Changelog

All notable changes to MX10-AC2N SimpleX Bridge are documented here.

## [Unreleased]

### Added
- `ws-validate.py` T19 : mentions de membres dans un groupe, dans les deux sens (bot→pair : `mentions` + `@nom`, refus `invalidMention` d'un membre inconnu ; pair→bot : `meta.userMention`, nom du bot avec espace écrit `@'nom'`). Syntaxe vérifiée hors-ligne sur le binaire 7.1.5 ; premier run réel à venir. Pair autonome requis (sinon WARN).
- `ws-validate.py` T18 : le BOT crée un groupe (`/group`), invite le pair autonome (`/_add`), liste les membres (`/_members`), change son rôle (observer, moderator, admin, owner via `/_member role`, vu côté pair en `memberRoleUser`), renomme (`/gp`), retire (`/_remove`) puis quitte (`/_leave`) — les commandes des services HA de gestion de groupe. Pair autonome requis (sinon WARN). Non vérifié en réel tant qu'un run n'a pas tourné ; le test avec démon simulé le couvre.
- `docs/validation-baseline-7.1.5.md` : baseline CLI 7.1.5 (T01–T17, 17 PASS / 0 WARN / 0 FAIL, 3 runs verts, référence actions/runs/48508188135, pairs autonomes).
- `ws-validate.py` T17 : la boucle d'attente vide aussi les connexions de commande (run du 2026-12-10 : T12 passe grâce à ce vidage, mais T17 ne l'appliquait pas ; `memberRole` et `deletedMember` étaient pourtant reçus, en retard).
- `ws-validate.py` : les trames d'événements arrivées sur les connexions de commande (jusque-là jetées par `recv_matching` ou laissées en attente) sont désormais recueillies sans doublon (`add_event`, `drain_ws`) — hypothèse du run du 2026-12-10 : le CLI ne diffuse un événement qu'à une seule connexion, d'où les textes du pair « perdus ». Les compteurs `by_source` du diagnostic le confirmeront.
- `ws-validate.py` : l'écoute d'événements se reconnecte désormais (sans keepalive) et expose ses compteurs (`LISTENER_STATS`) — le run du 2026-12-10 montre que le démon reçoit les textes du pair (`rcvNew` dans sa base) alors que le test ne les voit pas en événement.
- `ws-validate.py` T12 : diagnostic `(diag)` — contenu réel (direction, type, statut, texte) des fils du bot et du pair après la fenêtre, pour distinguer « texte du pair jamais livré » de « livré mais événement non vu » (run du 2026-12-09 : pong/messages de groupe/rôle du pair absents côté bot).

- Validation: T15 (reactions), T16 (voice messages) and T17 (groups) in
  `tests/ws-validate.py`, per `docs/T15-T17-validation-spec.md`. They observe
  what the real CLI emits and only assert fields documented by SimpleX
  (`bots/api/EVENTS.md`); human steps (react, send a voice, invite to a group)
  run only with `--extra-wait N` (workflow input `extra_wait`), otherwise they
  are reported as WARN. New options: `--extra-wait`, `--frames-out`,
  `--voice-dir`, `--voice-dir-daemon`, `--daemon-container`, `--group-steps`.
  `tests/test-ws-validate-t15-t17.py` checks the test logic against a mock
  daemon (it does not prove the real CLI accepts the commands).
- No certified baseline exists yet for CLI v7.1.5 nor for T15-T17.

### Fixed
- T19 validé en réel : 19 PASS / 0 WARN / 0 FAIL (run 48961880857) ; baseline 7.1.5 complétée (T18, T19).
- `ws-validate.py` T19 (correction du 2026-12-12) : constats réels — id inexistant = `groupMemberNotFound` ; clé de `mentions` absente d'un texte contenant des `@mots` = `invalidMention` ; texte sans `@` : accepté, mention ignorée.
- `ws-validate.py` T19 : `invalidMention` désigne une clé de `mentions` absente du texte, et non un membre inconnu (run du 2026-12-12) ; le test vérifie maintenant le bon cas et consigne le comportement d'un id inexistant. T19 réel : mentions bot→pair et pair→bot confirmées.
- `ws-validation.yml` : `actions/checkout` aligné sur le pin des autres workflows (v7.0.1) et `python-version: "3.x"` renseigné (annotations GitHub du run 48730973166). `setup-python` et `upload-artifact` restent en v5.6.0 / v4 : aucun SHA plus récent n'a pu être vérifié depuis la session.
- T18 validé en réel : 18 PASS / 0 WARN / 0 FAIL (run 48730973166).
- `ws-validate.py` T18 : le membre promu reçoit `memberRole` (constat réel, run du 2026-12-10) et la réponse du bot est `membersRoleUser` ; le test attendait `memberRoleUser` à tort (WARN).

- **Received files (voice, images, files) never completed**: the CLI decrypts a
  download in `/tmp` and renames it into the files folder, which is the separate
  `simplex-inbox` volume, so `rename(2)` failed with "Invalid cross-device link"
  (found by T16 on a real CLI 7.1.5 run). The entrypoint now passes
  `--temp-folder $SIMPLEX_FILES_DIR/.tmp` so both are on the same filesystem.

- Validation (T12): the ping was sent as soon as the contact appeared, while its
  connection was still `accepted`, and the CLI rejected it (`contactNotReady`);
  the error check also read the wrong variable, so the rejection went unnoticed.
  The ping is now retried for up to 60 s and its error is reported.
- Validation (T17): a system item (`rcvGroupE2EEInfo`) was taken for a group
  message; a positive list of user content types is used. A refusal with
  `groupUserRole` (bot invited as observer) is a WARN, not a FAIL.
- Validation (T17): the test WebSocket no longer dies on a client keepalive
  timeout during the long wait (`ping_interval=None`).
- Validation (T17): the human steps share one window and may be done in any
  order (sequential windows missed events); the bot joins the group as soon as
  the invitation arrives.
- Validation (T16): when a received voice does not complete, the CLI errors
  (`chatError`) seen meanwhile are reported; `chatError` and file progress
  events are kept in `--frames-out`.
- Validation (T15): reaction removal is only observed, never a WARN (the apps
  limit reactions to 3 per message from a fixed emoji set).

### Changed

- Validation (T17), from the first fully autonomous run: the bot never sees
  `joinedGroupMember` for another member's arrival (that is the owner's event); it sees
  `joinedGroupMemberConnecting` then `connectedToGroupMember`, now accepted for the
  `join` step. The peer waits 20 s after the bot joins before writing, changing the role
  and removing members (a message sent 3 s after the join and a role change 5 s after
  never reached the bot, a rename 7 s after did). The T12 "pong" is sent three times
  (the first one, sent right after the ping arrived, was lost) and its CLI status logged.
  The `chatError` event seen at the end of runs is the benign `connectionNotFound`
  emitted when a member's connection is deleted.

- Validation (T17, third and fourth participants): two more simplex-chat clients
  (`--extra-peer-url`, ports 5227/5228) let the autonomous run also produce
  `joinedGroupMember` (arrival), `leftMember` (one leaves) and `deletedMember` (the
  owner removes the other), which a single peer cannot. The bot's own promotion
  arrives as `memberRoleUser`, now accepted for the role step (a real run saw no
  `memberRole`). The group text is sent with `/_send #gid json`.

- Validation (autonomous peer): the peer's group commands use ids (`/_add #gid cid`,
  `/_member role #gid memberId`) instead of a contact name read from the CLI (a real
  run produced an empty name: "Failed reading: empty"); the T12 auto-reply task is
  now kept referenced (an unreferenced asyncio task can be garbage-collected and
  silently stop) and reports any exception; T16 resolves the relative `filePath` of
  `rcvFileComplete` against `--inbox-dir` to check permissions; the peer's events are
  written to `--frames-out` (`peer_*`).
- `ws-validation.yml` runs **without any human**: a second simplex-chat (same binary,
  extracted from the tested image) plays the phone — it opens the invitation link,
  answers the ping, reacts, sends a voice message and drives a group (create, add
  the bot, write, change its role, rename). `ws-validate.py --peer-url`. Manual mode
  stays available with the `peer: false` input.

- AGENTS.md brought in line with the code (baseline v1.6.1 / CLI 7.1.5,
  T01-T17, roadmap without multi-profile).

## [v1.6.1] - 2026-12-05

### Changed

- `simplex-chat` bumped from v7.1.4 to **v7.1.5**. Both SHA256 values (amd64 and
  arm64) were taken from the official v7.1.5 release notes and match an
  independent download of each binary. No file the bridge depends on changed
  upstream between the two tags (`bots/`, `Options.hs`, `Bot.hs`,
  `Library/Commands.hs`, `apps/simplex-chat/Server.hs`).

## [v1.6.0] - 2026-12-05

This release closes the 25 findings of the security and compliance audit
(F-01 to F-25). The details are in the entries below.

### Upgrade notes

- **`SIMPLEX_AUTO_ACCEPT` is now applied on every start.** Before, it was only
  read on the first start, so `false` had no effect on an existing install. If
  you had set it to `false` and relied on the old behaviour, check your
  contacts: auto-accept is now really switched off.
- **`SIMPLEX_BOT_COMMANDS` is validated before it is sent.** A malformed value
  now stops the first-run setup with an `ERROR` instead of being passed to the
  daemon unchecked.
- **New optional variable `SIMPLEX_SOCAT_BIND`** (default `0.0.0.0`, so nothing
  changes unless you set it).
- **The image is now built in two stages** and no longer contains `curl` or
  `pip`. The Dockerfile no longer has an `EXPOSE` line.
- `docker-compose.yml` pins the published image by digest. To build locally, use
  `docker compose -f docker-compose.yml -f docker-compose.build.yml up -d --build`.

### Added

- CI: a `hadolint` job gates the build (it caught two real findings, fixed
  below), `actionlint` runs inside `run-all.sh`, and `check-docs.py` now fails
  on any action not pinned by commit SHA.
- CI: `pin-release.yml` opens a PR after a release tag is published, pointing
  the compose digest, Unraid template and READMEs at it
  (`.github/scripts/pin_release.py`, `tests/test-pin-release.py`). It refuses a
  tag with no dated CHANGELOG section.
- Validation: T14 in `tests/ws-validate.py` checks, against the real daemon,
  that both `/_address_settings` payloads used by the entrypoint (auto-accept
  on and off) are accepted, and restores the original state.

### Fixed

- Dockerfile (hadolint DL4006, DL3025): the `simplex-chat` checksum no longer
  goes through a pipe (same `sha256sum -c`, same hash, written to a file as
  for `gosu`), and `HEALTHCHECK` uses the JSON form.
- **F-06**: `SECURITY.md` linked to `README.md#securing-the-socat-port`, a
  section that no longer existed, and told readers to run
  `docker buildx imagetools inspect` against the upstream image
  (`ghcr.io/libre-7/...`). The README now has a "Securing the socat port"
  section (EN and FR) written for how this fork actually runs: under
  `network_mode: host` socat listens on every host interface and `-p
  127.0.0.1:...` is ignored, so the recipes are a host `INPUT` firewall
  allowlist, a loopback-only publish for bridge networking, and an nginx
  basic-auth proxy in front. They are adapted from upstream and have not been
  re-run against this image. `SECURITY.md` now points to that section and to
  this fork's image.
- **F-22**: restored the upstream explanations of non-obvious traps in
  `entrypoint.sh`, next to the code they protect: `-d` is a file prefix,
  `ss` must be matched on the exact port (never `grep -q .`), why the
  `chown -R` is skipped when ownership already matches, why the daemon's
  stdout is redirected inside the `gosu` shell, why startup must not test
  `kill -0` on the gosu PID, why the log is truncated in place rather than
  moved, and why the socat bridge refuses port 5225. Comments only: the
  non-comment lines of the file are byte-identical to before. (Measured
  against `libre-7/simplex-bridge`: about 95 comment lines were missing, not
  ~200.)
- **F-16**: `curl`, `pip3` and `python3-pip` stayed in the runtime image
  although they only serve the build. The Dockerfile is now two stages: a
  `fetch` stage downloads and verifies `gosu` and `simplex-chat` (the `test -s`
  guard and both SHA256 checks are unchanged) and installs `websockets`; the
  runtime stage installs only `ca-certificates`, `iproute2`, `python3`,
  `socat`, `tzdata` and copies the verified artifacts, then fails the build if
  `websockets`, `gosu` or `simplex-chat` do not run. The base digest is now an
  `ARG UBUNTU_IMAGE` on line 1 shared by both stages. Not built locally (no
  Docker daemon here): the smoke job on amd64 and arm64 is the first real build.
- **F-23**: `base-refresh.yml` only looked at the Ubuntu digest, and it never
  edited the Dockerfile, so its pull request had no change in it (it also
  compared a bare hash with a `sha256:`-prefixed one, so it always thought the
  digest had moved). It now opens one monthly PR that rewrites the base digest
  and the `websockets` pin (Dockerfile, installer, `ws-validation.yml`) through
  `.github/scripts/refresh_pins.py`, covered by `tests/test-refresh-pins.py`.
  `simplex-chat` is only reported in the workflow summary, never bumped, since
  its two SHA256 values must come from the release notes. A PR opened with
  `GITHUB_TOKEN` does not start CI by itself; close and reopen it.
- **F-15**: `install-websockets.sh` still defaulted to `websockets==17.0.1`
  while the image ships 17.4. The default now matches, and `check-docs.py`
  fails if the two pins diverge again.
- **F-18**: undocumented: the daemon logs every command it receives, so
  `/data/daemon.log` holds message text inside the backed-up volume. Now
  documented in the README (EN/FR) and `SECURITY.md`; verified against
  upstream `Server.hs`.
- **F-19**: removed `EXPOSE 5225` from the Dockerfile: the daemon binds
  loopback only, so the line wrongly suggested a reachable port. A comment
  records why.
- **F-20**: `SIMPLEX_TOR=true` (`-x`) sends all traffic through a SOCKS5 proxy
  at `127.0.0.1:9050` and the image ships no Tor client. The README (EN/FR)
  now says so and the entrypoint logs it at startup.
- **F-21**: the Dockerfile called the `simplex-chat` binary "static". It is
  dynamically linked (checked on the v7.1.4 amd64 asset: ELF interpreter
  `/lib64/ld-linux-x86-64.so.2`); the comment is corrected.
- **F-25**: `tests/test-dns-preflight.sh` only `grep`s `entrypoint.sh` for
  strings, so it passed with the preflight inverted. The new
  `tests/test-dns-preflight-behavior.sh` runs the real block with shimmed
  `gosu`/`getent` and checks what it does: continue on success, retry three
  times, refuse to start the daemon on failure, always look up as
  `PUID:PGID`, and refuse when the resolver files are unreadable. The textual
  test is kept.
- **F-17**: `healthcheck.py` opened the WebSocket with websockets 17.x's
  default 1 MiB frame limit, so a large `/_contacts` answer raised
  `PayloadTooBig` and a healthy daemon was reported dead; failures printed
  nothing, and the TCP-only fallback (used when `websockets` cannot be
  imported) hid a broken client install. The limit is now 16 MiB, failures name
  their cause on stderr (visible in the Docker health log), and the fallback
  still passes but warns. Covered by `tests/test-healthcheck.py`.
- **F-24**: the socat bridge ran `socat TCP-LISTEN:<port>` with no bind
  address, so under `network_mode: host` it listened on every interface of the
  host and nothing in the image could narrow it. New optional
  `SIMPLEX_SOCAT_BIND` (IPv4 literal, validated; default `0.0.0.0`, so existing
  setups are unchanged) is passed as `bind=`. The startup warning now names the
  real address and says "ALL interfaces" when it is the default. Covered by
  `tests/test-socat-bind.sh`, which runs the real block against a socat shim.
- **F-08**: `SIMPLEX_AUTO_ACCEPT` was only honoured while `.setup-complete`
  was absent, and `false` meant "send nothing", so changing it on an existing
  install had no effect and an address that auto-accepted kept doing so. The
  address-settings step now runs on every start (the marker still gates the
  one-time bot-command menu): `true` sends the usual payload, `false` sends
  `{"businessAddress": false}` (no `autoAccept`) and logs "Auto-accept
  disabled". `/_address_settings` is idempotent upstream, and upstream's bot
  init also reconciles on each start. A failed reconcile on a later start only
  warns; the container keeps its stored settings.
- **F-09**: `SIMPLEX_BOT_COMMANDS` was forwarded to `/set bot commands`
  unchecked, but the daemon parses it with `botCommandsP` followed by
  end-of-input and a malformed value is not reliably reported back. The setup
  now validates the value with the same grammar first (quoted or bare labels,
  `/keyword [params]`, `{...}` sub-menus, no trailing comma, no control
  characters). An invalid value is never sent: it logs `ERROR: invalid
  SIMPLEX_BOT_COMMANDS` with the reason and the expected format, and the run
  exits non-zero so it is retried once the value is fixed.
- **F-10**: the docs presented `cap_drop: ALL`, `no-new-privileges` and the
  non-root runtime as properties of the project, but the image declares no
  `USER` and PID 1 starts as root with Docker's default capabilities; only the
  Compose file (and the CI smoke job) apply the restrictions. The README (EN
  and FR) now says so and gives the equivalent `docker run`, and `SECURITY.md`
  no longer implies the image is hardened. `check-docs.py` keeps that
  `docker run` in sync with the capability set in `docker-compose.yml`. The
  Unraid template's `ExtraParams` is still empty; the docs say to add the flags
  there (not changed here: it would alter what Unraid users run).
- **F-12**: the regression suite ran twice per push/PR (`tests.yml` and the
  `tests` job of `docker-publish.yml`); `tests.yml` listed a `develop` branch
  that does not exist and was never YAML-validated by `run-all.sh`; and no
  publishing workflow cancelled superseded runs. `tests.yml` is now the single
  definition (`workflow_call` + manual dispatch) and `docker-publish.yml` calls
  it, so the image build is still gated on it. `run-all.sh` validates every
  `.github/workflows/*.yml`. `docker-publish.yml` and `ws-validation.yml` gain
  a `concurrency` group; the publish workflow only cancels superseded
  **pull-request** runs, never a push to `main` or a release tag. Checked with
  `actionlint`; the new CI wiring itself has not been run on GitHub yet.
- **F-13**: `tests/check-docs.py` only had ten assertions, which all passed
  with a README that was wrong. It now also checks: version agreement between
  the compose pin, Unraid template, README and a dated CHANGELOG entry; a single
  image digest across files; documented and compose-set variables matched as
  exact tokens (a substring test cannot tell `SIMPLEX_BOT_COMMAND` from
  `SIMPLEX_BOT_COMMANDS`); a private reporting path in `SECURITY.md`; no live
  link into the `libre-7` namespace; relative Markdown links and `#anchors`
  resolving; every workflow being valid YAML; and, when online, that the
  pinned digest is what GHCR resolves the pinned tag to.
- **F-14** (completed): `docker-compose.yml` now pins the published image by
  `@sha256:` digest (the v1.5.1 multi-arch index) instead of a floating tag.
  Because a digest cannot name a local build, `build:` moved to
  `docker-compose.build.yml`; build locally with
  `docker compose -f docker-compose.yml -f docker-compose.build.yml up -d --build`.
  `ws-validation.yml` sets `COMPOSE_FILE` to that pair so it keeps testing the
  code under review rather than the pinned release. The Unraid template pins
  the `v1.5.1` tag (its schema does not round-trip digests).

## [v1.5.1] - 2026-11-23

### Fixed

- `SIMPLEX_FILES_DIR` set outside `$DATA_DIR` is now chowned to
  `$PUID:$PGID` too: the recursive `chown` of `$DATA_DIR` does not reach it,
  so the daemon could not write received attachments there.

## [v1.5.0] - 2026-11-23

### Added

- WebSocket validation suite (`tests/ws-validate.py`, T01-T13), run by the
  `ws-validation.yml` workflow, with its certified baseline in
  `docs/validation-baseline.md`.
- French README (`README.fr.md`) and a reworked English README.

### Changed

- `websockets` bumped from 17.0.1 to 17.4 in the image.

### Fixed

- `SIMPLEX_DISPLAY_NAME` now has an explicit default; without it a container
  started without the variable created a bot profile with an empty name.
- The attachments directory is created **before** `/data` is chowned: with
  `cap_drop: ALL` root has no `CAP_DAC_OVERRIDE`, so it can no longer create a
  directory inside `/data` once it belongs to `$PUID:$PGID`.
- Received attachments are readable by the separate Home Assistant container
  (directory `0755`, `umask 0022` for the daemon, and a `chmod -R a+rX`
  catch-up run through `gosu` for files from earlier runs).

## [v1.4.0] - 2026-11-23

### Fixed

- **F-03**: the Unraid template (`templates/simplex-bridge.xml`), CA profile
  (`ca_profile.xml`) and Dockerfile OCI labels (`vendor`, `url`, `source`,
  `documentation`) all pointed at `libre-7/simplex-bridge` — the upstream
  this project forks from — rather than at this fork. In particular the
  template's `Repository` field named `ghcr.io/libre-7/simplex-bridge`, so
  installing this template on Unraid pulled the **upstream's own image**,
  not this fork's. All references now point at `MX10-AC2N/simplex-bridge`.
  `tests/check-docs.py` now asserts no live reference to `libre-7` remains
  in these three files (a `<Changes>` entry that names the old bug by way
  of explanation is exempted from that check).
- **F-14**: there was no git tag and no release in this fork; the Unraid
  template claimed to pin `v1.3.1`, a version that was never actually cut
  here (it was copied from upstream's own template unchanged), and
  `docker-compose.yml` floated on `:latest`. `v1.4.0` is this fork's first
  real tagged release. `docker-compose.yml` and the Unraid template now
  both pin `v1.4.0` instead of `:latest`/`v1.3.1`.
- **F-01**: `/ad` was called unconditionally on first-run setup, but it is
  not idempotent (it fails with `chatCmdError`/`duplicateContactLink` when
  an address already exists). Any crash between address creation and the
  `.setup-complete` marker being written left the container unable to ever
  start again. The setup block now queries `/show_address` first and only
  creates the address when none exists, matching upstream's own bot
  initialization pattern (`Bot.hs:55-63`).
- **F-07**: a bot-command menu rejected by the daemon
  (`/set bot commands` → `chatCmdError`) was logged as both a warning and
  "Bot commands configured" in the same run. A rejected menu is now
  reported as an explicit error, and the setup run exits non-zero so it is
  retried on the next restart instead of being silently accepted.
- **F-02**: the published GHCR image advertised
  `org.opencontainers.image.licenses = GPL-3.0` (this repo's own LICENSE),
  even though it redistributes AGPL-3.0 binaries (`simplex-chat`,
  `simplexmq`). `docker/metadata-action` overrides the Dockerfile's
  `LABEL` with the repo-inferred license; the workflow now forces
  `org.opencontainers.image.licenses=AGPL-3.0` explicitly.
- **F-05**: CI actions (`actions/checkout`, `actions/setup-python`,
  `actions/upload-artifact`, `docker/setup-qemu-action`,
  `docker/setup-buildx-action`, `docker/login-action`,
  `docker/metadata-action`, `docker/build-push-action`) were pinned to
  mutable `@vN` tags despite `SECURITY.md` claiming SHA pinning. All are
  now pinned by commit SHA, at current versions.
- **F-04**: restored a `smoke` CI job that actually builds and runs the
  image (with the same `cap_drop`/`cap_add`/`no-new-privileges` set as
  `docker-compose.yml`) on both `linux/amd64` and `linux/arm64`, waiting
  for a `healthy` Docker healthcheck status before the build/publish job
  runs. The publish job no longer skips entirely on pull requests — it now
  always builds (smoke-tested first); only the actual registry push is
  gated to non-PR events.
- Fixed Docker-generated DNS resolver file permissions.
- Ensured the unprivileged SimpleX daemon can read `/etc/resolv.conf`
  and `/etc/hosts`.
- Added DNS resolution verification using the daemon UID/GID.
- Added retry handling for DNS preflight failures.
- Added diagnostic output when DNS resolution fails.

### Added

- Added `SIMPLEX_FILES_DIR` (default `/data/received_files`) and passed it
  to the daemon via `--files-folder` (confirmed against upstream
  `Options.hs`), so received attachments live in their own volume instead
  of inside `/data`. This lets a separate Home Assistant Compose project
  mount that volume read-only without any access to the SimpleX database
  or identity keys in `simplex-data`. The value is validated at startup —
  rejected if relative, or if it is bare `/` (which would otherwise
  `chown -R` the whole filesystem) — and chowned to `$PUID:$PGID` only
  when not already owned, mirroring the existing `$DATA_DIR` pattern.
  Covered by `tests/test-files-dir.sh`, which exercises the real block
  extracted from `entrypoint.sh`.
- Added a fail-closed startup guard: with `network_mode: host` (required
  for the Home Assistant integration), an unrelated process can already own
  `127.0.0.1:5225` when the container starts. The entrypoint now refuses to
  start rather than risk later readiness checks mistaking that process for
  its own daemon. Covered by `tests/test-port-preflight.sh`.
- Added named Docker volumes `simplex-inbox` and `simplex-outbox` so a
  separate Home Assistant Compose project can reference them as
  `external: true`.
- Added `SIMPLEX_DNS_CHECK_HOST` environment variable.
- Added DNS preflight regression tests.
- Added documentation for DNS troubleshooting.
- Added fork-specific GHCR image publishing.
- Added multi-architecture image builds.
- Added documentation consistency tests.

### Changed

- Updated Docker Compose to build and deploy the MX10-AC2N fork.
- Updated README deployment instructions.
- Updated image registry references to GHCR.
- Preserved Docker capability restrictions and no-new-privileges.

## Upstream

This fork originates from:

https://github.com/libre-7/simplex-bridge

See the upstream changelog for historical changes.
