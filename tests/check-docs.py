
#!/usr/bin/env python3

import os
import re
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]

readme = (ROOT / "README.md").read_text()
compose = (ROOT / "docker-compose.yml").read_text()
workflow = (ROOT / ".github/workflows/docker-publish.yml").read_text()
entrypoint = (ROOT / "entrypoint.sh").read_text()
changelog = (ROOT / "CHANGELOG.md").read_text()
dockerfile = (ROOT / "Dockerfile").read_text()
ca_profile = (ROOT / "ca_profile.xml").read_text()
unraid_template = (ROOT / "templates" / "simplex-bridge.xml").read_text()
workflow_dir = ROOT / ".github" / "workflows"
all_workflows = {p: p.read_text() for p in sorted(workflow_dir.glob("*.yml"))}

errors = []

def check(condition, message):
    if condition:
        print(f"PASS: {message}")
    else:
        print(f"FAIL: {message}")
        errors.append(message)

image = "ghcr.io/mx10-ac2n/simplex-bridge"

check(image in compose, "Compose uses fork GHCR image")
check(image in workflow, "Workflow publishes fork GHCR image")
check(image in readme, "README documents fork GHCR image")

check(
    "ghcr.io/libre-7/simplex-bridge" not in compose,
    "Compose does not reference upstream image"
)

check(
    "SIMPLEX_DNS_CHECK_HOST" in entrypoint,
    "Entrypoint supports DNS hostname configuration"
)

check(
    "SIMPLEX_DNS_CHECK_HOST" in readme,
    "README documents DNS hostname configuration"
)

check(
    "SIMPLEX_FILES_DIR" in entrypoint and "--files-folder" in entrypoint,
    "Entrypoint supports SIMPLEX_FILES_DIR (--files-folder)"
)

check(
    "SIMPLEX_FILES_DIR" in readme,
    "README documents SIMPLEX_FILES_DIR"
)

check(
    "DNS" in changelog,
    "Changelog documents DNS changes"
)

check(
    "packages: write" in workflow,
    "Workflow has package publishing permissions"
)

check(
    "linux/amd64" in workflow and "linux/arm64" in workflow,
    "Workflow builds AMD64 and ARM64"
)

check(
    "pull_request" in workflow and "push:" in workflow,
    "Workflow validates pull requests and publishes pushes"
)

# ── F-02: the published image's OCI license label must be forced ──
# docker/metadata-action infers org.opencontainers.image.licenses from the
# repo's own LICENSE (GPL-3.0 here) and OVERRIDES any Dockerfile LABEL with
# it. The image redistributes AGPL-3.0 binaries (simplex-chat, simplexmq),
# so the override below is load-bearing, not cosmetic: remove it and the
# published manifest silently reverts to advertising the wrong license.
check(
    "org.opencontainers.image.licenses=AGPL-3.0" in workflow,
    "Workflow forces the AGPL-3.0 license label (F-02)"
)

# ── F-04: a job must actually BUILD AND RUN the image, waiting for a
# `healthy` Docker healthcheck status, on both published architectures ──
check(
    "linux/arm64" in workflow and re.search(r"State\.Health\.Status", workflow),
    "Workflow has a smoke-test job that waits for a healthy container (F-04)"
)
check(
    not re.search(r"^\s*if:\s*github\.event_name\s*==\s*'push'\s*$", workflow, re.M),
    "Build job is not entirely skipped on pull requests (F-04)"
)

# ── F-05: every third-party Action must be pinned by commit SHA, never a
# mutable tag (@v4, @v5, ...) — docker/login-action and
# docker/build-push-action hold secrets.GITHUB_TOKEN with packages:write ──
floating_action = re.compile(r"uses:\s*[\w.-]+/[\w.-]+@v[0-9][\w.-]*\s*$", re.M)
for path, text in all_workflows.items():
    check(
        not floating_action.search(text),
        f"{path.name}: no mutable @vN action references remain (F-05)"
    )

# ── F-03: the Unraid template, CA profile and OCI labels must point at the
# fork, not the upstream it was copied from. A blanket substring search would
# false-positive on the <Changes> entry that DESCRIBES this bug by name, so
# strip that block first and check only the live reference fields. ──
template_live = re.sub(r"<Changes>.*?</Changes>", "", unraid_template, flags=re.S)
check(
    "libre-7" not in template_live,
    "Unraid template no longer references libre-7 outside its changelog (F-03)"
)
check(
    "libre-7" not in ca_profile,
    "ca_profile.xml does not reference libre-7 (F-03)"
)
check(
    "libre-7" not in dockerfile,
    "Dockerfile OCI labels do not reference libre-7 (F-03)"
)
check(
    "ghcr.io/mx10-ac2n/simplex-bridge" in unraid_template,
    "Unraid template Repository points at the fork's own GHCR image (F-03)"
)

# ── F-14: the compose file must pin the published image by digest, and must
# not carry `build:` (a @sha256: reference cannot name a local build, so it
# lives in docker-compose.build.yml) ──
check(
    re.search(r"^\s*image:\s*ghcr\.io/mx10-ac2n/simplex-bridge@sha256:[0-9a-f]{64}\s*$", compose, re.M),
    "Compose pins the published image by sha256 digest (F-14)"
)
check(
    not re.search(r"^\s*build:", compose, re.M),
    "Compose has no build: (digest image cannot name a local build) (F-14)"
)
check(
    (ROOT / "docker-compose.build.yml").is_file(),
    "docker-compose.build.yml provides the local-build override (F-14)"
)

# ══ F-13: consistency checks between docs, compose, template and code ══
# These exist because the earlier, shorter version of this file kept passing
# while the README described a variable that does not exist (F-11) and
# SECURITY.md linked to a section that was gone (F-06). Each check below is
# keyed on what actually drifted, not on prose that merely looks right.

def _strip_comments(text):
    # `# SIMPLEX_FOO` in a YAML/shell comment is documentation, not use.
    return "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#"))

# ── Version pin: compose comment, Unraid tag, README and CHANGELOG agree ──
pinned = re.search(r"by digest to the (v\d+\.\d+\.\d+) release", compose)
check(pinned is not None, "Compose comment names the pinned release version (F-13)")
if pinned:
    ver = pinned.group(1)
    tmpl_repo = re.search(r"<Repository>([^<]+)</Repository>", unraid_template)
    check(
        tmpl_repo is not None and tmpl_repo.group(1).endswith(":" + ver),
        f"Unraid template Repository pins the same release as compose ({ver}) (F-13)"
    )
    check(ver in readme, f"README mentions the pinned release {ver} (F-13)")
    check(
        re.search(rf"^## \[{re.escape(ver)}\]\s*[-—–]\s*\d{{4}}-\d{{2}}-\d{{2}}", changelog, re.M),
        f"CHANGELOG has a dated entry for the pinned release {ver} (F-13)"
    )

# ── One digest, everywhere it appears ──
digest_re = re.compile(r"sha256:([0-9a-f]{64})")
digests = set(digest_re.findall(compose)) | set(digest_re.findall(readme)) \
    | set(digest_re.findall(unraid_template))
check(len(digests) == 1, f"Exactly one image digest across compose/README/template (found {len(digests)}) (F-13)")

tmpl_live_repo = re.search(r"<Repository>([^<]+)</Repository>", unraid_template)
check(
    tmpl_live_repo is not None and ":latest" not in tmpl_live_repo.group(1),
    "Unraid template Repository does not float on :latest (F-13)"
)

# ── Documented variables, matched as EXACT tokens ──
# A substring test says "SIMPLEX_BOT_COMMAND" is present because
# "SIMPLEX_BOT_COMMANDS" contains it, which is how F-11 went unnoticed.
code_tokens = set(re.findall(r"[A-Z_][A-Z0-9_]*", dockerfile + "\n" + entrypoint))
var_row = re.compile(r"^\|\s*`((?:SIMPLEX_[A-Z0-9_]+)|PUID|PGID|TZ)`\s*\|", re.M)
for name, text in (("README.md", readme), ("README.fr.md", (ROOT / "README.fr.md").read_text())):
    doc_vars = set(var_row.findall(text))
    missing = sorted(v for v in doc_vars if v not in code_tokens)
    check(not missing, f"{name}: every documented variable exists in the code (missing: {missing or 'none'}) (F-13)")
compose_vars = set(re.findall(r"^\s{6}([A-Z][A-Z0-9_]+):", _strip_comments(compose), re.M))
missing = sorted(v for v in compose_vars if v not in code_tokens)
check(not missing, f"every variable set in docker-compose.yml is read by the code (missing: {missing or 'none'}) (F-13)")

# ── SECURITY.md exists and documents a private reporting path ──
security_path = ROOT / "SECURITY.md"
check(security_path.is_file(), "SECURITY.md exists (F-13)")
if security_path.is_file():
    check("Report a vulnerability" in security_path.read_text(), "SECURITY.md documents a private reporting path (F-13)")

# ── No live pointer to the upstream namespace outside history files ──
# The README may say "fork of libre-7/simplex-bridge" (true lineage); what is
# wrong is a link into the upstream's registry, issues, raw files or docs.
upstream_ref = re.compile(r"ghcr\.io/libre-7|(?:raw\.githubusercontent\.com|github\.com)/libre-7/simplex-bridge[/#]")
for rel in ("README.md", "README.fr.md", "SECURITY.md", "Dockerfile", "ca_profile.xml",
            "docker-compose.yml", "docker-compose.build.yml", "install-websockets.sh", "entrypoint.sh"):
    f = ROOT / rel
    if f.is_file():
        check(not upstream_ref.search(f.read_text()), f"{rel}: no live link into the libre-7 namespace (F-13)")
check(not upstream_ref.search(template_live), "Unraid template: no live link into the libre-7 namespace (F-13)")
for path, text in all_workflows.items():
    check(not upstream_ref.search(text), f"{path.name}: no live link into the libre-7 namespace (F-13)")

# ── Markdown link integrity: relative targets and #anchors must resolve ──
def _slug(heading):
    h = re.sub(r"`", "", heading.strip().lower())
    h = re.sub(r"[^\w\s-]", "", h)
    return re.sub(r"\s", "-", h)

def _anchors(md_text):
    out, in_fence = set(), False
    for line in md_text.splitlines():
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
        elif not in_fence and re.match(r"#{1,6}\s", line):
            out.add(_slug(re.sub(r"^#{1,6}\s+", "", line)))
    return out

md_files = [ROOT / n for n in ("README.md", "README.fr.md", "SECURITY.md", "CHANGELOG.md", "AGENTS.md")]
md_files += sorted((ROOT / "docs").glob("*.md")) if (ROOT / "docs").is_dir() else []
for md in md_files:
    if not md.is_file():
        continue
    body = re.sub(r"```.*?```", "", md.read_text(), flags=re.S)
    bad = []
    for target in re.findall(r"\]\(([^)\s]+)\)", body):
        if re.match(r"[a-z][a-z0-9+.-]*:", target):
            continue                       # http(s):, mailto:, …
        path_part, _, frag = target.partition("#")
        dest = (md.parent / path_part) if path_part else md
        if not dest.exists():
            bad.append(target)
        elif frag and dest.suffix == ".md" and _slug(frag) not in _anchors(dest.read_text()):
            bad.append(target)
    check(not bad, f"{md.relative_to(ROOT)}: all relative links and anchors resolve (broken: {bad or 'none'}) (F-13)")

# ── Every workflow is valid YAML, not just the one that publishes ──
try:
    import yaml
except ImportError:
    yaml = None
    print("SKIP: PyYAML not installed, workflow YAML validity not checked")
if yaml:
    for path, text in all_workflows.items():
        try:
            doc = yaml.safe_load(text)
            ok = isinstance(doc, dict) and ("jobs" in doc)
        except yaml.YAMLError:
            ok = False
        check(ok, f"{path.name} parses as a workflow with jobs (F-13)")

# ── F-10: the image carries no hardening; Compose does. The README must give
# the equivalent `docker run`, and it must not drift from docker-compose.yml.
# The Dockerfile declares no USER (the entrypoint drops to PUID:PGID itself),
# so a plain `docker run` is root with default capabilities. ──
check(
    not re.search(r"^USER\s", dockerfile, re.M),
    "Dockerfile declares no USER (privilege drop is the entrypoint's gosu step) (F-10)"
)
compose_caps = re.findall(r"^\s+-\s+([A-Z_]+)\s*$",
                          re.search(r"cap_add:\n((?:\s+-\s+\w+\n)+)", compose).group(1), re.M)
for name, text in (("README.md", readme), ("README.fr.md", (ROOT / "README.fr.md").read_text())):
    run_blocks = re.findall(r"```bash\n(docker run[^`]*)```", text)
    run = next((b for b in run_blocks if "--cap-drop" in b), "")
    check(bool(run), f"{name}: documents a hardened `docker run` equivalent to the Compose file (F-10)")
    check(
        "--cap-drop ALL" in run
        and all(f"--cap-add {c}" in run for c in compose_caps)
        and len(re.findall(r"--cap-add", run)) == len(compose_caps)
        and "--security-opt no-new-privileges:true" in run
        and "--tmpfs /tmp" in run,
        f"{name}: its capability set matches docker-compose.yml ({', '.join(compose_caps)}) (F-10)"
    )
check(
    "image is not hardened" in (ROOT / "SECURITY.md").read_text(),
    "SECURITY.md states the hardening is not baked into the image (F-10)"
)

# ── F-12: one definition of the suite, no phantom branch, concurrency set ──
# The suite used to run twice per event (tests.yml and docker-publish.yml), the
# Tests workflow listed a `develop` branch the repo does not have, and no
# workflow cancelled superseded runs.
run_all_users = [p.name for p, t in all_workflows.items() if re.search(r"^\s*run:.*tests/run-all\.sh\s*$", t, re.M)
                 or re.search(r"^\s+bash tests/run-all\.sh\s*$", t, re.M)]
check(
    run_all_users == ["tests.yml"],
    f"tests/run-all.sh is executed by exactly one workflow, tests.yml (found {run_all_users}) (F-12)"
)
check(
    "uses: ./.github/workflows/tests.yml" in all_workflows[ROOT / ".github/workflows/docker-publish.yml"],
    "docker-publish.yml gets its test gate from the shared tests.yml (F-12)"
)
check(
    not any(re.search(r"^\s*-\s*develop\s*$", t, re.M) for t in all_workflows.values()),
    "No workflow triggers on a `develop` branch the repo does not have (F-12)"
)
for name in ("docker-publish.yml", "ws-validation.yml"):
    check(
        re.search(r"^concurrency:", all_workflows[ROOT / ".github/workflows" / name], re.M) is not None,
        f"{name} sets a concurrency group (F-12)"
    )
check(
    re.search(r"cancel-in-progress:\s*\$\{\{\s*github\.event_name\s*==\s*'pull_request'\s*\}\}",
              all_workflows[ROOT / ".github/workflows/docker-publish.yml"]) is not None,
    "docker-publish.yml only cancels superseded pull-request runs, never a publish (F-12)"
)

# ── The pinned digest must be what the pinned tag resolves to in GHCR ──
# Hand-copied digests drift: a rebuild changes the index digest. Skipped (not
# failed) when offline. CHECK_DOCS_REGISTRY_DIGEST is a test-only hook so the
# mismatch path can be exercised without network access.
if pinned and len(digests) == 1:
    want = "sha256:" + next(iter(digests))
    remote = os.environ.get("CHECK_DOCS_REGISTRY_DIGEST", "")
    if not remote and "--no-network" not in sys.argv:
        try:
            import json, urllib.request as ur
            tok = json.load(ur.urlopen(
                "https://ghcr.io/token?scope=repository:mx10-ac2n/simplex-bridge:pull&service=ghcr.io",
                timeout=15))["token"]
            req = ur.Request(
                f"https://ghcr.io/v2/mx10-ac2n/simplex-bridge/manifests/{pinned.group(1)}",
                method="HEAD",
                headers={"Authorization": "Bearer " + tok, "Accept": ",".join((
                    "application/vnd.oci.image.index.v1+json",
                    "application/vnd.docker.distribution.manifest.list.v2+json"))})
            remote = ur.urlopen(req, timeout=15).headers.get("Docker-Content-Digest", "")
        except Exception as exc:                      # offline, rate-limited, …
            print(f"SKIP: registry digest check ({type(exc).__name__})")
    if remote:
        check(remote == want, f"Pinned digest is what GHCR resolves {pinned.group(1)} to (F-13)")

# ══ Lot 3 documentation/pin checks ══
# F-15: the image and the standalone installer must pin the same websockets.
_img = re.search(r"websockets==(\d+(?:\.\d+)*)", dockerfile)
_inst = re.search(r'WEBSOCKETS_VERSION:-(\d+(?:\.\d+)*)',
                  (ROOT / "install-websockets.sh").read_text())
check(_img and _inst and _img.group(1) == _inst.group(1),
      f"websockets pin agrees: Dockerfile {_img and _img.group(1)} vs installer {_inst and _inst.group(1)} (F-15)")

# F-19: the loopback-only daemon must not be advertised with EXPOSE.
check(not re.search(r"^EXPOSE\b", dockerfile, re.M),
      "Dockerfile has no EXPOSE line (F-19)")

# F-21: the simplex-chat binary is dynamically linked.
check("static Haskell" not in dockerfile,
      "Dockerfile does not call simplex-chat a static binary (F-21)")

# F-18 / F-20: documented caveats (both languages).
for _name in ("README.md", "README.fr.md"):
    _t = (ROOT / _name).read_text()
    check("daemon.log" in _t and "received command" in _t,
          f"{_name} documents that daemon.log records commands (F-18)")
    check("127.0.0.1:9050" in _t, f"{_name} documents the SIMPLEX_TOR proxy (F-20)")
check("127.0.0.1:9050" in entrypoint, "Entrypoint announces the SOCKS5 proxy for SIMPLEX_TOR (F-20)")

# F-16: curl and pip are build-time only. Split the Dockerfile at its last FROM.
_runtime = dockerfile.rsplit("\nFROM ", 1)[-1]
_froms = re.findall(r"^FROM (\S+)", dockerfile, re.M)
check(len(_froms) == 2 and len(set(_froms)) == 1 and _froms[0] == "${UBUNTU_IMAGE}",
      f"Dockerfile has a fetch stage and a runtime stage on the same pinned base ({_froms}) (F-16)")
_runtime_apt = re.search(r"apt-get install -y --no-install-recommends\s*\\\n((?:\s+[^\n]*\\\n)*\s+[^\n]*)", _runtime)
check(_runtime_apt and not re.search(r"\b(curl|python3-pip|pip3?)\b", _runtime_apt.group(1)),
      "Runtime stage apt-get installs neither curl nor pip (F-16)")
check(re.search(r"^ARG UBUNTU_IMAGE=ubuntu:24\.04@sha256:[0-9a-f]{64}$", dockerfile.splitlines()[0]),
      "Dockerfile line 1 is the digest-pinned base (what base-refresh.yml rewrites) (F-16/F-23)")
_code = "\n".join(l for l in dockerfile.splitlines() if not l.lstrip().startswith("#"))
check(_code.count("test -s /tmp/gosu.line") == 1
      and len(re.findall(r"sha256sum -c", _code)) == 2,
      "gosu test -s guard and both sha256sum checks survive the multi-stage split (invariants 3-5)")

# F-23: the refresh workflow must edit files (the old one opened an empty PR)
# and every pin it rewrites must also be a pin the tests know about.
_refresh = all_workflows.get(workflow_dir / "base-refresh.yml", "")
check("refresh_pins.py base-digest" in _refresh and "refresh_pins.py websockets" in _refresh,
      "base-refresh.yml runs the pin-rewriting script (F-23)")
check("SIMPLEX_VERSION" in _refresh and "refresh_pins.py simplex" not in _refresh,
      "base-refresh.yml only reports simplex-chat, never rewrites its pin (F-23)")
_ws_pins = set(re.findall(r"websockets==(\d+(?:\.\d+)*)", dockerfile + (ROOT / ".github/workflows/ws-validation.yml").read_text()))
check(len(_ws_pins) == 1, f"Dockerfile and ws-validation.yml pin the same websockets ({sorted(_ws_pins)}) (F-15/F-23)")

# ══ CI automation checks ══
# Every third-party action must be pinned by commit SHA (SECURITY.md claims it).
_unpinned = []
for _p, _t in all_workflows.items():
    for _m in re.finditer(r"^\s*(?:-\s*)?uses:\s*(\S+)", _t, re.M):
        _ref = _m.group(1)
        if _ref.startswith("./"):
            continue
        if not re.search(r"@[0-9a-f]{40}$", _ref):
            _unpinned.append(f"{_p.name}: {_ref}")
check(not _unpinned, f"every workflow action is pinned by commit SHA (unpinned: {_unpinned or 'none'})")

_tests_wf = all_workflows.get(workflow_dir / "tests.yml", "")
check("hadolint/hadolint-action@" in _tests_wf, "tests.yml lints the Dockerfile with hadolint")
check("actionlint" in _tests_wf, "tests.yml installs actionlint so run-all.sh lints the workflows")
_pin = all_workflows.get(workflow_dir / "pin-release.yml", "")
check("pin_release.py" in _pin and "workflow_run" in _pin and "Docker Build and Publish" in _pin,
      "pin-release.yml runs pin_release.py after the publish workflow")
check("name: Docker Build and Publish" in workflow, "pin-release.yml's trigger names an existing workflow")
check('"t14": test_t14_address_settings' in (ROOT / "tests/ws-validate.py").read_text(),
      "ws-validate.py registers T14 (real-daemon address settings)")
_wsv = (ROOT / "tests/ws-validate.py").read_text()
check("--temp-folder" in (ROOT / "entrypoint.sh").read_text(),
      "entrypoint keeps the CLI temp folder on the files volume (--temp-folder)")
for _t, _fn in (("t15", "test_t15_reactions"), ("t16", "test_t16_voice"), ("t17", "test_t17_groups")):
    check(f'"{_t}": {_fn}' in _wsv, f"ws-validate.py registers {_t.upper()}")
check("--extra-wait" in all_workflows.get(workflow_dir / "ws-validation.yml", ""),
      "ws-validation.yml passes --extra-wait (human steps of T15-T17)")

if errors:
    print(f"\n{len(errors)} check(s) failed.")
    sys.exit(1)

print("\nAll documentation checks passed.")
