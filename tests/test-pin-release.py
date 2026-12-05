#!/usr/bin/env python3
"""Regression for .github/scripts/pin_release.py, run on copies of the real files.

Proves the post-release pin PR rewrites exactly the version and digest, refuses
a release the CHANGELOG does not describe, and never leaves a half edit.
"""
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / '.github' / 'scripts' / 'pin_release.py'
FILES = ('docker-compose.yml', 'templates/simplex-bridge.xml', 'README.md',
         'README.fr.md', 'CHANGELOG.md')
NEW = 'v9.8.7'
DIGEST = 'sha256:' + 'cd' * 32
FAILS = []


def ck(desc, cond, detail=''):
    print(('  ✓ ' if cond else '  ✗ ') + desc + ('' if cond else f'  [{detail}]'))
    if not cond:
        FAILS.append(desc)


def sandbox(changelog_entry=True):
    d = Path(tempfile.mkdtemp())
    for rel in FILES:
        (d / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / rel, d / rel)
    if changelog_entry:
        c = d / 'CHANGELOG.md'
        c.write_text(c.read_text().replace('## [Unreleased]', f'## [Unreleased]\n\n## [{NEW}] - 2026-12-05', 1))
    return d


def run(d, *args):
    code = ('import sys,pathlib;sys.path.insert(0,%r);import pin_release as p;'
            'sys.exit(p.main(sys.argv[1:], root=pathlib.Path(%r)))') % (str(SCRIPT.parent), str(d))
    return subprocess.run([sys.executable, '-I', '-c', code, *args], capture_output=True, text=True)


def changed(d, rel):
    a = (ROOT / rel).read_text().splitlines()
    b = (d / rel).read_text().splitlines()
    return [(x, y) for x, y in zip(a, b) if x != y], len(a) == len(b)


print('--- happy path ---')
d = sandbox()
r = run(d, NEW, DIGEST)
ck('exits 0', r.returncode == 0, r.stderr)
ch, same = changed(d, 'docker-compose.yml')
ck('compose: comment + digest lines changed, nothing else', len(ch) == 2 and same, ch)
ck('compose: new digest present', DIGEST in (d / 'docker-compose.yml').read_text())
ch, same = changed(d, 'templates/simplex-bridge.xml')
ck('template: three version lines changed', len(ch) == 3 and same, ch)
for rel in ('README.md', 'README.fr.md'):
    ch, same = changed(d, rel)
    ck(f'{rel}: one line changed to {NEW}', len(ch) == 1 and same and NEW in ch[0][1], ch)
ck('no old version left in the pinned spots',
   not re.search(r'v1\.5\.1', (d / 'docker-compose.yml').read_text()))

print('--- refusals ---')
d = sandbox(changelog_entry=False)
r = run(d, NEW, DIGEST)
ck('refuses a release the CHANGELOG does not describe', r.returncode == 1, r.stderr)
ck('  and writes nothing', all((d / f).read_text() == (ROOT / f).read_text() for f in FILES[:-1]))
for args in (('1.6.0', DIGEST), (NEW, 'sha256:abc'), (NEW + '; id', DIGEST)):
    d = sandbox()
    r = run(d, *args)
    ck(f'rejects {args!r}', r.returncode == 2, r.returncode)

print('--- half edit protection ---')
d = sandbox()
(d / 'README.fr.md').write_text('rien\n')
r = run(d, NEW, DIGEST)
ck('a file with no matching spot aborts', r.returncode == 1, r.stderr)
ck('  and compose is left untouched',
   (d / 'docker-compose.yml').read_text() == (ROOT / 'docker-compose.yml').read_text())

print(f'\n=== RESULT: {len(FAILS)} failed ===')
sys.exit(1 if FAILS else 0)
