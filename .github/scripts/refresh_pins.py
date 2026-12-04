#!/usr/bin/env python3
"""Rewrite the pins that base-refresh.yml keeps current (F-23).

Kept as a script, not inline YAML, so tests/test-refresh-pins.py can run the
exact edits against copies of the real files.

  refresh_pins.py base-digest sha256:<64 hex>
  refresh_pins.py websockets 17.5

Only these two pins are ever rewritten. The simplex-chat version is NOT: its
two SHA256 values must come from the official release notes (invariant 3), so
the workflow only reports a newer release and leaves the bump to a person.
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DIGEST_RE = re.compile(r'^sha256:[0-9a-f]{64}$')
VERSION_RE = re.compile(r'^\d+(?:\.\d+)*$')


def replace_base_digest(dockerfile, new):
    if not DIGEST_RE.match(new):
        raise ValueError(f'not a sha256 digest: {new!r}')
    pat = re.compile(r'^(ARG UBUNTU_IMAGE=ubuntu:24\.04@)sha256:[0-9a-f]{64}$', re.M)
    out, n = pat.subn(r'\g<1>' + new, dockerfile)
    if n != 1:
        raise ValueError(f'expected exactly one UBUNTU_IMAGE pin, found {n}')
    return out


def replace_websockets(text, new, pattern):
    if not VERSION_RE.match(new):
        raise ValueError(f'not a plain version: {new!r}')
    out, n = re.subn(pattern, lambda m: m.group(1) + new, text)
    if n != 1:
        raise ValueError(f'expected exactly one websockets pin for {pattern!r}, found {n}')
    return out


# (file, regex whose group 1 is everything before the version)
WEBSOCKETS_PINS = (
    ('Dockerfile', r'(websockets==)\d+(?:\.\d+)*'),
    ('install-websockets.sh', r'(WEBSOCKETS_VERSION:-)\d+(?:\.\d+)*'),
    ('.github/workflows/ws-validation.yml', r'(websockets==)\d+(?:\.\d+)*'),
)


def main(argv, root=ROOT):
    if len(argv) != 2 or argv[0] not in ('base-digest', 'websockets'):
        print(__doc__, file=sys.stderr)
        return 2
    kind, value = argv
    if kind == 'base-digest':
        p = Path(root) / 'Dockerfile'
        p.write_text(replace_base_digest(p.read_text(), value))
    else:
        # Validate every target before writing any, so a miss leaves no half edit.
        edits = []
        for rel, pat in WEBSOCKETS_PINS:
            p = Path(root) / rel
            edits.append((p, replace_websockets(p.read_text(), value, pat)))
        for p, text in edits:
            p.write_text(text)
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
