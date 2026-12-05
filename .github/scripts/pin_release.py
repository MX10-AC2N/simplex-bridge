#!/usr/bin/env python3
"""Point the shipped install files at a freshly published release (F-14 upkeep).

  pin_release.py v1.6.0 sha256:<64 hex of the multi-arch index>

Rewrites, in docker-compose.yml, templates/simplex-bridge.xml, README.md and
README.fr.md, the release version and (compose only) the image digest. Every
edit must match exactly once and the CHANGELOG must already have a dated
section for the version; otherwise nothing is written. Both are deliberate:
a pin PR for a release nobody described is not something to open automatically.
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
VER = r'v\d+\.\d+\.\d+'

# (file, regex with the version in group 2 surrounded by groups 1 and 3)
VERSION_EDITS = (
    ('docker-compose.yml', rf'(Pinned by digest to the )({VER})( release)'),
    ('templates/simplex-bridge.xml', rf'(Pinned to the )({VER})( release)'),
    ('templates/simplex-bridge.xml', rf'(simplex-bridge:)({VER})(</Repository>)'),
    ('templates/simplex-bridge.xml', rf'(imagetools inspect ghcr\.io/mx10-ac2n/simplex-bridge:)({VER})( -->)'),
    ('README.md', rf'(\()({VER})(\), so no build)'),
    ('README.fr.md', rf'(\()({VER})(\), sans build)'),
)
DIGEST_EDIT = ('docker-compose.yml',
               r'(image: ghcr\.io/mx10-ac2n/simplex-bridge@)(sha256:[0-9a-f]{64})()')


def apply(text, pattern, value, where):
    out, n = re.subn(pattern, lambda m: m.group(1) + value + m.group(3), text)
    if n != 1:
        raise ValueError(f'{where}: expected exactly one match for {pattern!r}, found {n}')
    return out


def main(argv, root=ROOT):
    if len(argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    version, digest = argv
    if not re.fullmatch(VER, version):
        print(f'not a release tag: {version!r}', file=sys.stderr)
        return 2
    if not re.fullmatch(r'sha256:[0-9a-f]{64}', digest):
        print(f'not a sha256 digest: {digest!r}', file=sys.stderr)
        return 2
    root = Path(root)
    changelog = (root / 'CHANGELOG.md').read_text()
    if not re.search(rf'^## \[{re.escape(version)}\] - \d{{4}}-\d{{2}}-\d{{2}}\s*$', changelog, re.M):
        print(f'CHANGELOG.md has no dated "## [{version}] - YYYY-MM-DD" section', file=sys.stderr)
        return 1

    texts = {}
    try:
        for rel, pat in VERSION_EDITS:
            texts[rel] = apply(texts.get(rel) or (root / rel).read_text(), pat, version, rel)
        rel, pat = DIGEST_EDIT
        texts[rel] = apply(texts[rel], pat, digest, rel)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 1
    for rel, text in texts.items():  # write only after every edit succeeded
        (root / rel).write_text(text)
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
