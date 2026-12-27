#!/bin/bash
# Install the ACP adapters for agentd in the Android Linux VM (docs/ACP.md section 13, docs/LINUX_VM_MODE.md).
#
#   sudo bash install-adapters.sh            install Node and the pinned adapters (idempotent)
#   sudo bash install-adapters.sh --dry-run  print the plan and change nothing
#   sudo bash install-adapters.sh --check    compare what is recorded and installed with the pins below and the lockfile; exit 1 on any difference
#   bash install-adapters.sh --write-lock    (owner, online, once per pin change) resolve the pins into adapters-lock/package-lock.json
#
# Run it as the Terminal user with sudo, never as `agent` (the script refuses). It installs, laptop style (D3), for the job user:
#   - Node (the official linux-arm64 tarball from nodejs.org, its SHA-256 checked against the pin below and against the release's
#     SHASUMS256.txt) under /opt, linked into /usr/local/bin, so that `agent`'s PATH has `node`;
#   - the adapters (`claude-agent-acp`, `codex-acp`, `pi-acp`) into a prefix of their own, /home/agent/.local/lib/phoneagent-adapters
#     (package.json, package-lock.json and its own node_modules; `npm ci` empties its destination first, so the destination is never
#     the agent's global /home/agent/.local/lib/node_modules, which holds the agent's own packages) with `npm ci
#     --ignore-scripts --omit=optional` from the committed adapters-lock/ (package.json + package-lock.json). The lockfile records the
#     whole transitive closure with the registry's sha512 integrity for every package; before anything is installed the script checks
#     that the lockfile's top-level entries are exactly the pins below and that every entry has a registry URL and an integrity, and
#     npm ci then verifies every tarball against the lockfile (no package script runs). A changed dependency resolution therefore
#     cannot install new bytes under unchanged pins: the lockfile has to change, in a reviewed commit. The commands are linked into
#     /home/agent/.local/bin. Everything under /home/agent is created and written by `agent` itself (never a root chown or root write
#     through a path `agent` can replace); a symlinked home or prefix is refused.
# An install made by the old layout (the adapters in /home/agent/.local/lib/node_modules) is migrated: the adapters are installed into the
# new prefix first, then the three adapter packages, their links and the installer's own package.json / package-lock.json are removed from
# the old place; no other package there is touched.
# It does NOT install the harnesses (codex, claude, pi, vibe, agy are the user's own installs, updaters on; Oh My Pi (omp) is paused, D65, and agentd does not offer it; agy's adapter is its own
# `agy acp` subcommand, so there is nothing of it to pin here) and does not touch
# `agent`'s sign-ins. It records what it installed in /var/lib/agentd/adapters.json (root-owned). No `curl | sh`, nothing secret printed.
#
# Pins read from the npm registry and nodejs.org on 1 November 2026. On 13 November 2026 the three adapters moved to the versions of the
# 12 November 2026 re-stage (claude-agent-acp 0.106.0, codex-acp 2.6.0; pi-acp 0.0.34 was still the latest), and on 8 December 2026 to
# those of the re-stage of that day (claude-agent-acp 0.115.1, codex-acp 2.13.0, pi-acp 0.0.35); the integrity of each was
# compared with the registry's dist.integrity. Test hooks (only with ADAPTERS_TEST=1, used by
# lab/linux-vm/tests/test_install_adapters.py): ADAPTERS_ROOT prefixes /opt, /usr/local and /var/lib; ADAPTERS_AGENT_HOME,
# ADAPTERS_RUN_AS (a command prefix instead of setpriv), ADAPTERS_EXTRA_PATH, ADAPTERS_NODE_VERSION, ADAPTERS_NODE_SHA256,
# ADAPTERS_PINS (lines "package version integrity"), ADAPTERS_LOCK_DIR (the lockfile directory).
set -euo pipefail

NODE_VERSION=v22.23.4
NODE_SHA256=f7a1e486dbc8b286847815b477d4fb5e9fb963ed4489c3e1588853d685f589f9  # node-v22.23.4-linux-arm64.tar.gz
NODE_BASE=https://nodejs.org/dist
PINS='@agentclientprotocol/claude-agent-acp 0.115.1 sha512-cPQk16FP5D5vEpDrvbUr6tyAe7bZnkIYjvDbiQj0uY1CVcIbZoFwLcfQ51m9RJq+XzkwNeEbSXI1026LTyy+Tw==
@agentclientprotocol/codex-acp 2.13.0 sha512-qOQd2/H2o7vILcjkSome6njdXgBym5wg8csZCucDuPzgyuy4zkLpuGjrgM+XvpkLEt7zEizXg8bMKOhXhsV4ZQ==
pi-acp 0.0.35 sha512-JZAhYG9PRJ5HTyfQnkKHDTtzqnuPFMPWoANttrkByN+6l/j8wLSqzE/vUCkGWOdpLzLkFIE1VEyox91zyQinTQ=='

AGENT_USER=agent
SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
LOCK_DIR=$SCRIPT_DIR/adapters-lock
ROOT=''
if [ "${ADAPTERS_TEST:-}" = 1 ]; then
  ROOT=${ADAPTERS_ROOT:-}
  NODE_VERSION=${ADAPTERS_NODE_VERSION:-$NODE_VERSION}
  NODE_SHA256=${ADAPTERS_NODE_SHA256:-$NODE_SHA256}
  PINS=${ADAPTERS_PINS:-$PINS}
  LOCK_DIR=${ADAPTERS_LOCK_DIR:-$LOCK_DIR}
fi
NODE_TARBALL="node-$NODE_VERSION-linux-arm64.tar.gz"
NODE_PARENT="$ROOT/opt"
NODE_DIR="$NODE_PARENT/node-$NODE_VERSION"
NODE_LINK="$NODE_PARENT/node"
BIN_DIR="$ROOT/usr/local/bin"
STATE_DIR="$ROOT/var/lib/agentd"
RECORD="$STATE_DIR/adapters.json"

mode=install
case "${1:-}" in
  '') ;;
  --dry-run) mode=dry ;;
  --check) mode=check ;;
  --write-lock) mode=lock ;;
  *) echo "usage: sudo bash install-adapters.sh [--dry-run|--check|--write-lock]" >&2; exit 2 ;;
esac
[ "$#" -le 1 ] || { echo "usage: sudo bash install-adapters.sh [--dry-run|--check|--write-lock]" >&2; exit 2; }

if [ "$(id -un)" = "$AGENT_USER" ]; then
  echo "run this as the Terminal user with sudo, not as $AGENT_USER" >&2
  exit 2
fi
if [ "$mode" = install ] && [ "$(id -u)" != 0 ] && [ "${ADAPTERS_TEST:-}" != 1 ]; then
  echo "run this with sudo" >&2
  exit 2
fi

if [ "${ADAPTERS_TEST:-}" = 1 ] && [ -n "${ADAPTERS_AGENT_HOME:-}" ]; then
  AGENT_HOME=$ADAPTERS_AGENT_HOME
else
  AGENT_HOME=$(getent passwd "$AGENT_USER" | cut -d: -f6)
fi
[ -n "$AGENT_HOME" ] || { echo "no user $AGENT_USER; run agentd/install.sh first" >&2; exit 1; }
PREFIX="$AGENT_HOME/.local"
ADAPTER_DIR="$PREFIX/lib/phoneagent-adapters"
MODULES="$ADAPTER_DIR/node_modules"
LOCK_JSON="$LOCK_DIR/package-lock.json"
LOCK_PACKAGE="$LOCK_DIR/package.json"
AGENT_PATH="$PREFIX/bin:$BIN_DIR:/usr/bin:/bin"
[ -z "${ADAPTERS_EXTRA_PATH:-}" ] || AGENT_PATH="$ADAPTERS_EXTRA_PATH:$AGENT_PATH"

# npm runs as `agent` without PAM and with no_new_privs, like a job (agentd.py drop_privileges); its environment is its own.
as_agent() {
  if [ "${ADAPTERS_TEST:-}" = 1 ]; then
    env -i HOME="$AGENT_HOME" PATH="$AGENT_PATH" LANG=C.UTF-8 ${ADAPTERS_RUN_AS:-} "$@"
  else
    setpriv --reuid="$AGENT_USER" --regid="$AGENT_USER" --init-groups --no-new-privs \
      env -i HOME="$AGENT_HOME" PATH="$AGENT_PATH" LANG=C.UTF-8 "$@"
  fi
}

pins() { printf '%s\n' "$PINS"; }

installed_version() {  # the version in the installed package's package.json, or nothing
  python3 - "$MODULES/$1/package.json" <<'PY'
import json, sys
try:
    print(json.load(open(sys.argv[1]))["version"])
except (OSError, ValueError, KeyError):
    pass
PY
}

recorded_lock_sha() {
  python3 - "$RECORD" <<'PY'
import json, sys
try:
    print(json.load(open(sys.argv[1])).get("lockfile", {}).get("sha256", ""))
except (OSError, ValueError):
    pass
PY
}

recorded_integrity() {  # what adapters.json says about package $1 at version $2, or nothing
  python3 - "$RECORD" "$1" "$2" <<'PY'
import json, sys
try:
    for item in json.load(open(sys.argv[1])).get("adapters", []):
        if item.get("name") == sys.argv[2] and item.get("version") == sys.argv[3]:
            print(item.get("integrity", ""))
except (OSError, ValueError):
    pass
PY
}

node_version_installed() { "$NODE_LINK/bin/node" --version 2>/dev/null || true; }

sha512_integrity() {  # npm's integrity string of a file
  python3 - "$1" <<'PY'
import base64, hashlib, sys
print("sha512-" + base64.b64encode(hashlib.sha512(open(sys.argv[1], "rb").read()).digest()).decode())
PY
}

lock_sha256() { sha256sum "$LOCK_JSON" | awk '{print $1}'; }

check_lock() {  # the committed lockfile must be the closure of exactly these pins; prints the reason and fails otherwise
  python3 - "$LOCK_DIR" "$PINS" <<'PY'
import json, os, sys
lock_dir, pins = sys.argv[1:3]
want = {}
for line in pins.splitlines():
    name, version, integrity = line.split()
    want[name] = (version, integrity)
def fail(why):
    print(why)
    sys.exit(1)
try:
    package = json.load(open(os.path.join(lock_dir, "package.json")))
    lock = json.load(open(os.path.join(lock_dir, "package-lock.json")))
except (OSError, ValueError) as error:
    fail(f"the lockfile directory {lock_dir} has no readable package.json and package-lock.json ({type(error).__name__}); run --write-lock online once")
if package.get("dependencies") != {name: version for name, (version, _) in want.items()}:
    fail("package.json does not list exactly the pinned adapters at their exact versions")
if lock.get("lockfileVersion") not in (2, 3) or not isinstance(lock.get("packages"), dict):
    fail("package-lock.json is not a lockfileVersion 2 or 3 file with a packages table")
packages = lock["packages"]
root = packages.get("", {})
if root.get("dependencies") != package["dependencies"]:
    fail("package-lock.json was resolved for different top-level dependencies than package.json")
for name, (version, integrity) in want.items():
    entry = packages.get("node_modules/" + name)
    if not entry or entry.get("version") != version or entry.get("integrity") != integrity:
        fail(f"package-lock.json does not hold {name}@{version} with the pinned integrity")
for path, entry in packages.items():
    if path == "":
        continue
    if entry.get("link") or not str(entry.get("resolved", "")).startswith("https://registry.npmjs.org/"):
        fail(f"{path} in package-lock.json is not a plain registry package")
    if not str(entry.get("integrity", "")).startswith("sha512-"):
        fail(f"{path} in package-lock.json has no sha512 integrity")
print(len(packages) - 1)
PY
}

installed_lock_difference() {  # the installed tree against the committed lockfile; prints the first difference
  python3 - "$LOCK_JSON" "$ADAPTER_DIR" <<'PY'
import json, os, sys
lock_json, base = sys.argv[1:3]
try:
    want = json.load(open(lock_json))["packages"]
    have = json.load(open(os.path.join(base, "node_modules", ".package-lock.json")))["packages"]
except (OSError, ValueError, KeyError):
    print("no readable installed package table")
    sys.exit(1)
for path, entry in have.items():
    if path not in want or want[path].get("integrity") != entry.get("integrity") or want[path].get("version") != entry.get("version"):
        print(f"{path} is not what the lockfile holds")
        sys.exit(1)
# every package `npm ci --omit=optional` installs must be there, on disk (npm's own table is not proof of the files)
for path, entry in want.items():
    if not path or entry.get("optional"):
        continue
    if path not in have:
        print(f"{path} is in the lockfile and missing from the installed package table")
        sys.exit(1)
    try:
        version = json.load(open(os.path.join(base, path, "package.json")))["version"]
    except (OSError, ValueError, KeyError):
        print(f"{path} is in the lockfile and not installed")
        sys.exit(1)
    if version != entry.get("version"):
        print(f"{path} is installed at {version}, the lockfile holds {entry.get('version')}")
        sys.exit(1)
PY
}

adapter_links() {  # "list": the command links the pins call for, "command target" per line; "diff": the first link that is not that
  python3 - "$1" "$MODULES" "$PREFIX/bin" "$PINS" <<'PY'
import json, os, sys
mode, modules, bin_dir, pins = sys.argv[1:5]
for line in pins.splitlines():
    name = line.split()[0]
    try:
        bins = json.load(open(os.path.join(modules, name, "package.json"))).get("bin", {})
    except (OSError, ValueError):
        if mode == "diff":
            print(f"{name} has no readable package.json")
            sys.exit(1)
        raise
    if isinstance(bins, str):
        bins = {name.rsplit("/", 1)[-1]: bins}
    for command, path in bins.items():
        target = os.path.join("..", "lib", "phoneagent-adapters", "node_modules", name, path)
        if mode == "list":
            print(command, target)
        else:
            try:
                now = os.readlink(os.path.join(bin_dir, command))
            except OSError:
                now = None
            if now != target:
                print(f"the link {command} is '{now or 'missing'}', not {target}")
                sys.exit(1)
PY
}

old_layout() {  # what an install of the old layout left in the agent's global node_modules and bin; one path per line
  python3 - "$PREFIX" "$PINS" <<'PY'
import json, os, sys
prefix, pins = sys.argv[1:3]
names = [line.split()[0] for line in pins.splitlines()]
lib = os.path.join(prefix, "lib")
old = os.path.join(lib, "node_modules")
for name in names:
    path = os.path.join(old, name)
    if os.path.lexists(path):
        print(path)
def links_into(directory, prefixes):
    try:
        entries = sorted(os.listdir(directory))
    except OSError:
        return
    for entry in entries:
        path = os.path.join(directory, entry)
        if os.path.islink(path) and any(os.readlink(path).startswith(p) for p in prefixes):
            print(path)
links_into(os.path.join(prefix, "bin"), [f"../lib/node_modules/{name}/" for name in names])
links_into(os.path.join(old, ".bin"), [f"../{name}/" for name in names])
for file in ("package.json", "package-lock.json"):  # the installer's own copies, recognised by their project name
    path = os.path.join(lib, file)
    try:
        if json.load(open(path)).get("name") in ("agentd-adapters", "acp-runtime"):
            print(path)
    except (OSError, ValueError, AttributeError):
        pass
PY
}

recorded_prefix() {
  python3 - "$RECORD" <<'PY'
import json, sys
try:
    print(json.load(open(sys.argv[1])).get("prefix", ""))
except (OSError, ValueError):
    pass
PY
}

plan() {
  echo "node:     $NODE_VERSION linux-arm64 from $NODE_BASE/$NODE_VERSION/$NODE_TARBALL (sha256 $NODE_SHA256) -> $NODE_DIR, linked from $BIN_DIR"
  pins | while read -r name version integrity; do
    echo "adapter:  $name@$version (integrity $integrity) -> $MODULES, commands in $PREFIX/bin"
  done
  echo "lock:     $LOCK_JSON, installed with npm ci --ignore-scripts --omit=optional into its own prefix $ADAPTER_DIR (never $PREFIX/lib/node_modules)"
  echo "migrate:  the adapters of the old layout in $PREFIX/lib/node_modules are removed after the new install; other packages stay"
  echo "record:   $RECORD"
}

if [ "$mode" = dry ]; then
  echo "plan (nothing is changed):"
  plan
  exit 0
fi

if [ "$mode" = check ]; then
  bad=0
  have=$(node_version_installed)
  if [ "$have" = "$NODE_VERSION" ]; then echo "ok    node $have"; else echo "FAIL  node: installed '${have:-none}', pinned $NODE_VERSION"; bad=1; fi
  while read -r name version integrity; do
    now=$(installed_version "$name")
    rec=$(recorded_integrity "$name" "$version")
    if [ "$now" != "$version" ]; then echo "FAIL  $name: installed '${now:-none}', pinned $version"; bad=1
    elif [ "$rec" != "$integrity" ]; then echo "FAIL  $name@$version: recorded integrity '${rec:-none}' is not the pin"; bad=1
    else echo "ok    $name@$version"; fi
  done < <(pins)
  if closure=$(check_lock); then
    echo "ok    lockfile: $closure packages"
    rec_lock=$(python3 -c 'import json,sys
try: print(json.load(open(sys.argv[1])).get("lockfile",{}).get("sha256",""))
except (OSError, ValueError): pass' "$RECORD")
    if [ "$rec_lock" != "$(lock_sha256)" ]; then echo "FAIL  lockfile: recorded sha256 '${rec_lock:-none}' is not the committed lockfile's"; bad=1; fi
    if difference=$(installed_lock_difference); then echo "ok    installed packages match the lockfile"; else echo "FAIL  installed: $difference"; bad=1; fi
    if links=$(adapter_links diff 2>&1); then echo "ok    the adapter commands link into $ADAPTER_DIR"; else echo "FAIL  links: $links"; bad=1; fi
    rec_prefix=$(recorded_prefix)
    if [ "$rec_prefix" != "$ADAPTER_DIR" ]; then echo "FAIL  record: prefix '${rec_prefix:-none}' is not $ADAPTER_DIR"; bad=1; fi
    if [ -n "$(old_layout)" ]; then echo "FAIL  old layout: adapters or links of the old layout are still in $PREFIX/lib/node_modules or $PREFIX/bin; run the installer to migrate"; bad=1; fi
  else
    echo "FAIL  lockfile: $closure"; bad=1
  fi
  exit "$bad"
fi

if [ "$mode" = lock ]; then  # the owner's one online step; the result is reviewed and committed
  [ "$(id -u)" != 0 ] || { echo "run --write-lock as an ordinary user, not root" >&2; exit 2; }
  tmp=$(mktemp -d)
  trap 'rm -rf "$tmp"' EXIT
  python3 - "$tmp/package.json" "$PINS" <<'PY'
import json, sys
deps = {}
for line in sys.argv[2].splitlines():
    name, version, _ = line.split()
    deps[name] = version
json.dump({"name": "agentd-adapters", "version": "1.0.0", "private": True, "dependencies": deps}, open(sys.argv[1], "w"), indent=2)
PY
  (cd "$tmp" && npm install --package-lock-only --ignore-scripts --omit=optional --no-audit --no-fund >/dev/null)
  mkdir -p "$LOCK_DIR"
  cp "$tmp/package.json" "$LOCK_PACKAGE"
  cp "$tmp/package-lock.json" "$LOCK_JSON"
  closure=$(check_lock) || { echo "the resolved lockfile is not acceptable: $closure" >&2; exit 3; }
  echo "wrote $LOCK_JSON ($closure packages); review and commit adapters-lock/"
  exit 0
fi

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
chmod 755 "$work"
closure=$(check_lock) || { echo "$closure" >&2; exit 3; }  # before anything is installed

# --- Node ---------------------------------------------------------------------------------------------------------------
if [ "$(node_version_installed)" = "$NODE_VERSION" ]; then
  echo "node $NODE_VERSION is already installed"
else
  echo "installing node $NODE_VERSION"
  curl -fsSL -o "$work/$NODE_TARBALL" "$NODE_BASE/$NODE_VERSION/$NODE_TARBALL"
  curl -fsSL -o "$work/SHASUMS256.txt" "$NODE_BASE/$NODE_VERSION/SHASUMS256.txt"
  listed=$(awk -v f="$NODE_TARBALL" '$2 == f {print $1}' "$work/SHASUMS256.txt")
  [ "$listed" = "$NODE_SHA256" ] || { echo "the release's SHASUMS256.txt does not list the pinned sha256 for $NODE_TARBALL" >&2; exit 3; }
  got=$(sha256sum "$work/$NODE_TARBALL" | awk '{print $1}')
  [ "$got" = "$NODE_SHA256" ] || { echo "sha256 of $NODE_TARBALL is $got, not the pinned $NODE_SHA256" >&2; exit 3; }
  mkdir -p "$NODE_PARENT" "$BIN_DIR"
  rm -rf "$work/unpack"
  mkdir "$work/unpack"
  tar -xzf "$work/$NODE_TARBALL" -C "$work/unpack" --no-same-owner
  top=$(ls "$work/unpack")
  rm -rf "$NODE_DIR"
  mv "$work/unpack/$top" "$NODE_DIR"
  ln -sfn "$NODE_DIR" "$NODE_LINK.new"
  mv -T "$NODE_LINK.new" "$NODE_LINK"
  for tool in node npm npx; do
    ln -sfn "$NODE_LINK/bin/$tool" "$BIN_DIR/$tool.new"
    mv -T "$BIN_DIR/$tool.new" "$BIN_DIR/$tool"
  done
fi

# --- adapters: the committed lockfile, checked against the pins, then npm ci --------------------------------------------------
for dir in "$AGENT_HOME" "$PREFIX"; do
  if [ -L "$dir" ]; then echo "$dir is a symlink; refusing to install through it" >&2; exit 3; fi
done
all_current=1
while read -r name version integrity; do
  if [ "$(installed_version "$name")" = "$version" ] && [ "$(recorded_integrity "$name" "$version")" = "$integrity" ]; then
    echo "$name@$version is already installed"
  else
    all_current=0
  fi
done < <(pins)
if [ "$all_current" = 1 ] && [ "$(recorded_lock_sha)" = "$(lock_sha256)" ] && installed_lock_difference >/dev/null && adapter_links diff >/dev/null; then
  echo "the adapters match the lockfile"
else
  # `agent` creates and fills its own prefix: root never chowns or writes through a path `agent` can replace
  as_agent mkdir -p "$PREFIX/lib" "$PREFIX/bin" "$ADAPTER_DIR"
  for dir in "$PREFIX" "$PREFIX/lib" "$PREFIX/bin" "$ADAPTER_DIR"; do
    if [ -L "$dir" ]; then echo "$dir is a symlink; refusing to install through it" >&2; exit 3; fi
  done
  echo "installing the adapters from $LOCK_JSON ($closure packages) into $ADAPTER_DIR"
  cp "$LOCK_PACKAGE" "$LOCK_JSON" "$work/"  # `agent` may not be able to read the operator's checkout
  as_agent cp "$work/package.json" "$work/package-lock.json" "$ADAPTER_DIR/"
  (cd "$ADAPTER_DIR" && as_agent npm ci --ignore-scripts --omit=optional --no-audit --no-fund >/dev/null)
  while read -r name version integrity; do
    [ "$(installed_version "$name")" = "$version" ] || { echo "$name is not at $version after the install" >&2; exit 4; }
  done < <(pins)
  installed_lock_difference >/dev/null || { echo "what npm ci installed is not what the lockfile holds" >&2; exit 4; }
  adapter_links list | while read -r command target; do as_agent ln -sfn "$target" "$PREFIX/bin/$command"; done
  adapter_links diff >/dev/null || { echo "the adapter commands are not linked into $ADAPTER_DIR" >&2; exit 4; }
fi

# --- migration: the old layout installed into the agent's global node_modules; only the adapters' own leftovers go --------------
leftovers=$(old_layout)
if [ -n "$leftovers" ]; then
  echo "removing the adapters of the old layout (other packages in $PREFIX/lib/node_modules are not touched)"
  while IFS= read -r path; do
    as_agent rm -rf -- "$path"
    case "$path" in */node_modules/@*/*) as_agent rmdir "$(dirname "$path")" 2>/dev/null || true ;; esac
  done <<<"$leftovers"
fi

# --- the record: what is installed, from which pins, when --------------------------------------------------------------------
mkdir -p "$STATE_DIR"
python3 - "$RECORD" "$NODE_VERSION" "$NODE_SHA256" "$PINS" "$(lock_sha256)" "$closure" "$ADAPTER_DIR" <<'PY'
import json, os, sys, tempfile, time
path, node_version, node_sha, pins, lock_sha, closure, prefix = sys.argv[1:8]
now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
try:
    old = {(a["name"], a["version"], a["integrity"]): a.get("installed") for a in json.load(open(path)).get("adapters", [])}
except (OSError, ValueError):
    old = {}
adapters = []
for line in pins.splitlines():
    name, version, integrity = line.split()
    adapters.append({"name": name, "version": version, "integrity": integrity, "installed": old.get((name, version, integrity)) or now})
record = {"node": {"version": node_version, "sha256": node_sha}, "adapters": adapters, "prefix": prefix,
          "lockfile": {"sha256": lock_sha, "packages": int(closure)}, "updated": now}
handle, temporary = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".adapters.")
with os.fdopen(handle, "w") as out:
    json.dump(record, out, indent=1)
    out.write("\n")
os.chmod(temporary, 0o644)
os.replace(temporary, path)
PY
echo "done; recorded in $RECORD. Check with: sudo bash install-adapters.sh --check"
