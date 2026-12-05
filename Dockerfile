ARG UBUNTU_IMAGE=ubuntu:24.04@sha256:168a88cc61bdd95c8f871e3903d4e0a525e340c2b28a70dadd6d1503ecc7c391

# ── Stage 1: fetch and verify ─────────────────────────────────────────
# Everything that needs curl and pip happens here, so neither ends up in the
# runtime image. Each artifact is still SHA256-verified before it is copied
# out, and the verification guards below are unchanged.
FROM ${UBUNTU_IMAGE} AS fetch

RUN apt-get update && \
    apt-get install -y --no-install-recommends ca-certificates curl python3 python3-pip && \
    rm -rf /var/lib/apt/lists/*

# websockets is pure Python, so --target gives a directory that the runtime
# stage can copy as is. It goes to Ubuntu's /usr/local/lib/python3.12/dist-packages
# (on sys.path for the system python3) — tied to 24.04's Python 3.12, which the
# digest-pinned base fixes; the smoke job's healthcheck would fail loudly if not.
RUN pip3 install --no-cache-dir --break-system-packages \
        --target /opt/websockets websockets==17.4

# Install gosu — Ubuntu equivalent of Alpine's su-exec (static Go binary)
# 1.19 updates for Go vuln GO-2025-3956 (github.com/moby/sys/user).
# Multi-arch: gosu publishes one static binary per arch. TARGETARCH is set
# automatically by BuildKit; the local fallbacks keep plain `docker build`
# working on a native host (it leaves TARGETARCH empty).
# SHA256 verification: download the checksum file, filter for the arch we
# actually fetched, rewrite the path to the install location, then verify.
# The `test -s` guard is load-bearing — an empty grep result would make
# `sha256sum -c` succeed on zero entries, i.e. verify nothing.
ARG TARGETARCH
RUN set -eux; \
    arch="${TARGETARCH:-}"; \
    if [ -z "$arch" ]; then \
      case "$(uname -m)" in \
        x86_64)  arch=amd64 ;; \
        aarch64) arch=arm64 ;; \
        *) echo "unsupported architecture $(uname -m)" >&2; exit 1 ;; \
      esac; \
    fi; \
    gosu_bin="gosu-${arch}"; \
    curl -fsSLo /usr/local/bin/gosu \
      "https://github.com/tianon/gosu/releases/download/1.19/${gosu_bin}"; \
    curl -fsSLo /tmp/gosu.SHA256SUMS \
      "https://github.com/tianon/gosu/releases/download/1.19/SHA256SUMS"; \
    # `grep ... | sed ... > file` would exit 0 on an empty grep result under
    # dash, which has no `set -o pipefail` (Ubuntu's /bin/sh). Split it: grep
    # first so its failure is visible, and require a non-empty match before
    # rewriting. An empty checksum file would make `sha256sum -c` succeed on
    # zero entries — i.e. verify nothing.
    grep "  ${gosu_bin}\$" /tmp/gosu.SHA256SUMS > /tmp/gosu.line; \
    test -s /tmp/gosu.line; \
    sed "s|  ${gosu_bin}\$|  /usr/local/bin/gosu|" /tmp/gosu.line > /tmp/gosu-checksum.txt; \
    sha256sum -c /tmp/gosu-checksum.txt; \
    rm -f /tmp/gosu.SHA256SUMS /tmp/gosu-checksum.txt /tmp/gosu.line; \
    chmod +x /usr/local/bin/gosu

# Install simplex-chat CLI binary. NOT static: the upstream Ubuntu 24.04 build is
# dynamically linked (ELF interpreter /lib64/ld-linux-x86-64.so.2) and needs the
# glibc of its target distro, so the base image cannot be swapped for a musl or
# older-glibc one without re-checking that the binary still starts.
# Multi-arch: upstream publishes simplex-chat-ubuntu-24_04-{x86_64,aarch64}.
# Each arch has its own SHA256 in the v7.1.5 release notes.
ARG SIMPLEX_VERSION=v7.1.5
ARG TARGETARCH
RUN set -eux; \
    arch="${TARGETARCH:-}"; \
    if [ -z "$arch" ]; then \
      case "$(uname -m)" in \
        x86_64)  arch=amd64 ;; \
        aarch64) arch=arm64 ;; \
        *) echo "unsupported architecture $(uname -m)" >&2; exit 1 ;; \
      esac; \
    fi; \
    case "$arch" in \
      amd64) \
        asset="simplex-chat-ubuntu-24_04-x86_64"; \
        sha="c390d77490a8233ef7ddd83c755258df5b2f8b91e80da77847f70a74dc39e26d" ;; \
      arm64) \
        asset="simplex-chat-ubuntu-24_04-aarch64"; \
        sha="508ea0c8f98eaa3b44fcc3250e085909d4ba46655f040404cac637f29d238365" ;; \
      *) echo "no simplex-chat binary for arch '$arch'" >&2; exit 1 ;; \
    esac; \
    curl -fsSL -o /usr/local/bin/simplex-chat \
      "https://github.com/simplex-chat/simplex-chat/releases/download/${SIMPLEX_VERSION}/${asset}"; \
    printf '%s  %s\n' "${sha}" /usr/local/bin/simplex-chat > /tmp/simplex-chat.sha256; \
    sha256sum -c /tmp/simplex-chat.sha256; \
    rm -f /tmp/simplex-chat.sha256; \
    chmod +x /usr/local/bin/simplex-chat && \
    simplex-chat --version


# ── Stage 2: runtime ──────────────────────────────────────────────────
FROM ${UBUNTU_IMAGE}

# OCI labels — also set at build time via docker/metadata-action for versioned tags
LABEL org.opencontainers.image.title="simplex-bridge"
LABEL org.opencontainers.image.description="SimpleX Chat bot daemon — WebSocket API for Hermes Agent and messaging bots"
LABEL org.opencontainers.image.vendor="MX10-AC2N"
# This image REDISTRIBUTES the simplex-chat and simplexmq binaries, both of
# which are AGPL-3.0. The label must describe the terms the shipped artifact
# is actually under, not just this repo's own source license (GPL-3.0).
# See the "Bundled third-party components" section in README.md.
LABEL org.opencontainers.image.licenses="AGPL-3.0"
LABEL org.opencontainers.image.url="https://github.com/MX10-AC2N/simplex-bridge"
LABEL org.opencontainers.image.source="https://github.com/MX10-AC2N/simplex-bridge"
LABEL org.opencontainers.image.documentation="https://github.com/MX10-AC2N/simplex-bridge#readme"

# Runtime needs only: ca-certificates, iproute2 (ss, used by the entrypoint),
# python3 (healthcheck and first-run setup), socat (optional bridge), tzdata.
# No curl, no pip: they only download/verify in the fetch stage.
RUN apt-get update && \
    apt-get install -y --no-install-recommends \
        ca-certificates iproute2 python3 socat tzdata && \
    rm -rf /var/lib/apt/lists/*

COPY --from=fetch /opt/websockets /usr/local/lib/python3.12/dist-packages
COPY --from=fetch /usr/local/bin/gosu /usr/local/bin/gosu
COPY --from=fetch /usr/local/bin/simplex-chat /usr/local/bin/simplex-chat

# Fail the build, not the first start, if the copied websockets does not land on
# the interpreter's path (e.g. after a base-image move to another Python).
RUN python3 -c "import websockets, sys; print('websockets', websockets.__version__)" && \
    gosu --version && simplex-chat --version

# Create generic user — UID/GID are overridden at runtime via PUID/PGID
# Use GID 911 as the build-time default (GID 1000 is taken on Ubuntu 24.04)
RUN groupadd --system --gid 911 simplex && \
    useradd --system --no-log-init --gid simplex --uid 911 --create-home simplex

VOLUME ["/data"]

# No EXPOSE on purpose: the daemon binds 127.0.0.1:5225 only (hard-coded in
# upstream runLocalTCPServer), so the port is unreachable from outside the
# container and an EXPOSE line would suggest otherwise. Remote access is the
# optional socat bridge (SIMPLEX_SOCAT_PORT), which has its own port.

ENV SIMPLEX_DISPLAY_NAME="Simplex Bridge" \
    SIMPLEX_AUTO_ACCEPT=true \
    SIMPLEX_FILES_ENABLED=true \
    SIMPLEX_MARK_READ=true \
    SIMPLEX_TOR=false \
    SIMPLEX_SOCAT_PORT="" \
    SIMPLEX_STARTUP_TIMEOUT=15 \
    SIMPLEX_BOT_COMMANDS="" \
    PUID=99 \
    PGID=100 \
    TZ=UTC

COPY entrypoint.sh /entrypoint.sh
COPY healthcheck.py /healthcheck.py
RUN chmod +x /entrypoint.sh

ENTRYPOINT ["/entrypoint.sh"]

STOPSIGNAL SIGTERM

# Health check: verify WebSocket daemon is alive by connecting and
# sending a valid API command. Any response (including error) confirms
# the process is live and accepting connections.
# Falls back to TCP port check if Python websockets is unavailable.
HEALTHCHECK --start-period=10s --interval=30s --timeout=10s --retries=3 \
  CMD ["python3", "/healthcheck.py"]
