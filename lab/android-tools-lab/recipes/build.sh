#!/usr/bin/env bash
# Cross-compile the lab's own Termux recipes (recipes/<package>/build.sh) for aarch64 in Termux's official
# package-builder container. record-build.py copies each .deb to the local package directory and records its
# hash, control fields, ELF alignment and build log in recipes/local-packages.json, which stage.py verifies.
#
# Usage: lab/android-tools-lab/recipes/build.sh [--current-deps] python-cffi python-matplotlib
#
# A package with a directory here is built from our own recipe. A package without one is built, unmodified, from
# the recipe in the pinned termux-packages tree (packages/<name>): that is how a Termux package gets rebuilt
# with the pinned NDK when Termux's published .deb is not what the lab needs (16 KB pages: libwebp,
# libandroid-utimes, libandroid-complex-math).
#
# Pinned: the termux-packages commit (source tarball SHA-256) and the builder image digest. Dependencies are
# downloaded by build-package.sh -I from packages.termux.dev inside the container (apt verifies them there);
# record-build.py then checks that python and python-numpy match the versions stage.py pins.
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
WORK=${TOOLS_LAB_TERMUX_BUILD:-$HOME/.phone-based-agent-android-lab-tools/termux-build}
TERMUX_PACKAGES_COMMIT=e71e4cd408f82f53ff0063be22745f6495357f60
TERMUX_PACKAGES_SHA256=6088148a9b0c15c10cb0f7e8b39071a2b6836988df3475e7f597f0d10259be3e
IMAGE=ghcr.io/termux/package-builder@sha256:44999857244619e25bc8e3427904a16d36cc0c0e087704af039e5bdf94814ac9
# TOOLS_LAB_CONTAINER: another container name, for a second build tree (the container keeps the tree it was made with).
CONTAINER=${TOOLS_LAB_CONTAINER:-phone-agent-toolslab-builder}
# --current-deps: build against the dependency versions Termux has today, not the ones the pinned tree names (build-package.sh -w).
# Termux removes old versions, and build-package.sh would then compile each missing one, Python included, from source.
deps=""
if [[ ${1:-} == --current-deps ]]; then deps="-w"; shift; fi

(umask 077; mkdir -p "$(dirname "$WORK")")   # on a fresh machine: the builders refuse an output folder others can read
mkdir -p "$WORK" "$HERE/logs"
tarball=$WORK/termux-packages-$TERMUX_PACKAGES_COMMIT.tar.gz
if [[ ! -f $tarball ]]; then
  curl -fsSL -o "$tarball.part" "https://codeload.github.com/termux/termux-packages/tar.gz/$TERMUX_PACKAGES_COMMIT"
  mv "$tarball.part" "$tarball"
fi
echo "$TERMUX_PACKAGES_SHA256  $tarball" | sha256sum -c --quiet
tree=$WORK/termux-packages
if [[ ! -f $tree/.commit || $(cat "$tree/.commit") != "$TERMUX_PACKAGES_COMMIT" ]]; then
  rm -rf "$tree" "$WORK/termux-packages-$TERMUX_PACKAGES_COMMIT"
  tar -xzf "$tarball" -C "$WORK"
  mv "$WORK/termux-packages-$TERMUX_PACKAGES_COMMIT" "$tree"
  echo "$TERMUX_PACKAGES_COMMIT" > "$tree/.commit"
fi
for package in "$@"; do
  if [[ -d $HERE/$package ]]; then
    rm -rf "$tree/packages/$package"
    cp -r "$HERE/$package" "$tree/packages/$package"
  elif [[ ! -f $tree/packages/$package/build.sh ]]; then
    echo "No recipe for $package: neither recipes/$package nor termux-packages/packages/$package" >&2; exit 1
  fi
done
mkdir -p "$tree/output"
# The container's builder user (uid 1001) writes output/ in the bind mount; its own files stay its own.
find "$tree" -user "$(id -u)" ! -type l -exec chmod a+rwX {} +

if ! docker container inspect "$CONTAINER" >/dev/null 2>&1; then
  # As termux-packages' scripts/run-docker.sh: its seccomp profile, and FUSE for the NDK toolchain overlay.
  # (No AppArmor profile here: that script loads one with sudo; this host does not run AppArmor.)
  docker run --detach --init --name "$CONTAINER" --volume "$tree:/home/builder/termux-packages" \
    --security-opt "seccomp=$tree/scripts/profile.json" --cap-add CAP_SYS_ADMIN --device /dev/fuse --tty "$IMAGE" bash >/dev/null
fi
docker start "$CONTAINER" >/dev/null
for package in "$@"; do
  raw=$WORK/$package.build.log log=$HERE/logs/$package.build.log.gz
  docker exec "$CONTAINER" bash -c "cd /home/builder/termux-packages && ./build-package.sh -I $deps -f -a aarch64 $package" 2>&1 | tee "$raw"
  # Keep the whole log, minus curl's progress meter.
  tr '\r' '\n' < "$raw" | grep -Ev '^\s*(% Total|Dload|[0-9]+ +[0-9.]+[kMG]? +[0-9]+ +[0-9.]+[kMG]? )|^\s*$' | gzip -9n > "$log"
  python3 "$HERE/record-build.py" "$package" "$tree/output" "$log"
done
