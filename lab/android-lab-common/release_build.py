#!/usr/bin/env python3
"""Release build rules shared by the lab build scripts (docs/RELEASE_BUILD.md; RELEASE_PLAN.md items 1 and 2).

Two jobs, both checked at build time:

1. No externally launchable components. `release_manifest_text` turns a lab manifest into the release manifest (not debuggable;
   the activities that the lab exports to `adb shell am start` through the DUMP permission become `exported=false`). `lint`
   then fails on anything that is debuggable, or exported without a signature permission, except the one launcher activity on the
   allowlist. The same `lint` runs on the manifest before the build and on the compiled manifest inside the finished APK
   (`aapt2 dump xmltree`), so what ships is what was checked.
2. Package name and signing key continuity. `FROZEN_PACKAGES` holds the applicationIds of the installed apps: a build fails when
   its manifest or its script constant differs. A release build refuses to sign with a lab key (`lab-debug.keystore`, the public
   password `android`, or any key whose certificate equals a lab key's) and refuses a keystore inside the repository.
3. The public name. The application label of a release or Play build is `PUBLIC_NAME` (Sminarium, D99), checked on the manifest
   before the build and on the compiled manifest in the finished APK; the package names stay as frozen (owner, 12 December 2026).

Command line (standard library only):

    python3 lab/android-lab-common/release_build.py new-keystore --keystore ~/.config/phone-based-agent/release/release.keystore
    python3 lab/android-lab-common/release_build.py check-apk --apk <release.apk> [--sdk ~/Android/Sdk]

`new-keystore` reads the password from PBA_RELEASE_STORE_PASSWORD or asks for it twice; it never takes it on the command line.

Where the release key lives (so a build error is enough to find it): 1Password, item "Phone Agent release key". Restore the
.keystore to any path outside the repository, pass it as --release-keystore, and put the password in PBA_RELEASE_STORE_PASSWORD
(paste it, or copy it from private-artifacts/release-key/store-password.txt if that working copy exists; this code never reads it).
"""
import argparse
import getpass
import os
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

ANDROID_NS = "http://schemas.android.com/apk/res/android"
REPOSITORY = Path(__file__).resolve().parents[2]
# The applicationIds of the installed apps. The owner's tablet holds the auth lab's six sign-ins under the first one; `adb install -r`
# keeps them only while package name and signer stay the same (AGENTS.md R6). Changing a value here is an owner
# decision, never a build fix.
FROZEN_PACKAGES = {"authlab": "com.vokativ.phoneagent.authlab", "toolslab": "com.vokativ.phoneagent.toolslab",
                   # The Google Play app (build.py --play; D97, 10 December 2026): permanent from the first upload to Play.
                   "play": "com.vulcanusholdings.phoneisenough"}
# The name users see on the launcher and in Settings (D99, 11 December 2026). Release and Play builds must carry it as the literal
# application label; the package names above are not shown to users and stay (owner, 12 December 2026, D106).
PUBLIC_NAME = "Sminarium"
# The only exported component of the release app: the launcher entry. It takes no intent extras (FirstRunActivity never reads
# getIntent()), so a third-party start only opens the first-run screen. Anything else exported must carry a signature permission.
LAUNCHER_ALLOWLIST = frozenset({"com.vokativ.phoneagent.authlab.FirstRunActivity"})
DUMP = "android.permission.DUMP"
COMPONENT_TAGS = ("activity", "activity-alias", "service", "receiver", "provider")
PASSWORD_VARIABLE = "PBA_RELEASE_STORE_PASSWORD"
# Where the key and password live, so every error can say it (docs/RELEASE_BUILD.md "Using the key on another machine"). The code
# never reads a password file: LOCAL_PASSWORD_COPY is only stat-ed to decide which hint to print.
ONEPASSWORD_ITEM = "Phone Agent release key"
LOCAL_PASSWORD_COPY = "private-artifacts/release-key/store-password.txt"
KEYSTORE_CONVENTION = "~/.config/phone-based-agent/release/release.keystore"
LAB_PASSWORD = "android"
LAB_KEYSTORE_NAME = "lab-debug.keystore"
LAB_ROOT_PREFIX = ".phone-based-agent-android-lab-"
DEFAULT_ALIAS = "phone-agent-release"
MIN_PASSWORD_LENGTH = 12
PROTECTION_NAMES = {"normal": 0, "dangerous": 1, "signature": 2, "signatureOrSystem": 3, "system": 0x10, "privileged": 0x10,
                    "development": 0x20, "appop": 0x40, "pre23": 0x80, "installer": 0x100, "verifier": 0x200,
                    "preinstalled": 0x400, "setup": 0x800, "instant": 0x1000, "runtime": 0x2000, "oem": 0x4000,
                    "vendorPrivileged": 0x8000, "textClassifier": 0x10000, "wellbeing": 0x20000, "documenter": 0x40000,
                    "configurator": 0x80000, "incidentReportApprover": 0x100000, "appPredictor": 0x200000,
                    "companion": 0x800000, "retailDemo": 0x1000000, "recents": 0x2000000, "role": 0x4000000,
                    "knownSigner": 0x8000000}
SIGNATURE_ONLY = 2
# The auth lab key's certificate (the owner's tablet app is signed with it). Pinned, so that refusing it does not depend on finding
# a lab keystore on this machine's disk.
PINNED_LAB_CERTIFICATES = {"db73dbb3608240e8c0e3727be8d4e1d960150c1bcd30e26ea757905a6c786964": "the auth lab key (pinned)"}


class ReleaseError(ValueError):
    """A release rule was broken; the message says which and how to fix it."""


# ---- the manifest as a small tree (from source XML or from `aapt2 dump xmltree`) ----

class Node:
    def __init__(self, tag, attributes=None):
        self.tag, self.attributes, self.children = tag, attributes or {}, []
        # The values of the attributes in the Android namespace, kept apart: Android reads only these, and a plain `label`
        # next to `android:label` must not mask it (fix check 1 of PR #216). `attributes` keeps the flattened view the lint uses.
        self.android = {}

    def find(self, tag):
        return next((child for child in self.children if child.tag == tag), None)

    def findall(self, tag):
        return [child for child in self.children if child.tag == tag]


def _local(name):
    """`{ns}name` (ElementTree), `ns:name` (aapt2) or `name` -> `name`."""
    if name.startswith("{"):
        return name.rsplit("}", 1)[1]
    return name[len(ANDROID_NS) + 1:] if name.startswith(ANDROID_NS + ":") else name


def _from_element(element):
    node = Node(element.tag, {_local(key): value for key, value in element.attrib.items()})
    node.android = {_local(key): value for key, value in element.attrib.items() if key.startswith("{" + ANDROID_NS + "}")}
    node.children = [_from_element(child) for child in element]
    return node


def parse_manifest_xml(text):
    return _from_element(ET.fromstring(text))


_LINE = re.compile(r"^(\s*)([NEA]): (.*)$")
_ATTRIBUTE = re.compile(r'^([^=(]+?)(?:\(0x[0-9a-fA-F]+\))?=(.*)$')


def parse_xmltree(text):
    """The tree from `aapt2 dump xmltree --file AndroidManifest.xml <apk>`. The printer's indentation is irregular (an element's
    children sit two or four columns deeper), so a child is the next element that is indented more than the last open one."""
    root, stack = None, []
    for line in text.splitlines():
        found = _LINE.match(line)
        if not found:
            continue
        indent, kind, rest = len(found.group(1)), found.group(2), found.group(3)
        if kind == "E":
            node = Node(rest.split(" (line=")[0])
            while stack and stack[-1][0] >= indent:
                stack.pop()
            if stack:
                stack[-1][1].children.append(node)
            elif root is None:
                root = node
            else:
                raise ReleaseError("aapt2 xmltree output has two root elements")
            stack.append((indent, node))
        elif kind == "A" and stack:
            attribute = _ATTRIBUTE.match(rest)
            if not attribute:
                raise ReleaseError("unreadable attribute line in aapt2 xmltree output: " + rest)
            value = attribute.group(2)
            quoted = re.match(r'^"(.*)" \(Raw: ".*"\)$', value)
            stack[-1][1].attributes[_local(attribute.group(1))] = quoted.group(1) if quoted else value.strip('"')
            if attribute.group(1).startswith(ANDROID_NS + ":"):
                stack[-1][1].android[_local(attribute.group(1))] = quoted.group(1) if quoted else value.strip('"')
    if root is None or root.tag != "manifest":
        raise ReleaseError("no <manifest> element found")
    return root


def dump_apk_manifest(aapt2, apk):
    completed = subprocess.run([str(aapt2), "dump", "xmltree", "--file", "AndroidManifest.xml", str(apk)],
                               check=True, capture_output=True, text=True)
    return parse_xmltree(completed.stdout)


# ---- release manifest ----

def release_manifest_text(lab_text):
    """The release manifest made from the lab manifest: no `android:debuggable`, and every component the lab guards with DUMP
    (exported to the adb shell only) is not exported and loses the permission. Everything else is untouched, so a component
    added later that is exported without protection fails `lint` instead of slipping into a release."""
    ET.register_namespace("android", ANDROID_NS)
    root = ET.fromstring(lab_text)
    application = root.find("application")
    if application is None:
        raise ReleaseError("the manifest has no <application>")
    application.attrib.pop(f"{{{ANDROID_NS}}}debuggable", None)
    permission, exported = f"{{{ANDROID_NS}}}permission", f"{{{ANDROID_NS}}}exported"
    for element in application:
        if element.tag in COMPONENT_TAGS and element.get(permission) == DUMP:
            del element.attrib[permission]
            element.set(exported, "false")
    ET.indent(root, space="    ")
    return ('<?xml version="1.0" encoding="utf-8"?>\n'
            "<!-- Generated by lab/android-lab-common/release_build.py from the lab manifest. Do not edit. -->\n"
            + ET.tostring(root, encoding="unicode") + "\n")


# ---- the lint ----

def _is_true(value):
    return value is not None and value.strip().lower() != "false"


def _protection(level):
    """The protection level of a <permission> as a number (aapt2 prints it as one; the source writes names joined by |)."""
    if level is None:
        return 0
    text = level.strip()
    if re.fullmatch(r"0[xX][0-9a-fA-F]+|\d+", text):
        return int(text, 0)
    total = 0
    for token in text.split("|"):
        if token.strip() not in PROTECTION_NAMES:
            return -1
        total |= PROTECTION_NAMES[token.strip()]
    return total


def _class_name(package, name):
    if name.startswith("."):
        return package + name
    return name if "." in name else package + "." + name


def _filters(component):
    result = []
    for entry in component.findall("intent-filter"):
        result.append({"actions": sorted(a.attributes.get("name", "") for a in entry.findall("action")),
                       "categories": sorted(c.attributes.get("name", "") for c in entry.findall("category")),
                       "data": bool(entry.findall("data"))})
    return result


def components(manifest):
    """Every component with its effective export state: [(tag, class name, exported, permission, filters)]."""
    package = manifest.attributes.get("package", "")
    application = manifest.find("application")
    result = []
    for element in (application.children if application else []):
        if element.tag not in COMPONENT_TAGS:
            continue
        filters = _filters(element)
        declared = element.attributes.get("exported")
        # No explicit value: Android exports a component that has an intent filter (a provider is not exported by default).
        exported = _is_true(declared) if declared is not None else (bool(filters) and element.tag != "provider")
        result.append((element.tag, _class_name(package, element.attributes.get("name", "?")), exported,
                       element.attributes.get("permission"), filters))
    return result


def _provider_access(manifest):
    """{provider class name: ([path-permission values], grants URI permissions, the provider's attributes)}."""
    package = manifest.attributes.get("package", "")
    application = manifest.find("application")
    found = {}
    for element in (application.children if application else []):
        if element.tag != "provider":
            continue
        values = []
        for path in element.findall("path-permission"):
            values += [path.attributes[k] for k in ("permission", "readPermission", "writePermission") if k in path.attributes]
        grants = _is_true(element.attributes.get("grantUriPermissions")) or bool(element.findall("grant-uri-permission"))
        found[_class_name(package, element.attributes.get("name", "?"))] = (values, grants, element.attributes)
    return found


def lint(manifest, allowed_launchers=LAUNCHER_ALLOWLIST):
    """The problems that make a manifest unfit for a release (an empty list means it passes)."""
    problems = []
    application = manifest.find("application")
    if application is None:
        return ["the manifest has no <application>"]
    if _is_true(application.attributes.get("debuggable")):
        problems.append("the application is debuggable (android:debuggable must be absent or false)")
    if _is_true(application.attributes.get("testOnly")):
        problems.append("the application is testOnly (testers could not install it)")
    signature_permissions = {entry.attributes.get("name") for entry in manifest.findall("permission")
                             if _protection(entry.attributes.get("protectionLevel")) == SIGNATURE_ONLY}
    provider_access = _provider_access(manifest)
    for tag, name, exported, permission, filters in components(manifest):
        if not exported:
            continue
        if tag == "provider":
            # Directional (Android: readPermission and writePermission each fall back to `permission`): reads need a signature
            # read permission, writes a signature write permission, and every path-permission value must be signature too.
            values, grants, attributes = provider_access.get(name, ([], False, {}))
            permission = attributes.get("permission")
            read, write = attributes.get("readPermission", permission), attributes.get("writePermission", permission)
            for direction, value in (("read", read), ("write", write)):
                if value is None:
                    problems.append(f"provider {name} is exported and {direction} access has no permission")
                elif value not in signature_permissions:
                    problems.append(f"provider {name} is exported with {direction} permission {value}, which this manifest does not declare as protectionLevel=signature")
            for value in values:
                if value not in signature_permissions:
                    problems.append(f"provider {name} has a path-permission {value}, which this manifest does not declare as protectionLevel=signature")
            if grants:
                problems.append(f"provider {name} is exported and grants URI permissions (grantUriPermissions or grant-uri-permission)")
            continue
        if permission is not None and permission in signature_permissions:
            continue
        launcher_filter = [{"actions": ["android.intent.action.MAIN"], "categories": ["android.intent.category.LAUNCHER"], "data": False}]
        if tag == "activity" and name in allowed_launchers and filters == launcher_filter and permission is None:
            continue
        if permission is None:
            how = "no permission"
        elif permission in {entry.attributes.get("name") for entry in manifest.findall("permission")}:
            how = f"permission {permission}, which is not protectionLevel=signature"
        else:
            how = f"permission {permission}, which this manifest does not declare as protectionLevel=signature " \
                  f"(a platform permission such as DUMP can be granted over adb and does not count)"
        problems.append(f"{tag} {name} is exported with {how}")
    return problems


def exported_components(manifest):
    return [(tag, name, permission) for tag, name, exported, permission, _ in components(manifest) if exported]


def check_package(manifest, key):
    """The manifest's package must be the frozen one."""
    frozen = FROZEN_PACKAGES[key]
    actual = manifest.attributes.get("package")
    if actual != frozen:
        raise ReleaseError(f"applicationId is {actual!r}, but it is frozen as {frozen!r}: a new package name would "
                           f"not update the installed app and would cost the six sign-ins (AGENTS.md R6, docs/RELEASE_BUILD.md). "
                           f"Only the owner can change it.")


def require_frozen_package(key, script_constant, manifest_path):
    """For every build, lab or release: the script's PACKAGE and the manifest's package are the frozen applicationId."""
    frozen = FROZEN_PACKAGES[key]
    if script_constant != frozen:
        raise ReleaseError(f"PACKAGE in the build script is {script_constant!r}, but the applicationId is frozen as {frozen!r} "
                           f"(docs/RELEASE_BUILD.md)")
    check_package(parse_manifest_xml(Path(manifest_path).read_text(encoding="utf-8")), key)


def check_label(manifest):
    """The name users see is the public name: the application's android:label is the literal (a resource reference could
    differ per locale), and a launcher entry either inherits it or carries the same literal, because the launcher shows an
    activity's own label first (review of PR #216). An attribute without the Android namespace is not read by Android."""
    application = manifest.find("application")
    label = None if application is None else application.android.get("label")
    if label != PUBLIC_NAME:
        raise ReleaseError(f"the application's android:label is {label!r}, but a release or Play build must show the public name "
                           f"{PUBLIC_NAME!r} (D99, docs/RELEASE_BUILD.md; a label without the android: namespace does not count)")
    for element in application.children:
        if element.tag not in ("activity", "activity-alias"):
            continue
        launcher_filters = [entry for entry in element.findall("intent-filter")
                            if "android.intent.action.MAIN" in {a.attributes.get("name") for a in entry.findall("action")}
                            and "android.intent.category.LAUNCHER" in {c.attributes.get("name") for c in entry.findall("category")}]
        if not launcher_filters:
            continue
        # The launcher shows the matching filter's own label first, then the entry's, then the app's (review of PR #220).
        for owner, where in [(element, "launcher entry"), *((entry, "launcher intent filter of") for entry in launcher_filters)]:
            if "label" in owner.android and owner.android["label"] != PUBLIC_NAME:
                raise ReleaseError(f"the {where} {element.attributes.get('name')} has its own android:label {owner.android['label']!r}, which "
                                   f"the launcher shows instead of {PUBLIC_NAME!r}: remove it or make it {PUBLIC_NAME!r} (D99)")


def check_manifest_or_raise(manifest, key):
    check_package(manifest, key)
    check_label(manifest)
    problems = lint(manifest)
    if problems:
        raise ReleaseError("release check failed:\n  " + "\n  ".join(problems))


def check_apk(aapt2, apk, key="authlab"):
    """Read the compiled manifest of `apk`, apply the package rule and the lint, and return the facts for the report."""
    manifest = dump_apk_manifest(aapt2, apk)
    check_manifest_or_raise(manifest, key)
    return {"package": manifest.attributes.get("package"), "label": manifest.find("application").android.get("label"),
            "debuggable": _is_true(manifest.find("application").attributes.get("debuggable")),
            "exported": [{"kind": tag, "name": name, "permission": permission} for tag, name, permission in exported_components(manifest)],
            "components": len(components(manifest))}


# ---- signing key ----

def lab_keystores(home=None, extra=()):
    """The lab keystores that exist: every `~/.phone-based-agent-android-lab-*/lab-debug.keystore`, plus `extra`."""
    home = Path(home) if home else Path.home()
    found = sorted(home.glob(LAB_ROOT_PREFIX + "*/" + LAB_KEYSTORE_NAME)) + [Path(p) for p in extra if Path(p).is_file()]
    unique = {}
    for path in found:
        unique.setdefault(os.path.realpath(path), path)
    return list(unique.values())


def certificate_digests(keytool, keystore, password_variable, environment):
    """The SHA-256 fingerprints (lower-case hex) of the certificates in a keystore, read with keytool."""
    completed = subprocess.run([str(keytool), "-list", "-v", "-keystore", str(keystore), "-storepass:env", password_variable],
                               capture_output=True, text=True, env=environment)
    if completed.returncode != 0:
        lines = (completed.stderr or completed.stdout).strip().splitlines()
        raise ReleaseError(f"keytool could not read {keystore} (wrong password?)" + (": " + lines[-1] if lines else ""))
    return {line.split("SHA256:", 1)[1].strip().replace(":", "").lower()
            for line in completed.stdout.splitlines() if "SHA256:" in line}


def lab_certificates(keytool, lab_stores, environment=None):
    """{certificate SHA-256: lab keystore}: the pinned lab certificates plus those of the lab keystores, opened with the public lab
    password. Release path only. A lab keystore that exists and will not open fails closed: a re-passworded copy of a lab key
    cannot be compared, so no release is built while one is there."""
    environment = {**(environment if environment is not None else os.environ), "PBA_LAB_STORE_PASSWORD": LAB_PASSWORD}
    found = dict(PINNED_LAB_CERTIFICATES)
    for lab in lab_stores:
        try:
            found.update({digest: lab for digest in certificate_digests(keytool, lab, "PBA_LAB_STORE_PASSWORD", environment)})
        except ReleaseError as error:
            raise ReleaseError(f"lab keystore {lab} cannot be opened with the lab password, so it cannot be compared with the release key; "
                               f"move it away or fix it before a release build ({error})") from None
    return found


def refuse_lab_key(keystore, password, keytool, lab_stores, environment=None, repository=REPOSITORY):
    """Raise unless `keystore` is a key that may sign something other people install. Checked before anything is built:
    the lab keystore's name or file, the public lab password, a keystore in the repository, and any certificate that a lab
    keystore also holds (a copy of the lab key under another name and password)."""
    keystore = Path(keystore)
    if not keystore.is_file():
        # The key is not made again on a new machine: it is restored from 1Password (docs/RELEASE_BUILD.md, "Using the key on another machine").
        raise ReleaseError(f"release keystore not found: {keystore}. Restore it from 1Password (item '{ONEPASSWORD_ITEM}') to any path outside "
                           f"the repository (the repository is refused by rule) and pass --release-keystore <path>.")
    real = Path(os.path.realpath(keystore))
    if keystore.name == LAB_KEYSTORE_NAME or real.name == LAB_KEYSTORE_NAME:
        raise ReleaseError(f"{keystore} is a lab keystore ({LAB_KEYSTORE_NAME}, password 'android'): a release is never signed with it")
    for lab in lab_stores:
        if os.path.samefile(real, lab):
            raise ReleaseError(f"{keystore} is the lab keystore {lab}: a release is never signed with it")
    if repository in real.parents:
        raise ReleaseError(f"{keystore} is inside the repository: a release key must live outside it (e.g. ~/.config/phone-based-agent/release/)")
    if not password:
        raise ReleaseError(missing_password_message(repository))
    if password == LAB_PASSWORD:
        raise ReleaseError("the keystore password is the public lab password 'android': a release key needs its own")
    if len(password) < MIN_PASSWORD_LENGTH:
        raise ReleaseError(f"the keystore password is shorter than {MIN_PASSWORD_LENGTH} characters")
    environment = dict(environment if environment is not None else os.environ)
    environment[PASSWORD_VARIABLE] = password
    try:
        release = certificate_digests(keytool, real, PASSWORD_VARIABLE, environment)
    except ReleaseError:
        # keytool's own text is dropped on purpose: the cause that matters here is the password, and the fix is in 1Password.
        raise ReleaseError(f"the password did not unlock the keystore {keystore} (or the file is damaged / not a keystore); the password lives in "
                           f"1Password (item '{ONEPASSWORD_ITEM}') - paste it into {PASSWORD_VARIABLE}; if it is right, restore the keystore "
                           f"file from 1Password again.") from None
    for digest, lab in lab_certificates(keytool, lab_stores, environment).items():
        if digest in release:
            raise ReleaseError(f"{keystore} holds the same certificate as the lab keystore {lab}: a release is never signed with a lab key")
    return release


def certificate_digests_of_jar(keytool, jar):
    """The SHA-256 digests of the certificates that signed a JAR-signed file (an app bundle)."""
    text = subprocess.run([str(keytool), "-printcert", "-jarfile", str(jar)], check=True, capture_output=True, text=True).stdout
    return sorted({d.replace(":", "").lower() for d in re.findall(r"SHA256:\s*([0-9A-Fa-f:]{95})", text)})


def require_jar_signer(keytool, jar, certificates):
    """Raises unless every certificate that signed the file is one of `certificates` (SHA-256 digests)."""
    found = certificate_digests_of_jar(keytool, jar)
    if not found or not set(found) <= set(certificates):
        raise ReleaseError("the bundle is not signed with the release key")


def apk_signer_digests(apksigner, apk):
    text = subprocess.run([str(apksigner), "verify", "--print-certs", str(apk)], check=True, capture_output=True, text=True).stdout
    found = [d.lower() for d in re.findall(r"certificate SHA-256 digest: (\w+)", text)]
    if not found:
        raise ReleaseError(f"no signer certificate found in {apk}")
    return found


def refuse_lab_signed_apk(apksigner, apk, keytool, lab_stores, environment=None):
    """The last guard, on the signed file itself: its signer must not be a lab key's certificate."""
    signers = apk_signer_digests(apksigner, apk)
    lab = lab_certificates(keytool, lab_stores, environment)
    for signer in signers:
        if signer in lab:
            raise ReleaseError(f"{apk} is signed with the lab key {lab[signer]}")
    return signers


def missing_password_message(repository=REPOSITORY):
    """The error for an unset password. Only stats the local working copy (never reads it, never prints it): if it exists the
    message hands over the one-liner that copies it into the variable. 1Password is the source of truth either way."""
    if (repository / LOCAL_PASSWORD_COPY).exists():
        return (f"{PASSWORD_VARIABLE} is not set. A local working copy exists; from the repository root run: "
                f'export {PASSWORD_VARIABLE}="$(cat {LOCAL_PASSWORD_COPY})" '
                f"- the source of truth is 1Password (item '{ONEPASSWORD_ITEM}').")
    return (f"{PASSWORD_VARIABLE} is not set: paste the password from 1Password (item '{ONEPASSWORD_ITEM}') "
            f"into {PASSWORD_VARIABLE}.")


def missing_keystore_message():
    """The error for --release without --release-keystore: the whole workflow in a few lines."""
    return (f"--release needs --release-keystore <path>. The release key lives in 1Password (item '{ONEPASSWORD_ITEM}'): "
            f"restore the .keystore to any path outside the repository (convention: {KEYSTORE_CONVENTION}), "
            f"pass --release-keystore <path>, and set {PASSWORD_VARIABLE} (paste the password from 1Password, "
            f"or copy it from the local working copy {LOCAL_PASSWORD_COPY} if it exists).")


def release_password(environment=None):
    return (environment if environment is not None else os.environ).get(PASSWORD_VARIABLE, "")


# ---- command line ----

def new_keystore(keystore, keytool, alias=DEFAULT_ALIAS, password=None, validity_days=10000, repository=REPOSITORY, key_size=4096):
    keystore = Path(keystore).expanduser().absolute()
    if keystore.exists():
        raise ReleaseError(f"{keystore} exists: this script never overwrites a key (that would destroy the only copy)")
    if repository in Path(os.path.realpath(keystore.parent)).parents or Path(os.path.realpath(keystore.parent)) == repository:
        raise ReleaseError("the keystore must be outside the repository")
    if keystore.name == LAB_KEYSTORE_NAME:
        raise ReleaseError(f"{LAB_KEYSTORE_NAME} is the lab key's name: choose another file name")
    if password is None or password == LAB_PASSWORD or len(password) < MIN_PASSWORD_LENGTH:
        raise ReleaseError(f"the password must be at least {MIN_PASSWORD_LENGTH} characters and not 'android'")
    keystore.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    environment = {**os.environ, PASSWORD_VARIABLE: password}
    old_umask = os.umask(0o077)   # the file is born 0600, not chmod'd after the fact
    try:
        _generate(keytool, keystore, alias, key_size, validity_days, environment)
    finally:
        os.umask(old_umask)
    keystore.chmod(0o600)
    return sorted(certificate_digests(keytool, keystore, PASSWORD_VARIABLE, environment))[0]


def _generate(keytool, keystore, alias, key_size, validity_days, environment):
    subprocess.run([str(keytool), "-genkeypair", "-keystore", str(keystore), "-storetype", "PKCS12", "-storepass:env", PASSWORD_VARIABLE,
                    "-alias", alias, "-keyalg", "RSA", "-keysize", str(key_size), "-validity", str(validity_days),
                    "-dname", "CN=Phone Agent release, O=Phone Agent", "-noprompt"],
                   check=True, env=environment, capture_output=True)


def _find_tool(name, sdk=None):
    if name in ("aapt2", "apksigner"):
        root = Path(sdk or os.environ.get("ANDROID_SDK_ROOT") or os.environ.get("ANDROID_HOME") or Path.home() / "Android/Sdk")
        candidates = sorted((root / "build-tools").glob(f"*/{name}"), key=lambda p: [int(x) for x in re.findall(r"\d+", p.parent.name)])
        if not candidates:
            raise ReleaseError(f"{name} not found under {root}/build-tools")
        return candidates[-1]
    home = os.environ.get("JAVA_HOME")
    located = Path(home) / "bin" / name if home else shutil.which(name)
    if not located:
        raise ReleaseError("keytool not found: set JAVA_HOME or put JDK 17 on PATH")
    return Path(located)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    make = sub.add_parser("new-keystore", help="generate the release keystore (PKCS12, RSA 4096, about 27 years); never overwrites")
    make.add_argument("--keystore", required=True)
    make.add_argument("--alias", default=DEFAULT_ALIAS)
    check = sub.add_parser("check-apk", help="apply the release rules to a built APK and print the facts")
    check.add_argument("--apk", required=True)
    check.add_argument("--package-key", default="authlab", choices=sorted(FROZEN_PACKAGES))
    check.add_argument("--sdk")
    arguments = parser.parse_args(argv)
    try:
        if arguments.command == "new-keystore":
            password = release_password()
            if not password:
                password = getpass.getpass("New release keystore password: ")
                if password != getpass.getpass("Again: "):
                    raise ReleaseError("the two passwords differ")
            digest = new_keystore(arguments.keystore, _find_tool("keytool"), arguments.alias, password)
            print(f"keystore: {Path(arguments.keystore).expanduser().absolute()}\nalias: {arguments.alias}\nsigner certificate SHA-256: {digest}")
            print("Back it up now (keystore file and password, kept apart). Losing it means no update can ever reach a tester's install.")
        else:
            import json
            print(json.dumps(check_apk(_find_tool("aapt2", arguments.sdk), arguments.apk, arguments.package_key), indent=2))
    except (ReleaseError, subprocess.CalledProcessError) as error:
        print("release_build:", error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
