#!/usr/bin/env python3
"""F-23 regression — runs .github/scripts/refresh_pins.py against copies of the
real Dockerfile / installer / workflow and checks exactly what it rewrites.

The old base-refresh.yml opened a PR whose branch contained no change at all
(it never edited the Dockerfile); these tests pin down that the edits happen,
touch only the pin, and refuse malformed input.
"""
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / '.github' / 'scripts' / 'refresh_pins.py'
FILES = ('Dockerfile', 'install-websockets.sh', '.github/workflows/ws-validation.yml')
FAILS = []
NEW_DIGEST = 'sha256:' + 'ab' * 32


def ck(desc, cond, detail=''):
    print(('  ✓ ' if cond else '  ✗ ') + desc + ('' if cond else f'  [{detail}]'))
    if not cond:
        FAILS.append(desc)


def sandbox():
    d = Path(tempfile.mkdtemp())
    for rel in FILES:
        (d / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / rel, d / rel)
    return d


def run(d, *args):
    env = dict(os.environ)
    code = ('import sys,pathlib;sys.path.insert(0,%r);import refresh_pins as r;'
            'sys.exit(r.main(sys.argv[1:], root=pathlib.Path(%r)))') % (str(SCRIPT.parent), str(d))
    return subprocess.run([sys.executable, '-I', '-c', code, *args],
                          capture_output=True, text=True, env=env)


def diff_lines(d, rel):
    a = (ROOT / rel).read_text().splitlines()
    b = (d / rel).read_text().splitlines()
    return [(x, y) for x, y in zip(a, b) if x != y], len(a) == len(b)


print('--- base digest ---')
d = sandbox()
r = run(d, 'base-digest', NEW_DIGEST)
ck('exits 0', r.returncode == 0, r.stderr)
ch, same_len = diff_lines(d, 'Dockerfile')
ck('exactly one Dockerfile line changed', len(ch) == 1 and same_len, ch)
ck('it is the UBUNTU_IMAGE pin, tag kept',
   ch and ch[0][1] == f'ARG UBUNTU_IMAGE=ubuntu:24.04@{NEW_DIGEST}', ch)
ck('line 1 still carries the digest (what the workflow parses)',
   (d / 'Dockerfile').read_text().splitlines()[0].endswith(NEW_DIGEST))
for bad in ('sha256:short', 'ubuntu', NEW_DIGEST.upper()):
    d2 = sandbox()
    r = run(d2, 'base-digest', bad)
    ck(f'rejects {bad!r} and leaves the file alone',
       r.returncode != 0 and (d2 / 'Dockerfile').read_text() == (ROOT / 'Dockerfile').read_text())

print('--- websockets ---')
d = sandbox()
r = run(d, 'websockets', '99.1')
ck('exits 0', r.returncode == 0, r.stderr)
for rel in FILES:
    ch, same_len = diff_lines(d, rel)
    ck(f'{rel}: one line changed, to 99.1', len(ch) == 1 and same_len and '99.1' in ch[0][1], ch)
for bad in ('17.x', '17.5; rm -rf /', ''):
    d2 = sandbox()
    r = run(d2, 'websockets', bad)
    ck(f'rejects {bad!r}', r.returncode != 0)
    ck(f'  and writes nothing for {bad!r}',
       all((d2 / f).read_text() == (ROOT / f).read_text() for f in FILES))

print('--- half edit protection ---')
d = sandbox()
(d / 'install-websockets.sh').write_text('no pin here\n')
r = run(d, 'websockets', '99.1')
ck('a missing pin aborts', r.returncode != 0)
ck('and the other files stay untouched',
   (d / 'Dockerfile').read_text() == (ROOT / 'Dockerfile').read_text())

print(f'\n=== RESULT: {len(FAILS)} failed ===')
sys.exit(1 if FAILS else 0)
