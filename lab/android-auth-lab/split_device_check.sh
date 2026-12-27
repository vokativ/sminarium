#!/usr/bin/env bash
# split_device_check: install the base+split pair made by split_apk.py on the tablet, prove from the device that the pair is what was
# installed and that the split's libraries are in the app's native library folder, run one OMP task, and put the full lab APK back.
# docs/PLAY_MODULES.md section 4.
#
# PAUSED (owner decision D65, 16 November 2026): OMP is not built into the APK or run by run_suite.py, so this check, which is written for the
# harness_omp split and an OMP task, cannot pass until OMP is re-enabled (play_modules.PAUSED_HARNESSES) or the check is moved to another module.
#
#   scripts/tablet lab/android-auth-lab/split_device_check.sh --base <out>/base.apk --split <out>/split.apk --full <auth-lab.apk> \
#       --output results/<new-name>.jsonl [--record private-artifacts/<name>.txt] [--harness omp] [--task edit]
#
# Run it through scripts/tablet (one lock for the whole sequence; the script refuses otherwise).
# Before the tablet is touched: --full must be a real monolithic APK, that is it must hold every library of the split with the split
# entry's size and SHA-256 and base.apk must hold none of them (a split-stripped base given as --full would "restore" to the wrong app).
# Every step before the task is a prerequisite: any failure stops the script before run_suite.py, so a PASS can only come from the
# installed pair. Each adb call's exit status is checked first, then its output is read; an exit status other than 0 is a failure even
# when the output looks right.
#   1. install-multiple -r base.apk split.apk must exit 0 and print Success (-r keeps the sign-ins: same package, signer and versionCode);
#   2. dumpsys package must list splits=[base, harness_omp];
#   3. pm path must list base.apk and split_harness_omp.apk, and the sha256 of each installed file on the device must equal the local one;
#   4. the app's native library folder is read from dumpsys (legacyNativeLibraryDir on Android 17, else nativeLibraryDir) and listed with
#      `run-as ls -l` (the real folder is that path or its arm64 subfolder); every library of the split must be there with the split
#      entry's size and, by `run-as sha256sum`, its SHA-256;
#   5. run_suite.py --harness H --task T (INSTALLED_APK_SHA256 = the installed base's, so the result row records it).
# On the way out, whatever happened after the first install call (a failed step, a failed task, SIGINT, SIGTERM, SIGHUP, also sent to the
# whole process group), `adb install -r` of the full APK runs, then dumpsys must show splits=[base] and the device's base sha256 must
# equal the full APK's. INT, TERM, HUP and QUIT are ignored from the moment the exit sequence starts until it has finished, so neither the
# script nor the adb processes it starts can be cut short; the lock holder keeps the lock until then. Not covered: SIGKILL, a crash of the
# workstation, an unplugged or unavailable tablet. A failed restore makes the script exit 4 (when nothing failed before) and says so
# loudly. Never uninstall, never pm clear. Exit codes: 0 all good; 1 a step failed; 2 usage, no lock or a bad --full; 4 only the restore
# failed; 129, 130, 143 an interrupt (HUP, INT, TERM); otherwise the task's own code.
set -euo pipefail

PACKAGE=com.vokativ.phoneagent.authlab
SPLIT_NAME=harness_omp
HERE="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")"
BASE="" SPLIT="" FULL="" OUTPUT="" RECORD="" HARNESS=omp TASK=edit TOUCHED=0 OUT=""

say() {
  printf '%s\n' "split_device_check: $*" >&2
  if [[ -n "$RECORD" ]]; then printf '%s\n' "$*" >> "$RECORD"; fi
}
die() { say "$1"; exit "${2:-1}"; }
usage() { die "usage: scripts/tablet lab/android-auth-lab/split_device_check.sh --base <base.apk> --split <split.apk> --full <auth-lab.apk> --output <new.jsonl> [--record <file>] [--harness omp] [--task edit]" 2; }

# adb: stdout into OUT (CRs removed), stderr passes through, the exit status is adb's own. No stdin (adb shell reads it) and no
# descriptor 9 (the tablet lock; the adb server must not inherit it).
adbq() {
  local status=0
  OUT="$(adb "$@" </dev/null 9>&-)" || status=$?
  OUT="${OUT//$'\r'/}"
  return "$status"
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --base) [[ $# -ge 2 ]] || usage; BASE="$2"; shift 2 ;;
    --split) [[ $# -ge 2 ]] || usage; SPLIT="$2"; shift 2 ;;
    --full) [[ $# -ge 2 ]] || usage; FULL="$2"; shift 2 ;;
    --output) [[ $# -ge 2 ]] || usage; OUTPUT="$2"; shift 2 ;;
    --record) [[ $# -ge 2 ]] || usage; RECORD="$2"; shift 2 ;;
    --harness) [[ $# -ge 2 ]] || usage; HARNESS="$2"; shift 2 ;;
    --task) [[ $# -ge 2 ]] || usage; TASK="$2"; shift 2 ;;
    *) usage ;;
  esac
done
[[ -n "$BASE" && -n "$SPLIT" && -n "$FULL" && -n "$OUTPUT" ]] || usage
for f in "$BASE" "$SPLIT" "$FULL"; do [[ -f "$f" ]] || die "no such APK: $f" 2; done
[[ ! -e "$OUTPUT" ]] || die "$OUTPUT exists: use a new result file name" 2
[[ "${TABLET_LOCK_HELD:-}" == 1 && -n "${ANDROID_SERIAL:-}" ]] || die "run it through the lock: scripts/tablet lab/android-auth-lab/split_device_check.sh ..." 2
[[ -z "$RECORD" || ! -e "$RECORD" ]] || die "$RECORD exists: use a new record file name" 2

# The split's libraries (name, size, sha256) from the split APK itself; then, still before any adb call, the rollback APK must be the
# monolithic one: every such library in --full with the same size and SHA-256, none in base.apk.
EXPECTED="$(python3 - "$SPLIT" "$FULL" "$BASE" <<'PY'
import hashlib, sys, zipfile


def digest(archive, info):
    h = hashlib.sha256()
    with archive.open(info) as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


split, full, base = sys.argv[1:4]
libs = {}
with zipfile.ZipFile(split) as z:
    for i in z.infolist():
        if i.filename.startswith("lib/") and not i.is_dir():
            libs[i.filename] = (i.file_size, digest(z, i))
if not libs:
    sys.exit("the split APK holds no lib/ entry: " + split)
with zipfile.ZipFile(full) as z:
    for name, (size, sha) in libs.items():
        try:
            info = z.getinfo(name)
        except KeyError:
            sys.exit(f"--full {full} does not hold {name}: it is not the monolithic lab APK")
        if (info.file_size, digest(z, info)) != (size, sha):
            sys.exit(f"--full {full} holds a different {name} than the split")
with zipfile.ZipFile(base) as z:
    held = sorted(set(libs) & set(z.namelist()))
    if held:
        sys.exit(f"base.apk {base} still holds {', '.join(held)}: the pair would not show that the split carries them")
for name, (size, sha) in libs.items():
    print(name.rsplit("/", 1)[1], size, sha)
PY
)" || die "refused before touching the tablet: ${EXPECTED:-see the line above}" 2
[[ -n "$EXPECTED" ]] || die "the split APK holds no lib/ entry: $SPLIT" 2
BASE_SHA="$(sha256sum "$BASE" | cut -d' ' -f1)"
SPLIT_SHA="$(sha256sum "$SPLIT" | cut -d' ' -f1)"
FULL_SHA="$(sha256sum "$FULL" | cut -d' ' -f1)"
[[ "$BASE_SHA" != "$FULL_SHA" ]] || die "--base and --full are the same file" 2
say "base $BASE_SHA, split $SPLIT_SHA, full $FULL_SHA"
say "split libraries (name size sha256): $(printf '%s' "$EXPECTED" | tr '\n' ';')"

# The splits=[...] token of dumpsys package (adb status checked; prints nothing when absent). Fails when adb fails.
splits_line() {
  adbq shell dumpsys package "$PACKAGE" || return 1
  printf '%s\n' "$OUT" | grep -m1 -oE 'splits=\[[^]]*\]' || true
}

# PATHS: the lines of pm path without "package:". Fails when adb fails.
installed_paths() {
  local line
  adbq shell pm path "$PACKAGE" || return 1
  PATHS=""
  while IFS= read -r line; do
    line="${line#package:}"
    if [[ -n "$line" ]]; then PATHS+="$line"$'\n'; fi
  done <<< "$OUT"
}

device_sha() {  # device_sha <path on the device>; prints the hash; fails on a bad path, a failing adb or a non-hash answer
  local hash
  [[ "$1" == /* && "$1" != *\'* ]] || return 1
  adbq shell "sha256sum '$1'" || return 1
  hash="${OUT%%[[:space:]]*}"
  [[ "$hash" =~ ^[0-9a-fA-F]{64}$ ]] || return 1
  printf '%s' "$hash" | tr 'A-F' 'a-f'
}

restore_full() {
  local line base_path="" p
  say "restore: adb install -r of the full APK"
  adbq install -r "$FULL" || { say "restore: adb install -r failed: $OUT"; return 1; }
  [[ "$OUT" == *Success* ]] || { say "restore: install did not report Success: $OUT"; return 1; }
  sleep "${INSTALL_SETTLE_SECONDS:-5}" 9>&-
  line="$(splits_line)" || { say "restore: dumpsys failed"; return 1; }
  [[ "$line" == "splits=[base]" ]] || { say "restore: dumpsys shows '$line', expected splits=[base]"; return 1; }
  installed_paths || { say "restore: pm path failed"; return 1; }
  while IFS= read -r p; do
    if [[ "$p" == */base.apk ]]; then base_path="$p"; fi
  done <<< "$PATHS"
  [[ -n "$base_path" ]] || { say "restore: pm path lists no base.apk"; return 1; }
  line="$(device_sha "$base_path")" || { say "restore: could not read the installed base's sha256"; return 1; }
  [[ "$line" == "$FULL_SHA" ]] || { say "restore: installed base $line is not the full APK $FULL_SHA"; return 1; }
  say "restore: done, splits=[base], installed base sha256 $line"
}

finish() {
  local rc=$?
  # From here on nothing may cut the restore short: ignored signals are inherited by the adb processes below.
  trap '' INT TERM HUP QUIT
  trap - EXIT
  if [[ "$TOUCHED" == 1 ]]; then
    if ! restore_full; then
      say "RESTORE FAILED: the tablet may still hold the split pair. Run: adb install -r $FULL (under scripts/tablet) and tell the owner. Do not uninstall, do not pm clear."
      [[ "$rc" -ne 0 ]] || rc=4
    fi
  fi
  exit "$rc"
}
trap finish EXIT
trap 'trap "" INT TERM HUP QUIT; exit 130' INT
trap 'trap "" INT TERM HUP QUIT; exit 143' TERM
trap 'trap "" INT TERM HUP QUIT; exit 129' HUP

# The app must be installed (this is an in-place replace, never a first install).
installed_paths || die "pm path $PACKAGE failed"
[[ -n "$PATHS" ]] || die "$PACKAGE is not installed: this check replaces an installed app and never installs a fresh one"

TOUCHED=1
say "install-multiple -r base.apk split.apk"
adbq install-multiple -r "$BASE" "$SPLIT" || die "install-multiple failed: $OUT"
[[ "$OUT" == *Success* ]] || die "install-multiple did not report Success: $OUT"
sleep "${INSTALL_SETTLE_SECONDS:-5}" 9>&-

line="$(splits_line)" || die "dumpsys package failed"
say "dumpsys: $line"
[[ "$line" == "splits=[base, $SPLIT_NAME]" ]] || die "dumpsys does not list splits=[base, $SPLIT_NAME]"

installed_paths || die "pm path failed"
say "pm path: $(printf '%s' "$PATHS" | tr '\n' ' ')"
base_path="" split_path=""
while IFS= read -r p; do
  case "$p" in
    */base.apk) base_path="$p" ;;
    */split_${SPLIT_NAME}.apk) split_path="$p" ;;
  esac
done <<< "$PATHS"
[[ -n "$base_path" && -n "$split_path" ]] || die "pm path does not list base.apk and split_${SPLIT_NAME}.apk"
got="$(device_sha "$base_path")" || die "could not read the installed base APK's sha256"
[[ "$got" == "$BASE_SHA" ]] || die "installed base APK is not base.apk: device $got, local $BASE_SHA"
got="$(device_sha "$split_path")" || die "could not read the installed split APK's sha256"
[[ "$got" == "$SPLIT_SHA" ]] || die "installed split APK is not split.apk: device $got, local $SPLIT_SHA"
say "installed base and split sha256 equal the local files"

adbq shell dumpsys package "$PACKAGE" || die "dumpsys package failed"
dump="$OUT"
# Paths on Android hold "==" (/data/app/~~abc==/pkg-xyz==/lib): cut at the FIRST "=" only.
native="$(printf '%s\n' "$dump" | grep -m1 -oE '(^|[[:space:]])legacyNativeLibraryDir=[^[:space:]]+' | sed -E 's/^[^=]*=//' || true)"
[[ -n "$native" ]] || native="$(printf '%s\n' "$dump" | grep -m1 -oE '(^|[[:space:]])nativeLibraryDir=[^[:space:]]+' | sed -E 's/^[^=]*=//' || true)"
[[ -n "$native" && "$native" == /* && "$native" != *\'* ]] || die "dumpsys gives no usable native library folder"
say "native library folder from dumpsys: $native"

found_dir=""
for candidate in "$native/arm64" "$native"; do
  ls_status=0
  adbq shell "run-as $PACKAGE ls -l '$candidate'" || ls_status=$?
  listing="$OUT"
  say "ls -l $candidate (exit $ls_status):"
  say "$listing"
  [[ "$ls_status" -eq 0 ]] || continue   # a failing ls is not evidence, whatever it printed
  ok=1
  while read -r name size _; do
    awk -v n="$name" -v s="$size" '$NF == n && $5 == s { found = 1 } END { exit !found }' <<< "$listing" || ok=0
  done <<< "$EXPECTED"
  if [[ "$ok" == 1 ]]; then found_dir="$candidate"; break; fi
done
[[ -n "$found_dir" ]] || die "the split's libraries are not in the app's native library folder with the split's sizes"
while read -r name size sha; do
  adbq shell "run-as $PACKAGE sha256sum '$found_dir/$name'" || die "run-as sha256sum of $name failed"
  got="${OUT%%[[:space:]]*}"
  [[ "$got" == "$sha" ]] || die "$name in $found_dir has sha256 $got, the split's entry has $sha"
done <<< "$EXPECTED"
say "every split library is in $found_dir with the split's size and sha256"

status=0
INSTALLED_APK_SHA256="$BASE_SHA" python3 "$HERE/run_suite.py" --harness "$HARNESS" --task "$TASK" --output "$OUTPUT" 9>&- || status=$?
say "run_suite.py exited $status"
exit "$status"
