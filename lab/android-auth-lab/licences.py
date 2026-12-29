#!/usr/bin/env python3
"""Licence notices for everything the two input locks bundle (release plan item 6; docs/TOOL_TESTS.md section 4).

  python3 lab/android-auth-lab/licences.py                    rebuild lab/android-auth-lab/assets/licences/ (packaged into the host APK)
  python3 lab/android-auth-lab/licences.py --check            the same checks, nothing written
  python3 lab/android-auth-lab/licences.py --fetch-recipes    refresh licences/recipes.json from termux-packages at the pinned commit (network)

Inputs, read-only: the two inputs.lock.json files; the staged cache (~/.phone-agent-harness-cache), for the metadata of the
files the locks name, for the Python and npm packages of their trees, and for the notices inside their .deb packages and wheels;
licences/recipes.json (the Termux build recipe of each package at RECIPE_COMMIT; a value built with shell is recorded as null);
licences/overrides.json (decisions, each with its evidence); licences/bundled.json (what the app bundles that no lock lists: the file-type icons, with the pinned address and sha256 of every file); licences/texts/ (the licence texts shipped, SOURCES.json).

Output, assets/licences/ only: index.json (one record per component, plus `trees`: every lock tree -> the components it holds),
coverage.json (each locked code file -> its component), notices/ (copyright and licence files from the packages), texts/, and
packages.txt (name, version and licence of every npm and Python package of the trees, one per line, tab-separated).

Fields: `source.url` is the place the source code is; `source.binary_url` is where the shipped binary was downloaded from. The
screen labels them differently and never calls a download address a source address. `evidence`, `notes` and `offer` are for review.

A build fails when a locked code file has no component, a component has no licence, a lock tree holds no component, a copyleft
component has no offer, a copyleft licence has no shipped text that is not on the known-gaps list, or a notice is an HTTP error
page (a failed fetch packed as a notice).
"""

import argparse
import hashlib
import io
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tarfile
import urllib.request
import zipfile

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from stage_harnesses import PAUSED_HARNESSES  # noqa: E402  (owner decision D65: a paused harness is not locked, so it has no record)

SOURCE = HERE / "licences"
OUT = HERE / "assets" / "licences"
TOOLS_LOCK = HERE.parent / "android-tools-lab" / "inputs.lock.json"
AUTH_LOCK = HERE / "inputs.lock.json"
CACHE = pathlib.Path(os.path.expanduser("~/.phone-agent-harness-cache"))
RECIPE_COMMIT = "9caba6fcac08cbad4eed0d3a66902632a66fb37a"  # termux-packages commit read for the 28 December 2026 re-stage (parent of fontconfig 2.19.0 bump, so fontconfig matches shipped 2.18.4; local debs stay pinned at e71e4cd4 in lab/android-tools-lab/recipes/build.sh)
RECIPE_RAW = "https://raw.githubusercontent.com/termux/termux-packages/" + RECIPE_COMMIT + "/packages/{name}/build.sh"
RECIPE_TREE = "https://github.com/termux/termux-packages/tree/" + RECIPE_COMMIT + "/packages/{name}"
COPYLEFT = re.compile(r"GPL|LGPL|AGPL|MPL|EPL|CDDL")
NOTICE_FILE = re.compile(r"(copyright|COPYING|COPYRIGHT|LICEN[CS]E|LICENCE|NOTICE)", re.I)
# The manifests and lists the locks name. They are not bundled code, so they have no record. An explicit list: a new file
# with a manifest's suffix is a binary until someone adds it here.
MANIFEST_KEYS = {
    "harnesses/harnesses.json",
    "harnesses/vibe.json",
    "harnesses/vibe-3.2.9/uv.lock",
    "harnesses/pi-1.12.0/package-lock.json",
    "harnesses/acp-runtime-652c1f1111b6/package-lock.json",
    "termux-aarch64-toolslab/inputs.json",
}
NOTICE_LIMIT = 300_000
ERROR_PAGE = re.compile(r"^\s*(\d{3}:? ?)?(Not Found|Forbidden|Bad Request|Internal Server Error|Service Unavailable|Access Denied)\s*$", re.I)
# Licence token -> shipped text (texts/SOURCES.json). "GPL-2.0" also covers "GPL-2.0-or-later" and so on.
TEXT_FOR_TOKEN = {"GPL-2.0": "GPL-2.0", "GPL-3.0": "GPL-3.0", "LGPL-2.0": "LGPL-2.0", "LGPL-2.1": "LGPL-2.1", "LGPL-3.0": "LGPL-3.0",
                  "AGPL-3.0": "AGPL-3.0", "MPL-2.0": "MPL-2.0", "CDDL-1.0": "CDDL-1.0", "EPL-2.0": "EPL-2.0",
                  "Apache-2.0": "Apache-2.0", "PSF-2.0": "PSF-2.0",
                  "AdditionRef-Play-library-exception": "Play-library-exception"}  # the app's own section 7 permission (D98)
# Components linked with the GCC runtime: their binaries carry the GCC Runtime Library Exception, which ships as its own text.
GCC_EXCEPTION_COMPONENTS = {"alpine:libgcc", "alpine:libstdc++", "vibe:gcc-libs"}
SITE_PACKAGES = "termux-aarch64-toolslab/wheels/site-packages"
NPM_NOTE = "per package, listed in the app"


class NoticeError(Exception):
    pass


def is_error_payload(body):
    """True when a notice is an HTTP error page: every non-empty line is an error line (a failed fetch saved as a file)."""
    lines = [line for line in body.decode("utf8", "replace").splitlines() if line.strip()]
    return bool(lines) and all(ERROR_PAGE.match(line) for line in lines)


def deb_name(base):
    """'libc++_30_aarch64' -> ('libc++', '30')."""
    name, rest = base.split("_", 1)
    return name, rest.rsplit("_", 1)[0]


def recipe_value(value):
    """A recipe value built with shell (an array, a $(...) or a parenthesis) cannot be read without running it: null."""
    if value is None or value.startswith("(") or "$(" in value:
        return None
    return value


def expand(template, version):
    if not template or not version:
        return None
    url = template.replace("${TERMUX_PKG_VERSION}", version).replace("$TERMUX_PKG_VERSION", version)
    return None if "$" in url or "(" in url else url


def deb_members(deb):
    """(name, bytes) of every file in a .deb's data archive. Read-only: the package is only read."""
    members = subprocess.run(["ar", "t", str(deb)], capture_output=True, text=True, check=True).stdout.split()
    member = next(m for m in members if m.startswith("data.tar"))
    data = subprocess.run(["ar", "p", str(deb), member], capture_output=True, check=True).stdout
    decompress = {"data.tar.xz": ["xz", "-dc"], "data.tar.gz": ["gzip", "-dc"], "data.tar.zst": ["zstd", "-dc"], "data.tar": ["cat"]}[member]
    tar = subprocess.run(decompress, input=data, capture_output=True, check=True).stdout
    with tarfile.open(fileobj=io.BytesIO(tar)) as archive:
        for info in archive.getmembers():
            if info.isfile():
                name = info.name[2:] if info.name.startswith("./") else info.name
                yield name, archive.extractfile(info).read()


def read_json(path):
    return json.loads(path.read_text(encoding="utf8"))


def lock_data():
    """Both locks merged: ({key: key} of the files, sorted tree keys)."""
    files, trees = {}, []
    for lock in (TOOLS_LOCK, AUTH_LOCK):
        data = read_json(lock)
        files.update({key: key for key in data["files"]})
        trees += list(data.get("trees", {}))
    return files, sorted(set(trees))


def metadata_licence(text):
    m = re.search(r"^License(?:-Expression)?: (.+)$", text, re.M)
    if m and m.group(1).strip() not in ("", "UNKNOWN"):
        return m.group(1).strip()
    classes = re.findall(r"^Classifier: License :: (.+)$", text, re.M)
    return "; ".join(c.strip() for c in classes) if classes else None


def header(text, name):
    m = re.search(r"^%s: (.+)$" % name, text, re.M)
    return m.group(1).strip() if m else "?"


class Build:
    def __init__(self):
        self.recipes = read_json(SOURCE / "recipes.json")["packages"]
        self.overrides = read_json(SOURCE / "overrides.json")
        self.vibe = read_json(CACHE / "harnesses" / "vibe.json")
        self.components = {}
        self.coverage = {}
        self.owners = {}          # package-relative path -> set of component ids
        self.notices = {}         # file name -> bytes
        self.trees = {}           # lock tree key -> set of component ids
        self.unmapped = []
        self.packages = []        # packages.txt rows
        self.errors = []
        self.text_table = {}

    def add(self, cid, **fields):
        if cid not in self.components:
            self.components[cid] = {"id": cid, "texts": [], "notice": None, "offer": None, "notes": [], **fields}
        return self.components[cid]

    # --- what the app bundles outside the locks ----------------------------------------------------------------------
    def bundled(self):
        """The components of licences/bundled.json: what the app bundles that no input lock lists (the file-type icons, the Play
        library of the Play build) and the app itself (D98). Each names its notice file. `commit` and `files` pin vendored files;
        `source.binary_url` is a download address for a library without published source; a notice with a .source file beside it
        is the upstream project's, one without is ours (the app's own, or a pointer to terms we may not copy)."""
        for spec in read_json(SOURCE / "bundled.json")["components"]:
            notice = SOURCE / "extra_notices" / spec["notice_file"]
            comp = self.add(spec["id"], name=spec["name"], version=spec["version"], kind=spec["kind"], licence=spec["licence"], licence_evidence=spec["licence_evidence"],
                            source={"url": spec["source"].get("url"), "binary_url": spec["source"].get("binary_url"), "template": None,
                                    "sha256": spec["source"].get("sha256"), "recipe": None, "homepage": spec["source"].get("homepage")})
            self.notices[spec["notice_file"]] = notice.read_bytes()
            comp["notice"] = "notices/" + spec["notice_file"]
            comp["notes"] += spec.get("notes", [])
            if "commit" in spec:
                comp["notes"].append("pinned at " + spec["commit"] + "; " + "; ".join(f["name"] + " " + f["sha256"] for f in spec["files"]))
            if notice.with_suffix(".source").exists():
                comp["notes"].append("the notice is the upstream project's (" + notice.with_suffix(".source").read_text().strip() + ")")

    # --- Termux packages ---------------------------------------------------------------------------------------------
    def termux_packages(self, keys):
        for key in sorted(k for k in keys if k.endswith(".deb")):
            base = pathlib.Path(key).name[:-4]
            pkg, version = deb_name(base)
            cid = "deb:" + pkg
            notices, metadata = [], None
            for rel, body in deb_members(CACHE / key):
                if rel.endswith(".dist-info/METADATA") and metadata is None:
                    metadata = body.decode("utf8", "replace")
                self.owners.setdefault(rel, set()).add(cid)
                wanted = ("/share/doc/" in rel or "dist-info/licenses/" in rel or rel.endswith(".dist-info/LICENSE")
                          or re.search(r"/share/icu/[^/]+/LICENSE$", rel))
                if NOTICE_FILE.search(os.path.basename(rel)) and wanted:
                    if is_error_payload(body):
                        continue  # a failed fetch packed by the package: the file says so, it is not a notice
                    notices.append((rel, body))
            recipe = self.recipes.get(pkg, {})
            declared = recipe_value(recipe.get("license"))
            if declared:
                licence, evidence = declared, f"Termux recipe packages/{pkg}/build.sh at {RECIPE_COMMIT[:7]}: TERMUX_PKG_LICENSE"
            elif metadata and metadata_licence(metadata):
                licence, evidence = metadata_licence(metadata), f"METADATA of the package's own dist-info ({pkg} {version})"
            else:
                licence, evidence = "UNVERIFIED", "no Termux recipe at the pinned commit, no licence metadata in the package"
            template = recipe.get("srcurl")
            comp = self.add(cid, name=pkg, version=version, kind="termux-package")
            comp.update(licence=licence, licence_evidence=evidence, source={
                "url": expand(template, recipe_value(recipe.get("version")) or ""), "binary_url": None, "template": template,
                "sha256": recipe_value(recipe.get("sha256")), "recipe_version": recipe_value(recipe.get("version")),
                "recipe": RECIPE_TREE.format(name=pkg), "homepage": recipe.get("homepage")})
            name = re.sub(r"[^A-Za-z0-9._+-]", "_", f"{pkg}_{version}") + ".txt"
            extra = SOURCE / "extra_notices" / name
            if extra.exists():
                # The package's own notice is missing or an error page: the notice is the upstream project's, with its address.
                self.notices[name] = extra.read_bytes()
                comp["notice"] = "notices/" + name
                comp["notes"].append("the notice is the upstream project's (" + extra.with_suffix(".source").read_text().strip() + ")")
            elif notices:
                self.notices[name] = b"".join(("=== " + rel + " ===\n").encode() + body[:NOTICE_LIMIT] + b"\n" for rel, body in notices)[: NOTICE_LIMIT * 2]
                comp["notice"] = "notices/" + name
            if metadata:
                self.packages.append("\t".join(["deb:" + pkg, pkg, version, metadata_licence(metadata) or "UNVERIFIED"]))
            self.coverage[key] = cid

    # --- files of the locks that are not packages themselves ---------------------------------------------------------
    def map_file(self, key):
        if key.startswith("alpine-aarch64/"):
            names = {"x-musl": "musl", "x-libgcc": "libgcc", "x-libstdc++": "libstdc++"}
            part = key.split("/")[1]
            return self.alpine(names[part]) if part in names else None
        if key.startswith("termux-aarch64-toolslab/"):
            owners = self.owners.get("data/data/com.termux/files/" + key.split("/", 1)[1])
        elif key.startswith("node-aarch64-extract/data/data/com.termux/files/"):
            owners = self.owners.get(key.split("/", 1)[1])
        else:
            owners = None
            m = re.match(r"^harnesses/([a-z]+)-[^/]+/(.+)$", key)
            if m:
                family, name = m.groups()
                if family == "claude" and name == "claude":
                    return self.harness("claude")
                if family == "codex" and name in ("codex", "codex-code-mode-host"):
                    return self.harness("codex")
                if family == "antigravity" and name == "agy":
                    return self.harness("agy")
                if family == "omp" and name in ("omp-linux-musl-arm64", "pi_natives.linux-arm64.node"):
                    return self.harness("omp")
                if family == "vibe" and name.startswith("wheels/"):
                    return self.wheel(name.split("/", 1)[1])
                if family == "vibe" and name.startswith("cpython-"):
                    return self.cpython()
                if family == "vibe" and name.startswith("gcc-libs-glibc-"):
                    return self.vibe_part("gcc-libs", "gcc-libs-glibc-*.pkg.tar.xz")
                if family == "vibe" and name.startswith("glibc-"):
                    return self.vibe_part("glibc", "glibc-*.pkg.tar.xz")
            m = re.match(r"^zxing-core-(.+)\.jar$", key)
            if m:
                return self.jar(m.group(1))
            return None
        if owners:
            return sorted(owners)[0]
        return None

    def alpine(self, name):
        cid = "alpine:" + name
        index = (CACHE / "alpine-aarch64" / "APKINDEX").read_text(encoding="utf8", errors="replace")
        m = re.search(r"^P:" + re.escape(name) + r"\nV:([^\n]+)\n(?:[^\n]+\n)*?L:([^\n]+)", index, re.M)
        version, licence = (m.group(1), m.group(2)) if m else (None, "UNVERIFIED")
        self.add(cid, name=name, version=version, kind="alpine-package", licence=licence,
                 licence_evidence="L: field of alpine-aarch64/APKINDEX" if m else "not in APKINDEX",
                 source={"url": None, "binary_url": None, "template": None, "sha256": None, "recipe": None, "homepage": None})
        return cid

    def harness(self, name):
        cid = "harness:" + name
        self.add(cid, name=name, version=None, kind="vendor-binary", licence="UNVERIFIED", licence_evidence="none in the cache",
                 source={"url": None, "binary_url": None, "template": None, "sha256": None, "recipe": None, "homepage": None})
        return cid

    def wheel(self, filename):
        base = filename[:-4]
        name, version = base.split("-")[0], base.split("-")[1]
        cid = "pypi:" + name.lower().replace("_", "-") + "-" + version
        vibe_dir = f"vibe-{self.vibe['version']}"
        path = CACHE / "harnesses" / vibe_dir / "wheels" / filename
        with zipfile.ZipFile(path) as archive:
            meta = next((n for n in archive.namelist() if n.endswith(".dist-info/METADATA")), None)
            metadata = archive.read(meta).decode("utf8", "replace") if meta else None
        licence = (metadata and metadata_licence(metadata)) or "UNVERIFIED"
        self.add(cid, name=name, version=version, kind="python-wheel", licence=licence,
                 licence_evidence=f"METADATA of the wheel (harnesses/{vibe_dir}/wheels)",
                 source={"url": "https://pypi.org/project/" + name + "/" + version + "/", "binary_url": None, "template": None,
                         "sha256": None, "recipe": None, "homepage": None})
        self.packages.append("\t".join(["vibe-wheel", name, version, licence]))
        return cid

    def cpython(self):
        """The CPython of the Vibe runtime: its version and its download come from harnesses/vibe.json (the manifest the lock pins).
        The download is a prebuilt binary; the source of CPython is the python deb's own record (PSF-2.0), not this URL."""
        cid = "vibe:cpython"
        python = self.vibe["python"]
        self.add(cid, name="CPython (standalone build)", version=python["version"], kind="vibe-runtime", licence="PSF-2.0",
                 licence_evidence="the CPython licence (python deb LICENSE.txt, tools lock); the standalone build is that CPython",
                 source={"url": None, "binary_url": python["source"], "template": None, "sha256": python["sha256"], "recipe": None,
                         "homepage": "https://www.python.org/"})
        return cid

    def vibe_part(self, name, pattern):
        cid = "vibe:" + name
        vibe_dir = f"vibe-{self.vibe['version']}"
        path = sorted((CACHE / "harnesses" / vibe_dir).glob(pattern))[0]
        info = subprocess.run(["tar", "-xJOf", str(path), ".PKGINFO"], capture_output=True, text=True, check=True).stdout
        version = re.search(r"^pkgver = (.+)$", info, re.M).group(1)
        lics = [x.strip() for x in re.findall(r"^license = (.+)$", info, re.M)]
        self.add(cid, name=name, version=version, kind="vibe-runtime", licence="; ".join(lics) or "UNVERIFIED",
                 licence_evidence=f"license lines of the Arch package .PKGINFO ({path.name})",
                 source={"url": None, "binary_url": None, "template": None, "sha256": None, "recipe": None, "homepage": None})
        return cid

    def jar(self, version):
        cid = "jar:zxing-core"
        self.add(cid, name="zxing-core", version=version, kind="java-library", licence="UNVERIFIED", licence_evidence="no licence file in the jar",
                 source={"url": "https://github.com/zxing/zxing", "binary_url": None, "template": None, "sha256": None, "recipe": None,
                         "homepage": None})
        return cid

    def lock_trees(self, trees):
        """Every lock tree gets its components: npm packages (one component per node_modules tree), and the Python distributions
        of the toolset's site-packages (one component per dist-info, its own METADATA). The other trees are files, covered above."""
        for key in trees:
            if key.endswith("/node_modules") and key.startswith("harnesses/"):
                self.npm_tree(key)
            elif key == SITE_PACKAGES:
                self.site_packages(key)

    def npm_tree(self, key):
        tree_dir = key.split("/")[1]
        cid = "npm:" + tree_dir
        rows = []
        for pkg_json in sorted((CACHE / key).glob("**/package.json")):
            try:
                data = json.loads(pkg_json.read_text(encoding="utf8"))
            except (OSError, ValueError):
                continue
            lic = data.get("license")
            lic = lic.get("type") if isinstance(lic, dict) else lic
            rows.append("\t".join([tree_dir, str(data.get("name", "?")), str(data.get("version", "?")), str(lic or "UNVERIFIED")]))
        self.packages += rows
        self.add(cid, name=tree_dir, version=None, kind="npm-tree", licence=NPM_NOTE,
                 licence_evidence=f"license field of each of the {len(rows)} package.json files under the lock's tree {key}",
                 source={"url": None, "binary_url": None, "template": None, "sha256": None, "recipe": None, "homepage": None})
        self.trees.setdefault(key, set()).add(cid)

    def site_packages(self, key):
        for meta_path in sorted((CACHE / key).glob("*.dist-info/METADATA")):
            text = meta_path.read_text(encoding="utf8", errors="replace")
            name, version = header(text, "Name"), header(text, "Version")
            licence = metadata_licence(text) or "UNVERIFIED"
            cid = "pypi:" + name.lower().replace("_", "-") + "-" + version
            self.add(cid, name=name, version=version, kind="python-dist", licence=licence,
                     licence_evidence=f"METADATA of {meta_path.parent.name} in the lock's tree {key}",
                     source={"url": "https://pypi.org/project/" + name + "/" + version + "/", "binary_url": None, "template": None,
                             "sha256": None, "recipe": None, "homepage": None})
            self.packages.append("\t".join([key.split("/")[0] if False else "toolset", name, version, licence]))
            self.trees.setdefault(key, set()).add(cid)

    # --- decisions ---------------------------------------------------------------------------------------------------
    def apply_overrides(self):
        for cid, values in self.overrides.items():
            if cid.startswith("_"):
                continue
            if cid not in self.components and cid.removeprefix("harness:") in PAUSED_HARNESSES:
                continue  # paused: the lock holds none of its files, so the decision waits in overrides.json for the re-enable
            if cid not in self.components:
                self.errors.append(f"override for {cid}, which has no component")
                continue
            comp = self.components[cid]
            for field in ("licence", "licence_evidence", "version", "name"):
                if field in values:
                    comp[field] = values[field]
            if values.get("inferred"):
                comp["inferred"] = True  # the licence is an inference, not read from a licence file: the screen says so
            # A harness's address is where its binary was downloaded from, not a source code location. Other overrides with a
            # source_url (the ZXing project) are source locations.
            if "source_url" in values:
                field = "binary_url" if cid.startswith("harness:") else "url"
                comp["source"] = {**(comp.get("source") or {}), field: values["source_url"]}
            for field, key in (("sha256", "source_sha256"), ("recipe", "source_recipe")):
                if key in values:
                    comp["source"] = {**(comp.get("source") or {}), field: values[key]}
            comp["notes"] = comp["notes"] + values.get("notes", [])
            if "notice_file" in values:
                # A notice taken from the vendor's repository or source tarball (its provenance in the .source file beside it).
                notice = SOURCE / "extra_notices" / values["notice_file"]
                self.notices[values["notice_file"]] = notice.read_bytes()
                comp["notice"] = "notices/" + values["notice_file"]
                comp["notes"].append("the notice is the upstream project's (" + notice.with_suffix(".source").read_text().strip() + ")")
            if "patches" in values:
                comp["patches"] = values["patches"]

    def finish(self):
        known_gaps = set(self.overrides.get("_known_text_gaps", []))
        self.text_table = read_json(SOURCE / "texts" / "SOURCES.json")
        for cid, comp in self.components.items():
            if not comp.get("licence"):
                self.errors.append(f"{cid}: no licence")
                continue
            tokens = re.findall(r"[A-Za-z0-9.+-]+", comp["licence"])
            needed = {text for token in tokens for key, text in TEXT_FOR_TOKEN.items() if token == key or token.startswith(key + "-")}
            if re.search(r"Apache[ -]?(?:License,? )?(?:v|Version )?2", comp["licence"]):
                needed.add("Apache-2.0")
            if cid in GCC_EXCEPTION_COMPONENTS:
                needed.add("GCC-RUNTIME-EXCEPTION-3.1")
            missing = sorted(text for text in needed if text not in self.text_table)
            if missing and cid not in known_gaps:
                self.errors.append(f"{cid}: licence {comp['licence']} needs the text of {', '.join(missing)}, not shipped")
            if missing:
                comp["notes"].append("the text of " + ", ".join(missing) + " is not shipped yet (release plan item 6)")
            comp["texts"] = sorted(text for text in needed if text in self.text_table)
            if COPYLEFT.search(comp["licence"]):
                source = comp.get("source") or {}
                comp["offer"] = {"url": source.get("url"), "sha256": source.get("sha256"), "recipe": source.get("recipe"),
                                 "template": source.get("template")}
                patches = comp.pop("patches", None)
                if patches:
                    comp["offer"]["patches"] = patches
                if not source.get("url") and comp.get("kind") != "app":  # the app's own page is planned, not a recipe gap
                    comp["notes"].append("no source address could be expanded from the recipe (see the gap list in TOOL_TESTS section 4)")
        for name, body in self.notices.items():
            if is_error_payload(body):
                self.errors.append(f"notices/{name} is an HTTP error page, not a notice")

    def index_document(self):
        used = sorted({t for c in self.components.values() for t in c["texts"]})
        return {"schema": 3, "recipe_commit": RECIPE_COMMIT,
                "texts": {lid: {"file": self.text_table[lid]["file"], "sha256": self.text_table[lid]["sha256"],
                                "source": self.text_table[lid]["source"]} for lid in used},
                "components": [self.components[c] for c in sorted(self.components)],
                "trees": {key: sorted(ids) for key, ids in sorted(self.trees.items())}}

    def write(self):
        if OUT.exists():
            shutil.rmtree(OUT)
        (OUT / "notices").mkdir(parents=True)
        (OUT / "texts").mkdir(parents=True)
        for name, body in self.notices.items():
            (OUT / "notices" / name).write_bytes(body)
        document = self.index_document()
        for lid in document["texts"]:
            shutil.copyfile(SOURCE / "texts" / self.text_table[lid]["file"], OUT / "texts" / self.text_table[lid]["file"])
        (OUT / "index.json").write_text(json.dumps(document, indent=1, ensure_ascii=False) + "\n", encoding="utf8")
        (OUT / "coverage.json").write_text(json.dumps(dict(sorted(self.coverage.items())), indent=1) + "\n", encoding="utf8")
        (OUT / "packages.txt").write_text("\n".join(sorted(set(self.packages))) + "\n", encoding="utf8")


def collect():
    """The records of both locks, decided and checked, nothing written. Returns the Build (.unmapped and .errors must be empty)."""
    builder = Build()
    files, trees = lock_data()
    builder.termux_packages(files)
    for key in sorted(files):
        if key.endswith(".deb") or key in MANIFEST_KEYS:
            continue
        cid = builder.map_file(key)
        if cid is None:
            builder.unmapped.append(key)
        else:
            builder.coverage[key] = cid
    builder.lock_trees(trees)
    builder.bundled()
    for key in trees:
        if key not in builder.trees:
            prefix = key + "/"
            ids = {cid for fkey, cid in builder.coverage.items() if fkey.startswith(prefix)}
            if not ids and key.startswith("termux-aarch64-toolslab/"):
                # A digest-only tree: the packages whose listings name paths under it are what it holds.
                inside = "data/data/com.termux/files/" + key.split("/", 1)[1] + "/"
                ids = {cid for rel, owners in builder.owners.items() if rel.startswith(inside) for cid in owners}
            if ids:
                builder.trees[key] = ids
    builder.apply_overrides()
    builder.finish()
    return builder


def build(check):
    builder = collect()
    if builder.unmapped:
        sys.exit("licences: no component for these locked files (map_file or an override):\n  " + "\n  ".join(builder.unmapped))
    for lock in (TOOLS_LOCK, AUTH_LOCK):
        for key, spec in read_json(lock).get("trees", {}).items():
            if spec["entries"] > 0 and not builder.trees.get(key):
                builder.errors.append(f"lock tree {key} holds no component")
    if builder.errors:
        sys.exit("licences:\n  " + "\n  ".join(builder.errors))
    summary = f"{len(builder.components)} components, {len(builder.coverage)} locked files covered, {len(builder.notices)} notices"
    if check:
        print("licences: " + summary)
        return 0
    builder.write()
    print(f"licences: {summary} -> {OUT}")
    return 0


def fetch_recipes():
    files, _ = lock_data()
    names = sorted({deb_name(pathlib.Path(k).name[:-4])[0] for k in files if k.endswith(".deb")})
    packages = {}
    for name in names:
        try:
            with urllib.request.urlopen(RECIPE_RAW.format(name=name), timeout=40) as response:
                text = response.read().decode("utf8", "replace")
        except Exception as error:  # noqa: BLE001 - the miss is recorded in recipes.json, not hidden
            packages[name] = {"missing": str(error)}
            continue
        field = {f: re.search(r'^TERMUX_PKG_%s=(["\']?)(.*?)\1\s*$' % f, text, re.M) for f in ("VERSION", "LICENSE", "HOMEPAGE", "SRCURL", "SHA256")}
        packages[name] = {"version": field["VERSION"] and field["VERSION"].group(2), "license": field["LICENSE"] and field["LICENSE"].group(2),
                          "homepage": field["HOMEPAGE"] and field["HOMEPAGE"].group(2), "srcurl": field["SRCURL"] and field["SRCURL"].group(2),
                          "sha256": field["SHA256"] and field["SHA256"].group(2), "url": RECIPE_RAW.format(name=name)}
    (SOURCE / "recipes.json").write_text(json.dumps({"commit": RECIPE_COMMIT, "packages": packages}, indent=1) + "\n", encoding="utf8")
    print(f"recipes: {len(packages)} packages, {sum('missing' in v for v in packages.values())} missing")
    return 0


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--fetch-recipes", action="store_true")
    args = parser.parse_args(argv)
    return fetch_recipes() if args.fetch_recipes else build(args.check)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
