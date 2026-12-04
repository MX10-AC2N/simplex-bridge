#!/usr/bin/env bash
# F-24 regression — drives the REAL "Optional SOCAT bridge" block extracted from
# entrypoint.sh with socat replaced by a recording shim. Proves that the listen
# address is explicit (bind=) and validated, so the bridge can no longer only
# listen on every interface of a host-network container.
set -u

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENTRYPOINT="$HERE/../entrypoint.sh"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

awk '/^# ── Optional SOCAT bridge/,/^fi$/' "$ENTRYPOINT" > "$WORK/block.sh"
if ! grep -q 'TCP-LISTEN' "$WORK/block.sh"; then
    echo "FATAL: could not extract the socat block from $ENTRYPOINT" >&2
    exit 2
fi

mkdir "$WORK/bin"
cat > "$WORK/bin/socat" <<SHIM
#!/usr/bin/env bash
printf '%s\n' "\$*" > "$WORK/socat.args"
exec sleep 30
SHIM
chmod +x "$WORK/bin/socat"

PASS=0; FAIL=0
ck() {
    if [ "$2" = "0" ]; then PASS=$((PASS + 1)); echo "  ✓ $1"
    else FAIL=$((FAIL + 1)); echo "  ✗ $1"; fi
}

# Run a command and record pass/fail. Taking the command as arguments (instead of
# `cmd; ck ... $?`) keeps the status inside one `if`, which newer ShellChecks
# (SC2319) insist on.
t() {
    local desc="$1"
    shift
    if "$@"; then ck "$desc" 0; else ck "$desc" 1; fi
}

# Runs the block in a subshell (it calls `exit 1` on bad input).
run_block() {
    rm -f "$WORK/socat.args"
    (
        PATH="$WORK/bin:$PATH"
        # shellcheck disable=SC2317,SC2329  # called by the sourced block
        port_listening() { return 0; }
        # shellcheck disable=SC1091
        . "$WORK/block.sh"
        # The shim runs in the background: wait until it has recorded its args.
        if [ -n "${SOCAT_PID:-}" ]; then
            for _ in $(seq 1 50); do [ -s "$WORK/socat.args" ] && break; sleep 0.1; done
            kill "$SOCAT_PID" 2>/dev/null
        fi
        exit 0
    ) > "$WORK/out" 2>&1
    echo $?
}

echo "--- default: explicit 0.0.0.0, warned as all-interfaces ---"
rc=$(SIMPLEX_SOCAT_PORT=5226 run_block)
ck "default starts" "$rc"
t "default passes bind=0.0.0.0" grep -q 'bind=0.0.0.0' "$WORK/socat.args" 2>/dev/null
t "default warns it is every interface" grep -q 'ALL interfaces' "$WORK/out"

echo "--- SIMPLEX_SOCAT_BIND pins the listen address ---"
rc=$(SIMPLEX_SOCAT_PORT=5226 SIMPLEX_SOCAT_BIND=192.168.1.10 run_block)
ck "pinned address starts" "$rc"
t "pinned address reaches socat" grep -q 'TCP-LISTEN:5226,bind=192.168.1.10,' "$WORK/socat.args" 2>/dev/null
if grep -q 'ALL interfaces' "$WORK/out"; then rc=1; else rc=0; fi
ck "no all-interfaces warning when pinned" "$rc"
t "warning names the real address" grep -q '192.168.1.10:5226' "$WORK/out"

echo "--- invalid bind refused, socat never started ---"
for bad in 'localhost' '0.0.0.0;id' '::' '1.2.3' ''; do
    [ -z "$bad" ] && continue
    rc=$(SIMPLEX_SOCAT_PORT=5226 SIMPLEX_SOCAT_BIND="$bad" run_block)
    if [ "$rc" != "0" ] && [ ! -f "$WORK/socat.args" ]; then ok=0; else ok=1; fi
    ck "rejects '$bad'" "$ok"
done

echo
echo "=== RESULT: $PASS passed, $FAIL failed ==="
[ "$FAIL" -eq 0 ]
