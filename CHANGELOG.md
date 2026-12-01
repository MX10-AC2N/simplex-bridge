
# Changelog

All notable changes to MX10-AC2N SimpleX Bridge are documented here.

## [Unreleased]

### Fixed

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
