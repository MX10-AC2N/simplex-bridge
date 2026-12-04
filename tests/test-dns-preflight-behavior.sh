#!/usr/bin/env bash
# F-25 regression — tests/test-dns-preflight.sh only greps entrypoint.sh for
# strings, so it would still pass with the preflight inverted. This harness runs
# the REAL "Docker DNS permissions and preflight" block (extracted at runtime)
# with chmod/gosu/getent/sleep replaced by shims, and asserts what it DOES:
# continue on a good lookup, retry, then refuse to start the daemon, and always
# do the lookup as the daemon's PUID:PGID.
set -u

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENTRYPOINT="$HERE/../entrypoint.sh"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

awk '/^# ── Docker DNS permissions and preflight/{f=1} /^# ── Port-readiness helper/{f=0} f' \
    "$ENTRYPOINT" > "$WORK/block.sh"
if ! grep -q 'DNS RESOLUTION FAILED' "$WORK/block.sh"; then
    echo "FATAL: could not extract the DNS preflight block from $ENTRYPOINT" >&2
    exit 2
fi

mkdir "$WORK/bin"
for t in chmod sleep ls cat; do
    printf '#!/usr/bin/env bash\nexit 0\n' > "$WORK/bin/$t"
done
cat > "$WORK/bin/getent" <<SHIM
#!/usr/bin/env bash
# Only ever called through the gosu shim.
exit 0
SHIM
# gosu shim: records identity + command, then answers from the scenario.
cat > "$WORK/bin/gosu" <<SHIM
#!/usr/bin/env bash
ident="\$1"; shift
printf '%s %s\n' "\$ident" "\$*" >> "$WORK/gosu.log"
case "\$1" in
    test)
        [ "\${FAKE_UNREADABLE:-0}" = "1" ] && exit 1
        exit 0 ;;
    getent)
        n=\$(grep -c ' getent ' "$WORK/gosu.log")
        if [ "\$n" -le "\${FAKE_DNS_FAILS:-0}" ]; then
            echo "Name or service not known" >&2
            exit 2
        fi
        echo "203.0.113.7     STREAM smp5.simplex.im"
        exit 0 ;;
esac
exit 0
SHIM
chmod +x "$WORK/bin/"*

PASS=0; FAIL=0
ck() {
    if [ "$2" = "0" ]; then PASS=$((PASS + 1)); echo "  ✓ $1"
    else FAIL=$((FAIL + 1)); echo "  ✗ $1"; fi
}

# Subshell: the block calls `exit 1`. Prints REACHED_AFTER_BLOCK if it falls through.
run_block() {
    : > "$WORK/gosu.log"
    (
        PATH="$WORK/bin:$PATH"
        # shellcheck disable=SC2034  # read by the sourced block
        PUID=99
        # shellcheck disable=SC2034
        PGID=100
        # shellcheck disable=SC1091
        . "$WORK/block.sh"
        echo REACHED_AFTER_BLOCK
    ) > "$WORK/out" 2>&1
    echo $?
}
getent_calls() { grep -c ' getent ' "$WORK/gosu.log"; }

echo "--- lookup succeeds ---"
rc=$(FAKE_DNS_FAILS=0 run_block)
ck "continues to daemon startup" "$rc"
grep -q REACHED_AFTER_BLOCK "$WORK/out"; ck "falls through the block" $?
grep -q '^99:100 getent ahostsv4 smp5.simplex.im' "$WORK/gosu.log"; ck "lookup runs as PUID:PGID" $?

echo "--- lookup fails twice, third attempt works ---"
rc=$(FAKE_DNS_FAILS=2 run_block)
ck "recovers and continues" "$rc"
[ "$(getent_calls)" = "3" ]; ck "retried up to 3 times" $?

echo "--- lookup always fails ---"
rc=$(FAKE_DNS_FAILS=99 run_block)
[ "$rc" = "1" ]; ck "exits 1" $?
grep -q 'DNS RESOLUTION FAILED' "$WORK/out"; ck "fatal diagnostic printed" $?
if grep -q REACHED_AFTER_BLOCK "$WORK/out"; then rc=1; else rc=0; fi
ck "daemon startup is NOT reached" "$rc"
[ "$(getent_calls)" = "3" ]; ck "gave up after exactly 3 attempts" $?

echo "--- custom host honoured ---"
rc=$(SIMPLEX_DNS_CHECK_HOST=example.invalid run_block)
grep -q ' getent ahostsv4 example.invalid' "$WORK/gosu.log"; ck "SIMPLEX_DNS_CHECK_HOST is the host looked up" $?

echo "--- resolver file unreadable by the daemon user ---"
rc=$(FAKE_UNREADABLE=1 run_block)
[ "$rc" = "1" ]; ck "exits 1" $?
[ "$(getent_calls)" = "0" ]; ck "no lookup attempted" $?

echo
echo "=== RESULT: $PASS passed, $FAIL failed ==="
[ "$FAIL" -eq 0 ]
